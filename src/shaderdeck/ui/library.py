"""The sidebar game library: search, grouped list and per-game summaries."""
from __future__ import annotations

from typing import TYPE_CHECKING, Callable

from gi.repository import Adw, Gtk, Pango

from ..models import Game, GameInstall
from .widgets import CoverArt

if TYPE_CHECKING:
    from .window import ShaderDeckWindow

GROUPS = ("Modded", "Ready to mod", "Needs attention", "Native Linux")


def group_for(game: Game, install: GameInstall | None) -> str:
    if install and install.files:
        return GROUPS[0]
    if game.is_ready:
        return GROUPS[1]
    if game.native_linux and not game.executable:
        return GROUPS[3]
    return GROUPS[2]


def summary_for(game: Game, install: GameInstall | None) -> str:
    if install and install.files:
        parts = []
        if install.reshade_version:
            parts.append("ReShade")
        if install.renodx_name:
            parts.append("RenoDX")
        if install.luma_name:
            parts.append("Luma")
        if install.shader_packs:
            count = len(install.shader_packs)
            parts.append(f"{count} pack{'s' if count != 1 else ''}")
        if install.addons:
            count = len(install.addons)
            parts.append(f"{count} add-on{'s' if count != 1 else ''}")
        return " · ".join(parts) or "Managed files"
    if game.is_ready:
        return game.store
    if game.native_linux and not game.executable:
        return f"{game.store} · Linux build"
    return f"{game.store} · Executable not found"


class GameRow(Gtk.ListBoxRow):
    def __init__(self, window: "ShaderDeckWindow", game: Game):
        super().__init__()
        self.game = game
        self.group = GROUPS[1]
        # Launchers, tools and DLC that RHI's blacklist names; shown only when a search matches.
        self.hidden = False
        self.order = (1, game.name.casefold())
        box = Gtk.Box(spacing=12, margin_top=4, margin_bottom=4)
        self.art = CoverArt(36, 50)
        self.art.show_game(game.name)
        # Pictures take their image's natural width; clamp landscape art.
        box.append(Adw.Clamp(maximum_size=36, child=self.art, tightening_threshold=36))
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER, hexpand=True)
        # Long names wrap to a second line; past that the full name is in a tooltip.
        self.name = Gtk.Label(label=game.name, xalign=0, ellipsize=3, wrap=True, lines=2,
                              wrap_mode=Pango.WrapMode.WORD_CHAR, natural_wrap_mode=Gtk.NaturalWrapMode.WORD)
        self.name.add_css_class("heading")
        self.name.set_has_tooltip(True)
        self.name.connect("query-tooltip", self._name_tooltip)
        self.summary = Gtk.Label(xalign=0, ellipsize=3)
        self.summary.add_css_class("dim-label")
        self.summary.add_css_class("caption")
        text.append(self.name)
        text.append(self.summary)
        box.append(text)
        self.dot = Gtk.Box(valign=Gtk.Align.CENTER, tooltip_text="Updates available")
        self.dot.add_css_class("update-dot")
        box.append(self.dot)
        self.set_child(box)
        if game.cover_url:
            window.load_artwork(game.cover_url, self.art.picture)

    def _name_tooltip(self, label: Gtk.Label, _x: int, _y: int, _keyboard: bool, tooltip: Gtk.Tooltip) -> bool:
        if not label.get_layout().is_ellipsized():
            return False
        tooltip.set_text(self.game.name)
        return True

    def update(self, install: GameInstall | None, has_update: bool) -> str:
        self.summary.set_label(summary_for(self.game, install))
        self.dot.set_visible(has_update)
        group = group_for(self.game, install)
        self.group = group
        self.order = (GROUPS.index(group), self.game.name.casefold())
        return group


class Library(Gtk.Box):
    def __init__(self, window: "ShaderDeckWindow", on_select: Callable[[Game], None]):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.window = window
        self.on_select = on_select
        self.rows: dict[str, GameRow] = {}

        self.search = Gtk.SearchEntry(placeholder_text="Search games", margin_start=12, margin_end=12, margin_top=6)
        self.search.connect("search-changed", lambda *_: self.list.invalidate_filter())
        self.append(self.search)

        self.stack = Gtk.Stack(vexpand=True)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.list.add_css_class("navigation-sidebar")
        self.list.set_filter_func(self._filter)
        self.list.set_sort_func(self._sort)
        self.list.set_header_func(self._header)
        self.list.connect("row-selected", self._selected)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        scroll.set_child(self.list)
        self.stack.add_named(scroll, "list")

        loading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, valign=Gtk.Align.CENTER)
        loading.append(Adw.Spinner(width_request=32, height_request=32))
        loading_label = Gtk.Label(label="Scanning game libraries…")
        loading_label.add_css_class("dim-label")
        loading.append(loading_label)
        self.stack.add_named(loading, "loading")

        empty = Adw.StatusPage(
            icon_name="applications-games-symbolic", title="No Games Found",
            description="Install a Windows game with Steam, Heroic, Lutris or Bottles, or add an executable with the + button.",
        )
        empty.add_css_class("compact")
        self.stack.add_named(empty, "empty")
        self.append(self.stack)

        self.count = Gtk.Label(xalign=0, margin_start=14, margin_bottom=8)
        self.count.add_css_class("dim-label")
        self.count.add_css_class("caption")
        self.append(self.count)
        self.stack.set_visible_child_name("loading")

    # -- Content ----------------------------------------------------------------
    def set_loading(self) -> None:
        if not self.rows:
            self.stack.set_visible_child_name("loading")
        self.count.set_label("Scanning…")

    def set_games(self, games: list[Game]) -> None:
        selected = self.selected_game()
        while row := self.list.get_row_at_index(0):
            self.list.remove(row)
        self.rows = {}
        for game in games:
            row = GameRow(self.window, game)
            self.rows[game.id] = row
            self.list.append(row)
        self.refresh_rows()
        self.stack.set_visible_child_name("list" if games else "empty")
        if selected and selected.id in self.rows:
            self.list.select_row(self.rows[selected.id])

    def refresh_rows(self) -> None:
        installs = self.window.services.store.all()
        updates = self.window.state.games_with_updates
        rules = self.window.services.rules.current
        for game_id, row in self.rows.items():
            install = installs.get(game_id)
            row.update(install, game_id in updates)
            row.hidden = (install is None and row.game.store != "Custom"
                          and rules.is_blacklisted(row.game.name))
        self.list.invalidate_filter()
        self.list.invalidate_sort()
        self.list.invalidate_headers()
        modded = sum(1 for row in self.rows.values() if row.group == GROUPS[0])
        shown = sum(1 for row in self.rows.values() if not row.hidden)
        text = f"{shown} games"
        if modded:
            text += f" · {modded} modded"
        if updates:
            text += f" · {len(updates)} with updates"
        self.count.set_label(text)

    def selected_game(self) -> Game | None:
        row = self.list.get_selected_row()
        return row.game if isinstance(row, GameRow) else None

    def select(self, game_id: str) -> None:
        if game_id in self.rows:
            self.list.select_row(self.rows[game_id])

    # -- ListBox callbacks ---------------------------------------------------------
    def _filter(self, row: Gtk.ListBoxRow) -> bool:
        query = self.search.get_text().casefold().strip()
        if not query:
            return not row.hidden  # type: ignore[attr-defined]
        return query in row.game.name.casefold()  # type: ignore[attr-defined]

    @staticmethod
    def _sort(first: Gtk.ListBoxRow, second: Gtk.ListBoxRow) -> int:
        a, b = first.order, second.order  # type: ignore[attr-defined]
        return (a > b) - (a < b)

    @staticmethod
    def _header(row: Gtk.ListBoxRow, before: Gtk.ListBoxRow | None) -> None:
        group = row.group  # type: ignore[attr-defined]
        if before is not None and before.group == group:  # type: ignore[attr-defined]
            row.set_header(None)
            return
        label = Gtk.Label(label=group, xalign=0, margin_start=12, margin_top=12 if before else 4, margin_bottom=4)
        label.add_css_class("heading")
        label.add_css_class("dim-label")
        label.add_css_class("caption-heading")
        row.set_header(label)

    def _selected(self, _list: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if isinstance(row, GameRow):
            self.on_select(row.game)
