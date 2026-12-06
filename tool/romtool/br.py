"""brotli compression via the Python binding installed in the venv."""

from __future__ import annotations

import brotli

from .errors import RomToolError
from pathlib import Path


def decompress_file(src: Path, dst: Path, chunk: int = 1 << 20) -> Path:
    d = brotli.Decompressor()
    with src.open("rb") as fi, dst.open("wb") as fo:
        while True:
            block = fi.read(chunk)
            if not block:
                break
            try:
                fo.write(d.process(block))
            except brotli.error as exc:
                raise RomToolError(f"brotli stream broken in {src}: {exc}") from None
        if not d.is_finished():
            raise RomToolError(f"brotli stream truncated: {src}")
    return dst


def compress_file(src: Path, dst: Path, quality: int = 3) -> Path:
    data = src.read_bytes()
    with dst.open("wb") as fo:
        fo.write(brotli.compress(data, quality=quality))
    return dst
