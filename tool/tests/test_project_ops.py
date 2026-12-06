from __future__ import annotations

from pathlib import Path

import pytest

from romtool.errors import RomToolError
from romtool.project import Project, delete_project, list_projects, project_name, usage
from romtool.rom import archives, extract_rom


class FakeProc:
    """stands in for a 7-Zip child: scripted output, scripted exit status."""

    def __init__(self, lines: list[str], code: int = 0) -> None:
        self.stdout = iter(lines)
        self.code = code

    def wait(self) -> int:
        return self.code


class FakeTools:
    """collects tool calls instead of starting 7-Zip."""

    def __init__(self, lines: list[str] | None = None, code: int = 0) -> None:
        self.calls: list[tuple[str, list[str]]] = []
        self.lines = lines or []
        self.code = code

    def run(self, name: str, args: list[str], **kwargs: object) -> None:
        self.calls.append((name, args))

    def stream(self, name: str, args: list[str], **kwargs: object) -> FakeProc:
        self.calls.append((name, args))
        return FakeProc(self.lines, self.code)


def _project(tmp_path: Path) -> Project:
    project = Project.create(tmp_path, "RT_demo")
    (project.root / "system.img").write_bytes(b"\0" * 16)
    return project


def test_archives_lists_only_archives(tmp_path: Path) -> None:
    for name in ("b.7z", "a.zip", "notes.txt"):
        (tmp_path / name).write_bytes(b"x")
    assert [p.name for p in archives(tmp_path)] == ["a.zip", "b.7z"]


def test_archives_scans_every_folder_given(tmp_path: Path) -> None:
    root, data = tmp_path / "root", tmp_path / "data"
    root.mkdir()
    data.mkdir()
    (root / "at-root.zip").write_bytes(b"x")
    (data / "in-data.7z").write_bytes(b"x")
    (data / "not-an-archive.txt").write_bytes(b"x")
    assert [p.name for p in archives(data, root)] == ["at-root.zip", "in-data.7z"]
    assert [p.name for p in archives(tmp_path / "missing", root)] == ["at-root.zip"]


def test_project_name_adds_the_rt_prefix_once() -> None:
    assert project_name("A72") == "RT_A72"
    assert project_name(" RT_A72 ") == "RT_A72"
    assert project_name("rt_lower") == "rt_lower"
    with pytest.raises(RomToolError):
        project_name("   ")


def test_list_projects_keeps_only_rt_directories(tmp_path: Path) -> None:
    for name in ("RT_A72", "rt_lower", "ColorOS7", "OLD_stale"):
        (tmp_path / name / "config").mkdir(parents=True)
    (tmp_path / "RT_no_config").mkdir()
    assert [p.name for p in list_projects(tmp_path)] == ["RT_A72", "rt_lower"]


def test_extract_rom_runs_7za_into_project(tmp_path: Path) -> None:
    archive = tmp_path / "rom.zip"
    archive.write_bytes(b"x" * 64)
    project = Project.create(tmp_path, "RT_fresh")
    tools = FakeTools(lines=["  0%\n", " 100%\n"])
    extract_rom(tools, archive, project)
    assert tools.calls[0][0] == "7za"
    assert f"-o{project.root}" in tools.calls[0][1]
    assert "-bsp1" in tools.calls[0][1]


def test_extract_rom_reports_a_failing_7za(tmp_path: Path) -> None:
    archive = tmp_path / "rom.zip"
    archive.write_bytes(b"x")
    project = Project.create(tmp_path, "RT_failing")
    tools = FakeTools(lines=[" 50%", "ERROR: broken"], code=2)
    with pytest.raises(RomToolError, match="broken"):
        extract_rom(tools, archive, project)


def test_extract_rom_refuses_a_project_that_already_holds_files(tmp_path: Path) -> None:
    archive = tmp_path / "rom.zip"
    archive.write_bytes(b"x")
    project = _project(tmp_path)
    with pytest.raises(RomToolError, match="already holds"):
        extract_rom(FakeTools(), archive, project)


def test_usage_counts_files_and_bytes(tmp_path: Path) -> None:
    project = _project(tmp_path)
    assert usage(project.root) == (1, 16)


def test_delete_project_removes_the_tree(tmp_path: Path) -> None:
    project = _project(tmp_path)
    files, total = delete_project(project, tmp_path / "install")
    assert (files, total) == (1, 16)
    assert not project.root.exists()


def test_delete_project_refuses_a_directory_without_config(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(RomToolError, match="not a project"):
        delete_project(Project(plain), tmp_path / "install")


def test_delete_project_refuses_when_the_tool_lives_inside_it(tmp_path: Path) -> None:
    project = _project(tmp_path)
    with pytest.raises(RomToolError, match="tool itself lives under it"):
        delete_project(project, project.root / "install")
    assert project.root.is_dir()

def test_resolve_project_falls_back_to_the_rt_prefix(tmp_path: Path) -> None:
    from romtool.cli import resolve_project

    (tmp_path / "RT_T 1.0").mkdir()
    assert resolve_project(Path("T 1.0"), tmp_path) == tmp_path / "RT_T 1.0"
    assert resolve_project(Path("RT_T 1.0"), tmp_path) == tmp_path / "RT_T 1.0"
    assert resolve_project(Path("missing"), tmp_path) == Path("missing")
