import unittest

from shaderdeck.mod_browser import catalog_entries, filter_catalog
from shaderdeck.models import LumaMod, RenoDxMod


class ModBrowserTests(unittest.TestCase):
    def setUp(self):
        self.entries = catalog_entries(
            [
                RenoDxMod("Cyberpunk 2077", "https://example.test/cp.zip", "working", "Filoppi"),
                RenoDxMod("Batman Arkham Knight", None, "in-progress", "Pumbo", "https://example.test/batman"),
            ],
            [
                LumaMod("BioShock Remastered", "https://example.test/bio.zip", "working", "Pumbo", notes="HDR fix"),
            ],
        )

    def test_entries_include_both_catalogs_and_are_sorted(self):
        self.assertEqual(
            [(entry.kind, entry.name) for entry in self.entries],
            [
                ("Luma", "BioShock Remastered"),
                ("RenoDX", "Batman Arkham Knight"),
                ("RenoDX", "Cyberpunk 2077"),
            ],
        )

    def test_filter_matches_multiple_fields_and_terms(self):
        self.assertEqual(
            [entry.name for entry in filter_catalog(self.entries, "pumbo progress")],
            ["Batman Arkham Knight"],
        )
        self.assertEqual(
            [entry.name for entry in filter_catalog(self.entries, "hdr", "Luma")],
            ["BioShock Remastered"],
        )
        self.assertEqual(filter_catalog(self.entries, "cyberpunk", "Luma"), [])


if __name__ == "__main__":
    unittest.main()
