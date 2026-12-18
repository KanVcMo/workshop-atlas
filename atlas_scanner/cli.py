from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import __version__
from .discovery import GAME_SPECS, Environment, discover_environment
from .engine import scan_environment


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            try:
                reconfigure(encoding="utf-8")
            except (OSError, ValueError):
                pass


def _parse_only(values: Optional[Sequence[str]]) -> Optional[List[str]]:
    if not values:
        return None
    games: List[str] = []
    for value in values:
        for part in value.split(","):
            game = part.strip().lower()
            if not game:
                continue
            if game not in GAME_SPECS:
                raise argparse.ArgumentTypeError(
                    f"未知游戏 {game!r}，可选：{', '.join(GAME_SPECS.keys())}"
                )
            games.append(game)
    return games


def _parse_custom_dirs(values: Optional[Sequence[str]]) -> List[Tuple[str, Path]]:
    result: List[Tuple[str, Path]] = []
    for value in values or []:
        if "=" not in value:
            raise argparse.ArgumentTypeError("--add-dir 需要使用 GAME=PATH，例如 starbound=/path/to/mod.pak")
        game, raw_path = value.split("=", 1)
        game = game.strip().lower()
        if game not in GAME_SPECS:
            raise argparse.ArgumentTypeError(
                f"未知游戏 {game!r}，可选：{', '.join(GAME_SPECS.keys())}"
            )
        if not raw_path.strip():
            raise argparse.ArgumentTypeError("--add-dir 的路径不能为空")
        result.append((game, Path(raw_path).expanduser()))
    return result


def _mark(ok: bool) -> str:
    return "[OK]" if ok else "[--]"


def print_discovery(environment: Environment) -> None:
    print(f"工坊星图扫描器 v{__version__} · 环境发现")
    print(f"平台：{environment.platform}")
    print("Steam 根目录：")
    if environment.steam_bases:
        for path in environment.steam_bases:
            print(f"  - {path}{'' if path.exists() else '（不存在）'}")
    else:
        print("  （未检测到）")
    print("Steam 库：")
    if environment.libraries:
        for path in environment.libraries:
            print(f"  - {path}{'' if path.exists() else '（不存在）'}")
    else:
        print("  （未检测到）")
    print("游戏：")
    for game_id, game in environment.games.items():
        installed = "已安装" if game.installed else "未发现"
        print(f"  {_mark(game.installed or bool(game.candidates))} {game.label}（{game_id}）：{installed}")
        if game.install_dir:
            print(f"      安装目录：{game.install_dir}")
        for directory in game.local_mod_dirs:
            print(f"      本地模组：{directory}")
        for directory in game.workshop_dirs:
            print(f"      创意工坊：{directory}")
        print(f"      待扫描候选：{len(game.candidates)}")
    for warning in environment.warnings:
        print(f"提示：{warning}")


def print_scan_summary(report: Dict[str, Any], output_label: Optional[str] = None) -> None:
    summary = report["summary"]
    host = report["host"]
    print(
        f"工坊星图扫描器 v{report['scannerVersion']} · {host['platform']} / {host['architecture']}"
    )
    print(
        "汇总："
        f"解析 {summary['parsedMods']} 个包 · "
        f"失败 {summary['failedCandidates']} 个 · "
        f"有依赖/顺序声明 {summary['modsWithDependencies']} 个 · "
        f"关系 {summary['relations']} 条（未找到必需/可选 {summary['unresolvedRelations']}）"
    )

    environment = report["environment"]
    game_ids = list(environment.get("games", {}).keys()) or sorted(
        set(summary["byGame"].keys()) | set(report.get("errors", []))
    )
    for game_id in game_ids:
        game_env = environment.get("games", {}).get(game_id, {})
        label = GAME_SPECS.get(game_id, {}).get("label", game_id)
        stats = summary["byGame"].get(game_id)
        if not stats:
            detected = bool(game_env.get("installed") or game_env.get("localModDirs") or game_env.get("workshopDirs"))
            print(f"\n{_mark(detected)} {label}（{game_id}）：{'未发现模组' if detected else '本机未发现'}")
            continue
        print(
            f"\n{_mark(True)} {label}（{game_id}）："
            f"解析 {stats['parsed']} · 失败 {stats['failed']} · "
            f"有依赖/顺序声明 {stats['withDependencies']} · 关系 {stats['relations']}"
        )
        if game_env.get("installDir"):
            print(f"   游戏目录：{game_env['installDir']}")
        for workshop_dir in game_env.get("workshopDirs", []):
            print(f"   创意工坊：{workshop_dir}")
        for local_dir in game_env.get("localModDirs", []):
            print(f"   本地模组：{local_dir}")

        insight = report.get("insights", {}).get(game_id, {})
        top = [
            item
            for item in insight.get("topDependencies", [])
            if item["requiredBy"] or item["optionalBy"]
        ]
        if not top:
            top = [
                item
                for item in insight.get("topDependencies", [])
                if item["loadAfterBy"] and not item["requiredBy"] and not item["optionalBy"]
            ][:3]
        if top:
            has_functional = any(item["requiredBy"] or item["optionalBy"] for item in top)
            print("   被依赖最多的节点：" if has_functional else "   被声明为加载顺序锚点的节点：")
            for item in top[:6]:
                parts = [f"必需 {item['requiredBy']}", f"可选 {item['optionalBy']}"]
                if item["loadAfterBy"]:
                    parts.append(f"顺序 {item['loadAfterBy']}")
                if item["transitiveRequiredBy"] != item["requiredBy"]:
                    parts.append(f"传递 {item['transitiveRequiredBy']}")
                print(f"     - {item['name']}（{item['internalName']}）：{' / '.join(parts)}")
        missing = insight.get("missingDependencies", [])
        if missing:
            print(f"   未在当前扫描范围找到的声明（{len(missing)}）：")
            for item in missing[:6]:
                type_label = "必需" if item["type"] == "requires" else "可选"
                print(f"     - {item['fromName']} → {item['targetRef']}（{type_label}）")
            if len(missing) > 6:
                print(f"     … 另有 {len(missing) - 6} 条，详见 JSON 的 insights")
        warning_count = len([mod for mod in report["mods"] if mod.get("game") == game_id and mod.get("warnings")])
        if warning_count:
            print(f"   含解析提示的包：{warning_count}")

    errors = report.get("errors", [])
    if errors:
        print(f"\n解析失败（{len(errors)}）：")
        for error in errors[:8]:
            print(f"  - {error['game']} · {error['path']}\n    {error['errorType']}: {error['message']}")
        if len(errors) > 8:
            print(f"  … 另有 {len(errors) - 8} 条，详见 JSON")

    if output_label:
        print(f"\nJSON 报告：{output_label}")
    print("\n扫描为只读操作：没有修改、移动或删除任何游戏与模组文件。")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atlas_scan.py",
        description="工坊星图本地扫描器：只读扫描 Starbound、Garry's Mod、tModLoader 的本地模组与创意工坊包。",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command")

    scan = subparsers.add_parser("scan", help="扫描本机模组并输出统一 JSON")
    scan.add_argument("--steam-root", action="append", type=Path, help="手动指定 Steam 根目录，可重复")
    scan.add_argument("--library", action="append", type=Path, help="手动指定 Steam 库根目录，可重复")
    scan.add_argument(
        "--add-dir",
        action="append",
        metavar="GAME=PATH",
        help="追加自定义模组文件、目录或容器，如 starbound=/path/to/mod.pak，可重复",
    )
    scan.add_argument("--only", action="append", metavar="GAME[,GAME]", help="只扫描指定游戏：starbound,gmod,tmod")
    scan.add_argument("--output", type=Path, help="把完整 JSON 报告写入文件；使用 - 输出到标准输出")
    scan.add_argument("--json", action="store_true", help="把完整 JSON 输出到标准输出")
    scan.add_argument("--no-hash", action="store_true", help="跳过 SHA-256（速度更快，但缺少文件指纹）")
    scan.add_argument("--redact-paths", action="store_true", help="把报告中的用户主目录替换为 ~，便于分享")
    scan.add_argument("--progress", action="store_true", help="显示逐个包的扫描进度")

    discover = subparsers.add_parser("discover", help="只发现 Steam 库、游戏目录与候选模组")
    discover.add_argument("--steam-root", action="append", type=Path, help="手动指定 Steam 根目录，可重复")
    discover.add_argument("--library", action="append", type=Path, help="手动指定 Steam 库根目录，可重复")
    discover.add_argument("--add-dir", action="append", metavar="GAME=PATH", help="追加自定义路径，可重复")
    discover.add_argument("--only", action="append", metavar="GAME[,GAME]", help="只发现指定游戏")
    discover.add_argument("--json", action="store_true", help="以 JSON 输出发现结果")
    return parser


def _discover_from_args(args: argparse.Namespace) -> Environment:
    try:
        only = _parse_only(args.only)
        custom = _parse_custom_dirs(args.add_dir)
    except argparse.ArgumentTypeError as error:
        raise SystemExit(f"参数错误：{error}")
    return discover_environment(
        steam_roots=args.steam_root,
        extra_libraries=args.library,
        custom_dirs=custom,
        only_games=only,
    )


def _redact_home(value: Any, home: str) -> Any:
    if isinstance(value, str):
        return value.replace(home, "~") if home else value
    if isinstance(value, list):
        return [_redact_home(item, home) for item in value]
    if isinstance(value, dict):
        return {key: _redact_home(item, home) for key, item in value.items()}
    return value


def main(argv: Optional[Sequence[str]] = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args_list = list(argv) if argv is not None else sys.argv[1:]
    if not args_list:
        args_list = ["scan"]
    args = parser.parse_args(args_list)
    if args.command == "discover":
        environment = _discover_from_args(args)
        if args.json:
            print(json.dumps(environment.to_dict(), ensure_ascii=False, indent=2))
        else:
            print_discovery(environment)
        return 0
    if args.command != "scan":
        parser.print_help()
        return 2

    environment = _discover_from_args(args)
    progress = None
    if args.progress and not args.json and (args.output is None or str(args.output) == "-"):
        def progress(message: str) -> None:
            print(message, file=sys.stderr)

    report = scan_environment(environment, include_hash=not args.no_hash, progress=progress)
    export_report = _redact_home(report, str(Path.home())) if args.redact_paths else report
    json_text = json.dumps(export_report, ensure_ascii=False, indent=2)

    if args.output is not None and str(args.output) != "-":
        output_path: Path = args.output
        if output_path.parent and not output_path.parent.exists():
            output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json_text + "\n", encoding="utf-8")
        if args.json:
            print(json_text)
        else:
            print_scan_summary(report, str(output_path))
    elif args.json or (args.output is not None and str(args.output) == "-"):
        print(json_text)
    else:
        print_scan_summary(report)
    return 0

