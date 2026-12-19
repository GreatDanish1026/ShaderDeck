"""Application entry point and stylesheet."""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, Gtk  # noqa: E402

APP_ID = "io.github.shaderdeck.ShaderDeck"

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
.drop-ready { box-shadow: inset 0 0 0 3px var(--accent-bg-color); }
"""


class ShaderDeckApplication(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)

    def do_startup(self) -> None:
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


def main() -> int:
    return ShaderDeckApplication().run(None)
