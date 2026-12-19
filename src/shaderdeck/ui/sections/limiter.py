from __future__ import annotations

from typing import TYPE_CHECKING

from gi.repository import Adw, Gtk

from ...limiters import limiter_choices
from ...status import LIMITER_NOTE, limiter_choice_action, limiter_view
from ..widgets import Badge, button, open_uri, set_action_button

if TYPE_CHECKING:
    from ...limiters import Limiter
    from ..game_page import GamePage


class LimiterChoiceRow(Adw.ActionRow):
    """One limiter: what it is, a link to its project, and Install / Switch."""

    def __init__(self, page: "GamePage", limiter_id: str):
        super().__init__(use_markup=False, subtitle_lines=0)
        self.page = page
        self.limiter_id = limiter_id
        self.link = button("", self._open_page, icon="adw-external-link-symbolic", flat=True,
                           tooltip="Open the project page")
        self.add_suffix(self.link)
        self.action = button("Install", self._install)
        self.add_suffix(self.action)
        self.check = Gtk.Image.new_from_icon_name("object-select-symbolic")
        self.check.set_tooltip_text("Installed")
        self.add_suffix(self.check)

    def _limiter(self) -> "Limiter":
        return self.page.limiter(self.limiter_id)

    def _open_page(self) -> None:
        open_uri(self._limiter().page_url)

    def _install(self) -> None:
        self.page.confirm_install(f"limiter:{self.limiter_id}")

    def refresh(self) -> None:
        page, game = self.page, self.page.game
        if not game:
            return
        limiter = self._limiter()
        self.set_title(limiter.name)
        self.set_subtitle(limiter.summary)
        label, enabled = limiter_choice_action(page.install, self.limiter_id, game.is_ready)
        installed = label == "Installed"
        self.check.set_visible(installed)
        self.action.set_visible(not installed and not page.install_blocked)
        self.action.set_label(label)
        self.action.set_sensitive(enabled and not page.busy and not page.install_blocked)


class LimiterRow(Adw.ExpanderRow):
    def __init__(self, page: "GamePage"):
        super().__init__(use_markup=False, title="Frame limiter", subtitle_lines=2)
        self.page = page
        self.badge = Badge()
        self.action = button("Update", self._act, suggested=True)
        # ExpanderRow packs suffixes from the end, so this shows badge, then button.
        self.add_suffix(self.action)
        self.add_suffix(self.badge)

        self.note_row = Adw.ActionRow(use_markup=False, subtitle_lines=0)
        self.note_row.set_subtitle(LIMITER_NOTE)
        self.note_row.add_prefix(Gtk.Image.new_from_icon_name("dialog-information-symbolic"))
        self.add_row(self.note_row)

        self.choices = [LimiterChoiceRow(page, limiter.id) for limiter in limiter_choices(True)]
        for row in self.choices:
            self.add_row(row)

        self.remove_row = Adw.ActionRow(use_markup=False, subtitle_lines=0)
        self.remove_row.set_title("Remove frame limiter")
        self.remove_row.set_subtitle("ReShade and other mods stay installed")
        self.remove_row.add_suffix(button("Remove", lambda: page.confirm_remove("limiter"), destructive=True))
        self.add_row(self.remove_row)

    def _act(self) -> None:
        install = self.page.install
        if install and install.limiter_id:
            self.page.confirm_install(f"limiter:{install.limiter_id}")

    def refresh(self) -> None:
        page = self.page
        game = page.game
        if not game:
            return
        install = page.install
        url = page.limiter_url()
        latest = page.state.artifact_versions.get(url) if url else None
        view = limiter_view(game, install, page.health, url, latest)
        view = page.gate(view, offers_install=True)
        self.set_subtitle(view.subtitle)
        self.badge.show_view(view)
        set_action_button(self.action, view, page.emphasize_installs and not page.install_blocked)
        self.action.set_sensitive(view.action_enabled and not page.busy and not page.install_blocked)
        for row in self.choices:
            row.refresh()
        self.remove_row.set_visible(bool(install and install.limiter_id))
