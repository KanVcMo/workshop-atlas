from __future__ import annotations

import hashlib
import json
import struct
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..models import (
    DependencyRef,
    ModRecord,
    clean_text,
    dependency_lists,
    normalize_string_list,
)


PAK_MAGIC = b"SBAsset6"
PAK_INDEX_MAGIC = b"INDEX"
MAX_INDEX_BYTES = 64 * 1024 * 1024
MAX_METADATA_BYTES = 4 * 1024 * 1024
MAX_SBON_DEPTH = 48
MAX_SBON_ITEMS = 500_000


class StarboundParseError(ValueError):
    pass


class SbonReader:
    """Reader for Starbound Binary Object Notation inside an SBAsset6 index."""

    def __init__(self, data: bytes):
        self.data = memoryview(data)
        self.pos = 0

    def remaining(self) -> int:
        return len(self.data) - self.pos

    def read_exact(self, size: int) -> bytes:
        if size < 0 or self.pos + size > len(self.data):
            raise StarboundParseError("unexpected end of SBON data")
        chunk = self.data[self.pos : self.pos + size].tobytes()
        self.pos += size
        return chunk

    def u8(self) -> int:
        return self.read_exact(1)[0]

    def u32(self) -> int:
        return struct.unpack("<I", self.read_exact(4))[0]

    def u64(self) -> int:
        return struct.unpack("<Q", self.read_exact(8))[0]

    def u64be(self) -> int:
        return struct.unpack(">Q", self.read_exact(8))[0]

    def f64(self) -> float:
        return struct.unpack("<d", self.read_exact(8))[0]

    def varint(self) -> int:
        value = 0
        for _ in range(10):
            byte = self.u8()
            # SBON stores variable integers most-significant group first.
            value = (value << 7) | (byte & 0x7F)
            if not (byte & 0x80):
                return value
        raise StarboundParseError("SBON varint is too long")

    def signed_varint(self) -> int:
        raw = self.varint()
        return (raw >> 1) ^ -(raw & 1)

    def string(self) -> str:
        length = self.varint()
        if length > MAX_INDEX_BYTES:
            raise StarboundParseError("SBON string is unreasonably large")
        return self.read_exact(length).decode("utf-8", errors="replace")

    def dynamic(self, depth: int = 0) -> Any:
        if depth > MAX_SBON_DEPTH:
            raise StarboundParseError("SBON nesting is too deep")
        tag = self.u8()
        if tag == 0x01:
            return None
        if tag == 0x02:
            return self.f64()
        if tag == 0x03:
            return bool(self.u8())
        if tag == 0x04:
            return self.signed_varint()
        if tag == 0x05:
            return self.string()
        if tag == 0x06:
            count = self.varint()
            if count > MAX_SBON_ITEMS:
                raise StarboundParseError("SBON list is too large")
            return [self.dynamic(depth + 1) for _ in range(count)]
        if tag == 0x07:
            return self.map(depth + 1)
        raise StarboundParseError(f"unknown SBON dynamic tag 0x{tag:02x}")

    def map(self, depth: int = 0) -> Dict[str, Any]:
        if depth > MAX_SBON_DEPTH:
            raise StarboundParseError("SBON nesting is too deep")
        count = self.varint()
        if count > MAX_SBON_ITEMS:
            raise StarboundParseError("SBON map is too large")
        result: Dict[str, Any] = {}
        for _ in range(count):
            key = self.string()
            result[key] = self.dynamic(depth + 1)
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


def inspect_pak(path: Path, include_hash: bool = True) -> Dict[str, Any]:
    """Read an SBAsset6 index without extracting files to disk."""
    file_size = path.stat().st_size
    if file_size < 16:
        raise StarboundParseError("file is too small to be an SBAsset6 pak")

    with path.open("rb") as handle:
        header = handle.read(16)
        if header[:8] != PAK_MAGIC:
            raise StarboundParseError(f"bad pak magic {header[:8]!r}")
        # Starbound writes the index offset big-endian.
        index_offset = struct.unpack(">Q", header[8:16])[0]
        if index_offset >= file_size:
            raise StarboundParseError("pak index offset is beyond end of file")
        index_size = file_size - index_offset
        if index_size > MAX_INDEX_BYTES:
            raise StarboundParseError("pak index exceeds the scanner safety limit")
        handle.seek(index_offset)
        index_data = handle.read(index_size)

        if index_data[:5] != PAK_INDEX_MAGIC:
            raise StarboundParseError(f"bad pak index magic {index_data[:5]!r}")
        reader = SbonReader(index_data[5:])
        metadata = reader.map()
        file_count = reader.varint()
        if file_count > MAX_SBON_ITEMS:
            raise StarboundParseError("pak file count exceeds the scanner safety limit")

        entries: List[Tuple[str, int, int]] = []
        metadata_entries: List[Tuple[str, int, int]] = []
        for _ in range(file_count):
            entry_path = reader.string()
            # Unlike scalar values inside SBON, SBAsset6 index offsets/lengths
            # are stored big-endian (matching the header's index pointer).
            offset = reader.u64be()
            length = reader.u64be()
            if offset > file_size or length > file_size - offset:
                raise StarboundParseError(f"pak entry points outside file: {entry_path!r}")
            entries.append((entry_path, offset, length))
            leaf = entry_path.replace("\\", "/").rstrip("/").split("/")[-1]
            if leaf in ("_metadata", ".metadata"):
                metadata_entries.append((entry_path, offset, length))

        metadata_entries.sort(key=lambda item: (item[0].count("/"), len(item[0])))
        metadata_bytes: Optional[bytes] = None
        metadata_entry_path: Optional[str] = None
        if metadata_entries:
            metadata_entry_path, offset, length = metadata_entries[0]
            if length > MAX_METADATA_BYTES:
                raise StarboundParseError("pak metadata exceeds the scanner safety limit")
            handle.seek(offset)
            metadata_bytes = handle.read(length)

    return {
        "fileSize": file_size,
        "indexOffset": index_offset,
        "indexMetadata": metadata,
        "entryCount": file_count,
        "entries": entries,
        "metadataEntry": metadata_entry_path,
        "metadataBytes": metadata_bytes,
        "sha256": _file_sha256(path) if include_hash else None,
    }


def _decode_metadata_bytes(raw: bytes) -> Dict[str, Any]:
    text = raw.decode("utf-8-sig", errors="replace").strip()
    if not text:
        raise StarboundParseError("metadata file is empty")
    try:
        value = json.loads(text)
    except json.JSONDecodeError as error:
        raise StarboundParseError(f"invalid metadata JSON: {error.msg} at line {error.lineno}") from error
    if not isinstance(value, dict):
        raise StarboundParseError("metadata root is not a JSON object")
    return value


def _refs(metadata: Dict[str, Any], key: str) -> List[DependencyRef]:
    raw = metadata.get(key)
    if raw is None:
        return []
    values = raw if isinstance(raw, list) else [raw]
    refs: List[DependencyRef] = []
    for value in values:
        if isinstance(value, dict):
            name = clean_text(value.get("name") or value.get("id"))
            version = clean_text(value.get("version"))
            if name:
                refs.append(DependencyRef(name=name, version=version, raw=name))
        else:
            name = clean_text(value)
            if name:
                refs.append(DependencyRef(name=name, raw=name))
    return refs


def _metadata_to_record(
    metadata: Dict[str, Any],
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
    package_info: Dict[str, Any],
) -> ModRecord:
    name = clean_text(metadata.get("name")) or clean_text(metadata.get("id")) or path.stem
    friendly_name = clean_text(metadata.get("friendlyName")) or clean_text(metadata.get("title")) or name
    version = clean_text(metadata.get("version"))
    author = clean_text(metadata.get("author"))
    description = clean_text(metadata.get("description"))
    homepage = clean_text(metadata.get("link") or metadata.get("homepage"))
    raw_tags = metadata.get("tags")
    if isinstance(raw_tags, str):
        raw_tags = raw_tags.replace("|", ",")
    tags = normalize_string_list(raw_tags)
    priority: Optional[int] = None
    if metadata.get("priority") is not None:
        try:
            priority = int(metadata.get("priority"))
        except (TypeError, ValueError):
            priority = None

    required = _refs(metadata, "requires")
    # Some experimental metadata uses this clearer spelling.
    if not required:
        required = _refs(metadata, "dependencies")
    optional = _refs(metadata, "optionalDependencies") + _refs(metadata, "optional")
    includes = _refs(metadata, "includes")

    aliases: List[str] = []
    for alias in (metadata.get("name"), metadata.get("id")):
        alias_text = clean_text(alias)
        if alias_text and alias_text not in aliases:
            aliases.append(alias_text)

    capabilities = ["metadata", "load-order"]
    if required or optional:
        capabilities.append("dependencies")
    if includes:
        capabilities.append("soft-includes")

    extra: Dict[str, Any] = {}
    if metadata.get("substitutes"):
        extra["substitutes"] = normalize_string_list(metadata.get("substitutes"))
    if metadata.get("steamContentId"):
        extra["steamContentId"] = metadata.get("steamContentId")
    if metadata.get("steamNotOnSteam"):
        extra["steamNotOnSteam"] = metadata.get("steamNotOnSteam")

    return ModRecord(
        id=record_id,
        game="starbound",
        source=source,
        source_id=source_id,
        name=name,
        friendly_name=friendly_name,
        version=version,
        author=author,
        description=description,
        homepage=homepage,
        tags=tags,
        enabled=enabled,
        metadata_format=metadata_format,
        package_path=str(path),
        package_kind=package_kind,
        package_size=package_size,
        sha256=sha256,
        load_priority=priority,
        dependencies=dependency_lists(
            required=required,
            optional=optional,
            load_after=includes,
        ),
        identity_aliases=aliases or [name],
        capabilities=capabilities,
        package_info=package_info,
        extra=extra,
    )


def parse_starbound_pak(
    path: Path,
    *,
    record_id: str,
    source: str,
    source_id: Optional[str],
    enabled: bool = True,
    include_hash: bool = True,
) -> ModRecord:
    inspected = inspect_pak(path, include_hash=include_hash)
    warnings: List[str] = []
    metadata_format = "pak:index-metadata"
    metadata: Dict[str, Any] = dict(inspected.get("indexMetadata") or {})
    metadata_raw = inspected.get("metadataBytes")

    if metadata:
        # SBAsset6 stores the generated _metadata in the index itself.
        pass
    elif metadata_raw is not None:
        try:
            metadata = _decode_metadata_bytes(metadata_raw)
            metadata_format = "pak:_metadata"
        except StarboundParseError as error:
            warnings.append(str(error) + "；名称回退为文件名。")
            metadata_format = "pak:invalid-metadata"
    else:
        warnings.append("包内没有找到索引 metadata 或 _metadata，名称回退为文件名。")
        metadata_format = "pak:missing-metadata"

    record = _metadata_to_record(
        metadata,
        path=path,
        record_id=record_id,
        source=source,
        source_id=source_id,
        enabled=enabled,
        package_kind="pak",
        package_size=inspected["fileSize"],
        sha256=inspected.get("sha256"),
        metadata_format=metadata_format,
        package_info={
            "container": "SBAsset6",
            "entryCount": inspected["entryCount"],
            "metadataEntry": inspected.get("metadataEntry"),
            "indexVersion": (inspected.get("indexMetadata") or {}).get("version"),
            "indexFieldNames": sorted((inspected.get("indexMetadata") or {}).keys()),
        },
    )
    record.warnings.extend(warnings)
    return record


def parse_starbound_folder(
    path: Path,
    *,
    record_id: str,
    source: str,
    source_id: Optional[str],
    enabled: bool = True,
) -> ModRecord:
    metadata_path: Optional[Path] = None
    for filename in ("_metadata", ".metadata"):
        candidate = path / filename
        if candidate.is_file():
            metadata_path = candidate
            break
    warnings: List[str] = []
    metadata: Dict[str, Any] = {}
    metadata_format = "folder:missing-metadata"
    metadata_size = 0

    if metadata_path is None:
        warnings.append("解包模组目录没有 _metadata 或 .metadata，名称回退为目录名。")
    else:
        metadata_size = metadata_path.stat().st_size
        if metadata_size > MAX_METADATA_BYTES:
            warnings.append("metadata 文件超过安全上限，已跳过内容解析。")
            metadata_format = "folder:oversize-metadata"
        else:
            try:
                metadata = _decode_metadata_bytes(metadata_path.read_bytes())
                metadata_format = f"folder:{metadata_path.name}"
            except (OSError, StarboundParseError) as error:
                warnings.append(f"{error}；名称回退为目录名。")
                metadata_format = "folder:invalid-metadata"

    record = _metadata_to_record(
        metadata,
        path=path,
        record_id=record_id,
        source=source,
        source_id=source_id,
        enabled=enabled,
        package_kind="unpacked-folder",
        package_size=metadata_size,
        sha256=None,
        metadata_format=metadata_format,
        package_info={
            "container": "folder",
            "metadataFile": metadata_path.name if metadata_path else None,
        },
    )
    record.warnings.extend(warnings)
    return record

