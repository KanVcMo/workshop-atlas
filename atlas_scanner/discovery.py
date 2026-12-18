from __future__ import annotations

import os
import platform
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


GAME_SPECS: Dict[str, Dict[str, Any]] = {
    "starbound": {
        "label": "Starbound",
        "appid": "211820",
        "installNames": ["Starbound", "starbound"],
        "packageSuffixes": [".pak"],
        "metadataMarkers": ["_metadata", ".metadata"],
    },
    "gmod": {
        "label": "Garry's Mod",
        "appid": "4000",
        "installNames": ["GarrysMod", "Garry's Mod", "garrysmod"],
        "packageSuffixes": [".gma", ".bin"],
        "metadataMarkers": ["addon.json"],
    },
    "tmod": {
        "label": "tModLoader",
        "appid": "1281930",
        "installNames": ["tModLoader", "tmodloader"],
        "packageSuffixes": [".tmod"],
        "metadataMarkers": ["build.txt"],
    },
}


@dataclass(frozen=True)
class ModCandidate:
    game: str
    source: str
    source_id: Optional[str]
    path: Path
    enabled: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "game": self.game,
            "source": self.source,
            "sourceId": self.source_id,
            "path": str(self.path),
            "enabled": self.enabled,
        }


@dataclass
class GameEnvironment:
    id: str
    label: str
    installed: bool = False
    install_dir: Optional[Path] = None
    local_mod_dirs: List[Path] = field(default_factory=list)
    workshop_dirs: List[Path] = field(default_factory=list)
    candidates: List[ModCandidate] = field(default_factory=list)
    skipped: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "installed": self.installed,
            "installDir": str(self.install_dir) if self.install_dir else None,
            "localModDirs": [str(path) for path in self.local_mod_dirs],
            "workshopDirs": [str(path) for path in self.workshop_dirs],
            "candidateCount": len(self.candidates),
            "candidates": [candidate.to_dict() for candidate in self.candidates],
            "skipped": self.skipped,
        }


@dataclass
class Environment:
    platform: str
    steam_bases: List[Path]
    libraries: List[Path]
    games: Dict[str, GameEnvironment]
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "platform": self.platform,
            "steamBases": [str(path) for path in self.steam_bases],
            "libraries": [str(path) for path in self.libraries],
            "games": {key: value.to_dict() for key, value in self.games.items()},
            "warnings": self.warnings,
        }


def _platform_name() -> str:
    system = platform.system()
    return {"Darwin": "macOS", "Windows": "Windows", "Linux": "Linux"}.get(system, system or "Unknown")


def _home() -> Path:
    return Path.home()


def _dedupe_paths(paths: Iterable[Path]) -> List[Path]:
    result: List[Path] = []
    seen = set()
    for path in paths:
        try:
            normalized = path.expanduser().resolve(strict=False)
        except OSError:
            normalized = path.expanduser().absolute()
        key = os.path.normcase(str(normalized))
        if key in seen:
            continue
        seen.add(key)
        result.append(normalized)
    return result


def default_steam_bases() -> List[Path]:
    home = _home()
    bases: List[Path] = []
    system = platform.system()
    if system == "Darwin":
        bases.append(home / "Library/Application Support/Steam")
    elif system == "Windows":
        try:
            import winreg  # type: ignore

            for hive, key_name in (
                (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
            ):
                try:
                    with winreg.OpenKey(hive, key_name) as key:
                        value, _ = winreg.QueryValueEx(key, "SteamPath")
                        bases.append(Path(value))
                except OSError:
                    pass
        except ImportError:
            pass
        for env_name in ("ProgramFiles(x86)", "ProgramFiles"):
            root = os.environ.get(env_name)
            if root:
                bases.append(Path(root) / "Steam")
        bases.append(Path("C:/Steam"))
    else:
        bases.extend(
            [
                home / ".steam/steam",
                home / ".local/share/Steam",
                home / ".var/app/com.valvesoftware.Steam/.local/share/Steam",
            ]
        )
    return _dedupe_paths(bases)


def _unescape_vdf(value: str) -> str:
    return value.replace(r"\\", "\\").replace(r"\"", '"')


def parse_library_folders(vdf_path: Path) -> List[Path]:
    try:
        text = vdf_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    results: List[Path] = []
    for match in re.finditer(r'"path"\s+"((?:\\.|[^"])*)"', text, flags=re.IGNORECASE):
        raw = _unescape_vdf(match.group(1))
        path = Path(raw)
        if path.name.lower() == "steamapps":
            path = path.parent
        results.append(path)
    if not results:
        # Older Steam clients used numbered keys without a "path" field:
        # "1"    "/path/to/SteamLibrary"
        for match in re.finditer(r'^\s*"\d+"\s+"((?:\\.|[^"])*)"', text, flags=re.IGNORECASE | re.MULTILINE):
            raw = _unescape_vdf(match.group(1))
            if raw.isdigit() or ("/" not in raw and "\\" not in raw):
                continue
            path = Path(raw)
            if path.name.lower() == "steamapps":
                path = path.parent
            results.append(path)
    return _dedupe_paths(results)


def _library_for_base(base: Path) -> Path:
    if base.name.lower() == "steamapps":
        return base.parent
    if base.name.lower() == "steam" and (base / "steamapps").exists():
        return base
    if (base / "steamapps").exists() or (base / "config/libraryfolders.vdf").exists():
        return base
    # User-supplied path may point directly at a Steam library.
    if (base / "workshop").exists() or (base / "common").exists():
        return base.parent if base.name.lower() == "steamapps" else base
    return base


def _read_app_manifest(library: Path, appid: str) -> Optional[str]:
    manifest = library / "steamapps" / f"appmanifest_{appid}.acf"
    try:
        text = manifest.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = re.search(r'"installdir"\s+"((?:\\.|[^"])*)"', text, flags=re.IGNORECASE)
    return _unescape_vdf(match.group(1)) if match else None


def _find_install_dir(library: Path, spec: Dict[str, Any]) -> Optional[Path]:
    appid = str(spec["appid"])
    common = library / "steamapps" / "common"
    install_dir = _read_app_manifest(library, appid)
    candidates: List[Path] = []
    if install_dir:
        candidates.append(common / install_dir)
    for name in spec["installNames"]:
        candidates.append(common / name)
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    # Case-insensitive fallback for libraries created on case-sensitive disks.
    if common.is_dir():
        wanted = {name.casefold() for name in spec["installNames"]}
        if install_dir:
            wanted.add(install_dir.casefold())
        try:
            for child in common.iterdir():
                if child.is_dir() and child.name.casefold() in wanted:
                    return child
        except OSError:
            pass
    return None


def _is_hidden(path: Path) -> bool:
    return path.name.startswith(".") or path.name == "__pycache__"


def _child_entries(path: Path) -> List[Path]:
    try:
        return sorted(path.iterdir(), key=lambda item: item.name.casefold())
    except OSError:
        return []


def _has_marker(path: Path, markers: Sequence[str]) -> bool:
    return any((path / marker).is_file() for marker in markers)


def _looks_like_gmod_folder(path: Path) -> bool:
    if (path / "addon.json").is_file():
        return True
    return any((path / name).is_dir() for name in ("lua", "gamemodes", "models", "materials", "maps"))


def _collect_container_candidates(
    *,
    game: str,
    container: Path,
    source: str,
    source_id: Optional[str],
    enabled: bool = True,
) -> List[ModCandidate]:
    spec = GAME_SPECS[game]
    suffixes = tuple(suffix.lower() for suffix in spec["packageSuffixes"])
    markers = spec["metadataMarkers"]
    candidates: List[ModCandidate] = []

    direct_children = _child_entries(container)
    for child in direct_children:
        if _is_hidden(child):
            continue
        if child.is_file():
            lower = child.name.lower()
            if lower.endswith(suffixes):
                # Workshop .bin files are commonly LZMA-wrapped GMA archives.
                candidates.append(ModCandidate(game, source, source_id, child, enabled))
            continue
        if not child.is_dir():
            continue
        if _has_marker(child, markers) or (game == "gmod" and _looks_like_gmod_folder(child)):
            candidates.append(ModCandidate(game, source, source_id, child, enabled))
            continue
        if source == "steam_workshop":
            nested: List[ModCandidate] = []
            for nested_file in sorted(child.rglob("*"), key=lambda item: str(item).casefold()):
                if nested_file.is_file() and nested_file.name.lower().endswith(suffixes):
                    nested.append(ModCandidate(game, source, source_id, nested_file, enabled))
                    if len(nested) >= 64:
                        break
            candidates.extend(nested)
    return candidates


def _collect_custom_path(game: str, path: Path) -> List[ModCandidate]:
    spec = GAME_SPECS[game]
    if path.is_file():
        return [ModCandidate(game, "custom", None, path, True)]
    if not path.is_dir():
        return []
    if _has_marker(path, spec["metadataMarkers"]) or (game == "gmod" and _looks_like_gmod_folder(path)):
        return [ModCandidate(game, "custom", None, path, True)]
    return _collect_container_candidates(game=game, container=path, source="custom", source_id=None)


def _tmod_user_mod_dirs() -> List[Path]:
    home = _home()
    system = platform.system()
    if system == "Darwin":
        return [home / "Library/Application Support/Terraria/tModLoader/Mods"]
    if system == "Windows":
        profile = Path(os.environ.get("USERPROFILE", str(home)))
        return [profile / "Documents/My Games/Terraria/tModLoader/Mods"]
    return [
        home / ".local/share/Terraria/tModLoader/Mods",
        home / "Documents/My Games/Terraria/tModLoader/Mods",
    ]


def discover_environment(
    *,
    steam_roots: Optional[Sequence[Path]] = None,
    extra_libraries: Optional[Sequence[Path]] = None,
    custom_dirs: Optional[Sequence[Tuple[str, Path]]] = None,
    only_games: Optional[Sequence[str]] = None,
) -> Environment:
    requested_games = [game for game in (only_games or GAME_SPECS.keys()) if game in GAME_SPECS]
    warnings: List[str] = []
    raw_bases = list(steam_roots or []) if steam_roots else default_steam_bases()
    bases = _dedupe_paths(raw_bases)
    libraries_raw: List[Path] = []
    for base in bases:
        library = _library_for_base(base)
        libraries_raw.append(library)
        libraries_raw.extend(parse_library_folders(base / "steamapps/libraryfolders.vdf"))
        libraries_raw.extend(parse_library_folders(base / "config/libraryfolders.vdf"))
    libraries_raw.extend(extra_libraries or [])
    libraries = _dedupe_paths(libraries_raw)
    if not libraries:
        warnings.append("没有找到 Steam 库；可使用 --steam-root 或 --add-dir 手动指定。")

    games: Dict[str, GameEnvironment] = {}
    for game in requested_games:
        spec = GAME_SPECS[game]
        game_env = GameEnvironment(id=game, label=spec["label"])
        install_dirs: List[Path] = []
        for library in libraries:
            install_dir = _find_install_dir(library, spec)
            if install_dir:
                install_dirs.append(install_dir)
            workshop_root = library / "steamapps/workshop/content" / str(spec["appid"])
            if workshop_root.is_dir():
                game_env.workshop_dirs.append(workshop_root)
                for item_dir in _child_entries(workshop_root):
                    if not item_dir.is_dir() or _is_hidden(item_dir) or not item_dir.name.isdigit():
                        continue
                    candidates = _collect_container_candidates(
                        game=game,
                        container=item_dir,
                        source="steam_workshop",
                        source_id=item_dir.name,
                        enabled=True,
                    )
                    if candidates:
                        game_env.candidates.extend(candidates)
                    else:
                        game_env.skipped.append(f"{item_dir}：未发现可解析的模组包")

        if install_dirs:
            game_env.installed = True
            game_env.install_dir = install_dirs[0]

        local_dirs: List[Path] = []
        for install_dir in install_dirs:
            if game == "starbound":
                local_dirs.append(install_dir / "mods")
            elif game == "gmod":
                local_dirs.append(install_dir / "garrysmod/addons")
            elif game == "tmod":
                local_dirs.extend([install_dir / "Mods", install_dir / "mods"])
        if game == "tmod":
            local_dirs.extend(_tmod_user_mod_dirs())

        seen_local = set()
        for local_dir in local_dirs:
            if not local_dir.is_dir():
                continue
            key = os.path.normcase(str(local_dir.resolve(strict=False)))
            if key in seen_local:
                continue
            seen_local.add(key)
            game_env.local_mod_dirs.append(local_dir)
            game_env.candidates.extend(
                _collect_container_candidates(
                    game=game,
                    container=local_dir,
                    source="local",
                    source_id=None,
                    enabled=True,
                )
            )

        for game_arg, path in custom_dirs or []:
            if game_arg != game:
                continue
            custom = path.expanduser()
            if custom.exists():
                game_env.candidates.extend(_collect_custom_path(game, custom.resolve(strict=False)))
            else:
                warnings.append(f"自定义路径不存在：{custom}")

        # A user mods folder can exist even when the game itself is not installed.
        if game_env.local_mod_dirs and any(game_env.local_mod_dirs):
            if game == "tmod" and not game_env.installed:
                game_env.installed = True
                game_env.install_dir = None

        # De-duplicate candidate paths while retaining the first source label.
        unique_candidates: List[ModCandidate] = []
        seen_candidates = set()
        for candidate in game_env.candidates:
            key = os.path.normcase(str(candidate.path.resolve(strict=False)))
            if key in seen_candidates:
                continue
            seen_candidates.add(key)
            unique_candidates.append(candidate)
        game_env.candidates = unique_candidates
        games[game] = game_env

    return Environment(
        platform=_platform_name(),
        steam_bases=bases,
        libraries=libraries,
        games=games,
        warnings=warnings,
    )

