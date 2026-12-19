import unittest

from shaderdeck.catalog import (
    match_luma, match_mod, merge_luma_release_assets, normalize_name,
    parse_catalog, parse_luma_catalog,
)
from shaderdeck.models import LumaMod


MARKDOWN = """
| Name | Maintainer | Links | Status |
| :--- | :--- | :--- | :---: |
| Control Ultimate Edition | Alice | [Snapshot](https://example.test/renodx-control.addon64) | :white_check_mark: |
| Some WIP Game | Bob | [Snapshot](https://example.test/renodx-wip.addon64) | :construction: |
| Nexus Only | Carol | [Nexus](https://nexusmods.com/example) | :white_check_mark: |
"""


class CatalogTests(unittest.TestCase):
    def test_parse_catalog_extracts_direct_addons_and_status(self):
        mods = parse_catalog(MARKDOWN)
        self.assertEqual(len(mods), 3)
        self.assertEqual(mods[0].name, "Control Ultimate Edition")
        self.assertEqual(mods[0].url, "https://example.test/renodx-control.addon64")
        self.assertEqual(mods[0].status, "working")
        self.assertEqual(mods[1].status, "in-progress")
        self.assertIsNone(mods[2].url)
        self.assertEqual(mods[2].source_url, "https://nexusmods.com/example")

    def test_nested_nexus_badge_uses_page_instead_of_badge_image(self):
        markdown = """
| Name | Maintainer | Links | Status |
| :--- | :--- | :--- | :---: |
| Red Dead Redemption | Musa | [![Nexus](https://img.shields.io/nexus)](https://www.nexusmods.com/reddeadredemption/mods/434) | ✅ |
"""
        mod = parse_catalog(markdown)[0]
        self.assertIsNone(mod.url)
        self.assertEqual(mod.source_url, "https://www.nexusmods.com/reddeadredemption/mods/434")

    def test_match_ignores_edition_and_trademark_noise(self):
        match, confidence = match_mod("Control™", parse_catalog(MARKDOWN))
        self.assertIsNotNone(match)
        self.assertEqual(match.name, "Control Ultimate Edition")
        self.assertEqual(confidence, 1.0)

    def test_normalize_name_is_stable(self):
        self.assertEqual(normalize_name("NieR®:Automata Game of the YoRHa Edition"), "nierautomatagameoftheyorha")

    def test_parse_and_match_luma_catalog(self):
        markdown = """
# Completed Mods
| Name | Author | Download Link | Status | Special Notes | Features |
|------|--------|---------------|--------|---------------|----------|
| Prey | Pumbo | [![GitHub][gh]](https://github.test/Luma-Prey.zip) | ✅ | DX11 | |
| Bayonetta | Author | [Nexus](https://nexusmods.com/bayonetta/mods/1) | ✅ | | |
# WIP Mods
"""
        mods = parse_luma_catalog(markdown)
        self.assertEqual(len(mods), 2)
        self.assertEqual(mods[0].url, "https://github.test/Luma-Prey.zip")
        self.assertIsNone(mods[1].url)
        self.assertIn("nexusmods.com", mods[1].source_url)
        match, confidence = match_luma("Prey", mods)
        self.assertEqual(match.name, "Prey")
        self.assertEqual(confidence, 1.0)

    def test_legacy_edition_is_not_globally_discarded_for_luma(self):
        match, confidence = match_luma(
            "Legacy of Kain: Legacy Edition",
            [LumaMod("Legacy of Kain", None)],
        )
        self.assertIsNone(match)
        self.assertLess(confidence, 0.86)

    def test_luma_release_merge_replaces_and_disables_stale_links(self):
        mods = [
            LumaMod("Current", "https://github.com/Filoppi/Luma-Framework/releases/latest/download/Luma-Current.zip"),
            LumaMod("Stale", "https://github.com/Filoppi/Luma-Framework/releases/latest/download/Luma-Stale.zip"),
        ]
        release = {"assets": [
            {"name": "Luma-Current.zip", "browser_download_url": "https://download.test/tag/Luma-Current.zip"},
            {"name": "Luma-New_Game.zip", "browser_download_url": "https://download.test/tag/Luma-New_Game.zip"},
        ]}
        merged = merge_luma_release_assets(mods, release)
        self.assertEqual(merged[0].url, "https://download.test/tag/Luma-Current.zip")
        self.assertIsNone(merged[1].url)
        self.assertTrue(any(mod.name == "New Game" for mod in merged))
