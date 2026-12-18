from __future__ import annotations

import json
import lzma
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from atlas_scanner.discovery import discover_environment
from atlas_scanner.engine import compute_insights, scan_environment
from atlas_scanner.formats.gmod import parse_gmod_folder, parse_gmod_gma
from atlas_scanner.formats.starbound import parse_starbound_folder, parse_starbound_pak
from atlas_scanner.formats.tmod import parse_tmod, parse_tmod_folder


def dotnet_string(value: str) -> bytes:
    encoded = value.encode("utf-8")
    length = len(encoded)
    prefix = bytearray()
    while True:
        byte = length & 0x7F
        length >>= 7
        if length:
            prefix.append(byte | 0x80)
        else:
            prefix.append(byte)
            break
    return bytes(prefix) + encoded


def raw_deflate(data: bytes) -> bytes:
    encoder = zlib.compressobj(level=6, wbits=-15)
    return encoder.compress(data) + encoder.flush()


def build_tmod_info(properties: dict) -> bytes:
    out = bytearray()
    for tag in ("modReferences", "weakReferences", "sortAfter", "sortBefore"):
        values = properties.get(tag) or []
        if values:
            out += dotnet_string(tag)
            for value in values:
                out += dotnet_string(value)
            out += dotnet_string("")
    for tag in ("author", "displayName", "homepage", "description", "side"):
        if tag in properties:
            out += dotnet_string(tag)
            if tag == "side":
                out.append({"Both": 0, "Client": 1, "Server": 2, "NoSync": 3}[properties[tag]])
            else:
                out += dotnet_string(properties[tag])
    for flag in properties.get("flags", []):
        out += dotnet_string(flag)
    out += dotnet_string("version")
    out += dotnet_string(properties.get("version", "1.0.0"))
    out += dotnet_string("buildVersion")
    out += dotnet_string("2026.1.1")
    out += dotnet_string("")
    return bytes(out)


def build_tmod(mod_name: str, version: str, info_properties: dict) -> bytes:
    files = [
        ("Info", build_tmod_info(info_properties), True),
        ("Mod.dll", b"not a real assembly; fixture payload", False),
        ("icon.png", b"fixture icon", False),
    ]
    encoded_files = []
    for name, payload, compress in files:
        stored = raw_deflate(payload) if compress else payload
        encoded_files.append((name, payload, stored))
    table = bytearray()
    table += dotnet_string(mod_name)
    table += dotnet_string(version)
    table += struct.pack("<i", len(encoded_files))
    for name, payload, stored in encoded_files:
        table += dotnet_string(name)
        table += struct.pack("<i", len(payload))
        table += struct.pack("<i", len(stored))
    body = bytes(table) + b"".join(stored for _, _, stored in encoded_files)
    return (
        b"TMOD"
        + dotnet_string("2026.1.1")
        + bytes(range(20))
        + bytes(256)
        + struct.pack("<i", len(body))
        + body
    )


def build_gma(name: str, addon_json: dict, author: str, files: list) -> bytes:
    description = json.dumps(addon_json, ensure_ascii=False)
    out = bytearray(b"GMAD")
    out += b"\x03"
    out += struct.pack("<Q", 0)
    out += struct.pack("<Q", 1700000000)
    out += b"\x00"  # empty required-content list
    for value in (name, description, author):
        out += value.encode("utf-8") + b"\x00"
    out += struct.pack("<i", 1)
    for index, (path, payload) in enumerate(files, start=1):
        out += struct.pack("<I", index)
        out += path.encode("utf-8") + b"\x00"
        out += struct.pack("<q", len(payload))
        out += struct.pack("<I", zlib.crc32(payload) & 0xFFFFFFFF)
    out += struct.pack("<I", 0)
    for _, payload in files:
        out += payload
    return bytes(out)


def sbon_varint(value: int) -> bytes:
    groups = [value & 0x7F]
    value >>= 7
    while value:
        groups.append(value & 0x7F)
        value >>= 7
    groups.reverse()
    return bytes([(group | 0x80) if index < len(groups) - 1 else group for index, group in enumerate(groups)])


def sbon_string(value: str) -> bytes:
    raw = value.encode("utf-8")
    return sbon_varint(len(raw)) + raw


def sbon_value(value) -> bytes:
    if value is None:
        return b"\x01"
    if isinstance(value, bool):
        return b"\x03" + bytes([1 if value else 0])
    if isinstance(value, int):
        raw = value << 1 if value >= 0 else ((-value - 1) << 1) | 1
        return b"\x04" + sbon_varint(raw)
    if isinstance(value, str):
        return b"\x05" + sbon_string(value)
    if isinstance(value, list):
        return b"\x06" + sbon_varint(len(value)) + b"".join(sbon_value(item) for item in value)
    if isinstance(value, dict):
        data = bytearray(b"\x07" + sbon_varint(len(value)))
        for key, item in value.items():
            data += sbon_string(key) + sbon_value(item)
        return bytes(data)
    raise TypeError(type(value))


def build_sb_pak(metadata: dict, files: dict) -> bytes:
    payload = bytearray()
    entries = []
    base = 16
    for name, raw in files.items():
        entries.append((name, base + len(payload), len(raw)))
        payload += raw
    index_offset = base + len(payload)
    index = bytearray(b"INDEX")
    # The root of the index is a bare SBON map (no 0x07 dynamic tag).
    index += sbon_value(metadata)[1:]
    index += sbon_varint(len(entries))
    for name, offset, length in entries:
        index += sbon_string(name) + struct.pack(">Q", offset) + struct.pack(">Q", length)
    return b"SBAsset6" + struct.pack(">Q", index_offset) + bytes(payload) + bytes(index)


class FormatTests(unittest.TestCase):
    def test_starbound_pak_index_metadata_and_requires(self):
        metadata = {
            "version": "2.3.4",
            "author": "Atlas Tester",
            "tags": "Utility|Crafting",
            "description": "A fixture mod with a real SBON index.",
            "name": "AtlasFixture",
            "friendlyName": "Atlas Fixture Mod",
            "requires": ["CoreLib"],
            "includes": ["OptionalEnhancer"],
            "priority": -10,
            "steamContentId": "123456",
        }
        raw = build_sb_pak(metadata, {"/_metadata": b'{"name":"WRONG_FILE_METADATA"}', "/item.json": b"{}"})
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "contents.pak"
            path.write_bytes(raw)
            record = parse_starbound_pak(path, record_id="sb:fixture", source="local", source_id=None, include_hash=False)
        self.assertEqual(record.name, "AtlasFixture")
        self.assertEqual(record.friendly_name, "Atlas Fixture Mod")
        self.assertEqual(record.version, "2.3.4")
        self.assertEqual(record.load_priority, -10)
        self.assertEqual(record.tags, ["Utility", "Crafting"])
        self.assertEqual(record.dependencies["required"][0]["name"], "CoreLib")
        self.assertEqual(record.dependencies["loadAfter"][0]["name"], "OptionalEnhancer")
        self.assertEqual(record.package_info["entryCount"], 2)

    def test_starbound_folder_fallback_warning(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "UnpackedFixture"
            folder.mkdir()
            (folder / "_metadata").write_text(
                json.dumps({"name": "UnpackedInternal", "friendlyName": "Unpacked Fixture", "optionalDependencies": ["SoftFriend"]}),
                encoding="utf-8",
            )
            record = parse_starbound_folder(folder, record_id="sb:folder", source="local", source_id=None)
        self.assertEqual(record.package_kind, "unpacked-folder")
        self.assertEqual(record.name, "UnpackedInternal")
        self.assertEqual(record.dependencies["optional"][0]["name"], "SoftFriend")

    def test_tmod_info_dependencies_are_decompressed(self):
        raw = build_tmod(
            "AtlasAddon",
            "4.5.6",
            {
                "modReferences": ["CoreLib@2.0", "SecondCore"],
                "weakReferences": ["OptionalAPI@1.2"],
                "sortAfter": ["CoreLib@2.0", "SecondCore", "OptionalAPI@1.2"],
                "sortBefore": ["LoadMeLater"],
                "author": "Atlas Tester",
                "displayName": "Atlas Addon",
                "homepage": "https://example.invalid/addon",
                "description": "Fixture description",
                "flags": ["!hideCode", "libraryMod", "translationMod"],
                "side": "Client",
                "version": "4.5.6",
            },
        )
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "AtlasAddon.tmod"
            path.write_bytes(raw)
            record = parse_tmod(path, record_id="tmod:fixture", source="local", source_id=None, include_hash=False)
        self.assertEqual(record.name, "AtlasAddon")
        self.assertEqual(record.version, "4.5.6")
        self.assertEqual(record.author, "Atlas Tester")
        self.assertEqual(record.description, "Fixture description")
        self.assertEqual(record.dependencies["required"][0], {"name": "CoreLib", "version": "2.0", "raw": "CoreLib@2.0"})
        self.assertEqual(record.dependencies["required"][1]["name"], "SecondCore")
        self.assertEqual(record.dependencies["optional"][0]["name"], "OptionalAPI")
        self.assertEqual(record.dependencies["loadBefore"][0]["name"], "LoadMeLater")
        self.assertIn("library", record.capabilities)
        self.assertIn("translation", record.capabilities)
        self.assertIn("side:Client", record.capabilities)
        self.assertTrue(record.package_info["hasInfo"])

    def test_tmod_source_folder_build_txt(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "SourceFixture"
            folder.mkdir()
            (folder / "build.txt").write_text(
                "author = Source Author\ndisplayName = Source Fixture\nversion = 1.2.3\nmodReferences = CoreLib\nweakReferences = OptionalMod\nlibraryMod = true\n",
                encoding="utf-8",
            )
            (folder / "description.txt").write_text("Source description", encoding="utf-8")
            record = parse_tmod_folder(folder, record_id="tmod:src", source="custom", source_id=None)
        self.assertEqual(record.friendly_name, "Source Fixture")
        self.assertEqual(record.dependencies["required"][0]["name"], "CoreLib")
        self.assertEqual(record.dependencies["optional"][0]["name"], "OptionalMod")
        self.assertEqual(record.description, "Source description")

    def test_gmod_gma_v3_and_lzma_wrapper(self):
        raw = build_gma(
            "atlas_fixture",
            {"title": "Atlas GMA Fixture", "type": "weapon", "tags": ["fun", "build"]},
            "Atlas Tester",
            [("lua/weapons/atlas.lua", b"print('fixture')"), ("models/atlas.mdl", b"model")],
        )
        with tempfile.TemporaryDirectory() as temp:
            plain = Path(temp) / "fixture.gma"
            packed = Path(temp) / "fixture.bin"
            plain.write_bytes(raw)
            packed.write_bytes(lzma.compress(raw, format=lzma.FORMAT_ALONE))
            record_plain = parse_gmod_gma(plain, record_id="gmod:plain", source="local", source_id=None, include_hash=False)
            record_packed = parse_gmod_gma(packed, record_id="gmod:packed", source="local", source_id=None, include_hash=False)
        for record in (record_plain, record_packed):
            self.assertEqual(record.name, "atlas_fixture")
            self.assertEqual(record.friendly_name, "Atlas GMA Fixture")
            self.assertEqual(record.author, "Atlas Tester")
            self.assertEqual(record.tags, ["fun", "build"])
            self.assertEqual(record.package_info["entryCount"], 2)
            self.assertIn("lua", record.capabilities)
            self.assertIn("models", record.capabilities)
            self.assertIn("type:weapon", record.capabilities)
        self.assertEqual(record_plain.package_kind, "gma")
        self.assertEqual(record_packed.package_kind, "gma-compressed")
        self.assertEqual(record_packed.package_info["formatVersion"], 3)

    def test_gmod_unpacked_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "FolderAddon"
            (folder / "lua").mkdir(parents=True)
            (folder / "addon.json").write_text(json.dumps({"title": "Folder Addon", "type": "tool", "tags": ["build"]}), encoding="utf-8")
            record = parse_gmod_folder(folder, record_id="gmod:folder", source="local", source_id=None)
        self.assertEqual(record.friendly_name, "Folder Addon")
        self.assertEqual(record.package_kind, "unpacked-folder")
        self.assertIn("type:tool", record.capabilities)


class EngineTests(unittest.TestCase):
    def test_discovery_scan_resolution_and_reverse_counts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            mods = root / "tmods"
            mods.mkdir()
            (mods / "CoreLib.tmod").write_bytes(build_tmod("CoreLib", "2.0.0", {"displayName": "Core Library", "author": "Tester"}))
            (mods / "Addon.tmod").write_bytes(
                build_tmod(
                    "Addon",
                    "1.0.0",
                    {
                        "displayName": "Fixture Addon",
                        "modReferences": ["CoreLib"],
                        "weakReferences": ["OptionalMod"],
                        "sortAfter": ["CoreLib"],
                    },
                )
            )
            (mods / "OptionalMod.tmod").write_bytes(build_tmod("OptionalMod", "1.0.0", {"displayName": "Optional Fixture"}))
            (mods / "Broken.tmod").write_bytes(b"not a tmod")
            env = discover_environment(steam_roots=[root / "empty-steam"], custom_dirs=[("tmod", mods)], only_games=["tmod"])
            report = scan_environment(env, include_hash=False)

        self.assertEqual(report["summary"]["parsedMods"], 3)
        self.assertEqual(report["summary"]["failedCandidates"], 1)
        self.assertEqual(report["errors"][0]["errorType"], "TmodParseError")
        resolved = [relation for relation in report["relations"] if relation["status"] == "resolved"]
        self.assertTrue(any(relation["type"] == "requires" and relation["targetRef"] == "CoreLib" for relation in resolved))
        top = report["insights"]["tmod"]["topDependencies"][0]
        self.assertEqual(top["internalName"], "CoreLib")
        self.assertEqual(top["requiredBy"], 1)
        self.assertEqual(top["transitiveRequiredBy"], 1)
        optional_target = next(item for item in report["insights"]["tmod"]["topDependencies"] if item["internalName"] == "OptionalMod")
        self.assertEqual(optional_target["requiredBy"], 0)
        self.assertEqual(optional_target["optionalBy"], 1)

    def test_builtin_base_is_not_reported_missing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            mods = root / "starbound-mods"
            mods.mkdir()
            pak = build_sb_pak(
                {"name": "ZhFixture", "friendlyName": "Chinese Fixture", "requires": ["base"]},
                {"/_metadata": b"{}"},
            )
            (mods / "zh.pak").write_bytes(pak)
            env = discover_environment(steam_roots=[root / "empty"], custom_dirs=[("starbound", mods)], only_games=["starbound"])
            report = scan_environment(env, include_hash=False)
        self.assertEqual(report["summary"]["unresolvedRelations"], 0)
        self.assertEqual(report["relations"][0]["status"], "builtin")
        self.assertTrue(report["relations"][0]["external"])
        self.assertEqual(report["insights"]["starbound"]["missingDependencies"], [])


if __name__ == "__main__":
    unittest.main()

