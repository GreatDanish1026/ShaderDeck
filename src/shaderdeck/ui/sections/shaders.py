from __future__ import annotations

from typing import TYPE_CHECKING

from gi.repository import Adw, Gtk

from ... import progress
from ...installer import FileConflict
from ...status import conflict_text
from ...shaders import CATEGORIES, PACKS_BY_ID, SHADER_PACKS, STANDARD_PACK, ShaderPack, dependents_of
from ..widgets import Badge, button, confirm, open_uri, run_in_background

if TYPE_CHECKING:
    from ..game_page import GamePage


class PackRow(Adw.ActionRow):
    def __init__(self, section: "ShaderPacksRow", pack: ShaderPack):
        super().__init__(use_markup=False, subtitle_lines=2)
        self.set_title(pack.name)
        self.set_subtitle(pack.description)
        self.section = section
        self.pack = pack
        link = button("", lambda: open_uri(pack.url), icon="adw-external-link-symbolic", flat=True,
                      tooltip=f"Open {pack.repo} on GitHub")
        self.add_suffix(link)
        self.badge = Badge()
        self.add_suffix(self.badge)
        self.install_button = button("Install", lambda: section.install_pack(pack.id))
        self.add_suffix(self.install_button)
        self.remove_button = button("", lambda: section.remove_pack(pack.id), icon="user-trash-symbolic",
                                    flat=True, tooltip=f"Remove {pack.name}")
        self.add_suffix(self.remove_button)

    def refresh(self, installed: dict[str, str], updates: dict[str, str], ready: bool, busy: bool) -> None:
        present = self.pack.id in installed
        update = self.pack.id in updates
        self.badge.set_visible(present)
        if present:
            self.badge.set_label("Update" if update else "Installed")
            self.badge.set_tone("accent" if update else "success")
        self.install_button.set_visible(not present or update)
        self.install_button.set_label("Update" if update else "Install")
        self.install_button.set_sensitive(ready and not busy)
        dependents = dependents_of(self.pack.id, installed)
        self.remove_button.set_visible(present)
        self.remove_button.set_sensitive(present and not dependents and not busy)
        if present and dependents:
            names = ", ".join(PACKS_BY_ID[other].name for other in dependents)
            self.remove_button.set_tooltip_text(
                "Other packs rely on these headers" if self.pack.id == STANDARD_PACK else f"{names} uses these files")
        else:
            self.remove_button.set_tooltip_text(f"Remove {self.pack.name}")


class ShaderPacksRow(Adw.ExpanderRow):
    def __init__(self, page: "GamePage"):
        super().__init__(use_markup=False, title="Shader packs", subtitle_lines=2)
        self.page = page
        self.badge = Badge()
        self.add_suffix(self.badge)
        self.rows = [PackRow(self, pack) for pack in SHADER_PACKS]
        for category in CATEGORIES:
            heading = Gtk.Label(label=category, xalign=0, margin_start=12, margin_top=12, margin_bottom=6)
            heading.add_css_class("heading")
            heading.add_css_class("dim-label")
            self.add_row(heading)
            for row in self.rows:
                if row.pack.category == category:
                    self.add_row(row)
        self.updates: dict[str, str] = {}
        self._checked_for: str | None = None

    def refresh(self) -> None:
        page = self.page
        game = page.game
        if not game:
            return
        install = page.install
        installed = dict(install.shader_packs) if install else {}
        has_reshade = bool(install and install.reshade_version)
        if self._checked_for != game.id:
            self.updates = {}
            self._checked_for = game.id
            if installed:
                self._check_updates()
        self.set_sensitive(has_reshade)
        if not has_reshade:
            self.set_subtitle(self.page.reshade_hint() + "Effects go in per-pack folders beside it.")
            self.set_expanded(False)
        elif installed:
            names = [PACKS_BY_ID[key].name for key in installed if key in PACKS_BY_ID]
            self.set_subtitle(", ".join(names))
        else:
            self.set_subtitle("Popular effect collections, including HDR tools")
        self.badge.set_visible(bool(installed))
        update_count = len(self.updates)
        self.badge.set_label(
            f"{update_count} update{'s' if update_count != 1 else ''}" if update_count
            else f"{len(installed)} installed"
        )
        self.badge.set_tone("accent" if update_count else "success")
        ready = bool(game.is_ready and has_reshade and not page.safe_active)
        for row in self.rows:
            row.refresh(installed, self.updates, ready, page.busy)

    def _check_updates(self) -> None:
        page = self.page
        game = page.game
        install = page.install
        if not game or not install:
            return

        def done(value: object) -> None:
            if page.game is game and isinstance(value, dict):
                self.updates = value
                self.refresh()

        run_in_background(lambda: page.services.shaders.updates(install), done)

    def install_pack(self, pack_id: str, allow_backup: bool = False) -> None:
        page = self.page
        game = page.game
        pack = PACKS_BY_ID.get(pack_id)
        if not game or not pack or page.busy:
            return
        page.set_busy(True, f"Installing {pack.name}…")

        def done(_value: object) -> None:
            page.set_busy(False)
            self.updates.pop(pack_id, None)
            page.after_change()
            page.window.toast(f"{pack.name} installed")

        def failed(error: BaseException) -> None:
            page.set_busy(False)
            if isinstance(error, FileConflict):
                heading, body = conflict_text([(c.path.name, c.edited) for c in error.conflicts], "the pack")
                confirm(page.window, heading, body, "Back Up and Continue", lambda: self.install_pack(pack_id, True))
            else:
                page.window.error(str(error))

        reporter = page.window.progress_reporter()

        def work() -> object:
            with progress.reporting(reporter):
                return page.services.shaders.install(game, pack, allow_backup)

        run_in_background(work, done, failed)

    def remove_pack(self, pack_id: str) -> None:
        page = self.page
        game = page.game
        pack = PACKS_BY_ID.get(pack_id)
        if not game or not pack:
            return

        def remove() -> None:
            try:
                page.services.shaders.remove(game, pack_id)
            except Exception as error:  # noqa: BLE001
                page.window.error(str(error))
                return
            page.after_change()
            page.window.toast(f"{pack.name} removed")

        confirm(page.window, f"Remove {pack.name}?",
                "Its effects disappear from ReShade. Presets that use them will show missing effects.",
                "Remove", remove, destructive=True)
