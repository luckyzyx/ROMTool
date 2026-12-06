"""Image kind detection by magic bytes. Never trust the extension."""

from __future__ import annotations

import struct
from pathlib import Path

SPARSE_MAGIC = 0xED26FF3A
EROFS_MAGIC = 0xE0F5E1E2
EXT4_MAGIC = 0xEF53
BOOT_MAGIC = b"ANDROID!"
VENDOR_BOOT_MAGIC = b"VNDRBOOT"
LP_GEOMETRY_MAGIC = 0x616C4467  # b"gDla"
LP_HEADER_MAGIC = 0x414C5030  # b"0PLA", first bytes of the metadata header


def detect_kind(path: Path) -> str:
    """Return one of: sparse, erofs, ext4, super, boot, payload, zip, raw, empty."""
    from .errors import RomToolError

    try:
        size = path.stat().st_size
    except OSError as exc:
        raise RomToolError(f"cannot read {path}: {exc.strerror or exc}") from exc
    if size == 0:
        return "empty"
    with path.open("rb") as fh:
        head = fh.read(8192)
        if len(head) >= 4 and head[:4] == b"CrAU":
            return "payload"
        if head[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
            return "zip"
        if len(head) >= 8 and struct.unpack_from("<I", head, 0)[0] == SPARSE_MAGIC:
            return "sparse"
        if head[:8] in (BOOT_MAGIC, VENDOR_BOOT_MAGIC):
            return "boot"
        if len(head) >= 1037:
            # erofs super_block sits at 1024: u32 magic, u32 checksum,
            # u32 feature_compat, then blkszbits as one byte at 1036.
            if struct.unpack_from("<I", head, 1024)[0] == EROFS_MAGIC:
                bits = head[1036]
                if 10 <= bits <= 16:
                    return "erofs"
        if len(head) >= 1082:
            if struct.unpack_from("<H", head, 1080)[0] == EXT4_MAGIC:
                return "ext4"
        # liblp writes its geometry at 4096 with magic 'gDla' (0x616c4467);
        # the metadata header that follows starts with '0PLA' (0x414c5030).
        fh.seek(4096)
        geo = fh.read(4)
        if len(geo) == 4 and struct.unpack("<I", geo)[0] == LP_GEOMETRY_MAGIC:
            return "super"
    return "raw"


def describe(path: Path, kind: str) -> str:
    size = path.stat().st_size
    return f"{path.name}: {kind}, {human_size(size)}"


def human_size(num: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(num) < 1024 or unit == "TiB":
            return f"{num:.0f} {unit}" if unit == "B" else f"{num:.2f} {unit}"
        num /= 1024
    return f"{num:.2f} TiB"
