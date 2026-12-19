from __future__ import annotations

from typing import TYPE_CHECKING

from gi.repository import Adw, Gtk

from ...safe_launch import launch_uri
from ...status import HDR_VARIABLES, launch_view
from ..widgets import Badge, button, set_action_button

if TYPE_CHECKING:
    from ..game_page import GamePage


class LaunchGroup(Adw.PreferencesGroup):
    def __init__(self, page: "GamePage"):
        super().__init__(title="Launch")
        self.page = page
        self._loading = False

        self.options_row = Adw.ActionRow(use_markup=False, title="Launch options", subtitle_lines=3)
        self.badge = Badge()
        self.options_row.add_suffix(self.badge)
        self.undo_button = button("", page.remove_launch_options, icon="edit-undo-symbolic", flat=True,
                                  tooltip="Restore the launch options from before ShaderDeck changed them")
        self.options_row.add_suffix(self.undo_button)
        self.action = button("Configure", page.apply_launch_options, suggested=True)
        self.options_row.add_suffix(self.action)
        self.add(self.options_row)

        self.hdr_row = Adw.SwitchRow(use_markup=False, 
            title="HDR output",
            subtitle="Runs the game on Wayland with HDR, which RenoDX and Luma need for HDR output",
            active=True,
        )
        self.hdr_row.set_tooltip_text(f"Sets {HDR_VARIABLES}")
        self.hdr_row.connect("notify::active", lambda *_: None if self._loading else page.refresh())
        self.add(self.hdr_row)

        self.current_row = Adw.ActionRow(use_markup=False, title="Exact options", subtitle_selectable=True, subtitle_lines=4)
        self.current_row.add_css_class("property")
        self.add(self.current_row)

        self.safe_row = Adw.ActionRow(use_markup=False, 
            title="Launch without mods",
            subtitle="Temporarily disables ShaderDeck's files, starts the game and restores them when it exits",
        )
        self.safe_button = button("Launch", self.confirm_safe_launch)
        self.safe_row.add_suffix(self.safe_button)
        self.add(self.safe_row)
        self._record_game: str | None = None

    def hdr_enabled(self) -> bool:
        return self.hdr_row.get_active()

    def refresh(self) -> None:
        page = self.page
        game = page.game
        if not game:
            return
        launchers = page.services.launchers
        status = launchers.status(game)
        name = launchers.display_name(game)
        # Follow the HDR choice stored with the applied options when switching games.
        if self._record_game != game.id:
            self._record_game = game.id
            self._loading = True
            self.hdr_row.set_active(bool(getattr(status.record, "hdr", True)) if status.record else True)
            self._loading = False
        proxy, arguments = page.desired_launch()
        view = launch_view(game, status, name, proxy, arguments, self.hdr_enabled())
        self.options_row.set_title(f"{name} launch options" if launchers.backend(game) else "Launch options")
        self.options_row.set_subtitle(view.subtitle)
        self.options_row.set_subtitle_selectable(view.badge == "Manual")
        self.badge.show_view(view)
        set_action_button(self.action, view, self.page.emphasize_installs)
        self.action.set_sensitive(view.action_enabled and not page.busy and not page.safe_active)
        self.undo_button.set_visible(view.removable)
        self.undo_button.set_sensitive(not page.safe_active)
        supported = bool(launchers.backend(game)) and not (game.native_linux and not game.executable)
        self.hdr_row.set_visible(supported)
        self.current_row.set_visible(supported and bool(status.current))
        self.current_row.set_subtitle(status.current or "")
        self.safe_row.set_visible(bool(launch_uri(game)) and bool(page.install and page.install.files))
        self.safe_button.set_sensitive(self.safe_launch_ready())
        if page.health and not page.health.healthy and page.health.managed_files:
            self.safe_row.set_subtitle("Repair the installed files before launching without mods")
        else:
            self.safe_row.set_subtitle(
                "Temporarily disables ShaderDeck's files, starts the game and restores them when it exits"
            )

    def safe_launch_ready(self) -> bool:
        page = self.page
        game = page.game
        install = page.install
        return bool(
            game and game.is_ready and launch_uri(game) and install and install.files
            and not page.safe_active and not page.busy
            and not (page.health and not page.health.healthy)
        )

    def confirm_safe_launch(self) -> None:
        if self.safe_launch_ready() and self.page.game:
            self.page.window.confirm_safe_launch(self.page.game)
