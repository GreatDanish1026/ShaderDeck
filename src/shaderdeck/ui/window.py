"""Main window: library sidebar, game page, updates, safe launch and imports."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Callable

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from .. import __version__
from ..discovery import detect_engine, discover_games, find_windows_executables
from ..drop_imports import (
    GAME_EXECUTABLE, RENODX_PACKAGE, RESHADE_TEMPLATE, SHADERDECK_BACKUP, classify_dropped_file,
)
from ..installer import InstallError, is_newer_version, pe_architecture, remote_artifact_version
from ..limiters import limiter_for
from .. import app_updates, hdr, history, neural, nexus, optiscaler, progress, reframework
from ..downloads import downloads_dir
from ..manifest import GameManifest
from ..models import Game, LumaMod, RenoDxMod
from ..reshade_channels import NightlyBuild
from ..host import running_names
from ..safe_launch import SafeLaunchError, can_launch, game_process_running, launch_command, launch_uri
from ..services import Services
from ..shaders import PACKS_BY_ID
from ..updates import artifact_update_state, installed_reshade_target, resolve_luma, resolve_renodx
from .application import sandboxed
from .game_page import (
    GamePage, install_asi, install_limiter, install_optiscaler, install_reframework, install_reshade_channel,
)
from .library import Library
from .mod_browser import ModBrowser
from .state import CACHE_SECONDS, AppState, PendingUpdate
from .widgets import button, confirm, message, open_file, open_uri, run_in_background


class ShaderDeckWindow(Adw.ApplicationWindow):
    def __init__(self, application: Adw.Application, services: Services | None = None):
        super().__init__(application=application, title="ShaderDeck Sandbox" if sandboxed() else "ShaderDeck")
        self.set_default_size(1180, 780)
        self.set_size_request(360, 480)
        self.services = services or Services()
        self.state = AppState()
        self._busy_count = 0
        self._versions_checked = 0.0
        self._artifact_checks: set[str] = set()
        self._catalog_checked = 0.0
        self._safe_stop = threading.Event()
        self._build()
        self._shortcuts()
        self.scan()
        self.ensure_catalogs()
        run_in_background(self.services.manifests.fetch, self._manifest_loaded)
        run_in_background(self.services.rules.fetch, self._rules_loaded)
        self._resume_safe_session()
        self.check_app_update()

    # -- ShaderDeck's own updates -----------------------------------------------------
    def check_app_update(self, force: bool = False, then=None) -> None:
        """Once a day at startup (and from Preferences): a banner when a newer ShaderDeck is out.

        then(result): the release, None when up to date, or the exception when GitHub couldn't be reached."""
        settings = self.services.settings
        if not force and not settings.check_app_updates:
            return

        def work() -> object:
            # install_kind runs a host command: here in the background, never on the main thread.
            if app_updates.install_kind() == app_updates.FLATHUB:
                return None
            return self.services.app_updates.check(force=force)

        def done(value: object) -> None:
            release: app_updates.AppRelease | None = value  # type: ignore[assignment]
            self.app_release = release
            # A skipped version stays hidden, Check Now included (its toast still mentions it).
            skipped = release is not None and release.version == settings.skipped_app_version
            self.app_banner.set_title(f"ShaderDeck {release.version} is available" if release else "")
            self.app_banner.set_revealed(bool(release) and not skipped)
            if then:
                then(release)

        run_in_background(work, done, lambda error: then(error) if then else None)

    def show_app_update(self) -> None:
        release = self.app_release
        if not release:
            return
        # Known by now (the check that found the release asked in the background), so this doesn't block.
        body = (release.notes + "\n\n" if release.notes else "") + app_updates.how_to_update(app_updates.install_kind())
        dialog = Adw.AlertDialog(heading=f"ShaderDeck {release.version}",
                                 body=f"You have version {__version__}.\n\n{body}")
        dialog.add_response("skip", "Skip This Version")
        dialog.add_response("later", "Later")
        dialog.add_response("open", "Open Release Page")
        dialog.set_response_appearance("open", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("open")
        dialog.set_close_response("later")

        def respond(alert: Adw.AlertDialog, result: Gio.AsyncResult) -> None:
            response = alert.choose_finish(result)
            if response == "open":
                open_uri(release.page)
            elif response == "skip":
                self.services.settings.skipped_app_version = release.version
                self.app_banner.set_revealed(False)
            elif response == "later":
                self.app_banner.set_revealed(False)  # back at the next start

        dialog.choose(self, None, respond)

    # -- Layout -------------------------------------------------------------------
    def _build(self) -> None:
        self.toasts = Adw.ToastOverlay()
        self.split = Adw.NavigationSplitView(min_sidebar_width=280, max_sidebar_width=360)

        # Sidebar
        sidebar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="ShaderDeck",
                                                subtitle="Sandbox · fake games" if sandboxed() else ""))
        header.pack_start(button("", self.pick_executable, icon="list-add-symbolic", flat=True,
                                 tooltip="Add a game executable"))
        menu = Gio.Menu()
        section = Gio.Menu()
        section.append("Rescan Libraries", "win.rescan")
        section.append("Check for Updates", "win.check-updates")
        section.append("Browse Mods", "win.browse")
        menu.append_section(None, section)
        about = Gio.Menu()
        about.append("Preferences", "win.preferences")
        about.append("Keyboard Shortcuts", "win.show-help-overlay")
        about.append("About ShaderDeck", "win.about")
        menu.append_section(None, about)
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                       tooltip_text="Main menu", primary=True))
        sidebar.add_top_bar(header)
        self.update_banner = Adw.Banner(use_markup=False, button_label="Update All")
        self.update_banner.connect("button-clicked", lambda *_: self.update_all())
        sidebar.add_top_bar(self.update_banner)
        self.library = Library(self, self._game_selected)
        sidebar.set_content(self.library)
        self.split.set_sidebar(Adw.NavigationPage(title="ShaderDeck", child=sidebar, tag="library"))

        # Content
        content = Adw.ToolbarView()
        content_header = Adw.HeaderBar()
        self.content_title = Adw.WindowTitle(title="")
        content_header.set_title_widget(self.content_title)
        self.busy_spinner = Adw.Spinner(visible=False)
        content_header.pack_end(button("Browse Mods", self.show_mod_browser, flat=True,
                                       tooltip="Search every RenoDX and Luma mod"))
        content_header.pack_end(self.busy_spinner)
        content.add_top_bar(content_header)
        self.safe_banner = Adw.Banner(use_markup=False, button_label="Restore Mods")
        self.safe_banner.connect("button-clicked", lambda *_: self.restore_safe_mode())
        content.add_top_bar(self.safe_banner)
        self.app_banner = Adw.Banner(use_markup=False, button_label="Details")
        self.app_banner.connect("button-clicked", lambda *_: self.show_app_update())
        content.add_top_bar(self.app_banner)
        self.app_release: app_updates.AppRelease | None = None

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        empty = Adw.StatusPage(
            icon_name="applications-graphics-symbolic", title="Choose a Game",
            description="Pick a game from your library to install ReShade, RenoDX, Luma and shader packs.\n"
                        "You can also drop an add-on, INI template, backup or game executable here.",
        )
        self.stack.add_named(empty, "empty")
        self.page = GamePage(self)
        self.stack.add_named(self.page, "game")
        content.set_content(self.stack)
        self.content_page = Adw.NavigationPage(title="Game", child=content, tag="game")
        self.split.set_content(self.content_page)

        self.toasts.set_child(self.split)
        self.set_content(self.toasts)

        breakpoint = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 720sp"))
        breakpoint.add_setter(self.split, "collapsed", True)
        self.add_breakpoint(breakpoint)

        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.connect("enter", lambda *_: (self.toasts.add_css_class("drop-ready"), Gdk.DragAction.COPY)[1])
        drop.connect("leave", lambda *_: self.toasts.remove_css_class("drop-ready"))
        drop.connect("drop", self._dropped)
        self.add_controller(drop)
        self.state.listen(self._state_changed)
        self._refresh_safe_banner()

    def _shortcuts(self) -> None:
        for name, callback, accels in (
            ("rescan", self.scan, ["F5", "<Control>r"]),
            ("check-updates", lambda: self.check_updates(interactive=True), []),
            ("browse", self.show_mod_browser, ["<Control>b"]),
            ("search", lambda: self.library.search.grab_focus(), ["<Control>f"]),
            ("add-game", self.pick_executable, ["<Control>o"]),
            ("preferences", self.show_preferences, ["<Control>comma"]),
            ("about", self.show_about, []),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _action, _param, callback=callback: callback())
            self.add_action(action)
            if accels:
                self.get_application().set_accels_for_action(f"win.{name}", accels)
        self.get_application().set_accels_for_action("window.close", ["<Control>w"])
        overlay = Gtk.Builder.new_from_string(SHORTCUTS_UI, -1).get_object("help_overlay")
        self.set_help_overlay(overlay)

    def show_preferences(self) -> None:
        from .preferences import PreferencesDialog

        PreferencesDialog(self).present(self)

    def show_about(self) -> None:
        about = Adw.AboutDialog(
            application_name="ShaderDeck", application_icon="io.github.GreatDanish1026.ShaderDeck",
            version=__version__, developer_name="ShaderDeck contributors",
            comments="Install ReShade, RenoDX, Luma and shader packs into Windows games on Linux.",
            website="https://github.com/GreatDanish1026/ShaderDeck",
            issue_url="https://github.com/GreatDanish1026/ShaderDeck/issues",
            license_type=Gtk.License.GPL_3_0,
        )
        about.add_credit_section("Compatibility data", [
            "RHI by RankFTW https://github.com/RankFTW/RHI",
            "RenoDX databases by Scrungus https://github.com/RankFTW/rhi-repo",
        ])
        about.add_credit_section("Neural rendering", [
            "DLSSNR Linux by NapXDD https://github.com/NapXDD/addon-dlssnr-linux",
        ])
        about.add_acknowledgement_section("Thanks to", ["RHI's testers", "The RenoDX and Luma communities"])
        about.add_legal_section(
            "RHI game manifest", "RankFTW and RHI contributors", Gtk.License.GPL_3_0, None,
        )
        about.present(self)

    # -- Nexus Mods links ---------------------------------------------------------
    def handle_nxm(self, uri: str) -> None:
        """A "Mod Manager Download" link: save the file to Downloads.

        The RenoDX row watching for this mod then offers to install it; otherwise it just stays there."""
        link = nexus.parse_nxm(uri)
        if not link:
            self.error("This Nexus Mods link isn't one ShaderDeck understands.")
            return
        service = self.services.nexus
        if not service.client():
            confirm(self, "Add your Nexus Mods API key",
                    "ShaderDeck needs your personal API key to download from Nexus Mods. Add it in "
                    "Preferences, then click Mod Manager Download again.",
                    "Open Preferences", self.show_preferences)
            return
        if link.expired:
            self.error("This download link has expired. Click Mod Manager Download on Nexus Mods again.")
            return
        self.set_busy(True, "Downloading from Nexus Mods…")
        reporter = self.progress_reporter()
        folder = downloads_dir()

        def work() -> object:
            with progress.reporting(reporter):
                return service.download_nxm(link, folder)

        def done(value: object) -> None:
            self.set_busy(False)
            path: Path = value  # type: ignore[assignment]
            row = self.page.renodx_row
            if row.watching_for(link.domain, link.mod_id):
                row.found_download(path)
            else:
                self.toast(f"Saved {path.name} to {folder.name}")

        def failed(error: BaseException) -> None:
            self.set_busy(False)
            self.error(str(error))

        run_in_background(work, done, failed)

    # -- Feedback ------------------------------------------------------------------
    def toast(self, text: str) -> None:
        self._last_toast = Adw.Toast(title=text, timeout=4, use_markup=False)
        self.toasts.add_toast(self._last_toast)

    def error(self, text: str) -> None:
        message(self, "That didn't work", text)

    def set_busy(self, busy: bool, text: str | None = None) -> None:
        self._busy_count = max(0, self._busy_count + (1 if busy else -1))
        self.busy_spinner.set_visible(self._busy_count > 0)
        if busy and text:
            self.busy_spinner.set_tooltip_text(text)
            self._dismiss_busy_toast()
            # An earlier result ("ReShade installed") would otherwise hold the progress back in the queue.
            last = getattr(self, "_last_toast", None)
            if last:
                last.dismiss()
                self._last_toast = None
            # Stays while the work runs, so the result toast isn't queued behind a stale "Installing…".
            self._busy_toast = Adw.Toast(title=text, timeout=0, use_markup=False)
            self.toasts.add_toast(self._busy_toast)
        elif self._busy_count == 0:
            self._dismiss_busy_toast()

    def display_peak(self) -> tuple[int, str] | None:
        """The display's peak brightness and where it came from (KDE or EDID), read once a session."""
        if not hasattr(self, "_display_peak"):
            self._display_peak = hdr.display_peak_nits()
        return self._display_peak

    def progress_reporter(self, prefix: str = "") -> Callable[[str], None]:
        """For progress.reporting() on a worker thread: shows each step in the busy toast."""
        def show(text: str) -> bool:
            toast = getattr(self, "_busy_toast", None)
            if toast:
                toast.set_title(prefix + text)
            self.busy_spinner.set_tooltip_text(prefix + text)
            return False

        return lambda text: GLib.idle_add(show, text)

    def _dismiss_busy_toast(self) -> None:
        toast = getattr(self, "_busy_toast", None)
        if toast:
            toast.dismiss()
            self._busy_toast = None

    def load_artwork(self, url: str, picture: Gtk.Picture, still_wanted: Callable[[], bool] | None = None) -> None:
        def done(value: object) -> None:
            if still_wanted and not still_wanted():
                return
            try:
                picture.set_paintable(Gdk.Texture.new_from_filename(str(value)))
            except GLib.Error:
                pass

        run_in_background(lambda: self.services.artwork.fetch(url), done)

    def _state_changed(self, what: str) -> None:
        if what == "catalogs":
            self.page.catalogs_changed()
        elif what in ("manifest", "rules"):
            if what == "rules":
                self.library.refresh_rows()  # the blacklist may have changed
            # Rules can change the recommendation (proxy, executable) as well as the match.
            self.page.manifest_changed()
        elif what == "updates":
            self.library.refresh_rows()
            self._refresh_update_banner()
            self.page.refresh()
        elif what == "versions":
            self.page.refresh()

    # -- Library -------------------------------------------------------------------
    def scan(self) -> None:
        self.library.set_loading()
        run_in_background(lambda: discover_games() + self._load_custom_games(), self._games_loaded,
                          lambda error: self.error(f"Scanning failed: {error}"))

    def _games_loaded(self, value: object) -> None:
        games = sorted(value, key=lambda game: game.name.casefold())  # type: ignore[arg-type]
        self.state.games = games
        self.state.scanning = False
        self.library.set_games(games)
        if any(game.id in self.services.store.all() for game in games):
            self.check_updates(interactive=False)

    def _custom_path(self) -> Path:
        return self.services.data / "custom-games.json"

    def _load_custom_games(self) -> list[Game]:
        try:
            values = json.loads(self._custom_path().read_text())
        except (OSError, ValueError):
            return []
        games = []
        for value in values:
            executable = Path(value.get("executable", ""))
            if executable.is_file():
                games.append(self._custom_game(executable, value.get("name")))
        return games

    @staticmethod
    def _custom_game(executable: Path, name: str | None = None) -> Game:
        executables = find_windows_executables(executable.parent)
        if executable not in executables:
            executables.insert(0, executable)
        return Game(
            id=f"custom:{executable}", name=name or executable.stem, store="Custom",
            install_dir=executable.parent, executable=executable, executables=executables,
            engine=detect_engine(executable.parent, executables),
        )

    def _save_custom_games(self) -> None:
        values = [{"name": game.name, "executable": str(game.executable)}
                  for game in self.state.games if game.store == "Custom" and game.executable]
        path = self._custom_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(values, indent=2))

    def pick_executable(self) -> None:
        open_file(self, "Choose a Windows game executable", "Windows executables", ("*.exe", "*.EXE"),
                  self.add_custom_executable)

    def add_custom_executable(self, executable: Path) -> None:
        try:
            pe_architecture(executable)
        except (OSError, InstallError) as error:
            self.error(f"{executable.name} is not a Windows game executable: {error}")
            return
        game_id = f"custom:{executable}"
        if any(game.id == game_id for game in self.state.games):
            self.library.select(game_id)
            self.toast(f"{executable.stem} is already in the library")
            return
        game = self._custom_game(executable)
        self.state.games.append(game)
        self.state.games.sort(key=lambda item: item.name.casefold())
        self._save_custom_games()
        self.library.set_games(self.state.games)
        self.library.select(game_id)
        self.toast(f"Added {game.name}")

    def _game_selected(self, game: Game) -> None:
        self.content_page.set_title(game.name)
        self.stack.set_visible_child_name("game")
        self.page.set_game(game)
        self.split.set_show_content(True)
        self.ensure_catalogs()

    # -- Remote data -----------------------------------------------------------------
    def ensure_catalogs(self) -> None:
        now = time.monotonic()
        if self._catalog_checked and now - self._catalog_checked < CACHE_SECONDS:
            return
        self._catalog_checked = now

        def renodx(value: object) -> None:
            self.state.raw_mods = list(value)  # type: ignore[arg-type]
            self._merge_mods()
            self.state.renodx_loaded = True
            self.state.changed("catalogs")

        def luma(value: object) -> None:
            self.state.luma_mods = list(value)  # type: ignore[arg-type]
            self.state.luma_loaded = True
            self.state.changed("catalogs")

        def failed(kind: str) -> Callable[[BaseException], None]:
            def handler(_error: BaseException) -> None:
                if kind == "renodx":
                    self._merge_mods()  # the RHI database still offers mods offline
                setattr(self.state, f"{kind}_loaded", True)
                self.state.changed("catalogs")
            return handler

        run_in_background(self.services.catalog.fetch, renodx, failed("renodx"))
        run_in_background(self.services.catalog.fetch_luma, luma, failed("luma"))

    def _manifest_loaded(self, value: object) -> None:
        if isinstance(value, GameManifest):
            self.state.manifest = value
            self.state.changed("manifest")

    def _rules_loaded(self, _value: object) -> None:
        self._merge_mods()
        self.state.changed("rules")

    def _merge_mods(self) -> None:
        """Views use the wiki catalog merged with the RHI RenoDX database."""
        self.state.mods = self.services.rules.current.merge_renodx(self.state.raw_mods)

    def ensure_versions(self) -> None:
        now = time.monotonic()
        if self._versions_checked and now - self._versions_checked < CACHE_SECONDS:
            return
        self._versions_checked = now

        def stable(value: object) -> None:
            self.state.latest_reshade = str(value) if value else None
            self.state.changed("versions")

        def nightly(value: object) -> None:
            if isinstance(value, NightlyBuild):
                self.state.latest_nightly = value
                self.state.changed("versions")

        run_in_background(self.services.installer.latest_reshade_version, stable)
        run_in_background(self.services.reshade_channels.latest_nightly, nightly)

    def ensure_artifact_version(self, url: str, game_id: str, component: str) -> None:
        if url in self._artifact_checks or self.state.artifact_fresh(url):
            return
        self._artifact_checks.add(url)

        def done(value: object) -> None:
            self._artifact_checks.discard(url)
            release = str(value) if value else None
            self.state.artifact_versions[url] = release
            self.state.artifact_checked[url] = time.monotonic()
            install = self.services.store.get(game_id)
            name = getattr(install, f"{component}_name", None) if install else None
            stored_url = getattr(install, f"{component}_url") if install else None
            stored_release = getattr(install, f"{component}_release") if install else None
            # Older records did not keep their source identity; adopt a baseline.
            if install and name and release and (stored_url is None or (stored_url == url and stored_release is None)):
                self.services.store.update(game_id, lambda current: (
                    setattr(current, f"{component}_url", url), setattr(current, f"{component}_release", release)))
            self.state.changed("versions")

        def failed(_error: BaseException) -> None:
            self._artifact_checks.discard(url)
            self.state.artifact_checked[url] = time.monotonic()

        run_in_background(lambda: remote_artifact_version(url), done, failed)

    # -- Update All -------------------------------------------------------------------
    def check_updates(self, interactive: bool = True) -> None:
        if self.state.update_check_running:
            return
        if self.services.safe_mode.active():
            if interactive:
                self.error("Restore the game that is running without mods before updating.")
            return
        self.state.update_check_running = True
        if interactive:
            self.toast("Checking managed games for updates…")
        services = self.services
        games = {game.id: game for game in self.state.games}
        manifest, raw_mods, luma_mods = self.state.manifest, list(self.state.raw_mods), list(self.state.luma_mods)
        rules = services.rules.current
        latest_reshade, latest_nightly = self.state.latest_reshade, self.state.latest_nightly
        nvidia = self.state.nvidia_gpu

        def work() -> object:
            notes: list[str] = []
            nonlocal manifest, raw_mods, luma_mods, rules, latest_reshade, latest_nightly
            for attribute, fetch, label in (
                ("manifest", services.manifests.fetch, "compatibility data"),
                ("rules", services.rules.fetch, "RHI compatibility rules"),
                ("raw_mods", services.catalog.fetch, "RenoDX catalog"),
                ("luma_mods", services.catalog.fetch_luma, "Luma catalog"),
                ("latest_reshade", services.installer.latest_reshade_version, "ReShade version"),
            ):
                try:
                    value = fetch()
                except Exception:  # noqa: BLE001
                    notes.append(f"Could not refresh the {label}")
                    continue
                if attribute == "manifest":
                    manifest = value
                elif attribute == "rules":
                    rules = value
                elif attribute == "raw_mods":
                    raw_mods = value
                elif attribute == "luma_mods":
                    luma_mods = value
                else:
                    latest_reshade = value
            mods = rules.merge_renodx(raw_mods)
            installs = services.store.all()
            if any(install.reshade_channel == "nightly" for install in installs.values()):
                try:
                    latest_nightly = services.reshade_channels.latest_nightly()
                except Exception:  # noqa: BLE001
                    notes.append("Could not refresh ReShade Nightly")
            updates: list[PendingUpdate] = []
            releases: dict[str, str | None] = {}
            for game_id, install in installs.items():
                game = games.get(game_id)
                if not game or not game.is_ready:
                    continue
                if services.installer.verify(game_id).issues:
                    notes.append(f"{game.name}: repair needed before updating")
                    continue
                if install.reshade_version and install.reshade_channel == "nightly":
                    if latest_nightly and install.reshade_release != latest_nightly.release:
                        updates.append(PendingUpdate(game, "reshade", latest_nightly.release))
                elif install.reshade_version and latest_reshade and is_newer_version(latest_reshade, install.reshade_version):
                    updates.append(PendingUpdate(game, "reshade", latest_reshade))
                components: list[tuple[str, str | None, RenoDxMod | LumaMod | None]] = []
                if install.renodx_name:
                    mod = resolve_renodx(manifest, game, mods, rules.lookup(game.name))
                    components.append(("renodx", mod.url if mod else None, mod))
                if install.luma_name:
                    luma = resolve_luma(manifest, game, luma_mods)
                    components.append(("luma", luma.url if luma else None, luma))
                if install.reframework_name:
                    components.append(("reframework", reframework.URL, None))
                if install.asi_dll and install.asi_url:
                    components.append(("asi", install.asi_url, None))
                if install.optiscaler_dll and install.optiscaler_url:
                    components.append(("optiscaler", install.optiscaler_url, None))
                if install.neural_name:
                    components.append(("neural", neural.RELEASE_URL, None))
                if install.limiter_id and game.executable:
                    try:
                        limiter = limiter_for(install.limiter_id, nvidia)
                        components.append(("limiter", limiter.url(pe_architecture(game.executable)), None))
                    except (OSError, InstallError, ValueError):
                        notes.append(f"{game.name}: could not check the frame limiter")
                baseline: dict[str, str] = {}
                for component, url, mod in components:
                    if not url:
                        continue
                    if url not in releases:
                        try:
                            releases[url] = remote_artifact_version(url)
                        except Exception:  # noqa: BLE001
                            releases[url] = None
                    release = releases[url]
                    if not release:
                        notes.append(f"{game.name}: could not check {component}")
                        continue
                    state = artifact_update_state(
                        getattr(install, f"{component}_url"), getattr(install, f"{component}_release"), url, release,
                    )
                    if state == "baseline":
                        setattr(install, f"{component}_url", url)
                        setattr(install, f"{component}_release", release)
                        baseline[f"{component}_url"] = url
                        baseline[f"{component}_release"] = release
                    elif state == "update":
                        updates.append(PendingUpdate(game, component, release, mod))
                if baseline:
                    # `install` was read before the checks (seconds ago): set only these fields on the current
                    # record, or an install that finished meanwhile would lose its files from the record.
                    services.store.update(game.id, lambda current, fields=baseline: [
                        setattr(current, key, value) for key, value in fields.items()])
                if install.shader_packs:
                    try:
                        for pack_id, commit in services.shaders.updates(install).items():
                            updates.append(PendingUpdate(game, f"shaders:{pack_id}", commit))
                    except Exception:  # noqa: BLE001
                        notes.append(f"{game.name}: could not check shader packs")
                if install.addons:
                    try:
                        services.addons.catalog()
                        for addon_id, release in services.addons.updates(install).items():
                            updates.append(PendingUpdate(game, f"addon:{addon_id}", release))
                    except Exception:  # noqa: BLE001
                        notes.append(f"{game.name}: could not check ReShade add-ons")
            return updates, notes, manifest, raw_mods, mods, luma_mods, latest_reshade, latest_nightly

        def done(value: object) -> None:
            updates, notes, manifest_value, raw_value, mods_value, luma_value, stable, nightly = value  # type: ignore[misc]
            state = self.state
            state.update_check_running = False
            state.manifest, state.luma_mods = manifest_value, luma_value
            state.raw_mods, state.mods = raw_value, mods_value
            state.renodx_loaded = state.luma_loaded = True
            state.latest_reshade, state.latest_nightly = stable, nightly
            state.pending_updates = list(updates)
            state.changed("updates")
            # Re-match only: re-applying the recommendation would undo a proxy the user picked.
            state.changed("catalogs")
            if interactive:
                if updates:
                    self.update_all()
                else:
                    extra = f" ({len(notes)} could not be checked)" if notes else ""
                    self.toast(f"Everything is up to date{extra}")
            elif updates and self.services.settings.auto_update and not self.services.safe_mode.active():
                self._update_automatically(list(updates))

        def failed(error: BaseException) -> None:
            self.state.update_check_running = False
            if interactive:
                self.error(str(error))

        run_in_background(work, done, failed)

    def _update_name(self, update: PendingUpdate) -> str:
        if update.component.startswith(("shaders:", "addon:")):
            return self.services._component_name(update.component)
        return update.label

    def _refresh_update_banner(self) -> None:
        updates = self.state.pending_updates
        games = len({update.game.id for update in updates})
        self.update_banner.set_title(
            f"{len(updates)} update{'s' if len(updates) != 1 else ''} for {games} game{'s' if games != 1 else ''}"
        )
        self.update_banner.set_revealed(bool(updates) and not self.services.safe_mode.active())

    def update_all(self) -> None:
        updates = list(self.state.pending_updates)
        if not updates:
            self.check_updates(interactive=True)
            return
        from .updates_dialog import UpdatesDialog

        UpdatesDialog(self, updates, self._run_updates).present(self)

    def _update_automatically(self, updates: list[PendingUpdate]) -> None:
        """Settings › automatic updates: everything the startup check found, except in running games.

        Which games run is one look at the process list, off the main thread (in the Flatpak it's a host
        command, which can take seconds)."""
        names = {update.game.executable.name for update in updates if update.game.executable}

        def done(value: object) -> None:
            running: set[str] = value  # type: ignore[assignment]
            wanted = [update for update in updates
                      if not (update.game.executable and update.game.executable.name in running)]
            if wanted:
                self._run_updates(wanted, automatic=True)

        run_in_background(lambda: running_names(names, any_argument=True), done, lambda _error: None)

    def _run_updates(self, updates: list[PendingUpdate], automatic: bool = False) -> None:
        self.update_banner.set_revealed(False)
        self.set_busy(True, f"Updating {len(updates)} component{'s' if len(updates) != 1 else ''}…")
        services, state = self.services, self.state
        # One game at a time: snapshot it first, so its Files section can undo the whole update.
        order = list(dict.fromkeys(update.game.id for update in updates))
        updates = sorted(updates, key=lambda update: order.index(update.game.id))
        cause = "Automatic update" if automatic else "Update All"

        def work() -> object:
            completed, failures = [], []
            current_game: str | None = None
            changed: list[PendingUpdate] = []
            snapshotted = False

            def seal() -> None:
                if current_game is not None and snapshotted:
                    game = next(update.game for update in updates if update.game.id == current_game)
                    services.rollback.seal(game, [update.component for update in changed],
                                           [self._update_name(update) for update in changed])

            for number, update in enumerate(updates, start=1):
                if update.game.id != current_game:
                    seal()
                    current_game, changed = update.game.id, []
                    # No snapshot (it couldn't be exported): no undo point for this game, rather than a wrong one.
                    snapshotted = services.rollback.snapshot(update.game)
                step = self.progress_reporter(f"{number} of {len(updates)} · " if len(updates) > 1 else "")
                step(f"Updating {update.label} for {update.game.name}…")
                try:
                    with progress.reporting(step), history.cause(cause):
                        install = services.store.get(update.game.id)
                        if not install:
                            raise InstallError("the installation record disappeared")
                        proxy, target = installed_reshade_target(install)
                        if update.component == "reshade":
                            install_reshade_channel(services, state, update.game, proxy, install.reshade_channel, False)
                        elif update.component == "renodx" and isinstance(update.mod, RenoDxMod):
                            services.installer.install_renodx_setup(update.game, update.mod, proxy, release=update.available)
                        elif update.component == "luma" and isinstance(update.mod, LumaMod):
                            services.installer.install_luma(update.game, update.mod, release=update.available)
                        elif update.component == "optiscaler" and install.optiscaler_dll:
                            install_optiscaler(services, state, update.game, install.optiscaler_dll,
                                               install.optiscaler_dlss_inputs, False, release=update.available,
                                               nightly=install.optiscaler_url == optiscaler.NIGHTLY_URL)
                        elif update.component == "asi" and install.asi_dll:
                            install_asi(services, state, update.game, install.asi_dll, False, release=update.available)
                        elif update.component == "neural":
                            services.installer.install_neural(update.game, release=update.available)
                        elif update.component == "reframework":
                            install_reframework(services, state, update.game, False, release=update.available)
                        elif update.component == "limiter" and install.limiter_id:
                            limiter = limiter_for(install.limiter_id, state.nvidia_gpu)
                            install_limiter(services, state, update.game, limiter, False, release=update.available)
                        elif update.component.startswith("shaders:"):
                            pack = PACKS_BY_ID[update.component.removeprefix("shaders:")]
                            services.shaders.install(update.game, pack, commit=update.available)
                        elif update.component.startswith("addon:") and (
                                addon := services.addons.find(update.component.removeprefix("addon:"))):
                            services.addons.install(update.game, addon, release=update.available)
                        else:
                            raise InstallError("the update package is unavailable")
                        completed.append(update)
                        changed.append(update)
                except Exception as error:  # noqa: BLE001
                    failures.append(f"{update.game.name} ({update.label}): {error}")
            seal()
            return completed, failures

        def done(value: object) -> None:
            completed, failures = value  # type: ignore[misc]
            self.set_busy(False)
            # Updates left out (unchecked, or a running game) stay pending.
            self.state.pending_updates = [update for update in self.state.pending_updates
                                          if update not in updates]
            self.state.changed("updates")
            self.page.after_change()
            noun = f"{len(completed)} component{'s' if len(completed) != 1 else ''}"
            if failures:
                body = "\n".join(f"• {failure}" for failure in failures[:8])
                message(self, f"Updated {len(completed)}, {len(failures)} failed", body)
            elif automatic:
                self.toast(f"Updated {noun} automatically. A game's Files section can undo it.")
            else:
                self.toast(f"Updated {noun}")

        run_in_background(work, done, lambda error: (self.set_busy(False), self.error(str(error))))

    # -- Safe launch -----------------------------------------------------------------
    def confirm_safe_launch(self, game: Game) -> None:
        confirm(
            self, f"Launch {game.name} without mods?",
            "ShaderDeck temporarily disables its ReShade, RenoDX and Luma files and starts the game. "
            "Keep ShaderDeck open so they can be restored when the game exits.",
            "Launch Without Mods", lambda: self._safe_launch(game),
        )

    @staticmethod
    def start_game(game: Game) -> None:
        """Start a game through its launcher: a URI (Steam, Heroic, Lutris) or a command (Bottles).

        Raises GLib.Error or OSError when the launcher can't be started.
        """
        if uri := launch_uri(game):
            Gio.AppInfo.launch_default_for_uri(uri, None)
        elif command := launch_command(game):
            Gio.Subprocess.new(command, Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_SILENCE)

    def _safe_launch(self, game: Game) -> None:
        if not can_launch(game) or not game.executable:
            self.error("This game has no launcher ShaderDeck can start it through.")
            return
        run_in_background(lambda: game_process_running(game.executable), lambda running: self._safe_launch_checked(
            game, bool(running)), lambda error: self.error(str(error)))

    def _safe_launch_checked(self, game: Game, running: bool) -> None:
        if running:
            self.error("The game is already running. Close it first.")
            return
        try:
            session = self.services.safe_mode.enter(game)
            self.start_game(game)
        except Exception as error:  # noqa: BLE001
            try:
                self.services.safe_mode.restore()
            except Exception as restore_error:  # noqa: BLE001
                self.error(f"{error}\n\nThe mods also need manual recovery: {restore_error}")
                return
            self.error(str(error))
            return
        self._watch_safe_session(Path(session.executable))
        self.toast(f"Starting {game.name} without mods")

    def _watch_safe_session(self, executable: Path) -> None:
        self._safe_stop = threading.Event()
        stop = self._safe_stop
        self._refresh_safe_banner()
        self.page.refresh()

        def monitor() -> None:
            started = self.services.safe_mode.wait_for_game(executable, stop)
            if not stop.is_set():
                GLib.idle_add(self._safe_game_finished, started)

        threading.Thread(target=monitor, daemon=True).start()

    def _resume_safe_session(self) -> None:
        session = self.services.safe_mode.active()
        if session:
            self._watch_safe_session(Path(session.executable))

    def _safe_game_finished(self, started: bool) -> bool:
        session = self.restore_safe_mode(quiet=True)
        if session:
            self.toast(f"Mods restored for {session.game_name}" if started
                       else f"{session.game_name} didn't start; mods restored")
        return GLib.SOURCE_REMOVE

    def restore_safe_mode(self, quiet: bool = False):
        self._safe_stop.set()
        try:
            session = self.services.safe_mode.restore()
        except SafeLaunchError as error:
            self.error(str(error))
            return None
        self._refresh_safe_banner()
        self.page.after_change() if self.page.game else None
        if session and not quiet:
            self.toast(f"Mods restored for {session.game_name}")
        return session

    def _refresh_safe_banner(self) -> None:
        session = self.services.safe_mode.active()
        self.safe_banner.set_revealed(bool(session))
        if session:
            self.safe_banner.set_title(f"{session.game_name} is running without mods. They come back when it exits.")
        self._refresh_update_banner()

    # -- Imports ---------------------------------------------------------------------
    def show_mod_browser(self) -> None:
        self.ensure_catalogs()
        ModBrowser(self).present(self)

    def import_template(self, path: Path) -> None:
        try:
            imported = self.services.templates.import_template(path)
        except Exception as error:  # noqa: BLE001
            self.error(str(error))
            return
        self.page.refresh()
        self.page.reshade_row._refresh_templates(imported)
        self.toast(f"Imported template {imported.stem}")

    def _dropped(self, _target: Gtk.DropTarget, value: Gdk.FileList, _x: float, _y: float) -> bool:
        self.toasts.remove_css_class("drop-ready")
        files = list(value.get_files())
        if len(files) != 1 or not files[0].get_path():
            self.toast("Drop one local file at a time")
            return False
        path = Path(files[0].get_path())
        kind = classify_dropped_file(path)
        page = self.page
        game = page.game
        if kind == RESHADE_TEMPLATE:
            self.import_template(path)
        elif kind == GAME_EXECUTABLE:
            self.add_custom_executable(path)
        elif kind == SHADERDECK_BACKUP:
            if not game or not game.is_ready:
                self.error("Select a Windows game before restoring a backup.")
            else:
                page.maintenance_group.confirm_restore(path)
        elif kind == RENODX_PACKAGE:
            if self.services.safe_mode.active():
                self.error("Restore the game that is running without mods first.")
            elif not game or not game.is_ready:
                self.error("Select a Windows game before dropping a RenoDX add-on.")
            elif not page.renodx.mod:
                self.error("This game has no RenoDX match or engine add-on, so ShaderDeck won't guess where the file belongs.")
            else:
                page.confirm_install("renodx", path)
        else:
            self.toast("Unsupported file. Drop an INI template, backup, RenoDX add-on or Windows executable.")
            return False
        return True


SHORTCUTS_UI = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <object class="GtkShortcutsWindow" id="help_overlay">
    <property name="modal">True</property>
    <child>
      <object class="GtkShortcutsSection">
        <property name="section-name">shortcuts</property>
        <child>
          <object class="GtkShortcutsGroup">
            <property name="title">General</property>
            <child><object class="GtkShortcutsShortcut"><property name="title">Search games</property><property name="accelerator">&lt;Control&gt;f</property></object></child>
            <child><object class="GtkShortcutsShortcut"><property name="title">Rescan libraries</property><property name="accelerator">F5</property></object></child>
            <child><object class="GtkShortcutsShortcut"><property name="title">Browse mods</property><property name="accelerator">&lt;Control&gt;b</property></object></child>
            <child><object class="GtkShortcutsShortcut"><property name="title">Preferences</property><property name="accelerator">&lt;Control&gt;comma</property></object></child>
            <child><object class="GtkShortcutsShortcut"><property name="title">Add a game executable</property><property name="accelerator">&lt;Control&gt;o</property></object></child>
            <child><object class="GtkShortcutsShortcut"><property name="title">Keyboard shortcuts</property><property name="accelerator">&lt;Control&gt;question</property></object></child>
            <child><object class="GtkShortcutsShortcut"><property name="title">Quit</property><property name="accelerator">&lt;Control&gt;q</property></object></child>
          </object>
        </child>
      </object>
    </child>
  </object>
</interface>
"""
