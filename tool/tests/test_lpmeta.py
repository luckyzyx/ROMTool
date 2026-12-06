"""LP metadata parser tests. The fixture images are built in memory, no ROM needed."""

from __future__ import annotations

import struct

import pytest

from romtool import lpmeta
from romtool.errors import RomToolError

GEOMETRY_AT = 4096
HEADER_AT = 12288


def _slot_name(text: str) -> bytes:
    raw = text.encode("ascii")
    return raw + bytes([0]) * (32 - len(raw))


def _layout_inline(groups, parts, device):
    group_blob = b"".join(
        _slot_name(name) + struct.pack("<IIQ", 0, 0, maximum) for name, maximum in groups
    )
    part_blob = b""
    extents = b""
    first_extent = 0
    for index, (name, group_name, attributes, sectors) in enumerate(parts):
        group_index = [group for group, _maximum in groups].index(group_name)
        num = 1 if sectors else 0
        part_blob += _slot_name(name) + struct.pack(
            "<5I", index, attributes, first_extent, num, group_index
        )
        if sectors:
            extents += struct.pack("<QIQI", sectors, 0, 2048 + sectors * first_extent, 0)
        first_extent += num
    dev_blob = struct.pack("<QQQ", 2048, 1 << 20, device) + _slot_name("super") + struct.pack("<II", 0, 0)
    return part_blob, extents, group_blob, dev_blob, b""


def _layout_blob(groups, parts, device):
    names: list[str] = [name for name, _maximum in groups] + [name for name, _g, _a, _s in parts]
    offsets: dict[str, int] = {}
    blob = b""
    for name in names:
        offsets[name] = len(blob)
        blob += name.encode("ascii") + bytes([0])
    blob += b"super" + bytes([0])
    offsets["super"] = len(blob) - len(b"super") - 1
    group_blob = b"".join(
        struct.pack("<IIQ", offsets[name], 0, maximum) for name, maximum in groups
    )
    part_blob = b""
    extents = b""
    first_extent = 0
    for name, group_name, attributes, sectors in parts:
        group_index = [group for group, _maximum in groups].index(group_name)
        num = 1 if sectors else 0
        part_blob += struct.pack("<5I", offsets[name], attributes, first_extent, num, group_index)
        if sectors:
            extents += struct.pack("<QIQI", sectors, 0, 2048 + sectors * first_extent, 0)
        first_extent += num
    dev_blob = struct.pack("<QQIQII", 2048, 1 << 20, 0, device, offsets["super"], 0)
    return part_blob, extents, group_blob, dev_blob, blob


def build_image(*, layout="inline", groups=(("default", 0), ("main", 8 << 20)),
                 parts=(("system", "main", 1, 2048), ("vendor", "main", 1, 4096)),
                 slots=2, max_size=65536, block=4096, minor=0, device=8 << 20,
                 header_size=128) -> bytes:
    build = _layout_inline if layout == "inline" else _layout_blob
    part_blob, extents, group_blob, dev_blob, names = build(groups, parts, device)
    tables = (("partitions", part_blob), ("extents", extents), ("groups", group_blob),
              ("block_devices", dev_blob))
    tables_size = sum(len(raw) for _name, raw in tables)
    descriptors = b""
    offset = 0
    entry_default = {"partitions": 52, "extents": 24, "groups": 48, "block_devices": 64}
    count = {"partitions": len(parts), "extents": 0, "groups": len(groups), "block_devices": 1}
    count["extents"] = sum(1 for _n, _g, _a, sectors in parts if sectors)
    for label, raw in tables:
        entry = entry_default[label] if layout == "inline" else {
            "partitions": 20, "extents": 24, "groups": 16, "block_devices": 36}[label]
        descriptors += struct.pack("<III", offset, count[label], entry)
        offset += len(raw)
    header = struct.pack(
        "<IHHI32sI32s", lpmeta.LP_HEADER_MAGIC, 10, minor, header_size,
        bytes(32), tables_size, bytes(32),
    )
    metadata = header + descriptors + b"".join(raw for _name, raw in tables) + names
    slot = metadata + bytes([0]) * (max_size - len(metadata))
    geometry = struct.pack(
        "<II32sIII", lpmeta.LP_GEOMETRY_MAGIC, 52, bytes(32), max_size, slots, block
    )
    geometry += bytes([0]) * (4096 - len(geometry))
    image = bytearray(slot * slots)
    body = bytes([0]) * (GEOMETRY_AT - 4) + bytes([0]) * 4
    empty = bytes([0]) * max(0, HEADER_AT - 2 * 4096 - len(image))
    out = bytearray()
    out += bytes([0]) * 4096
    out += geometry
    out += geometry
    out += slot * slots
    size = device
    if len(out) < size:
        out += bytes([0]) * (size - len(out))
    return bytes(out)


def _write(tmp_path, data: bytes) -> "Path":
    path = tmp_path / "super.img"
    path.write_bytes(data)
    return path


def test_geometry_and_inline_tables(tmp_path):
    image = _write(tmp_path, build_image())
    meta = lpmeta.read_from(image)
    assert meta.geometry.metadata_max_size == 65536
    assert meta.geometry.metadata_slot_count == 2
    assert meta.geometry.logical_block_size == 4096
    assert [group.name for group in meta.groups] == ["default", "main"]
    assert [group.maximum_size for group in meta.groups] == [0, 8 << 20]
    assert [part.name for part in meta.partitions] == ["system", "vendor"]
    assert meta.group_map() == {"system": "main", "vendor": "main"}
    assert [part.attributes for part in meta.partitions] == [1, 1]
    assert meta.partitions[0].extents[0].num_sectors == 2048
    assert meta.block_devices[0].size == 8 << 20
    assert meta.block_devices[0].name == "super"
    assert meta.slot == 0
    assert meta.virtual_ab() is False


def test_blob_names_and_separate_groups(tmp_path):
    image = _write(tmp_path, build_image(
        layout="blob",
        groups=(("default", 0), ("qti_dynamic_partitions", 6 << 20), ("oem", 2 << 20)),
        parts=(("system", "qti_dynamic_partitions", 1, 2048), ("vendor", "oem", 1, 4096)),
    ))
    meta = lpmeta.read_from(image)
    assert [group.name for group in meta.groups] == ["default", "qti_dynamic_partitions", "oem"]
    assert meta.group_map() == {"system": "qti_dynamic_partitions", "vendor": "oem"}


def test_virtual_ab_minor_version(tmp_path):
    image = _write(tmp_path, build_image(minor=2, slots=3))
    assert lpmeta.read_from(image).virtual_ab() is True


def test_read_from_falls_back_to_the_next_slot(tmp_path):
    data = bytearray(build_image(max_size=4096))
    data[HEADER_AT:HEADER_AT + 4] = bytes(4)
    meta = lpmeta.read_from(_write(tmp_path, bytes(data)))
    assert meta.slot == 1
    assert [part.name for part in meta.partitions] == ["system", "vendor"]


def test_sparse_is_refused(tmp_path):
    data = bytearray(build_image())
    data[0:4] = struct.pack("<I", 0xED26FF3A)
    with pytest.raises(RomToolError, match="sparse"):
        lpmeta.read_from(_write(tmp_path, bytes(data)))


def test_not_a_super_image_is_refused(tmp_path):
    path = tmp_path / "plain.img"
    path.write_bytes(bytes([0]) * 16384)
    with pytest.raises(RomToolError, match="LP geometry"):
        lpmeta.read_from(path)
