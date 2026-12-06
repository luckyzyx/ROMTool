"""payload.bin / OTA zip extraction (kind='payload').

payload-dumper is used as a library, but never inside this process: dumper.py:208-209
kills its own process with CTRL_BREAK_EVENT on interrupt and data_for_op calls
sys.exit(-2)/(-3) for diff operations, either of which would take romtool down with
it. Extraction therefore runs in a disposable child (`python -m payload_dumper`),
which also keeps the multi-GiB read out of our address space. Diff mode is never
requested: the library diff path is broken anyway (dumper.py:287 iterates
InstallOperation.dst_extents instead of op.dst_extents).

An OTA zip is read where it lies: payload_dumper locates the store-only payload.bin
entry and seeks inside the archive, so the 9 GiB entry is never copied out first.
A compressed entry cannot be read at all and fails with "target not stored".
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import register
from ..context import RepackContext, UnpackContext
from ..errors import RomToolError
from ..image import detect_kind, human_size
from ..log import get as get_log
from ..progress import live

PAYLOAD_MAGIC = b"CrAU"
INFO_NAME = "partitions_info.json"
PROGRESS_INTERVAL = 10.0  # seconds between "still working" lines
POLL_INTERVAL = 0.5


def dump_payload(tools, payload, out, partitions: str, list_flag: bool) -> int:
    """Extract payload.bin (or the store-only payload inside an OTA zip) into <out>.

    Returns 0 on success; every failure raises RomToolError, which the CLI turns into
    exit status 1. <partitions> is a comma separated list of exact, case sensitive
    partition names; empty means all of them. Unknown names are a warning
    unless nothing requested matched at all.
    """
    log = get_log()
    payload = Path(payload)
    out = Path(out)
    rows = _manifest(payload, log)
    if list_flag:
        _listing(payload, rows, log)
        return 0
    names = _select(partitions, rows, log)
    sizes = {r["partition_name"]: int(r.get("size_in_bytes") or 0) for r in rows}
    _extract(payload, out, names, sizes, log)
    return 0


def list_payload(tools, payload) -> int:
    """Print the partition table of a payload without extracting anything."""
    log = get_log()
    payload = Path(payload)
    _listing(payload, _manifest(payload, log), log)
    return 0


def _extract(payload: Path, out: Path, names: list[str], sizes: dict[str, int], log: logging.Logger) -> None:
    """Run the child once for the whole batch.

    On a console the child keeps its own progress bars: payload_dumper disables them
    when stdout is not a TTY, so only then do we measure the images on disk instead.
    """
    wanted = {name: sizes.get(name, 0) for name in names}
    total = sum(wanted.values())
    out.mkdir(parents=True, exist_ok=True)
    log.info("payload: %s -> %s (%d partitions, %s)", payload.name, out, len(names), human_size(total))
    args = ["--out", str(out)]
    if len(names) != len(sizes):
        args += ["--partitions", ",".join(names)]
    args.append(str(payload))
    on_console = live()
    code, tail = _spawn(args, log, None if on_console else _Progress(out, wanted, log), interactive=on_console)
    if code != 0:
        raise _failure(code, tail, payload)
    missing = [name for name in names if not (out / (name + ".img")).is_file()]
    if missing:
        raise RomToolError(
            "payload_dumper exited 0 but wrote no image for: " + ", ".join(missing)
            + (chr(10) + tail if tail else "")
        )
    written = sum((out / (name + ".img")).stat().st_size for name in names)
    log.info("payload: wrote %d images, %s", len(names), human_size(written))


def _manifest(payload: Path, log: logging.Logger) -> list[dict]:
    """Partition table of the payload, straight from payload_dumper metadata."""
    if not payload.is_file():
        raise RomToolError(f"no such payload file: {payload}")
    with tempfile.TemporaryDirectory(prefix="romtool-pld-") as tmp:
        code, tail = _spawn(["--out", tmp, "--list", str(payload)], log)
        if code != 0:
            raise _failure(code, tail, payload)
        info = Path(tmp) / INFO_NAME
        try:
            rows = json.loads(info.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RomToolError(f"payload_dumper wrote no readable {INFO_NAME}: {exc}") from exc
    return [row for row in rows if row.get("partition_name")]


def _select(partitions: str, rows: list[dict], log: logging.Logger) -> list[str]:
    available = [row["partition_name"] for row in rows]
    wanted = [name.strip() for name in (partitions or "").split(",") if name.strip()]
    if not wanted:
        return available
    chosen: list[str] = []
    for name in wanted:
        if name in available:
            if name not in chosen:
                chosen.append(name)
        else:
            log.warning("payload: no partition named %r (skipped)", name)
    if not chosen:
        raise RomToolError(
            "none of the requested partitions exist in this payload: " + ", ".join(wanted)
            + chr(10) + "  available: " + ", ".join(available)
        )
    return chosen


def _listing(payload: Path, rows: list[dict], log: logging.Logger) -> None:
    log.info("%s: %d partitions", payload.name, len(rows))
    for row in rows:
        log.info("  %-24s %10s", row["partition_name"], row.get("size_readable", ""))


def _spawn(args: list[str], log: logging.Logger, watch=None, interactive: bool = False) -> tuple[int, str]:
    """Run `python -m payload_dumper <args>` and return (exit code, output tail).

    Output goes to temporary files instead of pipes: the child is silent without a
    TTY, but nothing here may ever block on a full pipe. interactive hands the child
    our console instead, so its own enlighten bars are the progress display.
    """
    cmd = [sys.executable or "python", "-m", "payload_dumper", *args]
    log.debug("exec: %s", " ".join(cmd))
    if interactive:
        try:
            return subprocess.run(cmd).returncode, ""
        except OSError as exc:
            raise RomToolError(f"cannot start {cmd[0]}: {exc}") from exc
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            proc = subprocess.Popen(cmd, stdout=out, stderr=err)
        except OSError as exc:
            raise RomToolError(f"cannot start {cmd[0]}: {exc}") from exc
        try:
            while proc.poll() is None:
                if watch is not None:
                    watch()
                time.sleep(POLL_INTERVAL)
        except KeyboardInterrupt:
            proc.kill()
            proc.wait()
            raise
        code = proc.returncode
        tail = _tail(out, err)
    return code, tail


def _tail(*streams, limit: int = 4000) -> str:
    chunks: list[str] = []
    for stream in streams:
        stream.seek(0)
        text = stream.read().decode("utf-8", "replace").strip()
        if text:
            chunks.append(text)
    return chr(10).join(chunks)[-limit:]


def _failure(code: int, tail: str, payload: Path) -> RomToolError:
    lower = tail.lower()
    if "target not stored" in lower:
        return RomToolError(
            f"payload.bin inside {payload.name} is compressed and cannot be read in place;"
            + chr(10) + "  fix: extract payload.bin from the zip first (7z x <zip> payload.bin), then dump that file"
        )
    if "cr au" in lower or "crcr" in lower or "assert magic" in lower:
        return RomToolError(f"{payload.name} is not a payload.bin (no CrAU header)")
    if "modulenotfounderror" in lower or "no module named" in lower:
        return RomToolError(f"payload_dumper is not importable by {sys.executable or 'python'}")
    detail = (chr(10) + "  " + tail.replace(chr(10), chr(10) + "  ")) if tail else ""
    return RomToolError(f"payload extraction failed (payload_dumper exit {code}){detail}")


class _Progress:
    """Reports how far the images on disk have grown, for runs without a console."""

    def __init__(self, out: Path, sizes: dict[str, int], log: logging.Logger) -> None:
        self.out = out
        self.sizes = sizes
        self.log = log
        self.total = sum(sizes.values())
        self.next_at = time.monotonic() + PROGRESS_INTERVAL

    def __call__(self) -> None:
        now = time.monotonic()
        if now < self.next_at:
            return
        self.next_at = now + PROGRESS_INTERVAL
        got = 0
        done = 0
        for name, want in self.sizes.items():
            try:
                size = (self.out / (name + ".img")).stat().st_size
            except OSError:
                size = 0
            if want and size >= want:
                done += 1
                size = want
            got += size
        self.log.info("payload: %d/%d images, %s of %s", done, len(self.sizes), human_size(got), human_size(self.total))


class PayloadBackend:
    """kind='payload': extract the partition images next to the project root.

    Images land in project_root rather than in the partition tree, so the normal
    unpack pass picks them up as separate partitions afterwards.
    """

    kind = "payload"

    def detect(self, path) -> bool:
        try:
            with Path(path).open("rb") as fh:
                return fh.read(4) == PAYLOAD_MAGIC
        except OSError:
            return False

    def unpack(self, ctx: UnpackContext) -> None:
        log = ctx.log
        if ctx.dry_run:
            log.info("dry-run: would extract %s into %s", ctx.image.name, ctx.project_root)
            return
        rows = _manifest(ctx.image, log)
        names = [row["partition_name"] for row in rows]
        sizes = {row["partition_name"]: int(row.get("size_in_bytes") or 0) for row in rows}
        _extract(ctx.image, ctx.project_root, names, sizes, log)
        for name in names:
            image = ctx.project_root / (name + ".img")
            log.debug("payload: %s -> %s", image.name, detect_kind(image))
        ctx.write_info("payload", source=ctx.image.name, partitions=",".join(names))

    def repack(self, ctx: RepackContext) -> list[Path]:
        raise RomToolError(
            "payload repack is out of scope: an OTA payload.bin carries per-operation"
            + chr(10) + "  hashes, signatures and incremental patch data this build does not produce."
            + chr(10) + "  Repack the partitions to images and ship a super.img instead."
        )


backend = register(PayloadBackend())
