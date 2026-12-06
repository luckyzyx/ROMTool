from __future__ import annotations

from romtool.cli import self_check


class FakeLog:
    def __init__(self) -> None:
        self.lines: list[tuple[str, str]] = []

    def error(self, fmt: str, *args: object) -> None:
        self.lines.append(("error", fmt % args))

    def info(self, fmt: str, *args: object) -> None:
        self.lines.append(("info", fmt % args))


class FakeTools:
    def __init__(self, problems: list[str]) -> None:
        self.problems = problems

    def verify(self) -> list[str]:
        return list(self.problems)

    def __len__(self) -> int:
        return 20


def test_self_check_stays_quiet_when_no_console_is_waiting() -> None:
    log = FakeLog()
    assert self_check(FakeTools([]), log, announce=False) == []
    assert log.lines == []


def test_self_check_confirms_a_clean_toolchain_for_the_menu() -> None:
    log = FakeLog()
    self_check(FakeTools([]), log, announce=True)
    assert log.lines == [("info", "工具自检: 20 个工具就绪")]


def test_self_check_lists_every_broken_tool() -> None:
    log = FakeLog()
    self_check(FakeTools(["missing: mkfs.erofs -> x"]), log, announce=True)
    kinds = [kind for kind, _line in log.lines]
    assert kinds == ["error", "error"]
    assert "mkfs.erofs" in log.lines[0][1]
    assert "1 个工具不可用" in log.lines[1][1]
