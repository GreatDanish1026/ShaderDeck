import unittest
from pathlib import Path

from shaderdeck.drop_imports import (
    GAME_EXECUTABLE, RENODX_PACKAGE, RESHADE_TEMPLATE, SHADERDECK_BACKUP,
    classify_dropped_file,
)


class DropImportTests(unittest.TestCase):
    def test_supported_files_are_classified_case_insensitively(self):
        expected = {
            "Cinema.INI": RESHADE_TEMPLATE,
            "mod.addon": RENODX_PACKAGE,
            "mod.ADDON32": RENODX_PACKAGE,
            "mod.addon64": RENODX_PACKAGE,
            "release.ZIP": RENODX_PACKAGE,
            "Backup.SHADERDECK.ZIP": SHADERDECK_BACKUP,
            "Game.EXE": GAME_EXECUTABLE,
        }
        for name, kind in expected.items():
            with self.subTest(name=name):
                self.assertEqual(classify_dropped_file(Path(name)), kind)

    def test_unsupported_files_are_rejected(self):
        for name in ("readme.txt", "shader.fx", "library.dll", "folder"):
            with self.subTest(name=name):
                self.assertIsNone(classify_dropped_file(Path(name)))


if __name__ == "__main__":
    unittest.main()
