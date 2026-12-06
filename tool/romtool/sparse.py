"""Android sparse image (libsparse format) - pure Python, no external binary."""

from __future__ import annotations

import struct
from pathlib import Path

from .errors import RomToolError
from .log import get as get_log

MAGIC = 0xED26FF3A
CHUNK_RAW = 0xCAC1
CHUNK_FILL = 0xCAC2
CHUNK_DONT_CARE = 0xCAC3
CHUNK_CRC32 = 0xCAC4
HDR = struct.Struct("<IHHHHIIII")
CHDR = struct.Struct("<HHII")
COPY = 4 << 20


def is_sparse(path: Path) -> bool:
    if path.stat().st_size < HDR.size:
        return False
    with path.open("rb") as fh:
        return struct.unpack("<I", fh.read(4))[0] == MAGIC


def info(path: Path) -> dict[str, int]:
    with path.open("rb") as fh:
        fields = HDR.unpack(fh.read(HDR.size))
    (magic, major, minor, _fhdr, _chdr, blk, total_blk, total_chunk, crc) = fields
    if magic != MAGIC:
        raise RomToolError(f"not a sparse image: {path}")
    return {
        "major": major,
        "minor": minor,
        "block_size": blk,
        "total_blocks": total_blk,
        "total_chunks": total_chunk,
        "checksum": crc,
        "raw_size": total_blk * blk,
    }


def unsparse(src: Path, dst: Path) -> Path:
    """Expand a sparse image into a raw image of exactly the declared size."""
    log = get_log()
    meta = info(src)
    blk = meta["block_size"]
    written = 0
    with src.open("rb") as fi, dst.open("wb") as fo:
        fi.seek(HDR.size)
        for _ in range(meta["total_chunks"]):
            raw = fi.read(CHDR.size)
            if len(raw) != CHDR.size:
                raise RomToolError(f"truncated chunk header in {src}")
            ctype, _res, chunk_blocks, total_sz = CHDR.unpack(raw)
            payload_sz = total_sz - CHDR.size
            if ctype == CHUNK_RAW:
                _copy(fi, fo, payload_sz)
                written += payload_sz
            elif ctype == CHUNK_FILL:
                value = fi.read(4)
                fi.seek(payload_sz - 4, 1)
                pattern = value * (blk // 4)
                for _ in range(chunk_blocks):
                    fo.write(pattern)
                written += chunk_blocks * blk
            elif ctype == CHUNK_DONT_CARE:
                zero = b"\x00" * blk
                for _ in range(chunk_blocks):
                    fo.write(zero)
                written += chunk_blocks * blk
            elif ctype == CHUNK_CRC32:
                fi.seek(payload_sz, 1)
            else:
                raise RomToolError(f"unknown sparse chunk type 0x{ctype:04X} in {src}")
    if written != meta["raw_size"]:
        log.warning("sparse expanded %d bytes, header declares %d", written, meta["raw_size"])
    return dst


def _copy(fi, fo, size: int) -> None:
    left = size
    while left > 0:
        chunk = fi.read(min(COPY, left))
        if not chunk:
            raise RomToolError("unexpected end of sparse data")
        fo.write(chunk)
        left -= len(chunk)


def sparsify(src: Path, dst: Path, block_size: int = 4096, gap_blocks: int = 64) -> Path:
    """Convert a raw image into a sparse image; zero runs >= gap_blocks become DONT_CARE."""
    total = src.stat().st_size
    if total % block_size:
        raise RomToolError(f"raw image size {total} is not a multiple of {block_size}")
    nblocks = total // block_size
    zero = b"\x00" * block_size
    chunks: list[tuple[int, int, int]] = []
    with src.open("rb") as fh:
        def block_at(i: int) -> bytes:
            fh.seek(i * block_size)
            return fh.read(block_size)

        index = 0
        run_start = 0
        run_blocks = 0
        while index < nblocks:
            if block_at(index) == zero:
                zero_end = index + 1
                while zero_end < nblocks and block_at(zero_end) == zero:
                    zero_end += 1
                span = zero_end - index
                if span >= gap_blocks:
                    if run_blocks:
                        chunks.append((CHUNK_RAW, run_start, run_blocks))
                        run_blocks = 0
                    chunks.append((CHUNK_DONT_CARE, index, span))
                else:
                    if run_blocks == 0:
                        run_start = index
                    run_blocks += span
                index = zero_end
                continue
            if run_blocks == 0:
                run_start = index
            run_blocks += 1
            index += 1
        if run_blocks:
            chunks.append((CHUNK_RAW, run_start, run_blocks))
    with dst.open("wb") as fo, src.open("rb") as fi:
        fo.write(HDR.pack(MAGIC, 1, 0, HDR.size, CHDR.size, block_size, nblocks, len(chunks), 0))
        for ctype, start, count in chunks:
            if ctype == CHUNK_RAW:
                fo.write(CHDR.pack(CHUNK_RAW, 0, count, CHDR.size + count * block_size))
                fi.seek(start * block_size)
                _copy(fi, fo, count * block_size)
            else:
                fo.write(CHDR.pack(CHUNK_DONT_CARE, 0, count, CHDR.size))
    return dst
