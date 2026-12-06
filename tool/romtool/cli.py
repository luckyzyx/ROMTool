"""Command line surface. Every subcommand exits with a status a script can trust."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__, backends
from .errors import RomToolError
from .image import describe, detect_kind, human_size
from .log import get as get_log, prepare_streams, setup
from .project import Project, data_root, list_projects, project_name
from .tools import Toolbox, find_root


def self_check(tools: Toolbox, log, announce: bool) -> list[str]:
    """Check every declared binary on every start: cheap, and finds a broken tool
    chain before a long unpack rather than in the middle of one."""
    problems = tools.verify()
    for line in problems:
        log.error("[工具自检] %s", line)
    if problems:
        log.error(
            "[工具自检] %d 个工具不可用（共 %d 个）；放回 tools\\bin 或用 romtool tools list 核对清单",
            len(problems),
            len(tools),
        )
    elif announce:
        log.info("工具自检: %d 个工具就绪", len(tools))
    return problems


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="romtool",
        description="Android ROM unpack/repack toolkit",
    )
    parser.add_argument("--version", action="version", version=f"romtool {__version__}")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    parser.add_argument("--root", type=Path, help="install root (default: auto-detect)")
    sub = parser.add_subparsers(dest="command", required=False)

    p_det = sub.add_parser("detect", help="识别镜像类型")
    p_det.add_argument("files", nargs="+", type=Path)

    p_new = sub.add_parser("new", help="新建工程")
    p_new.add_argument("name")

    p_ls = sub.add_parser("list", help="列出工程与分区")
    p_ls.add_argument("project", nargs="?", type=Path)

    p_un = sub.add_parser("unpack", help="分解工程内的镜像")
    p_un.add_argument("project", type=Path)
    p_un.add_argument("--only", default="", help="逗号分隔的分区名")
    p_un.add_argument("--force", action="store_true")

    p_re = sub.add_parser("repack", help="合成镜像")
    p_re.add_argument("project", type=Path)
    p_re.add_argument("--only", default="")

    p_rom = sub.add_parser("rom", help="解压 ROM 压缩包到工程")
    p_rom.add_argument("archive", type=Path)
    p_rom.add_argument("--into", type=Path, required=True, help="工程目录（不存在则新建）")
    p_rom.add_argument("--force", action="store_true", help="工程里已有文件也照样解压")

    p_del = sub.add_parser("delete", help="删除工程目录")
    p_del.add_argument("project", type=Path)
    p_del.add_argument("-y", "--yes", action="store_true", help="确认删除")

    p_pl = sub.add_parser("payload", help="payload.bin / OTA zip 提取")
    p_pl.add_argument("payload", type=Path)
    p_pl.add_argument("-o", "--out", type=Path, help="输出目录（--list 时可省）")
    p_pl.add_argument("-p", "--partitions", default="")
    p_pl.add_argument("-l", "--list", action="store_true")

    p_t = sub.add_parser("tools", help="外部工具与清单")
    p_t.add_argument("action", choices=["list", "verify"], nargs="?", default="verify")

    p_m = sub.add_parser("menu", help="交互菜单")

    return parser


def main(argv: list[str] | None = None) -> int:
    # Before argparse: -h output and argument errors also go through sys.stdout.
    prepare_streams()
    parser = build_parser()
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    setup(verbose=args.verbose)
    log = get_log()
    try:
        install = find_root()
        root = (args.root or data_root(install)).resolve()
        tools = Toolbox(install)
        backends.load_builtin()
        command = args.command
        if command is None:
            command = "menu"
        if command != "tools":  # `tools` reports the same thing itself
            self_check(tools, log, announce=(command == "menu"))
        if command == "detect":
            for path in args.files:
                kind = detect_kind(path)
                log.info(describe(path, kind))
            return 0
        if command == "new":
            project = Project.create(root, project_name(args.name))
            log.info("created %s", project.root)
            return 0
        if command == "list":
            return _cmd_list(root, args.project)
        if command == "tools":
            if args.action == "list":
                for name in sorted(tools._entries):
                    item = tools._entries[name]
                    log.info("%-12s %-28s %s", name, item.version, item.path.name)
                return 0
            problems = tools.verify()
            for line in problems:
                log.error(line)
            log.info("%d tools checked, %d problems", len(tools._entries), len(problems))
            return 0 if not problems else 2
        if command == "menu":
            from .menu import run_menu

            return run_menu(root, tools)
        if command == "unpack":
            from .pipeline import unpack_project

            project = Project.open(resolve_project(args.project, root))
            only = {n.strip() for n in args.only.split(",") if n.strip()} or None
            for name, kind in unpack_project(project, tools, only, force=args.force):
                log.info("ok  %s -> %s", name, kind)
            return 0
        if command == "repack":
            from .pipeline import repack_project

            project = Project.open(resolve_project(args.project, root))
            only = {n.strip() for n in args.only.split(",") if n.strip()} or None
            for path in repack_project(project, tools, only):
                log.info("ok  %s", path)
            return 0
        if command == "rom":
            from .rom import extract_rom

            target = args.into if args.into.is_absolute() else root / args.into
            if target.is_dir():
                project = Project.open(target)
            else:
                target = target.with_name(project_name(target.name))
                project = Project.create(target.parent, target.name)
            for name in extract_rom(tools, args.archive, project, overwrite=args.force):
                log.debug("extracted %s", name)
            return 0
        if command == "delete":
            from .project import delete_project, usage

            project = Project(resolve_project(args.project, root))
            if not args.yes:
                files, total = usage(project.root) if project.root.is_dir() else (0, 0)
                log.info("[需要确认] 将删除 %s：%d 个文件，%s", project.root, files, human_size(total))
                log.info("  确认无误后加 --yes 执行")
                return 2
            files, total = delete_project(project, root)
            log.info("已删除 %s（%d 个文件，%s）", args.project, files, human_size(total))
            return 0
        if command == "payload":
            from .backends.payload import dump_payload, list_payload

            if args.list and args.out is None:
                return list_payload(tools, args.payload)
            if args.out is None:
                parser.error("payload needs -o/--out unless --list is given")
            return dump_payload(tools, args.payload, args.out, args.partitions, args.list)
        parser.error(f"unhandled command {command}")
        return 2
    except RomToolError as exc:
        log.error("[错误] %s", exc)
        if args.verbose:
            raise
        return 1
    except KeyboardInterrupt:
        log.error("[已取消]")
        return 130


def resolve_project(value: Path, root: Path) -> Path:
    """Project arguments are named relative to the data root, but still accept a real path."""
    if value.is_absolute():
        return value
    candidate = root / value
    if candidate.exists():
        return candidate
    prefixed = root / project_name(value.name) if value.parent == Path(".") and value.name else None
    if prefixed is not None and prefixed.exists():
        return prefixed
    return value


def _cmd_list(root: Path, project: Path | None) -> int:
    log = get_log()
    if project is not None:
        proj = Project.open(resolve_project(project, root))
        log.info("工程 %s", proj.root)
        for state in proj.partitions():
            ready = "ok" if state.tree_dir.is_dir() else "缺目录"
            log.info("  %-16s %-8s %s", state.name, state.kind, ready)
        return 0
    projects = list_projects(root)
    if not projects:
        log.info("没有工程（工程 = 以 RT 开头、且含 config 子目录的目录）")
        return 0
    for path in projects:
        log.info("%s", path.name)
    return 0
