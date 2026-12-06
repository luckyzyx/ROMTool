"""Manifest-driven access to external binaries.

Every external program is named here and resolves to one path, so a missing or
stale tool fails once with a clear message instead of halfway through an unpack.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .errors import RomToolError, ExternalToolFailed, ToolMissing
from .log import get as get_log


@dataclass(frozen=True)
class ToolEntry:
    name: str
    path: Path
    version: str
    source: str = ""
    license: str = ""
    sha256: str = ""


class Toolbox:
    """Resolves binary names to files under the repo's runtime/bin directory."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.bin_dir = Path(os.environ.get("ROMTOOL_TOOLS_DIR", root / "runtime" / "bin"))
        self.manifest_path = root / "runtime" / "tools.json"
        self._entries: dict[str, ToolEntry] = {}
        self._load()

    def _load(self) -> None:
        if not self.manifest_path.is_file():
            raise ToolMissing(f"tool manifest not found: {self.manifest_path}")
        raw = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        for name, item in raw.get("tools", {}).items():
            path = self.bin_dir / item["file"]
            self._entries[name] = ToolEntry(
                name=name,
                path=path,
                version=item.get("version", ""),
                source=item.get("source", ""),
                license=item.get("license", ""),
                sha256=item.get("sha256", ""),
            )

    def __len__(self) -> int:
        return len(self._entries)

    def entry(self, name: str) -> ToolEntry:
        try:
            return self._entries[name]
        except KeyError:
            raise ToolMissing(f"unknown tool '{name}' (not in runtime/tools.json)") from None

    def get(self, name: str, required: bool = True) -> Path | None:
        item = self.entry(name)
        if not item.path.is_file():
            if not required:
                return None
            raise ToolMissing(
                f"required binary missing: {item.path}\n"
                f"  fix: put the file back under {self.bin_dir} (see runtime/tools.json)"
            )
        return item.path

    def verify(self) -> list[str]:
        """Return human-readable problems; empty list means every declared tool is present and hashed."""
        problems: list[str] = []
        for name, item in sorted(self._entries.items()):
            if not item.path.is_file():
                problems.append(f"missing: {name} -> {item.path}")
                continue
            if item.sha256:
                digest = hashlib.sha256(item.path.read_bytes()).hexdigest()
                if digest != item.sha256:
                    problems.append(f"hash mismatch: {name} (expected {item.sha256[:12]}, got {digest[:12]})")
        return problems

    def stream(self, name: str, args: list[str], cwd: Path | None = None) -> subprocess.Popen[str]:
        """Start a tool with stdout+stderr piped as text, for callers that parse progress."""
        exe = self.get(name)
        env = dict(os.environ)
        env.setdefault("CYGWIN", "nodosfilewarning")
        shown = " ".join([name, *[a if " " not in a else f'"{a}"' for a in args]])
        get_log().debug("exec: %s", shown)
        try:
            return subprocess.Popen(
                [str(exe), *args],
                cwd=str(cwd) if cwd else None,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
        except FileNotFoundError:
            raise ToolMissing(f"cannot execute {exe}") from None

    def run(
        self,
        name: str,
        args: list[str],
        cwd: Path | None = None,
        check: bool = True,
        env_extra: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Run a declared tool. Never shells out: argument lists are passed as-is."""
        exe = self.get(name)
        log = get_log()
        env = dict(os.environ)
        env.setdefault("CYGWIN", "nodosfilewarning")
        if env_extra:
            env.update(env_extra)
        shown = " ".join([name, *[a if " " not in a else f'"{a}"' for a in args]])
        log.debug("exec: %s", shown)
        try:
            proc = subprocess.run(
                [str(exe), *args],
                cwd=str(cwd) if cwd else None,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
        except FileNotFoundError:
            raise ToolMissing(f"cannot execute {exe}") from None
        except subprocess.TimeoutExpired:
            raise ExternalToolFailed(name, -1, f"timed out after {timeout}s") from None
        tail = _tail(proc)
        if tail:
            log.debug("%s output:\n%s", name, tail)
        if check and proc.returncode != 0:
            raise ExternalToolFailed(name, proc.returncode, tail)
        return proc


def _tail(proc: subprocess.CompletedProcess[str], lines: int = 12) -> str:
    chunks: list[str] = []
    for stream in (proc.stdout or "", proc.stderr or ""):
        text = stream.strip()
        if text:
            chunks.append(text)
    if not chunks:
        return ""
    joined = "\n".join(chunks).splitlines()
    return "\n".join(joined[-lines:])


def find_root(start: Path | None = None) -> Path:
    """Locate the install root by walking up for runtime/tools.json."""
    here = (start or Path(__file__).resolve().parent).resolve()
    for candidate in (here, *here.parents):
        if (candidate / "runtime" / "tools.json").is_file():
            return candidate
    raise RomToolError("cannot locate install root (runtime/tools.json not found above " + str(here) + ")")
