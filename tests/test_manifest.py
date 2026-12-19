import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from shaderdeck.manifest import (
    ManifestError, ManifestService, bundled_manifest, match_manifest_luma,
    parse_manifest, recommendation_for,
)
from shaderdeck.models import Game, LumaMod


def _payload(revision: int = 2) -> bytes:
    return json.dumps({
        "schema_version": 1,
        "revision": revision,
        "generated_at": "2026-12-18T00:00:00Z",
        "games": [{
            "id": "example",
            "names": ["Example Game"],
            "stores": {"steam": ["123"]},
            "luma": {"catalog_name": "Example Luma"},
        }],
    }).encode()


class _Response:
    def __init__(self, content: bytes):
        self.content = content

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, limit: int) -> bytes:
        return self.content[:limit]


class ManifestTests(unittest.TestCase):
    def test_store_id_takes_priority_over_a_same_named_rule(self):
        value = json.loads(_payload())
        value["games"].insert(0, {
            "id": "wrong-name-only",
            "names": ["Installed Name"],
            "stores": {},
        })
        value["games"][1]["names"] = ["Different Store Title"]
        manifest = parse_manifest(json.dumps(value))
        game = Game("steam:123", "Installed Name", "Steam", Path("/game"), app_id="123")
        self.assertEqual(manifest.match(game).id, "example")

    def test_bundled_manifest_scopes_bioshock_legacy_aliases(self):
        mods = [
            LumaMod("BioShock", None),
            LumaMod("BioShock 2", None),
            LumaMod("BioShock Infinite", None),
        ]
        cases = {
            "BioShock: Legacy Edition": "BioShock",
            "BioShock 2: Legacy Edition": "BioShock 2",
            "BioShock Infinite: Legacy Edition": "BioShock Infinite",
        }
        manifest = bundled_manifest()
        for game_name, expected in cases.items():
            with self.subTest(game_name=game_name):
                game = Game("custom:test", game_name, "Custom", Path("/game"))
                mod, confidence, curated = match_manifest_luma(manifest, game, mods)
                self.assertTrue(curated)
                self.assertEqual(mod.name, expected)
                self.assertEqual(confidence, 1.0)

    def test_alias_does_not_affect_unlisted_legacy_titles(self):
        game = Game("custom:test", "Legacy of Kain: Legacy Edition", "Custom", Path("/game"))
        mod, _confidence, curated = match_manifest_luma(
            bundled_manifest(), game, [LumaMod("Legacy of Kain", None)],
        )
        self.assertFalse(curated)
        self.assertIsNone(mod)

    def test_rejects_unknown_fields_instead_of_guessing(self):
        value = json.loads(_payload())
        value["games"][0]["surprise"] = True
        with self.assertRaisesRegex(ManifestError, "unknown fields"):
            parse_manifest(json.dumps(value))

    def test_rejects_ambiguous_aliases_and_store_identifiers(self):
        for field in ("names", "stores"):
            with self.subTest(field=field):
                value = json.loads(_payload())
                duplicate = dict(value["games"][0])
                duplicate["id"] = f"duplicate-{field}"
                if field == "names":
                    duplicate["stores"] = {"steam": ["456"]}
                else:
                    duplicate["names"] = ["Another Name"]
                value["games"].append(duplicate)
                with self.assertRaisesRegex(ManifestError, "duplicated"):
                    parse_manifest(json.dumps(value))

    def test_rejects_insecure_component_urls_and_bad_hashes(self):
        for component in (
            {"name": "Direct", "url": "http://example.test/mod.zip"},
            {"name": "Direct", "sha256": "not-a-hash"},
        ):
            with self.subTest(component=component):
                value = json.loads(_payload())
                value["games"][0]["luma"] = component
                with self.assertRaises(ManifestError):
                    parse_manifest(json.dumps(value))

    def test_rejects_ambiguous_or_unusable_component_rules(self):
        for component in (
            {"catalog_name": "Catalog Entry", "name": "Direct Entry", "source_url": "https://example.test"},
            {"name": "Direct Without A Source"},
        ):
            with self.subTest(component=component):
                value = json.loads(_payload())
                value["games"][0]["luma"] = component
                with self.assertRaises(ManifestError):
                    parse_manifest(json.dumps(value))

    def test_remote_revision_is_validated_cached_and_reused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            service = ManifestService(root, "https://example.test/manifest.json")
            with patch("shaderdeck.manifest.urllib.request.urlopen", return_value=_Response(_payload(5))):
                remote = service.fetch()
            self.assertEqual(remote.revision, 5)
            self.assertEqual(remote.source, "remote")
            self.assertTrue(service.cache_file.exists())
            offline = ManifestService(root).fetch()
            self.assertEqual(offline.revision, 5)
            self.assertEqual(offline.source, "cache")

    def test_remote_rollback_and_invalid_data_keep_newer_cache(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "game-manifest.json").write_bytes(_payload(5))
            service = ManifestService(root, "https://example.test/manifest.json")
            for content in (_payload(4), b"not json"):
                with self.subTest(content=content):
                    with patch("shaderdeck.manifest.urllib.request.urlopen", return_value=_Response(content)):
                        result = service.fetch()
                    self.assertEqual(result.revision, 5)
                    self.assertEqual(result.source, "cache")

    def test_manifest_endpoint_must_use_https(self):
        with self.assertRaisesRegex(ManifestError, "HTTPS"):
            ManifestService(Path("/tmp"), "http://example.test/manifest.json")

    def test_recommendation_selects_curated_executable_and_proxy(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "Build/Final/Game.exe"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"MZ")
            other = root / "Launcher.exe"
            other.write_bytes(b"MZ")
            value = json.loads(_payload())
            value["games"][0].update({
                "executable": "build\\final\\game.exe",
                "graphics_api": "dx11",
                "reshade_proxy": "d3d11.dll",
                "warning": "Disable the optional multiplayer anti-cheat first.",
            })
            manifest = parse_manifest(json.dumps(value))
            game = Game(
                "steam:123", "Example Game", "Steam", root,
                executable=other, app_id="123", executables=[other, target],
            )
            recommendation = recommendation_for(manifest, game)
            self.assertEqual(recommendation.executable, target)
            self.assertEqual(recommendation.proxy, "d3d11.dll")
            self.assertEqual(recommendation.rule.warning, "Disable the optional multiplayer anti-cheat first.")

    def test_graphics_api_supplies_default_proxy_and_missing_target_is_reported(self):
        value = json.loads(_payload())
        value["games"][0].update({"executable": "Missing.exe", "graphics_api": "dx9"})
        manifest = parse_manifest(json.dumps(value))
        game = Game("steam:123", "Example Game", "Steam", Path("/game"), app_id="123")
        recommendation = recommendation_for(manifest, game)
        self.assertTrue(recommendation.executable_missing)
        self.assertIsNone(recommendation.executable)
        self.assertEqual(recommendation.proxy, "d3d9.dll")

    def test_recommendation_fields_reject_unsafe_targets_and_unknown_proxies(self):
        for fields in (
            {"executable": "..\\outside.exe"},
            {"executable": "C:\\outside.exe"},
            {"executable": "readme.txt"},
            {"reshade_proxy": "version.dll"},
            {"graphics_api": "vulkan"},
            {"graphics_api": "dx12", "reshade_proxy": "d3d9.dll"},
        ):
            with self.subTest(fields=fields):
                value = json.loads(_payload())
                value["games"][0].update(fields)
                with self.assertRaises(ManifestError):
                    parse_manifest(json.dumps(value))


if __name__ == "__main__":
    unittest.main()
