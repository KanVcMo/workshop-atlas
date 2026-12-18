from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..models import DependencyRef, ModRecord, clean_text, dependency_lists


# Unturned 的地图 Config.json 是「带注释的 JSON」，实测样本里既有 `//` 行尾注释，
# 也有把整个字段注释掉的情况（California2 的 RequiredWorkshopFileIds 就是被注释的）。
# 所以解析前必须先剥离注释与尾逗号，否则 json.loads 会在第 32 行报错。
MAX_CONFIG_BYTES = 8 * 1024 * 1024

# 资产类别目录：Unturned 的 Bundles/ 与 masterbundle 包都按这些类别组织。
# 用作 tags 与 extra 的推断依据，全部来自实测目录结构，不做猜测性补充。
ASSET_CATEGORY_DIRS = (
    "Items",
    "Objects",
    "Vehicles",
    "NPCs",
    "Effects",
    "Resources",
    "Rewards",
    "Spawns",
    "Animals",
)

MAP_MARKER_FILES = ("Level.hierarchy", "Level", "Map.png", "Chart.png")


class ConfigParseError(ValueError):
    """Config.json 剥离注释后仍无法解析成 JSON 对象。"""


def strip_json_comments(text: str) -> str:
    """剥离 JSON 里的行注释 / 块注释与尾逗号，返回可交给 json.loads 的文本。

    只处理字符串字面量之外的位置。写成逐字符扫描而不是正则，是因为
    正则要在「字符串里的 //」和「注释的 //」之间做区分，很容易在
    `"Feedback": "https://steamcommunity.com/..."` 这种含 `//` 的 URL 上误伤——
    实测 Config.json 里正好有这么一条。
    """
    return _strip_trailing_commas(_strip_comments(text))


def _strip_comments(text: str) -> str:
    """只剥离注释，不碰尾逗号（尾逗号单独统计，便于排查）。"""
    out: List[str] = []
    index = 0
    length = len(text)
    in_string = False
    while index < length:
        char = text[index]
        if in_string:
            out.append(char)
            if char == "\\" and index + 1 < length:
                # 转义字符整体保留，避免把 \" 当成字符串结束。
                out.append(text[index + 1])
                index += 2
                continue
            if char == '"':
                in_string = False
            index += 1
            continue

        if char == '"':
            in_string = True
            out.append(char)
            index += 1
            continue

        # 行注释：// 到行尾（保留换行，行号不变便于报错定位）
        if char == "/" and index + 1 < length and text[index + 1] == "/":
            while index < length and text[index] not in "\r\n":
                index += 1
            continue

        # 块注释：/* ... */，未闭合时直接吃到结尾
        if char == "/" and index + 1 < length and text[index + 1] == "*":
            index += 2
            while index < length:
                if text[index] == "*" and index + 1 < length and text[index + 1] == "/":
                    index += 2
                    break
                index += 1
            continue

        out.append(char)
        index += 1

    return "".join(out)


def _strip_trailing_commas(text: str) -> str:
    """删除 `,` 紧跟 `}` 或 `]` 的尾逗号（同样跳过字符串内部）。"""
    out: List[str] = []
    index = 0
    length = len(text)
    in_string = False
    while index < length:
        char = text[index]
        if in_string:
            out.append(char)
            if char == "\\" and index + 1 < length:
                out.append(text[index + 1])
                index += 2
                continue
            if char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            out.append(char)
            index += 1
            continue
        if char == ",":
            lookahead = index + 1
            while lookahead < length and text[lookahead] in " \t\r\n":
                lookahead += 1
            if lookahead < length and text[lookahead] in "}]":
                # 跳过这个逗号
                index += 1
                continue
        out.append(char)
        index += 1
    return "".join(out)


def load_config_json(path: Path) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """解析 Unturned 的 Config.json，返回 (数据, 剥离统计)。

    剥离统计用于排查：调用方需要知道「这份文件到底有没有注释」，
    而不只是「解析成功了」。
    """
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    without_comments = _strip_comments(raw)
    stripped = _strip_trailing_commas(without_comments)
    stats = {
        "rawBytes": len(raw.encode("utf-8", errors="replace")),
        # 用「剥离后是否变短」判断有没有注释，比在原文里找 "//" 准：
        # 原文里的 // 可能只是 URL 的一部分，并不构成注释。
        "commentsRemoved": without_comments != raw,
        "hadBlockComments": "/*" in raw,
        "trailingCommasRemoved": stripped != without_comments,
        "changed": stripped != raw,
    }
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError as error:
        raise ConfigParseError(
            f"Config.json 剥离注释后仍不是合法 JSON：{error.msg}（第 {error.lineno} 行）"
        ) from error
    if not isinstance(data, dict):
        raise ConfigParseError("Config.json 根节点不是 JSON 对象")
    return data, stats


def _scan_tree(root: Path) -> Tuple[int, int]:
    """一次遍历同时算出「文件数」和「总字节数」。

    早先拆成两个函数各跑一次 rglob，像 3711646503（24720 个文件）这种
    资产包会被遍历两遍，整批扫描多花约 2 秒。合并成单次 os.walk 后
    只走一遍目录树。符号链接不跟随也不计入，避免环状目录把扫描拖死。
    """
    file_count = 0
    total_size = 0
    try:
        for dirpath, _dirnames, filenames in os.walk(root, followlinks=False):
            for filename in filenames:
                file_count += 1
                try:
                    stat = os.lstat(os.path.join(dirpath, filename))
                except OSError:
                    continue
                if stat.st_size:
                    total_size += stat.st_size
    except OSError:
        return file_count, total_size
    return file_count, total_size


def _entries(path: Path) -> List[Path]:
    try:
        return list(path.iterdir())
    except OSError:
        return []


def _detect_structure(path: Path) -> Dict[str, Any]:
    """从目录结构推断模组类型，全部基于实测存在的目录/文件。"""
    has_config = (path / "Config.json").is_file()
    has_bundles = (path / "Bundles").is_dir()
    has_localization = (path / "Localization").is_dir() or (path / "Translations").is_dir()
    has_spawns = (path / "Spawns").is_dir()
    has_level = any((path / name).exists() for name in MAP_MARKER_FILES)
    has_masterbundle = any(
        item.suffix == ".masterbundle" for item in _entries(path) if item.is_file()
    )
    asset_dirs = [name for name in ASSET_CATEGORY_DIRS if (path / name).is_dir()]
    # 资源包常见两种布局：<root>/Bundles/<类别>/ 与 <root>/<类别>/
    bundle_dirs: List[str] = []
    bundles_root = path / "Bundles"
    if has_bundles:
        bundle_dirs = [name for name in ASSET_CATEGORY_DIRS if (bundles_root / name).is_dir()]
    return {
        "hasConfig": has_config,
        "hasBundlesDir": has_bundles,
        "hasLocalization": has_localization,
        "hasSpawns": has_spawns,
        "hasLevelMarkers": has_level,
        "hasMasterBundle": has_masterbundle,
        "assetCategoryDirs": asset_dirs,
        "bundledCategories": bundle_dirs,
    }


def _build_tags(structure: Dict[str, Any]) -> List[str]:
    """按任务约定的规则出标签，一个模组允许多标签。

    规则：
      - 含 Config.json            -> Map
      - 含 Bundles/ 或资产类别目录 -> Asset
      - 含 Localization/ 或 Translations/ -> Localization
      - 含 Spawns/ 且不含 Config.json    -> Spawns
    实测校准：地图目录多数**没有** Config.json（12 个里只有 California2 有），
    所以不能只用 Config.json 判地图，否则 9 张地图会被判成无标签。
    这里以 Level.hierarchy / Level / Map.png 这类地图标记作为 Map 的补充判据。
    """
    tags: List[str] = []
    is_map = structure["hasConfig"] or structure["hasLevelMarkers"]
    if is_map:
        tags.append("Map")
    # 地图自带 Bundles/ 是常态（12 个里 9 张地图都有），若照样打上 Asset，
    # 「素材」会覆盖 12/12 全部模组，这个分组就等于「全部」，没有区分度。
    # 所以 Asset 只在「不是地图」时打：地图与素材是两种用途不同的东西。
    has_asset_payload = (
        structure["hasBundlesDir"] or structure["assetCategoryDirs"] or structure["hasMasterBundle"]
    )
    if has_asset_payload and not is_map:
        tags.append("Asset")
    if structure["hasLocalization"]:
        tags.append("Localization")
    # Spawns 同理：地图几乎都有 Spawns/ 与 Terrain/，那是地图内部结构而非独立功能。
    if structure["hasSpawns"] and not is_map:
        tags.append("Spawns")
    return tags


def _required_refs(config: Dict[str, Any], source_id: Optional[str]) -> List[DependencyRef]:
    """取 RequiredWorkshopFileIds。

    值可能是整数或字符串，统一转成十进制字符串作为 name 与 raw。
    Unturned 没有依赖的名字字段，只有 fileid，不要编造标题。
    """
    raw = config.get("RequiredWorkshopFileIds")
    if raw is None:
        return []
    values = raw if isinstance(raw, list) else [raw]
    refs: List[DependencyRef] = []
    seen = set()
    for value in values:
        text = clean_text(value)
        if not text:
            continue
        if text in seen:
            continue
        seen.add(text)
        refs.append(DependencyRef(name=text, version=None, raw=text))
    return refs


def _find_config_comment_keys(raw_text: str, key: str) -> int:
    """统计某个键在原文里「被注释掉的」出现次数，用于 extra 里的排查字段。"""
    pattern = re.compile(r"^\s*//\s*\"?" + re.escape(key) + r"\"?\s*:", re.MULTILINE)
    return len(pattern.findall(raw_text))


def parse_unturned_folder(
    path: Path,
    *,
    record_id: str,
    source: str,
    source_id: Optional[str],
    enabled: bool = True,
) -> ModRecord:
    """解析一个 Unturned 模组容器目录（workshop 项内那个以模组名命名的子目录）。"""
    warnings: List[str] = []
    structure = _detect_structure(path)
    tags = _build_tags(structure)

    config: Dict[str, Any] = {}
    config_stats: Dict[str, Any] = {}
    commented_required = 0
    metadata_format = "folder:unturned-no-config"
    config_path = path / "Config.json"
    if config_path.is_file():
        try:
            size = config_path.stat().st_size
        except OSError:
            size = 0
        if size > MAX_CONFIG_BYTES:
            warnings.append("Config.json 超过安全上限，已跳过内容解析。")
            metadata_format = "folder:unturned-config-oversize"
        else:
            try:
                raw_text = config_path.read_text(encoding="utf-8-sig", errors="replace")
                config, config_stats = load_config_json(config_path)
                metadata_format = "folder:unturned-config"
                commented_required = _find_config_comment_keys(
                    raw_text, "RequiredWorkshopFileIds"
                )
            except (OSError, ConfigParseError) as error:
                warnings.append(f"{error}；已按无 Config.json 处理。")
                metadata_format = "folder:unturned-invalid-config"
    else:
        # 大多数地图本来就没有 Config.json，这是正常状态，不算缺陷，不写 warning。
        metadata_format = "folder:unturned-map-no-config" if structure["hasLevelMarkers"] else metadata_format

    required = _required_refs(config, source_id)
    file_count, package_size = _scan_tree(path)
    empty_tree = file_count == 0

    name = clean_text(path.name) or path.stem
    # Unturned 没有独立的友好名字段（不像 Starbound 有 friendlyName，
    # 也不像 tModLoader 有 displayName），所以友好名就是目录名，不编造。
    friendly_name = name

    version = clean_text(config.get("Version"))
    author: Optional[str] = None
    # Config.json 的 CustomCredits 是「鸣谢名单」，不是作者字段，不能当作 author。
    feedback = clean_text(config.get("Feedback"))

    capabilities = ["metadata" if config else "structure", "unpacked-folder"]
    if "Map" in tags:
        capabilities.append("map")
    if "Asset" in tags:
        capabilities.append("assets")
    if "Localization" in tags:
        capabilities.append("localization")
    if required:
        capabilities.append("dependencies")

    aliases: List[str] = [name]
    if source_id:
        aliases.append(str(source_id))

    extra: Dict[str, Any] = {
        "engine": "Unity",
        "isMap": "Map" in tags,
        "hasAssets": "Asset" in tags,
        "fileCount": file_count,
        "emptyDirectoryTree": empty_tree,
        "hasConfigJson": bool(structure["hasConfig"]),
        "configCommentStripping": config_stats or None,
        # 被 // 注释掉的 RequiredWorkshopFileIds 有多少处：为 1 说明源码确实写了
        # 依赖但当前不生效，前端可以据此提示「依赖被注释、未生效」。
        "commentedRequiredWorkshopFileIds": commented_required,
        "assetCategoryDirs": structure["assetCategoryDirs"],
        "bundledCategories": structure["bundledCategories"],
        "hasMasterBundle": structure["hasMasterBundle"],
        "hasLocalizationDirs": structure["hasLocalization"],
    }
    if feedback:
        extra["feedbackUrl"] = feedback

    if empty_tree:
        warnings.append("模组目录为空（无任何文件），可能尚未下载完成或内容缺失。")

    return ModRecord(
        id=record_id,
        game="unturned",
        source=source,
        source_id=source_id,
        name=name,
        friendly_name=friendly_name,
        version=version,
        author=author,
        description=None,
        homepage=None,
        tags=tags,
        enabled=enabled,
        metadata_format=metadata_format,
        package_path=str(path),
        package_kind="folder",
        package_size=package_size,
        sha256=None,
        load_priority=None,
        dependencies=dependency_lists(required=required),
        identity_aliases=aliases,
        capabilities=sorted(set(capabilities)),
        package_info={
            "container": "folder",
            "fileCount": file_count,
            "configFile": "Config.json" if structure["hasConfig"] else None,
        },
        warnings=warnings,
        extra=extra,
    )
