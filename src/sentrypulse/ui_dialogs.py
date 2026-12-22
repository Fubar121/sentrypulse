# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import shutil
import subprocess
from concurrent.futures import Future
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from . import APP_NAME, __version__
from .actions import startup_disable_command, startup_enable_command
from .design import THEME_LABELS, THEME_VALUES, normalize_theme
from .platform_support import detect_system_profile
from .policy import PERMISSION_LABELS, PERMISSION_LEVELS
from .util import read_text, run_command
from .voice import detect_voice_capabilities


class DialogsMixin:
    """Onboarding, About, Release Notes, update checks and Preferences dialogs."""

    def _show_170_welcome(self) -> bool:
        dialog = Adw.MessageDialog.new(
            self,
            "Choose your SentryPulse startup",
            (
                "Sentinel Mode can become your default cockpit. SentryPulse still initializes the normal interface first, "
                "so Escape or Exit Sentinel always returns you to a recoverable control window.\n\n"
                "Voice remains offline and push-to-talk, and Sentinel never bypasses the supervised approval system."
            ),
        )
        dialog.add_response("later", "Ask me later")
        dialog.add_response("standard", "Use standard mode")
        dialog.add_response("sentinel", "Use Sentinel by default")
        dialog.set_default_response("standard")
        dialog.set_response_appearance("sentinel", Adw.ResponseAppearance.SUGGESTED)

        def response(_dialog: Adw.MessageDialog, choice: str) -> None:
            if choice == "later":
                return
            use_sentinel = choice == "sentinel"
            self.settings.update({
                "first_run_complete": True,
                "sentinel_launch_on_startup": use_sentinel,
            })
            if use_sentinel:
                self._sentinel_startup_launched = True
                self._open_sentinel_mode()

        dialog.connect("response", response)
        dialog.present()
        return False

    # ---------- About and application updates ----------

    def _show_about(self) -> None:
        window = Adw.Window(transient_for=self, modal=True)
        window.set_title(f"About {APP_NAME}")
        window.set_default_size(620, 560)
        window.set_size_request(520, 480)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        outer.append(Adw.HeaderBar())
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=13)
        content.set_margin_top(28)
        content.set_margin_bottom(24)
        content.set_margin_start(30)
        content.set_margin_end(30)
        content.set_halign(Gtk.Align.FILL)

        icon = Gtk.Image.new_from_icon_name("io.sentrypulse.app")
        icon.set_pixel_size(112)
        content.append(icon)
        title = Gtk.Label(label=APP_NAME)
        title.add_css_class("about-title")
        content.append(title)
        subtitle = Gtk.Label(label="Health, protection, performance and recovery")
        subtitle.add_css_class("page-subtitle")
        content.append(subtitle)
        version = Gtk.Label(label=f"Version {__version__}")
        version.add_css_class("about-version")
        content.append(version)

        description = Gtk.Label(
            label=(
                "A local-first GTK control centre for system health, verified recovery, maintenance, "
                "supervised AI Control, and the built-in Live Monitor."
            ),
            xalign=0,
        )
        description.set_wrap(True)
        description.set_justify(Gtk.Justification.CENTER)
        description.set_halign(Gtk.Align.CENTER)
        description.set_max_width_chars(58)
        content.append(description)

        profile = detect_system_profile()
        package_manager = profile.package_manager.upper() if profile.package_manager != "unknown" else "not detected"
        details = Gtk.Label(
            label=(
                f"Platform: {profile.distro_name} • {profile.desktop_label} • {package_manager}\n"
                "License: Mozilla Public License 2.0 (MPL-2.0)\n"
                "Contributors: SentryPulse Project contributors\n"
                "Source: complete source archive accompanies each release\n"
                "AI: Ollama optional, all command authority remains deterministic\n"
                "Telemetry: none built into SentryPulse"
            ),
            xalign=0,
        )
        details.set_wrap(True)
        details.add_css_class("about-details")
        content.append(details)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        buttons.set_halign(Gtk.Align.CENTER)
        updates = Gtk.Button(label="Check for updates", icon_name="software-update-available-symbolic")
        updates.add_css_class("suggested-action")
        updates.connect("clicked", lambda _button: self._check_application_update(window))
        buttons.append(updates)
        notes = Gtk.Button(label="Release notes", icon_name="text-x-generic-symbolic")
        def open_release_notes(_button: Gtk.Button) -> None:
            window.close()
            self._show_release_notes()
        notes.connect("clicked", open_release_notes)
        buttons.append(notes)
        license_button = Gtk.Button(label="License", icon_name="text-x-generic-symbolic")
        license_button.connect("clicked", lambda _button: self._show_project_document("SentryPulse License", "LICENSE"))
        buttons.append(license_button)
        notices = Gtk.Button(label="Notices", icon_name="dialog-information-symbolic")
        notices.connect("clicked", lambda _button: self._show_project_document("SentryPulse Third-party Notices", "THIRD_PARTY_NOTICES.md"))
        buttons.append(notices)
        content.append(buttons)

        sentinel_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        sentinel_row.set_halign(Gtk.Align.CENTER)
        sentinel_button = Gtk.Button(label="Enter Sentinel Mode", icon_name="view-fullscreen-symbolic")
        sentinel_button.add_css_class("suggested-action")
        sentinel_button.connect("clicked", lambda _button: (window.close(), self._open_sentinel_mode()))
        sentinel_row.append(sentinel_button)
        content.append(sentinel_row)

        outer.append(content)
        window.set_content(outer)
        window.present()

    def _show_project_document(self, title: str, filename: str) -> None:
        candidates = (
            Path("/usr/share/doc/sentrypulse") / filename,
            Path(__file__).parents[2] / filename,
        )
        content = next((read_text(path) for path in candidates if path.exists() and read_text(path)), f"{filename} is unavailable in this build.")
        self._show_text_window(title, content)

    def _show_release_notes(self) -> None:
        candidates = (
            Path("/usr/share/doc/sentrypulse/CHANGELOG.md"),
            Path(__file__).parents[2] / "CHANGELOG.md",
        )
        notes = next((read_text(path) for path in candidates if path.exists() and read_text(path)), "Release notes are unavailable in this build.")
        self._show_text_window("SentryPulse Release Notes", notes)

    def _check_application_update(self, parent: Gtk.Window | None = None) -> None:
        self._task_started("Update check")

        def worker() -> tuple[str, str, str]:
            installed_code, installed = run_command(["dpkg-query", "-W", "-f=${Version}", "sentrypulse"], timeout=10)
            installed = installed.strip() if installed_code == 0 else __version__
            policy_code, policy = run_command(["apt-cache", "policy", "sentrypulse"], timeout=20)
            candidate = ""
            if policy_code == 0:
                for line in policy.splitlines():
                    if line.strip().startswith("Candidate:"):
                        candidate = line.split(":", 1)[1].strip()
                        break
            local_versions: list[tuple[str, Path]] = []
            for package in (Path.home() / "Downloads").glob("sentrypulse*.deb"):
                code, version = run_command(["dpkg-deb", "-f", str(package), "Version"], timeout=8)
                if code == 0 and version.strip():
                    local_versions.append((version.strip(), package))
            best_local: tuple[str, Path] | None = None
            for item in local_versions:
                if best_local is None:
                    best_local = item
                    continue
                compare_code, _ = run_command(["dpkg", "--compare-versions", item[0], "gt", best_local[0]], timeout=5)
                if compare_code == 0:
                    best_local = item
            local = f"{best_local[0]}|{best_local[1]}" if best_local else ""
            return installed, candidate, local

        future = self.executor.submit(worker)
        future.add_done_callback(lambda done: GLib.idle_add(self._application_update_finished, done, parent))

    def _application_update_finished(self, future: Future, parent: Gtk.Window | None) -> bool:
        self._task_ended()
        try:
            installed, candidate, local = future.result()
        except Exception as exc:
            self._add_notification("warning", "Update check failed", str(exc))
            return False

        newer_candidate = False
        if candidate and candidate != "(none)":
            code, _ = run_command(["dpkg", "--compare-versions", candidate, "gt", installed], timeout=5)
            newer_candidate = code == 0
        local_version = local_path = ""
        newer_local = False
        if "|" in local:
            local_version, local_path = local.split("|", 1)
            code, _ = run_command(["dpkg", "--compare-versions", local_version, "gt", installed], timeout=5)
            newer_local = code == 0

        if newer_candidate:
            title = "SentryPulse update available"
            body = f"Installed: {installed}\nRepository candidate: {candidate}\n\nOpen Software Updater to review and install it."
        elif newer_local:
            title = "Newer local package found"
            body = f"Installed: {installed}\nDownloaded package: {local_version}\nLocation: {local_path}\n\nSentryPulse will not install itself silently. Review the package and install it explicitly."
        else:
            title = "SentryPulse is current"
            candidate_text = candidate if candidate and candidate != "(none)" else "No repository candidate"
            body = (
                f"Installed version: {installed}\nConfigured repository candidate: {candidate_text}\n\n"
                "No newer package was found in configured APT sources or your Downloads folder. "
                "Local project builds still update by installing a newer signed or trusted .deb explicitly."
            )

        dialog = Adw.MessageDialog.new(parent or self, title, body)
        dialog.add_response("close", "Close")
        if newer_candidate:
            dialog.add_response("updater", "Open Software Updater")
            dialog.set_response_appearance("updater", Adw.ResponseAppearance.SUGGESTED)
            dialog.connect("response", lambda _dialog, response: self._perform_action("maintenance.updater") if response == "updater" else None)
        elif newer_local:
            dialog.add_response("folder", "Open Downloads")
            dialog.set_response_appearance("folder", Adw.ResponseAppearance.SUGGESTED)
            dialog.connect("response", lambda _dialog, response: self._open_downloads_folder() if response == "folder" else None)
        dialog.present()
        return False

    def _open_downloads_folder(self) -> None:
        downloads = Path.home() / "Downloads"
        if shutil.which("xdg-open"):
            subprocess.Popen(["xdg-open", str(downloads)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # ---------- Preferences ----------

    def _show_preferences(self) -> None:
        window = Adw.Window(transient_for=self, modal=True)
        window.set_title("SentryPulse Preferences")
        window.set_default_size(900, 740)
        window.set_size_request(760, 600)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        header = Adw.HeaderBar()
        header.set_title_widget(Gtk.Label(label="Preferences & Tools"))
        outer.append(header)

        stack = Gtk.Stack()
        stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        stack.set_transition_duration(160)
        stack.set_vexpand(True)

        switcher = Gtk.StackSwitcher()
        switcher.set_stack(stack)
        switcher.set_halign(Gtk.Align.CENTER)
        switcher.set_margin_top(10)
        switcher.set_margin_bottom(10)
        switcher.set_margin_start(18)
        switcher.set_margin_end(18)
        outer.append(switcher)

        def preference_page() -> tuple[Gtk.ScrolledWindow, Gtk.Box]:
            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
            content.set_margin_top(14)
            content.set_margin_bottom(22)
            content.set_margin_start(22)
            content.set_margin_end(22)
            scroll = Gtk.ScrolledWindow()
            scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            scroll.set_vexpand(True)
            scroll.set_child(content)
            return scroll, content

        def close_and_open_route(route: str) -> None:
            window.close()
            self._open_route(route)

        def close_and_run(action_id: str) -> None:
            window.close()
            self._perform_action(action_id)

        def action_panel(items: list[tuple[str, str, Callable[[], None], str]]) -> Gtk.Widget:
            flow = Gtk.FlowBox()
            flow.set_selection_mode(Gtk.SelectionMode.NONE)
            flow.set_column_spacing(9)
            flow.set_row_spacing(9)
            flow.set_max_children_per_line(4)
            flow.set_min_children_per_line(1)
            flow.add_css_class("action-bar")
            for label, icon, callback, tooltip in items:
                button = Gtk.Button(label=label, icon_name=icon)
                button.set_tooltip_text(tooltip)
                button.connect("clicked", lambda _button, cb=callback: cb())
                flow.append(button)
            return flow

        # General
        general_scroll, general = preference_page()
        general.append(self._section_title("Health checks"))
        refresh_row, refresh_spin = self._preference_spin(
            "Automatic refresh",
            "Minutes between background checks. Use 0 to disable automatic checks.",
            0,
            120,
            int(self.settings.get("refresh_minutes", 10)),
        )
        general.append(refresh_row)
        refresh_actions_row, refresh_actions_switch = self._preference_switch(
            "Refresh after actions",
            "Run a fresh health scan after a completed install, update, repair, backup, or verification action.",
            bool(self.settings.get("refresh_after_actions", True)),
        )
        general.append(refresh_actions_row)

        general.append(self._section_title("Notifications"))
        native_row, native_drop = self._preference_dropdown(
            "Desktop notifications",
            "Choose which alerts leave the SentryPulse window.",
            ["Critical only", "All results", "In-app only"],
            {"critical": 0, "all": 1, "none": 2}.get(str(self.settings.get("native_notifications", "critical")), 0),
        )
        general.append(native_row)
        sound_row, sound_switch = self._preference_switch(
            "Critical warning sound",
            "Play a warning sound for critical native alerts.",
            bool(self.settings.get("notification_sounds", True)),
        )
        general.append(sound_row)
        quiet_row, quiet_switch = self._preference_switch(
            "Quiet healthy checks",
            "Do not add a toast every time an automatic check is healthy.",
            bool(self.settings.get("quiet_healthy_notifications", False)),
        )
        general.append(quiet_row)
        startup_row, startup_switch = self._preference_switch(
            "Login health notification",
            "Run a grouped health check shortly after login.",
            bool(self.settings.get("startup_notification", False)),
        )
        general.append(startup_row)

        general.append(self._section_title("Navigation"))
        remember_row, remember_switch = self._preference_switch(
            "Remember last tab",
            "Return to the most recently used top tab.",
            bool(self.settings.get("remember_last_page", True)),
        )
        general.append(remember_row)
        general.append(self._section_title("Appearance & Sentinel"))
        appearance_value = normalize_theme(str(self.settings.get("appearance", "system")))
        appearance_row, appearance_drop = self._preference_dropdown(
            "Application theme",
            "System follows the desktop. Sentinel applies the dark spacecraft-console palette across SentryPulse.",
            [THEME_LABELS[value] for value in THEME_VALUES],
            THEME_VALUES.index(appearance_value),
        )
        general.append(appearance_row)
        sentinel_motion_row, sentinel_motion_switch = self._preference_switch(
            "Sentinel core animation",
            "Animate the original pulse core. Turn this off for reduced motion or lower graphics overhead.",
            bool(self.settings.get("sentinel_motion", True)),
        )
        general.append(sentinel_motion_row)
        sentinel_maximized_row, sentinel_maximized_switch = self._preference_switch(
            "Start Sentinel Mode maximized",
            "Open Sentinel as a normal maximized window with minimize, maximize, restore, and close controls.",
            bool(self.settings.get("sentinel_start_maximized", True)),
        )
        general.append(sentinel_maximized_row)
        sentinel_fullscreen_row, sentinel_fullscreen_switch = self._preference_switch(
            "Start Sentinel Mode full-screen",
            "Optional immersive startup. Escape returns to the normal window first; F11 toggles full-screen at any time.",
            bool(self.settings.get("sentinel_start_fullscreen", False)),
        )
        general.append(sentinel_fullscreen_row)
        sentinel_minimize_row, sentinel_minimize_switch = self._preference_switch(
            "Minimize main window in Sentinel Mode",
            "Hide the normal control centre while Sentinel is active, then restore it safely when Sentinel exits.",
            bool(self.settings.get("sentinel_minimize_main", True)),
        )
        general.append(sentinel_minimize_row)
        sentinel_startup_row, sentinel_startup_switch = self._preference_switch(
            "Launch directly into Sentinel Mode",
            "Initialize SentryPulse normally, then open Sentinel automatically and minimize the standard window. Escape always restores the standard interface.",
            bool(self.settings.get("sentinel_launch_on_startup", False)),
        )
        general.append(sentinel_startup_row)
        general.append(self._section_title("Sentinel voice & privacy"))
        voice_enabled_row, voice_enabled_switch = self._preference_switch(
            "Enable offline push-to-talk",
            "The microphone activates only after you press Push to Talk and stops when you press again. Audio is deleted after local transcription.",
            bool(self.settings.get("sentinel_voice_enabled", True)),
        )
        general.append(voice_enabled_row)
        speak_row, speak_switch = self._preference_switch(
            "Speak briefings and voice answers",
            "Use a local speech backend such as Speech Dispatcher or eSpeak. No text is sent to a cloud service.",
            bool(self.settings.get("sentinel_speak_briefings", True)),
        )
        general.append(speak_row)
        voice_caps = detect_voice_capabilities(
            vosk_model_path=str(self.settings.get("sentinel_vosk_model_path", "")),
            whisper_model_path=str(self.settings.get("sentinel_whisper_model_path", "")),
        )
        general.append(self._info_panel(
            "Offline voice status",
            f"Recorder: {voice_caps.recorder or 'not installed'} • Recognition: {voice_caps.stt_backend or 'model not configured'} • Speech: {voice_caps.tts_backend or 'not installed'}. {voice_caps.detail}",
            "audio-input-microphone-symbolic",
        ))
        def voice_entry(title: str, detail: str, value: str, placeholder: str) -> tuple[Gtk.Box, Gtk.Entry]:
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5); row.add_css_class("preference-row")
            label = Gtk.Label(label=title, xalign=0); label.add_css_class("card-title"); row.append(label)
            help_label = Gtk.Label(label=detail, xalign=0); help_label.set_wrap(True); help_label.add_css_class("section-detail"); row.append(help_label)
            entry = Gtk.Entry(); entry.set_text(value); entry.set_placeholder_text(placeholder); row.append(entry)
            return row, entry
        vosk_row, vosk_entry = voice_entry("Vosk model directory", "Optional local Vosk model folder. Requires the Python vosk package.", str(self.settings.get("sentinel_vosk_model_path", "")), "/home/user/models/vosk-model-small-en-us")
        whisper_row, whisper_entry = voice_entry("whisper.cpp model file", "Optional local GGML/GGUF model used by whisper-cli or whisper-cpp.", str(self.settings.get("sentinel_whisper_model_path", "")), "/home/user/models/ggml-base.en.bin")
        mic_row, mic_entry = voice_entry("ALSA microphone device", "Use default unless your microphone requires a specific ALSA device name.", str(self.settings.get("sentinel_microphone_device", "default")), "default")
        tts_row, tts_entry = voice_entry("Local speech voice", "Optional Speech Dispatcher voice type or eSpeak voice name.", str(self.settings.get("sentinel_tts_voice", "")), "Leave blank for system default")
        for row in (vosk_row, whisper_row, mic_row, tts_row): general.append(row)
        stack.add_titled(general_scroll, "general", "General")

        # AI Control
        ai_scroll, ai = preference_page()
        ai.append(self._info_panel(
            "Local and supervised",
            "Ollama provides private local explanations. SentryPulse still restricts execution to registered actions and explicit approvals.",
            "system-search-symbolic",
        ))
        ai_enabled_row, ai_enabled_switch = self._preference_switch(
            "Enable AI Control",
            "Turn off questions, plans, and AI approvals while leaving diagnostics and normal manual actions available.",
            bool(self.settings.get("ai_enabled", True)),
        )
        ai.append(ai_enabled_row)
        provider_row, provider_drop = self._preference_dropdown(
            "Assistant provider",
            "Automatic uses Ollama when available and falls back to the rule-based engine.",
            ["Automatic", "Rule-based only", "Ollama only"],
            {"auto": 0, "rules": 1, "ollama": 2}.get(str(self.settings.get("assistant_provider", "auto")), 0),
        )
        ai.append(provider_row)
        permission_row, permission_drop = self._preference_dropdown(
            "Default agent permission",
            "Approved Execution still requires a separate approval for every proposed step.",
            [PERMISSION_LABELS[value] for value in PERMISSION_LEVELS],
            PERMISSION_LEVELS.index(self._ai_permission()),
        )
        ai.append(permission_row)

        model_row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        model_row.add_css_class("preference-row")
        model_title = Gtk.Label(label="Ollama model", xalign=0)
        model_title.add_css_class("card-title")
        model_row.append(model_title)
        model_detail = Gtk.Label(label="Leave blank to use the first installed local model.", xalign=0)
        model_detail.set_wrap(True)
        model_detail.add_css_class("section-detail")
        model_row.append(model_detail)
        model_entry = Gtk.Entry()
        model_entry.set_text(str(self.settings.get("assistant_model", "")))
        model_entry.set_placeholder_text("Example: llama3.2:3b")
        model_row.append(model_entry)
        ai.append(model_row)

        timeout_row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        timeout_row.add_css_class("preference-row")
        timeout_title = Gtk.Label(label="Local AI timeout", xalign=0)
        timeout_title.add_css_class("card-title")
        timeout_row.append(timeout_title)
        timeout_detail = Gtk.Label(label="Maximum wait for Ollama before Sentinel speaks a safe local fallback.", xalign=0)
        timeout_detail.set_wrap(True)
        timeout_detail.add_css_class("section-detail")
        timeout_row.append(timeout_detail)
        timeout_spin = Gtk.SpinButton.new_with_range(60, 600, 30)
        timeout_spin.set_value(float(self.settings.get("assistant_timeout_seconds", 300)))
        timeout_row.append(timeout_spin)
        ai.append(timeout_row)

        optional_row, optional_switch = self._preference_switch(
            "Include optional ideas in AI summaries",
            "Allow the local AI to discuss low-priority providers when evidence suggests they may be useful. Missing optional software is never treated as a fault.",
            bool(self.settings.get("ai_include_optional_modules", False)),
        )
        ai.append(optional_row)
        live_ai_row, live_ai_switch = self._preference_switch(
            "Include Live Monitor evidence",
            "Send the latest local CPU, memory, disk, network, temperature and busiest-process sample to the selected local AI provider. Nothing leaves the machine when Ollama is used.",
            bool(self.settings.get("ai_include_live_monitor", True)),
        )
        ai.append(live_ai_row)
        installs_row, installs_switch = self._preference_switch(
            "Allow install recommendations",
            "Let AI plans propose allowlisted package installs. Installation still requires approval and PolicyKit authentication.",
            bool(self.settings.get("ai_allow_install_recommendations", True)),
        )
        ai.append(installs_row)
        ai.append(action_panel([
            ("Reset ignored suggestions", "edit-clear-all-symbolic", self._reset_ignored_recommendations, "Allow previously ignored contextual AI recommendations to appear again."),
        ]))
        stack.add_titled(ai_scroll, "ai", "AI Control")

        # Live Monitor
        monitor_scroll, monitor = preference_page()
        monitor.append(self._info_panel(
            "Sustained local alerts",
            "A threshold must be crossed for three consecutive Live Monitor samples before SentryPulse alerts. Recovery is reported only after the value moves safely back across a small margin.",
            "utilities-system-monitor-symbolic",
        ))
        monitor_alerts_row, monitor_alerts_switch = self._preference_switch(
            "Enable Live Monitor alerts",
            "Create local notifications for sustained CPU, memory, temperature, GPU, and low-disk-space conditions. Outside Live Monitor, SentryPulse samples quietly about every ten seconds.",
            bool(self.settings.get("monitor_alerts_enabled", True)),
        )
        monitor.append(monitor_alerts_row)
        history_range_row, history_range_drop = self._preference_dropdown(
            "Default graph range",
            "Choose how much of the current SentryPulse session is shown in Live Monitor history charts.",
            ["5 minutes", "15 minutes", "30 minutes"],
            {5: 0, 15: 1, 30: 2}.get(int(self.settings.get("monitor_history_minutes", 15)), 1),
        )
        monitor.append(history_range_row)
        monitor.append(self._section_title("Alert thresholds"))
        cpu_threshold_row, cpu_threshold_spin = self._preference_spin(
            "CPU usage", "Alert after sustained total CPU usage reaches this percentage.", 50, 100, int(self.settings.get("monitor_cpu_threshold", 90))
        )
        monitor.append(cpu_threshold_row)
        memory_threshold_row, memory_threshold_spin = self._preference_spin(
            "Memory usage", "Alert after sustained memory usage reaches this percentage.", 50, 100, int(self.settings.get("monitor_memory_threshold", 90))
        )
        monitor.append(memory_threshold_row)
        temperature_threshold_row, temperature_threshold_spin = self._preference_spin(
            "System temperature", "Alert when the hottest readable system sensor stays at or above this Celsius value.", 50, 110, int(self.settings.get("monitor_temperature_threshold", 85))
        )
        monitor.append(temperature_threshold_row)
        gpu_threshold_row, gpu_threshold_spin = self._preference_spin(
            "GPU usage", "Alert after supported GPU telemetry stays at or above this percentage.", 50, 100, int(self.settings.get("monitor_gpu_threshold", 95))
        )
        monitor.append(gpu_threshold_row)
        gpu_temperature_threshold_row, gpu_temperature_threshold_spin = self._preference_spin(
            "GPU temperature", "Alert when supported GPU telemetry stays at or above this Celsius value.", 50, 110, int(self.settings.get("monitor_gpu_temperature_threshold", 85))
        )
        monitor.append(gpu_temperature_threshold_row)
        disk_threshold_row, disk_threshold_spin = self._preference_spin(
            "Minimum root free space", "Alert when free space on the root filesystem stays at or below this percentage.", 1, 30, int(self.settings.get("monitor_disk_free_threshold", 10))
        )
        monitor.append(disk_threshold_row)
        stack.add_titled(monitor_scroll, "monitor", "Live Monitor")

        # Recommendations
        recommendations_scroll, recommendations = preference_page()
        recommendations.append(self._info_panel(
            "Adaptive improvement advisor",
            "SentryPulse detects the machine first, then recommends only evidence-supported improvements. Provider-specific tools remain optional and are never installed silently.",
            "starred-symbolic",
        ))
        adaptive_row, adaptive_switch = self._preference_switch(
            "Enable adaptive recommendations",
            "Build a prioritized improvement list from the latest health snapshot.",
            bool(self.settings.get("adaptive_recommendations", True)),
        )
        recommendations.append(adaptive_row)
        show_optional_row, show_optional_switch = self._preference_switch(
            "Show optional ideas",
            "Include low-priority capabilities such as synchronization, phone integration, outbound monitoring, gaming tools, or compressed swap when absent.",
            bool(self.settings.get("show_optional_recommendations", False)),
        )
        recommendations.append(show_optional_row)
        recommendations.append(action_panel([
            ("Reset ignored recommendations", "edit-clear-all-symbolic", self._reset_ignored_improvements, "Show recommendations that were previously dismissed."),
        ]))
        stack.add_titled(recommendations_scroll, "recommendations", "Recommendations")

        # Updates
        updates_scroll, updates = preference_page()
        updates.append(self._info_panel(
            "Update checks versus installation",
            "Health checks only report availability. Installing operating-system updates remains in Software Updater; Flatpak and firmware actions stay explicit.",
            "software-update-available-symbolic",
        ))
        os_updates_row, os_updates_switch = self._preference_switch(
            "Check operating-system updates",
            "Include APT upgrade availability in each full health scan.",
            bool(self.settings.get("check_os_updates", True)),
        )
        updates.append(os_updates_row)
        flatpak_updates_row, flatpak_updates_switch = self._preference_switch(
            "Check Flatpak updates",
            "Include Flatpak application updates in each full health scan.",
            bool(self.settings.get("check_flatpak_updates", True)),
        )
        updates.append(flatpak_updates_row)
        firmware_updates_row, firmware_updates_switch = self._preference_switch(
            "Check firmware updates",
            "Ask fwupd for firmware and BIOS availability during full health scans.",
            bool(self.settings.get("check_firmware_updates", True)),
        )
        updates.append(firmware_updates_row)
        updates.append(self._section_title("Update actions"))
        updates.append(action_panel([
            ("Open Software Updater", "software-update-available-symbolic", lambda: close_and_run("maintenance.updater"), "Review and install APT updates."),
            ("Update Flatpaks", "package-x-generic-symbolic", lambda: close_and_run("maintenance.flatpak-update"), "Install available Flatpak updates."),
            ("Refresh firmware", "computer-symbolic", lambda: close_and_run("firmware.refresh"), "Refresh firmware metadata."),
        ]))
        stack.add_titled(updates_scroll, "updates", "Updates")

        outer.append(stack)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        buttons.set_margin_top(10)
        buttons.set_margin_bottom(14)
        buttons.set_margin_start(18)
        buttons.set_margin_end(18)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda _button: window.close())
        buttons.append(cancel)
        save = Gtk.Button(label="Save preferences")
        save.add_css_class("suggested-action")
        buttons.append(save)
        outer.append(buttons)

        def save_preferences(_button: Gtk.Button) -> None:
            old_startup = bool(self.settings.get("startup_notification", False))
            old_ai_enabled = self._ai_enabled()
            old_diagnostic_settings = (
                bool(self.settings.get("check_os_updates", True)),
                bool(self.settings.get("check_flatpak_updates", True)),
                bool(self.settings.get("check_firmware_updates", True)),
            )
            native_value = ["critical", "all", "none"][native_drop.get_selected()]
            appearance_value = THEME_VALUES[appearance_drop.get_selected()]
            provider_value = ["auto", "rules", "ollama"][provider_drop.get_selected()]
            permission_value = PERMISSION_LEVELS[permission_drop.get_selected()]
            new_startup = startup_switch.get_active()
            new_ai_enabled = ai_enabled_switch.get_active()
            self.settings.update({
                "refresh_minutes": int(refresh_spin.get_value()),
                "refresh_after_actions": refresh_actions_switch.get_active(),
                "native_notifications": native_value,
                "notification_sounds": sound_switch.get_active(),
                "quiet_healthy_notifications": quiet_switch.get_active(),
                "startup_notification": new_startup,
                "remember_last_page": remember_switch.get_active(),
                "appearance": appearance_value,
                "sentinel_motion": sentinel_motion_switch.get_active(),
                "sentinel_start_fullscreen": sentinel_fullscreen_switch.get_active(),
                "sentinel_start_maximized": sentinel_maximized_switch.get_active(),
                "sentinel_minimize_main": sentinel_minimize_switch.get_active(),
                "sentinel_launch_on_startup": sentinel_startup_switch.get_active(),
                "sentinel_voice_enabled": voice_enabled_switch.get_active(),
                "sentinel_speak_briefings": speak_switch.get_active(),
                "sentinel_vosk_model_path": vosk_entry.get_text().strip(),
                "sentinel_whisper_model_path": whisper_entry.get_text().strip(),
                "sentinel_microphone_device": mic_entry.get_text().strip() or "default",
                "sentinel_tts_voice": tts_entry.get_text().strip(),
                "first_run_complete": True,
                "ai_enabled": new_ai_enabled,
                "assistant_provider": provider_value,
                "assistant_model": model_entry.get_text().strip(),
                "assistant_timeout_seconds": int(timeout_spin.get_value()),
                "ai_permission_level": permission_value,
                "ai_include_optional_modules": optional_switch.get_active(),
                "ai_include_live_monitor": live_ai_switch.get_active(),
                "ai_allow_install_recommendations": installs_switch.get_active(),
                "adaptive_recommendations": adaptive_switch.get_active(),
                "show_optional_recommendations": show_optional_switch.get_active(),
                "check_os_updates": os_updates_switch.get_active(),
                "check_flatpak_updates": flatpak_updates_switch.get_active(),
                "check_firmware_updates": firmware_updates_switch.get_active(),
                "monitor_alerts_enabled": monitor_alerts_switch.get_active(),
                "monitor_history_minutes": [5, 15, 30][history_range_drop.get_selected()],
                "monitor_cpu_threshold": int(cpu_threshold_spin.get_value()),
                "monitor_memory_threshold": int(memory_threshold_spin.get_value()),
                "monitor_temperature_threshold": int(temperature_threshold_spin.get_value()),
                "monitor_gpu_threshold": int(gpu_threshold_spin.get_value()),
                "monitor_gpu_temperature_threshold": int(gpu_temperature_threshold_spin.get_value()),
                "monitor_disk_free_threshold": int(disk_threshold_spin.get_value()),
            })
            self.history_range_seconds = int(self.settings.get("monitor_history_minutes", 15)) * 60
            self._apply_theme()
            if not monitor_alerts_switch.get_active():
                self.threshold_monitor.reset()
            self._update_live_history_views()
            if new_startup != old_startup:
                command = startup_enable_command() if new_startup else startup_disable_command()
                if command:
                    self._run_background(command, "Startup notification", "Login health notification preference updated.", route="maintenance")
                else:
                    self._add_notification("warning", "Startup setting unavailable", "The startup helper command was not found.")
            if new_ai_enabled != old_ai_enabled:
                self.ai_audit.record(
                    "ai_control_toggled",
                    f"AI Control was {'enabled' if new_ai_enabled else 'disabled'} in Preferences.",
                    severity="informational" if new_ai_enabled else "warning",
                    metadata={"enabled": new_ai_enabled},
                )
                if not new_ai_enabled:
                    self.ai_plan = []
            self._set_ai_permission(permission_value)
            self._update_ai_control_status()
            self._render_ai_plan()
            self._refresh_ai_audit()

            new_diagnostic_settings = (
                os_updates_switch.get_active(),
                flatpak_updates_switch.get_active(),
                firmware_updates_switch.get_active(),
            )
            window.close()
            self._add_notification("healthy", "Preferences saved", "SentryPulse settings were updated.")
            if new_diagnostic_settings != old_diagnostic_settings:
                self.refresh_health(manual=True)

        save.connect("clicked", save_preferences)
        window.set_content(outer)
        window.present()

    def _preference_switch(self, title: str, detail: str, active: bool) -> tuple[Gtk.Widget, Gtk.Switch]:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        row.add_css_class("preference-row")
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        text.set_hexpand(True)
        heading = Gtk.Label(label=title, xalign=0)
        heading.add_css_class("card-title")
        text.append(heading)
        sub = Gtk.Label(label=detail, xalign=0)
        sub.set_wrap(True)
        sub.add_css_class("section-detail")
        text.append(sub)
        row.append(text)
        switch = Gtk.Switch()
        switch.set_active(active)
        switch.set_valign(Gtk.Align.CENTER)
        row.append(switch)
        return row, switch

    def _preference_spin(self, title: str, detail: str, minimum: int, maximum: int, value: int) -> tuple[Gtk.Widget, Gtk.SpinButton]:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        row.add_css_class("preference-row")
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        text.set_hexpand(True)
        heading = Gtk.Label(label=title, xalign=0)
        heading.add_css_class("card-title")
        text.append(heading)
        sub = Gtk.Label(label=detail, xalign=0)
        sub.set_wrap(True)
        sub.add_css_class("section-detail")
        text.append(sub)
        row.append(text)
        spin = Gtk.SpinButton.new_with_range(minimum, maximum, 1)
        spin.set_value(value)
        spin.set_valign(Gtk.Align.CENTER)
        row.append(spin)
        return row, spin

    def _preference_dropdown(self, title: str, detail: str, options: list[str], selected: int) -> tuple[Gtk.Widget, Gtk.DropDown]:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        row.add_css_class("preference-row")
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        text.set_hexpand(True)
        heading = Gtk.Label(label=title, xalign=0)
        heading.add_css_class("card-title")
        text.append(heading)
        sub = Gtk.Label(label=detail, xalign=0)
        sub.set_wrap(True)
        sub.add_css_class("section-detail")
        text.append(sub)
        row.append(text)
        dropdown = Gtk.DropDown.new_from_strings(options)
        dropdown.set_selected(selected)
        dropdown.set_valign(Gtk.Align.CENTER)
        dropdown.set_size_request(210, -1)
        row.append(dropdown)
        return row, dropdown
