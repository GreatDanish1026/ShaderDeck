from __future__ import annotations

from typing import TYPE_CHECKING

from gi.repository import Adw, Gtk

from ... import progress
from ...addons import CATEGORIES, Addon
from ...installer import FileConflict, pe_architecture
from ...status import conflict_text
from ..widgets import Badge, button, confirm, open_uri, run_in_background

if TYPE_CHECKING:
    from ..game_page import GamePage


class AddonRow(Adw.ActionRow):
    def __init__(self, section: "AddonsRow", addon: Addon):
        super().__init__(use_markup=False, subtitle_lines=3)
        self.section = section
        self.addon = addon
        self.set_title(addon.name)
        subtitle = addon.description
        if addon.note:
            subtitle = f"{subtitle}\n{addon.note}"
        self.set_subtitle(subtitle)
        if addon.repository:
            by = f" by {addon.author}" if addon.author else ""
            self.add_suffix(button("", lambda: open_uri(addon.repository), icon="adw-external-link-symbolic",
                                   flat=True, tooltip=f"Open {addon.name}{by}"))
        self.badge = Badge()
        self.add_suffix(self.badge)
        self.install_button = button("Install", lambda: section.install_addon(addon.id))
        self.add_suffix(self.install_button)
        self.remove_button = button("", lambda: section.remove_addon(addon.id), icon="user-trash-symbolic",
                                    flat=True, tooltip=f"Remove {addon.name}")
        self.add_suffix(self.remove_button)

    def refresh(self, installed: dict[str, str], updates: dict[str, str], bits: int | None,
                ready: bool, busy: bool) -> None:
        addon = self.addon
        present = addon.id in installed
        update = addon.id in updates
        self.badge.set_visible(present)
        if present:
            self.badge.set_label("Update" if update else "Installed")
            self.badge.set_tone("accent" if update else "success")
        available = bits is None or addon.download(bits) is not None
        rival = next((self.section.addon(other) for other in installed if other != addon.id
                      and addon.group and getattr(self.section.addon(other), "group", None) == addon.group), None)
        self.install_button.set_visible(not present or update)
        if not available:
            self.install_button.set_label("64-bit only")
            self.install_button.set_tooltip_text(f"{addon.name} has no build for 32-bit games")
        elif rival:
            self.install_button.set_label("Switch")
            self.install_button.set_tooltip_text(f"Replaces {rival.name}: both use the same file")
        else:
            self.install_button.set_label("Update" if update else "Install")
            self.install_button.set_tooltip_text(None)
        self.install_button.set_sensitive(ready and available and not busy)
        self.remove_button.set_visible(present)
        self.remove_button.set_sensitive(not busy)


class AddonsRow(Adw.ExpanderRow):
    """ReShade add-ons: ReShade's official list plus RHI's extras."""

    def __init__(self, page: "GamePage"):
        super().__init__(use_markup=False, title="ReShade add-ons", subtitle_lines=2)
        self.page = page
        self.badge = Badge()
        self.add_suffix(self.badge)
        self.rows: list[AddonRow] = []
        self._children: list[Gtk.Widget] = []
        self.updates: dict[str, str] = {}
        self._checked_for: str | None = None
        self._bits: tuple[str, int | None] | None = None
        self._loading = False
        self._build(page.services.addons.known())

    def addon(self, addon_id: str) -> Addon | None:
        return next((row.addon for row in self.rows if row.addon.id == addon_id), None)

    def _build(self, addons: list[Addon]) -> None:
        for child in self._children:
            self.remove(child)
        self._children = []
        self.rows = [AddonRow(self, addon) for addon in addons]
        for category in CATEGORIES:
            members = [row for row in self.rows if row.addon.category == category]
            if not members:
                continue
            label = Gtk.Label(label=category, xalign=0, margin_start=12, margin_top=12, margin_bottom=6)
            label.add_css_class("heading")
            label.add_css_class("dim-label")
            # A real row: ExpanderRow.remove() can't take the row GTK wraps around a bare label.
            heading = Gtk.ListBoxRow(child=label, activatable=False, selectable=False)
            for widget in (heading, *members):
                self.add_row(widget)
                self._children.append(widget)
        footer = Gtk.Label(
            label="From ReShade's official add-on list, plus extras that RHI offers. Add-ons load from beside "
                  "ReShade and show up in its overlay's Add-ons tab.",
            xalign=0, wrap=True, margin_start=12, margin_end=12, margin_top=10, margin_bottom=10)
        footer.add_css_class("caption")
        footer.add_css_class("dim-label")
        footer_row = Gtk.ListBoxRow(child=footer, activatable=False, selectable=False)
        self.add_row(footer_row)
        self._children.append(footer_row)

    def _load_catalog(self) -> None:
        if self._loading:
            return
        self._loading = True
        services = self.page.services

        def done(value: object) -> None:
            self._loading = False
            if isinstance(value, list) and [a.id for a in value] != [row.addon.id for row in self.rows]:
                self._build(value)
            self.refresh()

        def failed(_error: BaseException) -> None:
            self._loading = False

        run_in_background(lambda: services.addons.catalog(), done, failed)

    def _game_bits(self) -> int | None:
        game = self.page.game
        if not game or not game.executable:
            return None
        key = str(game.executable)
        if not self._bits or self._bits[0] != key:
            try:
                self._bits = (key, pe_architecture(game.executable))
            except Exception:  # noqa: BLE001
                self._bits = (key, None)
        return self._bits[1]

    def refresh(self) -> None:
        page = self.page
        game = page.game
        if not game:
            return
        if page.services.addons._catalog is None:
            self._load_catalog()
        install = page.install
        installed = dict(install.addons) if install else {}
        has_reshade = bool(install and install.reshade_version)
        if self._checked_for != game.id:
            self.updates = {}
            self._checked_for = game.id
            if installed:
                self._check_updates()
        self.set_sensitive(has_reshade)
        if not has_reshade:
            self.set_subtitle(self.page.reshade_hint() + "Add-ons extend it with HDR output, screenshots and tools.")
            self.set_expanded(False)
        elif installed:
            names = [addon.name for key in installed if (addon := self.addon(key))]
            self.set_subtitle(", ".join(names) or f"{len(installed)} installed")
        else:
            self.set_subtitle("HDR output and metadata, effect placement, screenshot tools and more")
        self.badge.set_visible(bool(installed))
        update_count = len(self.updates)
        self.badge.set_label(
            f"{update_count} update{'s' if update_count != 1 else ''}" if update_count
            else f"{len(installed)} installed"
        )
        self.badge.set_tone("accent" if update_count else "success")
        ready = bool(game.is_ready and has_reshade and not page.safe_active and not page.install_blocked)
        bits = self._game_bits()
        for row in self.rows:
            row.refresh(installed, self.updates, bits, ready, page.busy)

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

        run_in_background(lambda: page.services.addons.updates(install), done, lambda _error: None)

    def install_addon(self, addon_id: str, allow_backup: bool = False) -> None:
        page = self.page
        game = page.game
        addon = self.addon(addon_id)
        if not game or not addon or page.busy:
            return
        page.set_busy(True, f"Installing {addon.name}…")

        def done(_value: object) -> None:
            page.set_busy(False)
            self.updates.pop(addon_id, None)
            page.after_change()
            page.window.toast(f"{addon.name} installed")

        def failed(error: BaseException) -> None:
            page.set_busy(False)
            if isinstance(error, FileConflict):
                heading, body = conflict_text([(c.path.name, c.edited) for c in error.conflicts], "the add-on")
                confirm(page.window, heading, body, "Back Up and Continue", lambda: self.install_addon(addon_id, True))
            else:
                page.window.error(str(error))

        reporter = page.window.progress_reporter()

        def work() -> object:
            with progress.reporting(reporter):
                return page.services.addons.install(game, addon, allow_backup)

        run_in_background(work, done, failed)

    def remove_addon(self, addon_id: str) -> None:
        page = self.page
        game = page.game
        addon = self.addon(addon_id)
        name = addon.name if addon else addon_id
        if not game:
            return

        def remove() -> None:
            try:
                page.services.addons.remove(game, addon_id)
            except Exception as error:  # noqa: BLE001
                page.window.error(str(error))
                return
            page.after_change()
            page.window.toast(f"{name} removed")

        confirm(page.window, f"Remove {name}?", "ReShade and its effects stay installed.",
                "Remove", remove, destructive=True)
