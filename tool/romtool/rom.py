"""Extract a ROM archive into a project - menu entry [55]."""

from __future__ import annotations

import collections
import re
from pathlib import Path

from .errors import RomToolError, ExternalToolFailed
from .progress import Progress
from .image import human_size
from .log import get as get_log
from .project import RESERVED_DIRS, Project
from .tools import Toolbox

ARCHIVE_SUFFIXES = {".zip", ".7z", ".tar", ".tgz", ".gz", ".xz", ".bz2"}
PERCENT = re.compile(r"(\d{1,3})%")


def archives(*folders: Path) -> list[Path]:
    """ROM archives in the given directories, shallow, like a root *.zip scan.

    Several directories because ROMs are dropped next to the tool while projects live
    under the data root; both are scanned shallowly, first folder wins on duplicates.
    """
    seen: dict[Path, Path] = {}
    for folder in folders:
        if not folder.is_dir():
            continue
        for path in folder.iterdir():
            if path.is_file() and path.suffix.lower() in ARCHIVE_SUFFIXES:
                seen.setdefault(path.resolve(), path)
    return sorted(seen.values(), key=lambda p: p.name.lower())


def extract_rom(tools: Toolbox, archive: Path, project: Project, overwrite: bool = False) -> list[str]:
    """Unpack <archive> into the project root; returns the top level entries it left."""
    log = get_log()
    archive = Path(archive)
    if not archive.is_file():
        raise RomToolError(f"no such ROM archive: {archive}")
    size = archive.stat().st_size
    project.root.mkdir(parents=True, exist_ok=True)
    existing = sorted(p.name for p in project.root.iterdir() if p.name not in RESERVED_DIRS)
    if existing and not overwrite:
        raise RomToolError(
            f"{project.root} already holds {', '.join(existing[:3])}; pass --force to extract on top"
        )
    free = project.disk_free()
    if free < size:
        raise RomToolError(
            f"not enough space under {project.root}: {human_size(free)} free, {human_size(size)} archive"
        )
    log.info("rom: %s -> %s (%s)", archive.name, project.root, human_size(size))
    _extract_archive(tools, archive, project)
    produced = sorted(p.name for p in project.root.iterdir() if p.name not in RESERVED_DIRS)
    shown = ", ".join(produced[:6]) + ("..." if len(produced) > 6 else "")
    log.info("rom: %d entries: %s", len(produced), shown or "(none)")
    _hint(project, log)
    return produced


def _extract_archive(tools: Toolbox, archive: Path, project: Project) -> None:
    """Let 7-Zip do the work and its percentages drive the progress line."""
    bar = Progress("rom", 100, "%")
    tail: collections.deque[str] = collections.deque(maxlen=20)
    proc = tools.stream("7za", ["x", str(archive), f"-o{project.root}", "-y", "-bsp1"])
    assert proc.stdout is not None
    try:
        for line in proc.stdout:
            tail.append(line.rstrip())
            found = PERCENT.findall(line)
            if found:
                bar.update(float(found[-1]))
        code = proc.wait()
        if code == 0:
            bar.update(100.0)
    finally:
        bar.close()
    if code != 0:
        raise ExternalToolFailed("7za", code, chr(10).join(tail))


def _hint(project: Project, log) -> None:
    """Say what the next step is, so a freshly extracted ROM is not a dead end."""
    if (project.root / "payload.bin").is_file():
        log.info("rom: payload.bin -> 工程菜单 [3] 提取分区，或 romtool payload")
    images = sorted(p.name for p in project.root.glob("*.img"))
    if images:
        log.info("rom: %d images at the top level -> 工程菜单 [1] 分解", len(images))
