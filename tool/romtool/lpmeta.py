"""Reader for liblp (Android dynamic partition) super metadata.

`lpunpack` prints the partition images but never the group table, and no lpdump
ships with this repo, so the only way to rebuild a super that still mounts is to
read the metadata the image already carries: the geometry at offset 4096 and the
metadata slot that follows it. Everything here is struct-only - no protobuf - and
read_from() reads the geometry plus one metadata slot, never the image body.

Two record layouts exist in the wild and both are accepted:

  inline  what tools/bin/android/lpmake writes - the name is a NUL padded
          char[32] inside each record (partition 52 B, group 48 B, block
          device 64 B), name_index is a small ordinal.
  blob    the AOSP packed layout - records hold only a name_index and the
          names live in a blob after the last table (partition 20 B, group
          16 B, block device 36 B).

Layout measured on this machine (see tests/test_lpmeta.py): geometry struct 52 B
at 4096 and again at 8192, first metadata slot at 12288, header prefix 80 B
(u32 magic, u16 major, u16 minor, u32 header_size, u8[32] header_checksum,
u32 tables_size, u8[32] tables_checksum), then 12 B table descriptors
{u32 offset, u32 num_entries, u32 entry_size} whose offset counts from the end
of the header. Table order: partitions, extents, groups, block_devices, flags.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, replace
from pathlib import Path

from .errors import RomToolError, UnknownImage
from .image import LP_GEOMETRY_MAGIC, LP_HEADER_MAGIC, SPARSE_MAGIC

GEOMETRY_OFFSET = 4096
GEOMETRY_SPACE = 4096
# 4096 reserved + the primary geometry + its backup copy.
METADATA_OFFSET = GEOMETRY_OFFSET + 2 * GEOMETRY_SPACE
NAME_SIZE = 32
HEADER_PREFIX_SIZE = 80
DESCRIPTOR_SIZE = 12
LP_METADATA_MAJOR = 10
STD_HEADER_SIZE = 128
VIRTUAL_AB_MINOR = 2
EXTENDED_HEADER_SIZE = 256
IMPLICIT_GROUP = "default"

GEOMETRY = struct.Struct("<II32sIII")
HEADER = struct.Struct("<IHHI32sI32s")
DESCRIPTOR = struct.Struct("<III")
EXTENT = struct.Struct("<QIQI")
PARTITION_TAIL = struct.Struct("<5I")
GROUP_INLINE_TAIL = struct.Struct("<IIQ")
GROUP_BLOB = struct.Struct("<IIQ")
BLOCKDEV_INLINE_TAIL = struct.Struct("<QQQ")
BLOCKDEV_BLOB = struct.Struct("<QQIQII")

TABLE_NAMES = ("partitions", "extents", "groups", "block_devices", "flags")


@dataclass(frozen=True)
class LpGeometry:
    metadata_max_size: int
    metadata_slot_count: int
    logical_block_size: int


@dataclass(frozen=True)
class LpExtent:
    num_sectors: int
    target_type: int
    target_data: int
    target_source: int


@dataclass(frozen=True)
class LpPartition:
    name: str
    group: str
    attributes: int
    extents: tuple[LpExtent, ...]


@dataclass(frozen=True)
class LpGroup:
    name: str
    maximum_size: int
    flags: int


@dataclass(frozen=True)
class LpBlockDevice:
    size: int
    alignment: int
    name: str


@dataclass(frozen=True)
class LpMetadata:
    geometry: LpGeometry
    header_flags: tuple[int, ...]
    partitions: tuple[LpPartition, ...]
    groups: tuple[LpGroup, ...]
    block_devices: tuple[LpBlockDevice, ...]
    header_size: int = 0
    major_version: int = LP_METADATA_MAJOR
    minor_version: int = 0
    slot: int = 0

    def group_map(self) -> dict[str, str]:
        """Partition name -> group name, in table order."""
        return {part.name: part.group for part in self.partitions}

    def device_size(self, fallback: int = 0) -> int:
        """Declared super size (first block device), else the caller-supplied size."""
        if self.block_devices:
            return self.block_devices[0].size
        return fallback

    def virtual_ab(self) -> bool:
        """True for a virtual A/B super: liblp records it as minor version >= 2.

        The measured lpmake also grows the header to 256 B there; the partition and
        group tables themselves are identical to a plain A/B image.
        """
        return self.minor_version >= VIRTUAL_AB_MINOR or self.header_size >= EXTENDED_HEADER_SIZE


def _ascii_name(slot: bytes) -> str | None:
    """Return the NUL padded ASCII name held in a char[32], or None."""
    nul = slot.find(bytes([0]))
    if nul <= 0:
        return None
    text = slot[:nul]
    if not all(33 <= byte <= 126 for byte in text):
        return None
    return text.decode("ascii")


def _blob_name(buf: bytes, base: int, index: int) -> str:
    start = base + index
    if index < 0 or start >= len(buf):
        raise RomToolError(f"LP metadata name index {index} points outside the name blob")
    nul = buf.find(bytes([0]), start)
    if nul < 0:
        raise RomToolError(f"LP metadata name at offset {start} is not NUL terminated")
    try:
        text = buf[start:nul].decode("ascii")
    except UnicodeDecodeError:
        raise RomToolError(f"LP metadata name at offset {start} is not ASCII") from None
    if not text or len(text) >= NAME_SIZE:
        raise RomToolError(f"LP metadata name at offset {start} has an impossible length")
    return text


def _geometry(raw: bytes, label: str) -> LpGeometry:
    if len(raw) < GEOMETRY.size:
        raise UnknownImage(f"{label}: no LP geometry at offset {GEOMETRY_OFFSET} - not a super image")
    magic, _struct_size, _checksum, max_size, slot_count, block_size = GEOMETRY.unpack_from(raw, 0)
    if magic != LP_GEOMETRY_MAGIC:
        raise UnknownImage(f"{label}: magic 0x{magic:08x} at offset {GEOMETRY_OFFSET} is not an LP geometry")
    if max_size <= 0 or slot_count <= 0 or block_size <= 0:
        raise RomToolError(f"{label}: LP geometry is unusable (metadata {max_size}, slots {slot_count}, block {block_size})")
    return LpGeometry(max_size, slot_count, block_size)


def _region(buf: bytes, header_size: int, tables_size: int, descriptor: tuple[int, int, int], name: str):
    """Resolve one table descriptor to (start, num_entries, entry_size)."""
    offset, count, entry_size = descriptor
    if count == 0 or entry_size == 0:
        return None
    start = header_size + offset
    end = start + count * entry_size
    if start < header_size or end > header_size + tables_size or end > len(buf):
        raise RomToolError(f"LP {name} table ({count} x {entry_size} B at {start}) runs past this metadata slot")
    return start, count, entry_size


def parse_metadata(buf: bytes, geometry: LpGeometry) -> LpMetadata:
    """Parse one metadata slot (a bytes object of at least metadata_max_size)."""
    if len(buf) < HEADER_PREFIX_SIZE:
        raise RomToolError(f"LP metadata slot is {len(buf)} B, shorter than a {HEADER_PREFIX_SIZE} B header")
    magic, major, minor, header_size, _hsum, tables_size, _tsum = HEADER.unpack_from(buf, 0)
    if magic != LP_HEADER_MAGIC:
        raise RomToolError(f"LP metadata magic 0x{magic:08x} is not 0x{LP_HEADER_MAGIC:08x}")
    if major != LP_METADATA_MAJOR:
        raise RomToolError(f"LP metadata version {major}.{minor} is unsupported (this build reads {LP_METADATA_MAJOR}.x)")
    if header_size < HEADER_PREFIX_SIZE or header_size > len(buf):
        raise RomToolError(f"LP metadata header_size {header_size} does not fit a {len(buf)} B slot")
    if header_size + tables_size > len(buf):
        raise RomToolError(f"LP metadata tables ({tables_size} B after a {header_size} B header) do not fit this slot")
    descriptors: list[tuple[int, int, int]] = []
    fitted = (header_size - HEADER_PREFIX_SIZE) // DESCRIPTOR_SIZE
    for index in range(min(fitted, len(TABLE_NAMES))):
        at = HEADER_PREFIX_SIZE + index * DESCRIPTOR_SIZE
        descriptors.append(DESCRIPTOR.unpack_from(buf, at))
    regions = []
    for index, name in enumerate(TABLE_NAMES):
        descriptor = descriptors[index] if index < len(descriptors) else (0, 0, 0)
        try:
            regions.append(_region(buf, header_size, tables_size, descriptor, name))
        except RomToolError:
            if name == "flags":  # trailing descriptors of an extended header are not trustworthy
                regions.append(None)
            else:
                raise
    part_region, extent_region, group_region, dev_region, flag_region = regions
    if part_region is None or group_region is None:
        raise RomToolError("LP metadata carries no partitions or no groups table")

    blob_base = header_size + max(
        [offset + count * entry_size for offset, count, entry_size in descriptors] or [0]
    )

    extents: tuple[LpExtent, ...] = ()
    if extent_region is not None:
        start, count, entry_size = extent_region
        if entry_size < EXTENT.size:
            raise RomToolError(f"LP extent entry of {entry_size} B is smaller than the {EXTENT.size} B layout")
        extents = tuple(LpExtent(*EXTENT.unpack_from(buf, start + index * entry_size)) for index in range(count))

    groups: list[LpGroup] = []
    start, count, entry_size = group_region
    inline_group = entry_size >= NAME_SIZE + GROUP_INLINE_TAIL.size and _ascii_name(buf[start:start + NAME_SIZE])
    for index in range(count):
        at = start + index * entry_size
        if inline_group:
            name = _ascii_name(buf[at:at + NAME_SIZE])
            if name is None:
                raise RomToolError(f"LP group {index} has no readable inline name")
            flags, _pad, maximum = GROUP_INLINE_TAIL.unpack_from(buf, at + NAME_SIZE)
        elif entry_size >= GROUP_BLOB.size:
            name_index, flags, maximum = GROUP_BLOB.unpack_from(buf, at)
            name = _blob_name(buf, blob_base, name_index)
        else:
            raise RomToolError(f"LP group entry of {entry_size} B matches neither known layout")
        groups.append(LpGroup(name, maximum, flags))

    partitions: list[LpPartition] = []
    start, count, entry_size = part_region
    inline_part = entry_size >= NAME_SIZE + PARTITION_TAIL.size and _ascii_name(buf[start:start + NAME_SIZE])
    for index in range(count):
        at = start + index * entry_size
        if inline_part:
            name = _ascii_name(buf[at:at + NAME_SIZE])
            if name is None:
                raise RomToolError(f"LP partition {index} has no readable inline name")
            _name_index, attributes, first, num, group_index = PARTITION_TAIL.unpack_from(buf, at + NAME_SIZE)
        elif entry_size >= PARTITION_TAIL.size:
            name_index, attributes, first, num, group_index = PARTITION_TAIL.unpack_from(buf, at)
            name = _blob_name(buf, blob_base, name_index)
        else:
            raise RomToolError(f"LP partition entry of {entry_size} B matches neither known layout")
        if first + num > len(extents):
            raise RomToolError(f"LP partition {name} claims extents {first}..{first + num} of {len(extents)}")
        group = groups[group_index].name if 0 <= group_index < len(groups) else ""
        partitions.append(LpPartition(name, group, attributes, extents[first:first + num]))

    devices: list[LpBlockDevice] = []
    if dev_region is not None:
        start, count, entry_size = dev_region
        inline_dev = entry_size >= NAME_SIZE + BLOCKDEV_INLINE_TAIL.size and _ascii_name(
            buf[start + BLOCKDEV_INLINE_TAIL.size:start + BLOCKDEV_INLINE_TAIL.size + NAME_SIZE]
        )
        for index in range(count):
            at = start + index * entry_size
            if inline_dev:
                _first, alignment, size = BLOCKDEV_INLINE_TAIL.unpack_from(buf, at)
                name = _ascii_name(buf[at + BLOCKDEV_INLINE_TAIL.size:at + BLOCKDEV_INLINE_TAIL.size + NAME_SIZE]) or ""
            elif entry_size >= BLOCKDEV_BLOB.size:
                _first, alignment, _offset, size, name_index, _flags = BLOCKDEV_BLOB.unpack_from(buf, at)
                name = _blob_name(buf, blob_base, name_index)
            else:
                raise RomToolError(f"LP block device entry of {entry_size} B matches neither known layout")
            devices.append(LpBlockDevice(size, alignment, name))

    flags: tuple[int, ...] = ()
    if flag_region is not None:
        start, count, entry_size = flag_region
        flags = tuple(
            struct.unpack_from("<I", buf, start + index * entry_size)[0] for index in range(count)
        )

    return LpMetadata(
        geometry=LpGeometry(geometry.metadata_max_size, geometry.metadata_slot_count, geometry.logical_block_size),
        header_flags=flags,
        partitions=tuple(partitions),
        groups=tuple(groups),
        block_devices=tuple(devices),
        header_size=header_size,
        major_version=major,
        minor_version=minor,
    )


def read_from(path: Path) -> LpMetadata:
    """Read the geometry and the first readable metadata slot of a super image."""
    path = Path(path)
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise RomToolError(f"cannot read {path}: {exc.strerror or exc}") from exc
    with path.open("rb") as fh:
        head = fh.read(4)
        if len(head) == 4 and struct.unpack("<I", head)[0] == SPARSE_MAGIC:
            raise RomToolError(
                f"{path.name}: sparse super image - unsparse it before reading the metadata"
            )
        fh.seek(GEOMETRY_OFFSET)
        geometry = _geometry(fh.read(GEOMETRY.size), path.name)
        first_error: RomToolError | None = None
        for slot in range(geometry.metadata_slot_count):
            offset = METADATA_OFFSET + slot * geometry.metadata_max_size
            if offset + geometry.metadata_max_size > size:
                break
            fh.seek(offset)
            try:
                return replace(parse_metadata(fh.read(geometry.metadata_max_size), geometry), slot=slot)
            except RomToolError as exc:
                first_error = first_error or exc
        if first_error is None:
            raise RomToolError(
                f"{path.name}: {size} B is too small for {geometry.metadata_slot_count} metadata slot(s)"
                f" of {geometry.metadata_max_size} B at offset {METADATA_OFFSET}"
            )
        raise RomToolError(f"{path.name}: no readable LP metadata slot ({first_error})") from first_error


def write_metadata_region(meta: LpMetadata) -> tuple[int, int]:
    """Byte range of the metadata area an identical rebuild has to reproduce."""
    span = GEOMETRY_SPACE + meta.geometry.metadata_max_size
    return GEOMETRY_OFFSET, span
