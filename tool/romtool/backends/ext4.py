"""ext4 backend: unpack with debugfs, repack with mke2fs + e2fsdroid.

Unpack reads the superblock directly (block size, size, mount point), extracts
the tree with ``debugfs rdump`` and rebuilds the AOSP config trio from a
``debugfs -R 'ls -l -p'`` walk plus ``ea_list`` for the SELinux labels.
Repack sizes the image from the tree, runs mke2fs and lets e2fsdroid apply
uid/gid/mode/xattrs from ``config/<p>_fs_config`` and ``config/<p>_file_contexts``.

Note: runtime/bin/e2fs/e2fstool.exe 1.0.0 fails in this environment with
``Invalid argument while opening file`` (EINVAL) on every image, so the
debugfs walk is the primary path, not a fallback of last resort.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import struct
import tempfile
from pathlib import Path

from ..context import RepackContext, UnpackContext
from ..errors import RomToolError, ExternalToolFailed
from . import register

# Fixes mtime/ctime and the AOSP build epoch (2009-01-01).
BUILD_TIMESTAMP = 1230768000
EXT4_MAGIC = 0xEF53
SUPERBLOCK_OFFSET = 1024
DEFAULT_BLOCK_SIZE = 4096
DEFAULT_INODE_SIZE = 256
MAX_LABEL = 16
INCOMPAT_64BIT = 0x80

_REGEX_META = re.compile(r"([.^$*+?()\[\]{}|\\])")
_DIR_MODE = 0o040000
_REG_MODE = 0o100000
_LNK_MODE = 0o120000


def _superblock(image: Path) -> dict[str, object]:
    with image.open("rb") as fh:
        fh.seek(SUPERBLOCK_OFFSET)
        sb = fh.read(1024)
    if len(sb) < 264:
        raise RomToolError(f"{image.name}: too small to hold an ext4 superblock")
    if struct.unpack_from("<H", sb, 56)[0] != EXT4_MAGIC:
        raise RomToolError(f"{image.name}: ext4 magic missing at 1080")
    log_block = struct.unpack_from("<I", sb, 24)[0]
    if not 0 <= log_block <= 6:
        raise RomToolError(f"{image.name}: implausible block size exponent {log_block}")
    block_size = 1024 << log_block
    blocks = struct.unpack_from("<I", sb, 4)[0]
    if struct.unpack_from("<I", sb, 96)[0] & INCOMPAT_64BIT:
        blocks |= struct.unpack_from("<I", sb, 0x150)[0] << 32
    inode_size = struct.unpack_from("<H", sb, 88)[0] or DEFAULT_INODE_SIZE
    last_mounted = sb[0x88:0xC8].split(b"\0")[0].decode("utf-8", "replace")
    return {
        "block_size": block_size,
        "blocks": blocks,
        "size": blocks * block_size,
        "inode_size": inode_size,
        "last_mounted": last_mounted.strip(),
    }


class _Entry:
    __slots__ = ("path", "mode", "uid", "gid")

    def __init__(self, path: str, mode: int, uid: int, gid: int) -> None:
        self.path = path
        self.mode = mode
        self.uid = uid
        self.gid = gid

    @property
    def is_dir(self) -> bool:
        return self.mode & 0o170000 == _DIR_MODE

    @property
    def is_regular(self) -> bool:
        return self.mode & 0o170000 == _REG_MODE


def _p(path) -> str:
    """The bundled e2fs tools are cygwin builds: hand them cygwin paths, not C:\\... ones.

    e2fsdroid resolves its -f directory against the current directory unless the
    path starts with "/", which turns E:/x into <cwd>/E:/x and fails.
    """
    text = Path(path).resolve().as_posix()
    match = re.match(r"^([A-Za-z]):/(.*)$", text)
    if match:
        return f"/cygdrive/{match.group(1).lower()}/{match.group(2)}"
    return text


def _run_script(ctx_tools, image: Path, commands: list[str], what: str, write: bool = False) -> str:
    """Feed a batch of debugfs commands through one process, return its stdout."""
    if not commands:
        return ""
    with tempfile.TemporaryDirectory(prefix="romtool-ext4-") as tmp:
        script = Path(tmp) / "debugfs.cmds"
        script.write_text("\n".join(commands) + "\n", encoding="utf-8")
        flags = ["-w"] if write else []
        proc = ctx_tools.run("debugfs", flags + ["-f", _p(script), _p(image)], check=False)
    if proc.returncode not in (0, 1):
        raise ExternalToolFailed("debugfs", proc.returncode, what)
    text = proc.stdout or ""
    if "debugfs: " not in text and proc.stderr:
        raise ExternalToolFailed("debugfs", proc.returncode, proc.stderr.strip()[-800:])
    return text


def _parse_ls(text: str) -> dict[str, list[_Entry]]:
    """Parse ``ls -l -p`` output: /<inode>/<mode>/<uid>/<gid>/<name>/<size>/."""
    listing: dict[str, list[_Entry]] = {}
    current: str | None = None
    for line in text.splitlines():
        if line.startswith("debugfs: "):
            command = line[len("debugfs: "):].strip()
            current = command[len("ls -l -p "):].strip() if command.startswith("ls -l -p ") else None
            if current is not None:
                listing.setdefault(current, [])
            continue
        if current is None or not line.startswith("/"):
            continue
        parts = line.split("/")
        if len(parts) < 6 or parts[1] == "0":
            continue
        try:
            mode = int(parts[2], 8)
            uid = int(parts[3])
            gid = int(parts[4])
        except ValueError:
            continue
        name = "/".join(parts[5:-2]) if len(parts) > 6 else parts[5]
        if not name:
            continue
        listing[current].append(_Entry(name, mode, uid, gid))
    return listing


def _walk(tools, image: Path) -> tuple[_Entry, list[_Entry]]:
    """Breadth-first inode walk; returns (root entry, every other entry)."""
    root: _Entry | None = None
    entries: list[_Entry] = []
    seen: set[str] = set()
    frontier = ["/"]
    while frontier:
        text = _run_script(tools, image, [f"ls -l -p {d}" for d in frontier], "listing directories")
        listing = _parse_ls(text)
        nxt: list[str] = []
        for directory in frontier:
            for item in listing.get(directory, []):
                if item.path == ".":
                    if directory == "/":
                        root = item
                    continue
                if item.path == "..":
                    continue
                path = ("/" + item.path) if directory == "/" else f"{directory}/{item.path}"
                if path in seen:
                    continue
                seen.add(path)
                entries.append(_Entry(path, item.mode, item.uid, item.gid))
                if item.is_dir:
                    nxt.append(path)
        frontier = nxt
    if root is None:
        raise RomToolError(f"{image.name}: debugfs listed no root inode")
    entries.sort(key=lambda e: e.path)
    return root, entries


def _unquote(value: str) -> str:
    value = value.replace('\\"', '"').replace("\\\\", "\\")
    return value.split("\\000")[0]


_EA_LINE = re.compile(r'^\s*(\S+)\s+\(\d+\)\s+=\s+"(.*)"\s*$')


def _read_selinux(tools, image: Path, paths: list[str]) -> dict[str, str]:
    """security.selinux per path, one debugfs run, keyed by full in-image path."""
    text = _run_script(tools, image, [f"ea_list {p}" for p in paths], "reading xattrs")
    labels: dict[str, str] = {}
    current: str | None = None
    for line in text.splitlines():
        if line.startswith("debugfs: "):
            command = line[len("debugfs: "):].strip()
            current = command[len("ea_list "):].strip() if command.startswith("ea_list ") else None
            continue
        if current is None:
            continue
        match = _EA_LINE.match(line)
        if match and match.group(1) == "security.selinux":
            labels[current] = _unquote(match.group(2))
    return labels


def _escape_regex(path: str) -> str:
    return _REGEX_META.sub(r"\\\1", path)


def _mount_path(mount: str, rel: str) -> str:
    mount = "/" + mount.strip("/")
    return mount + rel


def _write_lines(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(path)


def _count_extracted(tree: Path) -> int:
    """Regular files actually written to disk (symlinks excluded)."""
    total = 0
    for dirpath, _dirnames, filenames in os.walk(tree):
        for name in filenames:
            try:
                st = os.stat(os.path.join(dirpath, name), follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                total += 1
    return total


def _estimate(tree: Path, block_size: int, inode_size: int) -> tuple[int, int, int]:
    """Return (blocks, inodes, bytes-of-file-data) for the tree."""
    files = dirs = 0
    data = 0
    for dirpath, dirnames, filenames in os.walk(tree):
        dirs += 1 + len(dirnames)
        for name in filenames:
            try:
                st = os.stat(os.path.join(dirpath, name), follow_symlinks=False)
            except OSError:
                continue
            files += 1  # symlinks and device nodes still take an inode
            if stat.S_ISREG(st.st_mode):
                data += (st.st_size + block_size - 1) // block_size * block_size
    inodes = files + dirs + 64
    meta = -(-inodes * inode_size // block_size)
    blocks = -(-(data * 110 // 100) // block_size) + dirs + meta + 256
    return max(blocks, 2048), inodes, data


class Ext4Backend:
    kind = "ext4"

    def detect(self, path) -> bool:
        try:
            with Path(path).open("rb") as fh:
                fh.seek(1080)
                magic = fh.read(2)
        except OSError:
            return False
        return len(magic) == 2 and struct.unpack("<H", magic)[0] == EXT4_MAGIC

    def unpack(self, ctx: UnpackContext) -> None:
        sb = _superblock(ctx.image)
        block_size = int(sb["block_size"])
        inode_size = int(sb["inode_size"])
        mount = str(sb["last_mounted"])
        if mount in ("", "/"):
            mount = f"/{ctx.name}"
        if not mount.startswith("/"):
            mount = "/" + mount

        tree = Path(ctx.tree_dir)
        if ctx.dry_run:
            ctx.log.info("[dry-run] would unpack %s into %s", ctx.image.name, tree)
            return
        if tree.exists():
            shutil.rmtree(tree)
        tree.mkdir(parents=True)

        ctx.log.info("rdump %s -> %s", ctx.image.name, tree)
        proc = ctx.tools.run("debugfs", ["-R", f"rdump / {_p(tree)}", _p(ctx.image)], check=False)
        noise = (proc.stderr or "").strip()
        if proc.returncode != 0:
            raise ExternalToolFailed("debugfs", proc.returncode, noise[-800:])
        if "No such file or directory" in noise and "statting" in noise:
            raise RomToolError(f"debugfs could not write the tree to {tree}: {noise[-300:]}")

        root, entries = _walk(ctx.tools, ctx.image)
        labels = _read_selinux(ctx.tools, ctx.image, ["/"] + [e.path for e in entries])

        extracted = _count_extracted(tree)
        expected = sum(1 for e in entries if e.is_regular or e.mode & 0o170000 == _LNK_MODE)
        if extracted != expected:
            ctx.log.warning("rdump wrote %d files, the image holds %d regular files", extracted, expected)
        links = sum(1 for e in entries if e.mode & 0o170000 == _LNK_MODE)
        if links:
            ctx.log.warning("%d symlinks were materialised by rdump; Windows may not resolve them", links)
        spaced = [e.path for e in entries if any(c.isspace() for c in e.path)]
        if spaced:
            ctx.log.warning("paths containing whitespace cannot be expressed in fs_config: %s", ", ".join(spaced[:3]))
        special = [e.path for e in entries if not (e.is_dir or e.is_regular or e.mode & 0o170000 == _LNK_MODE)]
        if special:
            ctx.log.warning("image holds %d special files Windows cannot express: %s", len(special), ", ".join(special[:5]))

        fs_lines = [f"/ {root.uid} {root.gid} 0{root.mode & 0o7777:o}"]
        fs_lines.append(f"{mount.strip(chr(47))}/ {root.uid} {root.gid} 0{root.mode & 0o7777:o}")
        for entry in entries:
            fs_lines.append(f'{_mount_path(mount, entry.path).lstrip("/")} {entry.uid} {entry.gid} 0{entry.mode & 0o7777:o}')
        _write_lines(ctx.fs_config_path, fs_lines)

        root_ctx = labels.get("/")
        if not root_ctx:
            known = sorted(p for p, c in labels.items() if c)
            if known:
                root_ctx = labels[known[0]]
                ctx.log.warning(
                    "the image root carries no security.selinux label; using %s from %s",
                    root_ctx, known[0],
                )
        fc_lines: list[str] = []
        if root_ctx:
            # e2fsdroid demands a label for the mount point itself, then the subtree.
            fc_lines.append(f"{_escape_regex(mount)} {root_ctx}")
            fc_lines.append(f"{_escape_regex(mount)}(/.*)? {root_ctx}")
        for entry in entries:
            context = labels.get(entry.path)
            if context is None:
                context = _inherited(entry.path, labels)
            if context is None:
                # Unlabelled and no labelled ancestor: fall back to the root label,
                # exactly what e2fsdroid applies to such a path on repack.
                context = root_ctx
            if context is None:
                continue
            fc_lines.append(f"{_escape_regex(_mount_path(mount, entry.path))} {context}")
        _write_lines(ctx.file_contexts_path, fc_lines)

        ctx.write_info(
            "ext4",
            block_size=block_size,
            inode_size=inode_size,
            mount_point=mount,
            size=Path(ctx.image).stat().st_size,  # partition length, what super needs
            fs_size=int(sb["size"]),  # what the filesystem itself claims
        )
        ctx.log.info("ext4 unpacked: %d entries, block size %d, mount %s", len(entries) + 1, block_size, mount)

    def repack(self, ctx: RepackContext) -> list[Path]:
        block_size = int(ctx.info.get("block_size") or DEFAULT_BLOCK_SIZE)
        inode_size = int(ctx.info.get("inode_size") or DEFAULT_INODE_SIZE)
        mount = ctx.info.get("mount_point") or f"/{ctx.name}"
        if not mount.startswith("/"):
            mount = "/" + mount
        for meta in (ctx.fs_config_path, ctx.file_contexts_path):
            if not meta.is_file():
                raise RomToolError(f"missing metadata for ext4 repack: {meta}")
        if not ctx.info.get("block_size"):
            ctx.log.warning("config/%s_info has no block_size; assuming %d", ctx.name, block_size)

        tree = Path(ctx.tree_dir)
        blocks, inodes, data = _estimate(tree, block_size, inode_size)
        label = ctx.name[:MAX_LABEL]
        out = Path(ctx.out_dir) / f"{ctx.name}.img"
        blocks, length = _sizes(ctx, blocks, block_size)
        ctx.log.info("ext4 repack: %d bytes of data, %d inodes, %d blocks of %d", data, inodes, blocks, block_size)
        if ctx.dry_run:
            ctx.log.info("[dry-run] would build %s", out)
            return []
        out.parent.mkdir(parents=True, exist_ok=True)

        last = ""
        for attempt in range(1, 4):
            if out.exists():
                out.unlink()
            ctx.tools.run("mke2fs", [
                "-O", "^has_journal", "-t", "ext4",
                "-b", str(block_size), "-I", str(inode_size),
                "-L", label, "-M", mount, "-N", str(inodes),
                _p(out), str(blocks),
            ])
            proc = ctx.tools.run("e2fsdroid", [
                "-e", "-T", str(BUILD_TIMESTAMP),
                "-C", _p(ctx.fs_config_path),
                "-S", _p(ctx.file_contexts_path),
                "-f", _p(tree), "-a", mount, _p(out),
            ], check=False)
            last = ((proc.stdout or "") + (proc.stderr or "")).strip()
            if proc.returncode == 0 and "Created filesystem with" in last:
                _fix_root_owner(ctx, out, mount, ctx.fs_config_path)
                if length:
                    _extend_to(out, length)
                    ctx.log.info("image kept the recorded partition length: %d bytes", length)
                return [out]
            if "failed to find" in last or "Ill-formed line" in last:
                raise RomToolError(f"e2fsdroid rejected the metadata for '{ctx.name}': {last[-600:]}")
            blocks = int(blocks * 1.6) + 1024
            inodes = int(inodes * 1.25) + 64
            if length:
                ctx.log.warning("the rebuild needs more than the recorded %d bytes; the partition grows", length)
                length = 0
            ctx.log.warning(
                "e2fsdroid attempt %d failed on a %d-block/%d-inode image, retrying bigger",
                attempt, blocks, inodes,
            )
        raise ExternalToolFailed("e2fsdroid", 1, last[-800:])


def _int_field(value) -> int:
    try:
        return int(str(value or "").strip())
    except ValueError:
        return 0


def _sizes(ctx: RepackContext, blocks: int, block_size: int) -> tuple[int, int]:
    """(blocks for mke2fs, partition length to keep or 0).

    Two numbers, not one: the filesystem inside a partition is usually shorter
    than the partition (the tail is padding or AVB), and a rebuilt super needs
    the file length to match the partition entry it will be packed into.
    """
    length = _int_field(ctx.info.get("size"))
    fs_size = _int_field(ctx.info.get("fs_size")) or length
    need = blocks * block_size
    target = max(need, fs_size)
    blocks = max(blocks, -(-target // block_size))
    if length and blocks * block_size > length:
        ctx.log.warning(
            "the tree needs %d bytes but config/%s_info records a %d-byte partition; the partition grows",
            blocks * block_size, ctx.name, length,
        )
        return blocks, 0
    return blocks, length


def _extend_to(image: Path, size: int) -> None:
    """Grow the file to exactly `size` bytes; ext4 ignores bytes past the filesystem."""
    if image.stat().st_size >= size:
        return
    with image.open("r+b") as fh:
        fh.seek(size - 1)
        fh.write(b"\x00")


def _fix_root_owner(ctx, image: Path, mount: str, fs_config: Path) -> None:
    """mke2fs creates lost+found with the host account's ids; the image must carry its own."""
    prefix = mount.strip("/")
    wanted = None
    for line in Path(fs_config).read_text(encoding="utf-8").splitlines():
        fields = line.split()
        if len(fields) != 4:
            continue
        if fields[0].strip("/") == f"{prefix}/lost+found":
            wanted = fields
            break
    if wanted is None:
        return
    _, uid, gid, mode = wanted
    # debugfs stores the mode together with the file type bits.
    full_mode = 0o040000 | int(mode.lstrip("0o") or "0", 8)
    commands = [
        f"sif /lost+found uid {uid}",
        f"sif /lost+found gid {gid}",
        f"sif /lost+found mode 0{full_mode:o}",
    ]
    try:
        _run_script(ctx.tools, image, commands, "sif /lost+found", write=True)
    except ExternalToolFailed as exc:
        ctx.log.warning("could not normalise /lost+found metadata: %s", exc)


def _inherited(path: str, labels: dict[str, str]) -> str | None:
    """Nearest labelled ancestor, the way SELinux resolves an unlabelled path."""
    parent = path.rsplit("/", 1)[0] or "/"
    while True:
        if parent in labels:
            return labels[parent]
        if parent == "/":
            return None
        parent = parent.rsplit("/", 1)[0] or "/"


backend = register(Ext4Backend())