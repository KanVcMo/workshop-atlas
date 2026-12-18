from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class DependencyRef:
    name: str
    version: Optional[str] = None
    raw: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "version": self.version, "raw": self.raw or self.name}


def dependency_lists(
    required: Optional[List[DependencyRef]] = None,
    optional: Optional[List[DependencyRef]] = None,
    load_after: Optional[List[DependencyRef]] = None,
    load_before: Optional[List[DependencyRef]] = None,
    required_content: Optional[List[str]] = None,
) -> Dict[str, List[Any]]:
    return {
        "required": [item.to_dict() for item in (required or [])],
        "optional": [item.to_dict() for item in (optional or [])],
        "loadAfter": [item.to_dict() for item in (load_after or [])],
        "loadBefore": [item.to_dict() for item in (load_before or [])],
        "requiredContent": list(required_content or []),
    }


@dataclass
class ModRecord:
    id: str
    game: str
    source: str
    source_id: Optional[str]
    name: str
    friendly_name: str
    version: Optional[str] = None
    author: Optional[str] = None
    description: Optional[str] = None
    homepage: Optional[str] = None
    tags: List[str] = field(default_factory=list)
    enabled: bool = True
    metadata_format: str = ""
    package_path: str = ""
    package_kind: str = ""
    package_size: int = 0
    sha256: Optional[str] = None
    load_priority: Optional[int] = None
    dependencies: Dict[str, List[Any]] = field(default_factory=lambda: dependency_lists())
    identity_aliases: List[str] = field(default_factory=list)
    capabilities: List[str] = field(default_factory=list)
    package_info: Dict[str, Any] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "id": self.id,
            "game": self.game,
            "source": self.source,
            "sourceId": self.source_id,
            "name": self.name,
            "friendlyName": self.friendly_name,
            "version": self.version,
            "author": self.author,
            "description": self.description,
            "homepage": self.homepage,
            "tags": self.tags,
            "enabled": self.enabled,
            "metadataFormat": self.metadata_format,
            "package": {
                "path": self.package_path,
                "kind": self.package_kind,
                "sizeBytes": self.package_size,
                "sha256": self.sha256,
            },
            "loadPriority": self.load_priority,
            "dependencies": self.dependencies,
            "identityAliases": self.identity_aliases,
            "capabilities": self.capabilities,
            "packageInfo": self.package_info,
            "warnings": self.warnings,
        }
        if self.extra:
            data["extra"] = self.extra
        return data


@dataclass
class ParseResult:
    record: Optional[ModRecord] = None
    warnings: List[str] = field(default_factory=list)


def normalize_string_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, tuple):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        # Starbound metadata occasionally stores comma-separated tags.
        parts = value.replace("\n", ",").split(",")
        return [part.strip() for part in parts if part.strip()]
    return [str(value)]


def clean_text(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).replace("\ufeff", "").strip()
    return text or None

