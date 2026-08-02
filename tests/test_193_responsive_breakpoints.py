# SPDX-License-Identifier: MPL-2.0
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_sentinel_has_live_responsive_breakpoints_and_scroll_fallback():
    source = (ROOT / "src/sentrypulse/sentinel.py").read_text()
    assert "def _responsive_tick" in source
    assert "def _apply_responsive_layout" in source
    assert 'mode = "narrow"' in source
    assert 'mode = "compact"' in source
    assert 'mode = "standard"' in source
    assert 'mode = "large"' in source
    assert "self.body_scroll = Gtk.ScrolledWindow()" in source
    assert "Gtk.PolicyType.AUTOMATIC" in source
    assert "GTK reports logical pixels" in source
    assert "self.body_grid.remove(child)" in source


def test_responsive_css_has_all_layout_modes():
    css = (ROOT / "src/sentrypulse/style.css").read_text()
    for name in ("sentinel-layout-large", "sentinel-layout-standard", "sentinel-layout-compact", "sentinel-layout-narrow"):
        assert name in css
