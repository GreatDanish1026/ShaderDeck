from __future__ import annotations

from typing import TYPE_CHECKING

from gi.repository import Adw, Gtk

from ... import neural, upscalers
from ...safe_launch import can_launch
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

        # GE-Proton upscaler upgrades, one switch per GPU vendor in this computer (upscalers.py).
        self.upgrade_rows: dict[str, Adw.SwitchRow] = {}
        for upgrade in upscalers.UPGRADES:
            row = Adw.SwitchRow(use_markup=False, active=False, visible=False)
            row.set_title(upgrade.title)
            row.set_subtitle(upgrade.subtitle)
            row.set_tooltip_text(f"Sets {upgrade.variable}=1")
            row.connect("notify::active", lambda *_: None if self._loading else page.refresh())
            self.upgrade_rows[upgrade.id] = row
            self.add(row)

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

    def extra_env(self) -> dict[str, str]:
        """Variables from the upgrade switches that are on (and shown), plus NVAPI for neural rendering."""
        env = upscalers.env_for({key for key, row in self.upgrade_rows.items()
                                 if row.get_visible() and row.get_active()})
        install = self.page.install
        if install and install.neural_name:
            env.update(neural.ENV)
        return env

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
            applied = dict(getattr(status.record, "env", None) or {}) if status.record else {}
            for upgrade in upscalers.UPGRADES:
                self.upgrade_rows[upgrade.id].set_active(upgrade.variable in applied)
            self._loading = False
        supported = bool(launchers.backend(game)) and not (game.native_linux and not game.executable)
        applied = dict(getattr(status.record, "env", None) or {}) if status.record else {}
        offered = {upgrade.id for upgrade in upscalers.available(page.state.gpu_vendors, applied)}
        for key, row in self.upgrade_rows.items():
            row.set_visible(supported and key in offered)  # before extra_env(), which reads visibility
        proxy, arguments = page.desired_launch()
        view = launch_view(game, status, name, proxy, arguments, self.hdr_enabled(), self.extra_env())
        self.options_row.set_title(f"{name} launch options" if launchers.backend(game) else "Launch options")
        self.options_row.set_subtitle(view.subtitle)
        self.options_row.set_subtitle_selectable(view.badge == "Manual")
        self.badge.show_view(view)
        # Nothing to load in a game where RHI blocks every mod: don't push the button.
        set_action_button(self.action, view, self.page.emphasize_installs and not self.page.install_blocked)
        self.action.set_sensitive(view.action_enabled and not page.busy and not page.safe_active)
        self.undo_button.set_visible(view.removable)
        self.undo_button.set_sensitive(not page.safe_active)
        self.hdr_row.set_visible(supported)
        self.current_row.set_visible(supported and bool(status.current))
        self.current_row.set_subtitle(status.current or "")
        self.safe_row.set_visible(can_launch(game) and bool(page.install and page.install.files))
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
            game and game.is_ready and can_launch(game) and install and install.files
            and not page.safe_active and not page.busy
            and not (page.health and not page.health.healthy)
        )

    def confirm_safe_launch(self) -> None:
        if self.safe_launch_ready() and self.page.game:
            self.page.window.confirm_safe_launch(self.page.game)
