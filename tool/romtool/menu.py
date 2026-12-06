"""Interactive menu. Thin wrapper over the same functions the CLI calls."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from . import __version__
from .errors import RomToolError
from .image import human_size
from .log import get as get_log
from .project import Project, list_projects, project_name
from .tools import Toolbox


def _clear() -> None:
    """Wipe the console on every menu jump, the way the old cls-based menu did.

    Only when we own a real console: piped output and pytest must keep their text.
    """
    if not sys.stdout.isatty():
        return
    os.system("cls" if os.name == "nt" else "clear")


def run_menu(root: Path, tools: Toolbox) -> int:
    log = get_log()
    _clear()
    log.info("romtool %s  (%s)", __version__, root)
    while True:
        projects = list_projects(root)
        log.info("")
        log.info("工程:")
        if projects:
            for i, path in enumerate(projects, 1):
                log.info("  [%d] %s", i, path.name)
        else:
            log.info("  （无）")
        log.info("  [9] 新建工程   [55] 解压 ROM   [0] 退出")
        choice = _ask("选择: ")
        if choice in ("0", "q", ""):
            return 0
        if choice == "9":
            _clear()
            name = _ask("工程名: ")
            try:
                Project.create(root, project_name(name))
                log.info("已创建 %s", root / name)
            except RomToolError as exc:
                log.error("[错误] %s", exc)
            continue
        if choice == "55":
            _clear()
            _extract_prompt(root, tools)
            continue
        if choice.isdigit() and 1 <= int(choice) <= len(projects):
            project_menu(Project.open(projects[int(choice) - 1]), tools)
            _clear()
            continue
        log.error("无效选择: %s", choice)


def project_menu(project: Project, tools: Toolbox) -> None:
    log = get_log()
    _clear()
    while True:
        log.info("")
        log.info("工程 %s", project.name)
        log.info("  [1] 分解镜像   [2] 合成镜像")
        log.info("  [3] 提取 payload/OTA   [4] 合成 super")
        log.info("  [5] 删除工程   [8] 工具自检   [0] 返回")
        choice = _ask("选择: ")
        if choice in ("0", ""):
            return
        try:
            if choice == "1":
                from .pipeline import unpack_project

                for name, kind in unpack_project(project, tools):
                    log.info("ok  %s -> %s", name, kind)
            elif choice == "2":
                from .pipeline import repack_project

                for path in repack_project(project, tools):
                    log.info("ok  %s", path)
            elif choice == "3":
                _payload_prompt(project, tools)
            elif choice == "4":
                _super_prompt(project, tools)
            elif choice == "5":
                if _delete_prompt(project, tools):
                    return
            elif choice == "8":
                problems = tools.verify()
                for line in problems:
                    log.error(line)
                log.info("自检完成：%d 个问题", len(problems))
            else:
                log.info("该功能尚未接线")
        except RomToolError as exc:
            log.error("[错误] %s", exc)


def _extract_prompt(root: Path, tools: Toolbox) -> None:
    """Ask which archive to unpack and into which project, then unpack it."""
    from .rom import archives, extract_rom

    log = get_log()
    # ROMs are dropped next to the tool (the repo root), projects live under the data root.
    drop = tools.root.parent
    folders = [root, drop] if drop != root else [root]
    found = archives(*folders)
    if not found:
        log.error("没有找到 ROM 压缩包（%s 下的 .zip/.7z）", "、".join(str(p) for p in folders))
        return
    for i, path in enumerate(found, 1):
        log.info("  [%d] %s  (%s)", i, path.name, human_size(path.stat().st_size))
    pick = _ask("选择压缩包: ")
    if not pick.isdigit() or not 1 <= int(pick) <= len(found):
        log.error("无效选择: %s", pick)
        return
    archive = found[int(pick) - 1]
    name = project_name(_ask(f"解压到工程（回车 = {archive.stem}）: ") or archive.stem)
    target = root / name
    if target.is_dir():
        project = Project.open(target)
        overwrite = True
    else:
        try:
            project = Project.create(root, name)
        except RomToolError as exc:
            log.error("[错误] %s", exc)
            return
        overwrite = False
    try:
        extract_rom(tools, archive, project, overwrite=overwrite)
    except RomToolError as exc:
        log.error("[错误] %s", exc)


def _payload_prompt(project: Project, tools: Toolbox) -> None:
    """Extract partitions from a payload.bin or an OTA zip into the project itself."""
    _clear()
    from .backends.payload import dump_payload

    log = get_log()
    answer = _ask("payload.bin / OTA zip 路径（回车 = 工程内的 payload.bin）: ")
    source = Path(answer) if answer else project.root / "payload.bin"
    if not source.is_absolute():
        source = project.root / source
    parts = _ask("只要哪些分区（逗号分隔，回车 = 全部）: ")
    dump_payload(tools, source, project.root, parts, False)


def _super_prompt(project: Project, tools: Toolbox) -> None:
    """Repack only the super partition, the way the old menu entry [4] did."""
    _clear()
    from .pipeline import repack_project

    log = get_log()
    names = [state.name for state in project.partitions() if state.kind == "super"]
    if not names:
        log.info("工程里没有 super 分区（先分解一个 super.img）")
        return
    for path in repack_project(project, tools, only=set(names)):
        log.info("ok  %s", path)


def _delete_prompt(project: Project, tools: Toolbox) -> bool:
    """Confirm, then delete the project. True means the menu must back out of it."""
    _clear()
    from .project import delete_project, usage

    log = get_log()
    files, total = usage(project.root)
    log.info("将删除 %s（%d 个文件，%s）", project.root, files, human_size(total))
    if _ask("确认删除？输入 yes 继续: ").lower() not in ("yes", "y"):
        log.info("已取消")
        return False
    try:
        files, total = delete_project(project, tools.root)
    except RomToolError as exc:
        log.error("[错误] %s", exc)
        return False
    log.info("已删除 %d 个文件，释放 %s", files, human_size(total))
    return True

def _ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        return ""
