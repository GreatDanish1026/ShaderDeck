"""Preferences: peak brightness for HDR mods, the optional GitHub token that raises the API rate limit, and the
Nexus Mods API key and link handler."""
from __future__ import annotations

import os
from typing import TYPE_CHECKING

from gi.repository import Adw, Gtk

from .. import __version__, app_updates, hdr, net, nexus
from .widgets import button, open_uri, run_in_background

if TYPE_CHECKING:
    from .window import ShaderDeckWindow

# Fine-grained tokens default to read-only access to public repositories: exactly what's needed.
NEW_TOKEN_URL = "https://github.com/settings/personal-access-tokens/new"


APP_UPDATE_TEXT = "Once a day, ShaderDeck looks for a newer version of itself and shows a banner. It never installs one itself."


class PreferencesDialog(Adw.PreferencesDialog):
    def __init__(self, window: "ShaderDeckWindow"):
        super().__init__(title="Preferences", search_enabled=False)
        self.window = window
        self.settings = window.services.settings
        self._check = 0

        page = Adw.PreferencesPage(title="General", icon_name="preferences-system-symbolic")
        page.add(self._hdr_group())
        updates = Adw.PreferencesGroup(title="Updates")
        auto = Adw.SwitchRow(use_markup=False, active=self.settings.auto_update)
        auto.set_title("Install updates automatically")
        auto.set_subtitle("When ShaderDeck starts, except in games that are running. Each game's Files section "
                          "can undo its last update.")
        auto.connect("notify::active", lambda row, _pspec: setattr(self.settings, "auto_update", row.get_active()))
        updates.add(auto)
        updates.add(self._app_update_row())
        page.add(updates)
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
        page.add(self._nexus_group())
        self.add(page)
        self._show_saved()
        self._show_nexus()

    # -- HDR -------------------------------------------------------------------
    def _app_update_row(self) -> Adw.SwitchRow:
        row = Adw.SwitchRow(use_markup=False, active=self.settings.check_app_updates)
        row.set_title("Check for ShaderDeck updates")
        row.set_subtitle(f"{APP_UPDATE_TEXT} This is version {__version__}.")
        row.connect("notify::active", lambda switch, _pspec: setattr(self.settings, "check_app_updates",
                                                                     switch.get_active()))
        check = button("Check Now", lambda: self._check_app_now(row, check), flat=True)
        check.set_valign(Gtk.Align.CENTER)
        check.set_sensitive(False)  # until we know this isn't a Flathub install (no check there)
        row.add_suffix(check)

        def kind_found(kind: object) -> None:
            check.set_sensitive(kind != app_updates.FLATHUB)
            if kind == app_updates.FLATHUB:
                # The software center updates Flathub installs; a second notice would only nag.
                row.set_sensitive(False)
                row.set_subtitle(f"Your software center keeps ShaderDeck up to date. This is version {__version__}.")

        run_in_background(app_updates.install_kind, kind_found, lambda _error: None)
        return row

    def _check_app_now(self, row: Adw.SwitchRow, check: Gtk.Button) -> None:
        check.set_sensitive(False)

        def finished(release: object) -> None:
            check.set_sensitive(True)
            if isinstance(release, BaseException):
                self.add_toast(Adw.Toast(title="Couldn't reach GitHub to check for updates", timeout=4))
            elif release:
                version = release.version  # type: ignore[attr-defined]
                skipped = " You chose to skip it." if version == self.settings.skipped_app_version else ""
                self.add_toast(Adw.Toast(title=f"ShaderDeck {version} is available.{skipped}", timeout=4))
            else:
                self.add_toast(Adw.Toast(title=f"ShaderDeck {__version__} is the newest version", timeout=4))

        self.window.check_app_update(force=True, then=finished)

    def _hdr_group(self) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(
            title="HDR",
            description="RenoDX and Luma tone map to your display's peak brightness. Set it once here and "
                        "ShaderDeck writes it into every game where you install them.",
        )
        saved = self.settings.peak_nits
        self.detected = self.window.display_peak()
        self.peak_switch = Adw.SwitchRow(use_markup=False, active=saved is not None)
        self.peak_switch.set_title("Set peak brightness in HDR mods")
        self.peak_switch.set_subtitle("When off, each mod uses its own default")
        group.add(self.peak_switch)

        self.peak_row = Adw.SpinRow(
            use_markup=False, digits=0, climb_rate=50,
            adjustment=Gtk.Adjustment(lower=hdr.MIN_NITS, upper=hdr.MAX_NITS, step_increment=50, page_increment=250),
        )
        self.peak_row.set_title("Peak brightness (nits)")
        self.peak_row.set_value(saved or (self.detected[0] if self.detected else hdr.DEFAULT_NITS))
        self.use_detected = button("Use", lambda: self.peak_row.set_value(self.detected[0]) if self.detected else None)
        self.peak_row.add_suffix(self.use_detected)
        group.add(self.peak_row)

        self.apply_row = Adw.ActionRow(use_markup=False)
        self.apply_row.set_title("Apply to installed games")
        self.apply_button = button("Apply", self._apply_peak_everywhere)
        self.apply_row.add_suffix(self.apply_button)
        group.add(self.apply_row)

        self.peak_switch.connect("notify::active", lambda *_: self._peak_changed())
        self.peak_row.connect("notify::value", lambda *_: self._peak_changed())
        self._peak_changed(save=False)
        return group

    def _peak_changed(self, save: bool = True) -> None:
        enabled = self.peak_switch.get_active()
        value = int(self.peak_row.get_value())
        if save:
            self.settings.peak_nits = value if enabled else None
            self.window.services.installer.default_peak_nits = self.settings.peak_nits
            self.window.page.refresh()
        self.peak_row.set_sensitive(enabled)
        detected = self.detected
        if detected:
            self.peak_row.set_subtitle(f"{detected[1][0].upper()}{detected[1][1:]} reports {detected[0]} nits")
        else:
            self.peak_row.set_subtitle("Your display doesn't report it. Check its specifications or HDR calibration")
        self.use_detected.set_visible(bool(detected and detected[0] != value))
        games = len(self.window.services.installer.peak_nits_games())
        self.apply_row.set_visible(enabled and games > 0)
        self.apply_row.set_subtitle(
            f"{games} game{'s have' if games != 1 else ' has'} RenoDX or Luma. New installs get it automatically."
        )

    def _apply_peak_everywhere(self) -> None:
        value = int(self.peak_row.get_value())
        installer = self.window.services.installer
        self.apply_button.set_sensitive(False)

        def done(result: object) -> None:
            count, failures = result  # type: ignore[misc]
            self.apply_button.set_sensitive(True)
            self.window.page.after_change()
            noun = "game" if count == 1 else "games"
            if failures:
                self.window.error(f"Peak brightness set in {count} {noun}, but not in:\n" + "\n".join(failures[:8]))
            else:
                self.add_toast(Adw.Toast(title=f"Peak brightness set to {value} nits in {count} {noun}", timeout=4))

        def failed(error: BaseException) -> None:
            self.apply_button.set_sensitive(True)
            self.window.error(str(error))

        run_in_background(lambda: installer.apply_peak_nits_everywhere(value), done, failed)

    # -- Nexus Mods --------------------------------------------------------------
    def _nexus_group(self) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(
            title="Nexus Mods",
            description=(
                "Some RenoDX add-ons are only on Nexus Mods. With your API key, ShaderDeck downloads them for you: "
                "directly with a Premium account, or through the site's Mod Manager Download button with a free one. "
                "The key is stored only on this computer and sent only to Nexus Mods."
            ),
        )
        self._nexus_check = 0
        self.nexus_row = Adw.PasswordEntryRow(use_markup=False, show_apply_button=True)
        self.nexus_row.set_title("Personal API key")
        self.nexus_row.connect("apply", lambda *_: self._nexus_apply())
        group.add(self.nexus_row)

        self.nexus_status = Adw.ActionRow(use_markup=False, subtitle_lines=0)
        self.nexus_status.set_title("Account")
        self.nexus_spinner = Adw.Spinner(visible=False)
        self.nexus_status.add_suffix(self.nexus_spinner)
        self.nexus_remove = button("Remove Key", self._nexus_remove, destructive=True)
        self.nexus_status.add_suffix(self.nexus_remove)
        group.add(self.nexus_status)

        get_key = Adw.ActionRow(use_markup=False, activatable=True)
        get_key.set_title("Get your API key on Nexus Mods")
        get_key.set_subtitle("Sign in, then copy the Personal API Key at the bottom of the page")
        get_key.add_suffix(Gtk.Image.new_from_icon_name("adw-external-link-symbolic"))
        get_key.connect("activated", lambda *_: open_uri(nexus.API_KEYS_PAGE))
        group.add(get_key)

        self.handler_row = Adw.SwitchRow(use_markup=False)
        self.handler_row.set_title("Open Mod Manager Download links")
        self.handler_row.set_active(nexus.handler_enabled())
        self.handler_row.connect("notify::active", lambda *_: self._handler_changed())
        group.add(self.handler_row)
        return group

    def _show_nexus(self, text: str | None = None, busy: bool = False) -> None:
        settings = self.settings
        key = settings.nexus_api_key
        account = settings.nexus_account
        if text is None:
            if not key:
                text = "No key · Nexus-only add-ons open in your browser"
            elif account and account[1]:
                text = f"{account[0]} · Premium: Nexus-only add-ons install directly"
            elif account:
                text = f"{account[0]} · Free account: use Mod Manager Download links"
            else:
                text = "Key saved"
        self.nexus_status.set_subtitle(text)
        self.nexus_spinner.set_visible(busy)
        self.nexus_remove.set_visible(bool(key))
        installed = nexus.installed_desktop_file(nexus.DESKTOP_ID) is not None
        self.handler_row.set_sensitive(installed or self.handler_row.get_active())
        if not installed:
            self.handler_row.set_subtitle("Available when ShaderDeck is installed, not when it runs from source")
        else:
            previous = settings.nexus_previous_handler
            restore = (f" Turning it off gives them back to {previous.removesuffix('.desktop')}." if previous
                       else "")
            self.handler_row.set_subtitle(
                "ShaderDeck downloads the file the site's Mod Manager Download button links to. Other mod "
                "managers stop receiving those links while this is on." + restore)

    def _nexus_apply(self) -> None:
        key = self.nexus_row.get_text().strip()
        if not key:
            return
        self._nexus_check += 1
        check = self._nexus_check
        self._show_nexus("Checking with Nexus Mods…", busy=True)
        service = self.window.services.nexus

        def done(value: object) -> None:
            if check != self._nexus_check:
                return
            user: nexus.NexusUser = value  # type: ignore[assignment]
            self.settings.nexus_api_key = key
            self.settings.nexus_account = (user.name, user.premium)
            self.nexus_row.set_text("")
            self._show_nexus()
            self.window.page.refresh()
            self.window.toast("Nexus Mods API key saved")

        def failed(error: BaseException) -> None:
            if check != self._nexus_check:
                return
            # A rejected key is never saved; an unreachable Nexus leaves the old state alone.
            self._show_nexus(str(error) if isinstance(error, nexus.KeyRejected)
                             else f"Couldn't check the key: {error}")

        run_in_background(lambda: service.check(key), done, failed)

    def _nexus_remove(self) -> None:
        self._nexus_check += 1
        self.settings.nexus_api_key = None
        self.nexus_row.set_text("")
        self._show_nexus()
        self.window.page.refresh()
        self.window.toast("Nexus Mods API key removed")

    def _handler_changed(self) -> None:
        wanted = self.handler_row.get_active()
        if wanted == nexus.handler_enabled():
            return
        path = nexus.mimeapps_path()
        try:
            if wanted:
                self.settings.nexus_previous_handler = nexus.default_handler(path) or ""
                nexus.set_default_handler(path, nexus.DESKTOP_ID)
            else:
                nexus.set_default_handler(path, self.settings.nexus_previous_handler or None)
                self.settings.nexus_previous_handler = None
        except OSError as error:
            self.window.error(f"Couldn't change the link handler: {error}")
        self._show_nexus()
        self.window.page.refresh()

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
