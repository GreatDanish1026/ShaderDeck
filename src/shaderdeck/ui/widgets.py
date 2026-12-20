"""Small reusable widgets and dialog helpers."""
from __future__ import annotations

import threading
import traceback
import urllib.parse
from pathlib import Path
from typing import Callable, Iterable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from ..status import ComponentView  # noqa: E402

TONES = ("success", "accent", "warning", "error", "neutral")


def run_in_background(
    work: Callable[[], object],
    done: Callable[[object], None] | None = None,
    failed: Callable[[BaseException], None] | None = None,
) -> None:
    """Run blocking work on a thread and hand the result back on the main loop."""

    def run() -> None:
        try:
            result = work()
        except BaseException as error:  # noqa: BLE001 - reported to the UI
            traceback.print_exc()
            if failed:
                GLib.idle_add(_once, failed, error)
            return
        if done:
            GLib.idle_add(_once, done, result)

    threading.Thread(target=run, daemon=True).start()


def _once(callback: Callable[[object], None], value: object) -> bool:
    callback(value)
    return GLib.SOURCE_REMOVE


class Badge(Gtk.Label):
    """A small colored status pill."""

    def __init__(self, text: str = "", tone: str = "neutral"):
        super().__init__(label=text, valign=Gtk.Align.CENTER)
        self.add_css_class("badge")
        self.set_tone(tone)

    def set_tone(self, tone: str) -> None:
        for name in TONES:
            self.remove_css_class(f"badge-{name}")
        self.add_css_class(f"badge-{tone if tone in TONES else 'neutral'}")

    def show_view(self, view: ComponentView) -> None:
        self.set_label(view.badge)
        self.set_tone(view.tone)


def button(label: str, callback: Callable[[], None], *, suggested: bool = False,
           destructive: bool = False, flat: bool = False, tooltip: str | None = None,
           icon: str | None = None) -> Gtk.Button:
    widget = Gtk.Button(valign=Gtk.Align.CENTER, tooltip_text=tooltip)
    if icon and label:
        content = Adw.ButtonContent(icon_name=icon, label=label)
        widget.set_child(content)
    elif icon:
        widget.set_icon_name(icon)
    else:
        widget.set_label(label)
    if suggested:
        widget.add_css_class("suggested-action")
    if destructive:
        widget.add_css_class("destructive-action")
    if flat:
        widget.add_css_class("flat")
    widget.connect("clicked", lambda *_: callback())
    return widget


ATTENTION_ACTIONS = {"Update", "Repair", "Re-apply", "Reinstall", "Switch channel"}


def set_action_button(widget: Gtk.Button, view: ComponentView, emphasize: bool = True) -> None:
    """Show, label and enable a row's button; only highlight it when it matters.

    Updates and repairs are always highlighted. First-time installs are only
    highlighted when no quick-setup card is offering the same thing.
    """
    widget.set_visible(bool(view.action))
    if view.action:
        widget.set_label(view.action)
        widget.set_sensitive(view.action_enabled)
    if view.action and (view.action in ATTENTION_ACTIONS or (emphasize and view.suggested)):
        widget.add_css_class("suggested-action")
    else:
        widget.remove_css_class("suggested-action")


def confirm(
    parent: Gtk.Widget, heading: str, body: str, accept: str,
    on_accept: Callable[[], None], *, destructive: bool = False,
    extra: tuple[str, str, Callable[[], None]] | None = None,
) -> None:
    """Show an alert; extra=(id, label, callback) adds a second positive choice."""
    dialog = Adw.AlertDialog(heading=heading, body=body)
    dialog.add_response("cancel", "Cancel")
    if extra:
        dialog.add_response(extra[0], extra[1])
    dialog.add_response("accept", accept)
    dialog.set_response_appearance(
        "accept", Adw.ResponseAppearance.DESTRUCTIVE if destructive else Adw.ResponseAppearance.SUGGESTED,
    )
    dialog.set_default_response("cancel")
    dialog.set_close_response("cancel")

    def respond(alert: Adw.AlertDialog, result: Gio.AsyncResult) -> None:
        response = alert.choose_finish(result)
        if response == "accept":
            on_accept()
        elif extra and response == extra[0]:
            extra[2]()

    dialog.choose(parent, None, respond)


def message(parent: Gtk.Widget, heading: str, body: str) -> None:
    dialog = Adw.AlertDialog(heading=heading, body=body)
    dialog.add_response("ok", "OK")
    dialog.present(parent)


def _filters(name: str, patterns: Iterable[str]) -> Gio.ListStore:
    store = Gio.ListStore.new(Gtk.FileFilter)
    file_filter = Gtk.FileFilter(name=name)
    for pattern in patterns:
        file_filter.add_pattern(pattern)
    store.append(file_filter)
    return store


def open_file(
    parent: Gtk.Window, title: str, filter_name: str, patterns: Iterable[str],
    on_file: Callable[[Path], None], initial_folder: Path | None = None,
) -> None:
    picker = Gtk.FileDialog(title=title, filters=_filters(filter_name, patterns))
    if initial_folder and initial_folder.is_dir():
        picker.set_initial_folder(Gio.File.new_for_path(str(initial_folder)))

    def finished(dialog: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        try:
            selected = dialog.open_finish(result)
        except GLib.Error:
            return
        if selected and selected.get_path():
            on_file(Path(selected.get_path()))

    picker.open(parent, None, finished)


def save_file(
    parent: Gtk.Window, title: str, initial_name: str, on_file: Callable[[Path], None],
) -> None:
    picker = Gtk.FileDialog(title=title, initial_name=initial_name)

    def finished(dialog: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        try:
            selected = dialog.save_finish(result)
        except GLib.Error:
            return
        if selected and selected.get_path():
            on_file(Path(selected.get_path()))

    picker.save(parent, None, finished)


def open_folder(path: Path) -> None:
    Gio.AppInfo.launch_default_for_uri(Gio.File.new_for_path(str(path)).get_uri(), None)


def open_uri(uri: str) -> None:
    """Open a web page. Many links come from downloaded data (mod pages, RHI notes, add-on lists), so
    only http(s) is opened: never file://, steam:// or another handler a poisoned list could aim at."""
    if urllib.parse.urlsplit(uri.strip()).scheme.casefold() not in ("http", "https"):
        return
    Gio.AppInfo.launch_default_for_uri(uri.strip(), None)


class NotesRow(Adw.ActionRow):
    """RHI's per-game notes for one mod, with a button for each linked page."""

    def __init__(self) -> None:
        super().__init__(use_markup=False, subtitle_lines=0)
        # RHI writes for its own UI ("RHI handles…"), so name the source.
        self.set_title("Notes from RHI")
        self.add_prefix(Gtk.Image.new_from_icon_name("dialog-information-symbolic"))
        self._links: list[Gtk.Widget] = []
        self._shown: list[tuple[str, str | None, str | None]] = []
        self.set_visible(False)

    def show_notes(self, notes: list[tuple[str, str | None, str | None]]) -> None:
        """notes: (text, url, label) from status.rule_notes; hides the row when empty."""
        self.set_visible(bool(notes))
        if notes == self._shown:
            return
        self._shown = list(notes)
        for widget in self._links:
            self.remove(widget)
        self._links = []
        self.set_subtitle("\n\n".join(text for text, _url, _label in notes if text))
        for _text, url, label in notes:
            if url:
                if not label:
                    from ..downloads import source_label
                    where = source_label(url)
                    label = "Open Link" if where == "the source page" else f"Open {where}"
                link = button(label, lambda url=url: open_uri(url), flat=True,
                              tooltip=url)
                link.set_valign(Gtk.Align.CENTER)
                self.add_suffix(link)
                self._links.append(link)


class CoverArt(Gtk.Stack):
    """A game's cover, or a tinted tile with its initials until (or unless) artwork loads."""

    def __init__(self, width: int, height: int, large: bool = False):
        super().__init__(width_request=width, height_request=height, transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.picture = Gtk.Picture(can_shrink=True)
        self.picture.set_content_fit(Gtk.ContentFit.COVER)
        self.picture.add_css_class("cover" if large else "cover-small")
        self.picture.connect("notify::paintable", lambda *_: self.set_visible_child(
            self.picture if self.picture.get_paintable() else self.placeholder))
        self.placeholder = Gtk.Label(halign=Gtk.Align.FILL, valign=Gtk.Align.FILL, justify=Gtk.Justification.CENTER)
        self.placeholder.add_css_class("cover-placeholder")
        self.placeholder.add_css_class("cover-placeholder-large" if large else "cover-placeholder-small")
        self.placeholder.add_css_class("cover" if large else "cover-small")
        self.add_child(self.placeholder)
        self.add_child(self.picture)
        self._color = ""

    def show_game(self, name: str) -> None:
        """Reset to the placeholder for this game; load_artwork() then sets the picture."""
        from ..status import cover_color, cover_initials

        if self._color:
            self.placeholder.remove_css_class(self._color)
        self._color = f"cover-color-{cover_color(name)}"
        self.placeholder.add_css_class(self._color)
        self.placeholder.set_label(cover_initials(name))
        self.picture.set_paintable(None)
        self.set_visible_child(self.placeholder)
