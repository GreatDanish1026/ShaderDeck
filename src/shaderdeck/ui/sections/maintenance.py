from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import time

from gi.repository import Adw, GLib, Gtk

from ...backups import BackupSummary
from ...history import Event, relative_time
from ...status import health_view, rollback_text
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

        # Shown after Update All changed this game, until something else changes it.
        self.undo_row = Adw.ActionRow(use_markup=False, subtitle_lines=3)
        self.undo_row.set_title("Undo last update")
        self.undo_button = button("Undo Update", self.confirm_undo)
        self.undo_row.add_suffix(self.undo_button)
        self.add(self.undo_row)

        self.history_row = Adw.ActionRow(use_markup=False, subtitle_lines=2, activatable=True)
        self.history_row.set_title("History")
        self.history_row.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
        self.history_row.connect("activated", lambda *_: self.show_history())
        self.add(self.history_row)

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
        rollback = page.services.rollback.available(game.id)
        self.undo_row.set_visible(rollback is not None)
        if rollback:
            self.undo_row.set_subtitle(rollback_text(rollback.labels, rollback.when))
            self.undo_button.set_sensitive(ready)
        events = page.services.history.events(game.id)
        self.history_row.set_visible(bool(events))
        if events:
            latest = events[0]
            self.history_row.set_subtitle(f"{latest.component} {latest.action} · {relative_time(latest.time)}")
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
                 "reframework": "REFramework", "asi": "the ASI Loader", "optiscaler": "OptiScaler",
                 "neural": "neural rendering"}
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

    # -- Undo and history --------------------------------------------------------
    def confirm_undo(self) -> None:
        page = self.page
        game = page.game
        rollback = page.services.rollback.available(game.id) if game else None
        if not game or not rollback:
            return

        def undo() -> None:
            page.set_busy(True, "Undoing the update…")

            def done(_value: object) -> None:
                page.set_busy(False)
                page.after_change()
                page.window.toast("Update undone")

            def failed(error: BaseException) -> None:
                page.set_busy(False)
                page.after_change()
                page.window.error(str(error))

            def work() -> None:
                from ...history import cause

                with cause("Undo update"):
                    page.services.rollback.undo(game)

            run_in_background(work, done, failed)

        confirm(page.window, "Undo the last update?",
                rollback_text(rollback.labels, rollback.when) + ". Settings you changed since stay as they are.",
                "Undo Update", undo)

    def show_history(self) -> None:
        page = self.page
        if page.game:
            HistoryDialog(page.game.name, page.services.history.events(page.game.id)).present(page.window)


class HistoryDialog(Adw.Dialog):
    """What ShaderDeck changed in one game, newest first, grouped by day."""

    def __init__(self, game_name: str, events: list[Event]):
        super().__init__(title="History", content_width=520, content_height=560)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        page = Adw.PreferencesPage(description=f"What ShaderDeck changed in {GLib.markup_escape_text(game_name)}")
        group: Adw.PreferencesGroup | None = None
        day = None
        for event in events:
            label = self._day(event.time)
            if label != day or group is None:
                day = label
                group = Adw.PreferencesGroup(title=label)
                page.add(group)
            row = Adw.ActionRow(use_markup=False, subtitle_lines=3)
            row.set_title(f"{event.component} {event.action}")
            details = [part for part in (event.detail, event.cause) if part]
            row.set_subtitle(" · ".join(details))
            clock = Gtk.Label(label=time.strftime("%H:%M", time.localtime(event.time)), valign=Gtk.Align.CENTER)
            clock.add_css_class("dim-label")
            clock.add_css_class("numeric")
            row.add_suffix(clock)
            icon = {"installed": "list-add-symbolic", "updated": "view-refresh-symbolic",
                    "removed": "user-trash-symbolic"}.get(event.action, "document-edit-symbolic")
            row.add_prefix(Gtk.Image.new_from_icon_name(icon))
            group.add(row)
        toolbar.set_content(page)
        self.set_child(toolbar)

    @staticmethod
    def _day(when: float) -> str:
        today = time.localtime()
        moment = time.localtime(when)
        if moment[:3] == today[:3]:
            return "Today"
        if moment[:3] == time.localtime(time.time() - 86400)[:3]:
            return "Yesterday"
        return time.strftime("%-d %B %Y", moment)
