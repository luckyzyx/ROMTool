"""transfer.list + *.new.dat(.N) <-> raw image. Pure Python sdat2img/img2sdat."""

from __future__ import annotations

from pathlib import Path

from .errors import RomToolError
from .log import get as get_log

BLOCK = 4096


def sdat2img(transfer_list: Path, new_dat: Path, out_img: Path) -> Path:
    log = get_log()
    lines = [ln.strip() for ln in transfer_list.read_text(encoding="utf-8", errors="replace").splitlines()]
    lines = [ln for ln in lines if ln]
    if len(lines) < 2:
        raise RomToolError(f"transfer list too short: {transfer_list}")
    version = int(lines[0])
    declared = int(lines[1]) if lines[1].isdigit() else 0
    log.debug("transfer.list version=%s blocks=%s", version, declared)
    total = 0
    for ln in lines[2:]:
        parts = ln.split()
        if parts[0] in ("new", "zero"):
            total = max(total, int(parts[1]) + int(parts[2]))
    total = max(total, declared)
    if total == 0:
        raise RomToolError(f"cannot determine image size from {transfer_list}")
    offset_in_dat = 0
    with new_dat.open("rb") as src, out_img.open("wb") as dst:
        dst.truncate(total * BLOCK)
        for ln in lines[2:]:
            parts = ln.split()
            op = parts[0]
            if op == "new":
                start, length = int(parts[1]), int(parts[2])
                size = length * BLOCK
                src.seek(offset_in_dat)
                dst.seek(start * BLOCK)
                _copy(src, dst, size)
                offset_in_dat += size
            elif op == "zero":
                start, length = int(parts[1]), int(parts[2])
                dst.seek(start * BLOCK)
                dst.write(b"\x00" * (length * BLOCK))
            elif op in ("erase", "max_stash_entry", "stash"):
                continue
            else:
                raise RomToolError(f"unknown transfer list op {op!r} in {transfer_list}")
    return out_img


def img2sdat(img: Path, out_dir: Path, name: str, version: int = 4, block: int = BLOCK) -> tuple[Path, Path]:
    """Write <name>.new.dat plus transfer.list, skipping fully zero blocks."""
    log = get_log()
    out_dir.mkdir(parents=True, exist_ok=True)
    transfer = out_dir / f"{name}.transfer.list"
    new_dat = out_dir / f"{name}.new.dat"
    size = img.stat().st_size
    if size % block:
        raise RomToolError(f"image size {size} is not a multiple of {block}")
    nblocks = size // block
    zero = b"\x00" * block
    ops: list[str] = []
    with img.open("rb") as src, new_dat.open("wb") as dst:
        def block_at(i: int) -> bytes:
            src.seek(i * block)
            return src.read(block)

        index = 0
        run_start = 0
        run_blocks = 0
        while index < nblocks:
            if block_at(index) == zero:
                zero_end = index + 1
                while zero_end < nblocks and block_at(zero_end) == zero:
                    zero_end += 1
                if run_blocks:
                    ops.append(f"new {run_start} {run_blocks}")
                    _copy_blocks(src, dst, run_start, run_blocks, block)
                    run_blocks = 0
                ops.append(f"zero {index} {zero_end - index}")
                index = zero_end
                continue
            if run_blocks == 0:
                run_start = index
            run_blocks += 1
            index += 1
        if run_blocks:
            ops.append(f"new {run_start} {run_blocks}")
            _copy_blocks(src, dst, run_start, run_blocks, block)
    transfer.write_text("\n".join([str(version), str(nblocks), *ops]) + "\n", encoding="utf-8")
    log.debug("wrote %s (%d ops) and %s", transfer, len(ops), new_dat)
    return transfer, new_dat


def merge_segments(directory: Path, base_name: str, target: Path | None = None) -> Path:
    """Concatenate <base>.new.dat.1..N (the split form) into one file, ascending.

    target defaults to <directory>/<base>, which is where a standard OTA keeps it;
    the pipeline passes a temp path so the segments and the source stay intact.
    """
    segments = [
        p
        for p in directory.glob(f"{base_name}.*")
        if p.name != base_name and p.name.split(".")[-1].isdigit()
    ]
    segments.sort(key=lambda p: int(p.name.split(".")[-1]))
    target = target or directory / base_name
    if not segments:
        return target
    with target.open("wb") as out:
        for part in segments:
            with part.open("rb") as fh:
                _copy(fh, out, part.stat().st_size)
    return target


def _copy_blocks(src, dst, start: int, count: int, block: int) -> None:
    src.seek(start * block)
    _copy(src, dst, count * block)


def _copy(src, dst, size: int) -> None:
    left = size
    while left > 0:
        chunk = src.read(min(1 << 20, left))
        if not chunk:
            raise RomToolError("unexpected end of input while copying")
        dst.write(chunk)
        left -= len(chunk)
