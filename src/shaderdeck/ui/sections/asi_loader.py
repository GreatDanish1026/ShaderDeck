from __future__ import annotations

from typing import TYPE_CHECKING

from gi.repository import Adw, Gtk

from ... import asi_loader
from ...installer import pe_architecture
from ...status import asi_name_action, asi_plugins_text, asi_view, hidden_names_note
from ..widgets import Badge, button, open_folder, open_uri, set_action_button

if TYPE_CHECKING:
    from ..game_page import GamePage


class AsiLoaderRow(Adw.ExpanderRow):
    """Ultimate ASI Loader: pick the DLL name it loads as, see the plugins it will load."""

    def __init__(self, page: "GamePage"):
        super().__init__(use_markup=False, title="ASI Loader", subtitle_lines=3)
        self.page = page
        self.names: list[str] = []
        self.notes: dict[str, str] = {}
        self.hidden = ""
        self.badge = Badge()
        self.action = button("Install", lambda: page.confirm_install("asi"))
        # ExpanderRow packs suffixes from the end, so this shows badge, then button.
        self.add_suffix(self.action)
        self.add_suffix(self.badge)

        self.name_row = Adw.ComboRow(use_markup=False, model=Gtk.StringList(), subtitle_lines=0)
        self.name_row.set_title("Install as")
        self.name_row.connect("notify::selected", lambda *_: self._update_name_row())
        self.rename = button("Rename", lambda: page.confirm_install("asi:rename"))
        self.rename.set_valign(Gtk.Align.CENTER)
        self.name_row.add_suffix(self.rename)
        self.add_row(self.name_row)

        self.plugins_row = Adw.ActionRow(use_markup=False, subtitle_lines=0)
        self.plugins_row.set_title("Plugins")
        self.plugins_row.add_suffix(button("Open Folder", self._open_folder, flat=True))
        self.add_row(self.plugins_row)

        about = Adw.ActionRow(use_markup=False, activatable=True, subtitle_lines=0)
        about.set_title("About Ultimate ASI Loader")
        about.set_subtitle("By ThirteenAG. A game file that already uses the chosen name keeps loading: "
                           "ShaderDeck chains it as <name>Hooked.dll and puts it back on removal.")
        about.add_suffix(Gtk.Image.new_from_icon_name("adw-external-link-symbolic"))
        about.connect("activated", lambda *_: open_uri(asi_loader.PAGE_URL))
        self.add_row(about)

        self.remove_row = Adw.ActionRow(use_markup=False, subtitle_lines=0)
        self.remove_row.set_title("Remove ASI Loader")
        self.remove_row.set_subtitle("Plugins stay in the game folder; ReShade and other mods stay installed")
        self.remove_row.add_suffix(button("Remove", lambda: page.confirm_remove("asi"), destructive=True))
        self.add_row(self.remove_row)

    def selected_name(self) -> str | None:
        index = self.name_row.get_selected()
        return self.names[index] if 0 <= index < len(self.names) else None

    def _open_folder(self) -> None:
        game = self.page.game
        if game and game.executable:
            scripts = game.executable.parent / "scripts"
            open_folder(scripts if scripts.is_dir() else game.executable.parent)

    def _update_name_row(self) -> None:
        name = self.selected_name()
        note = self.notes.get(name or "", "")
        text = ("Recommended for most games" if note == "recommended"
                else "Installed under this name" if note == "installed"
                else "If plugins don't load, try another name")
        self.name_row.set_subtitle("\n".join(part for part in (text, self.hidden) if part))
        action = asi_name_action(self.page.install, name)
        self.rename.set_visible(action is not None)
        self.rename.set_label(f"Rename to {name}" if action else "Rename")
        self.rename.set_sensitive(not self.page.busy and bool(self.page.game and self.page.game.is_ready))

    def _refresh_names(self, bits: int) -> None:
        page = self.page
        game, install = page.game, page.install
        owners = page.services.installer.dll_owners(install, game.executable.parent)
        choices = asi_loader.name_choices(bits, game.name, owners, install.asi_dll if install else None)
        available = [choice for choice in choices if choice.available]
        names = [choice.name for choice in available]
        self.notes = {choice.name: choice.note for choice in available}
        self.hidden = hidden_names_note([(choice.name, choice.note) for choice in choices if not choice.available])
        if names != self.names:
            previous = self.selected_name()
            self.names = names
            self.name_row.set_model(Gtk.StringList.new(names))
            keep = previous if previous in names else asi_loader.default_name(available)
            if keep in names:
                self.name_row.set_selected(names.index(keep))
        self._update_name_row()

    def refresh(self) -> None:
        page = self.page
        game = page.game
        if not game:
            return
        self.set_visible(bool(game.executable))
        if not game.executable:
            return
        install = page.install
        try:
            bits = pe_architecture(game.executable)
        except Exception:  # noqa: BLE001 - not readable yet: offer the 64-bit names
            bits = 64
        plugins = asi_loader.count_plugins(game.executable.parent)
        latest = page.state.artifact_versions.get(asi_loader.url(bits))
        view = asi_view(game, install, page.health, latest, plugins)
        view = page.gate(view)
        self.set_subtitle(view.subtitle)
        self.badge.show_view(view)
        self._refresh_names(bits)
        set_action_button(self.action, view, False)
        self.action.set_sensitive(view.action_enabled and not page.busy and not page.install_blocked
                                  and (self.selected_name() is not None or bool(install and install.asi_dll)))
        self.plugins_row.set_subtitle(asi_plugins_text(plugins))
        self.remove_row.set_visible(bool(install and install.asi_dll))
