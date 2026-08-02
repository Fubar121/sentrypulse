# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

from pathlib import Path

from sentrypulse.design import THEME_VALUES, normalize_theme
from sentrypulse.settings import DEFAULTS


ROOT = Path(__file__).parents[1]


def test_mpl_license_and_package_metadata_are_present() -> None:
    license_text = (ROOT / "LICENSE").read_text()
    metadata = (ROOT / "data" / "io.sentrypulse.app.metainfo.xml").read_text()
    copyright_text = (ROOT / "packaging" / "copyright").read_text()
    assert license_text.startswith("Mozilla Public License Version 2.0")
    assert "<project_license>MPL-2.0</project_license>" in metadata
    assert "License: MPL-2.0" in copyright_text
    assert (ROOT / "LICENSE-TRANSITION.md").exists()
    assert (ROOT / "THIRD_PARTY_NOTICES.md").exists()
    assert (ROOT / "CODE-ORIGIN.md").exists()
    assert (ROOT / "LEGAL-AUDIT.md").exists()


def test_theme_defaults_and_normalization() -> None:
    assert THEME_VALUES == ("system", "light", "dark", "sentinel")
    assert DEFAULTS["appearance"] == "system"
    assert DEFAULTS["sentinel_motion"] is True
    assert DEFAULTS["sentinel_start_fullscreen"] is False
    assert DEFAULTS["sentinel_start_maximized"] is True
    assert DEFAULTS["sentinel_minimize_main"] is True
    assert normalize_theme("SENTINEL") == "sentinel"
    assert normalize_theme("unknown") == "system"


def test_sentinel_foundation_keeps_safety_controls_visible() -> None:
    sentinel = (ROOT / "src" / "sentrypulse" / "sentinel.py").read_text()
    ui = (ROOT / "src" / "sentrypulse" / "ui.py").read_text()
    assert "Exit Sentinel" in sentinel
    assert "Kill Agent" in sentinel
    assert "APPROVAL QUEUE" in sentinel
    assert "NO MICROPHONE ACTIVE" in sentinel
    assert "on_kill_agent=self._kill_agent" in ui
    assert "view-fullscreen-symbolic" in ui


def test_sentinel_window_lifecycle_minimizes_and_restores_safely() -> None:
    ui = (ROOT / "src" / "sentrypulse" / "ui.py").read_text()
    sentinel = (ROOT / "src" / "sentrypulse" / "sentinel.py").read_text()
    assert "def _minimize_main_for_sentinel" in ui
    assert "def _restore_main_after_sentinel" in ui
    assert "self.minimize()" in ui
    assert "self.unminimize()" in ui
    assert 'self.settings.get("sentinel_minimize_main", True)' in ui
    assert "GLib.idle_add(self._minimize_main_for_sentinel)" in ui
    assert "GLib.idle_add(self._restore_main_after_sentinel)" in ui
    assert "transient_for=parent" not in sentinel
    assert 'self.connect("notify::visible", self._on_visible_changed)' in sentinel
