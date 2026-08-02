from pathlib import Path


def test_sentinel_responsive_shell_contract():
    source = Path("src/sentrypulse/sentinel.py").read_text()
    assert "def _scroll_column" in source
    assert "Gtk.PolicyType.AUTOMATIC" in source
    assert "scroll.set_max_content_height(155)" in source
    assert "root.set_margin_bottom(0)" in source
    assert "def _build_command_bar" in source
    assert "def _on_fullscreen_changed" in source
    assert "def _action_button" in source
    assert "button.set_child(content)" in source
