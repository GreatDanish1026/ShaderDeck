import os
import tempfile
import time
import unittest
from pathlib import Path

from shaderdeck.downloads import downloads_dir, find_new_download, score_download, source_label


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.since = time.time() - 1

    def tearDown(self):
        self.temp.cleanup()

    def _file(self, name: str, age: float = 0) -> Path:
        path = self.root / name
        path.write_bytes(b"data")
        if age:
            stamp = time.time() - age
            os.utime(path, (stamp, stamp))
        return path

    def test_prefers_matching_addon_and_ignores_partial_or_old_files(self):
        self._file("renodx-sinkingcity2.addon64.part")
        self._file("renodx-oldgame.addon64", age=3600)
        self._file("holiday-photos.zip")
        expected = self._file("RenoDX - Sinking City 2-123-1-0.zip")
        match = find_new_download(self.root, self.since, "The Sinking City 2")
        self.assertEqual(match.path, expected)

    def test_unrelated_zip_is_never_offered(self):
        self._file("invoice.zip")
        self.assertIsNone(find_new_download(self.root, self.since, "Cyberpunk 2077"))

    def test_bare_addon_is_accepted(self):
        addon = self._file("something.addon64")
        self.assertEqual(find_new_download(self.root, self.since, "Game").path, addon)
        self.assertIsNone(find_new_download(self.root, self.since, "Game", {addon}))

    def test_scores_and_labels(self):
        self.assertEqual(score_download(Path("x.txt"), "x"), 0)
        self.assertGreater(score_download(Path("renodx-cyberpunk.addon64"), "Cyberpunk 2077"),
                           score_download(Path("renodx-other.addon64"), "Cyberpunk 2077"))
        self.assertEqual(source_label("https://www.nexusmods.com/x"), "Nexus Mods")
        self.assertEqual(source_label("https://discord.gg/x"), "Discord")

    def test_reads_xdg_download_dir(self):
        config = self.root / ".config"
        config.mkdir()
        (self.root / "Dl").mkdir()
        (config / "user-dirs.dirs").write_text('XDG_DOWNLOAD_DIR="$HOME/Dl"\n')
        previous = os.environ.pop("XDG_CONFIG_HOME", None)
        try:
            self.assertEqual(downloads_dir(self.root), self.root / "Dl")
        finally:
            if previous is not None:
                os.environ["XDG_CONFIG_HOME"] = previous


if __name__ == "__main__":
    unittest.main()
