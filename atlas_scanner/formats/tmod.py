from __future__ import annotations

import hashlib
import io
import struct
import zlib
from pathlib import Path
from typing import Any, BinaryIO, Dict, List, Optional, Tuple

from ..models import (
    DependencyRef,
    ModRecord,
    clean_text,
    dependency_lists,
)


TMOD_MAGIC = b"TMOD"
MAX_TMOD_ENTRIES = 500_000
MAX_TMOD_STRING = 8 * 1024 * 1024
MAX_INFO_UNCOMPRESSED = 8 * 1024 * 1024


class TmodParseError(ValueError):
    pass


class _TmodReader:
    def __init__(self, stream: BinaryIO):
        self.stream = stream

    def take(self, size: int) -> bytes:
        if size < 0:
            raise TmodParseError("negative read size")
        data = self.stream.read(size)
        if len(data) != size:
            raise TmodParseError("unexpected end of .tmod data")
        return data

    def i32(self) -> int:
        return struct.unpack("<i", self.take(4))[0]

    def string(self) -> str:
        length = 0
        shift = 0
        for _ in range(5):
            byte = self.take(1)[0]
            length |= (byte & 0x7F) << shift
            if not (byte & 0x80):
                break
            shift += 7
        else:
            raise TmodParseError("invalid 7-bit encoded string length")
        if length > MAX_TMOD_STRING:
            raise TmodParseError("7-bit encoded string exceeds safety limit")
        return self.take(length).decode("utf-8", errors="replace")


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def inspect_tmod_stream(stream: BinaryIO, file_size: int) -> Dict[str, Any]:
    reader = _TmodReader(stream)
    if reader.take(4) != TMOD_MAGIC:
        raise TmodParseError("bad .tmod magic")
    tmodloader_version = reader.string()
    stored_hash = reader.take(20).hex()
    reader.take(256)  # signature, not verified by the scanner
    data_length = reader.i32()
    data_start = stream.tell()
    if data_length < 0 or data_start + data_length != file_size:
        raise TmodParseError(".tmod data length does not match file size")

    mod_name = reader.string()
    mod_version = reader.string()
    file_count = reader.i32()
    if file_count < 0 or file_count > MAX_TMOD_ENTRIES:
        raise TmodParseError(".tmod file count is invalid")

    entries: List[Dict[str, Any]] = []
    relative_offset = 0
    for _ in range(file_count):
        entry_name = reader.string().replace("\\", "/")
        length = reader.i32()
        compressed_length = reader.i32()
        if length < 0 or compressed_length < 0:
            raise TmodParseError(".tmod file entry has a negative length")
        if compressed_length > MAX_TMOD_ENTRIES * 1024 * 1024:
            raise TmodParseError(".tmod entry exceeds safety limit")
        entries.append(
            {
                "name": entry_name,
                "length": length,
                "compressedLength": compressed_length,
                "relativeOffset": relative_offset,
            }
        )
        relative_offset += compressed_length

    file_start = stream.tell()
    if relative_offset > data_length or file_start + relative_offset > file_size:
        raise TmodParseError(".tmod file table points beyond end of file")
    for entry in entries:
        entry["offset"] = file_start + entry["relativeOffset"]
        del entry["relativeOffset"]

    return {
        "tmodLoaderVersion": tmodloader_version,
        "storedHash": stored_hash,
        "dataLength": data_length,
        "modName": mod_name,
        "modVersion": mod_version,
        "fileCount": file_count,
        "entries": entries,
        "tableEnd": file_start,
    }


def inspect_tmod(path: Path) -> Dict[str, Any]:
    with path.open("rb") as handle:
        return inspect_tmod_stream(handle, path.stat().st_size)


def _read_entry(handle: BinaryIO, entry: Dict[str, Any], max_uncompressed: int = MAX_INFO_UNCOMPRESSED) -> bytes:
    if entry["length"] > max_uncompressed:
        raise TmodParseError(f"entry {entry['name']!r} exceeds decompression safety limit")
    handle.seek(entry["offset"])
    compressed = handle.read(entry["compressedLength"])
    if len(compressed) != entry["compressedLength"]:
        raise TmodParseError("unexpected end of .tmod entry data")
    if entry["length"] == entry["compressedLength"]:
        data = compressed
    else:
        decompressor = zlib.decompressobj(-15)
        try:
            data = decompressor.decompress(compressed, max_uncompressed + 1)
        except zlib.error as error:
            raise TmodParseError(f"invalid raw DEFLATE stream in {entry['name']!r}: {error}") from error
        if len(data) > max_uncompressed or decompressor.unconsumed_tail:
            raise TmodParseError(f"entry {entry['name']!r} exceeds decompression safety limit")
    if len(data) != entry["length"]:
        raise TmodParseError(f"entry {entry['name']!r} uncompressed length mismatch")
    return data


INFO_LIST_TAGS = {"dllReferences", "modReferences", "weakReferences", "sortAfter", "sortBefore"}
INFO_STRING_TAGS = {"author", "version", "displayName", "homepage", "description", "eacPath", "buildVersion", "modSource"}
INFO_FLAG_TAGS = {
    "noCompile",
    "!playableOnPreview",
    "translationMod",
    "libraryMod",
    "!hideCode",
    "!hideResources",
    "includeSource",
}


def _parse_mod_reference(value: str) -> DependencyRef:
    if "@" in value:
        name, version = value.split("@", 1)
        return DependencyRef(name=name.strip(), version=version.strip() or None, raw=value)
    return DependencyRef(name=value.strip(), raw=value)


def parse_tmod_info(data: bytes) -> Dict[str, Any]:
    """Decode the BinaryWriter payload stored as the .tmod 'Info' entry."""
    reader = _TmodReader(io.BytesIO(data))
    result: Dict[str, Any] = {
        "modReferences": [],
        "weakReferences": [],
        "sortAfter": [],
        "sortBefore": [],
        "dllReferences": [],
        "flags": [],
        "localizedDisplayNames": {},
    }
    while True:
        tag = reader.string()
        if not tag:
            break
        if tag in INFO_LIST_TAGS:
            values: List[str] = []
            while True:
                value = reader.string()
                if not value:
                    break
                values.append(value)
            result[tag] = values
        elif tag in INFO_STRING_TAGS:
            value = reader.string()
            if tag == "displayName":
                result["displayName"] = value
                result["localizedDisplayNames"]["en-US"] = value
            else:
                result[tag] = value
        elif tag.startswith("displayName."):
            result["localizedDisplayNames"][tag.split(".", 1)[1]] = reader.string()
        elif tag == "side":
            side = reader.take(1)[0]
            result["side"] = {0: "Both", 1: "Client", 2: "Server", 3: "NoSync"}.get(side, str(side))
        elif tag in INFO_FLAG_TAGS:
            result["flags"].append(tag)
        else:
            raise TmodParseError(f"unknown Info tag {tag!r}; cannot safely skip its value")
    return result


def _record_from_info(
    info: Dict[str, Any],
    inspected: Dict[str, Any],
    *,
    path: Path,
    record_id: str,
    source: str,
    source_id: Optional[str],
    enabled: bool,
    package_kind: str,
    package_size: int,
    sha256: Optional[str],
    metadata_format: str,
    warnings: List[str],
    package_info: Dict[str, Any],
) -> ModRecord:
    name = clean_text(inspected.get("modName")) or clean_text(info.get("displayName")) or path.stem
    localized = info.get("localizedDisplayNames") or {}
    friendly_name = (
        clean_text(info.get("displayName"))
        or clean_text(localized.get("en-US"))
        or clean_text(localized.get("zh-Hans"))
        or name
    )
    version = clean_text(inspected.get("modVersion")) or clean_text(info.get("version"))
    author = clean_text(info.get("author"))
    description = clean_text(info.get("description"))
    homepage = clean_text(info.get("homepage"))
    required = [_parse_mod_reference(value) for value in info.get("modReferences", []) if value.strip()]
    optional = [_parse_mod_reference(value) for value in info.get("weakReferences", []) if value.strip()]
    load_after = [_parse_mod_reference(value) for value in info.get("sortAfter", []) if value.strip()]
    load_before = [_parse_mod_reference(value) for value in info.get("sortBefore", []) if value.strip()]

    capabilities = ["metadata", "dependency-graph"]
    flags = set(info.get("flags") or [])
    if "libraryMod" in flags:
        capabilities.append("library")
    if "translationMod" in flags:
        capabilities.append("translation")
    if info.get("side"):
        capabilities.append(f"side:{info['side']}")
    if required:
        capabilities.append("dependencies")
    if optional or load_after or load_before:
        capabilities.append("load-order")

    aliases: List[str] = []
    for value in (name, friendly_name):
        if value and value not in aliases:
            aliases.append(value)

    return ModRecord(
        id=record_id,
        game="tmod",
        source=source,
        source_id=source_id,
        name=name,
        friendly_name=friendly_name,
        version=version,
        author=author,
        description=description,
        homepage=homepage,
        enabled=enabled,
        metadata_format=metadata_format,
        package_path=str(path),
        package_kind=package_kind,
        package_size=package_size,
        sha256=sha256,
        dependencies=dependency_lists(
            required=required,
            optional=optional,
            load_after=load_after,
            load_before=load_before,
        ),
        identity_aliases=aliases or [name],
        capabilities=sorted(set(capabilities)),
        package_info=package_info,
        warnings=warnings,
    )


def parse_tmod(
    path: Path,
    *,
    record_id: str,
    source: str,
    source_id: Optional[str],
    enabled: bool = True,
    include_hash: bool = True,
) -> ModRecord:
    file_size = path.stat().st_size
    warnings: List[str] = []
    with path.open("rb") as handle:
        inspected = inspect_tmod_stream(handle, file_size)
        entries: List[Dict[str, Any]] = inspected["entries"]
        info_entry = next((entry for entry in entries if entry["name"].lower() == "info"), None)
        info: Dict[str, Any] = {}
        metadata_format = "tmod:header"
        if info_entry:
            metadata_format = "tmod:Info"
            try:
                info = parse_tmod_info(_read_entry(handle, info_entry))
            except TmodParseError as error:
                warnings.append(f"Info 文件解析失败，仅保留 .tmod 头信息：{error}")
                metadata_format = "tmod:header+invalid-Info"
        else:
            warnings.append("包内没有 Info 文件，仅保留 .tmod 头信息。")

    extensions: Dict[str, int] = {}
    for entry in entries:
        suffix = Path(entry["name"]).suffix.lower() or "(none)"
        extensions[suffix] = extensions.get(suffix, 0) + 1

    return _record_from_info(
        info,
        inspected,
        path=path,
        record_id=record_id,
        source=source,
        source_id=source_id,
        enabled=enabled,
        package_kind="tmod",
        package_size=file_size,
        sha256=_file_sha256(path) if include_hash else None,
        metadata_format=metadata_format,
        warnings=warnings,
        package_info={
            "container": "TMOD",
            "tmodLoaderVersion": inspected.get("tmodLoaderVersion"),
            "storedHash": inspected.get("storedHash"),
            "entryCount": len(entries),
            "hasInfo": bool(info_entry),
            "fileTypes": dict(sorted(extensions.items())),
            "flags": (info or {}).get("flags", []),
            "side": (info or {}).get("side", "Both"),
        },
    )


def _read_list(value: str) -> List[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


def parse_build_txt(text: str) -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "modReferences": [],
        "weakReferences": [],
        "sortAfter": [],
        "sortBefore": [],
        "dllReferences": [],
        "flags": [],
        "localizedDisplayNames": {},
    }
    for raw_line in text.splitlines():
        if not raw_line.strip() or "=" not in raw_line:
            continue
        key, value = [part.strip() for part in raw_line.split("=", 1)]
        if not value:
            continue
        if key in ("modReferences", "weakReferences", "sortAfter", "sortBefore", "dllReferences"):
            info[key] = _read_list(value)
        elif key.startswith("displayName."):
            info["localizedDisplayNames"][key.split(".", 1)[1]] = value
        elif key == "displayName":
            info["displayName"] = value
            info["localizedDisplayNames"]["en-US"] = value
        elif key in ("author", "version", "homepage", "description", "side"):
            info[key] = value
        elif key in ("libraryMod", "translationMod", "noCompile", "hideCode", "hideResources", "includeSource"):
            if value.lower() == "true":
                info["flags"].append(key)
    return info


def parse_tmod_folder(
    path: Path,
    *,
    record_id: str,
    source: str,
    source_id: Optional[str],
    enabled: bool = True,
) -> ModRecord:
    warnings: List[str] = []
    build_path = path / "build.txt"
    info: Dict[str, Any] = {}
    metadata_format = "folder:tmod-source"
    if build_path.is_file():
        try:
            info = parse_build_txt(build_path.read_text(encoding="utf-8-sig", errors="replace"))
        except OSError as error:
            warnings.append(f"build.txt 读取失败：{error}")
    else:
        warnings.append("tModLoader 源码目录没有 build.txt，名称回退为目录名。")
        metadata_format = "folder:tmod-source-missing-build"
    description_path = path / "description.txt"
    if description_path.is_file() and not info.get("description"):
        try:
            info["description"] = description_path.read_text(encoding="utf-8-sig", errors="replace").strip()
        except OSError as error:
            warnings.append(f"description.txt 读取失败：{error}")

    inspected = {"modName": path.name, "modVersion": info.get("version")}
    return _record_from_info(
        info,
        inspected,
        path=path,
        record_id=record_id,
        source=source,
        source_id=source_id,
        enabled=enabled,
        package_kind="source-folder",
        package_size=build_path.stat().st_size if build_path.is_file() else 0,
        sha256=None,
        metadata_format=metadata_format,
        warnings=warnings,
        package_info={"container": "folder", "buildFile": "build.txt" if build_path.is_file() else None},
    )

