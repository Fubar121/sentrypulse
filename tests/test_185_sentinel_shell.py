from pathlib import Path


def test_gtk_sentinel_shell_uses_supported_content_api():
    source = Path("src/sentrypulse/sentinel.py").read_text()
    assert "class SentinelWindow(Gtk.ApplicationWindow)" in source
    assert "self.set_child(self._build())" in source
    assert "self.set_content(self._build())" not in source
    assert "self.set_titlebar(titlebar)" in source
