from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from gi.repository import Adw, Gtk

from ... import asi_loader
from ...discovery import executable_labels
from ...models import Game
from ...status import reshade_view, rule_notes
from ..widgets import Badge, NotesRow, button, open_file, open_folder, set_action_button

if TYPE_CHECKING:
    from ..game_page import GamePage


class ReShadeRow(Adw.ExpanderRow):
    def __init__(self, page: "GamePage"):
        super().__init__(use_markup=False, title="ReShade", subtitle_lines=2)
        from ..game_page import API_CHOICES

        self.page = page
        self.choices = API_CHOICES
        self._loading = False
        self.badge = Badge()
        self.action = button("Install", self._act, suggested=True)
        # ExpanderRow packs suffixes from the end, so this shows badge, then button.
        self.add_suffix(self.action)
        self.add_suffix(self.badge)

        self.notes_row = NotesRow()
        self.add_row(self.notes_row)

        self.exe_row = Adw.ComboRow(use_markup=False, title="Game executable", subtitle_lines=0)
        self.exe_row.connect("notify::selected", self._exe_changed)
        self.add_row(self.exe_row)
        # Shown instead of the picker when there is nothing to choose (one executable, or ReShade installed).
        self.exe_info = Adw.ActionRow(use_markup=False, title="Game executable", subtitle_lines=0)
        self.exe_folder = button("", self._open_exe_folder, icon="folder-open-symbolic", flat=True,
                                 tooltip="Open the folder")
        self.exe_info.add_suffix(self.exe_folder)
        self.add_row(self.exe_info)

        self.api_row = Adw.ComboRow(use_markup=False, 
            title="Graphics API", model=Gtk.StringList.new([label for label, _proxy in API_CHOICES]),
        )
        self.api_row.connect("notify::selected", self._api_changed)
        self.add_row(self.api_row)

        self.channel_row = Adw.ComboRow(use_markup=False, 
            title="Release channel", model=Gtk.StringList.new(["Stable", "Nightly"]),
            subtitle="Nightly follows the newest successful development build",
        )
        self.channel_row.connect("notify::selected", lambda *_: None if self._loading else self.page.refresh())
        self.add_row(self.channel_row)

        self.template_row = Adw.ActionRow(use_markup=False, 
            title="INI template",
            subtitle="Merge saved ReShade settings into this game, keeping everything else",
        )
        self.template_dropdown = Gtk.DropDown.new_from_strings(["No templates"])
        self.template_dropdown.set_valign(Gtk.Align.CENTER)
        self.template_row.add_suffix(self.template_dropdown)
        self.import_button = button("", self.import_template, icon="document-open-symbolic",
                                    flat=True, tooltip="Import a template…")
        self.template_row.add_suffix(self.import_button)
        self.apply_template_button = button("Apply", self.apply_template)
        self.template_row.add_suffix(self.apply_template_button)
        self.restore_template_button = button("Undo", self.restore_template,
                                              tooltip="Restore ReShade.ini from before the template")
        self.template_row.add_suffix(self.restore_template_button)
        self.add_row(self.template_row)

        self.remove_row = Adw.ActionRow(use_markup=False, 
            title="Remove ReShade",
            subtitle="Also removes RenoDX, Luma and shader packs, which depend on it",
        )
        self.remove_row.add_suffix(button("Remove", lambda: self.page.confirm_remove("reshade"), destructive=True))
        self.add_row(self.remove_row)
        self._templates: list[Path] = []

    # -- Selection state --------------------------------------------------------
    def selected_proxy(self) -> str:
        index = self.api_row.get_selected()
        return self.choices[index][1] if index < len(self.choices) else self.choices[0][1]

    def select_proxy(self, proxy: str) -> None:
        index = next((i for i, (_label, value) in enumerate(self.choices) if value == proxy), 0)
        self._loading = True
        try:
            self.api_row.set_selected(index)
        finally:
            self._loading = False

    def selected_channel(self) -> str:
        return "nightly" if self.channel_row.get_selected() == 1 else "stable"

    def load_game(self, game: Game) -> None:
        install = self.page.services.store.get(game.id)
        self._loading = True
        try:
            self.channel_row.set_selected(1 if install and install.reshade_channel == "nightly" else 0)
        finally:
            self._loading = False

    def load_executables(self, game: Game) -> None:
        labels = executable_labels(game.executables) or ["No Windows executable found"]
        self._loading = True
        try:
            self.exe_row.set_model(Gtk.StringList.new(labels))
            if game.executable in game.executables:
                self.exe_row.set_selected(game.executables.index(game.executable))
            else:
                self.exe_row.set_selected(0)
        finally:
            self._loading = False

    def _exe_changed(self, *_: object) -> None:
        game = self.page.game
        if self._loading or not game or not game.executables:
            return
        index = self.exe_row.get_selected()
        if index < len(game.executables):
            self.page.executable_changed(game.executables[index])

    def _open_exe_folder(self) -> None:
        game = self.page.game
        if game and game.executable:
            open_folder(game.executable.parent)

    def _api_changed(self, *_: object) -> None:
        if not self._loading and self.page.game:
            self.page.api_changed()

    # -- Rendering ------------------------------------------------------------------
    def refresh(self) -> None:
        page = self.page
        game = page.game
        if not game:
            return
        install = page.install
        installed = bool(install and install.reshade_version)
        installed_proxy = page.installed_proxy()
        new_target = None
        if installed and installed_proxy and self.selected_proxy() != installed_proxy:
            new_target = {"vulkan-1.dll": "Vulkan layer", "reshade.asi": "ReShade.asi"}.get(
                self.selected_proxy(), self.selected_proxy())
        view = reshade_view(
            game, install, page.health, self.selected_channel(), page.state.latest_reshade,
            page.state.latest_nightly, page.target_label(), new_target,
        )
        view = page.gate(view)
        self.set_subtitle(view.subtitle)
        self.notes_row.show_notes(rule_notes(page.rules, "reshade"))
        self.badge.show_view(view)
        set_action_button(self.action, view, self.page.emphasize_installs and not page.install_blocked)
        self.action.set_sensitive(view.action_enabled and not page.busy and not page.install_blocked)
        # ReShade stays in its original folder, so the executable is fixed
        # while it is installed; the API target can be switched by reinstalling.
        self.api_row.set_sensitive(game.is_ready)
        choosable = not installed and len(game.executables) > 1
        self.exe_row.set_visible(choosable)
        self.exe_info.set_visible(not choosable)
        self.exe_row.set_subtitle(page.exe_hint or "ReShade goes in the same folder as this file")
        self.exe_folder.set_visible(bool(game.executable))
        if not game.executable:
            self.exe_info.set_subtitle("No Windows executable found in the game folder")
        else:
            if installed and len(game.executables) > 1:
                reason = "ReShade is installed beside it. To use another executable, remove ReShade first"
            elif installed:
                reason = "ReShade is installed beside it"
            else:
                reason = page.exe_hint or "The only Windows executable in the game folder"
            self.exe_info.set_subtitle(f"{executable_path(game)}\n{reason}")
        needs_loader = self.selected_proxy() == asi_loader.RESHADE_ASI and not (install and install.asi_dll)
        if needs_loader:
            self.api_row.set_subtitle("Needs the ASI Loader: install it under Other Tools first")
            self.action.set_sensitive(False)
        elif self.selected_proxy() == asi_loader.RESHADE_ASI:
            self.api_row.set_subtitle("ReShade hooks the game's API itself and leaves dxgi.dll and the other "
                                      "DLL names free for other mods")
        else:
            self.api_row.set_subtitle(page.api_hint or "Choose the API the game renders with")
        if game.executable:
            try:
                self.exe_row.set_tooltip_text(str(game.executable.relative_to(game.install_dir)))
            except ValueError:
                self.exe_row.set_tooltip_text(str(game.executable))
        self.remove_row.set_visible(installed)
        self.template_row.set_visible(installed)
        self._refresh_templates()

    def _refresh_templates(self, selected: Path | None = None) -> None:
        page = self.page
        templates = page.services.templates.templates()
        names = [path.stem for path in templates]
        if names != [path.stem for path in self._templates]:
            self.template_dropdown.set_model(Gtk.StringList.new(names or ["No templates"]))
        self._templates = templates
        if selected and selected in templates:
            self.template_dropdown.set_selected(templates.index(selected))
        install = page.install
        ready = bool(page.game and page.game.is_ready and install and install.reshade_version and not page.busy)
        self.apply_template_button.set_sensitive(ready and bool(templates))
        self.template_dropdown.set_sensitive(bool(templates))
        has_backup = bool(install and install.reshade_template_backup)
        self.restore_template_button.set_visible(has_backup)
        self.restore_template_button.set_sensitive(ready)
        if install and install.reshade_template:
            self.template_row.set_subtitle(f"Applied: {install.reshade_template}")

    # -- Actions ---------------------------------------------------------------------
    def _act(self) -> None:
        self.page.confirm_install("reshade")

    def import_template(self) -> None:
        open_file(self.page.window, "Import a ReShade INI template", "INI files", ("*.ini", "*.INI"),
                  self.page.window.import_template)

    def apply_template(self) -> None:
        page = self.page
        index = self.template_dropdown.get_selected()
        if not page.game or index >= len(self._templates):
            return
        try:
            page.services.installer.apply_reshade_template(page.game.id, self._templates[index])
        except Exception as error:  # noqa: BLE001
            page.window.error(str(error))
            return
        page.after_change()
        page.window.toast(f"Applied {self._templates[index].stem}")

    def restore_template(self) -> None:
        page = self.page
        if not page.game:
            return
        try:
            page.services.installer.restore_reshade_template(page.game.id)
        except Exception as error:  # noqa: BLE001
            page.window.error(str(error))
            return
        page.after_change()
        page.window.toast("Restored ReShade.ini from before the template")


def executable_path(game: Game) -> str:
    """The executable relative to the game folder ("bin/x64/Game.exe"), or its full path."""
    try:
        return str(game.executable.relative_to(game.install_dir))
    except (ValueError, AttributeError):
        return str(game.executable)
