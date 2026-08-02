# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from . import APP_ID, APP_NAME
from .ui import SentryPulseWindow


class SentryPulseApplication(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.window: SentryPulseWindow | None = None

    def do_activate(self) -> None:
        if self.window is None:
            self.window = SentryPulseWindow(self)
        self.window.present()


def main() -> int:
    GLib.set_application_name(APP_NAME)
    GLib.set_prgname(APP_ID)
    if hasattr(Gtk.Window, "set_default_icon_name"):
        Gtk.Window.set_default_icon_name(APP_ID)
    app = SentryPulseApplication()
    return app.run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
