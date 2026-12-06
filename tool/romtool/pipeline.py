"""Orchestration: turn files on disk into partitions and back again."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from . import backends, br, dat, sparse
from .context import RepackContext, UnpackContext
from .errors import RomToolError, UnknownImage
from .image import detect_kind
from .log import get as get_log
from .progress import Progress
from .project import Project
from .tools import Toolbox

SKIP_SUFFIXES = {".list", ".txt", ".md", ".log", ".json", ".ini", ".apk", ".zip"}


# Containers that wrap an image instead of being one: the tree and the _info
# record belong to the image inside, and repack puts the wrapper back on.
WRAPPER_SUFFIXES = (".new.dat", ".br")


def wrapper_of(source: Path) -> str:
    """Return "dat", "br" or "" for the container wrapping this file."""
    lower = source.name.lower()
    if lower.endswith(".new.dat"):
        return "dat"
    if lower.endswith(".br"):
        return "br"
    return ""


def partition_name(source: Path) -> str:
    """Name a partition after its file, peeling any wrapper first.

    Cutting at the first dot would turn engineering.aging.img into engineering and
    collide with a sibling; a tree name must stay unique.
    A wrapper is peeled before the stem, so system.img.br and system.new.dat
    both name the tree system.
    """
    name = source.name
    for suffix in WRAPPER_SUFFIXES:
        if name.lower().endswith(suffix):
            name = name[: -len(suffix)]
            break
    return Path(name).stem


SEGMENT = re.compile(r"^(?P<base>.+\.new\.dat)\.(?P<index>\d+)$", re.IGNORECASE)


def segment_base(path: Path) -> Path | None:
    """<name>.new.dat.3 -> <name>.new.dat, or None when the file is not a segment."""
    match = SEGMENT.match(path.name)
    return path.with_name(match.group("base")) if match else None


def candidate_images(folder: Path) -> list[Path]:
    """Images in one directory, shallow: the layout these tools expect."""
    out: list[Path] = []
    seen: set[Path] = set()
    for path in sorted(folder.iterdir()):
        if not path.is_file():
            continue
        if path.suffix.lower() in SKIP_SUFFIXES:
            continue
        if path.name.startswith("."):
            continue
        if path.name.endswith("_info"):
            continue
        base = segment_base(path)
        if base is not None:
            # <name>.new.dat.1..N are segments of one stream. The base file is the
            # candidate when it exists; a split-only set is represented once by the
            # (virtual) base path, which unpack_one merges the segments back into.
            if base.exists() or base in seen:
                continue
            seen.add(base)
            out.append(base)
            continue
        out.append(path)
    return out


def unpack_one(project: Project, tools: Toolbox, source: Path, force: bool = False) -> str:
    """Unpack one image file, or one dat/br container, into <project>/<name>."""
    log = get_log()
    original = source
    wrapper = wrapper_of(original)
    temps: list[Path] = []
    try:
        work = original
        if wrapper == "br":
            work = _unbrotli(original, temps, log)
        elif wrapper == "dat":
            work = _undat(original, temps, log)
        kind = detect_kind(work)
        if kind == "sparse":
            # Keep the raw copy beside the source, but never let it name the tree
            # (a sparse system.img must still unpack into <project>/system).
            temp = original.with_suffix(".unsparse.img")
            temps.append(temp)
            log.info("unsparsing %s", work.name)
            sparse.unsparse(work, temp)
            work, kind = temp, detect_kind(temp)
        if kind in ("empty", "raw", "zip"):
            raise UnknownImage(f"{original.name}: not a filesystem image or boot image (kind={kind})")
        name = partition_name(original)
        backend = backends.get(kind)
        tree = project.root / name
        if tree.exists() and not force:
            raise RomToolError(f"{tree} already exists; pass --force to overwrite")
        ctx = UnpackContext(
            image=work,
            name=name,
            tree_dir=tree,
            config_dir=project.config_dir,
            project_root=project.root,
            tools=tools,
            log=log,
            wrapper=wrapper,
        )
        log.info("unpack %s (%s) -> %s", original.name, kind, tree)
        backend.unpack(ctx)
        if not ctx.info_path.is_file():
            project.write_info(name, kind, wrapper=wrapper)
        return kind
    finally:
        for temp in temps:
            temp.unlink(missing_ok=True)


def _unbrotli(source: Path, temps: list[Path], log) -> Path:
    target = source.with_suffix(".unbr.img")
    temps.append(target)
    log.info("decompressing %s", source.name)
    return br.decompress_file(source, target)


def _undat(source: Path, temps: list[Path], log) -> Path:
    """<name>.new.dat(.N) + transfer.list -> one raw image."""
    name = partition_name(source)
    transfer = next(
        (
            candidate
            for candidate in (source.with_name(f"{name}.transfer.list"), source.with_name("transfer.list"))
            if candidate.is_file()
        ),
        None,
    )
    if transfer is None:
        raise RomToolError(f"{source.name}: no {name}.transfer.list or transfer.list beside it")
    stream = source
    segments = sorted(
        (part for part in source.parent.glob(f"{source.name}.*") if part.name.rsplit(".", 1)[-1].isdigit()),
        key=lambda part: int(part.name.rsplit(".", 1)[-1]),
    )
    if segments:
        stream = source.with_suffix(".merged.dat")
        temps.append(stream)
        dat.merge_segments(source.parent, source.name, target=stream)
    image = source.with_suffix(".unpacked.img")
    temps.append(image)
    log.info("converting %s + %s", source.name, transfer.name)
    return dat.sdat2img(transfer, stream, image)


def repack_one(project: Project, tools: Toolbox, name: str, kind: str, compress: str = "lz4hc", level: int = 8) -> list[Path]:
    log = get_log()
    fs_config, file_contexts = project.require_metadata(name)
    tree = project.root / name
    if not tree.is_dir():
        raise RomToolError(f"partition tree missing for '{name}': {tree}")
    backend = backends.get(kind)
    ctx = RepackContext(
        name=name,
        kind=kind,
        tree_dir=tree,
        config_dir=project.config_dir,
        project_root=project.root,
        out_dir=project.ensure_out_dir(),
        tools=tools,
        log=log,
        compress=compress,
        compress_level=level,
        info=project.read_info_fields(name),
    )
    log.info("repack %s (%s)", name, kind)
    return _rewrap(backend.repack(ctx), ctx, log)


def _rewrap(produced: list[Path], ctx: RepackContext, log) -> list[Path]:
    """Put the original container back: <name>.img.br, or .new.dat + transfer.list."""
    wrapper = ctx.info.get("wrapper", "")
    if wrapper not in ("br", "dat"):
        return produced
    extra: list[Path] = []
    for image in list(produced):
        if not image.is_file() or image.suffix.lower() in (".br", ".list", ".dat"):
            continue
        if wrapper == "br":
            target = image.with_suffix(image.suffix + ".br")
            quality = int(ctx.info.get("quality", 3) or 3)
            log.info("compress %s -> %s", image.name, target.name)
            extra.append(br.compress_file(image, target, quality=quality))
        else:
            log.info("split %s into .new.dat + transfer.list", image.name)
            extra.extend(dat.img2sdat(image, ctx.out_dir, image.stem))
    return produced + extra


def unpack_project(project: Project, tools: Toolbox, only: set[str] | None = None, force: bool = False) -> list[tuple[str, str]]:
    results: list[tuple[str, str]] = []
    log = get_log()
    sources = [path for path in candidate_images(project.root) if not only or partition_name(path) in only]
    bar = Progress("分解", len(sources), "个镜像")
    try:
        for source in sources:
            bar.update(detail=source.name)
            try:
                results.append((source.name, unpack_one(project, tools, source, force=force)))
            except UnknownImage as exc:
                # A payload dump leaves vbmeta/dtbo/AVB images the tool has nothing
                # to do with; skip them instead of failing the whole run.
                if only:
                    raise
                log.warning("skipped %s", exc)
            bar.step()
    finally:
        bar.close()
    return results


def repack_project(project: Project, tools: Toolbox, only: set[str] | None = None) -> list[Path]:
    produced: list[Path] = []
    states = [
        state
        for state in project.partitions()
        if (not only or state.name in only) and state.tree_dir.is_dir()
    ]
    bar = Progress("合成", len(states), "个分区")
    try:
        for state in states:
            bar.update(detail=f"{state.name} ({state.kind})")
            produced.extend(repack_one(project, tools, state.name, state.kind))
            bar.step()
    finally:
        bar.close()
    return produced
