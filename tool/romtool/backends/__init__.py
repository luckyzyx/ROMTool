"""Backend contract and registry.

A backend owns exactly one image kind. It may only touch the paths handed to it in
the context, and it must leave the config metadata files in AOSP format.

    class Backend:
        kind: str                       # value stored in config/<p>_info
        def detect(self, path: Path) -> bool
        def unpack(self, ctx: UnpackContext) -> None
        def repack(self, ctx: RepackContext) -> list[Path]

detect() is a cheap magic-bytes check used when <p>_info is missing or stale.
unpack() must write ctx.info_path itself and be idempotent on re-run.
"""

from __future__ import annotations

from typing import Callable, Protocol

from ..context import RepackContext, UnpackContext


class Backend(Protocol):
    kind: str

    def detect(self, path) -> bool: ...

    def unpack(self, ctx: UnpackContext) -> None: ...

    def repack(self, ctx: RepackContext): ...


_REGISTRY: dict[str, Backend] = {}


def register(backend: Backend) -> Backend:
    if backend.kind in _REGISTRY:
        raise RuntimeError(f"duplicate backend for kind {backend.kind!r}")
    _REGISTRY[backend.kind] = backend
    return backend


def get(kind: str) -> Backend:
    from ..errors import RomToolError

    try:
        return _REGISTRY[kind]
    except KeyError:
        raise RomToolError(
            f"no backend for image kind '{kind}' (known: {', '.join(sorted(_REGISTRY))})",
        ) from None


def kinds() -> list[str]:
    return sorted(_REGISTRY)


def detect(path) -> str | None:
    for kind, backend in _REGISTRY.items():
        try:
            if backend.detect(path):
                return kind
        except OSError:
            continue
    return None


def load_builtin() -> None:
    """Import every backend module under this package so it self-registers.

    Skipped: modules whose name starts with an underscore, and the registry
    module itself. A module that fails to import raises, so a broken backend is
    never silently missing.
    """
    import importlib
    import pkgutil

    for info in pkgutil.iter_modules(__path__):
        if info.name.startswith("_"):
            continue
        importlib.import_module(f"{__name__}.{info.name}")
