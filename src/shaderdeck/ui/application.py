"""Application entry point and stylesheet."""
from __future__ import annotations

import os
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, Gtk  # noqa: E402

APP_ID = "io.github.GreatDanish1026.ShaderDeck"


def sandboxed() -> bool:
    """Started by tools/sandbox.py: fake games, and a separate instance from the real app."""
    return bool(os.environ.get("SHADERDECK_SANDBOX"))

CSS = """
.game-title { font-size: 26pt; font-weight: 800; line-height: 1.1; }
.cover { border-radius: 10px; }
.cover-small { border-radius: 5px; }
.chip {
  padding: 2px 9px; border-radius: 99px; font-size: 9pt; font-weight: 600;
  background: alpha(currentColor, .08);
}
.chip-accent { color: var(--accent-color); background: alpha(var(--accent-bg-color), .15); }
.badge { padding: 3px 9px; border-radius: 99px; font-size: 9pt; font-weight: 700; }
.badge-success { color: var(--success-color); background: alpha(var(--success-bg-color), .15); }
.badge-accent { color: var(--accent-color); background: alpha(var(--accent-bg-color), .15); }
.badge-warning { color: var(--warning-color); background: alpha(var(--warning-bg-color), .18); }
.badge-error { color: var(--error-color); background: alpha(var(--error-bg-color), .15); }
.badge-neutral { color: alpha(currentColor, .7); background: alpha(currentColor, .08); }
.callout { padding: 12px 14px; border-radius: 12px; }
.callout-warning { color: var(--warning-color); background: alpha(var(--warning-bg-color), .12); }
.setup-card {
  padding: 18px 20px; border-radius: 14px;
  background: linear-gradient(120deg, alpha(var(--accent-bg-color), .20), alpha(var(--accent-bg-color), .06));
}
.update-dot { min-width: 8px; min-height: 8px; border-radius: 99px; background: var(--accent-bg-color); margin-right: 4px; }
.cover-placeholder { color: white; font-weight: 800; }
.cover-placeholder-small { font-size: 11pt; }
.cover-placeholder-large { font-size: 30pt; }
.cover-color-0 { background: linear-gradient(160deg, #62a0ea, #1c71d8); }
.cover-color-1 { background: linear-gradient(160deg, #33b2a4, #1d7a6f); }
.cover-color-2 { background: linear-gradient(160deg, #57e389, #26a269); }
.cover-color-3 { background: linear-gradient(160deg, #e5a50a, #b57d00); }
.cover-color-4 { background: linear-gradient(160deg, #ffa348, #c64600); }
.cover-color-5 { background: linear-gradient(160deg, #f66151, #c01c28); }
.cover-color-6 { background: linear-gradient(160deg, #dc8add, #a347ba); }
.cover-color-7 { background: linear-gradient(160deg, #9a7ed8, #613583); }
.cover-color-8 { background: linear-gradient(160deg, #8d9db0, #4f5f73); }
.drop-ready { box-shadow: inset 0 0 0 3px var(--accent-bg-color); }
"""


class ShaderDeckApplication(Adw.Application):
    def __init__(self) -> None:
        # The sandbox must never hand its window over to a real ShaderDeck that is already open.
        flags = Gio.ApplicationFlags.NON_UNIQUE if sandboxed() else Gio.ApplicationFlags.DEFAULT_FLAGS
        # HANDLES_OPEN: nxm:// links from Nexus Mods' "Mod Manager Download" button arrive as open requests,
        # in the already running ShaderDeck when there is one.
        super().__init__(application_id=APP_ID, flags=flags | Gio.ApplicationFlags.HANDLES_OPEN)

    def do_startup(self) -> None:
        if sandboxed():
            from .. import config

            home = Path.home().resolve()
            for folder in (config.data_dir(), config.cache_dir()):
                if not folder.resolve().is_relative_to(home):
                    raise SystemExit(f"Sandbox refused to start: {folder} is outside the sandbox ({home})")
        Adw.Application.do_startup(self)
        provider = Gtk.CssProvider()
        provider.load_from_string(CSS)
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", lambda *_: self.quit())
        self.add_action(quit_action)
        self.set_accels_for_action("app.quit", ["<Control>q"])

    def do_activate(self) -> None:
        from .window import ShaderDeckWindow

        window = self.props.active_window or ShaderDeckWindow(self)
        window.present()

    def do_open(self, files: list[Gio.File], _count: int, _hint: str) -> None:
        self.do_activate()
        window = self.props.active_window
        for item in files:
            uri = item.get_uri()
            if uri.casefold().startswith("nxm:"):
                window.handle_nxm(uri)  # type: ignore[union-attr]


def main() -> int:
    import sys

    # Arguments are passed on so an nxm:// link given by the desktop file reaches do_open.
    return ShaderDeckApplication().run(sys.argv)
