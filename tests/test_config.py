import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from shaderdeck import config


class MigrationTests(unittest.TestCase):
    def test_flatpak_copies_host_records_once(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            host = home / ".local/share/shaderdeck"
            host.mkdir(parents=True)
            (host / "installs.json").write_text("{}")
            sandbox = home / ".var/app/x/data"
            env = {"FLATPAK_ID": "x", "XDG_DATA_HOME": str(sandbox), "HOME": str(home)}
            with patch.dict(os.environ, env), patch.object(Path, "home", return_value=home):
                path = config.data_dir()
                self.assertEqual((path / "installs.json").read_text(), "{}")
                (host / "installs.json").write_text('{"changed": 1}')
                config.data_dir()
                self.assertEqual((path / "installs.json").read_text(), "{}")

    def test_no_migration_outside_flatpak(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch.dict(os.environ, {"XDG_DATA_HOME": temporary}, clear=False):
                os.environ.pop("FLATPAK_ID", None)
                self.assertEqual(config.data_dir(), Path(temporary) / "shaderdeck")
                self.assertFalse((Path(temporary) / "shaderdeck").exists())


if __name__ == "__main__":
    unittest.main()
