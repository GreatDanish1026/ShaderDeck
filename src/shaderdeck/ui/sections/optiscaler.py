from __future__ import annotations

from typing import TYPE_CHECKING

from gi.repository import Adw, Gtk

from ... import optiscaler
from ...installer import pe_architecture
from ...vulkan import VULKAN_PROXY
from ...status import hidden_names_note, optiscaler_name_note, optiscaler_view
from ..widgets import Badge, button, open_uri, run_in_background, set_action_button

if TYPE_CHECKING:
    from ..game_page import GamePage


class OptiScalerRow(Adw.ExpanderRow):
    """OptiScaler: the DLL name it loads as, DLSS inputs on AMD/Intel, and how to use it in game."""

    def __init__(self, page: "GamePage"):
        super().__init__(use_markup=False, title="OptiScaler", subtitle_lines=3)
        self.page = page
        self.names: list[str] = []
        self.notes: dict[str, str] = {}
        self.hidden = ""
        self._syncing = False
        self.badge = Badge()
        self.action = button("Install", lambda: page.confirm_install("optiscaler"))
        # ExpanderRow packs suffixes from the end, so this shows badge, then button.
        self.add_suffix(self.action)
        self.add_suffix(self.badge)

        self.name_row = Adw.ComboRow(use_markup=False, model=Gtk.StringList(), subtitle_lines=0)
        self.name_row.set_title("Install as")
        self.name_row.connect("notify::selected", lambda *_: self._update_name_row())
        self.rename = button("Rename", lambda: page.confirm_install("optiscaler:rename"))
        self.rename.set_valign(Gtk.Align.CENTER)
        self.name_row.add_suffix(self.rename)
        self.add_row(self.name_row)

        self.dlss_row = Adw.SwitchRow(use_markup=False, active=True)
        self.dlss_row.set_title("DLSS inputs on AMD and Intel")
        self.dlss_row.set_subtitle("Reports an NVIDIA GPU so the game offers DLSS, which OptiScaler turns into FSR "
                                   "or XeSS. Needed for DLSS frame generation. No effect on NVIDIA GPUs.")
        self.dlss_row.connect("notify::active", lambda *_: self._dlss_changed())
        self.add_row(self.dlss_row)

        usage = Adw.ActionRow(use_markup=False, subtitle_lines=0)
        usage.set_title("In the game")
        usage.set_subtitle("Choose DLSS, FSR or XeSS in the game's settings, then press Insert to open "
                           "OptiScaler's menu and pick the upscaler it becomes.")
        self.add_row(usage)

        about = Adw.ActionRow(use_markup=False, activatable=True, subtitle_lines=0)
        about.set_title("OptiScaler wiki")
        about.set_subtitle("Compatibility list, known issues and frame generation options. "
                           "Installing adds about 300 MB to the game folder.")
        about.add_suffix(Gtk.Image.new_from_icon_name("adw-external-link-symbolic"))
        about.connect("activated", lambda *_: open_uri(optiscaler.WIKI_URL))
        self.add_row(about)

        self.remove_row = Adw.ActionRow(use_markup=False, subtitle_lines=0)
        self.remove_row.set_title("Remove OptiScaler")
        self.remove_row.set_subtitle("Files it replaced come back; ReShade returns to its own name")
        self.remove_row.add_suffix(button("Remove", lambda: page.confirm_remove("optiscaler"), destructive=True))
        self.add_row(self.remove_row)

    def selected_name(self) -> str | None:
        index = self.name_row.get_selected()
        return self.names[index] if 0 <= index < len(self.names) else None

    def dlss_inputs(self) -> bool:
        return self.dlss_row.get_active()

    def _dlss_changed(self) -> None:
        page = self.page
        install = page.install
        if self._syncing or not page.game or not install or not install.optiscaler_dll:
            return
        enabled = self.dlss_inputs()
        game_id = page.game.id

        def done(_value: object) -> None:
            page.after_change()
            page.window.toast("DLSS inputs turned on" if enabled else "DLSS inputs turned off")

        def failed(error: BaseException) -> None:
            page.window.error(str(error))
            page.refresh()

        run_in_background(lambda: page.services.installer.set_optiscaler_dlss_inputs(game_id, enabled), done, failed)

    def _update_name_row(self) -> None:
        name = self.selected_name()
        self.name_row.set_subtitle("\n".join(
            part for part in (optiscaler_name_note(self.notes.get(name or "", "")), self.hidden) if part))
        installed = self.page.install.optiscaler_dll if self.page.install else None
        renaming = bool(installed and name and name.casefold() != installed.casefold())
        self.rename.set_visible(renaming)
        self.rename.set_label(f"Rename to {name}" if renaming else "Rename")
        self.rename.set_sensitive(not self.page.busy and bool(self.page.game and self.page.game.is_ready))

    def _refresh_names(self, vulkan: bool) -> None:
        page = self.page
        install = page.install
        owners = page.services.installer.dll_owners(install, page.game.executable.parent)
        choices = optiscaler.name_choices(owners, install.optiscaler_dll if install else None, vulkan)
        names = [name for name, _note in choices]
        self.notes = dict(choices)
        self.hidden = hidden_names_note(optiscaler.hidden_names(owners, install.optiscaler_dll if install else None))
        if names != self.names:
            previous = self.selected_name()
            self.names = names
            self.name_row.set_model(Gtk.StringList.new(names))
            keep = previous if previous in names else optiscaler.pick_default(choices, vulkan)
            if keep in names:
                self.name_row.set_selected(names.index(keep))
        self._update_name_row()

    def refresh(self) -> None:
        page = self.page
        game = page.game
        if not game:
            return
        try:
            supported = bool(game.executable) and pe_architecture(game.executable) == 64
        except Exception:  # noqa: BLE001 - unreadable exe: hide until it can be checked
            supported = False
        install = page.install
        installed = bool(install and install.optiscaler_dll)
        self.set_visible(supported or installed)
        if not self.get_visible():
            return
        latest = page.state.artifact_versions.get(optiscaler.LATEST_URL)
        view = optiscaler_view(game, install, page.health, latest)
        view = page.gate(view)
        self.set_subtitle(view.subtitle)
        self.badge.show_view(view)
        self._refresh_names(page.selected_proxy() == VULKAN_PROXY)
        set_action_button(self.action, view, False)
        self.action.set_sensitive(view.action_enabled and not page.busy and not page.install_blocked
                                  and (self.selected_name() is not None or installed))
        self._syncing = True
        if installed:
            self.dlss_row.set_active(install.optiscaler_dlss_inputs)
        self._syncing = False
        self.dlss_row.set_sensitive(not page.busy)
        self.remove_row.set_visible(installed)
