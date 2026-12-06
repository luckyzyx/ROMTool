"""erofs backend: unpack with erofs-rs, repack with mkfs.erofs.

erofs-rs derives both metadata files from the image while unpacking (inode
uid/gid/mode plus the security.selinux xattr), and mkfs.erofs re-applies them
with --fs-config-file/--file-contexts, so no separate fspatch step is needed:
verified by building a tree with uid 1000 / gid 2000 / mode 0750 and reading the
result back from the packed image.

Path convention of both files (matches real ColorOS partitions and the old
tool's output): every non-root entry carries the mount point as its first path
component, e.g. `my_carrier/app 0 0 0755` and `/my_carrier/app u:object_r:...`;
the root inode stays `/`. mkfs.erofs resolves an inode as
`<mount point>/<path inside the tree>`, so the mount point recorded in _info
must equal that prefix.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import struct
from pathlib import Path

from ..context import RepackContext, UnpackContext
from ..errors import RomToolError, ExternalToolFailed
from . import register

EROFS_MAGIC = 0xE0F5E1E2
SUPER_OFFSET = 1024
SUPER_HEAD_LEN = 13
MIN_BLKSZBITS = 10
MAX_BLKSZBITS = 16

# 2009-01-01: the AOSP reproducible build epoch.
BUILD_TIMESTAMP = 1230768000

# erofs-rs escapes these in file_contexts regexes (src/android_cfg.rs:14-27).
_REGEX_ESCAPES = set(".+[]*()?^${}|")


class ErofsBackend:
    kind = "erofs"

    def detect(self, path) -> bool:
        """Cheap magic check; the same superblock field romtool/image.py reads."""
        try:
            with open(path, "rb") as fh:
                fh.seek(SUPER_OFFSET)
                head = fh.read(SUPER_HEAD_LEN)
        except OSError:
            return False
        if len(head) < SUPER_HEAD_LEN:
            return False
        if struct.unpack_from("<I", head, 0)[0] != EROFS_MAGIC:
            return False
        return MIN_BLKSZBITS <= head[12] <= MAX_BLKSZBITS

    def unpack(self, ctx: UnpackContext) -> None:
        block_size = self._block_size(ctx.image)
        if ctx.dry_run:
            ctx.log.info("[dry-run] would unpack %s into %s", ctx.image.name, ctx.tree_dir)
            return
        pcluster_size = self._pcluster_size(ctx, block_size)
        stage = ctx.project_root / f".{ctx.name}.erofs-unpack"
        _rmtree(stage)
        stage.mkdir(parents=True)
        try:
            ctx.tools.run(
                "erofs-rs",
                [
                    "unpack",
                    str(ctx.image.resolve()),
                    "-o",
                    str(stage.resolve()),
                    "--symlink-mode",
                    "cygwin",
                    "--overwrite",
                    "--quiet",
                ],
            )
            stem = ctx.image.stem
            tree = stage / stem
            fs_config = stage / "config" / f"{stem}_fs_config"
            file_contexts = stage / "config" / f"{stem}_file_contexts"
            if not tree.is_dir():
                raise RomToolError(f"erofs-rs unpack produced no {tree.name}/ tree for {ctx.image.name}")
            for path in (fs_config, file_contexts):
                if not path.is_file():
                    raise RomToolError(f"erofs-rs unpack produced no {path.name} for {ctx.image.name}")
            _rmtree(ctx.tree_dir)
            shutil.move(str(tree), str(ctx.tree_dir))
            ctx.config_dir.mkdir(parents=True, exist_ok=True)
            fs_config_text = _reprefix_fs_config(
                fs_config.read_text(encoding="utf-8", errors="replace"), stem, ctx.name
            )
            contexts_text = _reprefix_file_contexts(
                file_contexts.read_text(encoding="utf-8", errors="replace"), stem, ctx.name
            )
            _write_text(ctx.fs_config_path, fs_config_text)
            _write_text(ctx.file_contexts_path, contexts_text)
            entries = sum(1 for line in fs_config_text.splitlines() if line.strip())
        finally:
            _rmtree(stage)
        size = ctx.image.stat().st_size
        ctx.log.info("erofs: %d fs_config entries, block size %d, size %d", entries, block_size, size)
        ctx.write_info(
            "erofs",
            block_size=block_size,
            mount_point=ctx.name,
            pcluster_size=pcluster_size or None,
            size=size,
        )

    def repack(self, ctx: RepackContext) -> list[Path]:
        out = ctx.out_dir / f"{ctx.name}.img"
        mount_point = (ctx.info.get("mount_point") or ctx.name).strip("/") or ctx.name
        block_size = _block_size_arg(ctx.info.get("block_size", ""))
        if ctx.dry_run:
            ctx.log.info("[dry-run] would build %s", out)
            return []
        args = _compress_args(ctx.compress, ctx.compress_level)
        if args:
            args += _pcluster_args(ctx.info.get("pcluster_size", ""), block_size)
        args += ["-T", str(BUILD_TIMESTAMP)]
        if block_size:
            args += ["-b", block_size]
        args += [
            f"--mount-point=/{mount_point}",
            f"--fs-config-file={ctx.fs_config_path.resolve()}",
            f"--file-contexts={ctx.file_contexts_path.resolve()}",
            str(out.resolve()),
            str(ctx.tree_dir.resolve()),
        ]
        ctx.out_dir.mkdir(parents=True, exist_ok=True)
        ctx.tools.run("mkfs.erofs", args)
        if not out.is_file() or out.stat().st_size == 0:
            raise RomToolError(f"mkfs.erofs did not produce {out}")
        built = out.stat().st_size
        ctx.log.info("erofs: built %s (%d bytes)", out.name, built)
        _keep_size(ctx, out, built)
        return [out]

    @staticmethod
    def _pcluster_size(ctx: UnpackContext, block_size: int) -> int:
        """Physical cluster size of the source image, in bytes (0 when uncompressed).

        mkfs.erofs defaults to one block per cluster, which packs noticeably worse
        than the source: rebuilding a 8,118,272 B product image that way overflowed
        it by 479,232 B, while the image's own 16 KiB clusters came out 163,840 B
        smaller. The size is a property of the image, so it is recorded, not guessed.
        """
        try:
            result = ctx.tools.run("erofs-rs", ["info", str(ctx.image.resolve()), "--json"])
            geometry = json.loads(result.stdout or "{}").get("compr_configs") or {}
            blks = int(geometry.get("lz4_max_pclusterblks") or 0)
        except (ExternalToolFailed, ValueError, TypeError, AttributeError) as exc:
            ctx.log.warning("erofs: cannot read compression geometry of %s (%s)", ctx.image.name, exc)
            return 0
        return block_size * blks if blks > 1 else 0

    @staticmethod
    def _block_size(image: Path) -> int:
        try:
            with open(image, "rb") as fh:
                fh.seek(SUPER_OFFSET)
                head = fh.read(SUPER_HEAD_LEN)
        except OSError as exc:
            raise RomToolError(f"{image.name}: cannot read erofs superblock: {exc}") from exc
        if len(head) < SUPER_HEAD_LEN or struct.unpack_from("<I", head, 0)[0] != EROFS_MAGIC:
            raise RomToolError(f"{image.name}: no erofs superblock at offset {SUPER_OFFSET}")
        bits = head[12]
        if not MIN_BLKSZBITS <= bits <= MAX_BLKSZBITS:
            raise RomToolError(f"{image.name}: implausible erofs blkszbits {bits}")
        return 1 << bits


def _block_size_arg(raw: str) -> str:
    """mkfs.erofs -b: only a sane power-of-two block size is passed through."""
    value = (raw or "").strip()
    if not value.isdigit():
        return ""
    size = int(value)
    if size < 1024 or size > 65536 or size & (size - 1):
        return ""
    return value


def _pcluster_args(raw: str, block_size: str) -> list[str]:
    """-C <bytes>: only a recorded cluster size that mkfs.erofs will accept."""
    value = (raw or "").strip()
    base = int(block_size) if block_size.isdigit() else 4096
    if not value.isdigit():
        return []
    size = int(value)
    if size <= base or size % base:
        return []
    return ["-C", value]


def _compress_args(algo: str, level: int) -> list[str]:
    """-z<type>,<level>: the syntax mkfs.erofs 1.6 wants."""
    name = (algo or "").strip().lower()
    if not name or name == "none":
        return []
    return ["-z" + (f"{name},{level}" if level else name)]


def _keep_size(ctx: RepackContext, out: Path, built: int) -> None:
    """Pad the rebuild back to the partition length recorded when unpacking.

    LP partitions are sliced at a fixed length, so a shorter image would shift every
    following partition in the rebuilt super; the original length is a property of
    the source image and is recorded in _info, not guessed here.
    """
    raw = (ctx.info.get("size") or "").strip()
    if not raw.isdigit():
        return
    size = int(raw)
    if built == size:
        return
    if built > size:
        ctx.log.warning("erofs: %s grew to %d bytes (partition was %d)", out.name, built, size)
        return
    with open(out, "r+b") as fh:
        fh.seek(size - 1)
        fh.write(b"\x00")
    ctx.log.info("erofs: padded %s to %d bytes (partition length)", out.name, size)


def _reprefix_fs_config(text: str, old: str, new: str) -> str:
    """Rewrite the mount-point prefix; the root entry `/` has none to rewrite."""
    if old == new:
        return text
    out: list[str] = []
    for line in text.splitlines():
        path, sep, rest = line.partition(" ")
        if sep and (path == old or path.startswith(old + "/")):
            path = new + path[len(old):]
        out.append(f"{path} {rest}" if sep else line)
    return "\n".join(out) + "\n"


def _reprefix_file_contexts(text: str, old: str, new: str) -> str:
    """Rewrite `/<mount point>` in every regex, already backslash-escaped by erofs-rs."""
    if old == new:
        return text
    old_root = "/" + _escape(old)
    new_root = "/" + _escape(new)
    out: list[str] = []
    for line in text.splitlines():
        if line.startswith(old_root) and line[len(old_root):len(old_root) + 1] in ("", "/", "("):
            line = new_root + line[len(old_root):]
        out.append(line)
    return "\n".join(out) + "\n"


def _escape(text: str) -> str:
    return "".join("\\" + ch if ch in _REGEX_ESCAPES else ch for ch in text)


def _write_text(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(path)


def _rmtree(path: Path) -> None:
    """Delete a tree even when cygwin left read-only/system-attributed entries."""
    if not path.exists():
        return

    def _reset(func, target, exc) -> None:
        try:
            os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
            func(target)
        except OSError:
            raise exc

    shutil.rmtree(path, onexc=_reset)


backend = register(ErofsBackend())
