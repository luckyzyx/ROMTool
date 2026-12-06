"""Frozen data passed to every backend. Backends never guess paths."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from .tools import Toolbox


@dataclass(frozen=True)
class UnpackContext:
    image: Path
    name: str
    tree_dir: Path
    config_dir: Path
    project_root: Path
    tools: Toolbox
    log: logging.Logger
    dry_run: bool = False
    # "dat" / "br" when the image arrived inside a container; repack restores it
    wrapper: str = ""

    @property
    def info_path(self) -> Path:
        return self.config_dir / f"{self.name}_info"

    @property
    def fs_config_path(self) -> Path:
        return self.config_dir / f"{self.name}_fs_config"

    @property
    def file_contexts_path(self) -> Path:
        return self.config_dir / f"{self.name}_file_contexts"

    def write_info(self, kind: str, **fields: object) -> Path:
        """Write config/<name>_info: kind on line 1, then key=value facts."""
        self.config_dir.mkdir(parents=True, exist_ok=True)
        if self.wrapper:
            fields = {"wrapper": self.wrapper, **fields}
        lines = [kind.strip()]
        for key in sorted(fields):
            value = fields[key]
            if value is None or value == "":
                continue
            lines.append(f"{key}={value}")
        path = self.info_path
        tmp = path.with_suffix(path.suffix + ".part")
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        tmp.replace(path)
        return path


@dataclass(frozen=True)
class RepackContext:
    name: str
    kind: str
    tree_dir: Path
    config_dir: Path
    project_root: Path
    out_dir: Path
    tools: Toolbox
    log: logging.Logger
    dry_run: bool = False
    compress: str = "lz4hc"
    compress_level: int = 8
    # everything after line 1 of config/<name>_info, e.g. block_size / mount_point
    info: dict[str, str] = field(default_factory=dict)

    @property
    def fs_config_path(self) -> Path:
        return self.config_dir / f"{self.name}_fs_config"

    @property
    def file_contexts_path(self) -> Path:
        return self.config_dir / f"{self.name}_file_contexts"


@dataclass(frozen=True)
class PartitionState:
    """One repack candidate discovered on disk."""

    name: str
    kind: str
    tree_dir: Path
    info_path: Path
