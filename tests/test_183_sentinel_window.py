# SPDX-License-Identifier: MPL-2.0
from pathlib import Path

from sentrypulse.settings import DEFAULTS


def test_sentinel_defaults_to_maximized_window():
    assert DEFAULTS["sentinel_start_fullscreen"] is False
    assert DEFAULTS["sentinel_start_maximized"] is True
    assert DEFAULTS["sentinel_window_width"] >= 1120
    assert DEFAULTS["sentinel_window_height"] >= 680


def test_sentinel_window_has_normal_controls_and_safe_keys():
    source = Path("src/sentrypulse/sentinel.py").read_text()
    assert "class SentinelWindow(Gtk.ApplicationWindow):" in source
    assert "self.set_decorated(True)" in source
    assert "self.set_titlebar(titlebar)" in source
    assert "self.maximize()" in source
    assert "if self.is_fullscreen():\n                self.unfullscreen()" in source
    assert "Gdk.KEY_F11" in source


def test_sentinel_geometry_is_persisted():
    source = Path("src/sentrypulse/ui.py").read_text()
    assert "on_geometry_changed=self._save_sentinel_geometry" in source
    assert 'values["sentinel_window_width"]' in source
    assert 'values["sentinel_start_maximized"]' in source


def test_existing_settings_migrate_from_forced_fullscreen(tmp_path, monkeypatch):
    import sentrypulse.settings as settings_module
    from sentrypulse.util import save_json

    config = tmp_path / "config"
    config.mkdir()
    monkeypatch.setattr(settings_module, "CONFIG_DIR", config)
    monkeypatch.setattr(settings_module, "migrate_legacy_user_data", lambda: None)
    save_json(config / "settings.json", {"sentinel_start_fullscreen": True})
    store = settings_module.SettingsStore()
    assert store.get("sentinel_start_fullscreen") is False
    assert store.get("sentinel_start_maximized") is True
