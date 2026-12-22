from pathlib import Path


def test_voice_callback_has_single_glib_handoff():
    text = Path('src/sentrypulse/sentinel.py').read_text()
    assert 'self.on_voice_request(text, self._voice_answered, self._voice_failed)' in text
    assert 'lambda answer: GLib.idle_add(self._voice_answered' not in text


def test_sentinel_startup_setting_is_safe_and_opt_in():
    settings = Path('src/sentrypulse/settings.py').read_text()
    ui = Path('src/sentrypulse/ui.py').read_text() + Path('src/sentrypulse/ui_dialogs.py').read_text()
    assert '"sentinel_launch_on_startup": False' in settings
    assert 'Launch directly into Sentinel Mode' in ui
    assert '_launch_sentinel_on_startup' in ui
    assert 'Use Sentinel by default' in ui
    assert 'Use standard mode' in ui
    assert 'Ask me later' in ui
