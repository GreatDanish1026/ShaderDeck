from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from gi.repository import Adw, Gtk

from ... import neural
from ...downloads import downloads_dir
from ...installer import pe_architecture
from ...status import NEURAL_INTRO, neural_view
from ...updates import installed_proxy
from ...upscalers import NVIDIA_VENDOR
from ..widgets import Badge, button, open_file, open_uri, run_in_background, set_action_button

if TYPE_CHECKING:
    from ..game_page import GamePage


class NeuralRow(Adw.ExpanderRow):
    """DLSS 5 neural rendering (addon-dlssnr-linux). Shown on NVIDIA computers, and wherever it is installed."""

    def __init__(self, page: "GamePage"):
        super().__init__(use_markup=False, title="Neural rendering", subtitle_lines=3)
        self.page = page
        self.model: Path | None = None   # the file the user chose (or found in Downloads), for the next install
        self.model_found = False         # self.model was picked up from the Downloads folder
        self.model_kind: str | None = None
        self._model_game: str | None = None
        self.badge = Badge()
        self.action = button("Install", lambda: page.confirm_install("neural"), suggested=True)
        self.add_suffix(self.action)
        self.add_suffix(self.badge)

        about = Adw.ActionRow(use_markup=False, activatable=True, subtitle_lines=0)
        about.set_title("About DLSSNR Linux")
        about.set_subtitle(
            "A ReShade add-on by NapXDD that runs NVIDIA's DLSS 5 model under Proton, where the official route fails. "
            "It works on the frames from the game's own DLSS Super Resolution.")
        about.add_suffix(Gtk.Image.new_from_icon_name("adw-external-link-symbolic"))
        about.connect("activated", lambda *_: open_uri(neural.PAGE))
        self.add_row(about)

        self.model_row = Adw.ActionRow(use_markup=False, subtitle_lines=0)
        self.model_row.set_title(f"NVIDIA model ({neural.MODEL})")
        self.model_button = button("Choose File…", self._choose_model)
        self.model_button.set_valign(Gtk.Align.CENTER)
        self.model_row.add_suffix(self.model_button)
        self.add_row(self.model_row)

        usage = Adw.ActionRow(use_markup=False, subtitle_lines=0, activatable=True)
        usage.set_title("Using it")
        usage.set_subtitle(
            "Turn on DLSS in the game's graphics settings. Then open ReShade (Home key) › Add-ons › DLSSNR Linux "
            "for its settings; F10 switches the effect on and off. Games that work are listed on the add-on's wiki.")
        usage.add_suffix(Gtk.Image.new_from_icon_name("adw-external-link-symbolic"))
        usage.connect("activated", lambda *_: open_uri(neural.TESTED_GAMES))
        self.add_row(usage)

        self.remove_row = Adw.ActionRow(use_markup=False, subtitle_lines=0)
        self.remove_row.set_title("Remove neural rendering")
        self.remove_row.set_subtitle("ReShade and other mods stay installed")
        self.remove_row.add_suffix(button("Remove", lambda: page.confirm_remove("neural"), destructive=True))
        self.add_row(self.remove_row)

    # -- model --------------------------------------------------------------------------------
    def _choose_model(self) -> None:
        open_file(self.page.window, f"Choose {neural.MODEL}", "NVIDIA model", [neural.MODEL, "*.dll"],
                  self._model_chosen, Path.home() / "Downloads")

    def _model_chosen(self, path: Path) -> None:
        if not neural.looks_like_model(path):
            self.page.window.error(f"{path.name} isn't NVIDIA's neural rendering model. It is a large file named "
                                   f"{neural.MODEL}.")
            return
        self._use_model(path, found=False)

    def _use_model(self, path: Path, found: bool) -> None:
        self.model, self.model_kind, self.model_found = path, None, found
        self.refresh()
        game_id = self._model_game

        def done(kind: object) -> None:
            if self.model == path and self._model_game == game_id:
                self.model_kind = str(kind)
                self.refresh()

        run_in_background(lambda: neural.model_kind(path), done, lambda _error: None)

    def game_model(self) -> Path | None:
        """A DLSS 5 game's own model beside its exe (not one ShaderDeck placed)."""
        game = self.page.game
        install = self.page.install
        if not game or not game.executable:
            return None
        path = game.executable.parent / neural.MODEL
        if not path.is_file():
            return None
        if install and any(item.component == "neural" and Path(item.path) == path for item in install.files):
            return None
        return path

    def _look_in_downloads(self) -> None:
        """Before the first install in a game, use a model already in the Downloads folder."""
        install = self.page.install
        if self.model or (install and install.neural_name) or self.game_model():
            return
        found = neural.downloaded_model(downloads_dir())
        if found:
            self._use_model(found, found=True)

    def _model_text(self, install_kind: str | None) -> str:
        if self.model:
            where = "Found in your Downloads folder: " if self.model_found else ""
            if self.model_kind is None:
                return f"{where}{self.model} · checking…"
            return f"{where}{self.model} · {neural.model_text(self.model_kind)}"
        if self.game_model():
            return neural.model_text(neural.MODEL_GAME)
        if install_kind:
            return neural.model_text(install_kind) + ". Choose another file to replace it."
        return ("ShaderDeck can't download it: NVIDIA doesn't publish it for redistribution. Put a copy in your "
                "Downloads folder, or choose one elsewhere. The add-on was tested with one build; others can crash the game after a while.")

    # -- refresh ------------------------------------------------------------------------------
    def blockers(self) -> list[str]:
        page = self.page
        game = page.game
        install = page.install
        bits = None
        if game and game.executable:
            try:
                bits = pe_architecture(game.executable)
            except Exception:  # noqa: BLE001
                bits = None
        has_reshade = bool(install and install.reshade_version)
        return neural.blockers(NVIDIA_VENDOR in page.state.gpu_vendors, bits, has_reshade,
                               installed_proxy(install) if install and has_reshade else None)

    def refresh(self) -> None:
        page = self.page
        game = page.game
        if not game:
            return
        if self._model_game != game.id:
            self._model_game = game.id
            self.model = self.model_kind = None
            self.model_found = False
        install = page.install
        installed = bool(install and install.neural_name)
        blockers = [] if installed else self.blockers()
        # Never possible here (no NVIDIA card, a 32-bit game): don't show the row at all.
        never = any("NVIDIA" in reason or "64-bit" in reason for reason in blockers)
        self.set_visible(installed or (bool(game.executable) and not never))
        if not self.get_visible():
            return
        needs_reshade = bool(blockers) and blockers[0].startswith("Install ReShade")
        self.set_sensitive(not needs_reshade)
        if needs_reshade:
            # Like Shader packs and ReShade add-ons: greyed out until ReShade is in.
            self.set_expanded(False)
            self.set_subtitle(self.page.reshade_hint() + NEURAL_INTRO)
            self.badge.set_visible(False)
            self.action.set_visible(False)
            return
        self.badge.set_visible(True)
        if not blockers and not self.model:
            self._look_in_downloads()
            if self.model:
                return  # _use_model refreshed the row
        ready = bool(self.model or self.game_model())
        latest = page.state.artifact_versions.get(neural.RELEASE_URL)
        view = page.gate(neural_view(game, install, page.health, blockers, ready, latest,
                                     new_model=installed and self.model is not None))
        self.set_subtitle(view.subtitle)
        self.badge.show_view(view)
        set_action_button(self.action, view, page.emphasize_installs and not page.install_blocked)
        self.action.set_sensitive(view.action_enabled and not page.busy and not page.install_blocked
                                  and not (self.model and self.model_kind is None))
        self.model_row.set_subtitle(self._model_text(install.neural_model if installed and install else None))
        self.model_button.set_sensitive(not page.busy and not blockers)
        self.model_button.set_visible(self.game_model() is None)
        self.model_button.set_label("Choose Another File…" if self.model else "Choose File…")
        self.remove_row.set_visible(installed)
