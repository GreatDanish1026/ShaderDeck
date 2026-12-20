"""Update All: what will change in each game, with a checkbox per update."""
from __future__ import annotations

from typing import TYPE_CHECKING, Callable

from gi.repository import Adw, GLib, Gtk

from ..status import update_detail
from .widgets import button

if TYPE_CHECKING:
    from .state import PendingUpdate
    from .window import ShaderDeckWindow


class UpdatesDialog(Adw.Dialog):
    def __init__(self, window: "ShaderDeckWindow", updates: list["PendingUpdate"],
                 on_update: Callable[[list["PendingUpdate"]], None]):
        super().__init__(title="Updates", content_width=560, content_height=560)
        self.window = window
        self.on_update = on_update
        self.checks: list[tuple[Gtk.CheckButton, "PendingUpdate"]] = []

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)
        header.pack_start(button("Cancel", self.close))
        self.update_button = button("Update", self._update, suggested=True)
        header.pack_end(self.update_button)
        toolbar.add_top_bar(header)

        page = Adw.PreferencesPage()
        store = window.services.store
        games: dict[str, list["PendingUpdate"]] = {}
        for update in updates:
            games.setdefault(update.game.id, []).append(update)
        for game_updates in sorted(games.values(), key=lambda items: items[0].game.name.casefold()):
            game = game_updates[0].game
            install = store.get(game.id)
            group = Adw.PreferencesGroup()
            group.set_title(GLib.markup_escape_text(game.name))  # group titles are markup
            for update in game_updates:
                row = Adw.ActionRow(use_markup=False)
                row.set_title(self._title(update, window.services._component_name))
                row.set_subtitle(update_detail(update.component, update.available, install))
                check = Gtk.CheckButton(active=True, valign=Gtk.Align.CENTER)
                check.connect("toggled", lambda *_: self._changed())
                row.add_prefix(check)
                row.set_activatable_widget(check)
                group.add(row)
                self.checks.append((check, update))
            page.add(group)

        automatic = Adw.PreferencesGroup()
        self.auto_row = Adw.SwitchRow(use_markup=False, active=window.services.settings.auto_update)
        self.auto_row.set_title("Install updates automatically")
        self.auto_row.set_subtitle("When ShaderDeck starts, except in games that are running. "
                                   "Each game's Files section can undo its last update.")
        self.auto_row.connect("notify::active", lambda row, _pspec: self._auto_changed(row.get_active()))
        automatic.add(self.auto_row)
        page.add(automatic)

        toolbar.set_content(page)
        self.set_child(toolbar)
        self._changed()

    @staticmethod
    def _title(update: "PendingUpdate", names: Callable[[str], str]) -> str:
        if update.component.startswith(("shaders:", "addon:")):
            return f"{update.label}: {names(update.component)}"
        return update.label

    def _selected(self) -> list["PendingUpdate"]:
        return [update for check, update in self.checks if check.get_active()]

    def _changed(self) -> None:
        count = len(self._selected())
        self.update_button.set_sensitive(count > 0)
        self.update_button.set_label("Update All" if count == len(self.checks) else
                                     f"Update {count}" if count else "Update")

    def _auto_changed(self, active: bool) -> None:
        self.window.services.settings.auto_update = active

    def _update(self) -> None:
        selected = self._selected()
        self.close()
        if selected:
            self.on_update(selected)
