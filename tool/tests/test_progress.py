from __future__ import annotations

from romtool.progress import Progress


def test_progress_writes_nothing_without_a_console(capsys) -> None:
    bar = Progress("room", 2, "个镜像")
    bar.update(detail="a.img")
    bar.step()
    bar.close()
    assert capsys.readouterr().out == ""


def test_progress_rewrites_one_line_with_a_console(capsys) -> None:
    bar = Progress("room", 2, "个镜像")
    bar.live = True
    bar.update(1.0, "a.img")
    bar.close("done")
    out = capsys.readouterr().out
    assert "room [" in out
    assert "50%" in out
    assert "1/2 个镜像" in out
    assert out.endswith(chr(10))


def test_progress_truncates_a_long_detail(capsys) -> None:
    bar = Progress("room", 1)
    bar.live = True
    bar.close("x" * 80)
    out = capsys.readouterr().out
    assert "..." in out
    assert len(out) < 120

