from __future__ import annotations

from typing import TYPE_CHECKING

from gi.repository import Adw, Gtk

from ... import reframework
from ...status import reframework_view
from ..widgets import Badge, button, open_uri, set_action_button

if TYPE_CHECKING:
    from ..game_page import GamePage


class ReFrameworkRow(Adw.ExpanderRow):
    """Shown for RE Engine games, and wherever REFramework is installed."""

    def __init__(self, page: "GamePage"):
        super().__init__(use_markup=False, title="REFramework", subtitle_lines=3)
        self.page = page
        self.badge = Badge()
        self.action = button("Install", lambda: page.confirm_install("reframework"), suggested=True)
        # ExpanderRow packs suffixes from the end, so this shows badge, then button.
        self.add_suffix(self.action)
        self.add_suffix(self.badge)

        about = Adw.ActionRow(use_markup=False, activatable=True, subtitle_lines=0)
        about.set_title("About REFramework")
        about.set_subtitle(reframework.SUMMARY + " ShaderDeck installs the nightly build as dinput8.dll.")
        about.add_suffix(Gtk.Image.new_from_icon_name("adw-external-link-symbolic"))
        about.connect("activated", lambda *_: open_uri(reframework.PAGE_URL))
        self.add_row(about)

        self.remove_row = Adw.ActionRow(use_markup=False, subtitle_lines=0)
        self.remove_row.set_title("Remove REFramework")
        self.remove_row.set_subtitle("ReShade and other mods stay installed")
        self.remove_row.add_suffix(button("Remove", lambda: page.confirm_remove("reframework"), destructive=True))
        self.add_row(self.remove_row)

    def refresh(self) -> None:
        page = self.page
        game = page.game
        if not game:
            return
        install = page.install
        installed = bool(install and install.reframework_name)
        self.set_visible(installed or game.engine == reframework.ENGINE)
        if not self.get_visible():
            return
        latest = page.state.artifact_versions.get(reframework.URL)
        view = reframework_view(game, install, page.health, latest)
        view = page.gate(view)
        self.set_subtitle(view.subtitle)
        self.badge.show_view(view)
        set_action_button(self.action, view, page.emphasize_installs and not page.install_blocked)
        self.action.set_sensitive(view.action_enabled and not page.busy and not page.install_blocked)
        self.remove_row.set_visible(installed)
