# SPDX-License-Identifier: MPL-2.0
from pathlib import Path

from sentrypulse.voice import VoiceController, detect_voice_capabilities


def test_voice_capability_detection_is_honest_for_missing_models(tmp_path: Path) -> None:
    caps = detect_voice_capabilities(vosk_model_path=str(tmp_path / "missing"), whisper_model_path=str(tmp_path / "missing.bin"))
    assert caps.stt_ready is False
    assert "model" in caps.detail.lower() or "configure" in caps.detail.lower()


def test_voice_controller_starts_private_and_not_recording() -> None:
    controller = VoiceController()
    assert controller.recording is False


def test_sentinel_uses_continuous_elapsed_phase() -> None:
    text = (Path(__file__).parents[1] / "src" / "sentrypulse" / "sentinel.py").read_text()
    assert "elapsed_seconds" in text
    assert "self.phase = math.tau * elapsed_seconds" in text
    assert "PUSH-TO-TALK ONLY" in text
    assert "MICROPHONE OFF" in text
