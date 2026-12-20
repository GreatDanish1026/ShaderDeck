import tempfile
import unittest
import zipfile
from pathlib import Path

from shaderdeck.installer import InstallError, InstallStore, Installer
from shaderdeck.models import Game
from shaderdeck.shaders import (
    CATEGORIES, PACKS_BY_ID, SHADER_PACKS, STANDARD_PACK, ShaderPackService, dependents_of, ensure_search_paths,
)
from test_installer import _archive, _pe

SHA_A = "a" * 40
SHA_B = "b" * 40


def _pack_zip(path: Path, files: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("repo-abc/README.md", b"readme")
        for name, data in files.items():
            archive.writestr(f"repo-abc/{name}", data)
    return path


class FakeService(ShaderPackService):
    def __init__(self, cache_dir, installer, archives, commits):
        super().__init__(cache_dir, installer)
        self.archives = archives
        self.commits = commits

    def latest_commit(self, pack, max_age=0):
        return self.commits[pack.id]

    def download(self, pack, commit):
        return self.archives[(pack.id, commit)]


class ShaderPackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.exe = _pe(self.root / "game/Game.exe")
        self.game = Game("steam:1", "Game", "Steam", self.root / "game", self.exe, executables=[self.exe])
        self.store = InstallStore(self.root / "installs.json")
        self.installer = Installer(self.root / "cache", self.store)
        self.installer.install_reshade(self.game, "dxgi.dll", archive=_archive(self.root / "rs.zip"), version="6.9.0")
        standard = _pack_zip(self.root / "standard.zip", {
            "Shaders/ReShade.fxh": b"official header",
            "Shaders/Deband.fx": b"deband",
            "Textures/noise.png": b"png",
        })
        sweet_a = _pack_zip(self.root / "sweet-a.zip", {
            "Shaders/ReShade.fxh": b"stale header",
            "Shaders/SweetFX/Vibrance.fx": b"v1",
            "Shaders/Old.fx": b"old",
        })
        sweet_b = _pack_zip(self.root / "sweet-b.zip", {
            "Shaders/SweetFX/Vibrance.fx": b"v2",
        })
        self.service = FakeService(
            self.root / "cache", self.installer,
            {(STANDARD_PACK, SHA_A): standard, ("sweetfx", SHA_A): sweet_a, ("sweetfx", SHA_B): sweet_b},
            {STANDARD_PACK: SHA_A, "sweetfx": SHA_A},
        )
        self.shaders = self.root / "game/reshade-shaders"

    def tearDown(self):
        self.temp.cleanup()

    def test_pack_installs_into_its_own_folder_with_official_headers(self):
        install = self.service.install(self.game, PACKS_BY_ID["sweetfx"])
        self.assertEqual(install.shader_packs, {STANDARD_PACK: SHA_A, "sweetfx": SHA_A})
        self.assertEqual((self.shaders / "Shaders/standard/ReShade.fxh").read_bytes(), b"official header")
        self.assertFalse((self.shaders / "Shaders/sweetfx/ReShade.fxh").exists())
        self.assertEqual((self.shaders / "Shaders/sweetfx/SweetFX/Vibrance.fx").read_bytes(), b"v1")
        self.assertTrue((self.shaders / "Textures/standard/noise.png").exists())
        self.assertTrue(self.installer.verify(self.game.id).healthy)

    def test_update_replaces_and_prunes_files(self):
        self.service.install(self.game, PACKS_BY_ID["sweetfx"])
        self.service.commits["sweetfx"] = SHA_B
        self.assertEqual(self.service.updates(self.store.get(self.game.id)), {"sweetfx": SHA_B})
        install = self.service.install(self.game, PACKS_BY_ID["sweetfx"])
        self.assertEqual(install.shader_packs["sweetfx"], SHA_B)
        self.assertEqual((self.shaders / "Shaders/sweetfx/SweetFX/Vibrance.fx").read_bytes(), b"v2")
        self.assertFalse((self.shaders / "Shaders/sweetfx/Old.fx").exists())

    def test_remove_pack_keeps_reshade_and_other_packs(self):
        self.service.install(self.game, PACKS_BY_ID["sweetfx"])
        with self.assertRaises(InstallError):
            self.service.remove(self.game, STANDARD_PACK)
        install = self.service.remove(self.game, "sweetfx")
        self.assertEqual(install.shader_packs, {STANDARD_PACK: SHA_A})
        self.assertFalse((self.shaders / "Shaders/sweetfx").exists())
        self.assertTrue((self.root / "game/dxgi.dll").exists())

    def test_removing_reshade_removes_every_pack(self):
        self.service.install(self.game, PACKS_BY_ID["sweetfx"])
        self.installer.remove_component(self.game.id, "reshade")
        self.assertIsNone(self.store.get(self.game.id))
        self.assertFalse((self.shaders / "Shaders/standard/Deband.fx").exists())

    def test_requires_reshade(self):
        other = Game("steam:2", "Other", "Steam", self.root, self.exe)
        with self.assertRaisesRegex(InstallError, "Install ReShade"):
            self.service.install(other, PACKS_BY_ID["sweetfx"])


class SearchPathTests(unittest.TestCase):
    def test_adds_missing_paths_and_keeps_custom_entries(self):
        with tempfile.TemporaryDirectory() as temporary:
            ini = Path(temporary) / "ReShade.ini"
            ini.write_text("[GENERAL]\nEffectSearchPaths=D:\\custom\nPreset=x.ini\n[OTHER]\nA=1\n")
            ensure_search_paths(ini)
            text = ini.read_text()
            self.assertIn("EffectSearchPaths=D:\\custom,.\\reshade-shaders\\Shaders\\**", text)
            self.assertIn("TextureSearchPaths=.\\reshade-shaders\\Textures\\**", text)
            ensure_search_paths(ini)
            self.assertEqual(ini.read_text(), text)

    def test_existing_recursive_path_is_left_alone(self):
        with tempfile.TemporaryDirectory() as temporary:
            ini = Path(temporary) / "ReShade.ini"
            original = "[GENERAL]\nEffectSearchPaths=.\\reshade-shaders\\Shaders\\**\nTextureSearchPaths=.\\reshade-shaders\\Textures\n"
            ini.write_text(original)
            ensure_search_paths(ini)
            self.assertEqual(ini.read_text(), original)


class CatalogTests(unittest.TestCase):
    def test_every_pack_is_sound(self):
        self.assertEqual(len({pack.id for pack in SHADER_PACKS}), len(SHADER_PACKS))
        for pack in SHADER_PACKS:
            self.assertIn(pack.category, CATEGORIES, pack.id)
            self.assertIn(pack.layout, ("folders", "root"), pack.id)
            for needed in pack.requires:
                self.assertIn(needed, PACKS_BY_ID, pack.id)
        self.assertEqual(dependents_of("immerse", {"standard": "", "immerse": "", "meteor": ""}), ["meteor"])
        self.assertEqual(sorted(dependents_of(STANDARD_PACK, ["standard", "rcas", "sweetfx"])), ["rcas", "sweetfx"])
        self.assertEqual(dependents_of("sweetfx", ["standard", "sweetfx"]), [])


class LayoutAndRequirementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.exe = _pe(self.root / "game/Game.exe")
        self.game = Game("steam:1", "Game", "Steam", self.root / "game", self.exe, executables=[self.exe])
        self.store = InstallStore(self.root / "installs.json")
        self.installer = Installer(self.root / "cache", self.store)
        self.installer.install_reshade(self.game, "dxgi.dll", archive=_archive(self.root / "rs.zip"), version="6.9.0")
        archives = {
            ("standard", SHA_A): _pack_zip(self.root / "s.zip", {"Shaders/ReShade.fxh": b"h"}),
            ("rcas", SHA_A): _pack_zip(self.root / "r.zip", {"RCAS.fx": b"rcas", "docs/notes.fx": b"not this"}),
            ("immerse", SHA_A): _pack_zip(self.root / "i.zip", {"Shaders/MartysMods/mmx_global.fxh": b"g"}),
            ("meteor", SHA_A): _pack_zip(self.root / "m.zip", {"Shaders/MartysMods_HALFTONE.fx": b"m"}),
        }
        self.service = FakeService(self.root / "cache", self.installer, archives,
                                   {key: SHA_A for key in ("standard", "rcas", "immerse", "meteor")})
        self.shaders = self.root / "game/reshade-shaders/Shaders"

    def tearDown(self):
        self.temp.cleanup()

    def test_root_layout_takes_only_top_level_effects(self):
        self.service.install(self.game, PACKS_BY_ID["rcas"])
        self.assertEqual((self.shaders / "rcas/RCAS.fx").read_bytes(), b"rcas")
        self.assertFalse((self.shaders / "rcas/docs").exists())

    def test_required_pack_comes_first_and_stays_while_needed(self):
        self.service.install(self.game, PACKS_BY_ID["meteor"])
        self.assertEqual(sorted(self.store.get(self.game.id).shader_packs), ["immerse", "meteor", "standard"])
        self.assertTrue((self.shaders / "immerse/MartysMods/mmx_global.fxh").is_file())
        with self.assertRaises(InstallError):
            self.service.remove(self.game, "immerse")
        self.service.remove(self.game, "meteor")
        self.service.remove(self.game, "immerse")
        self.assertFalse((self.shaders / "immerse").exists())


class BranchHeadTests(unittest.TestCase):
    def test_parses_the_ref_list(self):
        from unittest import mock
        from shaderdeck import net
        body = (b"001e# service=git-upload-pack\n0000015b" + b"1" * 40 + b" HEAD\x00multi_ack symref=HEAD:refs/heads/main\n"
                b"003f" + b"2" * 40 + b" refs/heads/main\n003f" + b"3" * 40 + b" refs/heads/mainline\n")

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, _size):
                return body

        with mock.patch("urllib.request.urlopen", return_value=Response()):
            self.assertEqual(net.github_branch_head("a/b", "main"), "2" * 40)
            self.assertEqual(net.github_branch_head("a/b", "mainline"), "3" * 40)
            self.assertIsNone(net.github_branch_head("a/b", "slim"))


if __name__ == "__main__":
    unittest.main()
