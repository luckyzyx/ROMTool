"""Logical-partition super image (kind='super').

lpunpack cuts the logical partitions out of super.img, lpmake builds one back.
The command lines: 64 KiB metadata,
a_only/ab/vab shapes, group table rows and the out/new_super.img output name.

Nothing here is guessed from the command line: unpack parses the image's own LP
metadata (romtool/lpmeta.py), so config/<p>_info records the real group names,
the partition -> group map, the slot count, the metadata size, the logical block
size and the declared device size. A device that uses qti_dynamic_partitions
(OPPO/OnePlus) therefore repacks with that group, not with a default. Partition
sizes always come from os.stat of the images, never from the metadata.
"""

from __future__ import annotations

import os
import time
from dataclasses import replace
from pathlib import Path

from . import register
from .. import lpmeta
from ..context import RepackContext, UnpackContext
from ..errors import RomToolError
from ..image import detect_kind, human_size
from ..progress import Progress

MODES = ("a_only", "ab", "vab")
MODE_SLOTS = {"a_only": 2, "ab": 3, "vab": 3}
DEFAULT_MODE = "a_only"
DEFAULT_GROUP = "main"
DEFAULT_METADATA_SIZE = 65536
DEFAULT_BLOCK_SIZE = 4096
OUTPUT_NAME = "new_super.img"
ALIGNMENT = 1 << 20


def _int(info: dict[str, str], key: str, default: int) -> int:
    raw = (info.get(key) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise RomToolError(f"config info field {key}={raw!r} is not a whole number") from None


def _flag(raw: str | None) -> bool:
    return (raw or "").strip().lower() in ("1", "true", "yes", "on")


def _align_up(value: int, alignment: int) -> int:
    return (value + alignment - 1) // alignment * alignment


def _pairs(raw: str | None) -> dict[str, str]:
    """Parse name:value,... keeping the written order."""
    out: dict[str, str] = {}
    for chunk in (raw or "").split(","):
        text = chunk.strip()
        if not text:
            continue
        name, _, value = text.partition(":")
        if name:
            out[name] = value
    return out


def _sizes(raw: str | None) -> dict[str, int]:
    out: dict[str, int] = {}
    for name, value in _pairs(raw).items():
        try:
            out[name] = int(value)
        except ValueError:
            raise RomToolError(f"config info group {name} has a non-numeric maximum size {value!r}") from None
    return out


def _join_pairs(pairs: dict[str, object]) -> str:
    return ",".join(f"{name}:{value}" for name, value in pairs.items())


def _flatten_slots(found: list[Path], root: Path, log) -> tuple[list[Path], bool]:
    """Rename <p>_a.img to <p>.img and drop its slot B sibling.

    One project holds slot A, and repack recreates both slots from the mode.
    """
    slot_a = [path for path in found if path.stem.endswith("_a")]
    if not slot_a:
        return found, False
    images = [path for path in found if not path.stem.endswith(("_a", "_b"))]
    for path in slot_a:
        target = root / (path.stem[: -len("_a")] + ".img")
        if target.exists():
            log.warning("super: %s already existed and is replaced by slot A image %s", target.name, path.name)
        os.replace(path, target)
        images.append(target)
    for path in found:
        if path.stem.endswith("_b"):
            size = path.stat().st_size
            path.unlink()
            if size:
                log.warning("super: dropped slot B image %s (%s) - only slot A is kept", path.name, human_size(size))
    log.info("super: kept %d slot A images, dropped slot B", len(slot_a))
    return images, True


def _table_order(meta: lpmeta.LpMetadata, names: dict[str, int]) -> list[str]:
    """Metadata table order, so a rebuilt super lays partitions out like the original."""
    ordered: list[str] = []
    for part in meta.partitions:
        base = part.name[:-2] if part.name.endswith(("_a", "_b")) else part.name
        if base in names and base not in ordered:
            ordered.append(base)
    return ordered + sorted(name for name in names if name not in ordered)


def _source_image(ctx: RepackContext, name: str) -> Path:
    """out/ first (what an earlier repack wrote), then the project root (what unpack wrote)."""
    for candidate in (ctx.out_dir / (name + ".img"), ctx.project_root / (name + ".img")):
        if candidate.is_file():
            return candidate
    raise RomToolError(
        f"super: no image for partition {name!r} (looked in {ctx.out_dir} and {ctx.project_root})"
        + chr(10) + f"  fix: put {name}.img there, or drop it from partitions= in config/{ctx.name}_info"
    )


def _partitions(ctx: RepackContext) -> list[str]:
    raw = ctx.info.get("partitions") or ""
    listed = [name.strip() for name in raw.split(",") if name.strip()]
    if listed:
        return listed
    discovered = []
    for info in sorted(ctx.config_dir.glob("*_info")):
        name = info.name[: -len("_info")]
        if name == ctx.name:
            continue
        if (ctx.out_dir / (name + ".img")).is_file() or (ctx.project_root / (name + ".img")).is_file():
            discovered.append(name)
    if not discovered:
        raise RomToolError(f"super: nothing to pack - no {ctx.config_dir}/*_info with an image next to it")
    return discovered


def _default_super_size(sizes: dict[str, int], metadata_size: int, slots: int) -> int:
    """Smallest device that fits every image plus every metadata copy, 1 MiB aligned."""
    return _align_up(sum(sizes.values()) + metadata_size * slots, ALIGNMENT)


def _mode(meta: lpmeta.LpMetadata) -> str:
    """a_only without slot suffixes, else virtual A/B or plain A/B."""
    if not any(part.name.endswith(("_a", "_b")) for part in meta.partitions):
        return "a_only"
    return "vab" if meta.virtual_ab() else "ab"


def _main_group(meta: lpmeta.LpMetadata, sizes: dict[str, int], group_map: dict[str, str]) -> str:
    """The group the extracted partitions actually occupy; largest declared group as fallback."""
    owned: dict[str, int] = {}
    for name, size in sizes.items():
        group = group_map.get(name) or group_map.get(name + "_a")
        if group:
            owned[group] = owned.get(group, 0) + size
    if owned:
        return max(owned.items(), key=lambda item: (item[1], item[0]))[0]
    sized = [group for group in meta.groups if group.maximum_size]
    if sized:
        return max(sized, key=lambda group: (group.maximum_size, group.name)).name
    return meta.groups[0].name if meta.groups else DEFAULT_GROUP


def _sibling(group: str) -> str:
    """Slot B group for a slot A group: main_a -> main_b, qti_dynamic_partitions -> itself."""
    return group[:-2] + "_b" if group.endswith("_a") else group


def _group_rows(mode: str, rows: list[tuple[str, str, int, Path | None]], declared: dict[str, int],
                group: str, super_size: int) -> list[tuple[str, int]]:
    """Every group the metadata declared, in its original order, plus any stragglers."""
    wanted: list[str] = []
    for _part, part_group, _size, _source in rows:
        if part_group not in wanted:
            wanted.append(part_group)
    if not declared:
        if mode == "a_only":
            return [(group, super_size)]
        base = group[:-2] if group.endswith("_a") else group
        return [(base + "_a", super_size), (base + "_b", super_size)]
    out: list[tuple[str, int]] = []
    for name, maximum in declared.items():
        if name == lpmeta.IMPLICIT_GROUP and maximum == 0 and name not in wanted:
            continue  # lpmake recreates the implicit default group by itself
        out.append((name, maximum or super_size))
    known = {name for name, _maximum in out}
    for name in wanted:
        if name not in known:
            out.append((name, super_size))
            known.add(name)
    return out


class SuperBackend:
    kind = "super"

    def detect(self, path) -> bool:
        try:
            return detect_kind(Path(path)) == "super"
        except RomToolError:
            return False

    def unpack(self, ctx: UnpackContext) -> None:
        root = ctx.project_root
        meta = lpmeta.read_from(ctx.image)
        if ctx.dry_run:
            ctx.log.info("dry-run: would run lpunpack %s %s", ctx.image, root)
            return
        root.mkdir(parents=True, exist_ok=True)
        # lpunpack truncates and rewrites every image it extracts, so a fresh mtime
        # means "this run produced it" and nothing else in the project is touched.
        started = time.time() - 1
        ctx.log.info("super: splitting %s -> %s", ctx.image.name, root)
        bar = Progress("解包 super")
        try:
            ctx.tools.run("lpunpack", [str(ctx.image), str(root)])
        finally:
            bar.close()
        found = [
            path for path in sorted(root.glob("*.img"))
            if path.stem != ctx.name and path.stat().st_mtime >= started
        ]
        if not found:
            raise RomToolError(f"super: lpunpack extracted no partition image from {ctx.image.name}")
        images, flattened = _flatten_slots(found, root, ctx.log)
        sizes = {path.stem: path.stat().st_size for path in images}
        names = _table_order(meta, sizes)
        mode = _mode(meta)
        group_map = meta.group_map()
        group = _main_group(meta, sizes, group_map)
        geometry = meta.geometry
        ctx.write_info(
            "super",
            super_size=meta.device_size(ctx.image.stat().st_size),
            group=group,
            groups=_join_pairs({item.name: item.maximum_size for item in meta.groups}),
            group_map=_join_pairs(group_map),
            slots=geometry.metadata_slot_count,
            metadata_size=geometry.metadata_max_size,
            block_size=geometry.logical_block_size,
            mode=mode,
            partitions=",".join(names),
        )
        for path in images:
            kind = detect_kind(path)
            ctx.log.debug("super: %s: %s, %s", path.name, kind, human_size(sizes[path.stem]))
            if kind == "raw":
                # Filler or padding only: nothing to unpack later, and a 'raw'
                # entry would surface as a phantom partition in `romtool list`.
                continue
            # write_info always targets the context's own name, so hand each image
            # its own context instead of duplicating the file format here.
            replace(ctx, name=path.stem, image=path).write_info(kind)
        # The pipeline only repacks a partition whose tree and metadata trio exist,
        # and a super has no filesystem of its own, so the trio is empty by nature.
        ctx.tree_dir.mkdir(parents=True, exist_ok=True)
        for path in (ctx.fs_config_path, ctx.file_contexts_path):
            if not path.is_file():
                path.write_text("", encoding="utf-8")
        slot_note = ", flattened slot A/B" if flattened else ""
        ctx.log.info(
            "super: %d partitions (%s%s), size %s, group %s, %d metadata slot(s)",
            len(names), mode, slot_note, human_size(ctx.image.stat().st_size), group,
            geometry.metadata_slot_count,
        )

    def repack(self, ctx: RepackContext) -> list[Path]:
        mode = (ctx.info.get("mode") or DEFAULT_MODE).strip()
        if mode not in MODES:
            raise RomToolError(f"super: mode={mode!r} is not one of {', '.join(MODES)}")
        slots = _int(ctx.info, "slots", MODE_SLOTS[mode])
        if slots not in (2, 3):
            raise RomToolError(f"super: slots={slots} is not 2 or 3")
        group = (ctx.info.get("group") or DEFAULT_GROUP).strip()
        metadata_size = _int(ctx.info, "metadata_size", DEFAULT_METADATA_SIZE)
        block_size = _int(ctx.info, "block_size", DEFAULT_BLOCK_SIZE)
        group_map = _pairs(ctx.info.get("group_map"))
        declared = _sizes(ctx.info.get("groups"))
        names = _partitions(ctx)
        sources = {name: _source_image(ctx, name) for name in names}
        sizes = {name: path.stat().st_size for name, path in sources.items()}
        super_size = _int(ctx.info, "super_size", 0)
        if super_size <= 0:
            super_size = _default_super_size(sizes, metadata_size, slots)
        need = sum(sizes.values()) + metadata_size * slots
        if need > super_size:
            raise RomToolError(
                f"super: super_size={super_size} cannot hold {human_size(need)} of partitions"
                + chr(10) + f"  fix: raise super_size= in config/{ctx.name}_info (or in the device tree)"
            )
        rows: list[tuple[str, str, int, Path | None]] = []
        for name in names:
            if mode == "a_only":
                rows.append((name, group_map.get(name) or group, sizes[name], sources[name]))
                continue
            part = name + "_a"
            slot_a = group_map.get(part) or group_map.get(name) or (group if group.endswith("_a") else group + "_a")
            rows.append((part, slot_a, sizes[name], sources[name]))
            rows.append((name + "_b", group_map.get(name + "_b") or _sibling(slot_a), 0, None))
        groups = _group_rows(mode, rows, declared, group, super_size)
        for group_name, maximum in groups:
            used = sum(size for _part, part_group, size, _source in rows if part_group == group_name)
            if maximum and used > maximum:
                raise RomToolError(
                    f"super: group {group_name} allows {human_size(maximum)} but its partitions need {human_size(used)}"
                    + chr(10) + f"  fix: raise {group_name} in groups= of config/{ctx.name}_info"
                )
        args = ["--metadata-size", str(metadata_size), "-super-name", "super"]
        if _flag(ctx.info.get("sparse")):
            args.append("--sparse")
        if block_size and block_size != DEFAULT_BLOCK_SIZE:
            # this lpmake spells it --block-size; --logical-block-size is rejected
            args += ["--block-size", str(block_size)]
        for part, part_group, size, source in rows:
            args += ["--partition", f"{part}:readonly:{size}:{part_group}"]
            if source is not None:
                args += ["--image", f"{part}={source}"]
        args += ["-metadata-slots", str(slots), "-device", f"super:{super_size}"]
        for group_name, maximum in groups:
            args += ["--group", f"{group_name}:{maximum}"]
        if mode == "vab":
            args.append("--virtual-ab")
        out_path = ctx.out_dir / OUTPUT_NAME
        args += ["-F", "--out", str(out_path)]
        if ctx.dry_run:
            ctx.log.info("dry-run: lpmake %s", " ".join(args))
            return []
        ctx.out_dir.mkdir(parents=True, exist_ok=True)
        ctx.log.info(
            "super: packing %d partitions (%s) into %s, %d group(s), %s",
            len(names), mode, out_path.name, len(groups), human_size(super_size),
        )
        bar = Progress("打包 super")
        try:
            ctx.tools.run("lpmake", args)
        finally:
            bar.close()
        if not out_path.is_file():
            raise RomToolError(f"super: lpmake exited 0 but wrote no {out_path}")
        ctx.log.info("super: wrote %s (%s)", out_path, human_size(out_path.stat().st_size))
        return [out_path]


backend = register(SuperBackend())