from __future__ import annotations

import threading
import traceback
import webbrowser
import json
import time
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from .api_detection import GraphicsApiDetection, detect_graphics_api
from .artwork import ArtworkService
from .backups import BackupService, BackupSummary
from .catalog import (
    CatalogService, generic_source, generic_ue_extended, generic_unity,
    match_luma, match_mod,
)
from .config import cache_dir, data_dir
from .discovery import (
    detect_engine, discover_games, executable_labels, find_windows_executables,
)
from .drop_imports import (
    GAME_EXECUTABLE, RENODX_PACKAGE, RESHADE_TEMPLATE, SHADERDECK_BACKUP,
    classify_dropped_file,
)
from .installer import (
    FileConflict, InstallError, InstallStore, Installer, is_newer_version,
    pe_architecture, remote_artifact_version,
)
from .ini_templates import TemplateLibrary
from .launchers.steam import SteamLaunchOptionManager
from .manifest import (
    GameManifest, ManifestService, bundled_manifest, match_manifest_luma,
    match_manifest_renodx, recommendation_for,
)
from .models import Game, InstallHealth, LumaMod, RenoDxMod
from .mod_browser import CatalogEntry, catalog_entries, filter_catalog
from .safe_launch import SafeLaunchError, SafeModeManager, game_process_running, launch_uri
from .reshade_channels import NightlyBuild, ReShadeChannelService
from .updates import (
    artifact_update_state, installed_reshade_target, resolve_luma, resolve_renodx,
)


CSS = b"""
.sidebar { background: alpha(@window_fg_color, .025); }
.game-title { font-size: 28px; font-weight: 800; }
.muted { color: alpha(@window_fg_color, .62); }
.eyebrow { font-size: 11px; font-weight: 800; letter-spacing: .08em; color: @accent_color; }
.hero { padding: 28px; border-radius: 18px; background: linear-gradient(135deg, alpha(@accent_color, .16), alpha(@accent_color, .035)); }
.card { padding: 20px; border-radius: 16px; background: alpha(@window_fg_color, .055); }
.card-title { font-size: 17px; font-weight: 750; }
.status-pill { padding: 4px 9px; border-radius: 99px; font-size: 11px; font-weight: 700; }
.status-ready { color: #57e389; background: alpha(#57e389, .13); }
.status-idle { color: alpha(@window_fg_color, .64); background: alpha(@window_fg_color, .08); }
.game-row { padding: 9px 10px; border-radius: 10px; }
.warning-card { padding: 14px; border-radius: 12px; color: #f9c440; background: alpha(#f9c440, .10); }
.drop-ready { box-shadow: inset 0 0 0 3px @accent_color; }
.update-dot { color: #57e389; font-size: 18px; }
"""

UPDATE_CACHE_SECONDS = 15 * 60
API_CHOICES = [
    ("DirectX 10/11/12 (dxgi)", "dxgi.dll"),
    ("DirectX 11 (d3d11)", "d3d11.dll"),
    ("DirectX 10 (d3d10)", "d3d10.dll"),
    ("DirectX 9 (d3d9)", "d3d9.dll"),
    ("OpenGL (opengl32)", "opengl32.dll"),
]


@dataclass(slots=True)
class PendingUpdate:
    game: Game
    component: str
    available: str
    mod: RenoDxMod | LumaMod | None = None


class ShaderDeckWindow(Adw.ApplicationWindow):
    def __init__(self, application: Adw.Application):
        super().__init__(application=application, title="ShaderDeck")
        self.set_default_size(1120, 720)
        self.set_size_request(760, 560)
        self.games: list[Game] = []
        self.mods: list[RenoDxMod] = []
        self.luma_mods: list[LumaMod] = []
        self.current: Game | None = None
        self.current_mod: RenoDxMod | None = None
        self.current_luma: LumaMod | None = None
        self.current_health: InstallHealth | None = None
        self._health_generation = 0
        self._update_all_busy = False
        self._games_with_updates: set[str] = set()
        self._game_update_dots: dict[str, Gtk.Label] = {}
        self.latest_reshade: str | None = None
        self.latest_nightly: NightlyBuild | None = None
        self._reshade_check_started = False
        self._nightly_check_started = False
        self._reshade_checked_at = 0.0
        self._artifact_versions: dict[str, str | None] = {}
        self._artifact_checks: set[str] = set()
        self._artifact_checked_at: dict[str, float] = {}
        self._catalog_loading = False
        self._luma_catalog_loading = False
        self._catalog_checked_at = 0.0
        self._luma_catalog_checked_at = 0.0
        self._exe_signal: int | None = None
        self._api_programmatic = False
        self._api_user_changed = False
        self._channel_programmatic = False
        self._api_detection_generation = 0
        self.mod_browser: Adw.Window | None = None
        self.store = InstallStore(data_dir() / "installs.json")
        self.installer = Installer(cache_dir(), self.store)
        self.backups = BackupService(self.store)
        self.catalog = CatalogService(cache_dir())
        self.manifest_service = ManifestService(cache_dir())
        self.game_manifest = bundled_manifest()
        self.artwork = ArtworkService(cache_dir())
        self.launch_options = SteamLaunchOptionManager(data_dir() / "launch-options.json")
        self.reshade_channels = ReShadeChannelService()
        self.template_library = TemplateLibrary(data_dir() / "reshade-templates")
        self.safe_mode = SafeModeManager(data_dir() / "safe-mode.json", self.store)
        self._safe_launch_stop = threading.Event()
        self._build()
        self.scan()
        self._ensure_catalogs()
        self._background(self.manifest_service.fetch, self._manifest_loaded, quiet=True)

    def _build(self) -> None:
        self.toasts = Adw.ToastOverlay()
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        title = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        logo = Gtk.Image.new_from_icon_name("applications-graphics-symbolic")
        logo.add_css_class("accent")
        name = Gtk.Label(label="ShaderDeck")
        name.add_css_class("heading")
        title.append(logo)
        title.append(name)
        header.set_title_widget(title)
        refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Scan game libraries")
        refresh.connect("clicked", lambda *_: self.scan())
        header.pack_end(refresh)
        self.update_all_button = Gtk.Button(label="Update All", sensitive=False)
        self.update_all_button.set_tooltip_text("Check every ShaderDeck-managed game for updates")
        self.update_all_button.connect("clicked", lambda *_: self._check_update_all())
        header.pack_end(self.update_all_button)
        browse = Gtk.Button(label="Browse Mods")
        browse.set_tooltip_text("Search all available RenoDX and Luma catalog entries")
        browse.connect("clicked", lambda *_: self._show_mod_browser())
        header.pack_end(browse)
        toolbar.add_top_bar(header)

        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, position=320, shrink_start_child=False)
        paned.set_wide_handle(True)
        paned.set_start_child(self._sidebar())
        paned.set_end_child(self._details())
        toolbar.set_content(paned)
        self.toasts.set_child(toolbar)
        self.set_content(self.toasts)
        drop_target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop_target.connect("enter", self._drag_enter)
        drop_target.connect("leave", self._drag_leave)
        drop_target.connect("drop", self._files_dropped)
        self.add_controller(drop_target)

    def _show_mod_browser(self) -> None:
        if self.mod_browser:
            self.mod_browser.present()
            return
        window = Adw.Window(title="Available Mods", transient_for=self, modal=True)
        window.set_default_size(720, 620)
        window.connect("close-request", self._mod_browser_closed)
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Gtk.Label(label="Available Mods", css_classes=["heading"]))
        toolbar.add_top_bar(header)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(18)
        content.set_margin_start(18)
        content.set_margin_end(18)
        filters = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.browser_search = Gtk.SearchEntry(placeholder_text="Search games, authors, or status", hexpand=True)
        self.browser_search.connect("search-changed", lambda *_: self._refresh_mod_browser())
        filters.append(self.browser_search)
        self.browser_kind = Gtk.DropDown.new_from_strings(["All", "RenoDX", "Luma"])
        self.browser_kind.connect("notify::selected", lambda *_: self._refresh_mod_browser())
        filters.append(self.browser_kind)
        content.append(filters)
        self.browser_count = Gtk.Label(xalign=0)
        self.browser_count.add_css_class("muted")
        content.append(self.browser_count)
        scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.browser_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.browser_list.add_css_class("boxed-list")
        scroll.set_child(self.browser_list)
        content.append(scroll)
        toolbar.set_content(content)
        window.set_content(toolbar)
        self.mod_browser = window
        self._refresh_mod_browser()
        self._ensure_catalogs()
        window.present()

    def _mod_browser_closed(self, *_: object) -> bool:
        self.mod_browser = None
        return False

    def _refresh_mod_browser(self) -> None:
        if not self.mod_browser:
            return
        while row := self.browser_list.get_row_at_index(0):
            self.browser_list.remove(row)
        kinds = ("All", "RenoDX", "Luma")
        selected = self.browser_kind.get_selected()
        kind = kinds[selected] if selected < len(kinds) else "All"
        entries = filter_catalog(
            catalog_entries(self.mods, self.luma_mods), self.browser_search.get_text(), kind,
        )
        total = len(self.mods) + len(self.luma_mods)
        self.browser_count.set_label(
            f"{len(entries)} of {total} available mods"
            if total else "Catalogs are still loading or unavailable"
        )
        if not entries:
            empty = Gtk.ListBoxRow(selectable=False, activatable=False)
            empty.set_child(Gtk.Label(
                label="No mods match this search.", margin_top=24, margin_bottom=24,
            ))
            self.browser_list.append(empty)
            return
        for entry in entries:
            self.browser_list.append(self._mod_browser_row(entry))

    def _mod_browser_row(self, entry: CatalogEntry) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow(selectable=False, activatable=False)
        outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        outer.set_margin_top(10)
        outer.set_margin_bottom(10)
        outer.set_margin_start(12)
        outer.set_margin_end(12)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True)
        title = Gtk.Label(label=entry.name, xalign=0, wrap=True)
        title.add_css_class("heading")
        text.append(title)
        quality = entry.status.replace("-", " ").title() if entry.status else "Unknown"
        creator = f"  ·  {entry.creator}" if entry.creator else ""
        detail = Gtk.Label(label=f"{entry.kind}  ·  {quality}{creator}", xalign=0, wrap=True)
        detail.add_css_class("muted")
        text.append(detail)
        if entry.notes:
            notes = Gtk.Label(label=entry.notes, xalign=0, wrap=True)
            notes.add_css_class("caption")
            notes.add_css_class("muted")
            text.append(notes)
        outer.append(text)
        if entry.source_url:
            source = Gtk.Button(label="Source", valign=Gtk.Align.CENTER)
            source.connect("clicked", lambda _button, url=entry.source_url: webbrowser.open(url))
            outer.append(source)
        if self._browser_entry_matches_current(entry):
            component_button = (
                self.install_renodx_button if entry.kind == "RenoDX" else self.install_luma_button
            )
            install = Gtk.Button(
                label=component_button.get_label() or "Install",
                valign=Gtk.Align.CENTER,
                sensitive=component_button.get_sensitive(),
            )
            install.add_css_class("suggested-action")
            install.connect("clicked", lambda _button, value=entry: self._install_browser_entry(value))
            outer.append(install)
        row.set_child(outer)
        return row

    def _browser_entry_matches_current(self, entry: CatalogEntry) -> bool:
        if not self.current or not self.current.is_ready or self.safe_mode.active():
            return False
        if entry.kind == "RenoDX":
            return bool(
                self.current_mod and self.current_mod.name == entry.name
                and (self.current_mod.url or self.current_mod.source_url)
            )
        return bool(
            self.current_luma and self.current_luma.name == entry.name and self.current_luma.url
        )

    def _install_browser_entry(self, entry: CatalogEntry) -> None:
        if not self._browser_entry_matches_current(entry):
            self._error("This catalog entry is not the current game's matched mod.")
            return
        if self.mod_browser:
            self.mod_browser.close()
        if entry.kind == "RenoDX":
            self._renodx_clicked()
        else:
            self._confirm_install("luma")

    def _drag_enter(self, *_: object) -> Gdk.DragAction:
        self.toasts.add_css_class("drop-ready")
        return Gdk.DragAction.COPY

    def _drag_leave(self, *_: object) -> None:
        self.toasts.remove_css_class("drop-ready")

    def _files_dropped(
        self, _target: Gtk.DropTarget, value: Gdk.FileList, _x: float, _y: float,
    ) -> bool:
        self.toasts.remove_css_class("drop-ready")
        files = list(value.get_files())
        if len(files) != 1:
            self._toast("Drop one supported file at a time")
            return False
        local = files[0].get_path()
        if not local:
            self._toast("Only local files can be imported")
            return False
        self._handle_dropped_file(Path(local))
        return True

    def _handle_dropped_file(self, path: Path) -> None:
        kind = classify_dropped_file(path)
        if kind == RESHADE_TEMPLATE:
            self._import_reshade_template(path)
            return
        if kind == GAME_EXECUTABLE:
            self._add_custom_executable(path)
            return
        if kind == SHADERDECK_BACKUP:
            if not self.current or not self.current.is_ready:
                self._error("Select a Windows game before restoring a ShaderDeck backup.")
            else:
                self._confirm_backup_restore(path)
            return
        if kind == RENODX_PACKAGE:
            if self.safe_mode.active():
                self._error("Restore the active safe-mode session before installing an add-on.")
            elif not self.current or not self.current.is_ready:
                self._error("Select a Windows game before dropping a RenoDX package.")
            elif not self.current_mod:
                self._error(
                    "No RenoDX match or engine fallback is selected for this game. "
                    "ShaderDeck will not guess where an unrecognized package belongs."
                )
            else:
                self._confirm_install("renodx", path)
            return
        self._toast("Unsupported file; use an INI, ShaderDeck backup, RenoDX package, or Windows EXE")

    def _sidebar(self) -> Gtk.Widget:
        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        sidebar.add_css_class("sidebar")
        sidebar.set_size_request(260, -1)
        search_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        search_box.set_margin_top(12)
        search_box.set_margin_start(12)
        search_box.set_margin_end(12)
        self.search = Gtk.SearchEntry(placeholder_text="Search your games")
        self.search.connect("search-changed", self._filter_games)
        search_box.append(self.search)
        self.library_label = Gtk.Label(label="Scanning libraries…", xalign=0)
        self.library_label.add_css_class("muted")
        self.library_label.add_css_class("caption")
        search_box.append(self.library_label)
        sidebar.append(search_box)
        scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.game_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.game_list.add_css_class("boxed-list")
        self.game_list.set_margin_start(8)
        self.game_list.set_margin_end(8)
        self.game_list.set_margin_bottom(8)
        self.game_list.connect("row-selected", self._game_selected)
        scroll.set_child(self.game_list)
        sidebar.append(scroll)
        add = Gtk.Button(label="Add game executable…", margin_start=12, margin_end=12, margin_bottom=12)
        add.set_icon_name("list-add-symbolic")
        add.connect("clicked", self._pick_executable)
        sidebar.append(add)
        return sidebar

    def _details(self) -> Gtk.Widget:
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        clamp = Adw.Clamp(maximum_size=820, tightening_threshold=620)
        self.detail_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        self.detail_box.set_margin_top(28)
        self.detail_box.set_margin_bottom(36)
        self.detail_box.set_margin_start(24)
        self.detail_box.set_margin_end(24)
        clamp.set_child(self.detail_box)
        scroll.set_child(clamp)

        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=20)
        hero.add_css_class("hero")
        self.cover_picture = Gtk.Picture(width_request=122, height_request=170, can_shrink=True)
        self.cover_picture.set_content_fit(Gtk.ContentFit.COVER)
        hero.append(self.cover_picture)
        hero_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7, valign=Gtk.Align.CENTER)
        eyebrow = Gtk.Label(label="SELECTED GAME", xalign=0)
        eyebrow.add_css_class("eyebrow")
        self.game_title = Gtk.Label(label="Choose a game", xalign=0, wrap=True)
        self.game_title.add_css_class("game-title")
        self.game_meta = Gtk.Label(label="Pick an installed game from your library to get started.", xalign=0, wrap=True)
        self.game_meta.add_css_class("muted")
        hero_text.append(eyebrow)
        hero_text.append(self.game_title)
        hero_text.append(self.game_meta)
        hero.append(hero_text)
        self.detail_box.append(hero)

        warning = Gtk.Label(
            label="Single-player use only. ReShade add-ons can trigger anti-cheat. Remove them before launching protected multiplayer games.",
            xalign=0, wrap=True,
        )
        warning.add_css_class("warning-card")
        self.detail_box.append(warning)

        self.safe_status = Gtk.Label(label="Select a game")
        self.safe_status.add_css_class("status-pill")
        self.safe_status.add_css_class("status-idle")
        safe_card, safe_actions = self._component_card(
            "Safe launch", "Runs the game without ShaderDeck-managed mod binaries", self.safe_status,
        )
        self.safe_description = Gtk.Label(
            label="Select a managed Steam or Lutris game.", xalign=0, wrap=True, hexpand=True,
        )
        self.safe_description.add_css_class("muted")
        safe_actions.append(self.safe_description)
        self.safe_launch_button = Gtk.Button(label="Launch without mods", sensitive=False)
        self.safe_launch_button.add_css_class("suggested-action")
        self.safe_launch_button.connect("clicked", lambda *_: self._confirm_safe_launch())
        safe_actions.append(self.safe_launch_button)
        self.restore_mods_button = Gtk.Button(label="Restore mods", visible=False)
        self.restore_mods_button.connect("clicked", lambda *_: self._restore_safe_mode())
        safe_actions.append(self.restore_mods_button)
        self.detail_box.append(safe_card)

        self.game_warning = Gtk.Label(label="", xalign=0, wrap=True, visible=False)
        self.game_warning.add_css_class("warning-card")
        self.detail_box.append(self.game_warning)

        self.exe_row = Adw.ComboRow(title="Game executable", subtitle="ReShade will be installed beside this file")
        exe_group = Adw.PreferencesGroup(title="Target")
        exe_group.add(self.exe_row)
        self.detail_box.append(exe_group)

        self.launch_status = Gtk.Label(label="Select a game")
        self.launch_status.add_css_class("status-pill")
        self.launch_status.add_css_class("status-idle")
        launch_card, launch_actions = self._component_card(
            "Proton launch options",
            "Configures the DLL override required for ReShade in Steam",
            self.launch_status,
        )
        self.launch_description = Gtk.Label(
            label="Select a Steam game to configure its Proton launch options.",
            xalign=0, wrap=True, hexpand=True,
        )
        self.launch_description.add_css_class("muted")
        launch_actions.append(self.launch_description)
        self.configure_launch_button = Gtk.Button(label="Configure", sensitive=False)
        self.configure_launch_button.add_css_class("suggested-action")
        self.configure_launch_button.connect("clicked", lambda *_: self._confirm_launch_options())
        launch_actions.append(self.configure_launch_button)
        self.remove_launch_button = Gtk.Button(label="Remove", visible=False)
        self.remove_launch_button.add_css_class("destructive-action")
        self.remove_launch_button.connect("clicked", lambda *_: self._confirm_remove_launch_options())
        launch_actions.append(self.remove_launch_button)
        self.detail_box.append(launch_card)

        self.health_status = Gtk.Label(label="Not checked")
        self.health_status.add_css_class("status-pill")
        self.health_status.add_css_class("status-idle")
        health_card, health_actions = self._component_card(
            "Installation health", "Verifies files installed and tracked by ShaderDeck", self.health_status
        )
        self.health_description = Gtk.Label(
            label="Select a game to verify its managed files.", xalign=0, wrap=True, hexpand=True,
        )
        self.health_description.add_css_class("muted")
        health_actions.append(self.health_description)
        self.repair_button = Gtk.Button(label="Repair", sensitive=False, visible=False)
        self.repair_button.add_css_class("suggested-action")
        self.repair_button.connect("clicked", lambda *_: self._repair_current())
        health_actions.append(self.repair_button)
        self.verify_button = Gtk.Button(label="Verify", sensitive=False)
        self.verify_button.connect("clicked", lambda *_: self._verify_current())
        health_actions.append(self.verify_button)
        self.detail_box.append(health_card)

        self.backup_status = Gtk.Label(label="Select a game")
        self.backup_status.add_css_class("status-pill")
        self.backup_status.add_css_class("status-idle")
        backup_card, backup_actions = self._component_card(
            "Backup & export",
            "Creates a portable archive of ShaderDeck-managed files and component settings",
            self.backup_status,
        )
        self.backup_description = Gtk.Label(
            label="Select a game to export or restore a backup.",
            xalign=0, wrap=True, hexpand=True,
        )
        self.backup_description.add_css_class("muted")
        backup_actions.append(self.backup_description)
        self.export_backup_button = Gtk.Button(label="Export…", sensitive=False)
        self.export_backup_button.connect("clicked", lambda *_: self._pick_backup_destination())
        backup_actions.append(self.export_backup_button)
        self.restore_backup_button = Gtk.Button(label="Restore…", sensitive=False)
        self.restore_backup_button.add_css_class("suggested-action")
        self.restore_backup_button.connect("clicked", lambda *_: self._pick_backup_source())
        backup_actions.append(self.restore_backup_button)
        self.detail_box.append(backup_card)

        self.reshade_status = Gtk.Label(label="Not installed")
        self.reshade_status.add_css_class("status-pill")
        self.reshade_status.add_css_class("status-idle")
        reshade_card, reshade_actions = self._component_card(
            "ReShade", "Latest full add-on build, configured for Proton", self.reshade_status
        )
        self.reshade_channel = Gtk.DropDown.new_from_strings(["Stable", "Nightly"])
        self.reshade_channel.set_tooltip_text("Choose the ReShade release channel for this game")
        self.reshade_channel.connect("notify::selected", self._reshade_channel_changed)
        reshade_actions.append(self.reshade_channel)
        self.api = Gtk.DropDown.new_from_strings([label for label, _proxy in API_CHOICES])
        self.api.set_tooltip_text("Choose the graphics API used by the game")
        self.api.connect("notify::selected", self._api_changed)
        reshade_actions.append(self.api)
        self.api_hint = Gtk.Label(label="", xalign=0, wrap=True, visible=False)
        self.api_hint.add_css_class("muted")
        self.api_hint.add_css_class("caption")
        reshade_actions.append(self.api_hint)
        self.install_reshade_button = Gtk.Button(label="Install latest")
        self.install_reshade_button.add_css_class("suggested-action")
        self.install_reshade_button.connect("clicked", lambda *_: self._confirm_install("reshade"))
        reshade_actions.append(self.install_reshade_button)
        self.remove_reshade_button = Gtk.Button(label="Remove", visible=False)
        self.remove_reshade_button.add_css_class("destructive-action")
        self.remove_reshade_button.connect("clicked", lambda *_: self._confirm_component_remove("reshade"))
        reshade_actions.append(self.remove_reshade_button)
        template_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        template_row.append(Gtk.Label(label="INI template", xalign=0))
        self.template_dropdown = Gtk.DropDown.new_from_strings(["No templates saved"])
        self.template_dropdown.set_hexpand(True)
        self.template_dropdown.set_tooltip_text(
            "Merge a reusable template into ReShade.ini while preserving unrelated settings"
        )
        template_row.append(self.template_dropdown)
        self.import_template_button = Gtk.Button(label="Import…")
        self.import_template_button.connect("clicked", lambda *_: self._pick_reshade_template())
        template_row.append(self.import_template_button)
        self.apply_template_button = Gtk.Button(label="Apply", sensitive=False)
        self.apply_template_button.add_css_class("suggested-action")
        self.apply_template_button.connect("clicked", lambda *_: self._apply_reshade_template())
        template_row.append(self.apply_template_button)
        self.restore_template_button = Gtk.Button(label="Restore", visible=False)
        self.restore_template_button.connect("clicked", lambda *_: self._restore_reshade_template())
        template_row.append(self.restore_template_button)
        reshade_card.append(template_row)
        self.detail_box.append(reshade_card)

        self.renodx_status = Gtk.Label(label="Checking catalog…")
        self.renodx_status.add_css_class("status-pill")
        self.renodx_status.add_css_class("status-idle")
        renodx_card, renodx_actions = self._component_card(
            "RenoDX", "Game-specific HDR add-on matched from the current RenoDX catalog", self.renodx_status
        )
        self.renodx_description = Gtk.Label(label="Select a game to check for a matching mod.", xalign=0, wrap=True, hexpand=True)
        self.renodx_description.add_css_class("muted")
        renodx_actions.append(self.renodx_description)
        self.source_button = Gtk.Button(label="Source", visible=False)
        self.source_button.connect("clicked", self._open_mod_source)
        renodx_actions.append(self.source_button)
        self.install_renodx_button = Gtk.Button(label="Install add-on", sensitive=False)
        self.install_renodx_button.add_css_class("suggested-action")
        self.install_renodx_button.connect("clicked", self._renodx_clicked)
        renodx_actions.append(self.install_renodx_button)
        peak_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        peak_label = Gtk.Label(label="Peak brightness", xalign=0)
        peak_label.add_css_class("muted")
        peak_row.append(peak_label)
        self.peak_nits = Gtk.SpinButton(
            adjustment=Gtk.Adjustment(
                value=1000, lower=48, upper=4000, step_increment=50,
                page_increment=100,
            ),
            digits=0, numeric=True, sensitive=False,
        )
        self.peak_nits.set_tooltip_text("Display peak brightness in nits (48–4000)")
        peak_row.append(self.peak_nits)
        nits_label = Gtk.Label(label="nits")
        nits_label.add_css_class("muted")
        peak_row.append(nits_label)
        self.apply_peak_button = Gtk.Button(label="Apply", sensitive=False)
        self.apply_peak_button.connect("clicked", lambda *_: self._apply_peak_nits())
        peak_row.append(self.apply_peak_button)
        renodx_card.append(peak_row)
        self.remove_renodx_button = Gtk.Button(label="Remove", visible=False)
        self.remove_renodx_button.add_css_class("destructive-action")
        self.remove_renodx_button.connect("clicked", lambda *_: self._confirm_component_remove("renodx"))
        renodx_actions.append(self.remove_renodx_button)
        self.detail_box.append(renodx_card)

        self.luma_status = Gtk.Label(label="Checking catalog…")
        self.luma_status.add_css_class("status-pill")
        self.luma_status.add_css_class("status-idle")
        luma_card, luma_actions = self._component_card(
            "Luma", "Game-specific HDR, upscaling, and rendering fixes from Luma Framework", self.luma_status
        )
        self.luma_description = Gtk.Label(label="Select a game to check for a matching Luma mod.", xalign=0, wrap=True, hexpand=True)
        self.luma_description.add_css_class("muted")
        luma_actions.append(self.luma_description)
        self.luma_source_button = Gtk.Button(label="Source", visible=False)
        self.luma_source_button.connect("clicked", self._open_luma_source)
        luma_actions.append(self.luma_source_button)
        self.install_luma_button = Gtk.Button(label="Install Luma", sensitive=False)
        self.install_luma_button.add_css_class("suggested-action")
        self.install_luma_button.connect("clicked", lambda *_: self._confirm_install("luma"))
        luma_actions.append(self.install_luma_button)
        self.remove_luma_button = Gtk.Button(label="Remove", visible=False)
        self.remove_luma_button.add_css_class("destructive-action")
        self.remove_luma_button.connect("clicked", lambda *_: self._confirm_component_remove("luma"))
        luma_actions.append(self.remove_luma_button)
        self.detail_box.append(luma_card)

        self.remove_button = Gtk.Button(label="Remove ShaderDeck-managed files", sensitive=False)
        self.remove_button.add_css_class("destructive-action")
        self.remove_button.set_halign(Gtk.Align.END)
        self.remove_button.connect("clicked", self._confirm_remove)
        self.detail_box.append(self.remove_button)
        self._set_controls(False)
        self._refresh_safe_launch()
        return scroll

    @staticmethod
    def _component_card(title: str, description: str, status: Gtk.Widget) -> tuple[Gtk.Box, Gtk.Box]:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        card.add_css_class("card")
        heading = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        title_label = Gtk.Label(label=title, xalign=0)
        title_label.add_css_class("card-title")
        subtitle = Gtk.Label(label=description, xalign=0, wrap=True)
        subtitle.add_css_class("muted")
        text.append(title_label)
        text.append(subtitle)
        heading.append(text)
        heading.append(status)
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        actions.set_valign(Gtk.Align.CENTER)
        card.append(heading)
        card.append(actions)
        return card, actions

    def _refresh_update_all(self) -> None:
        if not hasattr(self, "update_all_button"):
            return
        managed = self.store.all()
        available = any(game.id in managed and game.is_ready for game in self.games)
        self.update_all_button.set_sensitive(bool(
            available and not self.safe_mode.active() and not self._update_all_busy
        ))

    def _check_update_all(self, interactive: bool = True) -> None:
        if self.safe_mode.active():
            if interactive:
                self._error("Restore the active safe-mode session before updating games.")
            return
        if self._update_all_busy:
            return
        self._update_all_busy = True
        self.update_all_button.set_sensitive(False)
        self.update_all_button.set_label("Checking…")
        games = list(self.games)
        current_manifest = self.game_manifest
        current_mods = list(self.mods)
        current_luma = list(self.luma_mods)

        def work() -> object:
            notes: list[str] = []
            baselined = 0
            try:
                manifest = self.manifest_service.fetch()
            except Exception:
                manifest = current_manifest
                notes.append("Compatibility data could not be refreshed")
            try:
                mods = self.catalog.fetch()
            except Exception:
                mods = current_mods
                notes.append("RenoDX catalog could not be refreshed")
            try:
                luma_mods = self.catalog.fetch_luma()
            except Exception:
                luma_mods = current_luma
                notes.append("Luma catalog could not be refreshed")
            try:
                latest_reshade = self.installer.latest_reshade_version()
            except Exception:
                latest_reshade = self.latest_reshade
                notes.append("ReShade version could not be refreshed")
            nightly_build = self.latest_nightly
            if any(install.reshade_channel == "nightly" for install in self.store.all().values()):
                try:
                    nightly_build = self.reshade_channels.latest_nightly()
                except Exception:
                    notes.append("ReShade Nightly could not be refreshed")

            updates: list[PendingUpdate] = []
            game_by_id = {game.id: game for game in games}
            releases: dict[str, str | None] = {}
            for game_id, install in self.store.all().items():
                game = game_by_id.get(game_id)
                if not game or not game.is_ready:
                    notes.append(f"{install.game_name}: installed game was not found")
                    continue
                health = self.installer.verify(game_id)
                if health.issues:
                    notes.append(f"{game.name}: repair required before updating")
                    continue
                if install.reshade_version and install.reshade_channel == "nightly":
                    if nightly_build and install.reshade_release != nightly_build.release:
                        updates.append(PendingUpdate(game, "reshade", nightly_build.release))
                elif (
                    install.reshade_version and latest_reshade
                    and is_newer_version(latest_reshade, install.reshade_version)
                ):
                    updates.append(PendingUpdate(game, "reshade", latest_reshade))

                components: list[tuple[str, RenoDxMod | LumaMod | None]] = []
                if install.renodx_name:
                    components.append(("renodx", resolve_renodx(manifest, game, mods)))
                if install.luma_name:
                    components.append(("luma", resolve_luma(manifest, game, luma_mods)))
                changed_baseline = False
                for component, mod in components:
                    url = mod.url if mod else None
                    if not mod or not url:
                        notes.append(f"{game.name}: {component.title()} has no automatic package")
                        continue
                    if url not in releases:
                        try:
                            releases[url] = remote_artifact_version(url)
                        except Exception:
                            releases[url] = None
                    release = releases[url]
                    if not release:
                        notes.append(f"{game.name}: could not check {component.title()}")
                        continue
                    state = artifact_update_state(
                        getattr(install, f"{component}_url"),
                        getattr(install, f"{component}_release"),
                        url, release,
                    )
                    if state == "baseline":
                        setattr(install, f"{component}_url", url)
                        setattr(install, f"{component}_release", release)
                        changed_baseline = True
                        baselined += 1
                    elif state == "update":
                        updates.append(PendingUpdate(game, component, release, mod))
                if changed_baseline:
                    self.store.save(install)
            return updates, baselined, notes, manifest, mods, luma_mods, latest_reshade, nightly_build

        self._background(work, lambda value: self._update_all_checked(value, interactive))

    def _update_all_checked(self, value: object, interactive: bool = True) -> None:
        self._update_all_busy = False
        updates, baselined, notes, manifest, mods, luma_mods, latest, nightly = value  # type: ignore[misc]
        self.game_manifest = manifest
        self.mods = mods
        self.luma_mods = luma_mods
        self.latest_reshade = latest
        self.latest_nightly = nightly
        self._pending_updates = list(updates)
        self._games_with_updates = {update.game.id for update in updates}
        self.update_all_button.set_label(
            f"Update All ({len(updates)})" if updates else "Update All"
        )
        self._refresh_update_all()
        self._refresh_game_update_indicators()
        if not updates:
            if interactive:
                message = "All managed components are current"
                if baselined:
                    message += f" · recorded {baselined} update baseline{'s' if baselined != 1 else ''}"
                self._toast(message)
            self._refresh_status()
            return
        if not interactive:
            self._refresh_status()
            return
        lines = [
            f"• {update.game.name}: {'ReShade' if update.component == 'reshade' else update.component.title()}"
            for update in updates[:10]
        ]
        if len(updates) > 10:
            lines.append(f"• and {len(updates) - 10} more")
        body = "The following managed components have newer releases:\n\n" + "\n".join(lines)
        if notes:
            body += f"\n\n{len(notes)} item{'s were' if len(notes) != 1 else ' was'} skipped or could not be checked."
        dialog = Adw.AlertDialog(heading=f"Install {len(updates)} update{'s' if len(updates) != 1 else ''}?", body=body)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("update", "Update All")
        dialog.set_response_appearance("update", Adw.ResponseAppearance.SUGGESTED)
        dialog.choose(self, None, self._update_all_response)

    def _update_all_response(self, dialog: Adw.AlertDialog, result: Gio.AsyncResult) -> None:
        if dialog.choose_finish(result) != "update":
            return
        updates = list(getattr(self, "_pending_updates", []))
        if not updates:
            return
        self._update_all_busy = True
        self.update_all_button.set_sensitive(False)
        self.update_all_button.set_label(f"Updating 0/{len(updates)}…")

        def progress(index: int) -> bool:
            self.update_all_button.set_label(f"Updating {index}/{len(updates)}…")
            return GLib.SOURCE_REMOVE

        def work() -> object:
            completed: list[str] = []
            failures: list[str] = []
            for index, update in enumerate(updates, 1):
                GLib.idle_add(progress, index)
                try:
                    install = self.store.get(update.game.id)
                    if not install:
                        raise InstallError("installation record disappeared")
                    proxy, reshade_target = installed_reshade_target(install)
                    if update.component == "reshade":
                        if install.reshade_channel == "nightly":
                            self._install_reshade_channel(
                                update.game, proxy, "nightly", False,
                            )
                        else:
                            self.installer.install_reshade(
                                update.game, proxy, version=update.available,
                                target_dir=reshade_target,
                            )
                    elif update.component == "renodx" and isinstance(update.mod, RenoDxMod):
                        self.installer.install_renodx_setup(
                            update.game, update.mod, proxy, release=update.available,
                        )
                    elif update.component == "luma" and isinstance(update.mod, LumaMod):
                        self.installer.install_luma(
                            update.game, update.mod, release=update.available,
                        )
                    else:
                        raise InstallError("update package is unavailable")
                    completed.append(f"{update.game.name}: {update.component}")
                except Exception as error:
                    failures.append(f"{update.game.name} ({update.component}): {error}")
            return completed, failures

        self._background(work, self._update_all_finished)

    def _update_all_finished(self, value: object) -> None:
        completed, failures = value  # type: ignore[misc]
        self._update_all_busy = False
        self.update_all_button.set_label("Update All")
        self._refresh_update_all()
        self.current_health = None
        self._refresh_status()
        self._verify_current()
        self._check_update_all(interactive=False)
        if not failures:
            self._toast(f"Updated {len(completed)} managed component{'s' if len(completed) != 1 else ''}")
            return
        body = "\n".join(f"• {failure}" for failure in failures[:8])
        if len(failures) > 8:
            body += f"\n• and {len(failures) - 8} more"
        dialog = Adw.AlertDialog(
            heading=f"Updated {len(completed)}; {len(failures)} failed",
            body=body,
        )
        dialog.add_response("ok", "OK")
        dialog.present(self)

    def _background(self, work: Callable[[], object], done: Callable[[object], None], quiet: bool = False) -> None:
        def run() -> None:
            try:
                result = work()
                GLib.idle_add(done, result)
            except Exception as error:
                traceback.print_exc()
                if not quiet:
                    GLib.idle_add(self._error, str(error))
        threading.Thread(target=run, daemon=True).start()

    def scan(self) -> None:
        self.library_label.set_label("Scanning libraries…")
        self._background(lambda: discover_games() + self._load_custom_games(), self._games_loaded)

    def _load_custom_games(self) -> list[Game]:
        try:
            values = json.loads((data_dir() / "custom-games.json").read_text())
        except (OSError, ValueError):
            return []
        games: list[Game] = []
        for value in values:
            executable = Path(value.get("executable", ""))
            if not executable.is_file():
                continue
            executables = find_windows_executables(executable.parent)
            if executable not in executables:
                executables.insert(0, executable)
            games.append(Game(
                id=f"custom:{executable}", name=value.get("name") or executable.stem,
                store="Custom", install_dir=executable.parent, executable=executable,
                executables=executables,
                engine=detect_engine(executable.parent, executables),
            ))
        return games

    def _save_custom_games(self) -> None:
        values = [
            {"name": game.name, "executable": str(game.executable)}
            for game in self.games if game.store == "Custom" and game.executable
        ]
        destination = data_dir() / "custom-games.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(values, indent=2))

    def _games_loaded(self, value: object) -> None:
        self.games = list(value)  # type: ignore[arg-type]
        self.library_label.set_label(f"{len(self.games)} installed games")
        self._fill_game_list()
        self._refresh_update_all()
        managed = self.store.all()
        if any(game.id in managed and game.is_ready for game in self.games):
            self._check_update_all(interactive=False)

    def _fill_game_list(self) -> None:
        while row := self.game_list.get_row_at_index(0):
            self.game_list.remove(row)
        self._game_update_dots = {}
        query = self.search.get_text().casefold().strip()
        for game in self.games:
            if query and query not in game.name.casefold():
                continue
            row = Gtk.ListBoxRow()
            row.game = game  # type: ignore[attr-defined]
            outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            cover = Gtk.Picture(width_request=38, height_request=52, can_shrink=True)
            cover.set_content_fit(Gtk.ContentFit.COVER)
            outer.append(cover)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER)
            box.add_css_class("game-row")
            title = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            name = Gtk.Label(label=game.name, xalign=0, ellipsize=3, hexpand=True)
            name.add_css_class("heading")
            title.append(name)
            update_dot = Gtk.Label(
                label="●", visible=game.id in self._games_with_updates,
                tooltip_text="A managed component update is available",
            )
            update_dot.add_css_class("update-dot")
            title.append(update_dot)
            self._game_update_dots[game.id] = update_dot
            readiness = "Ready" if game.is_ready else "Native Linux" if game.native_linux else "Choose executable"
            meta = Gtk.Label(label=f"{game.store}  ·  {readiness}", xalign=0)
            meta.add_css_class("muted")
            meta.add_css_class("caption")
            box.append(title)
            box.append(meta)
            outer.append(box)
            row.set_child(outer)
            self.game_list.append(row)
            if game.cover_url:
                self._load_artwork(game.cover_url, cover)

    def _refresh_game_update_indicators(self) -> None:
        for game_id, dot in self._game_update_dots.items():
            dot.set_visible(game_id in self._games_with_updates)
        count = len(self._games_with_updates)
        self.library_label.set_label(
            f"{len(self.games)} installed games"
            + (f" · {count} update{'s' if count != 1 else ''}" if count else "")
        )

    def _filter_games(self, *_: object) -> None:
        self._fill_game_list()

    def _game_selected(self, _list: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if not row:
            return
        self.current = row.game  # type: ignore[attr-defined]
        self._api_user_changed = False
        self.current_health = None
        self.health_status.set_label("Checking…")
        self.health_description.set_label("Verifying ShaderDeck-managed files…")
        self.verify_button.set_sensitive(False)
        self.repair_button.set_visible(False)
        self.game_title.set_label(self.current.name)
        installed = self.store.get(self.current.id)
        self._channel_programmatic = True
        try:
            self.reshade_channel.set_selected(
                1 if installed and installed.reshade_channel == "nightly" else 0
            )
        finally:
            self._channel_programmatic = False
        engine = f"  •  {self.current.engine}" if self.current.engine else ""
        platform = "  •  Native Linux" if self.current.native_linux else ""
        self.game_meta.set_label(f"{self.current.store}{engine}{platform}  •  {self.current.install_dir}")
        self.cover_picture.set_filename(None)
        if self.current.cover_url:
            self._load_artwork(self.current.cover_url, self.cover_picture, self.current.id)
        if self._exe_signal is not None:
            self.exe_row.disconnect(self._exe_signal)
            self._exe_signal = None
        labels = executable_labels(self.current.executables)
        self.exe_row.set_model(Gtk.StringList.new(labels or ["No Windows executable found"]))
        self._apply_recommendation()
        self._detect_current_api()
        self._update_executable_tooltip()
        self._exe_signal = self.exe_row.connect("notify::selected", self._executable_changed)
        self._set_controls(self.current.is_ready)
        self._refresh_status()
        self._refresh_safe_launch()
        self._refresh_launch_options()
        self._match_current()
        self._match_luma_current()
        self._ensure_latest_reshade()
        self._ensure_latest_nightly()
        self._ensure_catalogs()
        self._verify_current()

    def _apply_recommendation(self) -> None:
        if not self.current:
            return
        recommendation = recommendation_for(self.game_manifest, self.current)
        warning = recommendation.rule.warning if recommendation else None
        if self.current.native_linux and not self.current.executable:
            native_warning = (
                "Native Linux build detected. Windows ReShade, RenoDX, and Proton DLL overrides cannot be installed into this build."
            )
            warning = f"{warning}  {native_warning}" if warning else native_warning
        elif self.current.store == "Lutris" and not self.current.executable:
            launcher_warning = (
                "The Lutris entry points to a shared launcher, but the actual game executable was not found in its prefix. "
                "Use Add game executable to select the installed game file."
            )
            warning = f"{warning}  {launcher_warning}" if warning else launcher_warning
        self.game_warning.set_label(warning or "")
        self.game_warning.set_visible(bool(warning))

        if recommendation and recommendation.proxy:
            index = next(
                (index for index, (_label, proxy) in enumerate(API_CHOICES) if proxy == recommendation.proxy),
                0,
            )
            self._set_api_selected(index)
            api_name = recommendation.rule.graphics_api.upper() if recommendation.rule.graphics_api else "curated"
            self.api_hint.set_label(f"Recommended for this game · {api_name}")
            self.api_hint.set_visible(True)
            self.api.set_tooltip_text("Recommended by ShaderDeck compatibility data; you can override it")
        else:
            if self.current.engine == "Source Engine 1":
                source_index = next(
                    index for index, (_label, proxy) in enumerate(API_CHOICES)
                    if proxy == "d3d9.dll"
                )
                self._set_api_selected(source_index)
                self.api_hint.set_label("Source Engine 1 fallback · DirectX 9")
                self.api_hint.set_visible(True)
            else:
                self._set_api_selected(0)
            if self.current.native_linux:
                self.api_hint.set_label("Native Linux Vulkan build · Windows ReShade proxy is not applicable")
                self.api_hint.set_visible(True)
            elif not self.current.executable:
                self.api_hint.set_label("Choose the actual game executable to detect its graphics API")
                self.api_hint.set_visible(True)
            else:
                self.api_hint.set_label("")
                self.api_hint.set_visible(False)
            self.api.set_tooltip_text("Choose the graphics API used by the game")

        if recommendation and recommendation.executable:
            self.current.executable = recommendation.executable
            self.exe_row.set_selected(self.current.executables.index(recommendation.executable))
            self.exe_row.set_subtitle("Recommended executable from ShaderDeck compatibility data")
            return

        selected = (
            self.current.executables.index(self.current.executable)
            if self.current.executable in self.current.executables else 0
        )
        self.exe_row.set_selected(selected)
        if recommendation and recommendation.executable_missing:
            self.exe_row.set_subtitle(
                f"Recommended target {recommendation.rule.executable} was not found; choose the game executable"
            )
        else:
            self.exe_row.set_subtitle(
                "Native Linux build detected; a Windows executable is required"
                if self.current.native_linux else "ReShade will be installed beside this file"
            )

    def _executable_changed(self, *_: object) -> None:
        if self.current and self.current.executables:
            index = self.exe_row.get_selected()
            if index < len(self.current.executables):
                self.current.executable = self.current.executables[index]
                self._update_executable_tooltip()
                self._set_controls(True)
                self._refresh_status()
                self._refresh_safe_launch()
                self._refresh_launch_options()
                self._api_user_changed = False
                self._detect_current_api()

    def _update_executable_tooltip(self) -> None:
        if not self.current or not self.current.executable:
            self.exe_row.set_tooltip_text(None)
            return
        try:
            path = self.current.executable.relative_to(self.current.install_dir)
        except ValueError:
            path = self.current.executable
        self.exe_row.set_tooltip_text(str(path))

    def _selected_proxy(self) -> str:
        index = self.api.get_selected()
        return API_CHOICES[index][1] if index < len(API_CHOICES) else API_CHOICES[0][1]

    @staticmethod
    def _is_source_fallback(mod: RenoDxMod | None) -> bool:
        return bool(mod and "renodx-sourceengine.addon" in (mod.url or "").casefold())

    def _desired_launch_settings(self) -> tuple[str, tuple[str, ...]]:
        installed = self.store.get(self.current.id) if self.current else None
        source_installed = bool(
            installed and "Source Engine (generic" in (installed.renodx_name or "")
        )
        return (
            "d3d9.dll" if source_installed else self._selected_proxy(),
            ("-insecure",) if source_installed else (),
        )

    def _set_api_selected(self, index: int) -> None:
        self._api_programmatic = True
        try:
            self.api.set_selected(index)
        finally:
            self._api_programmatic = False

    def _api_changed(self, *_: object) -> None:
        if not self._api_programmatic and self.current:
            self._api_user_changed = True
            self.api_hint.set_label("Manual graphics API selection")
            self.api_hint.set_visible(True)
        self._refresh_launch_options()

    def _selected_reshade_channel(self) -> str:
        return "nightly" if self.reshade_channel.get_selected() == 1 else "stable"

    def _reshade_channel_changed(self, *_: object) -> None:
        if self._channel_programmatic:
            return
        self._refresh_status()
        if self._selected_reshade_channel() == "nightly":
            self._ensure_latest_nightly()

    def _detect_current_api(self) -> None:
        self._api_detection_generation += 1
        generation = self._api_detection_generation
        if not self.current or not self.current.executable:
            return
        recommendation = recommendation_for(self.game_manifest, self.current)
        if recommendation and recommendation.proxy:
            return
        game_id = self.current.id
        executable = self.current.executable
        self.api_hint.set_label("Detecting graphics API…")
        self.api_hint.set_visible(True)

        def done(value: object) -> None:
            if (
                generation != self._api_detection_generation
                or not self.current or self.current.id != game_id
                or self.current.executable != executable
                or self._api_user_changed
            ):
                return
            curated = recommendation_for(self.game_manifest, self.current)
            if curated and curated.proxy:
                return
            if not isinstance(value, GraphicsApiDetection):
                self.api_hint.set_label("Graphics API was not detected confidently · verify the selection")
                self.api_hint.set_visible(True)
                return
            files = ", ".join(value.evidence)
            if value.proxy is None:
                self.api_hint.set_label(
                    f"Detected {value.api} · automatic ReShade Vulkan setup is not supported"
                )
                self.api_hint.set_visible(True)
                return
            index = next(
                (index for index, (_label, proxy) in enumerate(API_CHOICES) if proxy == value.proxy),
                0,
            )
            self._set_api_selected(index)
            evidence = f" from {files}" if files else ""
            self.api_hint.set_label(
                f"Detected {value.api}{evidence} · {value.confidence:.0%} confidence"
            )
            self.api_hint.set_visible(True)
            self._refresh_launch_options()

        install_dir = self.current.install_dir
        self._background(lambda: detect_graphics_api(executable, install_dir), done, quiet=True)

    def _refresh_launch_options(self) -> None:
        if not hasattr(self, "launch_status"):
            return
        if not self.current:
            self.launch_status.set_label("Select a game")
            self.launch_description.set_label("Select a Steam game to configure its Proton launch options.")
            self.configure_launch_button.set_sensitive(False)
            self.remove_launch_button.set_visible(False)
            return
        if self.safe_mode.active():
            self.launch_status.set_label("Paused")
            self.launch_description.set_label("Restore the temporarily disabled mods before changing launch options.")
            self.configure_launch_button.set_sensitive(False)
            self.remove_launch_button.set_sensitive(False)
            return
        status = self.launch_options.status(self.current)
        self.remove_launch_button.set_visible(bool(status.record))
        if self.current.native_linux:
            self.launch_status.set_label("Native Linux")
            self.launch_description.set_label(
                "This build does not use Proton, so Windows DLL override launch options do not apply."
            )
            self.configure_launch_button.set_label("Configure")
            self.configure_launch_button.set_sensitive(False)
        elif status.state == "unsupported":
            self.launch_status.set_label("Unsupported")
            self.launch_description.set_label(
                "Automatic management currently supports Steam games only. Heroic and Lutris launch options remain unchanged."
            )
            self.configure_launch_button.set_label("Configure")
            self.configure_launch_button.set_sensitive(False)
        elif status.state == "unavailable":
            self.launch_status.set_label("Steam config unavailable")
            self.launch_description.set_label(
                "ShaderDeck could not find this game in a Steam user configuration. Start Steam once, then rescan."
            )
            self.configure_launch_button.set_label("Configure")
            self.configure_launch_button.set_sensitive(False)
        elif status.state == "changed":
            self.launch_status.set_label("Changed externally")
            self.launch_description.set_label(
                "Steam launch options no longer match what ShaderDeck applied. They will not be overwritten automatically."
            )
            self.configure_launch_button.set_label("Update")
            self.configure_launch_button.set_sensitive(False)
        elif status.state == "configured":
            desired_proxy, desired_arguments = self._desired_launch_settings()
            needs_update = bool(status.record and (
                status.record.proxy != desired_proxy
                or tuple(status.record.arguments) != desired_arguments
                or status.record.version < 2
            ))
            self.launch_status.set_label("Update needed" if needs_update else "Configured")
            self.launch_description.set_label(
                "The Proton DLL override, Wayland driver, and HDR support are configured. Existing launch arguments are preserved. Restart Steam if it is currently running."
                + (" Source HDR also uses -insecure to disable VAC." if desired_arguments else "")
            )
            self.configure_launch_button.set_label("Update" if needs_update else "Configured")
            self.configure_launch_button.set_sensitive(needs_update)
        else:
            self.launch_status.set_label("Not configured")
            self.launch_description.set_label(
                "Add the required DLL override plus Proton Wayland and HDR settings while preserving existing Steam launch arguments."
            )
            self.configure_launch_button.set_label("Configure")
            self.configure_launch_button.set_sensitive(True)

    def _refresh_safe_launch(self) -> None:
        if not hasattr(self, "safe_status"):
            return
        session = self.safe_mode.active()
        if session:
            self.safe_status.set_label("Safe mode active")
            self.safe_description.set_label(
                f"{session.game_name} is running without managed mods. They will be restored when it closes."
            )
            self.safe_launch_button.set_visible(False)
            self.restore_mods_button.set_visible(True)
            self.restore_mods_button.set_sensitive(True)
            for button in (
                self.install_reshade_button, self.install_renodx_button, self.install_luma_button,
                self.remove_reshade_button, self.remove_renodx_button, self.remove_luma_button,
                self.remove_button, self.repair_button, self.apply_peak_button,
                self.apply_template_button, self.restore_template_button,
                self.export_backup_button, self.restore_backup_button,
                self.configure_launch_button, self.remove_launch_button,
                self.update_all_button,
            ):
                button.set_sensitive(False)
            return
        for button in (
            self.remove_reshade_button, self.remove_renodx_button,
            self.remove_luma_button, self.remove_launch_button,
        ):
            button.set_sensitive(True)
        self._refresh_update_all()
        self.safe_launch_button.set_visible(True)
        self.restore_mods_button.set_visible(False)
        if not self.current:
            self.safe_status.set_label("Select a game")
            self.safe_description.set_label("Select a managed Steam or Lutris game.")
            self.safe_launch_button.set_sensitive(False)
            return
        uri = launch_uri(self.current)
        install = self.store.get(self.current.id)
        if self.current.native_linux:
            self.safe_status.set_label("Native Linux")
            self.safe_description.set_label("Safe launch currently manages Windows mod binaries used through Proton or Wine.")
            self.safe_launch_button.set_sensitive(False)
        elif not uri:
            self.safe_status.set_label("Launcher unavailable")
            self.safe_description.set_label(
                "Automatic safe launch currently supports identified Steam and Lutris entries. "
                "Heroic and custom entries need a reliable launcher identity first."
            )
            self.safe_launch_button.set_sensitive(False)
        elif not install or not install.files:
            self.safe_status.set_label("No managed mods")
            self.safe_description.set_label("Install ReShade, RenoDX, or Luma before using safe launch.")
            self.safe_launch_button.set_sensitive(False)
        elif self.current_health and not self.current_health.healthy:
            self.safe_status.set_label("Repair required")
            self.safe_description.set_label("Verify or repair the managed files before using safe launch.")
            self.safe_launch_button.set_sensitive(False)
        else:
            self.safe_status.set_label("Ready")
            self.safe_description.set_label(
                "Temporarily disables managed mod binaries, launches through the storefront, and restores them after exit."
            )
            self.safe_launch_button.set_sensitive(bool(self.current.is_ready))

    def _confirm_safe_launch(self) -> None:
        if not self.current:
            return
        dialog = Adw.AlertDialog(
            heading=f"Launch {self.current.name} without mods?",
            body=(
                "ShaderDeck will temporarily disable its managed ReShade, RenoDX, and Luma binaries, then launch the game "
                "through its storefront. Keep ShaderDeck open so the files can be restored automatically after the game exits."
            ),
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("launch", "Launch without mods")
        dialog.set_response_appearance("launch", Adw.ResponseAppearance.SUGGESTED)
        dialog.choose(self, None, self._safe_launch_response)

    def _safe_launch_response(self, dialog: Adw.AlertDialog, result: Gio.AsyncResult) -> None:
        if dialog.choose_finish(result) != "launch" or not self.current or not self.current.executable:
            return
        game = self.current
        uri = launch_uri(game)
        if not uri:
            self._error("This game does not have a supported storefront launch target.")
            return
        if game_process_running(game.executable):
            self._error("The selected game is already running. Close it before using safe launch.")
            return
        try:
            session = self.safe_mode.enter(game)
            Gio.AppInfo.launch_default_for_uri(uri, None)
        except Exception as error:
            try:
                self.safe_mode.restore()
            except Exception as restore_error:
                self._error(f"{error}\n\nMods also need manual recovery: {restore_error}")
                return
            self._error(str(error))
            return
        self._safe_launch_stop = threading.Event()
        self._refresh_safe_launch()
        self._toast(f"Launching {game.name} without managed mods")

        def monitor() -> None:
            started = self.safe_mode.wait_for_game(Path(session.executable), self._safe_launch_stop)
            if not self._safe_launch_stop.is_set():
                GLib.idle_add(self._safe_game_finished, started)

        threading.Thread(target=monitor, daemon=True).start()

    def _safe_game_finished(self, started: bool) -> bool:
        try:
            session = self.safe_mode.restore()
        except SafeLaunchError as error:
            self._error(str(error))
            return GLib.SOURCE_REMOVE
        self._refresh_status()
        self._refresh_launch_options()
        self._refresh_safe_launch()
        self._verify_current()
        if session:
            self._toast(
                f"Mods restored for {session.game_name}"
                if started else f"{session.game_name} did not start; mods restored"
            )
        return GLib.SOURCE_REMOVE

    def _restore_safe_mode(self) -> None:
        self._safe_launch_stop.set()
        try:
            session = self.safe_mode.restore()
        except SafeLaunchError as error:
            self._error(str(error))
            return
        self._refresh_status()
        self._refresh_launch_options()
        self._refresh_safe_launch()
        self._verify_current()
        if session:
            self._toast(f"Mods restored for {session.game_name}")

    def _confirm_launch_options(self) -> None:
        if not self.current:
            return
        dialog = Adw.AlertDialog(
            heading="Update Steam launch options?",
            body=(
                "ShaderDeck will preserve existing arguments, enable Proton Wayland and HDR, add the DLL override for the selected graphics API, "
                "and create a backup of localconfig.vdf. Restart Steam afterward if it is running."
                + (" Source HDR also adds -insecure; do not join VAC-protected servers." if self._desired_launch_settings()[1] else "")
            ),
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("apply", "Update launch options")
        dialog.set_response_appearance("apply", Adw.ResponseAppearance.SUGGESTED)
        dialog.choose(self, None, self._launch_options_response)

    def _launch_options_response(self, dialog: Adw.AlertDialog, result: Gio.AsyncResult) -> None:
        if dialog.choose_finish(result) != "apply" or not self.current:
            return
        try:
            proxy, arguments = self._desired_launch_settings()
            self.launch_options.apply(self.current, proxy, arguments)
        except Exception as error:
            self._error(str(error))
            return
        self._refresh_launch_options()
        self._toast("Steam launch options updated")

    def _confirm_remove_launch_options(self) -> None:
        if not self.current:
            return
        dialog = Adw.AlertDialog(
            heading="Restore previous launch options?",
            body=(
                "ShaderDeck will remove its DLL override and restore the exact Steam launch options that existed before configuration."
            ),
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("remove", "Restore previous options")
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.choose(self, None, self._remove_launch_options_response)

    def _remove_launch_options_response(self, dialog: Adw.AlertDialog, result: Gio.AsyncResult) -> None:
        if dialog.choose_finish(result) != "remove" or not self.current:
            return
        try:
            self.launch_options.remove(self.current)
        except Exception as error:
            self._error(str(error))
            return
        self._refresh_launch_options()
        self._toast("Previous Steam launch options restored")

    def _catalog_loaded(self, value: object) -> None:
        self._catalog_loading = False
        self._catalog_checked_at = time.monotonic()
        self.mods = list(value)  # type: ignore[arg-type]
        self._match_current()
        self._refresh_mod_browser()

    def _luma_catalog_loaded(self, value: object) -> None:
        self._luma_catalog_loading = False
        self._luma_catalog_checked_at = time.monotonic()
        self.luma_mods = list(value)  # type: ignore[arg-type]
        self._match_luma_current()
        self._refresh_mod_browser()

    def _manifest_loaded(self, value: object) -> None:
        if not isinstance(value, GameManifest):
            return
        self.game_manifest = value
        self._apply_recommendation()
        self._api_user_changed = False
        self._detect_current_api()
        self._match_current()
        self._match_luma_current()

    def _ensure_catalogs(self) -> None:
        now = time.monotonic()
        if not self._catalog_loading and (not self._catalog_checked_at or now - self._catalog_checked_at >= UPDATE_CACHE_SECONDS):
            self._catalog_loading = True
            self._background(self.catalog.fetch, self._catalog_loaded, quiet=True)
        if not self._luma_catalog_loading and (not self._luma_catalog_checked_at or now - self._luma_catalog_checked_at >= UPDATE_CACHE_SECONDS):
            self._luma_catalog_loading = True
            self._background(self.catalog.fetch_luma, self._luma_catalog_loaded, quiet=True)

    def _verify_current(self) -> None:
        self._health_generation += 1
        generation = self._health_generation
        if not self.current:
            return
        if self.safe_mode.active():
            self.current_health = None
            self.health_status.set_label("Paused")
            self.health_description.set_label("Restore the temporarily disabled mods before verifying files.")
            self.verify_button.set_sensitive(False)
            self.repair_button.set_visible(False)
            return
        game_id = self.current.id
        self.verify_button.set_sensitive(False)
        self.health_status.set_label("Checking…")

        def done(value: object) -> None:
            if (
                generation != self._health_generation
                or not self.current or self.current.id != game_id
                or not isinstance(value, InstallHealth)
            ):
                return
            if self.safe_mode.active():
                self.current_health = None
                self.health_status.set_label("Paused")
                self.health_description.set_label("Restore the temporarily disabled mods before verifying files.")
                self.verify_button.set_sensitive(False)
                self.repair_button.set_visible(False)
                return
            self.current_health = value
            self.verify_button.set_sensitive(True)
            if not value.managed_files:
                self.health_status.set_label("Not managed")
                self.health_description.set_label("No files are currently managed by ShaderDeck for this game.")
                self.repair_button.set_visible(False)
            elif value.healthy:
                noun = "file" if value.managed_files == 1 else "files"
                self.health_status.set_label("Healthy")
                self.health_description.set_label(f"Verified {value.managed_files} managed {noun}; all checksums match.")
                self.repair_button.set_visible(False)
            else:
                self.health_status.set_label(f"{len(value.issues)} issue{'s' if len(value.issues) != 1 else ''}")
                details = ", ".join(
                    f"{issue.path.name} ({issue.reason})" for issue in value.issues[:3]
                )
                if len(value.issues) > 3:
                    details += f", and {len(value.issues) - 3} more"
                self.health_description.set_label(f"Repair available: {details}.")
                component = self._next_repair_component(value)
                label = {"reshade": "Repair ReShade", "renodx": "Repair RenoDX", "luma": "Repair Luma"}.get(
                    component, "Repair"
                )
                self.repair_button.set_label(label)
                self.repair_button.set_visible(True)
                self.repair_button.set_sensitive(bool(component and self.current.is_ready))
            self._refresh_status()

        self._background(lambda: self.installer.verify(game_id), done, quiet=True)

    @staticmethod
    def _next_repair_component(health: InstallHealth) -> str | None:
        affected = {issue.component for issue in health.issues}
        return next((component for component in ("reshade", "renodx", "luma") if component in affected), None)

    def _repair_current(self) -> None:
        if not self.current or not self.current_health:
            return
        component = self._next_repair_component(self.current_health)
        if component == "reshade":
            self._confirm_install("reshade")
        elif component == "renodx":
            if self.current_mod:
                self._renodx_clicked()
            else:
                self._error("The installed RenoDX add-on is no longer available in the current catalog.")
        elif component == "luma":
            if self.current_luma and self.current_luma.url:
                self._confirm_install("luma")
            else:
                self._error("The installed Luma package is no longer available for automatic repair.")

    def _match_current(self) -> None:
        self.current_mod = None
        self.source_button.set_visible(False)
        if not self.current:
            return
        mod, confidence, curated = match_manifest_renodx(
            self.game_manifest, self.current, self.mods,
        )
        if not self.mods and not mod:
            self.renodx_description.set_label("RenoDX catalog is unavailable. Cached data will be used when possible.")
            return
        if not curated:
            mod, confidence = match_mod(self.current.name, self.mods)
        generic = False
        if not mod and self.current.engine == "Unreal Engine 4/5":
            mod, confidence, generic = generic_ue_extended(), 1.0, True
        elif not mod and self.current.engine in {"Unity", "Source Engine 1"} and self.current.executable:
            try:
                architecture = pe_architecture(self.current.executable)
            except InstallError:
                architecture = 64
            factory = generic_unity if self.current.engine == "Unity" else generic_source
            mod, confidence, generic = factory(architecture), 1.0, True
        self.current_mod = mod
        if mod:
            quality = "Working" if mod.status == "working" else "In progress" if mod.status == "in-progress" else "Unverified"
            if generic:
                descriptions = {
                    "Unreal Engine 4/5": "No game-specific match. UE Extended is available; ShaderDeck will configure its ReShade and Unreal HDR settings automatically.",
                    "Unity": "No game-specific match. The architecture-matched generic Unity HDR add-on is available.",
                    "Source Engine 1": "No game-specific match. The Source 1 fallback uses D3D9 and disables VAC with -insecure. Set High Dynamic Range to Full in-game and do not join protected servers.",
                }
                self.renodx_description.set_label(descriptions.get(self.current.engine or "", "Generic engine fallback available."))
            elif not mod.url and mod.source_url:
                self.renodx_description.set_label(
                    f"Matched {mod.name}  •  {quality}  •  {confidence:.0%} match  •  "
                    "Download it from Source, then choose the downloaded add-on."
                )
            else:
                marker = "  •  Curated" if curated else ""
                self.renodx_description.set_label(f"Matched {mod.name}  •  {quality}  •  {confidence:.0%} match{marker}")
            installed = self.store.get(self.current.id)
            has_install = bool(installed and installed.renodx_name)
            update = bool(has_install and self._component_update_available(installed, "renodx", mod.url))
            repair = bool(has_install and self.current_health and self.current_health.needs_repair("renodx"))
            if repair:
                self.renodx_status.set_label("Repair needed")
                self.install_renodx_button.set_label("Repair add-on")
            elif update:
                self.renodx_status.set_label("Update available")
                self.install_renodx_button.set_label("Update add-on")
            elif has_install:
                nits = f" · {installed.peak_nits} nits" if installed.peak_nits is not None else ""
                self.renodx_status.set_label(f"Installed · {installed.renodx_name}{nits}")
                self.install_renodx_button.set_label("Installed")
            else:
                needs_reshade = not bool(installed and installed.reshade_version)
                self.renodx_status.set_label("Manual download" if not mod.url and mod.source_url else ("UE fallback" if generic else "Match found"))
                if not mod.url and mod.source_url:
                    self.install_renodx_button.set_label("Choose downloaded add-on…")
                else:
                    self.install_renodx_button.set_label("Install ReShade + add-on" if needs_reshade else "Install add-on")
            self.source_button.set_visible(bool(mod.source_url))
            self.source_button.set_label("Nexus" if mod.source_url and "nexusmods.com" in mod.source_url.casefold() else "Source")
            can_install = bool(
                self.current.is_ready and (mod.url or mod.source_url)
            )
            self.install_renodx_button.set_sensitive(bool(can_install and (not has_install or update or repair)))
            if mod.url:
                self._ensure_artifact_version("renodx", mod.url, self.current.id)
        else:
            self.renodx_description.set_label("No confident game-specific match was found in the current catalog.")
            self.renodx_status.set_label("No match")
            self.install_renodx_button.set_label("Install add-on")
            self.install_renodx_button.set_sensitive(False)

    def _match_luma_current(self) -> None:
        self.current_luma = None
        self.luma_source_button.set_visible(False)
        if not self.current:
            return
        mod, confidence, curated = match_manifest_luma(
            self.game_manifest, self.current, self.luma_mods,
        )
        if not self.luma_mods and not mod:
            self.luma_description.set_label("Luma catalog is unavailable. Cached data will be used when possible.")
            self.install_luma_button.set_sensitive(False)
            return
        if not curated:
            mod, confidence = match_luma(self.current.name, self.luma_mods)
        self.current_luma = mod
        installed = self.store.get(self.current.id)
        if mod:
            quality = "Working" if mod.status == "working" else "In progress" if mod.status == "in-progress" else "Unverified"
            notes = f"  •  {mod.notes}" if mod.notes else ""
            marker = "  •  Curated" if curated else ""
            self.luma_description.set_label(f"Matched {mod.name} by {mod.author}  •  {quality}  •  {confidence:.0%} match{marker}{notes}")
            has_install = bool(installed and installed.luma_name)
            update = bool(has_install and self._component_update_available(installed, "luma", mod.url))
            repair = bool(has_install and self.current_health and self.current_health.needs_repair("luma"))
            if repair:
                self.luma_status.set_label("Repair needed")
                self.install_luma_button.set_label("Repair Luma")
            elif update:
                self.luma_status.set_label("Update available")
                self.install_luma_button.set_label("Update Luma")
            elif has_install:
                self.luma_status.set_label(f"Installed · {installed.luma_name}")
                self.install_luma_button.set_label("Installed")
            else:
                self.luma_status.set_label("Match found")
                self.install_luma_button.set_label("Install Luma")
            self.luma_source_button.set_visible(bool(mod.source_url))
            self.install_luma_button.set_sensitive(bool(self.current.is_ready and mod.url and (not has_install or update or repair)))
            if mod.url:
                self._ensure_artifact_version("luma", mod.url, self.current.id)
        else:
            self.luma_description.set_label("No confident game-specific Luma match was found.")
            self.luma_status.set_label("No match")
            self.install_luma_button.set_label("Install Luma")
            self.install_luma_button.set_sensitive(False)

    def _refresh_status(self) -> None:
        if not self.current:
            return
        install = self.store.get(self.current.id)
        selected_channel = self._selected_reshade_channel()
        if install and install.reshade_version:
            repair = bool(self.current_health and self.current_health.needs_repair("reshade"))
            channel_change = install.reshade_channel != selected_channel
            nightly_update = bool(
                selected_channel == "nightly" and self.latest_nightly
                and install.reshade_channel == "nightly"
                and install.reshade_release != self.latest_nightly.release
            )
            stable_update = bool(
                selected_channel == "stable" and self.latest_reshade
                and install.reshade_channel == "stable"
                and is_newer_version(self.latest_reshade, install.reshade_version)
            )
            if repair:
                self.reshade_status.set_label("Repair needed")
                self.install_reshade_button.set_label("Repair")
                self.install_reshade_button.set_sensitive(self.current.is_ready)
            elif channel_change:
                self.reshade_status.set_label(f"Switch to {selected_channel.title()}")
                self.install_reshade_button.set_label("Switch channel")
                self.install_reshade_button.set_sensitive(self.current.is_ready)
            elif nightly_update or stable_update:
                available = self.latest_nightly.label if nightly_update else self.latest_reshade
                self.reshade_status.set_label(f"Update available · {available}")
                self.install_reshade_button.set_label("Update")
                self.install_reshade_button.set_sensitive(self.current.is_ready)
            else:
                channel = "Nightly" if install.reshade_channel == "nightly" else "Stable"
                self.reshade_status.set_label(f"Installed · {install.reshade_version} · {channel}")
                self.install_reshade_button.set_label("Installed")
                self.install_reshade_button.set_sensitive(False)
        else:
            self.reshade_status.set_label("Not installed")
            self.install_reshade_button.set_label(
                "Install Nightly" if selected_channel == "nightly" else "Install latest"
            )
            self.install_reshade_button.set_sensitive(self.current.is_ready)
        self.remove_button.set_sensitive(bool(install and install.files))
        self.remove_reshade_button.set_visible(bool(install and install.reshade_version))
        self.remove_renodx_button.set_visible(bool(install and install.renodx_name))
        self.remove_luma_button.set_visible(bool(install and install.luma_name))
        self.renodx_status.set_label(f"Installed · {install.renodx_name}" if install and install.renodx_name else "Checking catalog…")
        self.luma_status.set_label(f"Installed · {install.luma_name}" if install and install.luma_name else "Checking catalog…")
        self._match_current()
        self._match_luma_current()
        self._refresh_peak_nits()
        self._refresh_templates()
        self._refresh_backup_controls()
        self._refresh_safe_launch()

    def _ensure_latest_reshade(self) -> None:
        if self._reshade_check_started or (
            self._reshade_checked_at and time.monotonic() - self._reshade_checked_at < UPDATE_CACHE_SECONDS
        ):
            return
        self._reshade_check_started = True

        def work() -> object:
            try:
                return self.installer.latest_reshade_version()
            except Exception:
                return None

        def done(value: object) -> None:
            self._reshade_check_started = False
            self._reshade_checked_at = time.monotonic()
            self.latest_reshade = str(value) if value else None
            self._refresh_status()

        self._background(work, done, quiet=True)

    def _ensure_latest_nightly(self) -> None:
        if self._nightly_check_started or self.latest_nightly is not None:
            return
        self._nightly_check_started = True

        def work() -> object:
            try:
                return self.reshade_channels.latest_nightly()
            except Exception:
                return None

        def done(value: object) -> None:
            self._nightly_check_started = False
            if isinstance(value, NightlyBuild):
                self.latest_nightly = value
            self._refresh_status()

        self._background(work, done, quiet=True)

    def _component_update_available(self, install: object, component: str, url: str | None) -> bool:
        if not url:
            return False
        stored_url = getattr(install, f"{component}_url")
        stored_release = getattr(install, f"{component}_release")
        if stored_url and stored_url != url:
            return True
        current_release = self._artifact_versions.get(url)
        return bool(stored_release and current_release and stored_release != current_release)

    def _ensure_artifact_version(self, component: str, url: str, game_id: str) -> None:
        checked_at = self._artifact_checked_at.get(url, 0.0)
        if url in self._artifact_checks or (checked_at and time.monotonic() - checked_at < UPDATE_CACHE_SECONDS):
            return
        self._artifact_checks.add(url)

        def work() -> object:
            try:
                return remote_artifact_version(url)
            except Exception:
                return None

        def done(value: object) -> None:
            self._artifact_checks.discard(url)
            release = str(value) if value else None
            self._artifact_versions[url] = release
            self._artifact_checked_at[url] = time.monotonic()
            install = self.store.get(game_id)
            name = getattr(install, f"{component}_name", None) if install else None
            # Older ShaderDeck records did not retain their source identity. Adopt
            # the first observed version as their baseline, then compare normally.
            stored_url = getattr(install, f"{component}_url") if install else None
            stored_release = getattr(install, f"{component}_release") if install else None
            if install and name and (stored_url is None or (stored_url == url and stored_release is None)):
                setattr(install, f"{component}_url", url)
                setattr(install, f"{component}_release", release)
                self.store.save(install)
            if self.current and self.current.id == game_id:
                self._match_current()
                self._match_luma_current()

        self._background(work, done, quiet=True)

    def _set_controls(self, enabled: bool) -> None:
        if enabled:
            self._refresh_status()
            return
        self.install_reshade_button.set_sensitive(False)
        self.install_renodx_button.set_sensitive(False)
        self.install_luma_button.set_sensitive(False)
        self.peak_nits.set_sensitive(False)
        self.apply_peak_button.set_sensitive(False)
        self.apply_template_button.set_sensitive(False)
        self.restore_template_button.set_sensitive(False)
        self.export_backup_button.set_sensitive(False)
        self.restore_backup_button.set_sensitive(False)

    def _refresh_templates(self, selected: Path | None = None) -> None:
        templates = self.template_library.templates()
        self._reshade_templates = templates
        self.template_dropdown.set_model(Gtk.StringList.new(
            [path.stem for path in templates] or ["No templates saved"]
        ))
        if templates:
            index = next(
                (position for position, path in enumerate(templates) if selected and path == selected),
                0,
            )
            self.template_dropdown.set_selected(index)
        install = self.store.get(self.current.id) if self.current else None
        ready = bool(
            self.current and self.current.is_ready and install and install.reshade_version
            and not self.safe_mode.active()
        )
        self.apply_template_button.set_sensitive(bool(ready and templates))
        has_backup = bool(install and install.reshade_template_backup)
        self.restore_template_button.set_visible(has_backup)
        self.restore_template_button.set_sensitive(bool(ready and has_backup))
        if install and install.reshade_template:
            self.template_dropdown.set_tooltip_text(
                f"Applied: {install.reshade_template}. Applying another template keeps the original backup."
            )
        else:
            self.template_dropdown.set_tooltip_text(
                "Merge a reusable template into ReShade.ini while preserving unrelated settings"
            )

    def _pick_reshade_template(self) -> None:
        picker = Gtk.FileDialog(title="Import a ReShade INI template")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        ini_filter = Gtk.FileFilter(name="INI configuration files")
        ini_filter.add_pattern("*.ini")
        ini_filter.add_pattern("*.INI")
        filters.append(ini_filter)
        picker.set_filters(filters)
        picker.open(self, None, self._reshade_template_picked)

    def _reshade_template_picked(self, picker: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        try:
            selected = picker.open_finish(result).get_path()
        except GLib.Error:
            return
        if not selected:
            return
        self._import_reshade_template(Path(selected))

    def _import_reshade_template(self, selected: Path) -> None:
        try:
            imported = self.template_library.import_template(selected)
        except Exception as error:
            self._error(str(error))
            return
        self._refresh_templates(imported)
        self._toast(f"Imported {imported.stem}")

    def _apply_reshade_template(self) -> None:
        if not self.current:
            return
        templates = getattr(self, "_reshade_templates", [])
        selected = self.template_dropdown.get_selected()
        if selected >= len(templates):
            return
        try:
            self.installer.apply_reshade_template(self.current.id, templates[selected])
        except Exception as error:
            self._error(str(error))
            return
        self.current_health = None
        self._refresh_status()
        self._verify_current()
        self._toast(f"Applied {templates[selected].stem}")

    def _restore_reshade_template(self) -> None:
        if not self.current:
            return
        try:
            self.installer.restore_reshade_template(self.current.id)
        except Exception as error:
            self._error(str(error))
            return
        self.current_health = None
        self._refresh_status()
        self._verify_current()
        self._toast("Restored the pre-template ReShade configuration")

    def _refresh_backup_controls(self) -> None:
        install = self.store.get(self.current.id) if self.current else None
        managed = len(install.files) if install else 0
        safe = bool(self.safe_mode.active())
        ready = bool(self.current and self.current.is_ready and not safe)
        healthy = bool(self.current_health and self.current_health.healthy)
        self.export_backup_button.set_sensitive(bool(ready and managed and healthy))
        self.restore_backup_button.set_sensitive(ready)
        if not self.current:
            self.backup_status.set_label("Select a game")
            self.backup_description.set_label("Select a game to export or restore a backup.")
        elif safe:
            self.backup_status.set_label("Safe mode active")
            self.backup_description.set_label("Restore managed mods before exporting or restoring a backup.")
        elif managed and self.current_health and not self.current_health.healthy:
            self.backup_status.set_label("Repair required")
            self.backup_description.set_label("Repair the managed installation before exporting it. Existing backups can still be restored.")
        elif managed:
            self.backup_status.set_label(f"Ready · {managed} file{'s' if managed != 1 else ''}")
            self.backup_description.set_label("Export the current managed installation or restore a portable ShaderDeck archive.")
        else:
            self.backup_status.set_label("No managed files")
            self.backup_description.set_label("You can restore a ShaderDeck backup into this selected game.")

    def _pick_backup_destination(self) -> None:
        if not self.current:
            return
        safe_name = "".join(
            character if character.isalnum() or character in " -_" else "_"
            for character in self.current.name
        ).strip() or "ShaderDeck"
        picker = Gtk.FileDialog(title="Export ShaderDeck backup")
        picker.set_initial_name(f"{safe_name}.shaderdeck.zip")
        picker.save(self, None, self._backup_destination_picked)

    def _backup_destination_picked(self, picker: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        try:
            selected = picker.save_finish(result).get_path()
        except GLib.Error:
            return
        if not selected or not self.current:
            return
        destination = Path(selected)
        if destination.suffix.casefold() != ".zip":
            destination = destination.with_name(f"{destination.name}.shaderdeck.zip")
        game = self.current
        self.export_backup_button.set_sensitive(False)
        self.restore_backup_button.set_sensitive(False)

        def done(value: object) -> None:
            if not isinstance(value, BackupSummary):
                return
            self._refresh_backup_controls()
            self._toast(f"Exported {value.files} managed files")

        self._background(lambda: self.backups.export(game, destination), done)

    def _pick_backup_source(self) -> None:
        picker = Gtk.FileDialog(title="Restore a ShaderDeck backup")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        backup_filter = Gtk.FileFilter(name="ShaderDeck backups")
        backup_filter.add_pattern("*.shaderdeck.zip")
        backup_filter.add_pattern("*.zip")
        filters.append(backup_filter)
        picker.set_filters(filters)
        picker.open(self, None, self._backup_source_picked)

    def _backup_source_picked(self, picker: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        try:
            selected = picker.open_finish(result).get_path()
        except GLib.Error:
            return
        if not selected or not self.current:
            return
        source = Path(selected)
        self._confirm_backup_restore(source)

    def _confirm_backup_restore(self, source: Path) -> None:
        if not self.current:
            return
        try:
            summary = self.backups.inspect(source)
        except Exception as error:
            self._error(str(error))
            return
        components = ", ".join(component.title() for component in summary.components)
        different = (
            f" This archive was exported from {summary.game_name}; verify that it is compatible."
            if summary.game_name != self.current.name else ""
        )
        dialog = Adw.AlertDialog(
            heading=f"Restore {summary.files} managed files?",
            body=(
                f"Components: {components}. Existing unmanaged or modified targets will receive timestamped backups."
                f"{different}"
            ),
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("restore", "Restore backup")
        dialog.set_response_appearance("restore", Adw.ResponseAppearance.SUGGESTED)
        dialog.choose(
            self, None,
            lambda prompt, response: self._restore_backup_response(
                prompt.choose_finish(response), source,
            ),
        )

    def _restore_backup_response(self, response: str, source: Path) -> None:
        if response != "restore" or not self.current:
            return
        game = self.current
        self.export_backup_button.set_sensitive(False)
        self.restore_backup_button.set_sensitive(False)

        def done(value: object) -> None:
            if not isinstance(value, BackupSummary):
                return
            self.current_health = None
            self._refresh_status()
            self._verify_current()
            self._check_update_all(interactive=False)
            self._toast(f"Restored {value.files} managed files")

        self._background(lambda: self.backups.restore(game, source), done)

    def _refresh_peak_nits(self) -> None:
        if not self.current:
            self.peak_nits.set_sensitive(False)
            self.apply_peak_button.set_sensitive(False)
            return
        install = self.store.get(self.current.id)
        enabled = bool(install and install.renodx_name and self.current.is_ready)
        if install and install.peak_nits is not None:
            self.peak_nits.set_value(install.peak_nits)
        else:
            self.peak_nits.set_value(1000)
        self.peak_nits.set_sensitive(enabled)
        self.apply_peak_button.set_sensitive(enabled)

    def _apply_peak_nits(self) -> None:
        if not self.current:
            return
        try:
            value = self.peak_nits.get_value_as_int()
            self.installer.set_peak_nits(self.current.id, value)
        except Exception as error:
            self._error(str(error))
            return
        self.current_health = None
        self._refresh_status()
        self._verify_current()
        self._toast(f"Peak brightness set to {value} nits")

    def _confirm_install(self, component: str, local_file: Path | None = None) -> None:
        source_warning = ""
        if component == "renodx" and self._is_source_fallback(self.current_mod):
            source_warning = (
                " Source Engine HDR requires -insecure to disable VAC. ShaderDeck will add it for Steam; "
                "do not join VAC-protected servers while this add-on is installed."
            )
        dialog = Adw.AlertDialog(
            heading="Use only with games you trust",
            body=(
                "ReShade add-ons, RenoDX, and Luma can trigger anti-cheat. Do not install them into protected multiplayer games. "
                "When RenoDX needs ReShade, ShaderDeck will install it first."
                + source_warning
            ),
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("continue", "Continue")
        dialog.set_response_appearance("continue", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("cancel")
        dialog.choose(
            self, None,
            lambda dlg, result: self._after_install_warning(
                dlg.choose_finish(result), component, local_file,
            ),
        )

    def _after_install_warning(
        self, response: str, component: str, local_file: Path | None = None,
    ) -> None:
        if response != "continue" or not self.current:
            return
        self._run_install(component, allow_backup=False, local_file=local_file)

    def _install_reshade_channel(
        self, game: Game, proxy: str, channel: str, allow_backup: bool,
    ) -> object:
        existing = self.store.get(game.id)
        _old_proxy, target_dir = installed_reshade_target(existing) if existing else (proxy, None)
        if channel == "stable":
            return self.installer.install_reshade(
                game, proxy, allow_backup, version=self.latest_reshade,
                target_dir=target_dir,
            )
        build = self.reshade_channels.latest_nightly()
        architecture = pe_architecture(game.executable)  # type: ignore[arg-type]
        archive = self.reshade_channels.download_nightly(build, architecture, cache_dir())
        with tempfile.TemporaryDirectory(prefix="shaderdeck-nightly-") as temporary:
            source = self.reshade_channels.extract_dll(
                archive, architecture, Path(temporary) / f"ReShade{architecture}.dll",
            )
            result = self.installer.install_reshade_dll(
                game, source, proxy, build.label, "nightly", build.release,
                allow_backup, target_dir,
            )
        self.latest_nightly = build
        return result

    def _run_install(
        self, component: str, allow_backup: bool, local_file: Path | None = None,
    ) -> None:
        game = self.current
        if not game:
            return
        self._set_controls(False)
        proxies = [proxy for _label, proxy in API_CHOICES]
        proxy = proxies[self.api.get_selected()]
        renodx_mod = self.current_mod
        luma_mod = self.current_luma
        installed = self.store.get(game.id)
        reshade_channel = self._selected_reshade_channel()
        needs_reshade = bool(component == "renodx" and (not installed or not installed.reshade_version))
        self._toast("Installing ReShade and RenoDX…" if needs_reshade else f"Installing {component}…")

        def work() -> object:
            if component == "reshade":
                return self._install_reshade_channel(
                    game, proxy, reshade_channel, allow_backup,
                )
            if not renodx_mod:
                if component == "renodx":
                    raise InstallError("No RenoDX match is selected")
            if component == "renodx":
                release = self._artifact_versions.get(renodx_mod.url or "")
                selected_proxy = "d3d9.dll" if self._is_source_fallback(renodx_mod) else proxy
                if needs_reshade:
                    self._install_reshade_channel(
                        game, selected_proxy, reshade_channel, allow_backup,
                    )
                return self.installer.install_renodx_setup(
                    game, renodx_mod, selected_proxy, allow_backup, release, local_file,
                )
            if not luma_mod:
                raise InstallError("No Luma match is selected")
            release = self._artifact_versions.get(luma_mod.url or "")
            return self.installer.install_luma(game, luma_mod, allow_backup, release)

        def done(_value: object) -> None:
            launch_warning = None
            if component == "renodx" and self._is_source_fallback(renodx_mod):
                if game.store.casefold() == "steam" and game.app_id:
                    try:
                        self.launch_options.apply(game, "d3d9.dll", ("-insecure",))
                    except Exception as error:
                        launch_warning = f"Source add-on installed, but Steam options need attention: {error}"
                else:
                    launch_warning = "Source add-on installed. Add -insecure in your launcher and do not join protected servers."
            self._set_controls(True)
            self._refresh_status()
            self._refresh_launch_options()
            self._verify_current()
            self._check_update_all(interactive=False)
            self._toast(launch_warning or ("ReShade and RenoDX installed" if needs_reshade else f"{component.title()} installed"))

        def run() -> None:
            try:
                result = work()
                GLib.idle_add(done, result)
            except FileConflict as conflict:
                GLib.idle_add(self._show_conflict, component, conflict.path, local_file)
            except Exception as error:
                GLib.idle_add(self._error, str(error))
        threading.Thread(target=run, daemon=True).start()

    def _show_conflict(
        self, component: str, path: Path, local_file: Path | None = None,
    ) -> None:
        self._set_controls(True)
        dialog = Adw.AlertDialog(
            heading=f"{path.name} already exists",
            body="ShaderDeck did not create this file. It can make a timestamped backup before installing, and restore that backup when you remove the component.",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("backup", "Back up and continue")
        dialog.set_response_appearance("backup", Adw.ResponseAppearance.SUGGESTED)
        dialog.choose(
            self, None,
            lambda dlg, result: self._run_install(component, True, local_file)
            if dlg.choose_finish(result) == "backup" else None,
        )

    def _confirm_remove(self, *_: object) -> None:
        if not self.current:
            return
        dialog = Adw.AlertDialog(
            heading="Remove managed files?",
            body="Only files installed by ShaderDeck will be removed. Any backups it created will be restored.",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("remove", "Remove")
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.choose(self, None, self._remove_response)

    def _confirm_component_remove(self, component: str) -> None:
        if not self.current:
            return
        names = {"reshade": "ReShade", "renodx": "RenoDX", "luma": "Luma"}
        name = names[component]
        if component == "reshade":
            body = (
                "Removing ReShade also removes ShaderDeck-managed RenoDX and Luma files because they may depend on its loader. "
                "Only unchanged managed files are removed, and backups are restored."
            )
        else:
            body = f"Only unchanged {name} files managed by ShaderDeck will be removed. ReShade and other components stay installed."
        dialog = Adw.AlertDialog(heading=f"Remove {name}?", body=body)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("remove", f"Remove {name}")
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.choose(
            self, None,
            lambda dlg, result: self._component_remove_response(dlg, result, component),
        )

    def _component_remove_response(
        self, dialog: Adw.AlertDialog, result: Gio.AsyncResult, component: str,
    ) -> None:
        if dialog.choose_finish(result) != "remove" or not self.current:
            return
        installed = self.store.get(self.current.id)
        source_removal = bool(
            component in {"renodx", "reshade"} and installed
            and "Source Engine (generic" in (installed.renodx_name or "")
        )
        self.installer.remove_component(self.current.id, component)
        launch_error = None
        if source_removal and self.current.store.casefold() == "steam":
            try:
                if component == "renodx":
                    self.launch_options.apply(self.current, "d3d9.dll")
                else:
                    self.launch_options.remove(self.current)
            except Exception as error:
                launch_error = str(error)
        self.current_health = None
        self._refresh_status()
        self._refresh_launch_options()
        self._verify_current()
        self._check_update_all(interactive=False)
        self._toast(
            f"{component.title()} removed"
            if not launch_error else f"Files removed, but Steam options need attention: {launch_error}"
        )

    def _remove_response(self, dialog: Adw.AlertDialog, result: Gio.AsyncResult) -> None:
        if dialog.choose_finish(result) == "remove" and self.current:
            installed = self.store.get(self.current.id)
            source_installed = bool(
                installed and "Source Engine (generic" in (installed.renodx_name or "")
            )
            self.installer.uninstall(self.current.id)
            if source_installed and self.current.store.casefold() == "steam":
                try:
                    self.launch_options.remove(self.current)
                except Exception as error:
                    self._error(f"Managed files were removed, but Steam options need attention: {error}")
            self._refresh_status()
            self._refresh_launch_options()
            self._verify_current()
            self._check_update_all(interactive=False)
            self._toast("Managed files removed")

    def _renodx_clicked(self, *_: object) -> None:
        if not self.current_mod:
            return
        if self.current_mod.url:
            self._confirm_install("renodx")
            return
        picker = Gtk.FileDialog(title="Choose the downloaded RenoDX add-on")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        addon_filter = Gtk.FileFilter(name="RenoDX add-ons")
        addon_filter.add_pattern("*.addon")
        addon_filter.add_pattern("*.addon32")
        addon_filter.add_pattern("*.addon64")
        addon_filter.add_pattern("*.zip")
        filters.append(addon_filter)
        picker.set_filters(filters)
        picker.open(self, None, self._renodx_file_picked)

    def _renodx_file_picked(self, picker: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        try:
            selected = picker.open_finish(result).get_path()
        except GLib.Error:
            return
        if selected:
            self._confirm_install("renodx", Path(selected))

    def _pick_executable(self, *_: object) -> None:
        picker = Gtk.FileDialog(title="Choose a Windows game executable")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        file_filter = Gtk.FileFilter(name="Windows executables")
        file_filter.add_pattern("*.exe")
        filters.append(file_filter)
        picker.set_filters(filters)
        picker.open(self, None, self._executable_picked)

    def _executable_picked(self, picker: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        try:
            path = picker.open_finish(result).get_path()
        except GLib.Error:
            return
        if not path:
            return
        self._add_custom_executable(Path(path))

    def _add_custom_executable(self, executable: Path) -> None:
        try:
            pe_architecture(executable)
        except (OSError, InstallError) as error:
            self._error(f"{executable.name} is not a supported Windows game executable: {error}")
            return
        game_id = f"custom:{executable}"
        if any(game.id == game_id for game in self.games):
            self._toast(f"{executable.stem} is already in the game library")
            return
        game = Game(
            id=game_id, name=executable.stem, store="Custom",
            install_dir=executable.parent, executable=executable,
            executables=find_windows_executables(executable.parent),
        )
        if executable not in game.executables:
            game.executables.insert(0, executable)
        game.engine = detect_engine(game.install_dir, game.executables)
        self.games.append(game)
        self.games.sort(key=lambda item: item.name.casefold())
        self._save_custom_games()
        self._fill_game_list()
        self._toast(f"Added {game.name}")

    def _open_mod_source(self, *_: object) -> None:
        if self.current_mod and self.current_mod.source_url:
            webbrowser.open(self.current_mod.source_url)

    def _open_luma_source(self, *_: object) -> None:
        if self.current_luma and self.current_luma.source_url:
            webbrowser.open(self.current_luma.source_url)

    def _load_artwork(self, url: str, picture: Gtk.Picture, game_id: str | None = None) -> None:
        def done(value: object) -> None:
            if game_id is not None and (not self.current or self.current.id != game_id):
                return
            picture.set_filename(str(value))
        self._background(lambda: self.artwork.fetch(url), done, quiet=True)

    def _toast(self, message: str) -> None:
        self.toasts.add_toast(Adw.Toast(title=message, timeout=3))

    def _error(self, message: str) -> None:
        if hasattr(self, "update_all_button"):
            self._update_all_busy = False
            self.update_all_button.set_label("Update All")
            self._refresh_update_all()
        self._set_controls(bool(self.current and self.current.is_ready))
        self._match_current()
        self._match_luma_current()
        dialog = Adw.AlertDialog(heading="ShaderDeck couldn’t complete that action", body=message)
        dialog.add_response("ok", "OK")
        dialog.present(self)


class ShaderDeckApplication(Adw.Application):
    def __init__(self):
        super().__init__(application_id="io.github.shaderdeck.ShaderDeck", flags=Gio.ApplicationFlags.DEFAULT_FLAGS)

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )

    def do_activate(self) -> None:
        window = self.props.active_window or ShaderDeckWindow(self)
        window.present()


def main() -> int:
    return ShaderDeckApplication().run(None)


if __name__ == "__main__":
    raise SystemExit(main())
