from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING

from gi.repository import Adw, GLib, Gtk

from ... import hdr, nexus, progress
from ...downloads import downloads_dir, find_new_download, source_label
from ...status import luma_view, renodx_view, rule_notes
from ..widgets import Badge, NotesRow, button, confirm, open_file, open_uri, run_in_background, set_action_button

if TYPE_CHECKING:
    from ..game_page import GamePage

ADDON_PATTERNS = ("*.addon", "*.addon32", "*.addon64", "*.zip")
WATCH_SECONDS = 20 * 60


class RenoDXRow(Adw.ExpanderRow):
    def __init__(self, page: "GamePage"):
        super().__init__(use_markup=False, title="RenoDX", subtitle_lines=3)
        self.page = page
        self.badge = Badge()
        self.action = button("Install", self.install, suggested=True)
        # ExpanderRow packs suffixes from the end, so this shows badge, then button.
        self.add_suffix(self.action)
        self.add_suffix(self.badge)

        self.notes_row = NotesRow()
        self.add_row(self.notes_row)

        self.source_row = Adw.ActionRow(use_markup=False, title="Mod page", activatable=True)
        self.source_row.add_suffix(Gtk.Image.new_from_icon_name("adw-external-link-symbolic"))
        self.source_row.connect("activated", lambda *_: self._open_source())
        self.add_row(self.source_row)

        # What the install writes to ReShade.ini [renodx] and Engine.ini for this game.
        self.settings_row = Adw.ActionRow(use_markup=False, subtitle_lines=0)
        self.settings_row.set_title("Game settings")
        self.reset_button = button("Reset", self.confirm_reset,
                                   tooltip="Set these back to what this game needs, replacing older or edited values")
        self.settings_row.add_suffix(self.reset_button)
        self.add_row(self.settings_row)

        # Shown while waiting for a browser download from Nexus or Discord.
        self.watch_row = Adw.ActionRow(use_markup=False, title="Waiting for the download")
        self.watch_spinner = Adw.Spinner()
        self.watch_row.add_prefix(self.watch_spinner)
        self.watch_row.add_suffix(button("Stop", self.stop_watching, flat=True))
        self.add_row(self.watch_row)

        self.file_row = Adw.ActionRow(use_markup=False, 
            title="Install from a file", subtitle="Use an .addon64, .addon32 or ZIP you already downloaded",
        )
        self.file_button = button("Choose File…", self.choose_file)
        self.file_row.add_suffix(self.file_button)
        self.add_row(self.file_row)

        self.nits_row = PeakNitsRow(page, "RenoDX")
        self.add_row(self.nits_row.row)

        self.remove_row = Adw.ActionRow(use_markup=False, title="Remove RenoDX", subtitle="ReShade and other mods stay installed")
        self.remove_row.add_suffix(button("Remove", lambda: page.confirm_remove("renodx"), destructive=True))
        self.add_row(self.remove_row)

        self._watch_source: int | None = None
        self._watch_since = 0.0
        self._watch_game: str | None = None
        self._ignored: set[Path] = set()
        self.watch_row.set_visible(False)

    def refresh(self) -> None:
        page = self.page
        game = page.game
        if not game:
            return
        if self._watch_game and self._watch_game != game.id:
            self.stop_watching()
        mod = page.renodx.mod
        install = page.install
        latest = page.state.artifact_versions.get(mod.url) if mod and mod.url else None
        on_nexus = self._nexus_target() is not None
        direct = on_nexus and page.services.nexus.premium
        view = renodx_view(game, install, page.health, page.renodx, latest, page.state.renodx_loaded, direct)
        view = page.gate(view)
        self.set_subtitle(view.subtitle)
        self.badge.show_view(view)
        set_action_button(self.action, view, self.page.emphasize_installs and not page.install_blocked)
        self.action.set_sensitive(view.action_enabled and not page.busy and not page.install_blocked)
        self.file_button.set_sensitive(not page.busy and not page.install_blocked)
        notes = rule_notes(page.rules, "renodx")
        self.notes_row.show_notes(notes)
        self.set_enable_expansion(bool(mod or (install and install.renodx_name) or notes))
        summary = page.renodx_settings
        self.settings_row.set_visible(bool(summary and mod))
        if summary:
            applied = bool(install and install.renodx_name)
            self.settings_row.set_subtitle(summary + ("" if applied else "\nApplied when RenoDX is installed"))
            self.reset_button.set_visible(applied)
            self.reset_button.set_sensitive(game.is_ready and not page.busy)
        manual = bool(mod and not mod.url and mod.source_url)
        if mod and mod.source_url:
            label = source_label(mod.source_url)
            self.source_row.set_visible(True)
            self.source_row.set_title(f"Open on {label}" if label != "the source page" else "Open mod page")
            if direct:
                text = "Install downloads it with your Nexus Premium account. Open the page to read about the mod"
            elif on_nexus and nexus.handler_enabled():
                text = "Click Mod Manager Download there; ShaderDeck downloads and installs it"
            elif manual:
                text = "Download it there while signed in; ShaderDeck picks it up from your Downloads folder"
            else:
                text = mod.source_url
            self.source_row.set_subtitle(text)
        else:
            self.source_row.set_visible(False)
        self.watch_row.set_visible(self._watch_source is not None)
        self.file_row.set_visible(bool(mod) and game.is_ready)
        has_install = bool(install and install.renodx_name)
        self.nits_row.refresh(has_install)
        self.remove_row.set_visible(has_install)

    # -- Actions ---------------------------------------------------------------
    def confirm_reset(self) -> None:
        page = self.page
        game, mod = page.game, page.renodx.mod
        if not game or not mod:
            return
        confirm(
            page.window, "Reset RenoDX's game settings?",
            "RenoDX's settings for this game in ReShade.ini (and Engine.ini for Unreal games) go back to what "
            "the game needs now, replacing older or edited values. Peak brightness and your other ReShade "
            "settings stay.",
            "Reset", self.reset,
        )

    def reset(self) -> None:
        page = self.page
        game, mod = page.game, page.renodx.mod
        if not game or not mod:
            return
        try:
            page.services.installer.reset_renodx_settings(game, mod)
        except Exception as error:  # noqa: BLE001
            page.window.error(str(error))
            return
        page.after_change()
        page.window.toast("RenoDX settings reset")

    def install(self) -> None:
        mod = self.page.renodx.mod
        if not mod:
            return
        if mod.url:
            self.page.confirm_install("renodx")
        elif self._nexus_target() and self.page.services.nexus.premium:
            self._install_from_nexus()
        else:
            self._open_source()

    def _nexus_target(self) -> tuple[str, int] | None:
        """(game domain, mod id) when the add-on is only on Nexus Mods."""
        mod = self.page.renodx.mod
        if not mod or mod.url:
            return None
        return nexus.parse_mod_url(mod.source_url)

    def _install_from_nexus(self) -> None:
        page = self.page
        target = self._nexus_target()
        if not target or page.busy:
            return
        page.set_busy(True, "Downloading from Nexus Mods…")
        reporter = page.window.progress_reporter()
        service = page.services.nexus

        def work() -> object:
            with progress.reporting(reporter):
                return service.download_main(*target)

        def done(value: object) -> None:
            page.set_busy(False)
            path, _file = value  # type: ignore[misc]
            page.confirm_install("renodx", path)

        def failed(error: BaseException) -> None:
            page.set_busy(False)
            confirm(page.window, "Couldn't download from Nexus Mods", str(error),
                    "Open Nexus Page", self._open_source)

        run_in_background(work, done, failed)

    def _open_source(self) -> None:
        mod = self.page.renodx.mod
        if not mod or not mod.source_url:
            return
        target = self._nexus_target()
        service = self.page.services.nexus
        if target and service.client():
            # Open the Files tab with the main file selected: one click less, and with the nxm handler on,
            # its Mod Manager Download button sends the file straight to ShaderDeck.
            handler = nexus.handler_enabled()

            def opened(value: object) -> None:
                file_id = value.file_id if isinstance(value, nexus.NexusFile) else None
                open_uri(nexus.files_page(*target, file_id, mod_manager=handler) if file_id else mod.source_url)

            run_in_background(lambda: service.main_file(*target), opened, lambda _error: open_uri(mod.source_url))
        else:
            open_uri(mod.source_url)
        if not mod.url:
            self.start_watching()

    def start_watching(self) -> None:
        self.stop_watching()
        game = self.page.game
        if not game:
            return
        self._watch_game = game.id
        self._watch_since = time.time() - 5
        folder = downloads_dir()
        how = ("Click Mod Manager Download, or download the add-on in your browser."
               if self._nexus_target() and nexus.handler_enabled() else "Download the add-on in your browser.")
        self.watch_row.set_subtitle(f"{how} ShaderDeck is watching {folder}.")
        self.watch_row.set_visible(True)
        self.set_expanded(True)
        self._watch_source = GLib.timeout_add_seconds(2, self._poll, folder)

    def watching_for(self, domain: str, mod_id: int) -> bool:
        return self._watch_source is not None and self._nexus_target() == (domain, mod_id)

    def stop_watching(self) -> None:
        if self._watch_source is not None:
            GLib.source_remove(self._watch_source)
        self._watch_source = None
        self._watch_game = None
        self.watch_row.set_visible(False)

    def _poll(self, folder: Path) -> bool:
        page = self.page
        mod = page.renodx.mod
        if not page.game or page.game.id != self._watch_game or not mod:
            self._watch_source = None
            self.stop_watching()
            return GLib.SOURCE_REMOVE
        if time.time() - self._watch_since > WATCH_SECONDS:
            self._watch_source = None
            self.stop_watching()
            return GLib.SOURCE_REMOVE
        match = find_new_download(folder, self._watch_since, mod.name, self._ignored)
        if not match:
            return GLib.SOURCE_CONTINUE
        # Wait until the browser has finished writing the file.
        size = match.path.stat().st_size
        if getattr(self, "_last_size", None) != (match.path, size):
            self._last_size = (match.path, size)
            return GLib.SOURCE_CONTINUE
        self._watch_source = None
        self.found_download(match.path)
        return GLib.SOURCE_REMOVE

    def found_download(self, path: Path) -> None:
        """Offer a finished download (from the watcher, or an nxm:// link for this mod) for installing."""
        page = self.page
        mod = page.renodx.mod
        self.stop_watching()
        self._ignored.add(path)
        if not mod:
            return
        confirm(
            page.window, f"Install {path.name}?",
            f"ShaderDeck found this new download and will install it as the {mod.name} add-on.",
            "Install", lambda: page.confirm_install("renodx", path),
            extra=("other", "Choose Another File…", self.choose_file),
        )

    def choose_file(self) -> None:
        open_file(
            self.page.window, "Choose the RenoDX add-on", "RenoDX add-ons", ADDON_PATTERNS,
            lambda path: self.page.confirm_install("renodx", path), downloads_dir(),
        )

class LumaRow(Adw.ExpanderRow):
    def __init__(self, page: "GamePage"):
        super().__init__(use_markup=False, title="Luma", subtitle_lines=3)
        self.page = page
        self.badge = Badge()
        self.action = button("Install", lambda: page.confirm_install("luma"), suggested=True)
        # ExpanderRow packs suffixes from the end, so this shows badge, then button.
        self.add_suffix(self.action)
        self.add_suffix(self.badge)
        self.notes_row = NotesRow()
        self.add_row(self.notes_row)
        self.source_row = Adw.ActionRow(use_markup=False, title="Open mod page", activatable=True)
        self.source_row.add_suffix(Gtk.Image.new_from_icon_name("adw-external-link-symbolic"))
        self.source_row.connect("activated", lambda *_: self._open_source())
        self.add_row(self.source_row)
        self.nits_row = PeakNitsRow(page, "Luma")
        self.add_row(self.nits_row.row)
        self.remove_row = Adw.ActionRow(use_markup=False, title="Remove Luma", subtitle="ReShade and other mods stay installed")
        self.remove_row.add_suffix(button("Remove", lambda: page.confirm_remove("luma"), destructive=True))
        self.add_row(self.remove_row)

    def _open_source(self) -> None:
        mod = self.page.luma.mod
        if mod and mod.source_url:
            open_uri(mod.source_url)

    def refresh(self) -> None:
        page = self.page
        game = page.game
        if not game:
            return
        mod = page.luma.mod
        install = page.install
        latest = page.state.artifact_versions.get(mod.url) if mod and mod.url else None
        view = luma_view(game, install, page.health, page.luma, latest, page.state.luma_loaded)
        view = page.gate(view)
        subtitle = view.subtitle
        if mod and getattr(mod, "notes", ""):
            subtitle += f"\n{mod.notes}"
        self.set_subtitle(subtitle)
        self.badge.show_view(view)
        set_action_button(self.action, view, self.page.emphasize_installs and not page.install_blocked)
        self.action.set_sensitive(view.action_enabled and not page.busy and not page.install_blocked)
        has_install = bool(install and install.luma_name)
        notes = rule_notes(page.rules, "luma")
        self.notes_row.show_notes(notes)
        self.set_enable_expansion(bool((mod and mod.source_url) or has_install or notes))
        self.source_row.set_visible(bool(mod and mod.source_url))
        if mod and mod.source_url:
            self.source_row.set_subtitle(mod.source_url)
        self.nits_row.refresh(has_install)
        self.remove_row.set_visible(has_install)


class PeakNitsRow:
    """Peak brightness for one game's RenoDX and Luma (both read the same value). Adw.SpinRow is final."""

    def __init__(self, page: "GamePage", mod: str):
        self.row = Adw.SpinRow(
            use_markup=False, digits=0, climb_rate=50,
            adjustment=Gtk.Adjustment(lower=hdr.MIN_NITS, upper=hdr.MAX_NITS, step_increment=50, page_increment=250),
        )
        self.page = page
        self.mod = mod
        self.row.set_title("Peak brightness (nits)")
        self.apply_button = button("Apply", self.apply)
        self.row.add_suffix(self.apply_button)

    def refresh(self, installed: bool) -> None:
        page, row = self.page, self.row
        row.set_visible(installed)
        install = page.install
        if not installed or not install or not page.game:
            return
        default = page.services.installer.default_peak_nits
        if install.peak_nits is not None:
            value, note = install.peak_nits, f"{self.mod} tone maps to this brightness"
        elif default is not None:
            value, note = default, "From Preferences"
        else:
            detected = page.window.display_peak()
            value = detected[0] if detected else hdr.DEFAULT_NITS
            note = (f"Not set, so {self.mod} uses its own default. {detected[1][0].upper()}{detected[1][1:]} "
                    f"reports {detected[0]} nits. Set it for every game in Preferences" if detected else
                    f"Not set, so {self.mod} uses its own default. Set it for every game in Preferences")
        if not row.has_focus():
            row.set_value(value)
        row.set_subtitle(note)
        self.apply_button.set_sensitive(page.game.is_ready and not page.busy)

    def apply(self) -> None:
        page = self.page
        if not page.game:
            return
        self.row.update()  # a typed value that wasn't confirmed with Enter yet
        value = int(self.row.get_value())
        try:
            page.services.installer.set_peak_nits(page.game.id, value)
        except Exception as error:  # noqa: BLE001
            page.window.error(str(error))
            return
        page.after_change()
        page.window.toast(f"Peak brightness set to {value} nits")
