"""Searchable dialog listing every RenoDX and Luma catalog entry."""
from __future__ import annotations

from typing import TYPE_CHECKING

from gi.repository import Adw, Gtk

from ..mod_browser import CatalogEntry, catalog_entries, filter_catalog
from ..status import quality_label
from .widgets import button, open_uri

if TYPE_CHECKING:
    from .window import ShaderDeckWindow

KINDS = ("All", "RenoDX", "Luma")


class ModBrowser(Adw.Dialog):
    def __init__(self, window: "ShaderDeckWindow"):
        super().__init__(title="Browse Mods", content_width=720, content_height=640)
        self.window = window
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        toolbar.add_top_bar(header)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(6)
        box.set_margin_start(18)
        box.set_margin_end(18)
        box.set_margin_bottom(18)
        controls = Gtk.Box(spacing=10)
        self.search = Gtk.SearchEntry(placeholder_text="Search games, authors or status", hexpand=True)
        self.search.connect("search-changed", lambda *_: self.refresh())
        controls.append(self.search)
        self.kind = Adw.ToggleGroup()
        for kind in KINDS:
            self.kind.add(Adw.Toggle(label=kind, name=kind))
        self.kind.set_active_name("All")
        self.kind.connect("notify::active-name", lambda *_: self.refresh())
        controls.append(self.kind)
        box.append(controls)
        self.count = Gtk.Label(xalign=0)
        self.count.add_css_class("dim-label")
        self.count.add_css_class("caption")
        box.append(self.count)
        scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, valign=Gtk.Align.START)
        self.list.add_css_class("boxed-list")
        scroll.set_child(self.list)
        box.append(scroll)
        toolbar.set_content(box)
        self.set_child(toolbar)
        self.set_focus(self.search)
        self.refresh()

    def refresh(self) -> None:
        while row := self.list.get_row_at_index(0):
            self.list.remove(row)
        state = self.window.state
        kind = self.kind.get_active_name() or "All"
        entries = filter_catalog(catalog_entries(state.mods, state.luma_mods), self.search.get_text(), kind)
        total = len(state.mods) + len(state.luma_mods)
        if not total:
            self.count.set_label("The catalogs are still loading or unavailable")
        else:
            self.count.set_label(f"{len(entries)} of {total} mods")
        if not entries:
            row = Adw.ActionRow(use_markup=False, title="No mods match this search")
            row.add_css_class("dim-label")
            self.list.append(row)
            return
        for entry in entries[:400]:
            self.list.append(self._row(entry))

    def _row(self, entry: CatalogEntry) -> Gtk.Widget:
        creator = f" · {entry.creator}" if entry.creator else ""
        subtitle = f"{entry.kind} · {quality_label(entry.status)}{creator}"
        if entry.notes:
            subtitle += f"\n{entry.notes}"
        # Set text after disabling markup; constructor properties apply first.
        row = Adw.ActionRow(use_markup=False, subtitle_lines=3)
        row.set_title(entry.name)
        row.set_subtitle(subtitle)
        row.set_title_selectable(True)
        if entry.source_url:
            row.add_suffix(button("", lambda url=entry.source_url: open_uri(url),
                                  icon="adw-external-link-symbolic", flat=True, tooltip="Open the mod page"))
        page = self.window.page
        if page.game and self._matches_current(entry):
            label = "Install for This Game"
            row.add_suffix(button(label, lambda value=entry: self._install(value), suggested=True))
        return row

    def _matches_current(self, entry: CatalogEntry) -> bool:
        page = self.window.page
        if not page.game or not page.game.is_ready or page.safe_active:
            return False
        if entry.kind == "RenoDX":
            mod = page.renodx.mod
            return bool(mod and mod.name == entry.name and (mod.url or mod.source_url))
        mod = page.luma.mod
        return bool(mod and mod.name == entry.name and mod.url)

    def _install(self, entry: CatalogEntry) -> None:
        self.close()
        if entry.kind == "RenoDX":
            self.window.page.renodx_row.install()
        else:
            self.window.page.confirm_install("luma")
