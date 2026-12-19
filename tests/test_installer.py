import hashlib
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from shaderdeck.installer import (
    FileConflict, InstallError, InstallStore, Installer, is_newer_version,
    pe_architecture,
)
from shaderdeck.models import Game, GameInstall, LumaMod, ManagedFile, RenoDxMod


def _pe(path: Path, architecture: int = 64) -> Path:
    data = bytearray(256)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 128)
    data[128:132] = b"PE\0\0"
    struct.pack_into("<H", data, 132, 0x8664 if architecture == 64 else 0x14C)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _archive(path: Path) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("ReShade64.dll", b"new reshade")
        archive.writestr("ReShade32.dll", b"new reshade 32")
    return path


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def _setup(self, game_id: str = "game"):
        exe = _pe(self.root / "game/Game.exe")
        game = Game(game_id, "Game", "Custom", exe.parent, exe, executables=[exe])
        installer = Installer(self.root / "cache", InstallStore(self.root / "state.json"))
        return exe, game, installer

    def test_pe_architecture(self):
        self.assertEqual(pe_architecture(_pe(self.root / "64.exe", 64)), 64)
        self.assertEqual(pe_architecture(_pe(self.root / "32.exe", 32)), 32)

    def test_reshade_version_comparison_handles_different_widths(self):
        self.assertTrue(is_newer_version("6.10.0", "6.9.1"))
        self.assertFalse(is_newer_version("6.9", "6.9.0"))
        self.assertFalse(is_newer_version("6.8.2", "6.9.0"))

    def test_old_install_records_gain_update_fields(self):
        install = GameInstall.from_dict({
            "game_id": "game", "game_name": "Game", "executable": "/game.exe",
            "reshade_version": "6.9.0", "renodx_name": "Mod", "luma_name": "Luma",
        })
        self.assertIsNone(install.renodx_url)
        self.assertIsNone(install.renodx_release)
        self.assertIsNone(install.luma_url)
        self.assertIsNone(install.luma_release)
        self.assertIsNone(install.peak_nits)
        self.assertEqual(install.reshade_channel, "stable")
        self.assertIsNone(install.reshade_release)
        self.assertIsNone(install.reshade_template)
        self.assertIsNone(install.reshade_template_backup)

    def test_install_and_uninstall_owned_files(self):
        exe, game, installer = self._setup("steam:1")
        installer.install_reshade(game, archive=_archive(self.root / "reshade.exe"), version="6.9.0")
        proxy = exe.parent / "dxgi.dll"
        self.assertEqual(proxy.read_bytes(), b"new reshade")
        self.assertTrue((exe.parent / "ReShade.ini").exists())
        self.assertEqual(installer.store.get(game.id).reshade_version, "6.9.0")
        installer.uninstall(game.id)
        self.assertFalse(proxy.exists())
        self.assertFalse((exe.parent / "ReShade.ini").exists())
        self.assertIsNone(installer.store.get(game.id))

    def test_nightly_dll_records_its_channel_and_release(self):
        exe, game, installer = self._setup()
        source = self.root / "ReShade64.dll"
        source.write_bytes(b"nightly reshade")

        installer.install_reshade_dll(
            game, source, "dxgi.dll", "Nightly · abcdef0",
            "nightly", "abcdef012345", target_dir=exe.parent,
        )

        install = installer.store.get(game.id)
        self.assertEqual(install.reshade_channel, "nightly")
        self.assertEqual(install.reshade_release, "abcdef012345")
        self.assertEqual(install.reshade_version, "Nightly · abcdef0")
        self.assertEqual((exe.parent / "dxgi.dll").read_bytes(), b"nightly reshade")

    def test_conflict_requires_opt_in_and_restores_backup(self):
        exe, game, installer = self._setup("custom:game")
        proxy = exe.parent / "dxgi.dll"
        proxy.write_bytes(b"original")
        archive = _archive(self.root / "reshade.exe")
        with self.assertRaises(FileConflict):
            installer.install_reshade(game, archive=archive, version="1.0")
        self.assertEqual(proxy.read_bytes(), b"original")
        installer.install_reshade(game, archive=archive, version="1.0", allow_backup=True)
        self.assertEqual(proxy.read_bytes(), b"new reshade")
        installer.uninstall(game.id)
        self.assertEqual(proxy.read_bytes(), b"original")

    def test_modified_managed_file_is_not_deleted(self):
        exe, game, installer = self._setup()
        installer.install_reshade(game, archive=_archive(self.root / "reshade.exe"), version="1.0")
        proxy = exe.parent / "dxgi.dll"
        proxy.write_bytes(b"user changed this")
        installer.uninstall(game.id)
        self.assertEqual(proxy.read_bytes(), b"user changed this")

    def test_verify_reports_healthy_missing_and_modified_files_by_component(self):
        exe, game, installer = self._setup()
        installer.install_reshade(
            game, archive=_archive(self.root / "reshade.exe"), version="6.9.0",
        )
        addon = self.root / "game.addon64"
        addon.write_bytes(b"renodx")
        installer.install_renodx_file(game, RenoDxMod("Game", None), addon)
        healthy = installer.verify(game.id)
        self.assertTrue(healthy.healthy)
        self.assertEqual(healthy.managed_files, 3)

        (exe.parent / "dxgi.dll").write_bytes(b"modified")
        (exe.parent / addon.name).unlink()
        damaged = installer.verify(game.id)
        self.assertFalse(damaged.healthy)
        self.assertTrue(damaged.needs_repair("reshade"))
        self.assertTrue(damaged.needs_repair("renodx"))
        self.assertEqual(
            {(issue.component, issue.reason) for issue in damaged.issues},
            {("reshade", "modified"), ("renodx", "missing")},
        )

    def test_verify_allows_legitimate_managed_ini_changes(self):
        exe, game, installer = self._setup()
        installer.install_reshade(
            game, archive=_archive(self.root / "reshade.exe"), version="6.9.0",
        )
        reshade_ini = exe.parent / "ReShade.ini"
        reshade_ini.write_text(reshade_ini.read_text() + "\n[renodx-preset1]\nToneMapPeakNits=3700\n")

        self.assertTrue(installer.verify(game.id).healthy)

        reshade_ini.unlink()
        health = installer.verify(game.id)
        self.assertFalse(health.healthy)
        self.assertEqual(
            [(issue.path.name, issue.reason) for issue in health.issues],
            [("ReShade.ini", "missing")],
        )

    def test_reshade_template_merges_switches_and_restores_original(self):
        exe, game, installer = self._setup()
        installer.install_reshade(
            game, archive=_archive(self.root / "reshade.exe"), version="6.9.0",
        )
        reshade_ini = exe.parent / "ReShade.ini"
        reshade_ini.write_text(
            "[GENERAL]\nEffectSearchPaths=Original shaders\nTextureSearchPaths=Keep me\n"
            "\n[SCREENSHOT]\nSavePath=Old path\n"
        )
        saved = installer.store.get(game.id)
        record = next(item for item in saved.files if Path(item.path) == reshade_ini)
        record.sha256 = hashlib.sha256(reshade_ini.read_bytes()).hexdigest()
        installer.store.save(saved)
        original = reshade_ini.read_text()
        first = self.root / "Cinema.ini"
        first.write_text(
            "[GENERAL]\nEffectSearchPaths=Cinema shaders\n"
            "[SCREENSHOT]\nSavePath=Captures\n"
        )
        second = self.root / "Performance.ini"
        second.write_text("[GENERAL]\nEffectSearchPaths=Fast shaders\n")

        installer.apply_reshade_template(game.id, first)
        backup = Path(installer.store.get(game.id).reshade_template_backup)
        self.assertEqual(backup.read_text(), original)
        self.assertIn("EffectSearchPaths=Cinema shaders", reshade_ini.read_text())
        self.assertIn("TextureSearchPaths=Keep me", reshade_ini.read_text())
        self.assertIn("SavePath=Captures", reshade_ini.read_text())
        self.assertTrue(installer.verify(game.id).healthy)

        installer.apply_reshade_template(game.id, second)
        self.assertEqual(backup.read_text(), original)
        self.assertIn("EffectSearchPaths=Fast shaders", reshade_ini.read_text())
        self.assertEqual(installer.store.get(game.id).reshade_template, "Performance.ini")

        installer.restore_reshade_template(game.id)
        self.assertEqual(reshade_ini.read_text(), original)
        self.assertFalse(backup.exists())
        restored = installer.store.get(game.id)
        self.assertIsNone(restored.reshade_template)
        self.assertIsNone(restored.reshade_template_backup)
        self.assertTrue(installer.verify(game.id).healthy)

    def test_uninstall_removes_template_backup(self):
        _exe, game, installer = self._setup()
        installer.install_reshade(
            game, archive=_archive(self.root / "reshade.exe"), version="6.9.0",
        )
        template = self.root / "Template.ini"
        template.write_text("[GENERAL]\nPresetPath=Preset.ini\n")
        install = installer.apply_reshade_template(game.id, template)
        backup = Path(install.reshade_template_backup)
        self.assertTrue(backup.exists())

        installer.remove_component(game.id, "reshade")

        self.assertFalse(backup.exists())
        self.assertIsNone(installer.store.get(game.id))

    def test_reinstall_repairs_a_missing_managed_addon(self):
        exe, game, installer = self._setup()
        installer.install_reshade(
            game, archive=_archive(self.root / "reshade.exe"), version="6.9.0",
        )
        addon = self.root / "game.addon64"
        addon.write_bytes(b"renodx")
        mod = RenoDxMod("Game", None)
        installer.install_renodx_file(game, mod, addon)
        installed_addon = exe.parent / addon.name
        installed_addon.unlink()
        self.assertTrue(installer.verify(game.id).needs_repair("renodx"))
        installer.install_renodx_setup(game, mod, source=addon)
        self.assertTrue(installer.verify(game.id).healthy)

    def test_peak_nits_updates_all_presets_and_restores_reshade_ini(self):
        exe, game, installer = self._setup()
        installer.install_reshade(
            game, archive=_archive(self.root / "reshade.exe"), version="6.9.0",
        )
        reshade_ini = exe.parent / "ReShade.ini"
        original = reshade_ini.read_text()
        addon = self.root / "renodx-game.addon64"
        addon.write_bytes(b"renodx")
        installer.install_renodx_file(game, RenoDxMod("Game", None), addon)

        installer.set_peak_nits(game.id, 1500)

        content = reshade_ini.read_text()
        for index in range(1, 4):
            self.assertIn(f"[renodx-preset{index}]", content)
        self.assertEqual(content.count("ToneMapPeakNits=1500"), 3)
        saved = installer.store.get(game.id)
        self.assertEqual(saved.peak_nits, 1500)
        self.assertTrue(installer.verify(game.id).healthy)

        installer.remove_component(game.id, "renodx")
        self.assertEqual(reshade_ini.read_text(), original)
        restored = installer.store.get(game.id)
        self.assertTrue(any(
            item.component == "reshade" and Path(item.path) == reshade_ini
            for item in restored.files
        ))
        installer.remove_component(game.id, "reshade")
        self.assertFalse(reshade_ini.exists())

    def test_peak_nits_replaces_values_but_preserves_other_preset_settings(self):
        exe, game, installer = self._setup()
        installer.install_reshade(
            game, archive=_archive(self.root / "reshade.exe"), version="6.9.0",
        )
        ini = exe.parent / "ReShade.ini"
        ini.write_text(ini.read_text() + "\n[renodx-preset1]\nToneMapPeakNits = 800\nToneMapUINits=203\n")
        saved = installer.store.get(game.id)
        record = next(item for item in saved.files if Path(item.path) == ini)
        record.sha256 = hashlib.sha256(ini.read_bytes()).hexdigest()
        installer.store.save(saved)
        addon = self.root / "renodx-game.addon64"
        addon.write_bytes(b"renodx")
        installer.install_renodx_file(game, RenoDxMod("Game", None), addon)

        installer.set_peak_nits(game.id, 1200)

        content = ini.read_text()
        self.assertIn("ToneMapPeakNits = 1200", content)
        self.assertIn("ToneMapUINits=203", content)
        self.assertNotIn("ToneMapPeakNits = 800", content)

    def test_peak_nits_uses_the_addons_spelling_and_the_default(self):
        exe, game, installer = self._setup()
        installer.default_peak_nits = 1800
        installer.install_reshade(game, archive=_archive(self.root / "reshade.exe"), version="6.9.0")
        addon = self.root / "renodx-unityengine.addon64"
        addon.write_bytes(b"\0toneMapPeakNits\0")
        installer.install_renodx_file(game, RenoDxMod("Unity", None), addon)
        content = (exe.parent / "ReShade.ini").read_text()
        self.assertIn("[renodx-preset1]\ntoneMapPeakNits=1800", content)
        self.assertNotIn("ToneMapPeakNits", content)
        self.assertIsNone(installer.store.get(game.id).peak_nits)
        installer.set_peak_nits(game.id, 900)
        self.assertEqual(installer.store.get(game.id).peak_nits, 900)
        self.assertIn("toneMapPeakNits=900", (exe.parent / "ReShade.ini").read_text())

    def test_luma_peak_nits_in_both_formats(self):
        exe, game, installer = self._setup()
        installer.install_reshade(game, archive=_archive(self.root / "reshade.exe"), version="6.9.0")
        install = installer.store.get(game.id)
        luma_addon = exe.parent / "Luma-Game.addon64"
        luma_addon.write_bytes(b"luma")
        install.files.append(ManagedFile(str(luma_addon), "luma", hashlib.sha256(b"luma").hexdigest(), None))
        install.luma_name = "Game"
        installer.store.save(install)
        installer.set_peak_nits(game.id, 1100)
        self.assertIn("[Luma]\nScenePeakWhite=1100", (exe.parent / "ReShade.ini").read_text())
        self.assertTrue(installer.verify(game.id).healthy)

        exe2, game2, installer2 = self._setup("game2")
        exe2 = _pe(self.root / "game2/Game.exe")
        standalone = exe2.parent / "Luma.dll"
        standalone.write_bytes(b"luma")
        install2 = GameInstall(game2.id, game2.name, str(exe2), luma_name="Game",
                               files=[ManagedFile(str(standalone), "luma", hashlib.sha256(b"luma").hexdigest(), None)])
        installer.store.save(install2)
        count, failures = installer.apply_peak_nits_everywhere(1300)
        self.assertEqual((count, failures), (2, []))
        toml = exe2.parent / "Luma.toml"
        self.assertEqual(toml.read_text(), "[Luma]\nScenePeakWhite = 1300\n")
        managed = [item.path for item in installer.store.get(game2.id).files]
        self.assertIn(str(toml), managed)
        installer.remove_component(game2.id, "luma")
        self.assertFalse(toml.exists())

    def test_conflicts_name_every_file_and_edits(self):
        from shaderdeck.installer import Conflict
        exe, game, installer = self._setup()
        installer.install_reshade(game, archive=_archive(self.root / "reshade.exe"), version="6.9.0")
        ini = exe.parent / "ReShade.ini"
        ini.write_text(ini.read_text() + "\n[OVERLAY]\nKeyOverlay=36\n")
        addon = self.root / "renodx-game.addon64"
        addon.write_bytes(b"renodx")
        (exe.parent / addon.name).write_bytes(b"someone else's")
        with self.assertRaises(FileConflict) as caught:
            installer._preflight_all([exe.parent / addon.name, ini], installer.store.get(game.id), False)
        # Settings files are backed up without asking, so only the add-on is named.
        self.assertEqual(caught.exception.conflicts, [Conflict(exe.parent / addon.name, False)])
        (exe.parent / "other.fx").write_bytes(b"x")
        with self.assertRaises(FileConflict) as caught:
            installer._preflight_all([exe.parent / addon.name, ini, exe.parent / "other.fx"],
                                     installer.store.get(game.id), False)
        self.assertEqual([c.path.name for c in caught.exception.conflicts], [addon.name, "other.fx"])
        self.assertEqual(installer.edited_files(game.id, "reshade"), [ini])
        self.assertEqual(installer.edited_files(game.id, "renodx"), [])

    def test_reset_renodx_settings_replaces_old_values(self):
        prefix = self.root / "prefix"
        (prefix / "drive_c/users/steamuser").mkdir(parents=True)
        exe = _pe(self.root / "game/MyProject/Binaries/Win64/MyProject-Win64-Shipping.exe")
        game = Game("steam:11", "My Unreal Game", "Steam", self.root / "game", exe,
                    prefix=prefix, executables=[exe], engine="Unreal Engine 4/5")
        installer = Installer(self.root / "cache", InstallStore(self.root / "state.json"))
        installer.install_reshade(game, archive=_archive(self.root / "reshade.exe"), version="6.9.0")
        addon = self.root / "renodx-ue-extended.addon64"
        addon.write_bytes(b"\0ToneMapPeakNits\0")
        mod = RenoDxMod("UE Extended (generic)", None)
        installer.install_renodx_file(game, mod, addon)
        installer.set_peak_nits(game.id, 1400)
        ini = exe.parent / "ReShade.ini"
        expected = installer.renodx_ini_plan(game, mod, exe.parent / addon.name).defaults
        key, value = next(iter(expected.items()))
        ini.write_text(ini.read_text().replace(f"{key}={value}", f"{key}=old") + "\n[OVERLAY]\nKeyOverlay=36\n")

        installer.reset_renodx_settings(game, mod)
        content = ini.read_text()
        self.assertIn(f"{key}={value}", content)
        self.assertNotIn(f"{key}=old", content)
        self.assertIn("KeyOverlay=36", content)
        self.assertIn("ToneMapPeakNits=1400", content)
        self.assertTrue(installer.verify(game.id).healthy)

        other_exe, other_game, other = self._setup("plain")
        with self.assertRaisesRegex(InstallError, "Install RenoDX first"):
            other.reset_renodx_settings(other_game, mod)

    def test_peak_nits_range_is_validated(self):
        _exe, game, installer = self._setup()
        with self.assertRaisesRegex(InstallError, "48 and 10000"):
            installer._configure_peak_nits(
                GameInstall(game.id, game.name, str(game.executable)), 10001,
            )

    def test_ue_extended_configures_reshade_and_proton_engine_ini(self):
        prefix = self.root / "prefix"
        (prefix / "drive_c/users/steamuser").mkdir(parents=True)
        exe = _pe(self.root / "game/MyProject/Binaries/Win64/MyProject-Win64-Shipping.exe")
        game = Game(
            "steam:10", "My Unreal Game", "Steam", self.root / "game", exe,
            prefix=prefix, executables=[exe], engine="Unreal Engine 4/5",
        )
        installer = Installer(self.root / "cache", InstallStore(self.root / "state.json"))
        installer.install_reshade(
            game, archive=_archive(self.root / "reshade.exe"), version="6.9.0",
        )
        original_reshade = (exe.parent / "ReShade.ini").read_text()
        addon = self.root / "renodx-ue-extended.addon64"
        addon.write_bytes(b"ue extended")

        installer.install_renodx_file(game, RenoDxMod("UE Extended (generic)", None), addon)

        reshade = (exe.parent / "ReShade.ini").read_text()
        self.assertIn("[renodx]", reshade)
        self.assertIn("Set_Path=0", reshade)
        self.assertIn("Upgrade_R10G10B10A2_UNORM=\n", reshade)
        engine_ini = prefix / "drive_c/users/steamuser/AppData/Local/MyProject/Saved/Config/Windows/Engine.ini"
        self.assertIn("r.HDR.EnableHDROutput=1", engine_ini.read_text())
        self.assertIn("r.LUT.UpdateEveryFrame=1", engine_ini.read_text())
        self.assertEqual(engine_ini.stat().st_mode & 0o222, 0)
        self.assertTrue(installer.verify(game.id).healthy)

        installer.remove_component(game.id, "renodx")
        self.assertEqual((exe.parent / "ReShade.ini").read_text(), original_reshade)
        self.assertFalse(engine_ini.exists())
        self.assertTrue((exe.parent / "dxgi.dll").exists())

    def test_ue_extended_preserves_existing_ini_values_and_restores_files(self):
        prefix = self.root / "prefix"
        exe = _pe(self.root / "game/Project/Binaries/Win64/Project.exe")
        game = Game("heroic:ue", "Project", "Heroic", self.root / "game", exe, prefix=prefix)
        installer = Installer(self.root / "cache", InstallStore(self.root / "state.json"))
        installer.install_reshade(
            game, archive=_archive(self.root / "reshade.exe"), version="6.9.0",
        )
        reshade_ini = exe.parent / "ReShade.ini"
        reshade_ini.write_text(reshade_ini.read_text() + "\n[renodx]\nSet_Path=1\n")
        saved = installer.store.get(game.id)
        reshade_record = next(item for item in saved.files if Path(item.path) == reshade_ini)
        reshade_record.sha256 = hashlib.sha256(reshade_ini.read_bytes()).hexdigest()
        installer.store.save(saved)
        engine_ini = prefix / "drive_c/users/player/AppData/Local/Project/Saved/Config/WindowsNoEditor/Engine.ini"
        engine_ini.parent.mkdir(parents=True)
        engine_ini.write_text("[SystemSettings]\nr.AllowHDR=0\nr.CustomSetting=7\n")
        original_engine = engine_ini.read_text()
        addon = self.root / "renodx-ue-extended.addon64"
        addon.write_bytes(b"ue extended")

        installer.install_renodx_file(
            game, RenoDxMod("UE Extended", None), addon, allow_backup=True,
        )

        self.assertIn("Set_Path=1", reshade_ini.read_text())
        self.assertNotIn("Set_Path=0", reshade_ini.read_text())
        self.assertIn("r.AllowHDR=0", engine_ini.read_text())
        self.assertIn("r.CustomSetting=7", engine_ini.read_text())
        self.assertIn("r.HDR.EnableHDROutput=1", engine_ini.read_text())
        installer.remove_component(game.id, "renodx")
        self.assertEqual(engine_ini.read_text(), original_engine)

    def test_ue_extended_backs_up_the_games_engine_ini_without_asking(self):
        prefix = self.root / "prefix"
        exe = _pe(self.root / "game/Project/Binaries/Win64/Project.exe")
        game = Game("steam:ue", "Project", "Steam", self.root / "game", exe, prefix=prefix)
        installer = Installer(self.root / "cache", InstallStore(self.root / "state.json"))
        installer.install_reshade(
            game, archive=_archive(self.root / "reshade.exe"), version="6.9.0",
        )
        engine_ini = prefix / "drive_c/users/steamuser/AppData/Local/Project/Saved/Config/Windows/Engine.ini"
        engine_ini.parent.mkdir(parents=True)
        engine_ini.write_text("[SystemSettings]\nr.Custom=1\n")
        addon = self.root / "renodx-ue-extended.addon64"
        addon.write_bytes(b"ue extended")

        installer.install_renodx_file(game, RenoDxMod("UE Extended", None), addon)
        self.assertIn("r.Custom=1", engine_ini.read_text())
        backups = list(engine_ini.parent.glob("Engine.ini.shaderdeck-backup-*"))
        self.assertEqual(len(backups), 1)

        # ReShade rewrites its ini as it runs; a reinstall neither asks nor piles up backups.
        reshade_ini = exe.parent / "ReShade.ini"
        reshade_ini.write_text(reshade_ini.read_text() + "\n[OVERLAY]\nKeyOverlay=36\n")
        installer.install_renodx_file(game, RenoDxMod("UE Extended", None), addon)
        installer.install_renodx_file(game, RenoDxMod("UE Extended", None), addon)
        self.assertIn("KeyOverlay=36", reshade_ini.read_text())
        self.assertLessEqual(len(list(exe.parent.glob("ReShade.ini.shaderdeck-backup-*"))), 1)
        self.assertEqual(len(list(engine_ini.parent.glob("Engine.ini.shaderdeck-backup-*"))), 1)

        installer.remove_component(game.id, "renodx")
        self.assertEqual(engine_ini.read_text(), "[SystemSettings]\nr.Custom=1\n")
        # The edited ReShade.ini goes back to ReShade with its edits, and no snapshot is left behind.
        self.assertIn("KeyOverlay=36", reshade_ini.read_text())
        owner = next(item for item in installer.store.get(game.id).files if Path(item.path) == reshade_ini)
        self.assertEqual(owner.component, "reshade")
        self.assertEqual(list(exe.parent.glob("ReShade.ini.shaderdeck-backup-*")), [])

    def test_named_renodx_mod_does_not_apply_ue_extended_configuration(self):
        exe, game, installer = self._setup()
        game.prefix = self.root / "prefix"
        installer.install_reshade(
            game, archive=_archive(self.root / "reshade.exe"), version="6.9.0",
        )
        addon = self.root / "renodx-game.addon64"
        addon.write_bytes(b"named mod")
        installer.install_renodx_file(game, RenoDxMod("Named mod", None), addon)
        self.assertNotIn("[renodx]", (exe.parent / "ReShade.ini").read_text())
        self.assertFalse((game.prefix / "drive_c").exists())

    def test_reshade_repair_can_replace_a_missing_stale_proxy(self):
        exe, game, installer = self._setup()
        archive = _archive(self.root / "reshade.exe")
        installer.install_reshade(game, "dxgi.dll", archive=archive, version="6.9.0")
        (exe.parent / "dxgi.dll").unlink()
        self.assertTrue(installer.verify(game.id).needs_repair("reshade"))
        installer.install_reshade(game, "d3d11.dll", archive=archive, version="6.9.0")
        self.assertTrue(installer.verify(game.id).healthy)
        self.assertFalse(any(
            Path(item.path).name == "dxgi.dll"
            for item in installer.store.get(game.id).files
        ))

    def test_luma_archive_install_and_remove(self):
        exe, game, installer = self._setup()
        archive = self.root / "luma.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("Luma-Prey/Luma-Prey.addon64", b"luma addon")
            bundle.writestr("Luma-Prey/Luma.ini", b"[Luma]")
            bundle.writestr("Luma-Prey/Licenses/Luma_LICENSE.md", b"license")
        installer._download = lambda _url, destination, _label="files": Path(archive)  # type: ignore[method-assign]
        mod = LumaMod("Prey", "https://example.test/Luma-Prey.zip")
        installer.install_luma(game, mod, release="release-1")
        self.assertEqual((exe.parent / "Luma-Prey.addon64").read_bytes(), b"luma addon")
        self.assertEqual((exe.parent / "Licenses/Luma_LICENSE.md").read_bytes(), b"license")
        saved = installer.store.get(game.id)
        self.assertEqual(saved.luma_name, "Prey")
        self.assertEqual(saved.luma_url, mod.url)
        self.assertEqual(saved.luma_release, "release-1")
        installer.uninstall(game.id)
        self.assertFalse((exe.parent / "Luma-Prey.addon64").exists())

    def test_install_manually_downloaded_renodx_addon(self):
        exe, game, installer = self._setup()
        installer.install_reshade(
            game, archive=_archive(self.root / "reshade.exe"), version="6.9.0",
        )
        downloaded = self.root / "renodx-rdr.addon64"
        downloaded.write_bytes(b"renodx")
        mod = RenoDxMod(
            "Red Dead Redemption", None,
            source_url="https://www.nexusmods.com/reddeadredemption/mods/434",
        )
        installer.install_renodx_file(game, mod, downloaded)
        self.assertEqual((exe.parent / downloaded.name).read_bytes(), b"renodx")
        saved = installer.store.get(game.id)
        self.assertEqual(saved.renodx_name, "Red Dead Redemption")
        self.assertEqual(saved.renodx_url, mod.source_url)
        self.assertIsNotNone(saved.renodx_release)

    def test_component_removal_preserves_reshade_and_cascades_its_dependents(self):
        exe, game, installer = self._setup()
        installer.install_reshade(
            game, archive=_archive(self.root / "reshade.exe"), version="6.9.0",
        )
        addon = self.root / "renodx.addon64"
        addon.write_bytes(b"renodx")
        mod = RenoDxMod("Game", None)
        installer.install_renodx_file(game, mod, addon)

        installer.remove_component(game.id, "renodx")
        self.assertTrue((exe.parent / "dxgi.dll").exists())
        self.assertFalse((exe.parent / addon.name).exists())
        saved = installer.store.get(game.id)
        self.assertEqual(saved.reshade_version, "6.9.0")
        self.assertIsNone(saved.renodx_name)

        installer.install_renodx_file(game, mod, addon)
        installer.remove_component(game.id, "reshade")
        self.assertFalse((exe.parent / "dxgi.dll").exists())
        self.assertFalse((exe.parent / addon.name).exists())
        self.assertIsNone(installer.store.get(game.id))

    def test_component_removal_rejects_unknown_component(self):
        _exe, game, installer = self._setup()
        with self.assertRaises(InstallError):
            installer.remove_component(game.id, "unknown")

    def test_install_manually_downloaded_renodx_zip(self):
        exe, game, installer = self._setup()
        installer.install_reshade(
            game, archive=_archive(self.root / "reshade.exe"), version="6.9.0",
        )
        downloaded = self.root / "rdr.zip"
        with zipfile.ZipFile(downloaded, "w") as archive:
            archive.writestr("RenoDX/renodx-rdr.addon64", b"renodx")
        mod = RenoDxMod("Red Dead Redemption", None, source_url="https://nexusmods.com/rdr")
        installer.install_renodx_file(game, mod, downloaded)
        self.assertEqual((exe.parent / "renodx-rdr.addon64").read_bytes(), b"renodx")

    def test_renodx_setup_installs_reshade_dependency_first(self):
        exe, game, installer = self._setup()
        downloaded = self.root / "renodx-game.addon64"
        downloaded.write_bytes(b"renodx")
        mod = RenoDxMod("Game", None, source_url="https://example.test/mod")
        installer.install_renodx_setup(
            game, mod, "d3d11.dll", source=downloaded,
            reshade_archive=_archive(self.root / "reshade.exe"),
            reshade_version="6.9.0",
        )
        self.assertEqual((exe.parent / "d3d11.dll").read_bytes(), b"new reshade")
        self.assertEqual((exe.parent / downloaded.name).read_bytes(), b"renodx")
        saved = installer.store.get(game.id)
        self.assertEqual(saved.reshade_version, "6.9.0")
        self.assertEqual(saved.renodx_name, "Game")

    def test_source_fallback_uses_d3d9_and_32_bit_bin_directory(self):
        exe = _pe(self.root / "source/hl2.exe", 32)
        (self.root / "source/bin").mkdir()
        game = Game(
            "steam:220", "Half-Life 2", "Steam", self.root / "source", exe,
            app_id="220", engine="Source Engine 1",
        )
        installer = Installer(self.root / "cache", InstallStore(self.root / "state.json"))
        addon = self.root / "renodx-sourceengine.addon32"
        addon.write_bytes(b"source fallback")
        mod = RenoDxMod(
            "Source Engine (generic, 32-bit)",
            "https://github.com/CommandGenius/renodx/releases/download/snapshot/renodx-sourceengine.addon32",
        )

        installer.install_renodx_setup(
            game, mod, "d3d9.dll", source=addon,
            reshade_archive=_archive(self.root / "reshade.exe"),
            reshade_version="6.9.0",
        )

        self.assertEqual((game.install_dir / "bin/d3d9.dll").read_bytes(), b"new reshade 32")
        self.assertEqual((game.install_dir / "bin/renodx-sourceengine.addon32").read_bytes(), b"source fallback")
        self.assertTrue((game.install_dir / "bin/ReShade.ini").exists())
        self.assertFalse((game.install_dir / "d3d9.dll").exists())

    def test_source_fallback_relocates_an_existing_reshade_install(self):
        exe = _pe(self.root / "source/hl2.exe", 32)
        (self.root / "source/bin").mkdir()
        game = Game("steam:220", "Half-Life 2", "Steam", self.root / "source", exe)
        installer = Installer(self.root / "cache", InstallStore(self.root / "state.json"))
        archive = _archive(self.root / "reshade.exe")
        installer.install_reshade(game, "dxgi.dll", archive=archive, version="6.9.0")
        addon = self.root / "renodx-sourceengine.addon32"
        addon.write_bytes(b"source fallback")
        mod = RenoDxMod(
            "Source Engine (generic, 32-bit)",
            "https://github.com/CommandGenius/renodx/releases/download/snapshot/renodx-sourceengine.addon32",
        )

        installer.install_renodx_setup(
            game, mod, "dxgi.dll", source=addon,
            reshade_archive=archive, reshade_version="6.9.0",
        )

        self.assertFalse((game.install_dir / "dxgi.dll").exists())
        self.assertTrue((game.install_dir / "bin/d3d9.dll").exists())
        self.assertTrue(installer.verify(game.id).healthy)

    def test_renodx_setup_does_not_reinstall_existing_reshade(self):
        _exe, game, installer = self._setup()
        installer.install_reshade(
            game, archive=_archive(self.root / "reshade.exe"), version="6.9.0",
        )
        downloaded = self.root / "renodx-game.addon64"
        downloaded.write_bytes(b"renodx")
        with patch.object(installer, "install_reshade", wraps=installer.install_reshade) as install_reshade:
            installer.install_renodx_setup(
                game, RenoDxMod("Game", None), source=downloaded,
            )
        install_reshade.assert_not_called()

    def test_renodx_setup_rejects_package_before_installing_reshade(self):
        exe, game, installer = self._setup()
        invalid = self.root / "not-an-addon.txt"
        invalid.write_text("invalid")
        with self.assertRaises(InstallError):
            installer.install_renodx_setup(
                game, RenoDxMod("Invalid", None), source=invalid,
                reshade_archive=_archive(self.root / "reshade.exe"),
                reshade_version="6.9.0",
            )
        self.assertIsNone(installer.store.get(game.id))
        self.assertFalse((exe.parent / "dxgi.dll").exists())

    def test_curated_renodx_checksum_is_verified_before_install(self):
        _exe, game, installer = self._setup()
        installer.install_reshade(
            game, archive=_archive(self.root / "reshade.exe"), version="6.9.0",
        )
        downloaded = self.root / "renodx.addon64"
        downloaded.write_bytes(b"unexpected")
        mod = RenoDxMod("Curated", None, sha256="0" * 64)
        with self.assertRaisesRegex(InstallError, "SHA-256"):
            installer.install_renodx_file(game, mod, downloaded)
        self.assertFalse((game.install_dir / downloaded.name).exists())

    def test_curated_luma_checksum_accepts_matching_archive(self):
        exe, game, installer = self._setup()
        archive = self.root / "verified.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("Luma.addon64", b"verified")
        checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
        installer._download = lambda _url, _destination, _label="files": archive  # type: ignore[method-assign]
        installer.install_luma(
            game, LumaMod("Verified", "https://example.test/luma.zip", sha256=checksum),
        )
        self.assertEqual((exe.parent / "Luma.addon64").read_bytes(), b"verified")

    def test_luma_update_removes_files_dropped_from_new_release(self):
        exe, game, installer = self._setup()
        first = self.root / "first.zip"
        second = self.root / "second.zip"
        with zipfile.ZipFile(first, "w") as bundle:
            bundle.writestr("Luma.addon64", b"version one")
            bundle.writestr("obsolete.ini", b"old")
        with zipfile.ZipFile(second, "w") as bundle:
            bundle.writestr("Luma.addon64", b"version two")
        archives = iter((first, second))
        installer._download = lambda _url, _destination, _label="files": next(archives)  # type: ignore[method-assign]
        mod = LumaMod("Game", "https://example.test/luma.zip")
        installer.install_luma(game, mod, release="one")
        installer.install_luma(game, mod, release="two")
        self.assertEqual((exe.parent / "Luma.addon64").read_bytes(), b"version two")
        self.assertFalse((exe.parent / "obsolete.ini").exists())
        self.assertEqual(installer.store.get(game.id).luma_release, "two")

    def test_reinstall_repairs_a_missing_luma_file(self):
        exe, game, installer = self._setup()
        archive = self.root / "luma.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("Luma-BioShock Series.addon", b"luma")
            bundle.writestr("Luma/Settings.hlsl", b"settings")
        installer._download = lambda _url, _destination, _label="files": archive  # type: ignore[method-assign]
        mod = LumaMod("BioShock Remastered", "https://example.test/luma.zip")
        installer.install_luma(game, mod, release="one")
        installed_addon = exe.parent / "Luma-BioShock Series.addon"
        installed_addon.rename(installed_addon.with_suffix(".renamed"))
        self.assertTrue(installer.verify(game.id).needs_repair("luma"))
        installer.install_luma(game, mod, release="one")
        self.assertTrue(installer.verify(game.id).healthy)
        self.assertTrue(installed_addon.exists())

    def test_luma_rejects_archive_traversal(self):
        exe, game, installer = self._setup()
        archive = self.root / "unsafe.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("../outside.dll", b"unsafe")
        installer._download = lambda _url, destination, _label="files": Path(archive)  # type: ignore[method-assign]
        with self.assertRaises(Exception):
            installer.install_luma(game, LumaMod("Unsafe", "https://example.test/unsafe.zip"))
        self.assertFalse((self.root / "outside.dll").exists())


if __name__ == "__main__":
    unittest.main()
