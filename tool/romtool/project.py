"""Project layout, compatible with the original tool.

A project is a directory named by the user, with an RT_ prefix. Inside:
  <name>/<partition>/            unpacked tree
  <name>/config/<p>_info         first line is the image kind
  <name>/config/<p>_fs_config    uid gid mode lines, AOSP format
  <name>/config/<p>_file_contexts SELinux file contexts
  <name>/out/                    repack output
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from .context import PartitionState
from .errors import RomToolError, MetadataMissing
from .log import get as get_log

RESERVED_DIRS = {"config", "out", "configs", "logs"}
BAD_NAME_CHARS = re.compile(r'[\\/:*?"<>|]')


class Project:
    def __init__(self, root: Path) -> None:
        self.root = root

    @property
    def name(self) -> str:
        return self.root.name

    @property
    def config_dir(self) -> Path:
        return self.root / "config"

    @property
    def out_dir(self) -> Path:
        return self.root / "out"

    @classmethod
    def create(cls, parent: Path, name: str) -> "Project":
        _check_name(name)
        root = parent / name
        if root.exists():
            raise RomToolError(f"project already exists: {root}")
        (root / "config").mkdir(parents=True)
        (root / "out").mkdir(parents=True)
        return cls(root)

    @classmethod
    def open(cls, root: Path) -> "Project":
        if not root.is_dir():
            raise RomToolError(f"no such project directory: {root}")
        if not (root / "config").is_dir():
            (root / "config").mkdir(parents=True)
        return cls(root)

    def write_info(self, name: str, kind: str, **extra: object) -> Path:
        """Line 1 is the kind (the old layout), then optional key=value facts."""
        if not name or name in (".", ".."):
            raise RomToolError(f"bad partition name: {name!r}")
        self.config_dir.mkdir(parents=True, exist_ok=True)
        path = self.config_dir / f"{name}_info"
        lines = [kind.strip()]
        for key in sorted(extra):
            value = extra[key]
            if value is None or value == "":
                continue
            lines.append(f"{key}={value}")
        tmp = path.with_suffix(path.suffix + ".part")
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        tmp.replace(path)
        return path

    def read_info(self, name: str) -> str | None:
        path = self.config_dir / f"{name}_info"
        if not path.is_file():
            return None
        text = path.read_text(encoding="utf-8", errors="replace").strip()
        return text.splitlines()[0].strip() if text else None

    def read_info_fields(self, name: str) -> dict[str, str]:
        """Everything after line 1 of <name>_info, as key=value pairs."""
        path = self.config_dir / f"{name}_info"
        fields: dict[str, str] = {}
        if not path.is_file():
            return fields
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        for line in lines[1:]:
            key, sep, value = line.partition("=")
            if sep and key.strip():
                fields[key.strip()] = value.strip()
        return fields

    def partitions(self) -> list[PartitionState]:
        """Repack candidates: config/<name>_info entries whose tree exists."""
        found: list[PartitionState] = []
        if not self.config_dir.is_dir():
            return found
        for info in sorted(self.config_dir.glob("*_info")):
            name = info.name[: -len("_info")]
            kind = self.read_info(name)
            if not kind:
                continue
            tree = self.root / name
            found.append(PartitionState(name=name, kind=kind, tree_dir=tree, info_path=info))
        return found

    def require_metadata(self, name: str) -> tuple[Path, Path]:
        fs_config = self.config_dir / f"{name}_fs_config"
        file_contexts = self.config_dir / f"{name}_file_contexts"
        missing = [p.name for p in (fs_config, file_contexts) if not p.is_file()]
        if missing:
            raise MetadataMissing(
                f"partition '{name}' cannot be repacked: missing " + ", ".join(missing),
            )
        return fs_config, file_contexts

    def ensure_out_dir(self) -> Path:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        return self.out_dir

    def disk_free(self) -> int:
        return shutil.disk_usage(str(self.root)).free


def _check_name(name: str) -> None:
    if not name.strip():
        raise RomToolError("project name cannot be empty")
    if BAD_NAME_CHARS.search(name):
        raise RomToolError(f"project name contains illegal characters: {name!r}")
    if name.strip(". ") != name or name in (".", ".."):
        raise RomToolError(f"illegal project name: {name!r}")


ROMS_DIR = "roms"


def data_root(install_root: Path) -> Path:
    """Where projects and ROMs live: the roms/ sibling of the install root, else the root.

    Keeping data out of the tool directory is what stops a mistaken delete from
    taking the binaries with it, so the sibling wins as soon as it exists.
    """
    sibling = install_root.parent / ROMS_DIR
    return sibling if sibling.is_dir() else install_root


PREFIX = "RT"


def project_name(name: str) -> str:
    """Prefix a new project name with RT_; a name that already carries it is kept."""
    clean = name.strip()
    if not clean:
        raise RomToolError("project name cannot be empty")
    return clean if clean.upper().startswith(PREFIX) else f"{PREFIX}_{clean}"


def list_projects(parent: Path) -> list[Path]:
    """Projects are RT_* directories holding a config/ subdir.

    Any directory can still be opened by path; only the automatic listing is filtered,
    so a decomposed ROM dumped in place does not show up as a project.
    """
    if not parent.is_dir():
        return []
    return sorted(
        p for p in parent.iterdir()
        if p.is_dir() and p.name.upper().startswith(PREFIX) and (p / "config").is_dir()
    )


def usage(root: Path) -> tuple[int, int]:
    """(files, bytes) below a directory; symlinks are counted as links, never followed."""
    files = 0
    total = 0
    for path in Path(root).rglob("*"):
        try:
            if path.is_symlink() or not path.is_file():
                continue
            files += 1
            total += path.stat().st_size
        except OSError:
            continue
    return files, total


def delete_project(project: Project, install_root: Path) -> tuple[int, int]:
    """Remove a project directory once it is proven to be one, and not an ancestor of the tool."""
    log = get_log()
    root = project.root.resolve()
    install = Path(install_root).resolve()
    if not root.is_dir():
        raise RomToolError(f"no such project directory: {project.root}")
    if len(root.parts) <= 2:
        raise RomToolError(f"refusing to delete {root}: that is a drive root or a top level directory")
    if root == install or install.is_relative_to(root):
        raise RomToolError(f"refusing to delete {root}: the tool itself lives under it ({install})")
    if not (root / "config").is_dir():
        raise RomToolError(f"refusing to delete {root}: no config/ inside, so it is not a project")
    files, total = usage(root)
    log.info("deleting %s", root)
    try:
        shutil.rmtree(root)
    except OSError as exc:
        raise RomToolError(f"could not delete {root}: {exc}") from None
    return files, total
