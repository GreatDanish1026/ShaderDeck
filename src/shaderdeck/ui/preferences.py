"""Preferences: currently the optional GitHub token that raises the API rate limit."""
from __future__ import annotations

import os
from typing import TYPE_CHECKING

from gi.repository import Adw, Gtk

from .. import net
from .widgets import button, open_uri, run_in_background

if TYPE_CHECKING:
    from .window import ShaderDeckWindow

# Fine-grained tokens default to read-only access to public repositories: exactly what's needed.
NEW_TOKEN_URL = "https://github.com/settings/personal-access-tokens/new"


class PreferencesDialog(Adw.PreferencesDialog):
    def __init__(self, window: "ShaderDeckWindow"):
        super().__init__(title="Preferences", search_enabled=False)
        self.window = window
        self.settings = window.services.settings
        self._check = 0

        page = Adw.PreferencesPage(title="General", icon_name="preferences-system-symbolic")
        group = Adw.PreferencesGroup(
            title="GitHub Access",
            description=(
                "ShaderDeck asks GitHub about ReShade, RenoDX and shader pack releases. Without a token GitHub "
                "allows 60 requests an hour, which checking many games can use up; update badges then stop "
                "appearing until the hour resets. A token raises the limit to 5,000. It needs no permissions."
            ),
        )
        self.token_row = Adw.PasswordEntryRow(use_markup=False, show_apply_button=True)
        self.token_row.set_title("Personal access token")
        self.token_row.connect("apply", lambda *_: self._apply())
        group.add(self.token_row)

        self.status_row = Adw.ActionRow(use_markup=False, subtitle_lines=0)
        self.status_row.set_title("Status")
        self.spinner = Adw.Spinner(visible=False)
        self.status_row.add_suffix(self.spinner)
        self.remove_button = button("Remove Token", self._remove, destructive=True)
        self.status_row.add_suffix(self.remove_button)
        group.add(self.status_row)

        create = Adw.ActionRow(use_markup=False, activatable=True)
        create.set_title("Create a token on GitHub")
        create.set_subtitle("Choose a fine-grained token with “Public repositories” access and no permissions")
        create.add_suffix(Gtk.Image.new_from_icon_name("adw-external-link-symbolic"))
        create.connect("activated", lambda *_: open_uri(NEW_TOKEN_URL))
        group.add(create)

        page.add(group)
        self.add(page)
        self._show_saved()

    # -- State -----------------------------------------------------------------
    def _show_saved(self) -> None:
        saved = self.settings.github_token
        self.remove_button.set_visible(bool(saved))
        if saved:
            self._verify(saved, save=False)
        elif os.environ.get("SHADERDECK_GITHUB_TOKEN"):
            self._status("Using the token from SHADERDECK_GITHUB_TOKEN")
        else:
            self._status("No token · 60 requests an hour")

    def _status(self, text: str, busy: bool = False) -> None:
        self.status_row.set_subtitle(text)
        self.spinner.set_visible(busy)

    # -- Actions ---------------------------------------------------------------
    def _apply(self) -> None:
        token = self.token_row.get_text().strip()
        if token:
            self._verify(token, save=True)

    def _remove(self) -> None:
        self._check += 1
        self.settings.github_token = None
        net.set_token(None)
        self.token_row.set_text("")
        self.remove_button.set_visible(False)
        self._show_saved()
        self.window.toast("GitHub token removed")

    def _verify(self, token: str, save: bool) -> None:
        self._check += 1
        check = self._check
        self._status("Checking with GitHub…", busy=True)

        def done(value: object) -> None:
            if check != self._check:
                return
            remaining, limit = value  # type: ignore[misc]
            if save:
                self._save(token)
            self._status(f"Working · {remaining:,} of {limit:,} requests left this hour")

        def failed(error: BaseException) -> None:
            if check != self._check:
                return
            if isinstance(error, net.TokenRejected):
                # Never save a token GitHub refuses: every request would fail with it.
                self._status("GitHub rejected this token. Check that it was copied completely and hasn't expired."
                             + ("" if save else " ShaderDeck is using it anyway; remove or replace it."))
            elif save:
                self._save(token)
                self._status("Saved, but GitHub couldn't be reached to check it")
            else:
                self._status("Saved · GitHub couldn't be reached to check it")

        run_in_background(lambda: net.github_rate_limit(token), done, failed)

    def _save(self, token: str) -> None:
        self.settings.github_token = token
        net.set_token(token)
        self.token_row.set_text("")
        self.remove_button.set_visible(True)
        self.window.toast("GitHub token saved")
