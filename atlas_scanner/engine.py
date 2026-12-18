from __future__ import annotations

import hashlib
import os
import platform
import re
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from . import __version__
from .discovery import Environment, ModCandidate
from .formats.gmod import parse_gmod_folder, parse_gmod_gma
from .formats.starbound import parse_starbound_folder, parse_starbound_pak
from .formats.tmod import parse_tmod, parse_tmod_folder
from .formats.unturned import parse_unturned_folder
from .models import ModRecord


SCAN_SCHEMA = "workshop-atlas.scan.v1"
BUILTIN_REFS: Dict[str, set] = {
    "starbound": {"base"},
    "gmod": set(),
    "tmod": set(),
    "unturned": set(),
}


def _slug(value: str, fallback: str = "item") -> str:
    normalized = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    return normalized[:56] or fallback


def _record_id(candidate: ModCandidate) -> str:
    path = candidate.path
    name = path.stem if path.is_file() else path.name
    if candidate.source_id:
        base = f"{candidate.game}:{candidate.source}:{candidate.source_id}"
        # Most workshop items contain one standard-named package. Preserve that
        # concise ID, but disambiguate multi-release tMod folders.
        if path.is_file() and path.name.casefold() not in ("contents.pak", "contents.gma"):
            return f"{base}:{_slug(name)}"
        return base
    digest = hashlib.sha1(str(path).encode("utf-8", errors="replace")).hexdigest()[:6]
    return f"{candidate.game}:{candidate.source}:{_slug(name)}-{digest}"


def _parse_candidate(candidate: ModCandidate, include_hash: bool) -> ModRecord:
    path = candidate.path
    common = {
        "record_id": _record_id(candidate),
        "source": candidate.source,
        "source_id": candidate.source_id,
        "enabled": candidate.enabled,
    }
    if candidate.game == "starbound":
        if path.is_file():
            return parse_starbound_pak(path, include_hash=include_hash, **common)
        return parse_starbound_folder(path, **common)
    if candidate.game == "gmod":
        if path.is_file():
            return parse_gmod_gma(path, include_hash=include_hash, **common)
        return parse_gmod_folder(path, **common)
    if candidate.game == "tmod":
        if path.is_file():
            return parse_tmod(path, include_hash=include_hash, **common)
        return parse_tmod_folder(path, **common)
    if candidate.game == "unturned":
        # Unturned 模组恒为目录树，没有单文件包格式。
        return parse_unturned_folder(path, **common)
    raise ValueError(f"unsupported game: {candidate.game}")


def _field_for(game: str, dependency_type: str) -> str:
    mapping = {
        ("starbound", "requires"): "metadata.requires",
        ("starbound", "optional"): "metadata.optionalDependencies",
        ("starbound", "loadAfter"): "metadata.includes",
        ("tmod", "requires"): "Info.modReferences",
        ("tmod", "optional"): "Info.weakReferences",
        ("tmod", "loadAfter"): "Info.sortAfter",
        ("tmod", "loadBefore"): "Info.sortBefore",
        ("gmod", "requiredContent"): "gma.requiredContent",
    }
    return mapping.get((game, dependency_type), f"dependencies.{dependency_type}")


def build_relations(records: Sequence[ModRecord]) -> List[Dict[str, Any]]:
    by_game: Dict[str, List[ModRecord]] = defaultdict(list)
    for record in records:
        by_game[record.game].append(record)

    relations: List[Dict[str, Any]] = []
    for game, game_records in by_game.items():
        alias_map: Dict[str, List[ModRecord]] = defaultdict(list)
        for record in game_records:
            for alias in record.identity_aliases or [record.name]:
                key = alias.strip().casefold()
                if key and record not in alias_map[key]:
                    alias_map[key].append(record)

        seen_rel = set()
        type_fields = (
            ("required", "requires"),
            ("optional", "optional"),
            ("loadAfter", "loadAfter"),
            ("loadBefore", "loadBefore"),
        )
        for record in game_records:
            for dependency_key, relation_type in type_fields:
                for ref in record.dependencies.get(dependency_key, []):
                    raw_name = str(ref.get("name") or "").strip()
                    if not raw_name:
                        continue
                    candidates = alias_map.get(raw_name.casefold(), [])
                    target = candidates[0] if len(candidates) == 1 else None
                    builtin = raw_name.casefold() in BUILTIN_REFS.get(game, set())
                    if target is not None:
                        status = "resolved"
                    elif len(candidates) > 1:
                        status = "ambiguous"
                    elif builtin:
                        status = "builtin"
                    elif relation_type in ("loadAfter", "loadBefore"):
                        # Missing includes/sort targets are intentionally soft.
                        status = "not-present"
                    else:
                        status = "missing"
                    rel_key = (
                        record.id,
                        relation_type,
                        (target.id if target else raw_name.casefold()),
                        status,
                    )
                    if rel_key in seen_rel:
                        continue
                    seen_rel.add(rel_key)
                    relation: Dict[str, Any] = {
                        "id": f"rel:{record.id}:{relation_type}:{_slug(raw_name)}",
                        "game": game,
                        "from": record.id,
                        "to": target.id if target else None,
                        "targetRef": raw_name,
                        "type": relation_type,
                        "sourceField": _field_for(game, relation_type),
                        "status": status,
                        "resolved": target is not None,
                        "confidence": "declared",
                        "versionConstraint": ref.get("version"),
                        "selfReference": bool(target and target.id == record.id),
                        "external": builtin,
                    }
                    relations.append(relation)

            for content_name in record.dependencies.get("requiredContent", []):
                name = str(content_name).strip()
                if not name:
                    continue
                rel_key = (record.id, "requiredContent", name.casefold(), "external")
                if rel_key in seen_rel:
                    continue
                seen_rel.add(rel_key)
                relations.append(
                    {
                        "id": f"rel:{record.id}:required-content:{_slug(name)}",
                        "game": game,
                        "from": record.id,
                        "to": None,
                        "targetRef": name,
                        "type": "requiredContent",
                        "sourceField": _field_for(game, "requiredContent"),
                        "status": "external",
                        "resolved": False,
                        "confidence": "declared",
                        "versionConstraint": None,
                        "selfReference": False,
                        "external": True,
                    }
                )
    return relations


def _reachable_dependents(target_id: str, reverse_required: Dict[str, List[str]]) -> List[str]:
    visited = set()
    queue = deque(reverse_required.get(target_id, []))
    while queue:
        source = queue.popleft()
        if source in visited or source == target_id:
            continue
        visited.add(source)
        for next_source in reverse_required.get(source, []):
            if next_source not in visited:
                queue.append(next_source)
    return sorted(visited)


def compute_insights(records: Sequence[ModRecord], relations: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    by_game_records: Dict[str, Dict[str, ModRecord]] = defaultdict(dict)
    for record in records:
        by_game_records[record.game][record.id] = record

    game_insights: Dict[str, Any] = {}
    for game, record_map in by_game_records.items():
        game_relations = [relation for relation in relations if relation["game"] == game]
        required_in: Dict[str, List[str]] = defaultdict(list)
        optional_in: Dict[str, List[str]] = defaultdict(list)
        load_after_in: Dict[str, List[str]] = defaultdict(list)
        reverse_required: Dict[str, List[str]] = defaultdict(list)
        missing: List[Dict[str, Any]] = []
        ambiguous: List[Dict[str, Any]] = []

        for relation in game_relations:
            if relation["status"] == "missing" and relation["type"] in ("requires", "optional"):
                missing.append(
                    {
                        "from": relation["from"],
                        "fromName": record_map[relation["from"]].friendly_name,
                        "targetRef": relation["targetRef"],
                        "type": relation["type"],
                        "sourceField": relation["sourceField"],
                    }
                )
            elif relation["status"] == "ambiguous":
                ambiguous.append(
                    {
                        "from": relation["from"],
                        "targetRef": relation["targetRef"],
                        "type": relation["type"],
                    }
                )
            if not relation.get("to") or relation.get("selfReference"):
                continue
            target = relation["to"]
            source = relation["from"]
            if relation["type"] == "requires":
                required_in[target].append(source)
                reverse_required[target].append(source)
            elif relation["type"] == "optional":
                optional_in[target].append(source)
            elif relation["type"] == "loadAfter":
                load_after_in[target].append(source)

        top_dependencies: List[Dict[str, Any]] = []
        candidates = set(required_in) | set(optional_in) | set(load_after_in)
        for target in candidates:
            record = record_map.get(target)
            if not record:
                continue
            required_by = sorted(set(required_in[target]))
            optional_by = sorted(set(optional_in[target]))
            load_after_by = sorted(set(load_after_in[target]))
            transitive = _reachable_dependents(target, reverse_required)
            top_dependencies.append(
                {
                    "id": target,
                    "name": record.friendly_name,
                    "internalName": record.name,
                    "requiredBy": len(required_by),
                    "optionalBy": len(optional_by),
                    "loadAfterBy": len(load_after_by),
                    "transitiveRequiredBy": len(transitive),
                    "requiredByIds": required_by,
                    "optionalByIds": optional_by,
                    "transitiveRequiredByIds": transitive,
                }
            )
        top_dependencies.sort(
            key=lambda item: (
                -item["requiredBy"],
                -item["optionalBy"],
                -item["transitiveRequiredBy"],
                item["name"].casefold(),
            )
        )

        game_insights[game] = {
            "topDependencies": top_dependencies,
            "missingDependencies": missing,
            "ambiguousDependencies": ambiguous,
        }
    return game_insights


def _summarize(records: Sequence[ModRecord], relations: Sequence[Dict[str, Any]], errors: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    by_game: Dict[str, Any] = {}
    all_games = sorted(set([record.game for record in records] + [error["game"] for error in errors]))
    for game in all_games:
        game_records = [record for record in records if record.game == game]
        game_relations = [relation for relation in relations if relation["game"] == game]
        by_game[game] = {
            "parsed": len(game_records),
            "failed": len([error for error in errors if error["game"] == game]),
            "enabled": len([record for record in game_records if record.enabled]),
            "withDescription": len([record for record in game_records if record.description]),
            "withDependencies": len(
                [
                    record
                    for record in game_records
                    if record.dependencies.get("required")
                    or record.dependencies.get("optional")
                    or record.dependencies.get("loadAfter")
                    or record.dependencies.get("loadBefore")
                    or record.dependencies.get("requiredContent")
                ]
            ),
            "relations": len(game_relations),
            "resolvedRelations": len([relation for relation in game_relations if relation["resolved"]]),
            "unresolvedRelations": len(
                [
                    relation
                    for relation in game_relations
                    if relation["status"] == "missing"
                ]
            ),
            "softUnmatchedRelations": len(
                [relation for relation in game_relations if relation["status"] == "not-present"]
            ),
            "hardRelations": len(
                [relation for relation in game_relations if relation["type"] in ("requires", "requiredContent")]
            ),
            "softOrderRelations": len(
                [relation for relation in game_relations if relation["type"] in ("loadAfter", "loadBefore")]
            ),
            "externalRequirements": len([relation for relation in game_relations if relation["external"]]),
        }
    return {
        "gamesWithResults": len(by_game),
        "parsedMods": len(records),
        "failedCandidates": len(errors),
        "enabledMods": len([record for record in records if record.enabled]),
        "modsWithDescriptions": len([record for record in records if record.description]),
        "modsWithDependencies": len(
            [
                record
                for record in records
                if record.dependencies.get("required")
                or record.dependencies.get("optional")
                or record.dependencies.get("loadAfter")
                or record.dependencies.get("loadBefore")
                or record.dependencies.get("requiredContent")
            ]
        ),
        "relations": len(relations),
        "resolvedRelations": len([relation for relation in relations if relation["resolved"]]),
        "unresolvedRelations": len(
            [relation for relation in relations if relation["status"] == "missing"]
        ),
        "softUnmatchedRelations": len(
            [relation for relation in relations if relation["status"] == "not-present"]
        ),
        "recordsWithWarnings": len([record for record in records if record.warnings]),
        "byGame": by_game,
    }


# 扫描是 I/O 密集（目录遍历 + 读文件），线程足够；不要用进程池：
# ModRecord 跨进程序列化/反序列化的开销会吃掉并行收益。
#
# 线程数不能等于候选数：台式机上 5000 个模组会开出 5000 个线程，光调度就够呛。
# 这里按「核数/4，下限 2，硬上限 4」取。
# 为什么不用满核数——本机实测（112 模组 / 27415 文件全量扫描，五次取最优）：
#   1 线程 0.99s、2 线程 0.81s、3 线程 0.82s、4 线程 0.92s、6 线程 1.09s、8 线程 1.24s
# 解析的主要成本是 posix.scandir / posix.lstat，这类调用仍受 GIL 约束，
# 线程越多抢锁越凶，8 线程比串行还慢 25%。2–3 才是甜蜜点：
# 足够重叠真正的磁盘等待，又不至于把时间花在抢锁上。
MAX_SCAN_WORKERS = 4
MIN_SCAN_WORKERS = 2


def _scan_worker_count(total: int) -> int:
    """按候选数量与核数决定线程数；0 个候选返回 0（不创建执行器）。"""
    if total <= 0:
        return 0
    cpu = os.cpu_count() or 4
    desired = max(MIN_SCAN_WORKERS, cpu // 4)
    return max(1, min(MAX_SCAN_WORKERS, desired, total))


def _error_entry(candidate: ModCandidate, error: BaseException) -> Dict[str, Any]:
    return {
        "game": candidate.game,
        "source": candidate.source,
        "sourceId": candidate.source_id,
        "path": str(candidate.path),
        "errorType": type(error).__name__,
        "message": str(error),
    }


def _parse_candidate_safely(
    candidate: ModCandidate, include_hash: bool
) -> Tuple[Optional[ModRecord], Optional[Dict[str, Any]]]:
    """解析单个候选，把异常收进错误条目而不是抛出去。

    try/except 必须留在线程内部：一个损坏的包只能让「它自己」失败，
    不能连累整批扫描，也不能让 future.result() 在主线程抛出中断循环。
    """
    try:
        return _parse_candidate(candidate, include_hash), None
    except Exception as error:  # A corrupt package must not abort the whole scan.
        return None, _error_entry(candidate, error)


def _emit_progress(
    progress: Optional[Callable[[str], None]],
    done: int,
    total: int,
    candidate: ModCandidate,
) -> None:
    """在主线程按完成计数回调。

    回调抛异常不能影响扫描：进度只是提示，不能成为新的失败点。
    """
    if progress is None:
        return
    try:
        progress(f"[{done}/{total}] {candidate.game}: {candidate.path}")
    except Exception:
        pass


def scan_environment(
    environment: Environment,
    *,
    include_hash: bool = True,
    progress: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    candidates: List[ModCandidate] = []
    for game_env in environment.games.values():
        candidates.extend(game_env.candidates)

    total = len(candidates)
    records: List[ModRecord] = []
    errors: List[Dict[str, Any]] = []

    if total:
        # 结果按候选下标回填：as_completed 的完成顺序是随机的，
        # 直接 append 会让同一台机器两次扫描的 mods 数组顺序不同，
        # 前端卡片跟着抖动，build_relations 的稳定排序也失去意义。
        record_slots: List[Optional[ModRecord]] = [None] * total
        error_slots: List[Optional[Dict[str, Any]]] = [None] * total
        done = 0
        workers = _scan_worker_count(total)
        if workers <= 1:
            for index, candidate in enumerate(candidates):
                record_slots[index], error_slots[index] = _parse_candidate_safely(candidate, include_hash)
                done += 1
                _emit_progress(progress, done, total, candidate)
        else:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="atlas-scan") as executor:
                futures = {
                    executor.submit(_parse_candidate_safely, candidate, include_hash): index
                    for index, candidate in enumerate(candidates)
                }
                for future in as_completed(futures):
                    index = futures[future]
                    candidate = candidates[index]
                    try:
                        record, error = future.result()
                    except Exception as exc:  # 兜底：_parse_candidate_safely 已捕获 Exception
                        record, error = None, _error_entry(candidate, exc)
                    record_slots[index] = record
                    error_slots[index] = error
                    done += 1
                    _emit_progress(progress, done, total, candidate)
        records = [record for record in record_slots if record is not None]
        errors = [error for error in error_slots if error is not None]

    relations = build_relations(records)
    insights = compute_insights(records, relations)
    summary = _summarize(records, relations, errors)
    generated_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    return {
        "schema": SCAN_SCHEMA,
        "scannerVersion": __version__,
        "generatedAt": generated_at,
        "readOnly": True,
        "host": {
            "platform": environment.platform,
            "architecture": platform.machine(),
            "python": platform.python_version(),
        },
        "summary": summary,
        "environment": environment.to_dict(),
        "mods": [record.to_dict() for record in records],
        "relations": relations,
        "insights": insights,
        "errors": errors,
    }

