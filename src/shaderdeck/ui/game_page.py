"""The page for one selected game: header, quick setup and component sections."""
from __future__ import annotations

import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from gi.repository import Adw, Gio, GLib, Gtk

from ..api_detection import GraphicsApiDetection, detect_graphics_api
from ..installer import FileConflict, InstallError, pe_architecture
from ..launchers import LaunchOptionError
from ..manifest import recommendation_for
from .. import asi_loader, net, neural, optiscaler, progress, reframework
from ..limiters import Limiter, limiter_for, release_tag
from ..models import Game, GameInstall, InstallHealth
from ..rules import GameRules, rules_executable
from ..safe_launch import can_launch, game_process_running
from ..status import (
    ModMatch, callout_text, install_blocked_reason, install_warnings, is_source_fallback, match_luma_mod,
    VAC_NOTICE, ComponentView, blocked_view, conflict_text, install_confirmation, leftovers_text, match_renodx, needs_reframework_first, next_repair_component, quick_setup_offers_renodx,
)
from ..updates import installed_reshade_target, launch_dlls
from ..vulkan import VULKAN_PROXY
from .sections.addons import LumaRow, RenoDXRow
from .sections.launch import LaunchGroup
from .sections.limiter import LimiterRow
from .sections.neural import NeuralRow
from .sections.reframework import ReFrameworkRow
from .sections.asi_loader import AsiLoaderRow
from .sections.optiscaler import OptiScalerRow
from .sections.maintenance import MaintenanceGroup
from .sections.reshade import ReShadeRow
from .sections.shaders import ShaderPacksRow
from .sections.reshade_addons import AddonsRow
from .widgets import Badge, CoverArt, button, confirm, message, open_folder, run_in_background

if TYPE_CHECKING:
    from .window import ShaderDeckWindow

# (label, proxy DLL). Vulkan uses the Khronos loader instead of a proxy.
API_CHOICES = [
    ("DirectX 10/11/12", "dxgi.dll"),
    ("DirectX 11", "d3d11.dll"),
    ("DirectX 10", "d3d10.dll"),
    ("DirectX 9", "d3d9.dll"),
    ("OpenGL", "opengl32.dll"),
    ("Vulkan (experimental)", VULKAN_PROXY),
    ("Any, through the ASI Loader", asi_loader.RESHADE_ASI),
]
COMPONENT_NAMES = {"reshade": "ReShade", "renodx": "RenoDX", "luma": "Luma", "limiter": "Frame limiter",
                   "reframework": "REFramework", "asi": "ASI Loader", "optiscaler": "OptiScaler"}


def install_limiter(services, state, game: Game, limiter: Limiter, allow_backup: bool,
                    release: str | None = None) -> object:
    """Install a frame limiter (blocking), recording its release tag when GitHub reports one."""
    try:
        version = release_tag(limiter)
    except OSError:
        version = None
    if release is None and game.executable:
        release = state.artifact_versions.get(limiter.url(pe_architecture(game.executable)))
    return services.installer.install_limiter(game, limiter, allow_backup, release, version=version)


def install_reframework(services, state, game: Game, allow_backup: bool, release: str | None = None) -> object:
    """Install REFramework (blocking), recording its nightly build number when GitHub reports one."""
    try:
        version = reframework.short_tag(net.github_latest_tag(reframework.REPO))
    except OSError:
        version = None
    release = release or state.artifact_versions.get(reframework.URL)
    return services.installer.install_reframework(game, allow_backup, release, version=version)


def install_asi(services, state, game: Game, dll_name: str, allow_backup: bool, release: str | None = None) -> object:
    """Install the Ultimate ASI Loader as dll_name (blocking), recording the release GitHub reports."""
    bits = pe_architecture(game.executable)  # type: ignore[arg-type]
    try:
        version = net.github_latest_tag(asi_loader.REPO)
    except OSError:
        version = None
    release = release or state.artifact_versions.get(asi_loader.url(bits))
    return services.installer.install_asi_loader(game, dll_name, allow_backup, release, version=version)


def install_optiscaler(services, state, game: Game, dll_name: str, dlss_inputs: bool, allow_backup: bool,
                       release: str | None = None, nightly: bool = False) -> object:
    """Install OptiScaler (blocking): the release is downloaded and unpacked once, then copied."""
    release = release or state.artifact_versions.get(optiscaler.NIGHTLY_URL if nightly else optiscaler.LATEST_URL)
    return services.installer.install_optiscaler(game, dll_name, dlss_inputs, allow_backup, release,
                                                 nightly=nightly)


def install_reshade_channel(services, state, game: Game, proxy: str, channel: str, allow_backup: bool) -> object:
    """Install or update ReShade from the Stable or Nightly channel (blocking)."""
    installer = services.installer
    existing = services.store.get(game.id)
    _old, target_dir = installed_reshade_target(existing) if existing else (proxy, None)
    if channel != "nightly":
        return installer.install_reshade(
            game, proxy, allow_backup, version=state.latest_reshade, target_dir=target_dir,
        )
    channels = services.reshade_channels
    build = channels.latest_nightly()
    architecture = pe_architecture(game.executable)  # type: ignore[arg-type]
    archive = channels.download_nightly(build, architecture, services.cache)
    with tempfile.TemporaryDirectory(prefix="shaderdeck-nightly-") as temporary:
        source = channels.extract_dll(archive, architecture, Path(temporary) / f"ReShade{architecture}.dll")
        result = installer.install_reshade_dll(
            game, source, proxy, build.label, "nightly", build.release, allow_backup, target_dir,
        )
    state.latest_nightly = build
    return result


def proxy_label(proxy: str) -> str:
    return next((label for label, value in API_CHOICES if value == proxy), proxy)


class GamePage(Gtk.Box):
    def __init__(self, window: "ShaderDeckWindow"):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.window = window
        self.services = window.services
        self.state = window.state
        self.game: Game | None = None
        self.health: InstallHealth | None = None
        self.renodx = ModMatch(None)
        self.luma = ModMatch(None)
        self.rules: GameRules | None = None  # RHI's per-game rules for the open game
        self.renodx_settings = ""  # summary of the RenoDX ini plan for the matched add-on
        self.busy = False
        # False while the quick-setup card is the page's primary action.
        self.emphasize_installs = True
        self.api_hint = ""
        self.api_user_changed = False
        self.exe_user_changed = False
        self.exe_hint = ""
        self._generation = 0
        self._build()

    # -- Layout -------------------------------------------------------------
    def _build(self) -> None:
        scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        clamp = Adw.Clamp(maximum_size=880, tightening_threshold=640)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        content.set_margin_top(24)
        content.set_margin_bottom(36)
        content.set_margin_start(18)
        content.set_margin_end(18)
        clamp.set_child(content)
        scroll.set_child(clamp)
        self.append(scroll)

        content.append(self._header())

        self.callout = Gtk.Box(spacing=10)
        self.callout.add_css_class("callout")
        self.callout.add_css_class("callout-warning")
        self.callout.append(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))
        self.callout_label = Gtk.Label(xalign=0, wrap=True, hexpand=True)
        self.callout.append(self.callout_label)
        content.append(self.callout)

        content.append(self._quick_setup())

        self.mods_group = Adw.PreferencesGroup(title="Mods")
        self.tools_group = Adw.PreferencesGroup(
            title="Other Tools", description="Mod loaders and upscalers. They work with or without ReShade.")
        self.reshade_row = ReShadeRow(self)
        self.renodx_row = RenoDXRow(self)
        self.luma_row = LumaRow(self)
        self.limiter_row = LimiterRow(self)
        self.shaders_row = ShaderPacksRow(self)
        self.addons_row = AddonsRow(self)
        self.neural_row = NeuralRow(self)
        self.reframework_row = ReFrameworkRow(self)
        self.asi_row = AsiLoaderRow(self)
        self.optiscaler_row = OptiScalerRow(self)
        for row in (self.reshade_row, self.renodx_row, self.luma_row, self.limiter_row, self.shaders_row,
                    self.addons_row, self.neural_row):
            self.mods_group.add(row)
        content.append(self.mods_group)
        for row in (self.reframework_row, self.optiscaler_row, self.asi_row):
            self.tools_group.add(row)
        content.append(self.tools_group)

        self.launch_group = LaunchGroup(self)
        content.append(self.launch_group)
        self.maintenance_group = MaintenanceGroup(self)
        content.append(self.maintenance_group)

    def _header(self) -> Gtk.Widget:
        header = Gtk.Box(spacing=20)
        header.add_css_class("game-header")
        self.art = CoverArt(108, 152, large=True)
        self.art.set_valign(Gtk.Align.START)
        header.append(Adw.Clamp(maximum_size=108, child=self.art, tightening_threshold=108, valign=Gtk.Align.START))

        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, hexpand=True, valign=Gtk.Align.CENTER)
        self.title = Gtk.Label(xalign=0, wrap=True)
        self.title.add_css_class("game-title")
        text.append(self.title)
        self.chips = Gtk.Box(spacing=6)
        text.append(self.chips)
        notice = Gtk.Box(spacing=6)
        self.notice_icon = Gtk.Image.new_from_icon_name("security-medium-symbolic")
        notice.append(self.notice_icon)
        self.notice_label = Gtk.Label(xalign=0, wrap=True)
        self.notice_label.add_css_class("caption")
        notice.append(self.notice_label)
        text.append(notice)
        self.vac: bool | None = None
        self._show_vac()

        actions = Gtk.Box(spacing=8, margin_top=4)
        self.play_button = button("Play", self.play, suggested=False, icon="media-playback-start-symbolic")
        self.play_button.add_css_class("pill")
        actions.append(self.play_button)
        menu = Gio.Menu()
        game_section = Gio.Menu()
        game_section.append("Open Game Folder", "game.open-folder")
        game_section.append("Open Wine Prefix", "game.open-prefix")
        menu.append_section(None, game_section)
        remove_section = Gio.Menu()
        remove_section.append("Remove All Mods…", "game.remove-all")
        menu.append_section(None, remove_section)
        more = Gtk.MenuButton(icon_name="view-more-symbolic", menu_model=menu, tooltip_text="More actions")
        more.add_css_class("circular")
        actions.append(more)
        text.append(actions)
        header.append(text)

        self.actions = Gio.SimpleActionGroup()
        for name, callback in (
            ("open-folder", lambda: self.game and open_folder(self.game.install_dir)),
            ("open-prefix", lambda: self.game and self.game.prefix and open_folder(self.game.prefix)),
            ("remove-all", lambda: self.confirm_remove_all()),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _action, _param, callback=callback: callback())
            self.actions.add_action(action)
        self.insert_action_group("game", self.actions)
        return header

    def _quick_setup(self) -> Gtk.Widget:
        self.setup_card = Gtk.Box(spacing=16)
        self.setup_card.add_css_class("setup-card")
        icon = Gtk.Image.new_from_icon_name("starred-symbolic")
        icon.set_pixel_size(28)
        icon.add_css_class("accent")
        self.setup_card.append(icon)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True)
        self.setup_title = Gtk.Label(xalign=0, wrap=True)
        self.setup_title.add_css_class("heading")
        self.setup_body = Gtk.Label(xalign=0, wrap=True)
        self.setup_body.add_css_class("dim-label")
        text.append(self.setup_title)
        text.append(self.setup_body)
        self.setup_card.append(text)
        self.setup_button = button("Set Up", self.quick_setup, suggested=True)
        self.setup_button.add_css_class("pill")
        self.setup_card.append(self.setup_button)
        return self.setup_card

    # -- Data -----------------------------------------------------------------
    @property
    def install(self) -> GameInstall | None:
        return self.services.store.get(self.game.id) if self.game else None

    @property
    def safe_active(self) -> bool:
        return bool(self.services.safe_mode.active())

    def selected_proxy(self) -> str:
        return self.reshade_row.selected_proxy()

    def selected_channel(self) -> str:
        return self.reshade_row.selected_channel()

    def desired_launch(self) -> tuple[str, tuple[str, ...]]:
        """Proxy and extra arguments the launcher should be configured with."""
        install = self.install
        source = bool(install and "Source Engine (generic" in (install.renodx_name or ""))
        if source:
            return launch_dlls(install, "d3d9.dll"), ("-insecure",)
        if install and install.reshade_version:
            return launch_dlls(install, installed_reshade_target(install)[0]), ()
        return launch_dlls(install, self.selected_proxy()), ()

    def installed_proxy(self) -> str | None:
        install = self.install
        return installed_reshade_target(install)[0] if install and install.reshade_version else None

    def target_label(self) -> str:
        proxy = self.installed_proxy() or self.selected_proxy()
        install = self.install
        if install and self.game and self.game.executable and proxy != VULKAN_PROXY:
            owners = self.services.installer.dll_owners(install, self.game.executable.parent)
            if owners.get("reshade64.dll") == "reshade" or owners.get(proxy.casefold()) == "optiscaler":
                return f"{optiscaler.RESHADE_NAME}, loaded by OptiScaler"
        if proxy == asi_loader.RESHADE_ASI:
            return "ReShade.asi, loaded by the ASI Loader"
        return "Vulkan layer" if proxy == VULKAN_PROXY else proxy

    # -- Selection ------------------------------------------------------------
    def set_game(self, game: Game) -> None:
        self.game = game
        self._generation += 1
        self.health = None
        self.api_user_changed = False
        self.exe_user_changed = False
        self.title.set_label(game.name)
        self.art.show_game(game.name)
        if game.cover_url:
            self.window.load_artwork(game.cover_url, self.art.picture, lambda: self.game is game)
        self.vac = None
        self._show_vac()
        self._check_vac(game)
        self.reshade_row.load_game(game)
        self.optiscaler_row.load_game(self.services.store.get(game.id))
        self._apply_recommendation()
        self._match()
        self.refresh()
        self.detect_api()
        self.verify()
        self.window.ensure_versions()
        self.reshade_row.set_expanded(False)

    def _chips(self) -> None:
        while child := self.chips.get_first_child():
            self.chips.remove(child)
        game = self.game
        assert game
        values = [game.store]
        if game.engine:
            values.append(game.engine)
        if game.native_linux:
            values.append("Native Linux")
        for value in values:
            chip = Gtk.Label(label=value)
            chip.add_css_class("chip")
            self.chips.append(chip)
        self.title.set_tooltip_text(str(game.install_dir))

    def _apply_recommendation(self) -> None:
        game = self.game
        assert game
        recommendation = recommendation_for(self.state.manifest, game)
        rules = self.rules = self.services.rules.current.lookup(game.name)
        warning = recommendation.rule.warning if recommendation else None
        if game.native_linux and not game.executable:
            native = "This is a native Linux build. ReShade, RenoDX and the other mods here are for Windows games, so they can't be installed into it."
            warning = f"{warning} {native}" if warning else native
        elif game.store == "Lutris" and not game.executable:
            launcher = ("This Lutris entry points at a shared launcher and the game's own executable was not found. "
                        "Use Add Game in the library to pick the installed game file.")
            warning = f"{warning} {launcher}" if warning else launcher
        self.warning = warning
        install = self.install
        installed = bool(install and install.reshade_version)
        if self.api_user_changed:
            pass  # A re-run after new data arrives must not undo the user's choice.
        elif recommendation and recommendation.proxy:
            self.reshade_row.select_proxy(recommendation.proxy)
            api = recommendation.rule.graphics_api.upper() if recommendation.rule.graphics_api else "curated"
            self.api_hint = f"Recommended for this game · {api}"
        elif rules.proxy and not installed:
            self.reshade_row.select_proxy(rules.proxy)
            api = rules.graphics_api or rules.proxy
            api = {"VLK": "Vulkan", "OGL": "OpenGL"}.get(api, api).replace("DX", "DirectX ").replace(", DirectX ", "/")
            self.api_hint = f"From RHI compatibility data · {api}"
        elif game.engine == "Source Engine 1":
            self.reshade_row.select_proxy("d3d9.dll")
            self.api_hint = "Source Engine 1 · DirectX 9"
        else:
            self.reshade_row.select_proxy(
                installed_reshade_target(install)[0] if install and installed else "dxgi.dll"
            )
            if not game.executable:
                self.api_hint = "Choose the game executable to detect its graphics API"
            else:
                self.api_hint = ""
        rules_exe, rules_named = rules_executable(rules, game.install_dir, game.executables, game.executable)
        if self.exe_user_changed:
            self.exe_hint = "ReShade is installed beside this file"
        elif recommendation and recommendation.executable:
            game.executable = recommendation.executable
            self.exe_hint = "Recommended by ShaderDeck compatibility data"
        elif recommendation and recommendation.executable_missing:
            self.exe_hint = f"Recommended {recommendation.rule.executable} was not found; choose the game executable"
        elif rules_exe:
            game.executable = rules_exe
            self.exe_hint = "Recommended by RHI compatibility data"
        elif rules_named:
            target = "/".join(part for part in (str(rules.install_dir or ""), rules.launch_exe or "") if part)
            self.exe_hint = f"RHI recommends {target}, which was not found; choose the game executable"
        else:
            self.exe_hint = "ReShade is installed beside this file"
        self.reshade_row.load_executables(game)

    def _match(self) -> None:
        if not self.game:
            return
        # Lookups are cached per RuleSet, and a refresh replaces the RuleSet, so this stays current.
        self.rules = self.services.rules.current.lookup(self.game.name)
        self.renodx = match_renodx(self.state.manifest, self.game, self.state.mods, self.rules)
        self._plan_renodx_settings()
        self.luma = match_luma_mod(self.state.manifest, self.game, self.state.luma_mods)
        for match, component in ((self.renodx, "renodx"), (self.luma, "luma")):
            if match.mod and match.mod.url:
                self.window.ensure_artifact_version(match.mod.url, self.game.id, component)
        install = self.install
        if self.game.engine == reframework.ENGINE or (install and install.reframework_name):
            self.window.ensure_artifact_version(reframework.URL, self.game.id, "reframework")
        if install and install.asi_url:
            self.window.ensure_artifact_version(install.asi_url, self.game.id, "asi")
        if install and install.optiscaler_dll:
            self.window.ensure_artifact_version(install.optiscaler_url or optiscaler.LATEST_URL, self.game.id,
                                                "optiscaler")
        limiter_url = self.limiter_url()
        if limiter_url:
            self.window.ensure_artifact_version(limiter_url, self.game.id, "limiter")

    def limiter(self, limiter_id: str) -> Limiter:
        return limiter_for(limiter_id, self.state.nvidia_gpu)

    def limiter_url(self) -> str | None:
        """Where the installed limiter updates from now (ReLimiter v3/v4 follows the GPU)."""
        install, game = self.install, self.game
        if not install or not install.limiter_id or not game or not game.executable:
            return None
        try:
            return self.limiter(install.limiter_id).url(pe_architecture(game.executable))
        except (OSError, InstallError, ValueError):
            return None

    @property
    def install_blocked(self) -> bool:
        return bool(install_blocked_reason(self.rules))

    def reshade_hint(self) -> str:
        """The start of a greyed-out section's subtitle while ReShade isn't installed."""
        return "Not available in this game. " if self.install_blocked else "Install ReShade first. "

    def gate(self, view: ComponentView, offers_install: bool = False) -> ComponentView:
        """Every section's header goes through this: RHI may block installs in this game."""
        return blocked_view(view, offers_install) if self.install_blocked else view

    def _plan_renodx_settings(self) -> None:
        game, mod = self.game, self.renodx.mod
        self.renodx_settings = ""
        if not game or not mod or not mod.url:
            return
        generation, executable = self._generation, game.executable
        source = Path(mod.url.split("?", 1)[0])
        installer = self.services.installer

        def done(value: object) -> None:
            if (generation == self._generation and self.game is game and self.renodx.mod is mod
                    and game.executable == executable and isinstance(value, str)):
                self.renodx_settings = value
                self.renodx_row.refresh()

        run_in_background(lambda: installer.renodx_ini_plan(game, mod, source).summary, done)

    def _check_vac(self, game: Game) -> None:
        if game.store != "Steam":
            return
        generation = self._generation

        def done(value: object) -> None:
            if generation == self._generation and self.game is game:
                self.vac = value if isinstance(value, bool) else None
                self._show_vac()

        run_in_background(lambda: self.services.vac.lookup(game), done, lambda _error: None)

    def _show_vac(self) -> None:
        """The header's anti-cheat line: a warning for games Steam marks with Valve Anti-Cheat."""
        vac = bool(self.vac)
        self.notice_icon.set_from_icon_name("dialog-warning-symbolic" if vac else "security-medium-symbolic")
        self.notice_label.set_label(VAC_NOTICE if vac else "For single-player games. Mods can trigger anti-cheat in online games.")
        for widget in (self.notice_icon, self.notice_label):
            widget.remove_css_class("warning" if not vac else "dim-label")
            widget.add_css_class("warning" if vac else "dim-label")

    def executable_changed(self, executable: Path) -> None:
        if not self.game:
            return
        self.game.executable = executable
        self.api_user_changed = False
        self.exe_user_changed = True
        self._match()
        self.refresh()
        self.detect_api()

    def api_changed(self) -> None:
        self.api_user_changed = True
        self.api_hint = "Chosen manually"
        self.refresh()

    def catalogs_changed(self) -> None:
        if self.game:
            self._match()
            self.refresh()

    def manifest_changed(self) -> None:
        if self.game:
            self._apply_recommendation()
            self._match()
            self.refresh()
            self.detect_api()

    def detect_api(self) -> None:
        game = self.game
        if not game or not game.executable:
            return
        recommendation = recommendation_for(self.state.manifest, game)
        if recommendation and recommendation.proxy:
            return
        if self.rules and self.rules.proxy:
            return  # RHI's per-game API is more reliable than heuristic detection.
        install = self.install
        if install and install.reshade_version:
            return  # Keep the installed target selected.
        executable = game.executable
        generation = self._generation
        self.api_hint = "Detecting graphics API…"
        self.reshade_row.refresh()

        def done(value: object) -> None:
            if generation != self._generation or self.game is not game or game.executable != executable:
                return
            if self.api_user_changed:
                return
            if not isinstance(value, GraphicsApiDetection):
                self.api_hint = "Not detected confidently · check the selection"
            else:
                files = ", ".join(value.evidence)
                evidence = f" in {files}" if files else ""
                if value.proxy:
                    self.reshade_row.select_proxy(value.proxy)
                self.api_hint = f"Detected {value.api}{evidence} · {value.confidence:.0%} confidence"
                if value.proxy == VULKAN_PROXY:
                    self.api_hint += " · Vulkan support is experimental"
            self.refresh()

        run_in_background(lambda: detect_graphics_api(executable, game.install_dir), done)

    def verify(self) -> None:
        game = self.game
        if not game:
            return
        generation = self._generation
        if self.safe_active:
            self.health = None
            self.refresh()
            return

        def done(value: object) -> None:
            if generation == self._generation and self.game is game and isinstance(value, InstallHealth):
                self.health = value
                self.refresh()

        run_in_background(lambda: self.services.installer.verify(game.id), done)

    # -- Refresh --------------------------------------------------------------
    def refresh(self, *_: object) -> None:
        if not self.game:
            return
        self._chips()
        callout = callout_text(self.warning, self.rules, bool(self.renodx.mod), bool(self.luma.mod))
        self.callout.set_visible(bool(callout))
        self.callout_label.set_label(callout or "")
        self.play_button.set_visible(can_launch(self.game))
        self.play_button.set_sensitive(not self.safe_active)
        self.actions.lookup_action("open-prefix").set_enabled(bool(self.game.prefix))
        install = self.install
        self.actions.lookup_action("remove-all").set_enabled(bool(install and install.files) and not self.busy and not self.safe_active)
        self._refresh_setup(install)
        for section in (self.reframework_row, self.reshade_row, self.renodx_row, self.luma_row, self.limiter_row,
                        self.shaders_row, self.addons_row, self.neural_row, self.optiscaler_row, self.asi_row,
                        self.launch_group, self.maintenance_group):
            section.refresh()
        self.mods_group.set_sensitive(not self.safe_active)
        self.tools_group.set_sensitive(not self.safe_active)

    def _refresh_setup(self, install: GameInstall | None) -> None:
        game = self.game
        assert game
        show = bool(game.is_ready and not (install and install.files) and not self.safe_active
                    and not install_blocked_reason(self.rules))
        self.setup_card.set_visible(show)
        self.emphasize_installs = not show
        if not show:
            return
        steps = ["ReShade with add-on support"]
        if needs_reframework_first(game, install, "reshade"):
            steps.insert(0, "REFramework")
        mod = self.renodx.mod if quick_setup_offers_renodx(self.rules, self.renodx) else None
        if mod:
            steps.append(f"the {mod.name} RenoDX add-on" if not self.renodx.generic else "the generic engine HDR add-on")
        if self.services.launchers.backend(game):
            steps.append(f"{self.services.launchers.display_name(game)} launch options")
        self.setup_title.set_label("Set up HDR in one step" if len(steps) > 1 and mod else "Install ReShade")
        self.setup_body.set_label("Installs " + ", ".join(steps[:-1]) + (" and " if len(steps) > 1 else "") + steps[-1] + ".")
        self.setup_button.set_sensitive(not self.busy)

    def set_busy(self, busy: bool, message_text: str | None = None) -> None:
        self.busy = busy
        self.window.set_busy(busy, message_text)
        self.refresh()

    # -- Install workflows ----------------------------------------------------
    def quick_setup(self) -> None:
        component = "renodx" if quick_setup_offers_renodx(self.rules, self.renodx) else "reshade"
        self.confirm_install(component, then=self._after_quick_install)

    def _after_quick_install(self) -> None:
        if self.game and self.services.launchers.backend(self.game):
            status = self.services.launchers.status(self.game)
            if status.state in ("not-configured", "reverted"):
                self.apply_launch_options()

    def confirm_install(self, component: str, local_file: Path | None = None,
                        then: Callable[[], None] | None = None) -> None:
        """Install, asking first only when it matters (status.install_confirmation)."""
        if not self.game:
            return
        blocked = install_blocked_reason(self.rules)
        if blocked:
            message(self.window, "Can't install mods in this game", blocked)
            return
        install = self.install
        mod = self.renodx.mod
        cautions: list[str] = []
        details: list[str] = []
        if component == "renodx" and is_source_fallback(mod):  # type: ignore[arg-type]
            cautions.append("The Source Engine add-on needs -insecure, which disables VAC; ShaderDeck adds it to the "
                            "launch options. Stay off protected servers while it is installed.")
        limiter = self.limiter(component.split(":", 1)[1]) if component.startswith("limiter:") else None
        if limiter:
            current = install.limiter_id if install else None
            if current and current != limiter.id:
                details.append(f"{limiter.name} replaces {self.limiter(current).name}: only one limiter can be installed.")
        if component.startswith("asi"):
            target = self._asi_target(component)
            if install and install.asi_dll and target != install.asi_dll:
                details.append(f"The ASI Loader moves from {install.asi_dll} to {target}.")
            elif not (install and install.asi_dll):
                details.append(f"The ASI Loader is installed as {target}.")
        if component.startswith("optiscaler"):
            target = self._optiscaler_target(component)
            installed_as = install.optiscaler_dll if install else None
            if installed_as and target != installed_as:
                details.append(f"OptiScaler moves from {installed_as} to {target}.")
            elif not installed_as:
                details.append(f"OptiScaler is installed as {target} and adds about 300 MB of files to the game folder.")
            if self.optiscaler_row.notes.get(target or "") == "reshade":
                details.append("ReShade moves to ReShade64.dll and loads through OptiScaler.")
        if component == "neural" and not (install and install.neural_name):
            cautions.append(
                "Neural rendering under Proton is experimental and community-made: it may crash some games or the GPU "
                "driver. Use it only in single-player games. Launch options set by ShaderDeck also turn on Proton's "
                "NVAPI, which it needs.")
        if component == "neural":
            if self.neural_row.model and self.neural_row.model_kind == neural.MODEL_OTHER:
                cautions.append("The chosen model isn't the build the add-on was tested with. In testing, other builds "
                                "crashed the game minutes into play.")
        if needs_reframework_first(self.game, install, component):
            details.append("REFramework (dinput8.dll) is installed first: RE Engine games need it before ReShade.")
        reshade_comes_along = bool(limiter and not (install and install.reshade_version))
        if self.selected_proxy() == VULKAN_PROXY and (component in ("reshade", "renodx") or reshade_comes_along) \
                and not (install and install.reshade_version):
            cautions.append("Vulkan support is experimental: ShaderDeck installs the official Vulkan loader beside the "
                            "game and registers ReShade in the game's Wine prefix.")
        warnings = install_warnings(self.rules, limiter.rules_key if limiter else component.split(":")[0],
                                    bool(install and install.reshade_version) or component == "reframework")
        run = lambda: self.run_install(component, local_file=local_file, then=then)  # noqa: E731
        first_mod = not (install and install.files)
        ask = install_confirmation(first_mod, warnings, cautions, details, vac=bool(self.vac))
        if ask is None:
            run()
            return
        # RHI's testers advise against warned installs, so those need the explicit "Install Anyway".
        confirm(self.window, ask.heading, ask.body, ask.action, run, destructive=ask.destructive)

    def _optiscaler_target(self, component: str) -> str | None:
        installed = self.install.optiscaler_dll if self.install else None
        if component == "optiscaler" and installed:
            return installed
        return self.optiscaler_row.selected_name()

    def _asi_target(self, component: str) -> str | None:
        """The DLL name an ASI Loader action uses: the picked name to rename, else the installed one."""
        installed = self.install.asi_dll if self.install else None
        if component == "asi" and installed:
            return installed
        return self.asi_row.selected_name()

    def _install_reshade(self, game: Game, proxy: str, channel: str, allow_backup: bool) -> object:
        return install_reshade_channel(self.services, self.state, game, proxy, channel, allow_backup)

    def _guard_vulkan(self, proxy: str) -> bool:
        """Wine rewrites the registry on exit, so the prefix must be idle."""
        if proxy != VULKAN_PROXY or not self.game:
            return True
        if self.game.executable and game_process_running(self.game.executable):
            message(self.window, "Close the game first", "The game is running. Close it before changing its Vulkan setup.")
            return False
        return True

    def run_install(self, component: str, allow_backup: bool = False,
                    local_file: Path | None = None, then: Callable[[], None] | None = None) -> None:
        game = self.game
        if not game or self.busy:
            return
        proxy = self.selected_proxy()
        renodx_mod = self.renodx.mod
        luma_mod = self.luma.mod
        install = self.install
        channel = self.selected_channel()
        limiter = self.limiter(component.split(":", 1)[1]) if component.startswith("limiter:") else None
        needs_reshade = bool((component == "renodx" or limiter) and not (install and install.reshade_version))
        if (component in ("reshade", "renodx") or needs_reshade) and not self._guard_vulkan(proxy):
            return
        name = limiter.name if limiter else COMPONENT_NAMES.get(component.split(":")[0], component)
        asi_target = self._asi_target(component) if component.startswith("asi") else None
        optiscaler_target = self._optiscaler_target(component) if component.startswith("optiscaler") else None
        reshade_joins = bool(optiscaler_target and self.optiscaler_row.notes.get(optiscaler_target) == "reshade")
        dlss_inputs = self.optiscaler_row.dlss_inputs()
        nightly = self.optiscaler_row.nightly()
        label = f"ReShade and {name}" if needs_reshade else name
        reframework_first = needs_reframework_first(game, install, component)
        if reframework_first:
            label = f"REFramework, {label}" if needs_reshade else f"REFramework and {label}"
        changes_dlls = (reframework_first or component == "reframework" or component.startswith("asi")
                        or component.startswith("optiscaler") or component == "neural")
        neural_model = self.neural_row.model if component == "neural" else None
        neural_release = self.state.artifact_versions.get(neural.RELEASE_URL) if component == "neural" else None
        self.set_busy(True, f"Installing {label}…")
        reporter = self.window.progress_reporter()

        def work() -> object:
            with progress.reporting(reporter):
                return perform()

        def perform() -> object:
            if reframework_first or component == "reframework":
                result = install_reframework(self.services, self.state, game, allow_backup)
                if component == "reframework":
                    return result
            if asi_target:
                return install_asi(self.services, self.state, game, asi_target, allow_backup)
            if optiscaler_target:
                return install_optiscaler(self.services, self.state, game, optiscaler_target, dlss_inputs, allow_backup,
                                          nightly=nightly)
            if component == "reshade":
                return self._install_reshade(game, proxy, channel, allow_backup)
            if component == "neural":
                return self.services.installer.install_neural(game, neural_model, allow_backup, neural_release)
            if limiter:
                if needs_reshade:
                    self._install_reshade(game, proxy, channel, allow_backup)
                return install_limiter(self.services, self.state, game, limiter, allow_backup)
            if component == "renodx":
                if not renodx_mod:
                    raise InstallError("No RenoDX add-on is selected")
                release = self.state.artifact_versions.get(renodx_mod.url or "")
                selected = "d3d9.dll" if is_source_fallback(renodx_mod) else proxy  # type: ignore[arg-type]
                if needs_reshade:
                    self._install_reshade(game, selected, channel, allow_backup)
                return self.services.installer.install_renodx_setup(
                    game, renodx_mod, selected, allow_backup, release, local_file,  # type: ignore[arg-type]
                )
            if not luma_mod:
                raise InstallError("No Luma mod is selected")
            release = self.state.artifact_versions.get(luma_mod.url or "")
            return self.services.installer.install_luma(game, luma_mod, allow_backup, release)  # type: ignore[arg-type]

        def done(_value: object) -> None:
            self.set_busy(False)
            note = None
            if component == "neural":
                self.neural_row.model = self.neural_row.model_kind = None
            if component == "renodx" and is_source_fallback(renodx_mod):  # type: ignore[arg-type]
                if self.services.launchers.backend(game):
                    try:
                        self.services.launchers.apply(game, launch_dlls(self.install, "d3d9.dll"), ("-insecure",),
                                                      self.launch_group.hdr_enabled(), self.launch_group.extra_env())
                    except Exception as error:  # noqa: BLE001
                        note = f"Add-on installed, but launch options need attention: {error}"
                else:
                    note = "Source add-on installed. Add -insecure in your launcher and stay off protected servers."
            self.after_change()
            self.window.toast(note or f"{label} installed" + (". ReShade now loads through it." if reshade_joins else ""))
            if changes_dlls:
                self.sync_launch_options()
            if then:
                then()

        def failed(error: BaseException) -> None:
            self.set_busy(False)
            if isinstance(error, FileConflict):
                self._confirm_conflict(component, error, local_file, then)
            else:
                self.window.error(str(error))

        run_in_background(work, done, failed)

    def _confirm_conflict(self, component: str, error: FileConflict, local_file: Path | None,
                          then: Callable[[], None] | None) -> None:
        conflicts = error.conflicts
        path = conflicts[0].path
        label = COMPONENT_NAMES.get(component.split(":")[0], "the mod")
        if component.startswith("limiter:"):
            label = self.limiter(component.split(":", 1)[1]).name
        heading, body = conflict_text([(c.path.name, c.edited) for c in conflicts], label)
        if (component.startswith("asi") and len(conflicts) == 1 and not conflicts[0].edited
                and not asi_loader.is_asi_loader(path)):
            body = (f"ShaderDeck didn't create this file. The ASI Loader takes its name and keeps loading it as "
                    f"{asi_loader.hooked_name(path.name)}; the original comes back when you remove the loader.")
        confirm(self.window, heading, body, "Back Up and Continue",
                lambda: self.run_install(component, True, local_file, then))

    def after_change(self) -> None:
        """Re-read everything that an install, removal or restore may affect."""
        self.health = None
        self._match()
        self.refresh()
        self.verify()
        self.window.library.refresh_rows()
        self.window.check_updates(interactive=False)

    def repair(self) -> None:
        if not self.health:
            return
        component = next_repair_component(self.health)
        if component in ("reshade", "luma"):
            self.confirm_install(component)
        elif component == "renodx":
            if self.renodx.mod:
                self.renodx_row.install()
            else:
                self.window.error("The installed RenoDX add-on is no longer in the catalog, so it can't be repaired automatically.")
        elif component in ("reframework", "asi", "optiscaler", "neural"):
            self.confirm_install(component)
        elif component == "limiter":
            install = self.install
            if install and install.limiter_id:
                self.confirm_install(f"limiter:{install.limiter_id}")
        elif component and component.startswith("shaders:"):
            self.shaders_row.install_pack(component.removeprefix("shaders:"))
        elif component and component.startswith("addon:"):
            self.addons_row.install_addon(component.removeprefix("addon:"))

    # -- Launch options -------------------------------------------------------
    def apply_launch_options(self, then: Callable[[], None] | None = None) -> None:
        game = self.game
        if not game:
            return
        launchers = self.services.launchers
        proxy, arguments = self.desired_launch()
        hdr = self.launch_group.hdr_enabled()
        env = self.launch_group.extra_env()
        name = launchers.display_name(game)

        def apply() -> None:
            try:
                launchers.apply(game, proxy, arguments, hdr, env)
            except LaunchOptionError as error:
                self.window.error(str(error))
                return
            self.refresh()
            self.window.toast(f"{name} launch options updated")
            if then:
                then()

        def close_and_apply() -> None:
            self.set_busy(True, f"Closing {name}…")

            def finished(closed: object) -> None:
                self.set_busy(False)
                if closed:
                    apply()
                else:
                    self.window.error(f"{name} is still running. Close it from its menu, then try again.")

            run_in_background(lambda: launchers.close_launcher(game), finished)

        def check_running(running: object) -> None:
            if not running:
                apply()
            elif launchers.can_close(game):
                confirm(
                    self.window, f"{name} is running", launchers.running_note(game)
                    + f" ShaderDeck can close {name}, apply the change and leave it closed.",
                    f"Close {name} and Apply", close_and_apply,
                )
            else:
                confirm(self.window, f"{name} is running", launchers.running_note(game), "Apply", apply)

        run_in_background(lambda: launchers.launcher_running(game), check_running)

    def sync_launch_options(self) -> None:
        """After a mod adds or drops a DLL, update launch options ShaderDeck already manages."""
        game = self.game
        if not game or not self.services.launchers.backend(game):
            return
        status = self.services.launchers.status(game)
        record = status.record
        proxy, arguments = self.desired_launch()
        env = self.launch_group.extra_env()
        if status.state == "configured" and record and (
                record.proxy != proxy or tuple(record.arguments) != arguments
                or dict(getattr(record, "env", None) or {}) != env):
            self.apply_launch_options()

    def remove_launch_options(self) -> None:
        game = self.game
        if not game:
            return
        name = self.services.launchers.display_name(game)

        def remove() -> None:
            try:
                self.services.launchers.remove(game)
            except LaunchOptionError as error:
                self.window.error(str(error))
                return
            self.refresh()
            self.window.toast(f"Previous {name} launch options restored")

        confirm(
            self.window, "Restore previous launch options?",
            f"ShaderDeck will put back the exact {name} launch options from before it changed them.",
            "Restore", remove, destructive=True,
        )

    # -- Removal ----------------------------------------------------------------
    def confirm_remove(self, component: str) -> None:
        name = COMPONENT_NAMES.get(component, component)
        if component == "limiter" and self.install and self.install.limiter_id:
            name = self.limiter(self.install.limiter_id).name
        if component == "reshade":
            body = ("RenoDX, Luma and shader packs depend on ReShade, so ShaderDeck removes them too. "
                    "Only unchanged managed files are deleted, and any files they replaced are restored.")
        else:
            body = f"Only unchanged {name} files installed by ShaderDeck are removed. Other mods stay installed."
        if self.game:
            body += leftovers_text([path.name for path in self.services.installer.edited_files(self.game.id, component)])
        confirm(self.window, f"Remove {name}?", body, f"Remove {name}", lambda: self.remove(component), destructive=True)

    def confirm_remove_all(self) -> None:
        confirm(
            self.window, "Remove all mods?",
            "Only files installed by ShaderDeck are removed, and anything they replaced is restored."
            + (leftovers_text([path.name for path in self.services.installer.edited_files(self.game.id, None)])
               if self.game else ""),
            "Remove All", lambda: self.remove(None), destructive=True,
        )

    def remove(self, component: str | None) -> None:
        game = self.game
        if not game:
            return
        install = self.install
        source = bool(install and "Source Engine (generic" in (install.renodx_name or ""))
        proxy = installed_reshade_target(install)[0] if install else ""
        if (component in (None, "reshade")) and proxy == VULKAN_PROXY and not self._guard_vulkan(proxy):
            return
        try:
            if component:
                self.services.installer.remove_component(game.id, component)
            else:
                self.services.installer.uninstall(game.id)
        except Exception as error:  # noqa: BLE001
            self.window.error(str(error))
            return
        note = None
        if source and component in (None, "reshade", "renodx") and self.services.launchers.backend(game):
            try:
                if component == "renodx":
                    self.services.launchers.apply(game, launch_dlls(self.install, "d3d9.dll"), (),
                                                  self.launch_group.hdr_enabled(), self.launch_group.extra_env())
                else:
                    self.services.launchers.remove(game)
            except Exception as error:  # noqa: BLE001
                note = f"Files removed, but launch options need attention: {error}"
        self.after_change()
        self.window.toast(note or (f"{COMPONENT_NAMES.get(component or '', 'Mods')} removed" if component else "All mods removed"))
        if component in ("reframework", "asi", "optiscaler", "neural"):
            self.sync_launch_options()

    # -- Launch -----------------------------------------------------------------
    def play(self) -> None:
        if self.game and can_launch(self.game):
            try:
                self.window.start_game(self.game)
            except GLib.Error as error:
                self.window.error(f"Could not start the game: {error.message}")


