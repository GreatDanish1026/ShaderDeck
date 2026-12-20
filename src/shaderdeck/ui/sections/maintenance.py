from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from gi.repository import Adw

from ...backups import BackupSummary
from ...status import health_view
from ..widgets import Badge, button, confirm, open_file, run_in_background, save_file

if TYPE_CHECKING:
    from ..game_page import GamePage


class MaintenanceGroup(Adw.PreferencesGroup):
    def __init__(self, page: "GamePage"):
        super().__init__(title="Files")
        self.page = page

        self.health_row = Adw.ActionRow(use_markup=False, title="Installed files", subtitle_lines=3)
        self.badge = Badge()
        self.health_row.add_suffix(self.badge)
        self.verify_button = button("", page.verify, icon="view-refresh-symbolic", flat=True,
                                    tooltip="Check the installed files again")
        self.health_row.add_suffix(self.verify_button)
        self.repair_button = button("Repair", page.repair, suggested=True)
        self.health_row.add_suffix(self.repair_button)
        self.add(self.health_row)

        self.backup_row = Adw.ActionRow(use_markup=False, 
            title="Backup",
            subtitle="A portable archive of this game's mod files and settings",
        )
        self.export_button = button("Export…", self.export_backup)
        self.restore_button = button("Restore…", self.restore_backup)
        self.backup_row.add_suffix(self.export_button)
        self.backup_row.add_suffix(self.restore_button)
        self.add(self.backup_row)

    def refresh(self) -> None:
        page = self.page
        game = page.game
        if not game:
            return
        if page.safe_active:
            self.health_row.set_subtitle("Paused while a game runs without mods")
            self.badge.set_label("Paused")
            self.badge.set_tone("neutral")
            self.repair_button.set_visible(False)
            self.verify_button.set_sensitive(False)
        else:
            view = health_view(page.health)
            self.health_row.set_subtitle(view.subtitle)
            self.badge.show_view(view)
            self.repair_button.set_visible(bool(view.action))
            self.repair_button.set_sensitive(game.is_ready and not page.busy)
            self.verify_button.set_sensitive(True)
        install = page.install
        healthy = bool(page.health and page.health.healthy)
        ready = game.is_ready and not page.safe_active and not page.busy
        self.export_button.set_sensitive(bool(ready and install and install.files and healthy))
        self.restore_button.set_sensitive(ready)
        if install and install.files and page.health and not healthy:
            self.backup_row.set_subtitle("Repair the installed files before exporting. Restoring still works.")
        else:
            self.backup_row.set_subtitle("A portable archive of this game's mod files and settings")

    def export_backup(self) -> None:
        page = self.page
        game = page.game
        if not game:
            return
        safe_name = "".join(c if c.isalnum() or c in " -_" else "_" for c in game.name).strip() or "ShaderDeck"

        def chosen(destination: Path) -> None:
            if destination.suffix.casefold() != ".zip":
                destination = destination.with_name(f"{destination.name}.shaderdeck.zip")
            page.set_busy(True, "Exporting backup…")

            def done(value: object) -> None:
                page.set_busy(False)
                if isinstance(value, BackupSummary):
                    page.window.toast(f"Exported {value.files} files")

            def failed(error: BaseException) -> None:
                page.set_busy(False)
                page.window.error(str(error))

            run_in_background(lambda: page.services.backups.export(game, destination), done, failed)

        save_file(page.window, "Export ShaderDeck backup", f"{safe_name}.shaderdeck.zip", chosen)

    def restore_backup(self) -> None:
        open_file(self.page.window, "Restore a ShaderDeck backup", "ShaderDeck backups",
                  ("*.shaderdeck.zip", "*.zip"), self.confirm_restore)

    def confirm_restore(self, source: Path) -> None:
        page = self.page
        game = page.game
        if not game:
            return
        try:
            summary = page.services.backups.inspect(source)
        except Exception as error:  # noqa: BLE001
            page.window.error(str(error))
            return
        names = {"reshade": "ReShade", "renodx": "RenoDX", "luma": "Luma", "limiter": "a frame limiter",
                 "reframework": "REFramework", "asi": "the ASI Loader", "optiscaler": "OptiScaler"}
        components = sorted({
            names.get(component, "Shader packs" if component.startswith("shaders:")
                      else "ReShade add-ons" if component.startswith("addon:") else component)
            for component in summary.components
        })
        other = (f" It was exported from {summary.game_name}, so check that it suits this game."
                 if summary.game_name != game.name else "")
        body = (f"Contains {', '.join(components)}. Files that would be replaced get timestamped backups.{other}")

        def restore() -> None:
            page.set_busy(True, "Restoring backup…")

            def done(value: object) -> None:
                page.set_busy(False)
                page.after_change()
                if isinstance(value, BackupSummary):
                    page.window.toast(f"Restored {value.files} files")

            def failed(error: BaseException) -> None:
                page.set_busy(False)
                page.after_change()  # some files may be back already (e.g. only the Vulkan layer failed)
                page.window.error(str(error))

            run_in_background(lambda: page.services.backups.restore(game, source), done, failed)

        confirm(page.window, f"Restore {summary.files} files?", body, "Restore", restore)
