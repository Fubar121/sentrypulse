# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import tempfile
import threading
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


@dataclass(frozen=True)
class VoiceCapabilities:
    recorder: str = ""
    stt_backend: str = ""
    tts_backend: str = ""
    stt_ready: bool = False
    tts_ready: bool = False
    detail: str = ""


def detect_voice_capabilities(*, vosk_model_path: str = "", whisper_model_path: str = "") -> VoiceCapabilities:
    recorder = shutil.which("arecord") or ""
    tts = ""
    for name in ("spd-say", "espeak-ng", "espeak"):
        if shutil.which(name):
            tts = name
            break
    stt = ""
    ready = False
    if importlib.util.find_spec("vosk") and vosk_model_path and Path(vosk_model_path).is_dir():
        stt, ready = "vosk", True
    else:
        whisper = shutil.which("whisper-cli") or shutil.which("whisper-cpp") or ""
        if whisper and whisper_model_path and Path(whisper_model_path).is_file():
            stt, ready = Path(whisper).name, True
    details: list[str] = []
    if not recorder:
        details.append("Install alsa-utils for microphone capture")
    if not ready:
        details.append("Configure a local Vosk directory or whisper.cpp model")
    if not tts:
        details.append("Install speech-dispatcher or espeak-ng for speech")
    return VoiceCapabilities(recorder, stt, tts, bool(recorder and ready), bool(tts), "; ".join(details))


class VoiceController:
    """Offline push-to-talk capture, transcription and local speech output."""

    def __init__(
        self,
        *,
        vosk_model_path: str = "",
        whisper_model_path: str = "",
        microphone_device: str = "default",
        tts_voice: str = "",
    ) -> None:
        self.vosk_model_path = vosk_model_path
        self.whisper_model_path = whisper_model_path
        self.microphone_device = microphone_device or "default"
        self.tts_voice = tts_voice
        self.capabilities = detect_voice_capabilities(
            vosk_model_path=vosk_model_path,
            whisper_model_path=whisper_model_path,
        )
        self._record_process: subprocess.Popen[bytes] | None = None
        self._record_path: Path | None = None
        self._lock = threading.Lock()
        self._speech_process: subprocess.Popen[bytes] | None = None

    @property
    def recording(self) -> bool:
        with self._lock:
            return self._record_process is not None

    def start_recording(self) -> None:
        if not self.capabilities.recorder:
            raise RuntimeError("Microphone capture is unavailable. Install alsa-utils.")
        if not self.capabilities.stt_ready:
            raise RuntimeError(self.capabilities.detail or "No offline speech-recognition model is configured.")
        with self._lock:
            if self._record_process is not None:
                return
            handle = tempfile.NamedTemporaryFile(prefix="sentrypulse-voice-", suffix=".wav", delete=False)
            handle.close()
            self._record_path = Path(handle.name)
            cmd = [
                self.capabilities.recorder,
                "-q", "-D", self.microphone_device,
                "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "wav",
                str(self._record_path),
            ]
            self._record_process = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    def stop_and_transcribe(self) -> str:
        with self._lock:
            process = self._record_process
            path = self._record_path
            self._record_process = None
            self._record_path = None
        if process is None or path is None:
            raise RuntimeError("Push-to-talk is not currently recording.")
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill(); process.wait(timeout=2)
        try:
            if not path.exists() or path.stat().st_size < 256:
                raise RuntimeError("No usable microphone audio was captured.")
            if self.capabilities.stt_backend == "vosk":
                return self._transcribe_vosk(path)
            return self._transcribe_whisper(path)
        finally:
            path.unlink(missing_ok=True)

    def cancel_recording(self) -> None:
        with self._lock:
            process = self._record_process
            path = self._record_path
            self._record_process = None
            self._record_path = None
        if process is not None:
            process.terminate()
            try: process.wait(timeout=2)
            except subprocess.TimeoutExpired: process.kill()
        if path is not None:
            path.unlink(missing_ok=True)

    def _transcribe_vosk(self, path: Path) -> str:
        from vosk import KaldiRecognizer, Model  # type: ignore
        model = Model(self.vosk_model_path)
        with wave.open(str(path), "rb") as source:
            if source.getnchannels() != 1 or source.getsampwidth() != 2 or source.getframerate() != 16000:
                raise RuntimeError("Recorded audio is not 16 kHz mono PCM.")
            recognizer = KaldiRecognizer(model, source.getframerate())
            while chunk := source.readframes(4000):
                recognizer.AcceptWaveform(chunk)
            result = json.loads(recognizer.FinalResult())
        text = str(result.get("text", "")).strip()
        if not text:
            raise RuntimeError("No speech was recognized.")
        return text

    def _transcribe_whisper(self, path: Path) -> str:
        executable = shutil.which("whisper-cli") or shutil.which("whisper-cpp")
        if not executable:
            raise RuntimeError("whisper.cpp command was not found.")
        proc = subprocess.run(
            [executable, "-m", self.whisper_model_path, "-f", str(path), "-nt", "-np"],
            capture_output=True, text=True, timeout=180, check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or proc.stdout or "whisper.cpp failed").strip()[-500:])
        lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        text = " ".join(line for line in lines if not line.startswith("whisper_")).strip()
        if not text:
            raise RuntimeError("No speech was recognized.")
        return text

    def speak_async(self, text: str, on_done: Callable[[str | None], None] | None = None) -> None:
        backend = self.capabilities.tts_backend
        if not backend:
            if on_done: on_done("No local text-to-speech backend is installed.")
            return
        clean = " ".join(text.split())[:1400]
        def worker() -> None:
            error: str | None = None
            try:
                if backend == "spd-say":
                    cmd = [backend, "-w"]
                    if self.tts_voice: cmd += ["-t", self.tts_voice]
                    cmd.append(clean)
                else:
                    cmd = [backend]
                    if self.tts_voice: cmd += ["-v", self.tts_voice]
                    cmd.append(clean)
                with self._lock:
                    self._speech_process = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    process = self._speech_process
                process.wait(timeout=180)
            except Exception as exc:
                error = str(exc)
            finally:
                with self._lock: self._speech_process = None
                if on_done: on_done(error)
        threading.Thread(target=worker, daemon=True, name="sentrypulse-tts").start()

    def stop_speaking(self) -> None:
        with self._lock:
            process = self._speech_process
        if process is not None and process.poll() is None:
            process.terminate()
