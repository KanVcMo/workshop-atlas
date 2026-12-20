#!/usr/bin/env python3
"""工坊星图 · 本地后台

一个零第三方依赖的本地服务，同时承担三件事：
  1. 托管网站静态文件（app/）
  2. 调用本地扫描器，输出统一数据集（/api/atlas）
  3. 抓取 Steam 创意工坊页面，补齐「必需物品」依赖（/api/workshop）
  4. 代理翻译并缓存（/api/translate）

为什么需要本地服务而不是纯静态页：
  - 浏览器不允许网页直接读本地磁盘（扫描本地模组做不到）
  - 浏览器跨域策略不允许网页直接抓 steamcommunity.com

用法：
  python3 server.py            # 默认 http://127.0.0.1:4173
  python3 server.py --port 8080
"""

from __future__ import annotations

import argparse
import hashlib
import html as html_mod
import json
import re
import socketserver
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent
APP_DIR = ROOT / "app"
CACHE_DIR = ROOT / "data" / "cache"
ATLAS_CACHE = CACHE_DIR / "atlas.json"
WORKSHOP_DIR = CACHE_DIR / "workshop"
TRANSLATE_DIR = CACHE_DIR / "translate"

for _d in (CACHE_DIR, WORKSHOP_DIR, TRANSLATE_DIR):
    _d.mkdir(parents=True, exist_ok=True)

SCANNER_VERSION = "0.1.0"
WORKSHOP_TTL_SECONDS = 7 * 24 * 3600

_FETCH_LOCK = threading.Lock()
_LAST_FETCH_AT = 0.0
# Steam 实测对连续抓取返回 429；1.5 秒间隔足够温和，也让单次点击感觉不出延迟。
_FETCH_INTERVAL = 1.5


def _throttle() -> None:
    global _LAST_FETCH_AT
    gap = time.time() - _LAST_FETCH_AT
    if gap < _FETCH_INTERVAL:
        time.sleep(_FETCH_INTERVAL - gap)
    _LAST_FETCH_AT = time.time()

# ---------------------------------------------------------------- 文本清理

_BBCODE_MAP = {
    "b": "", "i": "", "u": "", "h1": "", "h2": "", "h3": "", "hr": "",
    "list": "", "/*": "", "*/": "", "noparse": "",
}
_RE_BBCODE = re.compile(r"\[/?(b|i|u|h1|h2|h3|hr|list|\*|url|img|quote|spoiler|code|noparse)[^\]]*\]", re.I)
_RE_SB_COLOR = re.compile(r"\^#?[0-9a-fA-F]{6};|\^reset;|\^orange;|\^cyan;|\^yellow;|\^green;|\^red;|\^blue;|\^white;|\^gray;")
_RE_HTML_TAG = re.compile(r"<[^>]+>")


def clean_text(raw: Optional[str]) -> str:
    """把工坊原文里的 BBCode / Starbound 颜色码 / HTML 标签清成可读纯文本。

    不清理的话，翻译接口会把 `[b]` `^#FF0000;` 当成正文一起翻，输出乱码。
    """
    if not raw:
        return ""
    text = raw.replace("\r\n", "\n")
    text = _RE_BBCODE.sub("", text)
    text = _RE_SB_COLOR.sub("", text)
    text = _RE_HTML_TAG.sub("", text)
    text = html_mod.unescape(text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


_RE_DEP_WORD = re.compile(
    r"\b(requires?|required|dependenc(?:y|ies)|needs?)\b|需要|前置|必须安装|依赖", re.I
)


def mentions_dependency_in_text(raw: Optional[str]) -> bool:
    """正文里是否提到依赖——用于提示「字段为空不等于无依赖」。

    实测：100 个 Starbound 模组中有 24 个在正文写了 Requires，但机器字段为空。
    """
    if not raw:
        return False
    return bool(_RE_DEP_WORD.search(clean_text(raw)[:4000]))


# ---------------------------------------------------------------- 工坊抓取

_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"

_RE_TITLE = re.compile(r'<div class="workshopItemTitle">(.*?)</div>', re.S)
_RE_DESC = re.compile(r'<div class="workshopItemDescription"[^>]*>(.*?)</div>', re.S)
_RE_REQUIRED_BLOCK = re.compile(r'id="RequiredItems"(.*?)</div>\s*</div>', re.S)
_RE_REQUIRED_ITEM = re.compile(
    r'filedetails/\?id=(\d+)"[^>]*>\s*<div class="requiredItem">(.*?)</div>', re.S
)
_RE_TAG_ROW = re.compile(r'<div class="workshopTags">(.*?)</div>', re.S)
_RE_TAG = re.compile(r'<a[^>]*>(.*?)</a>', re.S)
_RE_SUBS = re.compile(r'(\d[\d,]*)\s*(?:Current Subscribers|个当前订阅者)', re.I)


def _strip(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", s)).strip()


def fetch_workshop(app_id: str, file_id: str, force: bool = False) -> Dict[str, Any]:
    """抓一个工坊页面，解析出标题、简介、标签与「必需物品」。

    依赖关系的真实来源：
      - Steam Web API（GetPublishedFileDetails）**不返回依赖字段**，实测 21 个字段里没有任何依赖
      - 工坊网页 HTML 里有 `RequiredItems` 区块，含依赖项的工坊 ID，可以直接链接
    所以依赖只能从页面解析，不能靠 API。

    注意限流：Steam 对连续抓取会返回 429。实测批量抓 40 个页面必然被拦，
    因此这里强制「一次一个 + 间隔 1.5 秒」，且失败结果也要缓存，避免反复撞墙。
    """
    cache_file = WORKSHOP_DIR / f"{file_id}.json"
    if not force and cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            ttl = WORKSHOP_TTL_SECONDS if cached.get("ok") else 300
            if time.time() - cached.get("_fetchedAt", 0) < ttl:
                return cached
        except (json.JSONDecodeError, OSError):
            pass

    url = f"https://steamcommunity.com/sharedfiles/filedetails/?id={urllib.parse.quote(file_id)}&l=english"
    result: Dict[str, Any] = {
        "fileId": file_id, "appId": app_id, "ok": False, "error": None,
        "title": "", "description": "", "tags": [], "requiredItems": [],
        "_fetchedAt": time.time(),
    }

    with _FETCH_LOCK:
        _throttle()
        page: Optional[str] = None
        for attempt in range(2):
            req = urllib.request.Request(
                url, headers={"User-Agent": _UA, "Accept-Language": "en-US,en;q=0.9"}
            )
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    page = resp.read().decode("utf-8", errors="ignore")
                break
            except urllib.error.HTTPError as exc:
                if exc.code in (429, 503) and attempt == 0:
                    time.sleep(3.0)
                    continue
                result["error"] = f"HTTP {exc.code}（Steam 限流，稍后再试）" if exc.code == 429 else f"HTTP {exc.code}"
                break
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                result["error"] = f"抓取失败：{exc.__class__.__name__}"
                break

    if page is None:
        try:
            cache_file.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            pass
        return result

    m = _RE_TITLE.search(page)
    if m:
        result["title"] = _strip(m.group(1))
    m = _RE_DESC.search(page)
    if m:
        result["description"] = clean_text(m.group(1))

    tags: List[str] = []
    for row in _RE_TAG_ROW.findall(page):
        tags.extend(_strip(t) for t in _RE_TAG.findall(row) if _strip(t))
    result["tags"] = tags

    block = _RE_REQUIRED_BLOCK.search(page)
    if block:
        for dep_id, dep_title in _RE_REQUIRED_ITEM.findall(block.group(1)):
            result["requiredItems"].append({"id": dep_id, "title": _strip(dep_title)})

    result["ok"] = bool(result["title"])
    if not result["ok"] and not result["error"]:
        result["error"] = "页面结构无法识别"

    try:
        cache_file.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass
    return result


# ---------------------------------------------------------------- 扫描与归一

_REL_KIND_BY_TYPE = {
    "requires": "required",
    "optional": "optional",
    "loadAfter": "loadAfter",
    "loadBefore": "loadBefore",
    "requiredContent": "requiredContent",
}


# ---------------------------------------------------------------- 扫描进度

# 扫描进度活在进程内存里，不落盘：它是「当下这次扫描走到哪」的瞬时状态，
# 写文件只会留下运行时垃圾，还会让下一次启动读到过期的 37/112。
# 结构刻意保持扁平，前端只需判断 running / total / done 三个字段。
_SCAN_PROGRESS_LOCK = threading.Lock()
_SCAN_PROGRESS: Dict[str, Any] = {
    "running": False,
    "total": 0,
    "done": 0,
    "startedAt": None,
    "finishedAt": None,
    "lastMessage": "",
    "error": None,
}


def scan_progress_snapshot() -> Dict[str, Any]:
    """读一份进度快照。加锁是因为写侧在扫描线程里，读侧在 HTTP 线程里。"""
    with _SCAN_PROGRESS_LOCK:
        return dict(_SCAN_PROGRESS)


def _begin_scan_progress() -> None:
    with _SCAN_PROGRESS_LOCK:
        _SCAN_PROGRESS.update(
            {
                "running": True,
                "total": 0,
                "done": 0,
                "startedAt": time.time(),
                "finishedAt": None,
                "lastMessage": "",
                "error": None,
            }
        )


def _finish_scan_progress(error: Optional[str] = None) -> None:
    with _SCAN_PROGRESS_LOCK:
        _SCAN_PROGRESS.update(
            {
                "running": False,
                "finishedAt": time.time(),
                "error": error,
            }
        )


def _scan_progress_callback(message: str) -> None:
    """把扫描器的 "[done/total] 已解析" 拆成结构化进度。

    扫描器给的是给终端看的字符串；前端要的是数字，所以在这里解析一次，
    而不是让前端去正则。解析不出来就只更新 lastMessage，不编造数字。
    """
    total = 0
    done = 0
    match = re.match(r"^\[(\d+)/(\d+)\]", message)
    if match:
        done, total = int(match.group(1)), int(match.group(2))
    with _SCAN_PROGRESS_LOCK:
        _SCAN_PROGRESS["done"] = done
        if total:
            _SCAN_PROGRESS["total"] = total
        _SCAN_PROGRESS["lastMessage"] = message


def _set_scan_total(total: int) -> None:
    with _SCAN_PROGRESS_LOCK:
        _SCAN_PROGRESS["total"] = total


def run_scan(games: Optional[List[str]] = None, with_hash: bool = False) -> Dict[str, Any]:
    """调用本地扫描器，返回原始报告，同时把进度写进 _SCAN_PROGRESS。

    进度状态是「读到就走」的旁路信息：它不能影响扫描结果，
    所以每条结束路径（成功、异常、KeyboardInterrupt）都要把 running 置回 False，
    否则前端会一直以为还在扫。
    """
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from atlas_scanner.discovery import discover_environment
    from atlas_scanner.engine import scan_environment

    _begin_scan_progress()
    try:
        env = discover_environment(only_games=games)
        # 发现阶段结束后就能确定总候选数：让前端第一秒就显示 0/112，
        # 否则要等第一个候选解析完才知道分母，慢速大扫描那段时间又变成「无信息」。
        _set_scan_total(sum(len(game.candidates) for game in env.games.values()))
        report = scan_environment(env, include_hash=with_hash, progress=_scan_progress_callback)
    except BaseException as exc:
        _finish_scan_progress(error=f"{exc.__class__.__name__}: {exc}")
        raise
    _finish_scan_progress()
    return report


def build_atlas(report: Dict[str, Any], enrich_workshop: bool = False, limit: int = 0) -> Dict[str, Any]:
    """把扫描器原始报告归一成前端直接可用的结构。

    关键原则（踩过的坑）：
      - `requires` 与 `loadAfter` 分开，永不合并计数。硬依赖只有 3 条，软加载有 358 条。
      - 「被依赖」按四种口径分别给，不给单一热度分。
      - 机器字段为空但正文提到依赖的模组，要显式标记，不能显示成「无依赖」。

    工坊页面默认**不在构建时批量抓取**：实测批量抓 40 个页面会被 Steam 429 限流。
    改为前端在用户选中某个模组时才按需打 /api/workshop 单条补取。
    """
    mods_raw = report.get("mods", [])
    relations = report.get("relations", [])

    by_id: Dict[str, Dict[str, Any]] = {m["id"]: m for m in mods_raw}
    by_source: Dict[str, str] = {}
    for m in mods_raw:
        sid = m.get("sourceId")
        if sid:
            by_source[f'{m.get("game")}:{sid}'] = m["id"]

    buckets: Dict[str, Dict[str, List[Dict[str, Any]]]] = {
        "required": {}, "optional": {}, "loadAfter": {}, "loadBefore": {},
    }
    dependents: Dict[str, Dict[str, List[str]]] = {}
    for rel in relations:
        kind = _REL_KIND_BY_TYPE.get(rel.get("type", ""), None)
        if not kind:
            continue
        src = rel.get("from")
        dst = rel.get("to")
        record = {
            "ref": rel.get("targetRef"),
            "targetId": dst,
            "targetTitle": by_id.get(dst, {}).get("friendlyName") or rel.get("targetRef"),
            "status": rel.get("status"),
            "sourceField": rel.get("sourceField"),
        }
        buckets[kind].setdefault(src, []).append(record)
        if dst:
            dependents.setdefault(dst, {"required": [], "optional": [], "loadAfter": [], "loadBefore": []})
            dependents[dst][kind].append(src)

    # 工坊元数据：同样只读磁盘缓存。刷新走 /api/sync（见 sync_metadata），
    # 不放在构建路径里，避免扫描被网络拖慢或被限流卡死。
    ws_meta: Dict[str, Dict[str, Any]] = _load_ws_meta_cache()

    # 订阅清单：读本机 acf 文件，纯本地读取，不走网络。
    # 多游戏各自有独立的 acf，所以要按游戏分别读，再按 fileid 合并。
    # 跨游戏 fileid 撞号概率极低，且这里只用它做「订阅状态」查询，不做跨游戏关联。
    subs_items: Dict[str, Dict[str, Any]] = {}
    try:
        games_in_report = sorted({m.get("game") for m in mods_raw if m.get("game")})
        appids: List[str] = []
        for game_id in games_in_report:
            appid = _app_id_for_game(game_id)
            if appid:
                appids.append(appid)
        # 至少保留默认 Starbound 的行为，避免 mods 为空时读不到订阅表。
        if not appids:
            appids = ["211820"]
        for appid in dict.fromkeys(appids):
            state = read_subscriptions(appid)
            for fid, rec in (state.get("items") or {}).items():
                # 同一 fileid 在多个 acf 出现时，优先「已落地」那条。
                prev = subs_items.get(fid)
                if prev is None or (not prev.get("installed") and rec.get("installed")):
                    subs_items[fid] = rec
    except Exception:
        subs_items = {}

    # 标题译名：**只读本地缓存，构建时不发网络请求**。
    # 原因：构建/扫描必须是确定性的，不能因为翻译接口挂了就整体失败或拖到几十秒。
    # 译名由前端在页面加载后单独打一次 /api/titles 补齐，补完再重绘。
    title_cn: Dict[str, str] = _load_title_cache()

    workshop_cache: Dict[str, Dict[str, Any]] = {}
    if enrich_workshop:
        for m in mods_raw:
            if m.get("source") != "steam_workshop" or not m.get("sourceId"):
                continue
            try:
                ws = fetch_workshop(str(m.get("appId") or ""), m["sourceId"])
            except Exception as exc:  # 单条失败不影响整体
                ws = {"ok": False, "error": str(exc)[:120], "requiredItems": []}
            workshop_cache[m["id"]] = ws
            if limit and len(workshop_cache) >= limit:
                break

    mods: List[Dict[str, Any]] = []
    for m in mods_raw:
        mid = m["id"]
        game = m.get("game", "")
        deps = m.get("dependencies") or {}
        dep = dependents.get(mid, {"required": [], "optional": [], "loadAfter": [], "loadBefore": []})
        ws = workshop_cache.get(mid) or {}

        requires = buckets["required"].get(mid, [])
        # 把工坊页面里声明、但扫描器没解析到的必需项补进来
        ws_required = []
        declared_refs = {r["ref"] for r in requires if r.get("ref")}
        for item in ws.get("requiredItems", []) or []:
            if item["title"] in declared_refs:
                continue
            ws_required.append({
                "ref": item["title"],
                "targetId": by_source.get(f'{game}:{item["id"]}'),
                "targetTitle": item["title"],
                "status": "workshop-declared",
                "sourceField": "workshop.RequiredItems",
            })

        mids = str(m.get("sourceId") or "")
        wsrec = ws_meta.get(mids) or {}
        subrec = subs_items.get(mids) or {}
        # 标签合并：工坊 API 标签与本地 pak metadata 标签互补——
        # 实测有模组工坊无标签但本地有、也有反之，合并后覆盖 88/100。
        tag_set: List[str] = []
        for src in (m.get("tags") or [], wsrec.get("tags") or []):
            for t in src:
                if t and t not in tag_set:
                    tag_set.append(t)

        mods.append({
            "id": mid,
            "game": game,
            # appId 必须按游戏推导：ModRecord 里没有 appId 字段，旧代码
            # `m.get("appId")` 恒为 None，导致 100 个模组的 appId 全为空字符串，
            # 前端「在创意工坊查看」链接条件 `… && mod.appId` 永不成立、一次都不渲染。
            # 这里补上按 game 反查的 appid，字段形状保持不变（仍是字符串）。
            "appId": str(
                m.get("appId") or _app_id_for_game(game) or ws.get("appId") or ""
            ),
            "source": m.get("source"),
            "sourceId": m.get("sourceId"),
            "name": m.get("friendlyName") or m.get("name"),
            "internalName": m.get("name"),
            # 中文标题：key 必须与 sync_metadata 的写入 key 一致，否则查不到。
            # 同步时优先用工坊正式标题翻译，本地 friendlyName 常是内部名，两者不同。
            "titleCn": (
                title_cn.get(wsrec.get("title") or "", "")
                or title_cn.get(m.get("friendlyName") or m.get("name") or "", "")
                or ""
            ),
            "workshopTitle": wsrec.get("title") or "",
            "workshopSubs": wsrec.get("subscriptions") or 0,
            # 封面图：无防盗链，前端直接 <img> 引用即可，不用代理
            "previewUrl": wsrec.get("previewUrl") or "",
            "workshopViews": wsrec.get("views") or 0,
            "author": m.get("author") or "",
            "version": m.get("version") or "",
            "description": m.get("description") or "",
            "descriptionClean": clean_text(m.get("description")),
            # 合并后的标签，去重保序；空数组表示确实没有标签，前端要显式处理
            "tags": tag_set,
            # 订阅状态：来自本机 acf，只有「订阅了」这一个事实，
            # 没有启停标志——不要把它包装成开关。
            "subscribed": bool(subrec.get("subscribed")),
            "downloadPresent": bool(subrec.get("downloadPresent")),
            "updatePending": bool(subrec.get("updatePending")),
            # 新增（附加字段，不改既有形状）：
            # Installed 区块有记录 = 已落地；只在 Details 里 = 已订阅待落地。
            # Unturned 12 个模组全部处于「待落地」，必须让界面能说出来。
            "installed": bool(subrec.get("installed")),
            "landingState": subrec.get("landingState") or "",
            "downloadProgress": subrec.get("downloadProgress") or 0,
            "sizeOnDisk": subrec.get("sizeOnDisk") or 0,
            "enabled": bool(m.get("enabled")),
            "package": {
                "kind": (m.get("package") or {}).get("kind"),
                "sizeBytes": (m.get("package") or {}).get("sizeBytes"),
            },
            "hasDeclaredDeps": bool(deps.get("required") or deps.get("optional") or deps.get("loadAfter") or deps.get("loadBefore")),
            "mentionsDepsInText": mentions_dependency_in_text(m.get("description")),
            "requires": requires + ws_required,
            "optional": buckets["optional"].get(mid, []),
            "loadAfter": buckets["loadAfter"].get(mid, []),
            "loadBefore": buckets["loadBefore"].get(mid, []),
            "dependents": {
                "required": dep["required"],
                "optional": dep["optional"],
                "loadAfter": dep["loadAfter"],
                "loadBefore": dep["loadBefore"],
            },
            "workshop": {
                "ok": bool(ws.get("ok")),
                "error": ws.get("error"),
                "requiredItems": ws.get("requiredItems") or [],
            },
        })

    name_by_id = {m["id"]: m["name"] for m in mods}
    for m in mods:
        for key in ("required", "optional", "loadAfter", "loadBefore"):
            m["dependents"][key] = [
                {"id": d, "name": name_by_id.get(d, d)} for d in m["dependents"][key]
            ]
        for key in ("requires", "optional", "loadAfter", "loadBefore"):
            for r in m[key]:
                if r.get("targetId") and not r.get("targetTitle"):
                    r["targetTitle"] = name_by_id.get(r["targetId"], r.get("ref"))

    summary = report.get("summary", {})
    games_meta = []
    by_game = summary.get("byGame", {})
    labels = {
        "starbound": "Starbound",
        "gmod": "Garry's Mod",
        "tmod": "tModLoader",
        "unturned": "Unturned",
    }
    for gid, stats in by_game.items():
        games_meta.append({
            "id": gid,
            "label": labels.get(gid, gid),
            "modCount": stats.get("parsed", 0),
            "requiredCount": stats.get("hardRelations", 0),
            "softCount": stats.get("softOrderRelations", 0),
        })

    return {
        "schema": "workshop-atlas.atlas.v1",
        "generatedAt": report.get("generatedAt") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "scannerVersion": report.get("scannerVersion", SCANNER_VERSION),
        "summary": {
            "parsedMods": summary.get("parsedMods", 0),
            "failed": summary.get("failedCandidates", 0),
            "relations": summary.get("relations", 0),
            "required": sum(len(m["requires"]) for m in mods),
            "softOrder": sum(len(m["loadAfter"]) + len(m["loadBefore"]) for m in mods),
            "missing": sum(1 for r in relations if r.get("status") == "missing"),
            "ambiguous": sum(1 for r in relations if r.get("status") == "ambiguous"),
            "unresolvedSoft": sum(1 for r in relations if r.get("status") == "not-present"),
        },
        "games": games_meta,
        "mods": mods,
        "errors": report.get("errors", []),
    }


# ---------------------------------------------------------------- 工坊元数据批量

_RE_TITLE_CACHE = CACHE_DIR / "titles.json"
_WS_META_CACHE = CACHE_DIR / "ws-meta.json"


def _load_json_dict(path: Path) -> Dict[str, Any]:
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def _load_title_cache() -> Dict[str, Any]:
    return _load_json_dict(_RE_TITLE_CACHE)


def _load_ws_meta_cache() -> Dict[str, Any]:
    return _load_json_dict(_WS_META_CACHE)


def _save_json_dict(path: Path, data: Dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def _parse_acf_pairs(text: str, depth: int = 0) -> Tuple[Dict[str, Any], int]:
    """解析 Valve ACF（KeyValues）文本。

    这不是 JSON：键值用引号包裹、嵌套用花括号、深度靠缩进区分。
    返回 (dict, 消费到的行号)。实现只覆盖 ACF 实际用到的语法，不做通用 VDF 解析。
    """
    tree: Dict[str, Any] = {}
    i = 0
    n = len(text)
    while i < n:
        # 跳过空白
        while i < n and text[i] in " \t\r\n":
            i += 1
        if i >= n:
            break
        if text[i] == "}":
            return tree, i + 1
        if text[i] != '"':
            i += 1
            continue
        # 读键
        i += 1
        key_start = i
        while i < n and text[i] != '"':
            i += 1
        key = text[key_start:i]
        i += 1
        while i < n and text[i] in " \t\r\n":
            i += 1
        if i < n and text[i] == "{":
            i += 1
            value, consumed = _parse_acf_pairs(text[i:], depth + 1)
            tree[key] = value
            i += consumed
        elif i < n and text[i] == '"':
            i += 1
            val_start = i
            while i < n and text[i] != '"':
                i += 1
            tree[key] = text[val_start:i]
            i += 1
        else:
            i += 1
    return tree, i


def _game_for_app_id(app_id: str) -> Optional[str]:
    """按 appid 反查我们在 GAME_SPECS 里注册的游戏 id。

    旧实现把 `only_games=["starbound"]` 写死在 read_subscriptions 里，
    `app_id` 参数收下却被忽略，所以永远只读 211820 的 acf。这里改成真按
    app_id 定位，Unturned（304930）之类的新游戏才能读到自己的订阅表。
    """
    from atlas_scanner.discovery import GAME_SPECS

    wanted = str(app_id or "").strip()
    if not wanted:
        return None
    for game_id, spec in GAME_SPECS.items():
        if str(spec.get("appid") or "") == wanted:
            return game_id
    return None


def _app_id_for_game(game_id: str) -> Optional[str]:
    """按游戏 id 取 appid，用于按游戏读各自的订阅表。"""
    from atlas_scanner.discovery import GAME_SPECS

    spec = GAME_SPECS.get(str(game_id or ""))
    return str(spec.get("appid")) if spec and spec.get("appid") else None


def read_subscriptions(app_id: str = "211820") -> Dict[str, Any]:
    """读取本机该游戏的订阅清单。

    来源是两个区块的并集，来自 `<library>/steamapps/workshop/appworkshop_<appid>.acf`：

      - `WorkshopItemsInstalled`：**已落地**的条目，带实际占用大小
      - `WorkshopItemDetails`：**已订阅**的条目，带下载进度字段

    实测 Unturned 的 acf 里 `WorkshopItemsInstalled` 是空区块、条目全在
    `WorkshopItemDetails`，SizeOnDisk 为 0、NeedsDownload 为 1。旧实现只读
    Installed，对 Unturned 会返回 0 条订阅——这就是必须做并集的原因。
    Starbound 那边两个区块都有内容，所以这个缺陷一直没暴露。

    该文件**没有任何启停标志**（无 enabled / disabled 字段），所以只能知道
    「订阅了」，不能知道「启用了」。这一点必须在界面上说清，不要编造开关。
    """
    from atlas_scanner import discovery

    result: Dict[str, Any] = {
        "appId": str(app_id),
        "items": {},
        "source": "",
        "ok": False,
        "installedCount": 0,
        "detailsCount": 0,
    }
    game_id = _game_for_app_id(app_id)
    try:
        env = discovery.discover_environment(only_games=[game_id] if game_id else None)
    except Exception:
        return result

    game_env = env.games.get(game_id) if game_id else None
    if game_env is None:
        return result

    workshop_dirs = list(getattr(game_env, "workshop_dirs", []) or [])

    # workshop_dirs 里既有 content/<appid>（已落地）也有 downloads/<appid>（仅暂存）。
    # 用上一级目录名区分：实测 Unturned 的 content 为空、数据全在 downloads，
    # 只看 content 会全员误报「文件不在」。
    content_roots: List[Path] = []
    staging_roots: List[Path] = []
    for root in workshop_dirs:
        parent_name = root.parent.name.lower()
        if parent_name == "content":
            content_roots.append(root)
        elif parent_name == "downloads":
            staging_roots.append(root)

    landed_fileids: set = set()
    staged_fileids: set = set()
    for roots, bucket in ((content_roots, landed_fileids), (staging_roots, staged_fileids)):
        for root in roots:
            try:
                for child in root.iterdir():
                    if child.is_dir() and child.name.isdigit():
                        bucket.add(child.name)
            except OSError:
                pass
    # 两处任一存在即认为文件在本地；同时保留「只在暂存区」的信息。
    downloaded = landed_fileids | staged_fileids

    had_file = False
    for root in content_roots + staging_roots:
        # root 形如 `<library>/steamapps/workshop/content/<appid>`，
        # acf 在 `steamapps/workshop/` 下，所以要从 root 往上退两级再定位，
        # 直接取 root.parent 会落到 content/ 目录，找不到文件。
        candidates = [
            root.parent.parent / f"appworkshop_{app_id}.acf",
            root.parent / f"appworkshop_{app_id}.acf",
            root / f"appworkshop_{app_id}.acf",
        ]
        acf = next((c for c in candidates if c.exists()), None)
        if acf is None:
            continue
        had_file = True
        try:
            tree, _ = _parse_acf_pairs(acf.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            continue
        app_block = tree.get("AppWorkshop") or {}
        installed = app_block.get("WorkshopItemsInstalled") or {}
        details = app_block.get("WorkshopItemDetails") or {}
        result["installedCount"] = sum(1 for fid in installed if str(fid).isdigit())
        result["detailsCount"] = sum(1 for fid in details if str(fid).isdigit())

        # 区块并集：Installed ∪ Details。
        # Installed 有 → 已落地；Details 有而 Installed 无 → 已订阅但待落地。
        all_ids = sorted(
            {str(fid) for fid in installed if str(fid).isdigit()}
            | {str(fid) for fid in details if str(fid).isdigit()}
        )
        for fid in all_ids:
            rec = installed.get(fid) or {}
            det = details.get(fid) or {}
            is_installed = fid in installed
            bytes_to = int(det.get("BytesToDownload") or 0)
            bytes_done = int(det.get("BytesDownloaded") or 0)
            result["items"][fid] = {
                "fileId": fid,
                "subscribed": True,
                # 是否已落地：以 WorkshopItemsInstalled 为准，那是 Steam 的落地记录。
                "installed": bool(is_installed),
                # 落地状态用中文语义标签，前端直接显示，不要包装成启停开关。
                "landingState": "已订阅，已落地" if is_installed else "已订阅，待落地",
                "downloadPresent": fid in downloaded,
                "downloadPresentInStaging": fid in staged_fileids and fid not in landed_fileids,
                "sizeOnDisk": int(rec.get("size") or 0),
                "timeUpdated": int(rec.get("timeupdated") or 0),
                "manifest": rec.get("manifest") or "",
                "latestTimeUpdated": int(det.get("latest_timeupdated") or 0),
                "latestManifest": det.get("latest_manifest") or "",
                # 下载进度：Unturned 实测 11 项 0%、1 项 66%、1 项 100%。
                "bytesDownloaded": bytes_done,
                "bytesToDownload": bytes_to,
                "downloadProgress": (
                    round(bytes_done / bytes_to, 4)
                    if bytes_to > 0
                    else (1.0 if is_installed else 0.0)
                ),
            }
        result["source"] = str(acf)
        break

    if had_file:
        result["ok"] = True
        # 有更新但未下载：manifest 不一致说明 Steam 还没拉新版本。
        # 这个判据只在两边都非空时成立，否则会全员误报。
        stale = 0
        for rec in result["items"].values():
            lm = rec.get("latestManifest") or ""
            cm = rec.get("manifest") or ""
            if lm and cm and lm != cm:
                stale += 1
                rec["updatePending"] = True
        result["updatePending"] = stale
        # 待落地 = 订阅了但 WorkshopItemsInstalled 里没有。
        result["pendingLanding"] = sum(
            1 for rec in result["items"].values() if not rec.get("installed")
        )
    return result


def _read_all_subscriptions() -> Dict[str, Any]:
    """读取所有已注册游戏的订阅表并合并成一份。

    不传 appId 时的默认行为。各游戏的 acf 相互独立，合并后按 fileid 索引；
    同一 fileid 冲突时优先「已落地」的那条。
    """
    from atlas_scanner.discovery import GAME_SPECS

    merged: Dict[str, Dict[str, Any]] = {}
    sources: List[str] = []
    per_game: Dict[str, int] = {}
    for game_id, spec in GAME_SPECS.items():
        app_id = str(spec.get("appid") or "")
        if not app_id:
            continue
        try:
            state = read_subscriptions(app_id)
        except Exception:
            continue
        items = state.get("items") or {}
        if not items:
            continue
        per_game[game_id] = len(items)
        if state.get("source"):
            sources.append(str(state["source"]))
        for fid, rec in items.items():
            prev = merged.get(fid)
            if prev is None or (not prev.get("installed") and rec.get("installed")):
                merged[fid] = rec
    return {
        "appId": "",
        "items": merged,
        "source": sources[0] if len(sources) == 1 else "; ".join(sources),
        "ok": bool(merged),
        "installedCount": sum(1 for rec in merged.values() if rec.get("installed")),
        "detailsCount": len(merged),
        "pendingLanding": sum(1 for rec in merged.values() if not rec.get("installed")),
        "byGame": per_game,
    }


def sync_metadata(rebuild: bool = False) -> Dict[str, Any]:
    """拉一次工坊元数据 + 补译标题，写盘。这是唯一会发网络请求的元数据入口。

    返回同步结果摘要，供前端显示「已补全 N 个标题」。
    """
    atlas = load_atlas(rebuild=rebuild)
    mods = atlas.get("mods") or []
    ws_ids = [str(m.get("sourceId")) for m in mods
              if m.get("source") == "steam_workshop" and m.get("sourceId")]

    # appId 按模组各自的游戏给，跨游戏也能一次拿全
    app_by_id: Dict[str, str] = {}
    for m in mods:
        sid = str(m.get("sourceId") or "")
        if sid and m.get("appId"):
            app_by_id[sid] = str(m["appId"])

    meta = _load_ws_meta_cache()
    # 补全判据从「有没有这条」改成「有没有关键字段」：
    # 旧缓存是加 previewUrl 之前写的，只按存在性判断会永远补不上封面图。
    def _needs_refresh(fid: str) -> bool:
        rec = meta.get(fid)
        if not isinstance(rec, dict):
            return True
        if not rec.get("title"):
            return True
        # previewUrl 允许为空（确实没图），但字段必须在，否则说明是旧缓存
        return "previewUrl" not in rec

    missing = [i for i in ws_ids if _needs_refresh(i)]
    got = 0
    if missing:
        fetched = fetch_workshop_batch(missing, app_by_id.get(missing[0], ""))
        got = len(fetched)
        meta.update(fetched)
        _save_json_dict(_WS_META_CACHE, meta)

    # 标题译名：优先用工坊返回的正式标题（本地 friendlyName 常是内部名）
    titles: List[str] = []
    seen = set()
    for m in mods:
        for cand in (m.get("workshopTitle"), m.get("name")):
            if cand and cand not in seen:
                seen.add(cand)
                titles.append(cand)

    titles_done = 0
    pending_titles = [t for t in titles if not has_chinese(t) and t not in _load_title_cache()]
    if pending_titles:
        titles_done = len(translate_titles(pending_titles))

    # 把新拿到的工坊标题回填进 atlas 缓存，省一次重扫
    stripped = atlas
    for m in stripped.get("mods") or []:
        rec = meta.get(str(m.get("sourceId") or "")) or {}
        if rec.get("title"):
            m["workshopTitle"] = rec["title"]
        if rec.get("subscriptions"):
            m["workshopSubs"] = rec["subscriptions"]

    title_cache = _load_title_cache()
    for m in stripped.get("mods") or []:
        key = m.get("workshopTitle") or m.get("name") or ""
        if key and key in title_cache:
            m["titleCn"] = title_cache[key]

    _save_json_dict(ATLAS_CACHE, stripped)

    return {
        "ok": True,
        "workshopFetched": got,
        "titlesTranslated": titles_done,
        "workshopCached": len(meta),
        "titlesCached": len(title_cache),
    }



def fetch_workshop_batch(file_ids: List[str], app_id: str = "") -> Dict[str, Dict[str, Any]]:
    """批量取工坊作品的标题与简介。

    与单条抓页面不同，这个走 Steam Web API，一次可拿多个、跨游戏都有效、不会 429。
    实测一次请求同时取到 Starbound 与 HITMAN 的模组信息。

    注意：API **不返回依赖字段**，依赖仍必须靠页面解析。这里只取标题/简介/标签。
    """
    out: Dict[str, Dict[str, Any]] = {}
    ids = [i for i in file_ids if i and str(i).isdigit()]
    if not ids:
        return out

    # API 单次上限约 100，分批
    for i in range(0, len(ids), 100):
        chunk = ids[i : i + 100]
        body = urllib.parse.urlencode(
            [("itemcount", str(len(chunk)))]
            + [(f"publishedfileids[{n}]", fid) for n, fid in enumerate(chunk)]
        ).encode("utf-8")
        req = urllib.request.Request(
            "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/",
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
            continue

        for item in (data.get("response") or {}).get("publishedfiledetails", []) or []:
            fid = str(item.get("publishedfileid") or "")
            if not fid:
                continue
            out[fid] = {
                "fileId": fid,
                "appId": str(item.get("consumer_app_id") or app_id),
                "title": item.get("title") or "",
                "description": clean_text(item.get("description") or ""),
                "tags": [t.get("tag") for t in (item.get("tags") or []) if t.get("tag")],
                "subscriptions": item.get("subscriptions") or 0,
                "timeUpdated": item.get("time_updated") or 0,
                # 封面图：实测无防盗链、CORS 为 *，可直接 <img> 引用。
                # 响应头是 application/octet-stream，只能走图片标签，不能当文本取。
                "previewUrl": item.get("preview_url") or "",
                "views": item.get("views") or 0,
                "favorited": item.get("favorited") or 0,
                "fileSize": item.get("file_size") or 0,
            }
    return out


def translate_titles(titles: List[str], target: str = "zh-CN") -> Dict[str, str]:
    """批量翻译标题，带缓存。

    标题短，逐条走 MyMemory 太快会被限流，因此合并成少量请求 + 本地缓存。
    已缓存的直接命中，不会重复请求。
    """
    cache = _load_title_cache()
    result: Dict[str, str] = {}
    pending: List[str] = []

    for t in titles:
        if not t:
            continue
        if has_chinese(t):
            result[t] = t
            continue
        if t in cache:
            result[t] = cache[t]
            continue
        pending.append(t)

    # 单次合并多条可显著减少请求数；分隔符用换行，翻译后按行拆回
    for i in range(0, len(pending), 12):
        chunk = pending[i : i + 12]
        joined = "\n".join(chunk)
        out = translate_text(joined, target)
        lines = (out.get("text") or "").split("\n")
        if len(lines) == len(chunk):
            for src, dst in zip(chunk, lines):
                dst = dst.strip()
                if dst:
                    result[src] = dst
                    cache[src] = dst
        else:
            # 行数对不上就别猜，逐条补
            for src in chunk:
                single = translate_text(src, target)
                if single.get("text"):
                    result[src] = single["text"]
                    cache[src] = single["text"]

    try:
        _save_json_dict(_RE_TITLE_CACHE, cache)
    except OSError:
        pass
    return result




_RE_CN = re.compile(r"[\u4e00-\u9fff]")


def has_chinese(text: str) -> bool:
    return bool(_RE_CN.search(text))


def translate_text(text: str, target: str = "zh-CN") -> Dict[str, Any]:
    """翻译一段文本，落盘缓存。

    引擎顺序：
      1. 若配置了 OpenAI 兼容端点（ATLAS_LLM_BASE / ATLAS_LLM_KEY / ATLAS_LLM_MODEL），走自己的模型
      2. 否则走 MyMemory 免费接口（无需 key，有速率限制）

    注意：翻译前必须已清理 BBCode 与颜色码，否则译文会混入乱码。
    """
    text = clean_text(text)
    if not text:
        return {"text": "", "engine": "none", "cached": False}
    if has_chinese(text):
        return {"text": text, "engine": "original-zh", "cached": False}

    key = hashlib.sha256(f"{target}:{text}".encode("utf-8")).hexdigest()[:32]
    cache_file = TRANSLATE_DIR / f"{key}.json"
    if cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            cached["cached"] = True
            return cached
        except (json.JSONDecodeError, OSError):
            pass

    llm_base = os_getenv("ATLAS_LLM_BASE")
    if llm_base:
        out = _translate_via_llm(text, target, llm_base)
        if out:
            out["cached"] = False
            cache_file.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
            return out

    out = _translate_via_mymemory(text, target)
    if out:
        out["cached"] = False
        cache_file.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        return out

    return {"text": "", "engine": "failed", "cached": False}


def os_getenv(name: str) -> Optional[str]:
    import os
    value = os.environ.get(name)
    return value.strip() if value and value.strip() else None


def _chunk(text: str, size: int = 480) -> List[str]:
    """MyMemory 单次请求有长度限制，按句切块。"""
    if len(text) <= size:
        return [text]
    parts = re.split(r"(?<=[.!?。！？\n])\s*", text)
    chunks, buf = [], ""
    for p in parts:
        if len(buf) + len(p) > size and buf:
            chunks.append(buf)
            buf = p
        else:
            buf += (" " if buf else "") + p
    if buf:
        chunks.append(buf)
    return chunks


def _translate_via_mymemory(text: str, target: str) -> Optional[Dict[str, Any]]:
    out_parts: List[str] = []
    for part in _chunk(text):
        if not part.strip():
            continue
        query = urllib.parse.urlencode({"q": part[:500], "langpair": f"en|{target}"})
        url = f"https://api.mymemory.translated.net/get?{query}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": _UA})
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            translated = (data.get("responseData") or {}).get("translatedText")
            if not translated or "MYMEMORY WARNING" in translated.upper():
                return None
            out_parts.append(html_mod.unescape(translated))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
            return None
    if not out_parts:
        return None
    return {"text": "\n".join(out_parts), "engine": "mymemory", "note": "机器翻译，仅供参考"}


def _translate_via_llm(text: str, target: str, base: str) -> Optional[Dict[str, Any]]:
    """调用 OpenAI 兼容接口。用户想接自己的模型时配置环境变量即可。"""
    import os
    model = os.environ.get("ATLAS_LLM_MODEL", "gpt-4o-mini")
    key = os.environ.get("ATLAS_LLM_KEY", "")
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "你是模组说明翻译。保持技术名词原样，只输出译文，不要解释。"},
            {"role": "user", "content": f"把下面内容翻译成简体中文：\n\n{text[:6000]}"},
        ],
        "temperature": 0.2,
    }
    req = urllib.request.Request(
        base.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        content = data["choices"][0]["message"]["content"].strip()
        return {"text": content, "engine": f"llm:{model}", "note": "模型翻译，仅供参考"}
    except (urllib.error.URLError, TimeoutError, KeyError, json.JSONDecodeError, OSError):
        return None


# ---------------------------------------------------------------- HTTP 层

_ATLAS_LOCK = threading.Lock()


def load_atlas(rebuild: bool = False) -> Dict[str, Any]:
    """取当前数据集；有缓存读缓存，无缓存则现扫一遍。"""
    with _ATLAS_LOCK:
        if not rebuild and ATLAS_CACHE.exists():
            try:
                return json.loads(ATLAS_CACHE.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                pass
        report = run_scan()
        atlas = build_atlas(report, enrich_workshop=False)
        ATLAS_CACHE.write_text(json.dumps(atlas, ensure_ascii=False), encoding="utf-8")
        return atlas


class Handler(SimpleHTTPRequestHandler):
    server_version = "WorkshopAtlas/1.0"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(APP_DIR), **kwargs)

    def log_message(self, fmt: str, *args) -> None:
        # send_error() 走的是 "code %d, message %s" 这条格式，此时 args[0] 是
        # HTTPStatus 枚举而不是字符串，直接做 `in` 判断会抛
        # TypeError: argument of type 'HTTPStatus' is not iterable。
        # 而 send_error() 自己又要调 log_error() → log_message()，于是任何一个
        # 404（浏览器自动请求 favicon.ico 就会）都会让日志函数炸掉，把整条
        # traceback 打满终端。这里先 str() 再判，只影响判断、不影响输出格式。
        head = str(args[0]) if args else ""
        if "/api/" in head:
            sys.stderr.write("  %s\n" % (fmt % args))

    def _json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def end_headers(self) -> None:
        """静态文件一律 no-store：每次刷新都拿到完整的新副本。

        这里踩过一个必须记下来的坑。原先只发 Last-Modified、没有 Cache-Control，
        浏览器按 RFC 7234 §4.2.2 启发式缓存自行兜住，改了文件刷新看不到变化。
        第一版修法用了 `no-cache, must-revalidate`——允许存、每次回源验证。
        **这个修法是错的**：no-cache 仍会走 304。实测带 If-Modified-Since
        请求 styles.css 返回 304 Not Modified，浏览器于是继续用它本地那份。

        而如果本地那份是**残缺的**（传输中途断掉、只存了前一部分字节），
        304 会让这个残缺副本永远无法自愈：
          - 现象是深色背景生效、卡片布局和标签样式全丢——
            因为 CSS 只解析了截断点之前的规则，后面的规则根本不存在；
          - 用户强刷也没用，强刷同样被 304 挡住；
          - 表现为「改了却像没改」或「页面一半有样式一半没有」。
        这个状态无法从客户端修回来，只能让服务器拒绝发 304。

        所以改用 no-store：不缓存、不发 304、每次全量重传。
        本地服务上 82KB 的 app.js 传输在毫秒级，为省这点流量
        换来一个无法自愈的缓存死锁完全不划算。
        """
        if "/api/" not in self.path:
            self.send_header("Cache-Control", "no-store, must-revalidate")
            self.send_header("Pragma", "no-cache")
        super().end_headers()

    def send_head(self):  # noqa: D401
        """静态文件走这里时，剥掉条件请求头，强制走全量响应。

        为什么必须在 send_head 里动手而不是只发 Cache-Control：
        标准库的 send_head() 会自己读 If-Modified-Since、比对文件 mtime，
        命中就 `send_response(304)` 并 return None。这一步发生在服务器内部，
        和 Cache-Control 说什么无关——no-store 只是给浏览器的建议，
        服务器自己已经把 304 发出去了。
        带 If-Modified-Since 实测过：styles.css 返回 304。

        去掉请求侧的两个校验头之后，上面那段判断进不去，
        必然走 send_response(200) 全量发送。实测同样的请求变 200。
        """
        for h in ("If-Modified-Since", "If-None-Match"):
            if h in self.headers:
                del self.headers[h]
        return super().send_head()

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        if path == "/api/atlas":
            try:
                rebuild = query.get("rebuild", ["0"])[0] in ("1", "true", "yes")
                self._json(load_atlas(rebuild=rebuild))
            except Exception as exc:
                self._json({"error": f"{exc.__class__.__name__}: {exc}"}, 500)
            return

        if path == "/api/sync":
            try:
                rebuild = query.get("rebuild", ["0"])[0] in ("1", "true", "yes")
                self._json(sync_metadata(rebuild=rebuild))
            except Exception as exc:
                self._json({"error": f"{exc.__class__.__name__}: {exc}"}, 500)
            return

        if path == "/api/subscriptions":
            try:
                # 不传 appId 时读所有已注册游戏的订阅表并合并，
                # 否则接上 Unturned 后前端拿默认值只能看到 Starbound。
                app_param = (query.get("appId") or [""])[0].strip()
                if app_param:
                    self._json(read_subscriptions(app_param))
                else:
                    self._json(_read_all_subscriptions())
            except Exception as exc:
                self._json({"error": f"{exc.__class__.__name__}: {exc}"}, 500)
            return

        if path == "/api/scan-progress":
            try:
                self._json(scan_progress_snapshot())
            except Exception as exc:
                self._json({"error": f"{exc.__class__.__name__}: {exc}"}, 500)
            return

        if path == "/api/workshop":
            file_id = (query.get("id") or [""])[0]
            app_id = (query.get("appId") or [""])[0]
            if not file_id.isdigit():
                self._json({"error": "缺少合法的 id"}, 400)
                return
            try:
                self._json(fetch_workshop(app_id, file_id, force=query.get("force", ["0"])[0] == "1"))
            except Exception as exc:
                self._json({"error": f"{exc.__class__.__name__}: {exc}"}, 500)
            return

        if path == "/api/translate":
            text = (query.get("text") or [""])[0]
            target = (query.get("target") or ["zh-CN"])[0]
            if not text:
                self._json({"error": "缺少 text"}, 400)
                return
            self._json(translate_text(text, target))
            return

        if path in ("/", ""):
            self.path = "/index.html"

        # 首页里把 styles.css / app.js 的引用改写成带内容哈希的地址。
        # 作用：浏览器缓存里如果还留着旧版本（尤其是残缺的那份），
        # 地址变了就必然重新请求，不依赖用户手动强刷。
        # 这和上面的 no-store + 剥条件请求是两套独立保险，任一命中都能自愈。
        # 注意：判断必须用 self.path（已被上面改写成 /index.html），
        # 不能用 path（那是改写前的 / 或空串），否则根路径直接访问不到这里。
        if self.path == "/index.html":
            return self._serve_index_with_hashed_assets()

        # 浏览器会无条件来要 /favicon.ico，即使页面里已经声明了图标。
        # 这里直接给 204，别让它走静态文件 404 分支（少一次报错、少一处噪音）。
        if path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        return super().do_GET()

    def _serve_index_with_hashed_assets(self) -> None:
        """读 index.html，把 ./styles.css 与 ./app.js 换成带 ?v=<内容哈希> 的地址。

        哈希只取文件前 1MB 的内容算，够区分版本也避免大文件拖慢。
        文件读不到时原样返回，不因为这个优化把首页弄挂。
        """
        index_path = APP_DIR / "index.html"
        try:
            body = index_path.read_bytes()
        except OSError:
            self.send_error(404, "index.html 不存在")
            return

        text = body.decode("utf-8", errors="replace")
        for asset in ("styles.css", "app.js"):
            f = APP_DIR / asset
            try:
                digest = hashlib.sha1(f.read_bytes()[: 1 << 20]).hexdigest()[:10]
            except OSError:
                continue
            text = text.replace(
                f'"./{asset}"', f'"./{asset}?v={digest}"'
            )

        payload = text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store, must-revalidate")
        self.end_headers()
        self.wfile.write(payload)


def _force_utf8_stdio() -> None:
    """Windows 上把标准输出/错误强制成 UTF-8。

    为什么必须做：Windows 控制台默认代码页是 GBK(936)。本程序大量 print 中文
    （「正在扫描本机模组…」「工坊星图已启动」），这些字符串里有 GBK 编不出来的
    字符时，print 会抛 UnicodeEncodeError 并**直接终止进程**。
    现象是双击启动后窗口闪一下就没了、或者扫到一半就退出，日志里只有一条
    UnicodeEncodeError，用户完全看不出是编码问题。

    注意 chcp 65001 只改控制台代码页，不改 Python 已绑定的编码，
    所以启动脚本里的 chcp 挡不住这个——必须在 Python 侧自己设。
    出错时降级为 replace，宁可显示成问号也不让程序死掉。
    """
    if sys.platform != "win32":
        return
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError, OSError):
            pass


def main(argv: Optional[List[str]] = None) -> int:
    _force_utf8_stdio()
    parser = argparse.ArgumentParser(description="工坊星图本地后台")
    parser.add_argument("--port", type=int, default=4173)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--scan", action="store_true", help="启动前先扫一遍并刷新数据集")
    parser.add_argument("--no-open", action="store_true", help="启动后不自动打开浏览器")
    args = parser.parse_args(argv)

    if not APP_DIR.exists():
        APP_DIR.mkdir(parents=True, exist_ok=True)

    if args.scan or not ATLAS_CACHE.exists():
        print("首次启动：正在扫描本机模组…", flush=True)
        atlas = load_atlas(rebuild=True)
        s = atlas["summary"]
        print(
            f'扫描完成：{s["parsedMods"]} 个模组 · 失败 {s["failed"]} · '
            f'必需依赖 {s["required"]} 条 · 加载顺序 {s["softOrder"]} 条',
            flush=True,
        )

    try:
        httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    except OSError as exc:
        # 端口被占用是最常见的首次启动失败（之前的实例没关、或别的程序占了）。
        # 默认堆栈里是 socketserver.py 的路径，双击启动的人看不懂，这里换成人话。
        if getattr(exc, "errno", None) in (48, 98, 10048):
            print(f"端口 {args.port} 已经被占用。", flush=True)
            print(f"可能是工坊星图已经在运行——先在浏览器打开 http://127.0.0.1:{args.port}/ 看看。", flush=True)
            print(f"如果打不开，换一个端口启动：python3 server.py --port {args.port + 1}", flush=True)
        else:
            print(f"启动失败：{exc}", flush=True)
        return 1

    url = f"http://{args.host}:{args.port}/"
    print(f"工坊星图已启动：{url}", flush=True)
    print("按 Ctrl+C 停止。", flush=True)

    # 双击启动脚本的人不该还要手动复制链接，这里替他打开一次。
    # 只在终端是交互式时打开：后台跑、被脚本管道调用时不弹浏览器。
    if not args.no_open and sys.stdout.isatty():
        try:
            import webbrowser
            threading.Timer(0.4, lambda: webbrowser.open(url)).start()
        except Exception:
            pass

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。", flush=True)
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
