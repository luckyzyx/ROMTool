"""dat / br containers: naming, candidate scan, and the conversions themselves."""

from __future__ import annotations

from pathlib import Path

from romtool import br, dat
from romtool.pipeline import candidate_images, partition_name, segment_base, wrapper_of


def test_partition_name_peels_a_wrapper_before_the_suffix() -> None:
    assert partition_name(Path("system.img.br")) == "system"
    assert partition_name(Path("system.new.dat")) == "system"
    assert partition_name(Path("engineering.aging.img")) == "engineering.aging"
    assert partition_name(Path("boot.img")) == "boot"


def test_wrapper_of_names_the_container() -> None:
    assert wrapper_of(Path("system.img.br")) == "br"
    assert wrapper_of(Path("vendor.new.dat")) == "dat"
    assert wrapper_of(Path("boot.img")) == ""


def test_candidate_images_keeps_the_container_but_drops_its_segments(tmp_path: Path) -> None:
    for name in ("system.new.dat", "system.new.dat.1", "system.new.dat.2", "system.transfer.list"):
        (tmp_path / name).write_bytes(b"x")
    (tmp_path / "config_info").write_text("erofs\n", encoding="utf-8")
    assert [p.name for p in candidate_images(tmp_path)] == ["system.new.dat"]


def test_candidate_images_represents_a_split_only_set_once(tmp_path: Path) -> None:
    for name in ("vendor.new.dat.1", "vendor.new.dat.2", "vendor.transfer.list"):
        (tmp_path / name).write_bytes(b"x")
    found = candidate_images(tmp_path)
    assert [p.name for p in found] == ["vendor.new.dat"]


def test_segment_base_only_matches_numbered_dat_files() -> None:
    assert segment_base(Path("system.new.dat.7")) == Path("system.new.dat")
    assert segment_base(Path("system.new.dat")) is None
    assert segment_base(Path("system.img")) is None


def test_merge_segments_writes_the_target_and_leaves_the_source(tmp_path: Path) -> None:
    (tmp_path / "system.new.dat").write_bytes(b"first")
    (tmp_path / "system.new.dat.2").write_bytes(b"C")
    (tmp_path / "system.new.dat.1").write_bytes(b"B")
    target = tmp_path / "merged.dat"
    dat.merge_segments(tmp_path, "system.new.dat", target=target)
    assert target.read_bytes() == b"BC"
    assert (tmp_path / "system.new.dat").read_bytes() == b"first"


def _sparse_free_image(path: Path) -> bytes:
    block = dat.BLOCK
    data = bytearray(block * 8)
    data[0:4] = b"DATA"
    data[block * 3: block * 3 + 4] = b"MIDL"
    data[block * 7: block * 7 + 4] = b"TAIL"
    path.write_bytes(bytes(data))
    return bytes(data)


def test_dat_roundtrip_keeps_every_block(tmp_path: Path) -> None:
    image = tmp_path / "system.img"
    expected = _sparse_free_image(image)
    transfer, new_dat = dat.img2sdat(image, tmp_path / "out", "system")
    assert transfer.name == "system.transfer.list"
    assert new_dat.name == "system.new.dat"
    ops = transfer.read_text(encoding="utf-8").splitlines()
    assert ops[1] == "8"
    assert any(line.startswith("zero ") for line in ops)
    rebuilt = dat.sdat2img(transfer, new_dat, tmp_path / "back.img")
    assert rebuilt.read_bytes() == expected


def test_dat_roundtrip_survives_split_segments(tmp_path: Path) -> None:
    image = tmp_path / "system.img"
    expected = _sparse_free_image(image)
    transfer, new_dat = dat.img2sdat(image, tmp_path / "out", "system")
    payload = new_dat.read_bytes()
    half = len(payload) // 2
    new_dat.unlink()
    (tmp_path / "out" / "system.new.dat.1").write_bytes(payload[:half])
    (tmp_path / "out" / "system.new.dat.2").write_bytes(payload[half:])
    merged = tmp_path / "out" / "merged.dat"
    dat.merge_segments(tmp_path / "out", "system.new.dat", target=merged)
    assert merged.read_bytes() == payload
    rebuilt = dat.sdat2img(transfer, merged, tmp_path / "back.img")
    assert rebuilt.read_bytes() == expected


def test_br_roundtrip_is_lossless(tmp_path: Path) -> None:
    source = tmp_path / "boot.img"
    source.write_bytes(b"ANDROID!" + bytes(range(256)) * 64)
    packed = br.compress_file(source, source.with_suffix(".img.br"), quality=3)
    back = br.decompress_file(packed, tmp_path / "boot.back.img")
    assert back.read_bytes() == source.read_bytes()
