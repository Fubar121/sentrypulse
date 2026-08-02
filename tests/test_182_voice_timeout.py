from sentrypulse.settings import DEFAULTS

def test_voice_timeout_defaults():
    assert DEFAULTS["assistant_timeout_seconds"] == 300
    assert DEFAULTS["assistant_keep_alive"] == "10m"
    assert DEFAULTS["sentinel_voice_max_tokens"] == 160

def test_voice_timeout_fallback_is_present():
    from pathlib import Path
    text = Path("src/sentrypulse/ui.py").read_text()
    assert "safe local briefing instead" in text
    assert "assistant_timeout_seconds" in text
