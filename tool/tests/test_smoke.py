"""Smoke tests that need no ROM on disk: `python -m pytest tests -q`."""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

from romtool import backends, sparse
from romtool.image import detect_kind
from romtool.project import Project, list_projects


def test_detect_empty_and_missing(tmp_path: Path) -> None:
    empty = tmp_path / "empty.img"
    empty.write_bytes(b"")
    assert detect_kind(empty) == "empty"
    from romtool.errors import RomToolError

    with pytest.raises(RomToolError):
        detect_kind(tmp_path / "nope.img")


def test_detect_sparse_and_boot(tmp_path: Path) -> None:
    sparse_file = tmp_path / "a.img"
    sparse_file.write_bytes(struct.pack("<I", 0xED26FF3A) + b"\0" * 60)
    assert detect_kind(sparse_file) == "sparse"
    boot = tmp_path / "boot.img"
    boot.write_bytes(b"ANDROID!" + b"\0" * 4088)
    assert detect_kind(boot) == "boot"


def test_detect_erofs_uses_blkszbits(tmp_path: Path) -> None:
    head = bytearray(4096)
    struct.pack_into("<I", head, 1024, 0xE0F5E1E2)
    head[1036] = 12  # 4096-byte blocks
    image = tmp_path / "system.img"
    image.write_bytes(bytes(head))
    assert detect_kind(image) == "erofs"


def test_sparse_round_trip(tmp_path: Path) -> None:
    raw = tmp_path / "raw.img"
    payload = b"A" * 4096 + b"\0" * (4096 * 640) + b"B" * 4096
    raw.write_bytes(payload)
    sp = tmp_path / "sparse.img"
    sparse.sparsify(raw, sp, block_size=4096)
    assert sparse.is_sparse(sp)
    back = tmp_path / "back.img"
    sparse.unsparse(sp, back)
    assert back.read_bytes() == payload


def test_project_info_fields(tmp_path: Path) -> None:
    project = Project.create(tmp_path, "RT_demo 1.0")
    project.write_info("system", "erofs", block_size=4096, mount_point="system")
    assert project.read_info("system") == "erofs"
    assert project.read_info_fields("system")["block_size"] == "4096"
    assert [p.name for p in list_projects(tmp_path)] == ["RT_demo 1.0"]


def test_detect_vendor_boot(tmp_path: Path) -> None:
    vendor = tmp_path / "vendor_boot.img"
    vendor.write_bytes(b"VNDRBOOT" + b"\0" * 4088)
    assert detect_kind(vendor) == "boot"


def test_partition_name_keeps_inner_dots() -> None:
    from romtool.pipeline import partition_name

    assert partition_name(Path("engineering.aging.img")) == "engineering.aging"
    assert partition_name(Path("system.img")) == "system"
    assert partition_name(Path("RT_A72 16.1.0/product.img")) == "product"


def test_project_names_may_contain_spaces_and_dots(tmp_path: Path) -> None:
    project = Project.create(tmp_path, "RT_demo 1.0.2")
    assert project.config_dir.is_dir()
    assert project.root.name == "RT_demo 1.0.2"


def test_registry_imports_cleanly() -> None:
    backends.load_builtin()
    assert backends.kinds()


def test_unpack_skips_images_it_cannot_read(tmp_path: Path, caplog) -> None:
    import logging

    from romtool.pipeline import unpack_project

    project = Project.create(tmp_path, "RT_proj")
    (project.root / "vbmeta_system.img").write_bytes(b"\0" * 4096)
    caplog.set_level(logging.WARNING)
    # Tools are never reached for a skipped file, so a placeholder is enough.
    assert unpack_project(project, object()) == []
    assert "skipped" in caplog.text.lower()


def test_sparse_source_names_tree_after_source(tmp_path: Path, monkeypatch) -> None:
    """A sparse system.img must unpack into <project>/system, and leave no temp file."""
    from romtool import pipeline
    from romtool.context import UnpackContext

    project = Project.create(tmp_path, "RT_sp")
    source = project.root / "system.img"
    source.write_bytes(struct.pack("<I", 0xED26FF3A) + b"\0" * 60)

    seen: list[str] = []

    class FakeBackend:
        def unpack(self, ctx: UnpackContext) -> None:
            seen.append(ctx.name)
            ctx.tree_dir.mkdir()

    monkeypatch.setattr(pipeline, "detect_kind", lambda path: "sparse" if Path(path) == source else "erofs")
    monkeypatch.setattr(pipeline.sparse, "unsparse", lambda src, dst: Path(dst).write_bytes(b"erofs"))
    monkeypatch.setattr(pipeline.backends, "get", lambda kind: FakeBackend())

    assert pipeline.unpack_one(project, object(), source) == "erofs"
    assert seen == ["system"]
    assert seen == ["system"]
    assert (project.root / "system").is_dir()
    assert not (project.root / "system.unsparse.img").exists()
