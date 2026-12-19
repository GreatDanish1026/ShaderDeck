import tempfile
import unittest
import zipfile
from pathlib import Path

from shaderdeck import reframework
from shaderdeck.discovery import engine_from_scan, scan_directory
from shaderdeck.installer import FileConflict, InstallError, Installer, InstallStore
from shaderdeck.models import Game
from shaderdeck.updates import launch_dlls

from test_installer import _pe


def _zip(path: Path, entries: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return path


class DetectionTests(unittest.TestCase):
    def test_re_chunk_marks_re_engine_near_the_root_only(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "re_chunk_000.pak").write_bytes(b"")
            self.assertEqual(engine_from_scan(scan_directory(root)), "RE Engine")
        with tempfile.TemporaryDirectory() as temporary:
            deep = Path(temporary) / "mods" / "backup"
            deep.mkdir(parents=True)
            (deep / "re_chunk_000.pak").write_bytes(b"")
            self.assertIsNone(engine_from_scan(scan_directory(Path(temporary))))

    def test_short_tag(self):
        self.assertEqual(reframework.short_tag("nightly-01476-726412df44fc"), "nightly 1476")
        self.assertEqual(reframework.short_tag("v1.5"), "v1.5")
        self.assertIsNone(reframework.short_tag(None))


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.game_dir = self.root / "game"
        self.game_dir.mkdir()
        exe = _pe(self.game_dir / "re8.exe")
        self.game = Game(id="g", name="RE", store="Steam", install_dir=self.game_dir, executable=exe,
                         executables=[exe], engine="RE Engine")
        self.store = InstallStore(self.root / "installs.json")
        self.installer = Installer(self.root / "cache", self.store)
        dll = _pe(self.root / "payload.dll")
        self.archive = _zip(self.root / "REFramework.zip",
                            {"dinput8.dll": dll.read_bytes(), "reframework_revision.txt": b"abc"})

    def tearDown(self):
        self.temporary.cleanup()

    def install_reshade(self):
        reshade = self.root / "ReShade64.dll"
        reshade.write_bytes(b"MZ reshade")
        self.installer.install_reshade_dll(self.game, reshade, "dxgi.dll", "6.9.1", "stable", "6.9.1")

    def test_installs_without_reshade_and_sets_the_launch_override(self):
        install = self.installer.install_reframework(self.game, source=self.archive, version="nightly 1476")
        self.assertTrue((self.game_dir / "dinput8.dll").is_file())
        self.assertEqual(install.reframework_name, "REFramework nightly 1476")
        self.assertIsNone(install.reframework_release)
        self.assertEqual(launch_dlls(install, "dxgi.dll"), "dxgi.dll,dinput8.dll")
        self.assertEqual(launch_dlls(None, "d3d9.dll"), "d3d9.dll")

    def test_removing_reshade_keeps_reframework(self):
        self.installer.install_reframework(self.game, source=self.archive)
        self.install_reshade()
        self.installer.remove_component("g", "reshade")
        install = self.store.get("g")
        self.assertFalse((self.game_dir / "dxgi.dll").exists())
        self.assertTrue((self.game_dir / "dinput8.dll").is_file())
        self.assertEqual(install.reframework_name, "REFramework")
        self.assertIsNone(install.reshade_version)

    def test_remove_all_and_remove_one(self):
        self.installer.install_reframework(self.game, source=self.archive)
        self.install_reshade()
        self.installer.remove_component("g", "reframework")
        self.assertFalse((self.game_dir / "dinput8.dll").exists())
        self.assertTrue((self.game_dir / "dxgi.dll").exists())
        self.installer.install_reframework(self.game, source=self.archive)
        self.installer.uninstall("g")
        self.assertFalse((self.game_dir / "dinput8.dll").exists())
        self.assertIsNone(self.store.get("g"))

    def test_existing_dinput8_needs_consent_and_is_restored(self):
        (self.game_dir / "dinput8.dll").write_bytes(b"MZ other mod")
        with self.assertRaises(FileConflict):
            self.installer.install_reframework(self.game, source=self.archive)
        self.installer.install_reframework(self.game, allow_backup=True, source=self.archive)
        self.installer.remove_component("g", "reframework")
        self.assertEqual((self.game_dir / "dinput8.dll").read_bytes(), b"MZ other mod")

    def test_dll_owned_by_another_component_is_refused(self):
        install = self.installer.install_reframework(self.game, source=self.archive)
        install.files[0].component = "limiter"  # pretend another component owns dinput8.dll
        self.store.save(install)
        with self.assertRaises(InstallError):
            self.installer.install_reframework(self.game, source=self.archive)

    def test_bad_archives(self):
        for entries in ({"readme.txt": b"x"}, {"a/dinput8.dll": b"MZ", "b/dinput8.dll": b"MZ"}, {"dinput8.dll": b"<html>"}):
            archive = _zip(self.root / "bad.zip", entries)
            with self.assertRaises(InstallError):
                self.installer.install_reframework(self.game, source=archive)
        not_zip = self.root / "page.html"
        not_zip.write_text("<html>")
        with self.assertRaises(InstallError):
            self.installer.install_reframework(self.game, source=not_zip)

    def test_32_bit_is_refused(self):
        exe32 = _pe(self.game_dir / "old.exe", 32)
        game = Game(id="g32", name="Old", store="Steam", install_dir=self.game_dir, executable=exe32, executables=[exe32])
        with self.assertRaises(InstallError):
            self.installer.install_reframework(game, source=self.archive)
