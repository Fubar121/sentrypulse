# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

from copy import deepcopy
from typing import Any

from .util import CONFIG_DIR, load_json, migrate_legacy_user_data, save_json

DEFAULTS: dict[str, Any] = {
    "refresh_minutes": 10,
    "native_notifications": "critical",
    "notification_sounds": True,
    "startup_notification": False,
    "remember_last_page": True,
    "appearance": "system",
    "sentinel_motion": True,
    "sentinel_start_fullscreen": False,
    "sentinel_start_maximized": True,
    "sentinel_window_width": 1540,
    "sentinel_window_height": 900,
    "sentinel_window_mode_migrated": True,
    "sentinel_minimize_main": True,
    "sentinel_launch_on_startup": False,
    "sentinel_voice_enabled": True,
    "sentinel_speak_briefings": True,
    "sentinel_vosk_model_path": "",
    "sentinel_whisper_model_path": "",
    "sentinel_microphone_device": "default",
    "sentinel_tts_voice": "",
    "first_run_complete": False,
    "last_page": "dashboard",
    "quiet_healthy_notifications": False,
    "assistant_provider": "auto",
    "assistant_model": "",
    "assistant_timeout_seconds": 300,
    "assistant_keep_alive": "10m",
    "sentinel_voice_max_tokens": 160,
    "ai_enabled": True,
    "ai_permission_level": "recommend",
    "ai_include_optional_modules": False,
    "adaptive_recommendations": True,
    "show_optional_recommendations": False,
    "ignored_recommendations": [],
    "ai_include_live_monitor": True,
    "ai_allow_install_recommendations": True,
    "ai_ignored_actions": [],
    "check_backups": True,
    "check_os_updates": True,
    "check_flatpak_updates": True,
    "check_firmware_updates": True,
    "refresh_after_actions": True,
    "monitor_alerts_enabled": True,
    "monitor_cpu_threshold": 90,
    "monitor_memory_threshold": 90,
    "monitor_temperature_threshold": 85,
    "monitor_gpu_threshold": 95,
    "monitor_gpu_temperature_threshold": 85,
    "monitor_disk_free_threshold": 10,
    "monitor_history_minutes": 15,
    "window_width": 1180,
    "window_height": 760,
}


class SettingsStore:
    def __init__(self) -> None:
        migrate_legacy_user_data()
        self.path = CONFIG_DIR / "settings.json"
        self.values = deepcopy(DEFAULTS)
        raw = load_json(self.path, {})
        if isinstance(raw, dict):
            for key, value in raw.items():
                if key in DEFAULTS:
                    self.values[key] = value
            # 1.8.3 changes Sentinel from forced full-screen to a normal
            # maximized window. Existing installations did not have this
            # migration marker, so move them to the safer windowed default
            # once while retaining an opt-in full-screen preference.
            if "sentinel_window_mode_migrated" not in raw:
                self.values["sentinel_start_fullscreen"] = False
                self.values["sentinel_start_maximized"] = True
                self.values["sentinel_window_mode_migrated"] = True
                self.save()

    def get(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)

    def set(self, key: str, value: Any) -> None:
        if key not in DEFAULTS:
            raise KeyError(key)
        self.values[key] = value
        self.save()

    def update(self, values: dict[str, Any]) -> None:
        for key, value in values.items():
            if key in DEFAULTS:
                self.values[key] = value
        self.save()

    def save(self) -> None:
        save_json(self.path, self.values)

    def reset(self) -> None:
        self.values = deepcopy(DEFAULTS)
        self.save()
