"""Android boot image backend: boot, init_boot, vendor_boot, recovery, pvmfw.

The tree is flat and holds exactly the bytes the header points at, under the
AOSP file names:

    kernel  ramdisk  second  recovery_dtbo  dtb  boot_signature
    vendor_ramdisk  vendor_ramdisk00..  bootconfig   (header v4 vendor_boot)
    bootimg.json                                   (the manifest)

bootimg.json keeps the mkbootimg argument list that describes the original
layout (file paths are tree-relative) plus the legacy header fields that AOSP's
writer normalizes away, so repack can rebuild the image from the tree alone.

Header parsing, writing and cpio handling live in the vendored AOSP scripts under
runtime/vendor/mkbootimg (Apache-2.0, pinned in runtime/vendor/mkbootimg/COMMIT);
this module
only adapts them to the backend contract, plus the page-order arithmetic needed
to tell where the payload ends and AVB bytes begin.

config/<p>_info carries: imgtype, header_version, page_size, cmdline, board,
os_version, os_patch_level, image_size, payload_size (where mkbootimg stops
writing), dtb=1 (the image carries a dtb blob), dtb_offset, dtb_size, and
avb (vbmeta / footer / both) when an AVB record follows the payload. Those
bytes belong to the signature, not to the image, so repack pads the same length
with zeros and warns that the result is unsigned.
"""

from __future__ import annotations

import importlib
import io
import json
import shutil
import struct
import sys
from contextlib import redirect_stderr
from pathlib import Path

from . import register
from ..context import RepackContext, UnpackContext
from ..errors import RomToolError
from ..project import RESERVED_DIRS

KIND = "boot"
BOOT_MAGIC = b"ANDROID!"
VENDOR_BOOT_MAGIC = b"VNDRBOOT"
MANIFEST_NAME = "bootimg.json"
MANIFEST_FORMAT = "romtool-bootimg/1"

VENDORED_DIR = Path(__file__).resolve().parents[2] / "runtime" / "vendor" / "mkbootimg"

# mkbootimg options whose value is a file path (order matters, v4 repeats some).
_FILE_FLAGS = frozenset({
    "--kernel",
    "--ramdisk",
    "--second",
    "--recovery_dtbo",
    "--recovery_acpio",
    "--dtb",
    "--vendor_ramdisk",
    "--vendor_bootconfig",
    "--vendor_ramdisk_fragment",
})

# Header fields mkbootimg recomputes from the blobs; offset is from BOOT_MAGIC.
_HEADER_FIELD_OFFSETS = {
    "ramdisk_load_address": 5 * 4,
    "second_load_address": 7 * 4,
    "boot_header_size": 1644,
}

_SCRIPTS: dict[str, object] = {}


def _scripts():
    """Import the vendored AOSP scripts (unpack_bootimg, mkbootimg), once."""
    if not _SCRIPTS:
        if not VENDORED_DIR.is_dir():
            raise RomToolError(f"vendored AOSP scripts missing: {VENDORED_DIR}")
        if str(VENDORED_DIR) not in sys.path:
            sys.path.insert(0, str(VENDORED_DIR))
        try:
            _SCRIPTS["unpack"] = importlib.import_module("unpack_bootimg")
            _SCRIPTS["mkbootimg"] = importlib.import_module("mkbootimg")
        except ImportError as exc:
            raise RomToolError(f"cannot import the vendored AOSP scripts: {exc}") from None
    return _SCRIPTS["unpack"], _SCRIPTS["mkbootimg"]


class _SymlinkTolerantOS:
    """os proxy for the vendored v4 vendor_boot path.

    unpack_vendor_boot_image() mirrors the ramdisk table as symlinks; Windows
    needs SeCreateSymbolicLinkPrivilege for that, so a failed link must not
    abort an otherwise good unpack. Everything else is delegated untouched.
    """

    def __init__(self, real) -> None:
        self._real = real

    def __getattr__(self, name: str):
        return getattr(self._real, name)

    def symlink(self, src, dst, *args, **kwargs):
        try:
            self._real.symlink(src, dst, *args, **kwargs)
        except (OSError, NotImplementedError):
            return None
        return None


class BootBackend:
    kind = KIND

    def detect(self, path) -> bool:
        try:
            with Path(path).open("rb") as fh:
                return fh.read(8) in (BOOT_MAGIC, VENDOR_BOOT_MAGIC)
        except OSError:
            return False

    # ---------------------------------------------------------------- unpack

    def unpack(self, ctx: UnpackContext) -> None:
        unpack_bootimg, _ = _scripts()
        tree = self._prepare_tree(ctx)
        if ctx.dry_run:
            ctx.log.info("[dry-run] unpack %s -> %s", ctx.image, tree)
            return

        saved_os = unpack_bootimg.os
        unpack_bootimg.os = _SymlinkTolerantOS(saved_os)
        try:
            info = unpack_bootimg.unpack_bootimg(str(ctx.image), str(tree))
        except (ValueError, struct.error, UnicodeDecodeError) as exc:
            raise RomToolError(f"{ctx.image.name}: {exc}") from None
        finally:
            unpack_bootimg.os = saved_os

        imgtype = "vendor_boot" if info.boot_magic == "VNDRBOOT" else "boot"
        image_size = ctx.image.stat().st_size
        fixups = self._header_fixups(info)
        tail = self._tail_note(ctx.image, info, imgtype)
        args = self._relativize(info.format_mkbootimg_argument(), tree)
        cmdline = self._merged_cmdline(info)

        manifest = {
            "format": MANIFEST_FORMAT,
            "imgtype": imgtype,
            "header_version": info.header_version,
            "page_size": info.page_size,
            "image_size": image_size,
            "files": sorted(p.name for p in tree.iterdir() if p.is_file()),
            "mkbootimg_args": args,
            "header_fixups": fixups,
            "payload_end": tail["payload_end"],
            "avb": tail["avb"],
        }
        (tree / MANIFEST_NAME).write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )

        signature = getattr(info, "boot_signature_size", 0)
        if signature:
            ctx.log.warning(
                "%s: boot image v4 signature (%d bytes) needs the GKI signing key; "
                "repack drops it",
                ctx.name,
                signature,
            )
        if tail["avb"]:
            ctx.log.warning(
                "%s: %d bytes behind the image payload are AVB (%s); repack pads them "
                "with zeros and the rebuilt image stays unsigned",
                ctx.name,
                tail["tail"],
                tail["avb"],
            )

        ctx.write_info(
            KIND,
            imgtype=imgtype,
            header_version=info.header_version,
            page_size=info.page_size,
            cmdline=cmdline,
            board=getattr(info, "product_name", ""),
            os_version=getattr(info, "os_version", ""),
            os_patch_level=getattr(info, "os_patch_level", ""),
            image_size=image_size,
            payload_size=tail["payload_end"],
            dtb=1 if info.dtb_size else None,
            dtb_offset=f"0x{info.dtb_load_address:08x}" if info.dtb_size else None,
            dtb_size=info.dtb_size or None,
            avb=tail["avb"],
        )
        ctx.log.info(
            "%s: header v%d, page size %d, %d file(s) -> %s",
            ctx.name,
            info.header_version,
            info.page_size,
            len(manifest["files"]),
            tree,
        )

    def _prepare_tree(self, ctx: UnpackContext) -> Path:
        """Clear and recreate the tree this backend owns; never touch a sibling."""
        root = Path(ctx.project_root).resolve()
        tree = Path(ctx.tree_dir).resolve()
        if tree.parent != root or tree.name in RESERVED_DIRS or tree == root:
            raise RomToolError(f"refusing to replace {tree}: not a partition tree under {root}")
        if tree.exists():
            shutil.rmtree(tree)
        if ctx.dry_run:
            return tree
        tree.mkdir(parents=True)
        # A boot image has no filesystem, so these two stay empty; they exist only
        # because Project.require_metadata gates every repack on them.
        for path in (ctx.fs_config_path, ctx.file_contexts_path):
            Path(path).write_bytes(b"")
        return tree

    def _relativize(self, args: list[str], tree: Path) -> list[str]:
        out: list[str] = []
        for index, token in enumerate(args):
            previous = args[index - 1] if index else ""
            if previous in _FILE_FLAGS:
                out.append(Path(token).name)
            else:
                out.append(token)
        return out

    @staticmethod
    def _merged_cmdline(info) -> str:
        if info.header_version < 3:
            return info.cmdline + getattr(info, "extra_cmdline", "")
        return info.cmdline

    @staticmethod
    def _header_fixups(info) -> dict[str, int]:
        """Legacy header fields whose recorded value mkbootimg would overwrite.

        v0-v2 writers zero a load address whose blob is empty, and hardcode the
        header size; the original image can disagree, and the sha1 covers only
        the blobs, so restoring these bytes is what makes the round trip exact.
        """
        if info.header_version >= 3:
            return {}
        expected = {
            "ramdisk_load_address": 0 if info.ramdisk_size == 0 else info.ramdisk_load_address,
            "second_load_address": 0 if info.second_size == 0 else info.second_load_address,
        }
        fixups = {
            field: getattr(info, field)
            for field, value in expected.items()
            if value != getattr(info, field)
        }
        _, mkbootimg = _scripts()
        header_sizes = {1: mkbootimg.BOOT_IMAGE_HEADER_V1_SIZE, 2: mkbootimg.BOOT_IMAGE_HEADER_V2_SIZE}
        wanted = header_sizes.get(info.header_version)
        if wanted is not None and wanted != info.boot_header_size:
            fixups["boot_header_size"] = info.boot_header_size
        return fixups

    @staticmethod
    def _layout_end(info, imgtype: str) -> int:
        """Where the payload ends, in the page order mkbootimg writes it."""
        unpack_bootimg, _ = _scripts()
        pages = unpack_bootimg.get_number_of_pages
        page = info.page_size
        if imgtype == "vendor_boot":
            count = (
                pages(info.header_size, page)
                + pages(info.vendor_ramdisk_size, page)
                + pages(info.dtb_size, page)
            )
            if info.header_version > 3:
                count += pages(info.vendor_ramdisk_table_size, page)
                count += pages(info.vendor_bootconfig_size, page)
            return page * count
        count = 1 + pages(info.kernel_size, page) + pages(info.ramdisk_size, page)
        if info.header_version >= 4:
            return page * (count + pages(info.boot_signature_size, page))
        count += pages(info.second_size, page)
        if info.header_version > 0:
            count += pages(info.recovery_dtbo_size, page)
        if info.header_version == 2:
            count += pages(info.dtb_size, page)
        return page * count

    def _tail_note(self, image: Path, info, imgtype: str) -> dict[str, object]:
        """What follows the payload: AVB vbmeta/footer, padding, or nothing.

        Reported only when the bytes at that offset really are an AVB record, so a
        layout surprise degrades to silence instead of a wrong claim.
        """
        size = image.stat().st_size
        end = self._layout_end(info, imgtype)
        note: dict[str, object] = {
            "payload_end": end,
            "image_size": size,
            "tail": max(0, size - end),
            "avb": None,
        }
        if note["tail"] <= 0:
            return note
        with image.open("rb") as fh:
            fh.seek(end)
            magic = fh.read(4)
            fh.seek(size - 64)
            footer = fh.read(4)
        if magic not in (b"AVB0", b"AVB1") and footer != b"AVBf":
            return note
        parts = []
        if magic in (b"AVB0", b"AVB1"):
            parts.append("vbmeta")
        if footer == b"AVBf":
            parts.append("footer")
        note["avb"] = "+".join(parts)
        return note


    # ---------------------------------------------------------------- repack

    def repack(self, ctx: RepackContext) -> list[Path]:
        tree = Path(ctx.tree_dir)
        manifest = self._read_manifest(ctx, tree)
        args = self._absolutize(ctx, manifest["mkbootimg_args"], tree)
        imgtype = manifest.get("imgtype", "boot")
        flag = "--vendor_boot" if imgtype == "vendor_boot" else "--output"
        target = Path(ctx.out_dir) / f"{ctx.name}.img"
        if ctx.dry_run:
            ctx.log.info("[dry-run] mkbootimg %s %s", flag, target)
            return []

        target.parent.mkdir(parents=True, exist_ok=True)
        args += [flag, str(target)]
        self._run_mkbootimg(ctx, args)
        self._apply_fixups(target, manifest.get("header_fixups") or {})
        self._pad_to(ctx, target, int(manifest.get("image_size") or 0))
        if manifest.get("avb"):
            ctx.log.warning(
                "%s: the original image carried AVB (%s); %s is unsigned - flash it with "
                "verification disabled or sign it again",
                ctx.name,
                manifest["avb"],
                target.name,
            )
        ctx.log.info("%s: wrote %s", ctx.name, target)
        return [target]

    def _read_manifest(self, ctx: RepackContext, tree: Path) -> dict:
        path = tree / MANIFEST_NAME
        if not path.is_file():
            raise RomToolError(
                f"{ctx.name}: {path} is missing - boot images need it to rebuild the header; "
                "unpack the image again"
            )
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RomToolError(f"{ctx.name}: unreadable {MANIFEST_NAME}: {exc}") from None
        if manifest.get("format") != MANIFEST_FORMAT:
            raise RomToolError(f"{ctx.name}: {MANIFEST_NAME} was not written by this build")
        return manifest

    def _absolutize(self, ctx: RepackContext, args: list[str], tree: Path) -> list[str]:
        out: list[str] = []
        for index, token in enumerate(args):
            previous = args[index - 1] if index else ""
            if previous not in _FILE_FLAGS:
                out.append(token)
                continue
            path = tree / token
            if not path.is_file():
                raise RomToolError(f"{ctx.name}: {path} is missing; cannot rebuild the image")
            out.append(str(path))
        return out

    def _run_mkbootimg(self, ctx: RepackContext, args: list[str]) -> None:
        _, mkbootimg = _scripts()
        saved_argv = sys.argv
        sys.argv = [str(VENDORED_DIR / "mkbootimg.py"), *args]
        captured = io.StringIO()
        try:
            try:
                with redirect_stderr(captured):
                    parsed = mkbootimg.parse_cmdline()
            except SystemExit:
                detail = captured.getvalue().strip().replace("\n", " ")
                raise RomToolError(f"mkbootimg rejected the arguments: {detail}") from None
            handles = [fh for fh in (parsed.output, parsed.vendor_boot) if fh is not None]
            try:
                if parsed.vendor_boot is not None:
                    mkbootimg.write_vendor_boot_header(parsed)
                    mkbootimg.write_vendor_boot_data(parsed)
                if parsed.output is not None:
                    mkbootimg.write_header(parsed)
                    if parsed.header_version > 2:
                        mkbootimg.write_data(parsed, mkbootimg.BOOT_IMAGE_HEADER_V3_PAGESIZE)
                    else:
                        mkbootimg.write_data(parsed, parsed.pagesize)
            except ValueError as exc:
                raise RomToolError(f"mkbootimg: {exc}") from None
            finally:
                for handle in handles:
                    handle.close()
        finally:
            sys.argv = saved_argv

    @staticmethod
    def _apply_fixups(image: Path, fixups: dict) -> None:
        if not fixups:
            return
        with image.open("r+b") as fh:
            for field, value in fixups.items():
                fh.seek(_HEADER_FIELD_OFFSETS[field])
                fh.write(struct.pack("<I", int(value)))

    @staticmethod
    def _pad_to(ctx: RepackContext, image: Path, size: int) -> None:
        built = image.stat().st_size
        if not size or built == size:
            return
        if built > size:
            ctx.log.warning(
                "%s: rebuilt image is %d bytes, larger than the original %d; left unpadded",
                ctx.name,
                built,
                size,
            )
            return
        with image.open("r+b") as fh:
            fh.truncate(size)
        ctx.log.info("%s: padded %d -> %d bytes", ctx.name, built, size)


backend = register(BootBackend())
