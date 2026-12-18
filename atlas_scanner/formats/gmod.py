from __future__ import annotations

import hashlib
import io
import json
import lzma
import struct
from pathlib import Path
from typing import Any, BinaryIO, Dict, List, Optional, Tuple

from ..models import ModRecord, clean_text, dependency_lists, normalize_string_list


GMA_MAGIC = b"GMAD"
MAX_CSTRING_BYTES = 2 * 1024 * 1024
MAX_GMA_ENTRIES = 500_000
MAX_GMA_DECOMPRESSED_BYTES = 768 * 1024 * 1024
MAX_ADDON_JSON_BYTES = 4 * 1024 * 1024


class GmodParseError(ValueError):
    pass


class _GmaReader:
    def __init__(self, stream: BinaryIO, total_size: Optional[int] = None):
        self.stream = stream
        self.total_size = total_size

    def take(self, size: int) -> bytes:
        if size < 0:
            raise GmodParseError("negative read size")
        data = self.stream.read(size)
        if len(data) != size:
            raise GmodParseError("unexpected end of GMA data")
        return data

    def u8(self) -> int:
        return self.take(1)[0]

    def u32(self) -> int:
        return struct.unpack("<I", self.take(4))[0]

    def i32(self) -> int:
        return struct.unpack("<i", self.take(4))[0]

    def u64(self) -> int:
        return struct.unpack("<Q", self.take(8))[0]

    def i64(self) -> int:
        return struct.unpack("<q", self.take(8))[0]

    def cstring(self) -> str:
        chunks: List[bytes] = []
        total = 0
        while True:
            byte = self.stream.read(1)
            if not byte:
                raise GmodParseError("unterminated GMA string")
            if byte == b"\x00":
                break
            chunks.append(byte)
            total += 1
            if total > MAX_CSTRING_BYTES:
                raise GmodParseError("GMA string exceeds safety limit")
        return b"".join(chunks).decode("utf-8", errors="replace")


def _inspect_gma_stream(stream: BinaryIO, total_size: Optional[int]) -> Dict[str, Any]:
    reader = _GmaReader(stream, total_size)
    if reader.take(4) != GMA_MAGIC:
        raise GmodParseError("bad GMA magic")
    version = reader.u8()
    if version > 3:
        raise GmodParseError(f"unsupported GMA version {version}")
    steam_id = reader.u64()
    timestamp = reader.u64()
    required_content: List[str] = []
    if version > 1:
        while True:
            item = reader.cstring()
            if not item:
                break
            if len(required_content) >= 256:
                raise GmodParseError("too many GMA required-content entries")
            required_content.append(item)
    name = reader.cstring()
    description = reader.cstring()
    author = reader.cstring()
    addon_version = reader.i32()

    entries: List[Dict[str, Any]] = []
    payload_bytes = 0
    while True:
        index = reader.u32()
        if index == 0:
            break
        if len(entries) >= MAX_GMA_ENTRIES:
            raise GmodParseError("GMA entry count exceeds safety limit")
        path = reader.cstring().replace("\\", "/")
        size = reader.i64()
        crc32 = reader.u32()
        if size < 0:
            raise GmodParseError("GMA entry has a negative size")
        entries.append({"index": index, "path": path, "size": size, "crc32": f"{crc32:08x}"})
        payload_bytes += size
        if payload_bytes > MAX_GMA_DECOMPRESSED_BYTES:
            raise GmodParseError("GMA declared payload exceeds safety limit")

    table_end = stream.tell()
    if total_size is not None and table_end + payload_bytes > total_size:
        raise GmodParseError("GMA payload extends beyond end of file")

    return {
        "version": version,
        "steamId": str(steam_id) if steam_id else None,
        "timestamp": timestamp,
        "requiredContent": required_content,
        "name": name,
        "description": description,
        "author": author,
        "addonVersion": addon_version,
        "entries": entries,
        "tableEnd": table_end,
        "payloadBytes": payload_bytes,
    }


def _decompress_gma_tolerant(raw: bytes) -> bytes:
    decoder = lzma.LZMADecompressor(format=lzma.FORMAT_AUTO)
    try:
        result = decoder.decompress(raw, max_length=MAX_GMA_DECOMPRESSED_BYTES + 1)
    except lzma.LZMAError as error:
        # Incrementally feed the input so a missing end marker does not
        # discard output that was already produced.
        decoder = lzma.LZMADecompressor(format=lzma.FORMAT_AUTO)
        output = bytearray()
        try:
            for start in range(0, len(raw), 64 * 1024):
                chunk = raw[start : start + 64 * 1024]
                produced = decoder.decompress(chunk, max_length=MAX_GMA_DECOMPRESSED_BYTES + 1 - len(output))
                output.extend(produced)
                if len(output) > MAX_GMA_DECOMPRESSED_BYTES:
                    raise GmodParseError("decompressed GMA exceeds safety limit")
                if decoder.eof:
                    break
        except lzma.LZMAError:
            if not output.startswith(GMA_MAGIC):
                raise GmodParseError(f"failed to decompress LZMA-wrapped GMA: {error}") from error
        result = bytes(output)
    if len(result) > MAX_GMA_DECOMPRESSED_BYTES:
        raise GmodParseError("decompressed GMA exceeds safety limit")
    if not result.startswith(GMA_MAGIC):
        raise GmodParseError("file is neither GMAD nor a valid LZMA-wrapped GMA")
    return result


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _parse_addon_json(raw: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    text = raw.strip()
    if not text.startswith("{"):
        return None, None
    try:
        value = json.loads(text)
    except json.JSONDecodeError as error:
        return None, f"addon.json 解析失败：{error.msg}"
    if not isinstance(value, dict):
        return None, "addon.json 根节点不是对象"
    return value, None


def _analyze_entries(entries: List[Dict[str, Any]]) -> Tuple[List[str], Dict[str, int], List[str]]:
    top_levels: Dict[str, int] = {}
    capabilities = {"metadata", "content-index"}
    for entry in entries:
        path = entry["path"].lower().lstrip("/")
        first = path.split("/", 1)[0] if "/" in path else "(root)"
        top_levels[first] = top_levels.get(first, 0) + 1
        if path.startswith("lua/"):
            capabilities.add("lua")
        if path.startswith("gamemodes/"):
            capabilities.add("gamemode")
        if path.startswith("maps/"):
            capabilities.add("map")
        if path.startswith("models/"):
            capabilities.add("models")
        if path.startswith("materials/"):
            capabilities.add("materials")
        if path.startswith("sound/"):
            capabilities.add("sound")
        if path.startswith("particles/"):
            capabilities.add("particles")
        if path.startswith("resource/localization/"):
            capabilities.add("localization")
        if path.startswith("weapons/") or path.startswith("lua/weapons/"):
            capabilities.add("weapons")
        if path.startswith("entities/") or path.startswith("lua/entities/"):
            capabilities.add("entities")
        if path.endswith("addon.json"):
            capabilities.add("addon-json")
    return sorted(capabilities), dict(sorted(top_levels.items())), sorted(top_levels.keys())


def _record_from_gma(
    inspected: Dict[str, Any],
    *,
    path: Path,
    record_id: str,
    source: str,
    source_id: Optional[str],
    enabled: bool,
    compressed: bool,
    sha256: Optional[str],
    file_size: int,
) -> ModRecord:
    warnings: List[str] = []
    raw_description = inspected.get("description") or ""
    addon_json, json_warning = _parse_addon_json(raw_description)
    if json_warning:
        warnings.append(json_warning)

    addon_title = clean_text((addon_json or {}).get("title"))
    header_name = clean_text(inspected.get("name"))
    friendly_name = addon_title or header_name or path.stem
    name = header_name or addon_title or path.stem
    author = clean_text(inspected.get("author"))
    description: Optional[str] = None
    if addon_json:
        description = clean_text(addon_json.get("description"))
    elif raw_description:
        description = clean_text(raw_description)

    tags = normalize_string_list((addon_json or {}).get("tags"))
    capabilities, top_levels, top_names = _analyze_entries(inspected.get("entries") or [])
    if addon_json:
        addon_type = clean_text(addon_json.get("type"))
        if addon_type:
            capabilities.append(f"type:{addon_type}")
        capabilities = sorted(set(capabilities))

    required_content = normalize_string_list(inspected.get("requiredContent"))
    aliases: List[str] = []
    for value in (name, friendly_name):
        if value and value not in aliases:
            aliases.append(value)

    return ModRecord(
        id=record_id,
        game="gmod",
        source=source,
        source_id=source_id,
        name=name,
        friendly_name=friendly_name,
        version=str(inspected.get("addonVersion")) if inspected.get("addonVersion") is not None else None,
        author=author,
        description=description,
        tags=tags,
        enabled=enabled,
        metadata_format="gma-header+addon.json" if addon_json else "gma-header",
        package_path=str(path),
        package_kind="gma-compressed" if compressed else "gma",
        package_size=file_size,
        sha256=sha256,
        dependencies=dependency_lists(required_content=required_content),
        identity_aliases=aliases,
        capabilities=capabilities,
        package_info={
            "container": "GMAD",
            "formatVersion": inspected.get("version"),
            "addonVersion": inspected.get("addonVersion"),
            "timestamp": inspected.get("timestamp"),
            "steamId": inspected.get("steamId"),
            "compressed": compressed,
            "entryCount": len(inspected.get("entries") or []),
            "payloadBytes": inspected.get("payloadBytes"),
            "topLevelDirectories": top_names,
        },
        warnings=warnings,
    )


def parse_gmod_gma(
    path: Path,
    *,
    record_id: str,
    source: str,
    source_id: Optional[str],
    enabled: bool = True,
    include_hash: bool = True,
) -> ModRecord:
    file_size = path.stat().st_size
    sha256 = _file_sha256(path) if include_hash else None
    with path.open("rb") as handle:
        magic = handle.read(4)
        handle.seek(0)
        if magic == GMA_MAGIC:
            inspected = _inspect_gma_stream(handle, file_size)
            compressed = False
        else:
            raw = handle.read()
            if len(raw) > MAX_GMA_DECOMPRESSED_BYTES + 64 * 1024 * 1024:
                raise GmodParseError("compressed GMA input exceeds safety limit")
            decompressed = _decompress_gma_tolerant(raw)
            inspected = _inspect_gma_stream(io.BytesIO(decompressed), len(decompressed))
            compressed = True
    return _record_from_gma(
        inspected,
        path=path,
        record_id=record_id,
        source=source,
        source_id=source_id,
        enabled=enabled,
        compressed=compressed,
        sha256=sha256,
        file_size=file_size,
    )


def parse_gmod_folder(
    path: Path,
    *,
    record_id: str,
    source: str,
    source_id: Optional[str],
    enabled: bool = True,
) -> ModRecord:
    warnings: List[str] = []
    addon_json: Optional[Dict[str, Any]] = None
    addon_json_path = path / "addon.json"
    metadata_format = "folder:missing-addon.json"
    if addon_json_path.is_file():
        if addon_json_path.stat().st_size > MAX_ADDON_JSON_BYTES:
            warnings.append("addon.json 超过安全上限，已跳过。")
        else:
            try:
                parsed = json.loads(addon_json_path.read_text(encoding="utf-8-sig"))
                if isinstance(parsed, dict):
                    addon_json = parsed
                    metadata_format = "folder:addon.json"
                else:
                    warnings.append("addon.json 根节点不是对象。")
            except (OSError, UnicodeError, json.JSONDecodeError) as error:
                warnings.append(f"addon.json 解析失败：{error}")
    else:
        warnings.append("目录内没有 addon.json，名称回退为目录名。")

    title = clean_text((addon_json or {}).get("title")) or path.name
    tags = normalize_string_list((addon_json or {}).get("tags"))
    capabilities = ["metadata", "unpacked-folder"]
    addon_type = clean_text((addon_json or {}).get("type"))
    if addon_type:
        capabilities.append(f"type:{addon_type}")
    top_levels: List[str] = []
    try:
        for child in sorted(path.iterdir()):
            if child.is_dir() and not child.name.startswith("."):
                top_levels.append(child.name)
    except OSError as error:
        warnings.append(f"无法列出目录：{error}")

    return ModRecord(
        id=record_id,
        game="gmod",
        source=source,
        source_id=source_id,
        name=path.name,
        friendly_name=title,
        author=None,
        description=clean_text((addon_json or {}).get("description")),
        tags=tags,
        enabled=enabled,
        metadata_format=metadata_format,
        package_path=str(path),
        package_kind="unpacked-folder",
        package_size=addon_json_path.stat().st_size if addon_json_path.is_file() else 0,
        sha256=None,
        dependencies=dependency_lists(),
        identity_aliases=unique_strings([path.name, title]),
        capabilities=capabilities,
        package_info={"container": "folder", "topLevelDirectories": top_levels},
        warnings=warnings,
    )


def unique_strings(values: List[str]) -> List[str]:
    result: List[str] = []
    for value in values:
        if value and value not in result:
            result.append(value)
    return result

