# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import json
import os
import shutil
import subprocess
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from . import APP_NAME, __version__
from .actions import (
    ActionSpec,
    action_catalog,
    process_action_spec,
    service_action_spec,
    startup_disable_command,
    startup_enable_command,
)
from .ai_control import AIControlEngine, ProposedAction
from .audit import AuditLog
from .assistant import (
    ask_ollama,
    fast_voice_command,
    ollama_available,
    repair_plan,
    rule_based_explanation,
    rule_based_live_explanation,
)
from .changes import HealthChange, compare_health_snapshots, render_health_changes
from .design import THEME_LABELS, THEME_VALUES, normalize_theme
from .health import BACKUP_CONFIG, collect_health, snapshot_to_dict, snapshot_to_json
from .history import MetricHistory, ProcessHistoryTracker, ThresholdEvent, ThresholdMonitor
from .live_monitor import (
    LiveMonitorCollector,
    LiveSnapshot,
    ProcessSample,
    format_bytes,
    format_rate,
    format_uptime,
    live_snapshot_context,
)
from .models import CheckResult, HealthSnapshot, TaskResult
from .notifications import NotificationStore
from .platform_support import detect_system_profile
from .policy import AIControlPolicy, PERMISSION_LABELS, PERMISSION_LEVELS, RISK_LABELS
from .reports import export_diagnostic_bundle, export_report, human_report
from .recommendations import Recommendation, generate_recommendations
from .service_monitor import ServiceCollector, ServiceSample, service_details_command, service_logs_command
from .sentinel import SentinelWindow
from .voice import VoiceController, detect_voice_capabilities
from .settings import SettingsStore
from .util import REPORT_DIR, STATE_DIR, atomic_write_text, first_existing_command, load_json, now_iso, read_text, run_command
from .widgets import HistoryChart, InlineBanner, NotificationPopover, STATUS_CLASSES, StatusCard

LAUNCH_ACTIONS = {
    "backup.timeshift",
    "security.firewall",
    "security.flatseal",
    "security.lynis",
    "firmware.review",
    "devices.phone-integration",
    "devices.syncthing",
    "devices.opensnitch",
    "performance.easyeffects",
    "maintenance.updater",
    "maintenance.logs",
    "maintenance.cleanup",
}
OUTPUT_ACTIONS = {"backup.status"}


class SentryPulseWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application) -> None:
        super().__init__(application=app)
        self.app = app
        self.settings = SettingsStore()
        self.sentinel_window: SentinelWindow | None = None
        self._closing_application = False
        self._sentinel_main_was_minimized = False
        self._sentinel_main_was_visible = False
        self._sentinel_main_minimized_by_mode = False
        self.store = NotificationStore()
        self.actions = action_catalog()
        self.ai_policy = AIControlPolicy()
        self.ai_engine = AIControlEngine(self.actions)
        self.ai_audit = AuditLog()
        self.ai_plan: list[ProposedAction] = []
        self.ai_last_question = ""
        self.ai_recommendations: list[ProposedAction] = []
        ignored = self.settings.get("ai_ignored_actions", [])
        self.ai_ignored_actions = set(ignored if isinstance(ignored, list) else [])
        self.executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="sentrypulse")
        self.current_snapshot: HealthSnapshot | None = None
        self.live_collector = LiveMonitorCollector()
        self.live_snapshot: LiveSnapshot | None = None
        self.live_monitor_running = False
        self.live_background_tick = 0
        self.metric_history = MetricHistory(max_points=900)
        self.process_history = ProcessHistoryTracker(max_points=180)
        self.threshold_monitor = ThresholdMonitor(sustain_samples=3)
        self.history_range_seconds = int(self.settings.get("monitor_history_minutes", 15)) * 60
        self.live_history_widgets: dict[str, HistoryChart] = {}
        self.previous_health_data = load_json(STATE_DIR / "last-health.json", {})
        self.health_changes: list[HealthChange] = []
        self.service_collector = ServiceCollector()
        self.service_samples: list[ServiceSample] = []
        self.service_monitor_running = False
        self.service_filter_text = ""
        self.ai_focus_context: dict[str, object] | None = None
        self.ai_force_live_context = False
        self.live_metric_widgets: dict[str, tuple[Gtk.Label, Gtk.Label, Gtk.ProgressBar]] = {}
        self.card_registry: dict[str, list[StatusCard]] = {}
        self.nav_buttons: dict[str, Gtk.ToggleButton] = {}
        self.active_tasks = 0
        self.health_running = False
        self.initial_check = True
        self.last_issue_signature: tuple[str, ...] = ()
        self.periodic_minutes = 0
        self.ai_audit.record(
            "session_started",
            "SentryPulse opened with supervised AI Control available.",
            metadata={
                "permission": self.ai_policy.normalize_permission(str(self.settings.get("ai_permission_level", "recommend"))),
                "enabled": bool(self.settings.get("ai_enabled", True)),
            },
        )

        self.set_title("SentryPulse")
        self.set_default_size(
            int(self.settings.get("window_width", 1180)),
            int(self.settings.get("window_height", 760)),
        )
        self.set_size_request(860, 600)
        self._apply_theme()
        self._load_css()

        self.toast_overlay = Adw.ToastOverlay()
        self.toast_overlay.set_child(self._build_shell())
        self.set_content(self.toast_overlay)
        self.connect("close-request", self._on_close)
        GLib.idle_add(self.refresh_health)
        GLib.timeout_add_seconds(60, self._periodic_tick)
        GLib.timeout_add(450, self._pulse_progress)
        GLib.timeout_add_seconds(2, self._live_monitor_tick)
        GLib.timeout_add_seconds(12, self._service_monitor_tick)
        self._sentinel_startup_launched = False
        if not bool(self.settings.get("first_run_complete", False)):
            GLib.timeout_add(700, self._show_170_welcome)
        elif bool(self.settings.get("sentinel_launch_on_startup", False)):
            GLib.timeout_add(900, self._launch_sentinel_on_startup)

    # ---------- Window shell ----------

    def _load_css(self) -> None:
        css_path = Path(__file__).with_name("style.css")
        provider = Gtk.CssProvider()
        provider.load_from_path(str(css_path))
        display = Gdk.Display.get_default()
        if display:
            Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def _build_shell(self) -> Gtk.Widget:
        shell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        shell.append(self._build_header())
        shell.append(self._build_navigation())
        self.banner = InlineBanner(self._open_route)
        shell.append(self.banner)
        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(180)
        self.stack.set_vexpand(True)
        self.stack.connect("notify::visible-child-name", self._on_page_changed)
        self._add_pages()
        start_page = str(self.settings.get("last_page", "dashboard")) if self.settings.get("remember_last_page", True) else "dashboard"
        self.stack.set_visible_child_name(start_page if start_page in self.nav_buttons else "dashboard")
        shell.append(self.stack)
        shell.append(self._build_footer())
        return shell

    def _build_header(self) -> Gtk.Widget:
        header = Adw.HeaderBar()
        header.add_css_class("app-header")
        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        title = Gtk.Label(label="SentryPulse", xalign=0)
        title.add_css_class("app-title")
        subtitle = Gtk.Label(label="Health, protection, performance and recovery", xalign=0)
        subtitle.add_css_class("app-subtitle")
        title_box.append(title)
        title_box.append(subtitle)
        header.set_title_widget(title_box)

        about = Gtk.Button(icon_name="help-about-symbolic")
        about.set_tooltip_text("About, release notes and SentryPulse updates")
        about.connect("clicked", lambda _button: self._show_about())
        header.pack_end(about)

        sentinel = Gtk.Button(icon_name="view-fullscreen-symbolic")
        sentinel.add_css_class("sentinel-launch")
        sentinel.set_tooltip_text("Enter Sentinel Mode")
        sentinel.connect("clicked", lambda _button: self._open_sentinel_mode())
        header.pack_end(sentinel)

        preferences = Gtk.Button(icon_name="emblem-system-symbolic")
        preferences.set_tooltip_text("SentryPulse preferences")
        preferences.connect("clicked", lambda _button: self._show_preferences())
        header.pack_end(preferences)

        self.bell_content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        self.bell_content.append(Gtk.Image.new_from_icon_name("notifications-symbolic"))
        self.bell_badge = Gtk.Label(label="")
        self.bell_badge.add_css_class("bell-badge")
        self.bell_content.append(self.bell_badge)
        self.bell_button = Gtk.MenuButton()
        self.bell_button.set_tooltip_text("Notification centre")
        self.bell_button.set_child(self.bell_content)
        self.notification_popover = NotificationPopover(self.store, self._update_bell_badge, self._open_route)
        self.bell_button.set_popover(self.notification_popover)
        header.pack_end(self.bell_button)

        refresh = Gtk.Button(icon_name="view-refresh-symbolic")
        refresh.set_tooltip_text("Refresh all system checks")
        refresh.connect("clicked", lambda _button: self.refresh_health(manual=True))
        header.pack_end(refresh)

        self.header_status = Gtk.Label(label="Checking system")
        self.header_status.add_css_class("header-status")
        self.header_status.add_css_class("unknown")
        header.pack_end(self.header_status)
        self._update_bell_badge()
        return header

    def _build_navigation(self) -> Gtk.Widget:
        outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        outer.add_css_class("top-navigation-wrap")
        outer.set_margin_start(18)
        outer.set_margin_end(18)
        outer.set_margin_top(8)
        outer.set_margin_bottom(8)

        tab_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        tab_box.add_css_class("top-navigation")
        first: Gtk.ToggleButton | None = None
        for page_name, label, icon in (
            ("dashboard", "Dashboard", "view-grid-symbolic"),
            ("monitor", "Live Monitor", "utilities-system-monitor-symbolic"),
            ("security", "Security", "security-high-symbolic"),
            ("maintenance", "Maintenance", "emblem-system-symbolic"),
            ("recommendations", "Recommendations", "starred-symbolic"),
        ):
            button = self._nav_button(label, icon, page_name)
            if first is None:
                first = button
            else:
                button.set_group(first)
            tab_box.append(button)
            self.nav_buttons[page_name] = button

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        scroller.set_hexpand(True)
        scroller.set_propagate_natural_height(True)
        scroller.set_child(tab_box)
        outer.append(scroller)

        assistant = self._nav_button("AI Control", "system-search-symbolic", "assistant")
        assistant.set_group(first)
        assistant.add_css_class("assistant-tab")
        outer.append(assistant)
        self.nav_buttons["assistant"] = assistant

        start_page = str(self.settings.get("last_page", "dashboard")) if self.settings.get("remember_last_page", True) else "dashboard"
        self.nav_buttons.get(start_page, self.nav_buttons["dashboard"]).set_active(True)
        return outer

    def _nav_button(self, label: str, icon: str, page: str) -> Gtk.ToggleButton:
        button = Gtk.ToggleButton()
        button.add_css_class("nav-tab")
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
        content.append(Gtk.Image.new_from_icon_name(icon))
        content.append(Gtk.Label(label=label))
        button.set_child(content)
        button.connect("toggled", self._on_nav_toggled, page)
        return button

    def _on_nav_toggled(self, button: Gtk.ToggleButton, page: str) -> None:
        if button.get_active() and hasattr(self, "stack"):
            self.stack.set_visible_child_name(page)
            if self.settings.get("remember_last_page", True):
                self.settings.set("last_page", page)

    def _open_route(self, route: str) -> None:
        page = route.split("/", 1)[0]
        aliases = {
            "backup": "recommendations",
            "performance": "recommendations",
            "devices": "recommendations",
        }
        page = aliases.get(page, page)
        button = self.nav_buttons.get(page)
        if button:
            button.set_active(True)

    def _build_footer(self) -> Gtk.Widget:
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        footer.add_css_class("status-footer")
        footer.set_margin_start(20)
        footer.set_margin_end(20)
        footer.set_margin_top(7)
        footer.set_margin_bottom(7)
        self.footer_checked = Gtk.Label(label="Last full check: waiting", xalign=0)
        self.footer_checked.set_hexpand(True)
        footer.append(self.footer_checked)
        self.task_progress = Gtk.ProgressBar()
        self.task_progress.set_size_request(150, -1)
        self.task_progress.set_show_text(True)
        self.task_progress.set_text("")
        self.task_progress.set_visible(False)
        footer.append(self.task_progress)
        self.footer_backup = Gtk.Label(label="Backup: checking")
        footer.append(self.footer_backup)
        self.footer_warnings = Gtk.Label(label="Warnings: checking")
        footer.append(self.footer_warnings)
        self.footer_power = Gtk.Label(label="Power: checking")
        footer.append(self.footer_power)
        return footer

    def _on_close(self, _window: Gtk.Window) -> bool:
        self._closing_application = True
        self.settings.update({"window_width": self.get_width(), "window_height": self.get_height()})
        if self.sentinel_window is not None:
            self.sentinel_window.close()
            self.sentinel_window = None
        self.executor.shutdown(wait=False, cancel_futures=True)
        return False

    def _apply_theme(self) -> None:
        theme = normalize_theme(str(self.settings.get("appearance", "system")))
        manager = Adw.StyleManager.get_default()
        scheme = {
            "system": Adw.ColorScheme.DEFAULT,
            "light": Adw.ColorScheme.FORCE_LIGHT,
            "dark": Adw.ColorScheme.FORCE_DARK,
            "sentinel": Adw.ColorScheme.FORCE_DARK,
        }[theme]
        manager.set_color_scheme(scheme)
        if theme == "sentinel":
            self.add_css_class("sentinel-theme")
        else:
            self.remove_css_class("sentinel-theme")

    def _main_window_is_minimized(self) -> bool:
        """Best-effort GTK/GDK minimized-state detection.

        Some compositors do not expose the state immediately. In that case we
        safely assume the active launcher window was not already minimized.
        """
        try:
            surface = self.get_surface()
            state = surface.get_state() if surface is not None else 0
            return bool(state & Gdk.ToplevelState.MINIMIZED)
        except (AttributeError, TypeError):
            return False

    def _minimize_main_for_sentinel(self) -> bool:
        if (
            self.sentinel_window is not None
            and self.sentinel_window.get_visible()
            and not self._closing_application
            and bool(self.settings.get("sentinel_minimize_main", True))
            and self._sentinel_main_was_visible
            and not self._sentinel_main_was_minimized
        ):
            self.minimize()
            self._sentinel_main_minimized_by_mode = True
        return False

    def _restore_main_after_sentinel(self) -> bool:
        if self._closing_application:
            return False
        should_restore = (
            self._sentinel_main_minimized_by_mode
            and self._sentinel_main_was_visible
            and not self._sentinel_main_was_minimized
        )
        self._sentinel_main_minimized_by_mode = False
        if should_restore:
            try:
                self.unminimize()
            except AttributeError:
                pass
            self.present()
        return False

    def _launch_sentinel_on_startup(self) -> bool:
        """Open Sentinel once after the normal window has initialized."""
        if self._sentinel_startup_launched or self.sentinel_window is not None:
            return False
        self._sentinel_startup_launched = True
        self._open_sentinel_mode()
        return False

    def _open_sentinel_mode(self) -> None:
        if self.sentinel_window is not None:
            self.sentinel_window.present()
            return
        self._sentinel_main_was_visible = self.get_visible()
        self._sentinel_main_was_minimized = self._main_window_is_minimized()
        self._sentinel_main_minimized_by_mode = False
        self._refresh_live_monitor(force=True)
        self.sentinel_window = SentinelWindow(
            application=self.app,
            parent=self,
            snapshot_provider=lambda: self.live_snapshot,
            health_provider=lambda: self.current_snapshot,
            permission_provider=self._ai_permission,
            pending_plan_provider=lambda: len(self.ai_plan),
            on_refresh=lambda: (self.refresh_health(manual=True), self._refresh_live_monitor(force=True)),
            on_open_plan=self._sentinel_open_plan,
            on_kill_agent=self._kill_agent,
            on_close_mode=self._sentinel_closed,
            on_voice_request=self._sentinel_voice_request,
            voice_controller=self._build_voice_controller(),
            speak_briefings=bool(self.settings.get("sentinel_speak_briefings", True)),
            motion_enabled=bool(self.settings.get("sentinel_motion", True)),
            start_fullscreen=bool(self.settings.get("sentinel_start_fullscreen", False)),
            start_maximized=bool(self.settings.get("sentinel_start_maximized", True)),
            initial_width=int(self.settings.get("sentinel_window_width", 1540)),
            initial_height=int(self.settings.get("sentinel_window_height", 900)),
            on_geometry_changed=self._save_sentinel_geometry,
        )
        self.sentinel_window.present()
        if bool(self.settings.get("sentinel_minimize_main", True)):
            GLib.idle_add(self._minimize_main_for_sentinel)
        self.ai_audit.record(
            "sentinel_mode_opened",
            "Sentinel Mode opened as a local telemetry and supervised-control display.",
            metadata={
                "permission": self._ai_permission(),
                "main_window_minimized": bool(self.settings.get("sentinel_minimize_main", True)),
            },
        )


    def _save_sentinel_geometry(self, geometry: dict[str, int | bool]) -> None:
        values: dict[str, int | bool] = {}
        if "width" in geometry:
            values["sentinel_window_width"] = int(geometry["width"])
        if "height" in geometry:
            values["sentinel_window_height"] = int(geometry["height"])
        if "maximized" in geometry:
            values["sentinel_start_maximized"] = bool(geometry["maximized"])
        if values:
            self.settings.update(values)

    def _build_voice_controller(self) -> VoiceController | None:
        if not bool(self.settings.get("sentinel_voice_enabled", True)):
            return None
        return VoiceController(
            vosk_model_path=str(self.settings.get("sentinel_vosk_model_path", "")),
            whisper_model_path=str(self.settings.get("sentinel_whisper_model_path", "")),
            microphone_device=str(self.settings.get("sentinel_microphone_device", "default")),
            tts_voice=str(self.settings.get("sentinel_tts_voice", "")),
        )

    def _sentinel_voice_request(
        self,
        question: str,
        on_answer: Callable[[str], None],
        on_error: Callable[[str], None],
    ) -> None:
        if not self._ai_enabled() or self._ai_permission() == "locked":
            on_error("AI Control is disabled or locked.")
            return
        if self.current_snapshot is None:
            on_error("The health snapshot is not ready yet.")
            return
        provider = str(self.settings.get("assistant_provider", "auto"))
        model = str(self.settings.get("assistant_model", ""))
        use_ollama = provider == "ollama" or (provider == "auto" and ollama_available())
        live_context = live_snapshot_context(self.live_snapshot) if self.live_snapshot and bool(self.settings.get("ai_include_live_monitor", True)) else None
        if live_context is not None and len(self.metric_history):
            live_context["session_history"] = self.metric_history.summary(self.history_range_seconds)
        snapshot = self.current_snapshot
        fast_answer = fast_voice_command(question, live_context=live_context, snapshot=snapshot)
        self.ai_audit.record(
            "sentinel_voice_question",
            "An offline push-to-talk request was submitted; audio and transcript were not stored in the audit trail.",
            metadata={
                "provider": "fast-router" if fast_answer is not None else ("ollama" if use_ollama else "rules"),
                "permission": self._ai_permission(),
            },
        )
        if fast_answer is not None:
            self.ai_audit.record("sentinel_voice_fast_answer", "A deterministic live-data voice response was generated; no AI model or action was used.")
            GLib.idle_add(on_answer, fast_answer)
            return
        def worker() -> str:
            if use_ollama:
                try:
                    return ask_ollama(
                        snapshot, question, model,
                        include_optional_modules=bool(self.settings.get("ai_include_optional_modules", False)),
                        live_context=live_context,
                        timeout_seconds=float(self.settings.get("assistant_timeout_seconds", 300)),
                        keep_alive=str(self.settings.get("assistant_keep_alive", "10m")),
                        max_tokens=int(self.settings.get("sentinel_voice_max_tokens", 160)),
                    )
                except RuntimeError as exc:
                    message = str(exc)
                    if "timed out" not in message.lower():
                        raise
                    fallback = rule_based_live_explanation(live_context) if live_context else rule_based_explanation(snapshot)
                    return "The local AI model took too long to answer. Here is a safe local briefing instead.\n\n" + fallback
            if live_context:
                return rule_based_live_explanation(live_context)
            return rule_based_explanation(snapshot)
        future = self.executor.submit(worker)
        def finished(done: Future) -> None:
            try:
                answer = done.result()
            except Exception as exc:
                GLib.idle_add(on_error, str(exc))
            else:
                self.ai_audit.record("sentinel_voice_answer", "A local voice response was generated; no action was executed.")
                GLib.idle_add(on_answer, answer)
        future.add_done_callback(finished)

    def _sentinel_open_plan(self) -> None:
        if self.sentinel_window is not None:
            self.sentinel_window.close()
        self._open_route("assistant")
        if hasattr(self, "ai_substack"):
            self.ai_substack.set_visible_child_name("plan")
        try:
            self.unminimize()
        except AttributeError:
            pass
        self.present()

    def _sentinel_closed(self) -> None:
        self.sentinel_window = None
        GLib.idle_add(self._restore_main_after_sentinel)

    # ---------- Layout helpers ----------

    def _add_pages(self) -> None:
        self.stack.add_named(self._dashboard_page(), "dashboard")
        self.stack.add_named(self._live_monitor_page(), "monitor")
        self.stack.add_named(self._security_page(), "security")
        self.stack.add_named(self._maintenance_page(), "maintenance")
        self.stack.add_named(self._recommendations_page(), "recommendations")
        self.stack.add_named(self._assistant_page(), "assistant")

    def _major_page(self, title: str, subtitle: str, sections: list[tuple[str, str, Gtk.Widget]]) -> Gtk.Widget:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        heading_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        heading_box.set_margin_top(20)
        heading_box.set_margin_start(28)
        heading_box.set_margin_end(28)
        title_label = Gtk.Label(label=title, xalign=0)
        title_label.add_css_class("page-title")
        heading_box.append(title_label)
        subtitle_label = Gtk.Label(label=subtitle, xalign=0)
        subtitle_label.add_css_class("page-subtitle")
        subtitle_label.set_wrap(True)
        heading_box.append(subtitle_label)
        outer.append(heading_box)

        substack = Gtk.Stack()
        substack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        substack.set_transition_duration(150)
        substack.set_vexpand(True)
        switcher = Gtk.StackSwitcher()
        switcher.set_stack(substack)
        switcher.set_halign(Gtk.Align.START)
        switcher.add_css_class("secondary-tabs")
        switcher.set_margin_start(28)
        switcher.set_margin_end(28)
        switcher.set_margin_top(12)
        switcher.set_margin_bottom(8)
        outer.append(switcher)
        for name, label, widget in sections:
            substack.add_titled(widget, name, label)
        if title == "AI Control":
            self.ai_substack = substack
        elif title == "Live Monitor":
            self.live_substack = substack
        elif title == "Dashboard":
            self.dashboard_substack = substack
        outer.append(substack)
        return outer

    def _content_page(self) -> tuple[Gtk.ScrolledWindow, Gtk.Box]:
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        content.set_margin_top(12)
        content.set_margin_bottom(28)
        content.set_margin_start(28)
        content.set_margin_end(28)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)
        scroll.set_child(content)
        return scroll, content

    def _section_title(self, text: str, detail: str = "") -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(7)
        title = Gtk.Label(label=text, xalign=0)
        title.add_css_class("section-title")
        box.append(title)
        if detail:
            sub = Gtk.Label(label=detail, xalign=0)
            sub.add_css_class("section-detail")
            sub.set_wrap(True)
            box.append(sub)
        return box

    def _card_grid(self, specs: list[tuple[str, str, str]], columns: int = 3) -> Gtk.Grid:
        grid = Gtk.Grid(column_spacing=14, row_spacing=14)
        grid.set_column_homogeneous(True)
        for index, (key, title, icon) in enumerate(specs):
            card = StatusCard(icon, title, key)
            self.card_registry.setdefault(key, []).append(card)
            grid.attach(card, index % columns, index // columns, 1, 1)
        return grid

    def _action_bar(self, action_ids: list[str], *, wrap: bool = True) -> Gtk.Widget:
        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_column_spacing(9)
        flow.set_row_spacing(9)
        flow.set_max_children_per_line(5 if wrap else len(action_ids))
        flow.set_min_children_per_line(1)
        flow.add_css_class("action-bar")
        for action_id in action_ids:
            spec = self.actions[action_id]
            button = Gtk.Button(label=spec.label, icon_name=spec.icon)
            button.set_tooltip_text(spec.description)
            button.connect("clicked", lambda _button, value=action_id: self._perform_action(value))
            flow.append(button)
        return flow

    def _custom_action_bar(self, actions: list[tuple[str, str, Callable[[], None], str]]) -> Gtk.Widget:
        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_column_spacing(9)
        flow.set_row_spacing(9)
        flow.set_max_children_per_line(5)
        flow.add_css_class("action-bar")
        for label, icon, callback, tooltip in actions:
            button = Gtk.Button(label=label, icon_name=icon)
            button.set_tooltip_text(tooltip)
            button.connect("clicked", lambda _button, cb=callback: cb())
            flow.append(button)
        return flow

    def _info_panel(self, title: str, body: str, icon: str = "dialog-information-symbolic") -> Gtk.Widget:
        panel = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        panel.add_css_class("info-panel")
        image = Gtk.Image.new_from_icon_name(icon)
        image.set_pixel_size(32)
        panel.append(image)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        text.set_hexpand(True)
        heading = Gtk.Label(label=title, xalign=0)
        heading.add_css_class("panel-title")
        text.append(heading)
        label = Gtk.Label(label=body, xalign=0)
        label.set_wrap(True)
        label.add_css_class("section-detail")
        text.append(label)
        panel.append(text)
        return panel

    # ---------- Dashboard ----------

    def _hero(self) -> Gtk.Widget:
        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=24)
        hero.add_css_class("hero-card")
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        left.set_hexpand(True)
        eyebrow = Gtk.Label(label="OVERALL SYSTEM HEALTH", xalign=0)
        eyebrow.add_css_class("eyebrow")
        left.append(eyebrow)
        self.hero_title = Gtk.Label(label="Running diagnostics…", xalign=0)
        self.hero_title.add_css_class("hero-title")
        left.append(self.hero_title)
        self.hero_detail = Gtk.Label(label="SentryPulse is collecting the workstation's vital signs.", xalign=0)
        self.hero_detail.set_wrap(True)
        self.hero_detail.add_css_class("hero-detail")
        left.append(self.hero_detail)
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        run_button = Gtk.Button(label="Run full check", icon_name="view-refresh-symbolic")
        run_button.add_css_class("suggested-action")
        run_button.connect("clicked", lambda _button: self.refresh_health(manual=True))
        actions.append(run_button)
        report_button = Gtk.Button(label="View report", icon_name="text-x-generic-symbolic")
        report_button.connect("clicked", lambda _button: self._show_health_report())
        actions.append(report_button)
        changes_button = Gtk.Button(label="What changed?", icon_name="view-refresh-symbolic")
        changes_button.connect("clicked", lambda _button: self._open_health_changes())
        actions.append(changes_button)
        left.append(actions)
        hero.append(left)

        score_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        score_box.add_css_class("score-ring")
        score_box.set_valign(Gtk.Align.CENTER)
        self.score_label = Gtk.Label(label="--")
        self.score_label.add_css_class("score-number")
        score_box.append(self.score_label)
        caption = Gtk.Label(label="health score")
        caption.add_css_class("score-caption")
        score_box.append(caption)
        hero.append(score_box)
        return hero

    def _dashboard_page(self) -> Gtk.Widget:
        overview_scroll, overview = self._content_page()
        overview.append(self._hero())
        overview.append(self._section_title("System overview", "Core safeguards and recovery checks appear first."))
        overview.append(self._card_grid([
            ("apparmor", "AppArmor", "security-high-symbolic"),
            ("firewall", "Firewall", "network-wired-symbolic"),
            ("clamav", "Antivirus", "security-medium-symbolic"),
            ("backup", "File recovery", "folder-remote-symbolic"),
            ("backup_verify", "Recovery verification", "emblem-default-symbolic"),
            ("storage", "Storage", "drive-harddisk-symbolic"),
            ("services", "Services", "system-run-symbolic"),
            ("updates", "System updates", "software-update-available-symbolic"),
            ("temperature", "Temperature", "temperature-symbolic"),
        ]))
        overview.append(self._section_title("Quick actions"))
        overview.append(self._custom_action_bar([
            ("Open Live Monitor", "utilities-system-monitor-symbolic", lambda: self._open_route("monitor"), "Inspect current system activity."),
            ("Review recommendations", "starred-symbolic", lambda: self._open_route("recommendations"), "See evidence-supported improvements."),
            ("Run security scan", "security-medium-symbolic", lambda: self._perform_action("security.scan"), "Scan configured locations using the detected protection provider."),
            ("Check updates", "software-update-available-symbolic", lambda: self._perform_action("maintenance.updater"), "Open the system update workflow."),
        ]))

        activity_scroll, activity = self._content_page()
        activity.append(self._info_panel(
            "Activity is recorded locally",
            "Completed tasks and health changes appear in the notification centre. SentryPulse keeps the latest 200 records in your user state directory.",
            "notifications-symbolic",
        ))
        self.activity_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        activity.append(self.activity_box)
        self._refresh_activity_summary()

        changes_scroll, changes = self._content_page()
        changes.append(self._info_panel(
            "Two-snapshot comparison",
            "SentryPulse compares the current full health check with the previous saved check. It reports only observed diagnostic changes and does not infer causes that the snapshots cannot prove.",
            "view-refresh-symbolic",
        ))
        self.health_changes_summary = Gtk.Label(label="Run a full check to compare snapshots.", xalign=0)
        self.health_changes_summary.add_css_class("live-summary")
        self.health_changes_summary.set_wrap(True)
        changes.append(self.health_changes_summary)
        self.health_changes_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        changes.append(self.health_changes_box)
        changes.append(self._custom_action_bar([
            ("Export change report", "document-save-symbolic", self._export_change_report, "Save the latest two-snapshot comparison as a private text report."),
            ("Run another full check", "view-refresh-symbolic", lambda: self.refresh_health(manual=True), "Collect a new full health snapshot."),
        ]))
        self._render_health_changes()
        self._render_recommendations()

        return self._major_page(
            "Dashboard",
            "A unified view of protection, recovery, performance and maintenance.",
            [("overview", "Overview", overview_scroll), ("changes", "What changed", changes_scroll), ("activity", "Recent activity", activity_scroll)],
        )

    # ---------- Security ----------

    def _security_page(self) -> Gtk.Widget:
        overview_scroll, overview = self._content_page()
        overview.append(self._card_grid([
            ("apparmor", "Application confinement", "security-high-symbolic"),
            ("firewall", "Network firewall", "network-wired-symbolic"),
            ("clamav", "Malware protection", "security-medium-symbolic"),
            ("downloads_scan", "Scheduled scanning", "folder-download-symbolic"),
        ], columns=2))
        overview.append(self._section_title(
            "Protection controls",
            "SentryPulse reports the protection providers already present. Missing optional security products belong in Recommendations, not the core dashboard.",
        ))
        overview.append(self._action_bar(["security.scan", "security.firewall"]))
        overview.append(self._info_panel(
            "Provider-neutral security",
            "The health engine distinguishes confinement, incoming firewall protection, malware scanning, and scheduled checks. It does not require one branded tool for every role.",
            "security-high-symbolic",
        ))

        return self._major_page(
            "Security",
            "Core protection status without turning optional utilities into mandatory requirements.",
            [("overview", "Overview", overview_scroll)],
        )

    # ---------- Backup ----------

    def _backup_page(self) -> Gtk.Widget:
        overview_scroll, overview = self._content_page()
        overview.append(self._card_grid([
            ("backup", "File recovery", "folder-remote-symbolic"),
            ("backup_verify", "Integrity and restore proof", "emblem-default-symbolic"),
            ("timeshift", "System snapshots", "document-revert-symbolic"),
            ("storage", "Local storage", "drive-harddisk-symbolic"),
        ], columns=2))
        overview.append(self._section_title("Backup actions"))
        overview.append(self._action_bar(["backup.run", "backup.verify", "backup.restore-test", "backup.status", "backup.timeshift", "install.backup-tools", "install.timeshift"]))

        snapshots_scroll, snapshots = self._content_page()
        snapshots.append(self._info_panel(
            "Two recovery layers",
            "Restic protects personal files in an encrypted repository. Timeshift protects system state. They solve different problems and should not replace each other.",
            "document-revert-symbolic",
        ))
        snapshots.append(self._section_title("Snapshot and restore tools"))
        snapshots.append(self._custom_action_bar([
            ("List Restic snapshots", "view-list-symbolic", self._show_restic_snapshots, "Read the latest encrypted snapshots without restoring them."),
            ("Restore guide", "help-browser-symbolic", self._show_restore_guide, "Open the safe restore workflow and commands."),
            ("Open Timeshift", "document-revert-symbolic", lambda: self._perform_action("backup.timeshift"), "Review system snapshots."),
        ]))

        verification_scroll, verification = self._content_page()
        verification.append(self._card_grid([
            ("backup_verify", "Repository and restore proof", "emblem-default-symbolic"),
            ("backup", "Latest backup", "folder-remote-symbolic"),
        ], columns=2))
        verification.append(self._section_title("Verification"))
        verification.append(self._action_bar(["backup.verify", "backup.restore-test", "backup.status"]))
        verification.append(self._info_panel(
            "Success is not proof",
            "A completed upload confirms that data was sent. Repository checks and test restores confirm that it can be read back.",
            "emblem-default-symbolic",
        ))

        schedule_scroll, schedule = self._content_page()
        schedule.append(self._info_panel(
            "Current retention target",
            "7 daily, 5 weekly, 12 monthly and 3 yearly snapshots. Pruning remains separate from ordinary backup runs.",
            "appointment-soon-symbolic",
        ))
        schedule.append(self._custom_action_bar([
            ("Show user timers", "appointment-soon-symbolic", self._show_user_timers, "Review backup and verification schedules."),
            ("Backup status", "view-list-symbolic", lambda: self._perform_action("backup.status"), "Show the current backup state."),
        ]))

        return self._major_page(
            "Backup & Recovery",
            "Encrypted copies are useful. Verified restores are proof that the parachute opens.",
            [
                ("overview", "Overview", overview_scroll),
                ("snapshots", "Snapshots & restore", snapshots_scroll),
                ("verification", "Verification", verification_scroll),
                ("schedule", "Schedule", schedule_scroll),
            ],
        )

    # ---------- Performance ----------

    def _performance_page(self) -> Gtk.Widget:
        overview_scroll, overview = self._content_page()
        overview.append(self._card_grid([
            ("kernel", "Running kernel", "computer-symbolic"),
            ("power", "Power profile", "battery-symbolic"),
            ("gamemode", "GameMode", "applications-games-symbolic"),
            ("mangohud", "MangoHud", "utilities-system-monitor-symbolic"),
            ("temperature", "Thermals", "temperature-symbolic"),
            ("zram", "Compressed swap", "memory-symbolic"),
        ], columns=3))
        overview.append(self._section_title("Performance tools"))
        overview.append(self._action_bar(["performance.live-monitor", "performance.easyeffects", "install.gaming"]))

        power_scroll, power = self._content_page()
        power.append(self._card_grid([
            ("power", "Current power profile", "battery-symbolic"),
            ("temperature", "Current temperature", "temperature-symbolic"),
        ], columns=2))
        power.append(self._section_title("Choose a profile", "SentryPulse asks power-profiles-daemon to change modes. It does not force a permanent CPU governor."))
        power.append(self._action_bar(["power.saver", "power.balanced", "power.performance"]))

        gaming_scroll, gaming = self._content_page()
        gaming.append(self._card_grid([
            ("gamemode", "GameMode", "applications-games-symbolic"),
            ("mangohud", "MangoHud", "utilities-system-monitor-symbolic"),
            ("kernel", "Kernel", "computer-symbolic"),
        ], columns=3))
        gaming.append(self._info_panel(
            "Steam launch option",
            "Use: gamemoderun mangohud %command%  The system should return to its previous power profile after the game exits.",
            "applications-games-symbolic",
        ))
        gaming.append(self._action_bar(["performance.live-monitor", "performance.easyeffects"]))

        memory_scroll, memory = self._content_page()
        memory.append(self._card_grid([
            ("zram", "ZRAM compressed swap", "memory-symbolic"),
            ("temperature", "Thermal reading", "temperature-symbolic"),
            ("storage", "Disk capacity", "drive-harddisk-symbolic"),
        ], columns=3))
        memory.append(self._section_title("Memory and thermal tools"))
        memory.append(self._action_bar(["install.zram", "performance.live-monitor"]))

        return self._major_page(
            "Performance",
            "Kernel, power, gaming and thermal controls without making full throttle the default lifestyle.",
            [
                ("overview", "Overview", overview_scroll),
                ("power", "Power", power_scroll),
                ("gaming", "Gaming & audio", gaming_scroll),
                ("memory", "Memory & thermals", memory_scroll),
            ],
        )

    # ---------- Live Monitor ----------

    def _live_metric_card(self, key: str, title: str, icon_name: str) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9)
        card.add_css_class("live-metric-card")
        card.set_hexpand(True)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=9)
        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.add_css_class("card-icon")
        header.append(icon)
        heading = Gtk.Label(label=title, xalign=0)
        heading.add_css_class("card-title")
        heading.set_hexpand(True)
        header.append(heading)
        card.append(header)

        value = Gtk.Label(label="Waiting for live sample", xalign=0)
        value.add_css_class("live-metric-value")
        value.set_wrap(True)
        card.append(value)
        detail = Gtk.Label(label="Open Live Monitor to begin sampling.", xalign=0)
        detail.add_css_class("section-detail")
        detail.set_wrap(True)
        card.append(detail)
        progress = Gtk.ProgressBar()
        progress.set_fraction(0)
        progress.set_show_text(False)
        card.append(progress)
        self.live_metric_widgets[key] = (value, detail, progress)
        return card

    def _live_monitor_page(self) -> Gtk.Widget:
        overview_scroll, overview = self._content_page()
        overview.append(self._info_panel(
            "Built inside SentryPulse",
            "Live Monitor reads standard Linux procfs, sysfs and systemd data. It does not embed another monitor, transmit telemetry, or grant arbitrary process authority to AI.",
            "utilities-system-monitor-symbolic",
        ))
        metrics = Gtk.Grid(column_spacing=14, row_spacing=14)
        metrics.set_column_homogeneous(True)
        cards = [
            ("cpu", "CPU", "speedometer-symbolic"),
            ("memory", "Memory", "memory-symbolic"),
            ("disk", "Root storage", "drive-harddisk-symbolic"),
            ("network", "Network", "network-transmit-receive-symbolic"),
            ("temperature", "Temperature", "temperature-symbolic"),
            ("gpu", "GPU", "video-display-symbolic"),
            ("uptime", "Uptime", "appointment-soon-symbolic"),
        ]
        for index, spec in enumerate(cards):
            metrics.attach(self._live_metric_card(*spec), index % 3, index // 3, 1, 1)
        overview.append(metrics)
        overview_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        refresh = Gtk.Button(label="Refresh now", icon_name="view-refresh-symbolic")
        refresh.connect("clicked", lambda _button: self._refresh_live_monitor(force=True))
        overview_actions.append(refresh)
        ask = Gtk.Button(label="Ask AI about current activity", icon_name="system-search-symbolic")
        ask.connect("clicked", lambda _button: self._ask_ai_about_live_monitor())
        overview_actions.append(ask)
        overview.append(overview_actions)

        cpu_scroll, cpu_page = self._content_page()
        self.live_load_label = Gtk.Label(label="Load average: waiting", xalign=0)
        self.live_load_label.add_css_class("live-summary")
        cpu_page.append(self.live_load_label)
        self.live_core_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.live_core_box.add_css_class("live-list-panel")
        cpu_page.append(self.live_core_box)

        io_scroll, io_page = self._content_page()
        self.live_io_label = Gtk.Label(label="Disk and network rates will appear after two samples.", xalign=0)
        self.live_io_label.set_wrap(True)
        self.live_io_label.add_css_class("live-summary")
        io_page.append(self.live_io_label)
        io_page.append(self._info_panel(
            "Rate calculations",
            "Live Monitor compares consecutive kernel counters. The first sample establishes a baseline, and later samples show per-second disk and network activity.",
            "dialog-information-symbolic",
        ))

        processes_scroll, processes_page = self._content_page()
        processes_page.append(self._info_panel(
            "Identity-checked process control",
            "Process actions are created only from the current procfs sample. Before a signal is sent, SentryPulse rechecks the process start time so a recycled PID cannot target a different program. Every End or Force Stop request enters the supervised approval and audit flow.",
            "security-high-symbolic",
        ))
        process_tools = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=9)
        self.live_process_filter_entry = Gtk.SearchEntry()
        self.live_process_filter_entry.set_placeholder_text("Filter by process, user, PID or command")
        self.live_process_filter_entry.set_hexpand(True)
        self.live_process_filter_entry.connect("search-changed", self._on_process_filter_changed)
        process_tools.append(self.live_process_filter_entry)
        process_refresh = Gtk.Button(label="Refresh", icon_name="view-refresh-symbolic")
        process_refresh.connect("clicked", lambda _button: self._refresh_live_monitor(force=True))
        process_tools.append(process_refresh)
        processes_page.append(process_tools)
        process_header = Gtk.Grid(column_spacing=10)
        for column, (label, width) in enumerate((("PID", 64), ("Process", 205), ("User", 105), ("CPU", 70), ("Memory", 95), ("Threads", 64), ("Controls", 150))):
            item = Gtk.Label(label=label, xalign=0)
            item.add_css_class("live-column-heading")
            item.set_size_request(width, -1)
            item.set_hexpand(column == 1)
            process_header.attach(item, column, 0, 1, 1)
        processes_page.append(process_header)
        self.live_process_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.live_process_box.add_css_class("live-process-list")
        processes_page.append(self.live_process_box)

        history_scroll, history_page = self._content_page()
        history_page.append(self._info_panel(
            "Current-session history",
            "Graphs retain up to 30 minutes of two-second samples while SentryPulse is open. They are local, bounded, and cleared when the application closes unless you export them.",
            "office-chart-line-symbolic",
        ))
        history_tools = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=9)
        history_label = Gtk.Label(label="Visible range", xalign=0)
        history_tools.append(history_label)
        self.live_history_range = Gtk.DropDown.new_from_strings(["5 minutes", "15 minutes", "30 minutes"])
        selected_range = {300: 0, 900: 1, 1800: 2}.get(self.history_range_seconds, 1)
        self.live_history_range.set_selected(selected_range)
        self.live_history_range.connect("notify::selected", self._on_history_range_changed)
        history_tools.append(self.live_history_range)
        history_tools.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        export_history = Gtk.Button(label="Export session history", icon_name="document-save-symbolic")
        export_history.connect("clicked", lambda _button: self._export_live_history())
        history_tools.append(export_history)
        clear_history = Gtk.Button(label="Clear history", icon_name="edit-clear-all-symbolic")
        clear_history.connect("clicked", lambda _button: self._confirm_clear_live_history())
        history_tools.append(clear_history)
        history_page.append(history_tools)
        self.live_alert_summary = Gtk.Label(label="No sustained monitor alerts are active.", xalign=0)
        self.live_alert_summary.add_css_class("live-summary")
        self.live_alert_summary.set_wrap(True)
        history_page.append(self.live_alert_summary)

        history_grid = Gtk.Grid(column_spacing=14, row_spacing=14)
        history_grid.set_column_homogeneous(True)
        history_specs = [
            ("cpu_percent", "CPU usage", "%", 100.0),
            ("memory_percent", "Memory usage", "%", 100.0),
            ("temperature_c", "System temperature", " °C", 110.0),
            ("gpu_percent", "GPU usage", "%", 100.0),
            ("gpu_temperature_c", "GPU temperature", " °C", 110.0),
            ("disk_rate", "Disk activity", " MiB/s", None),
            ("network_rate", "Network activity", " MiB/s", None),
        ]
        for index, (key, title, unit, fixed_max) in enumerate(history_specs):
            chart = HistoryChart(title, unit=unit, fixed_max=fixed_max)
            self.live_history_widgets[key] = chart
            history_grid.attach(chart, index % 2, index // 2, 1, 1)
        history_page.append(history_grid)
        history_page.append(self._section_title(
            "Process peaks",
            "Current-session summaries are keyed by PID and process start time, so PID reuse does not merge unrelated programs.",
        ))
        self.live_process_history_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        self.live_process_history_box.add_css_class("live-process-list")
        history_page.append(self.live_process_history_box)

        services_scroll, services_page = self._content_page()
        services_page.append(self._info_panel(
            "Supervised systemd controls",
            "SentryPulse reads system and user services, keeps running state separate from boot enablement, and routes every Start, Stop, Restart, Enable or Disable request through exact-command review and explicit approval.",
            "emblem-system-symbolic",
        ))
        service_tools = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=9)
        self.live_service_filter_entry = Gtk.SearchEntry()
        self.live_service_filter_entry.set_placeholder_text("Filter services by name, description, state or scope")
        self.live_service_filter_entry.set_hexpand(True)
        self.live_service_filter_entry.connect("search-changed", self._on_service_filter_changed)
        service_tools.append(self.live_service_filter_entry)
        failed_only = Gtk.Button(label="Failed only", icon_name="dialog-warning-symbolic")
        failed_only.connect("clicked", lambda _button: self._set_service_filter("failed"))
        service_tools.append(failed_only)
        service_refresh = Gtk.Button(label="Refresh services", icon_name="view-refresh-symbolic")
        service_refresh.connect("clicked", lambda _button: self._refresh_services(force=True))
        service_tools.append(service_refresh)
        services_page.append(service_tools)
        self.live_service_summary = Gtk.Label(label="Open Services to collect systemd state.", xalign=0)
        self.live_service_summary.add_css_class("live-summary")
        self.live_service_summary.set_wrap(True)
        services_page.append(self.live_service_summary)
        service_header = Gtk.Grid(column_spacing=10)
        for column, (label, width) in enumerate((("Service", 235), ("Scope", 72), ("Running", 85), ("Startup", 105), ("Description", 265), ("Controls", 116))):
            item = Gtk.Label(label=label, xalign=0)
            item.add_css_class("live-column-heading")
            item.set_size_request(width, -1)
            item.set_hexpand(column == 4)
            service_header.attach(item, column, 0, 1, 1)
        services_page.append(service_header)
        self.live_service_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.live_service_box.add_css_class("live-process-list")
        services_page.append(self.live_service_box)

        page = self._major_page(
            "Live Monitor",
            "A private, built-in view of current CPU, memory, storage, network, thermal, process and service activity.",
            [
                ("overview", "Overview", overview_scroll),
                ("cpu", "CPU & memory", cpu_scroll),
                ("io", "Storage & network", io_scroll),
                ("history", "History & alerts", history_scroll),
                ("processes", "Processes", processes_scroll),
                ("services", "Services", services_scroll),
            ],
        )
        self.live_substack.connect("notify::visible-child-name", self._on_live_subpage_changed)
        return page

    def _on_page_changed(self, _stack: Gtk.Stack, _param: object) -> None:
        if self.stack.get_visible_child_name() == "monitor":
            self._refresh_live_monitor(force=True)
            if hasattr(self, "live_substack") and self.live_substack.get_visible_child_name() == "services":
                self._refresh_services(force=True)

    def _on_live_subpage_changed(self, _stack: Gtk.Stack, _param: object) -> None:
        if self.stack.get_visible_child_name() != "monitor":
            return
        if self.live_substack.get_visible_child_name() == "services":
            self._refresh_services(force=True)
        else:
            self._refresh_live_monitor(force=True)

    def _live_monitor_tick(self) -> bool:
        visible = hasattr(self, "stack") and self.stack.get_visible_child_name() == "monitor"
        if visible:
            self.live_background_tick = 0
            self._refresh_live_monitor()
        elif bool(self.settings.get("monitor_alerts_enabled", True)):
            # Keep threshold monitoring useful outside the Live Monitor page without
            # running vendor GPU and procfs collection every two seconds all day.
            self.live_background_tick = (self.live_background_tick + 1) % 5
            if self.live_background_tick == 0:
                self._refresh_live_monitor(force=True)
        return True

    def _service_monitor_tick(self) -> bool:
        if (
            hasattr(self, "stack")
            and self.stack.get_visible_child_name() == "monitor"
            and hasattr(self, "live_substack")
            and self.live_substack.get_visible_child_name() == "services"
        ):
            self._refresh_services()
        return True

    def _refresh_live_monitor(self, force: bool = False) -> None:
        if self.live_monitor_running:
            return
        if not force and (not hasattr(self, "stack") or self.stack.get_visible_child_name() != "monitor"):
            return
        self.live_monitor_running = True
        future = self.executor.submit(self.live_collector.sample)
        future.add_done_callback(lambda done: GLib.idle_add(self._live_monitor_finished, done))

    def _live_monitor_finished(self, future: Future) -> bool:
        self.live_monitor_running = False
        try:
            snapshot: LiveSnapshot = future.result()
        except Exception as exc:
            self._add_notification("warning", "Live Monitor sample failed", str(exc), route="monitor")
            return False
        self.live_snapshot = snapshot
        self.metric_history.add(snapshot)
        self.process_history.update(snapshot.processes, snapshot.sampled_at)
        if bool(self.settings.get("monitor_alerts_enabled", True)):
            events = self.threshold_monitor.evaluate(snapshot, self._monitor_thresholds())
            self._handle_threshold_events(events)
        self._update_live_monitor(snapshot)
        self._update_live_history_views()
        return False

    @staticmethod
    def _set_live_metric(widget: tuple[Gtk.Label, Gtk.Label, Gtk.ProgressBar], value: str, detail: str, fraction: float) -> None:
        value_label, detail_label, progress = widget
        value_label.set_label(value)
        detail_label.set_label(detail)
        progress.set_fraction(max(0.0, min(1.0, fraction)))

    def _update_live_monitor(self, snapshot: LiveSnapshot) -> None:
        memory_fraction = snapshot.memory_used / snapshot.memory_total if snapshot.memory_total else 0.0
        disk_fraction = snapshot.root_used / snapshot.root_total if snapshot.root_total else 0.0
        swap_detail = (
            f"Swap {format_bytes(snapshot.swap_used)} of {format_bytes(snapshot.swap_total)}"
            if snapshot.swap_total else "No swap is currently reported"
        )
        self._set_live_metric(
            self.live_metric_widgets["cpu"],
            f"{snapshot.cpu_percent:.1f}%",
            f"Load {snapshot.load_average[0]:.2f} / {snapshot.load_average[1]:.2f} / {snapshot.load_average[2]:.2f}",
            snapshot.cpu_percent / 100.0,
        )
        self._set_live_metric(
            self.live_metric_widgets["memory"],
            f"{format_bytes(snapshot.memory_used)} of {format_bytes(snapshot.memory_total)}",
            swap_detail,
            memory_fraction,
        )
        self._set_live_metric(
            self.live_metric_widgets["disk"],
            f"{format_bytes(snapshot.root_free)} free",
            f"{format_bytes(snapshot.root_used)} used of {format_bytes(snapshot.root_total)}",
            disk_fraction,
        )
        network_rate = snapshot.network_rx_rate + snapshot.network_tx_rate
        self._set_live_metric(
            self.live_metric_widgets["network"],
            f"↓ {format_rate(snapshot.network_rx_rate)}  ↑ {format_rate(snapshot.network_tx_rate)}",
            f"Totals ↓ {format_bytes(snapshot.network_rx_total)}  ↑ {format_bytes(snapshot.network_tx_total)}",
            min(1.0, network_rate / (100 * 1024 * 1024)),
        )
        temp_text = f"{snapshot.temperature_c:.1f} °C" if snapshot.temperature_c is not None else "Unavailable"
        temp_fraction = snapshot.temperature_c / 100.0 if snapshot.temperature_c is not None else 0.0
        self._set_live_metric(
            self.live_metric_widgets["temperature"],
            temp_text,
            snapshot.temperature_label,
            temp_fraction,
        )
        if snapshot.gpu.available:
            gpu_value = (
                f"{snapshot.gpu.utilization_percent:.1f}%"
                if snapshot.gpu.utilization_percent is not None else "Detected"
            )
            gpu_details = [snapshot.gpu.name]
            if snapshot.gpu.memory_used is not None and snapshot.gpu.memory_total:
                gpu_details.append(f"VRAM {format_bytes(snapshot.gpu.memory_used)} of {format_bytes(snapshot.gpu.memory_total)}")
            if snapshot.gpu.temperature_c is not None:
                gpu_details.append(f"{snapshot.gpu.temperature_c:.1f} °C")
            if snapshot.gpu.power_watts is not None:
                gpu_details.append(f"{snapshot.gpu.power_watts:.1f} W")
            gpu_fraction = (snapshot.gpu.utilization_percent or 0.0) / 100.0
            self._set_live_metric(self.live_metric_widgets["gpu"], gpu_value, " • ".join(gpu_details), gpu_fraction)
        else:
            self._set_live_metric(
                self.live_metric_widgets["gpu"],
                "Unavailable",
                "No supported NVIDIA or sysfs GPU telemetry was detected.",
                0.0,
            )
        self._set_live_metric(
            self.live_metric_widgets["uptime"],
            format_uptime(snapshot.uptime_seconds),
            f"{len(snapshot.processes)} busiest processes shown",
            0.0,
        )

        self.live_load_label.set_label(
            f"CPU {snapshot.cpu_percent:.1f}% • Memory {memory_fraction * 100:.1f}% • "
            f"Load average {snapshot.load_average[0]:.2f}, {snapshot.load_average[1]:.2f}, {snapshot.load_average[2]:.2f}"
        )
        while child := self.live_core_box.get_first_child():
            self.live_core_box.remove(child)
        for index, percent in enumerate(snapshot.per_core_percent):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            label = Gtk.Label(label=f"CPU {index}", xalign=0)
            label.set_size_request(70, -1)
            row.append(label)
            bar = Gtk.ProgressBar()
            bar.set_hexpand(True)
            bar.set_fraction(max(0.0, min(1.0, percent / 100.0)))
            bar.set_show_text(True)
            bar.set_text(f"{percent:.1f}%")
            row.append(bar)
            self.live_core_box.append(row)

        self.live_io_label.set_label(
            f"Disk read {format_rate(snapshot.disk_read_rate)} • Disk write {format_rate(snapshot.disk_write_rate)}\n"
            f"Network receive {format_rate(snapshot.network_rx_rate)} • Network send {format_rate(snapshot.network_tx_rate)}"
        )
        self._render_processes(snapshot.processes)

    def _on_process_filter_changed(self, entry: Gtk.SearchEntry) -> None:
        if self.live_snapshot:
            self._render_processes(self.live_snapshot.processes)

    def _render_processes(self, processes: list[ProcessSample]) -> None:
        while child := self.live_process_box.get_first_child():
            self.live_process_box.remove(child)
        query = self.live_process_filter_entry.get_text().strip().lower() if hasattr(self, "live_process_filter_entry") else ""
        shown = 0
        for process in processes:
            haystack = f"{process.pid} {process.name} {process.user} {process.command} {process.executable}".lower()
            if query and query not in haystack:
                continue
            shown += 1
            row = Gtk.Grid(column_spacing=10)
            row.add_css_class("live-process-row")
            values = (
                (str(process.pid), 64),
                (process.name, 205),
                (process.user, 105),
                (f"{process.cpu_percent:.1f}%", 70),
                (format_bytes(process.memory_bytes), 95),
                (str(process.threads), 64),
            )
            for column, (value, width) in enumerate(values):
                label = Gtk.Label(label=value, xalign=0)
                label.set_ellipsize(Pango.EllipsizeMode.END)
                label.set_size_request(width, -1)
                label.set_hexpand(column == 1)
                if column == 1:
                    label.set_tooltip_text(process.command or process.executable or process.name)
                row.attach(label, column, 0, 1, 1)

            controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
            details = Gtk.Button(icon_name="dialog-information-symbolic")
            details.set_tooltip_text("Inspect process identity and command")
            details.connect("clicked", lambda _button, item=process: self._show_process_details(item))
            controls.append(details)
            ask = Gtk.Button(icon_name="system-search-symbolic")
            ask.set_tooltip_text("Ask local AI about this process")
            ask.connect("clicked", lambda _button, item=process: self._ask_ai_about_process(item))
            controls.append(ask)
            end_button = Gtk.Button(icon_name="process-stop-symbolic")
            end_button.set_tooltip_text(process.protected_reason or "Request a normal identity-checked shutdown")
            end_button.set_sensitive(not bool(process.protected_reason))
            end_button.connect("clicked", lambda _button, item=process: self._request_process_action(item, "TERM"))
            controls.append(end_button)
            force = Gtk.Button(icon_name="window-close-symbolic")
            force.add_css_class("destructive-action")
            force.set_tooltip_text(process.protected_reason or "Force stop after a separate high-risk approval")
            force.set_sensitive(not bool(process.protected_reason))
            force.connect("clicked", lambda _button, item=process: self._request_process_action(item, "KILL"))
            controls.append(force)
            controls.set_size_request(150, -1)
            row.attach(controls, 6, 0, 1, 1)
            self.live_process_box.append(row)
        if shown == 0:
            empty = Gtk.Label(label="No sampled process matches this filter.", xalign=0)
            empty.add_css_class("empty-plan")
            self.live_process_box.append(empty)

    def _show_process_details(self, process: ProcessSample) -> None:
        body = (
            f"Process: {process.name}\n"
            f"PID: {process.pid}\n"
            f"User: {process.user} (UID {process.uid})\n"
            f"CPU sample: {process.cpu_percent:.1f}%\n"
            f"Resident memory: {format_bytes(process.memory_bytes)}\n"
            f"Threads: {process.threads}\n"
            f"Identity start ticks: {process.start_ticks}\n"
            f"Executable: {process.executable or 'unavailable'}\n"
            f"Command: {process.command or 'unavailable'}\n"
            f"Protection: {process.protected_reason or 'No special SentryPulse protection; approval is still required.'}"
        )
        history = self.process_history.summary_for(process)
        if history:
            body += (
                f"\n\nCURRENT-SESSION HISTORY\n"
                f"Samples: {history.samples}\n"
                f"Average CPU: {history.average_cpu:.1f}%\n"
                f"Peak CPU: {history.peak_cpu:.1f}%\n"
                f"Peak resident memory: {format_bytes(history.peak_memory)}"
            )
        self._show_text_window(f"Process {process.pid}: {process.name}", body)

    def _ask_ai_about_process(self, process: ProcessSample) -> None:
        self.ai_focus_context = {
            "type": "process",
            "pid": process.pid,
            "name": process.name,
            "user": process.user,
            "cpu_percent": round(process.cpu_percent, 1),
            "memory_bytes": process.memory_bytes,
            "threads": process.threads,
            "command": process.command[:500],
            "executable": process.executable,
        }
        self.ai_force_live_context = True
        self.assistant_entry.set_text(
            f"Explain what can be concluded safely about the selected process {process.name} (PID {process.pid}) from the current sample. "
            "Tell me whether it appears unusually busy and what I should verify before ending it."
        )
        self._open_route("assistant")
        self._ask_assistant()

    def _request_process_action(self, process: ProcessSample, signal_name: str) -> None:
        if process.protected_reason:
            self._add_notification("warning", "Process control blocked", process.protected_reason, route="monitor", banner=True)
            return
        spec = process_action_spec(process, signal_name)
        reason = (
            f"Selected from Live Monitor: {process.name} (PID {process.pid}) was sampled at "
            f"{process.cpu_percent:.1f}% CPU and {format_bytes(process.memory_bytes)} resident memory."
        )
        self._queue_runtime_action(spec, reason)

    def _queue_runtime_action(self, spec: ActionSpec, reason: str) -> None:
        """Prepare a manual Live Monitor action inside the supervised action boundary."""
        self.actions[spec.id] = spec
        proposal = self.ai_engine.proposal_for_action(spec, reason)
        self.ai_plan = [proposal]
        self.ai_audit.record(
            "runtime_action_prepared",
            f"Prepared a runtime-collected registered action: {spec.label}.",
            action_id=spec.id,
            severity="warning" if proposal.risk == "high" else "informational",
            metadata={"proposal_id": proposal.proposal_id, "risk": proposal.risk, "source": "live_monitor"},
        )
        self._render_ai_plan()
        self._refresh_ai_audit()
        self._approve_runtime_action(proposal)

    def _approve_runtime_action(self, proposal: ProposedAction) -> None:
        spec = self.actions.get(proposal.action_id)
        if not spec:
            self._add_notification("critical", "Control action rejected", "The registered runtime action no longer exists.", route="monitor")
            return
        if not proposal.available:
            self.ai_audit.record(
                "runtime_action_blocked",
                proposal.command_preview,
                severity="warning",
                action_id=proposal.action_id,
                metadata={"proposal_id": proposal.proposal_id},
            )
            self._refresh_ai_audit()
            self._add_notification("warning", f"{proposal.label} unavailable", proposal.command_preview, route="monitor", banner=True)
            return
        body = (
            f"Requested directly from Live Monitor.\n\nReason: {proposal.reason}\n\n"
            f"Risk: {RISK_LABELS.get(proposal.risk, proposal.risk.title())}\n"
            f"Affected: {proposal.affected_area}\n"
            f"Authorization: {'Required' if proposal.privileged else 'Not normally required'}\n\n"
            f"Exact command:\n{proposal.command_preview}\n\n"
            f"Rollback guidance: {proposal.rollback_hint}"
        )
        dialog = Adw.MessageDialog.new(self, f"Approve supervised action: {proposal.label}?", body)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("approve", "Approve & run")
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance(
            "approve",
            Adw.ResponseAppearance.DESTRUCTIVE if proposal.risk == "high" else Adw.ResponseAppearance.SUGGESTED,
        )
        dialog.connect("response", lambda _dialog, response, item=proposal: self._runtime_approval_response(item, response))
        dialog.present()

    def _runtime_approval_response(self, proposal: ProposedAction, response: str) -> None:
        if response != "approve":
            self.ai_audit.record(
                "runtime_action_rejected",
                f"Rejected Live Monitor action: {proposal.label}.",
                action_id=proposal.action_id,
                metadata={"proposal_id": proposal.proposal_id, "risk": proposal.risk},
            )
            self._refresh_ai_audit()
            return
        spec = self.actions.get(proposal.action_id)
        if not spec:
            return
        available, detail = self.ai_policy.command_preview(spec)
        if not available:
            self.ai_audit.record(
                "runtime_action_blocked",
                detail,
                severity="warning",
                action_id=proposal.action_id,
                metadata={"proposal_id": proposal.proposal_id},
            )
            self._add_notification("warning", "Control action blocked", detail, route="monitor", banner=True)
            self._refresh_ai_audit()
            return
        self.ai_audit.record(
            "runtime_action_approved",
            f"Approved Live Monitor action: {proposal.label}.",
            severity="warning" if proposal.risk == "high" else "informational",
            action_id=proposal.action_id,
            metadata={"proposal_id": proposal.proposal_id, "risk": proposal.risk},
        )
        self._refresh_ai_audit()
        self._execute_action(spec, ai_proposal=proposal)

    def _refresh_services(self, force: bool = False) -> None:
        if self.service_monitor_running:
            return
        if not force and (
            not hasattr(self, "stack")
            or self.stack.get_visible_child_name() != "monitor"
            or not hasattr(self, "live_substack")
            or self.live_substack.get_visible_child_name() != "services"
        ):
            return
        self.service_monitor_running = True
        if hasattr(self, "live_service_summary"):
            self.live_service_summary.set_label("Collecting system and user service state…")
        future = self.executor.submit(self.service_collector.sample)
        future.add_done_callback(lambda done: GLib.idle_add(self._services_finished, done))

    def _services_finished(self, future: Future) -> bool:
        self.service_monitor_running = False
        try:
            self.service_samples = future.result()
        except Exception as exc:
            self._add_notification("warning", "Service sample failed", str(exc), route="monitor")
            return False
        self._render_services()
        return False

    def _on_service_filter_changed(self, entry: Gtk.SearchEntry) -> None:
        self.service_filter_text = entry.get_text().strip().lower()
        self._render_services()

    def _set_service_filter(self, value: str) -> None:
        self.live_service_filter_entry.set_text(value)
        self.service_filter_text = value.lower()
        self._render_services()

    def _render_services(self) -> None:
        if not hasattr(self, "live_service_box"):
            return
        while child := self.live_service_box.get_first_child():
            self.live_service_box.remove(child)
        query = self.service_filter_text
        visible: list[ServiceSample] = []
        for service in self.service_samples:
            haystack = (
                f"{service.unit} {service.description} {service.scope} {service.active_state} "
                f"{service.sub_state} {service.unit_file_state}"
            ).lower()
            if query and query not in haystack:
                continue
            visible.append(service)

        failed = sum(item.active_state == "failed" for item in self.service_samples)
        active = sum(item.active_state == "active" for item in self.service_samples)
        enabled = sum(item.unit_file_state in {"enabled", "enabled-runtime"} for item in self.service_samples)
        self.live_service_summary.set_label(
            f"{len(self.service_samples)} services collected • {active} active • {failed} failed • {enabled} enabled at startup"
            + (f" • {len(visible)} match the filter" if query else "")
        )
        for service in visible:
            row = Gtk.Grid(column_spacing=10)
            row.add_css_class("live-process-row")
            state_text = service.display_state
            values = (
                (service.unit, 235),
                (service.scope.title(), 72),
                (state_text, 85),
                (service.startup_label, 105),
                (service.description or "No description supplied", 265),
            )
            for column, (value, width) in enumerate(values):
                label = Gtk.Label(label=value, xalign=0)
                label.set_ellipsize(Pango.EllipsizeMode.END)
                label.set_size_request(width, -1)
                label.set_hexpand(column == 4)
                if column == 0:
                    label.set_tooltip_text(service.unit)
                row.attach(label, column, 0, 1, 1)
            controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
            inspect = Gtk.Button(icon_name="dialog-information-symbolic")
            inspect.set_tooltip_text("Show service status and recent logs")
            inspect.connect("clicked", lambda _button, item=service: self._show_service_details(item))
            controls.append(inspect)
            ask = Gtk.Button(icon_name="system-search-symbolic")
            ask.set_tooltip_text("Ask local AI about this service")
            ask.connect("clicked", lambda _button, item=service: self._ask_ai_about_service(item))
            controls.append(ask)
            manage = Gtk.Button(icon_name="emblem-system-symbolic")
            manage.set_tooltip_text("Open supervised service controls")
            manage.connect("clicked", lambda _button, item=service: self._show_service_control(item))
            controls.append(manage)
            controls.set_size_request(116, -1)
            row.attach(controls, 5, 0, 1, 1)
            self.live_service_box.append(row)
        if not visible:
            empty = Gtk.Label(label="No collected service matches this filter.", xalign=0)
            empty.add_css_class("empty-plan")
            self.live_service_box.append(empty)

    def _show_service_details(self, service: ServiceSample) -> None:
        command = service_details_command(service)
        self._run_text_command(f"Service status: {service.unit}", command, timeout=30)

    def _show_service_logs(self, service: ServiceSample) -> None:
        self._run_text_command(f"Recent logs: {service.unit}", service_logs_command(service), timeout=30)

    def _ask_ai_about_service(self, service: ServiceSample) -> None:
        self.ai_focus_context = {
            "type": "systemd_service",
            "unit": service.unit,
            "scope": service.scope,
            "description": service.description,
            "load_state": service.load_state,
            "active_state": service.active_state,
            "sub_state": service.sub_state,
            "unit_file_state": service.unit_file_state,
        }
        self.ai_force_live_context = True
        self.assistant_entry.set_text(
            f"Explain the selected {service.scope} service {service.unit}. Its running state is {service.active_state}/{service.sub_state} "
            f"and its startup state is {service.unit_file_state}. Explain what those states mean and what I should inspect before changing it."
        )
        self._open_route("assistant")
        self._ask_assistant()

    def _show_service_control(self, service: ServiceSample) -> None:
        body = (
            f"Service: {service.unit}\nScope: {service.scope}\nDescription: {service.description or 'No description supplied'}\n"
            f"Running state: {service.active_state}/{service.sub_state}\nStartup state: {service.unit_file_state}\n\n"
            "Choosing an operation prepares an identity-checked registered action. The exact command, risk, affected area and rollback guidance remain visible before execution."
        )
        dialog = Adw.MessageDialog.new(self, f"Control {service.unit}", body)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("logs", "Recent logs")
        if service.active_state == "active":
            dialog.add_response("stop", "Stop")
            dialog.add_response("restart", "Restart")
            dialog.set_response_appearance("stop", Adw.ResponseAppearance.DESTRUCTIVE)
            dialog.set_response_appearance("restart", Adw.ResponseAppearance.SUGGESTED)
        else:
            dialog.add_response("start", "Start")
            dialog.set_response_appearance("start", Adw.ResponseAppearance.SUGGESTED)
        if service.unit_file_state in {"enabled", "enabled-runtime"}:
            dialog.add_response("disable", "Disable at boot")
            dialog.set_response_appearance("disable", Adw.ResponseAppearance.DESTRUCTIVE)
        elif service.unit_file_state not in {"static", "masked", "generated", "transient", "indirect", "alias"}:
            dialog.add_response("enable", "Enable at boot")
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _dialog, response, item=service: self._service_control_response(item, response))
        dialog.present()

    def _service_control_response(self, service: ServiceSample, response: str) -> None:
        if response == "logs":
            self._show_service_logs(service)
            return
        if response not in {"start", "stop", "restart", "enable", "disable"}:
            return
        try:
            spec = service_action_spec(service, response)
        except ValueError as exc:
            self._add_notification("warning", "Service action blocked", str(exc), route="monitor")
            return
        self._queue_runtime_action(
            spec,
            f"Selected from Live Monitor Services. {service.unit} is {service.active_state}/{service.sub_state} "
            f"and its startup state is {service.unit_file_state}.",
        )

    def _ask_ai_about_live_monitor(self) -> None:
        if not self.live_snapshot:
            self._add_notification("informational", "Live sample pending", "Wait for the first Live Monitor sample, then ask again.", route="monitor")
            return
        self.ai_focus_context = None
        self.ai_force_live_context = True
        self.assistant_entry.set_text(
            "Analyze the current Live Monitor snapshot and current-session history. Tell me whether CPU, memory, GPU, storage I/O, network activity, "
            "temperature, or the busiest sampled processes look unusual. Separate brief bursts from sustained problems and tell me what to verify next."
        )
        self._open_route("assistant")
        self._ask_assistant()

    def _monitor_thresholds(self) -> dict[str, float]:
        return {
            "cpu_percent": float(self.settings.get("monitor_cpu_threshold", 90)),
            "memory_percent": float(self.settings.get("monitor_memory_threshold", 90)),
            "temperature_c": float(self.settings.get("monitor_temperature_threshold", 85)),
            "gpu_percent": float(self.settings.get("monitor_gpu_threshold", 95)),
            "gpu_temperature_c": float(self.settings.get("monitor_gpu_temperature_threshold", 85)),
            "disk_free_percent": float(self.settings.get("monitor_disk_free_threshold", 10)),
        }

    def _handle_threshold_events(self, events: list[ThresholdEvent]) -> None:
        for event in events:
            if event.state == "triggered":
                self._add_notification(
                    "warning",
                    event.title,
                    event.message,
                    route="monitor",
                    native=True,
                    banner=True,
                )
            else:
                self._add_notification("healthy", event.title, event.message, route="monitor")
        if hasattr(self, "live_alert_summary"):
            active = self.threshold_monitor.active_keys
            self.live_alert_summary.set_label(
                "Active sustained alerts: " + ", ".join(active)
                if active
                else "No sustained monitor alerts are active."
            )

    def _on_history_range_changed(self, dropdown: Gtk.DropDown, _param: object) -> None:
        values = (300, 900, 1800)
        selected = min(dropdown.get_selected(), len(values) - 1)
        self.history_range_seconds = values[selected]
        self.settings.set("monitor_history_minutes", self.history_range_seconds // 60)
        self._update_live_history_views()

    def _update_live_history_views(self) -> None:
        if not self.live_history_widgets:
            return
        seconds = self.history_range_seconds
        minutes = max(1, seconds // 60)
        sample_count = len(self.metric_history.points(seconds))
        detail = f"Last {minutes} minutes • {sample_count} sample{'s' if sample_count != 1 else ''}"
        for key, chart in self.live_history_widgets.items():
            values = self.metric_history.series(key, seconds)
            if key in {"disk_rate", "network_rate"}:
                values = [value / (1024 * 1024) for value in values]
            chart.update_values(values, detail)
        self._render_process_history()

    def _render_process_history(self) -> None:
        if not hasattr(self, "live_process_history_box"):
            return
        while child := self.live_process_history_box.get_first_child():
            self.live_process_history_box.remove(child)
        summaries = self.process_history.summaries(limit=20)
        if not summaries:
            empty = Gtk.Label(label="Process history will appear after several Live Monitor samples.", xalign=0)
            empty.add_css_class("empty-plan")
            self.live_process_history_box.append(empty)
            return
        header = Gtk.Grid(column_spacing=10)
        for column, (label, width) in enumerate((("Process", 225), ("PID", 70), ("User", 105), ("Average CPU", 95), ("Peak CPU", 80), ("Peak memory", 105), ("Samples", 70))):
            item = Gtk.Label(label=label, xalign=0)
            item.add_css_class("live-column-heading")
            item.set_size_request(width, -1)
            item.set_hexpand(column == 0)
            header.attach(item, column, 0, 1, 1)
        self.live_process_history_box.append(header)
        for summary in summaries:
            row = Gtk.Grid(column_spacing=10)
            row.add_css_class("live-process-row")
            values = (
                (summary.name, 225),
                (str(summary.pid), 70),
                (summary.user, 105),
                (f"{summary.average_cpu:.1f}%", 95),
                (f"{summary.peak_cpu:.1f}%", 80),
                (format_bytes(summary.peak_memory), 105),
                (str(summary.samples), 70),
            )
            for column, (value, width) in enumerate(values):
                label = Gtk.Label(label=value, xalign=0)
                label.set_ellipsize(Pango.EllipsizeMode.END)
                label.set_size_request(width, -1)
                label.set_hexpand(column == 0)
                row.attach(label, column, 0, 1, 1)
            self.live_process_history_box.append(row)

    def _export_live_history(self) -> None:
        if len(self.metric_history) == 0:
            self._add_notification("informational", "History export unavailable", "Wait for Live Monitor to collect a few samples.", route="monitor")
            return
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        metric_path = REPORT_DIR / f"sentrypulse-live-history-{stamp}.csv"
        process_path = REPORT_DIR / f"sentrypulse-process-history-{stamp}.csv"
        try:
            atomic_write_text(metric_path, self.metric_history.to_csv(), mode=0o600)
            atomic_write_text(process_path, self.process_history.to_csv(), mode=0o600)
        except OSError as exc:
            self._add_notification("critical", "History export failed", str(exc), route="monitor", native=True)
            return
        self._add_notification(
            "healthy",
            "Session history exported",
            f"Saved {metric_path.name} and {process_path.name} in Documents.",
            route="monitor",
        )

    def _confirm_clear_live_history(self) -> None:
        dialog = Adw.MessageDialog.new(
            self,
            "Clear current-session history?",
            "This clears bounded metric and process history from memory. It does not remove exported reports or system logs.",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("clear", "Clear history")
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("clear", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect("response", lambda _dialog, response: self._clear_live_history() if response == "clear" else None)
        dialog.present()

    def _clear_live_history(self) -> None:
        self.metric_history.clear()
        self.process_history.clear()
        self.threshold_monitor.reset()
        self._update_live_history_views()
        if hasattr(self, "live_alert_summary"):
            self.live_alert_summary.set_label("No sustained monitor alerts are active.")
        self._add_notification("informational", "Live history cleared", "Current-session metric and process history was cleared.", route="monitor")

    # ---------- Recommendations ----------

    def _recommendations_page(self) -> Gtk.Widget:
        overview_scroll, overview = self._content_page()
        overview.append(self._info_panel(
            "Detect first. Recommend second.",
            "SentryPulse evaluates the system it finds, separates required maintenance from optional capabilities, and never installs software without review and approval.",
            "starred-symbolic",
        ))
        controls = self._custom_action_bar([
            ("Refresh recommendations", "view-refresh-symbolic", lambda: self.refresh_health(manual=True), "Collect fresh evidence before rebuilding the list."),
            ("Ask AI for priorities", "system-search-symbolic", self._ask_ai_for_improvements, "Open AI Control with a system-improvement question."),
            ("Show optional ideas", "view-more-symbolic", self._toggle_optional_recommendations, "Show or hide low-priority optional capabilities."),
        ])
        overview.append(controls)
        self.recommendation_summary = Gtk.Label(label="Run a health check to build evidence-based recommendations.", xalign=0)
        self.recommendation_summary.set_wrap(True)
        self.recommendation_summary.add_css_class("section-detail")
        overview.append(self.recommendation_summary)
        self.recommendation_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        overview.append(self.recommendation_box)
        return self._major_page(
            "Recommendations",
            "A machine-specific improvement advisor, not a universal shopping list.",
            [("improvements", "Improvements", overview_scroll)],
        )

    def _render_recommendations(self) -> None:
        if not hasattr(self, "recommendation_box"):
            return
        child = self.recommendation_box.get_first_child()
        while child is not None:
            next_child = child.get_next_sibling()
            self.recommendation_box.remove(child)
            child = next_child
        if not bool(self.settings.get("adaptive_recommendations", True)):
            self.recommendation_summary.set_label("Adaptive recommendations are disabled in Preferences.")
            return
        if self.current_snapshot is None:
            self.recommendation_summary.set_label("Run a health check to build evidence-based recommendations.")
            return
        ignored = self.settings.get("ignored_recommendations", [])
        recommendations = generate_recommendations(
            self.current_snapshot,
            include_optional=bool(self.settings.get("show_optional_recommendations", False)),
            ignored_keys=ignored if isinstance(ignored, list) else [],
        )
        if not recommendations:
            self.recommendation_summary.set_label("No evidence-supported improvements currently require attention.")
            self.recommendation_box.append(self._info_panel(
                "System is in good shape",
                "Optional capabilities remain hidden unless you choose Show optional ideas. SentryPulse will keep monitoring for meaningful changes.",
                "emblem-default-symbolic",
            ))
            return
        required = sum(1 for item in recommendations if not item.optional)
        optional = len(recommendations) - required
        self.recommendation_summary.set_label(
            f"{required} evidence-supported improvement{'s' if required != 1 else ''}"
            + (f" and {optional} optional idea{'s' if optional != 1 else ''}" if optional else "")
            + "."
        )
        for item in recommendations:
            self.recommendation_box.append(self._recommendation_card(item))

    def _recommendation_card(self, item: Recommendation) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("status-card")
        card.set_margin_top(2)
        card.set_margin_bottom(2)
        heading = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        title = Gtk.Label(label=item.title, xalign=0)
        title.add_css_class("section-title")
        title.set_hexpand(True)
        heading.append(title)
        priority = Gtk.Label(label=item.priority)
        priority.add_css_class("status-pill")
        priority.add_css_class("informational" if item.optional else "attention")
        heading.append(priority)
        card.append(heading)
        summary = Gtk.Label(label=item.summary, xalign=0)
        summary.set_wrap(True)
        summary.add_css_class("card-value")
        card.append(summary)
        reason = Gtk.Label(label=f"Why: {item.reason}", xalign=0)
        reason.set_wrap(True)
        reason.add_css_class("card-detail")
        card.append(reason)
        benefit = Gtk.Label(label=f"Benefit: {item.benefit}  •  Change risk: {item.risk}", xalign=0)
        benefit.set_wrap(True)
        benefit.add_css_class("section-detail")
        card.append(benefit)
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        if item.action_id and item.action_id in self.actions:
            review = Gtk.Button(label="Review action", icon_name="view-list-symbolic")
            review.connect("clicked", lambda _button, action=item.action_id: self._recommendation_action(action))
            actions.append(review)
        else:
            review = Gtk.Button(label="Open details", icon_name="go-next-symbolic")
            review.connect("clicked", lambda _button, route=item.route: self._open_route(route))
            actions.append(review)
        ask = Gtk.Button(label="Ask AI", icon_name="system-search-symbolic")
        ask.connect("clicked", lambda _button, rec=item: self._ask_ai_about_recommendation(rec))
        actions.append(ask)
        ignore = Gtk.Button(label="Ignore", icon_name="window-close-symbolic")
        ignore.connect("clicked", lambda _button, key=item.key: self._ignore_improvement(key))
        actions.append(ignore)
        card.append(actions)
        return card

    def _recommendation_action(self, action_id: str) -> None:
        if not bool(self.settings.get("ai_allow_install_recommendations", True)) and action_id.startswith("install."):
            self._add_notification("informational", "Install recommendations disabled", "Enable install recommendations in Preferences to review this provider.", route="recommendations")
            return
        self._perform_action(action_id)

    def _ignore_improvement(self, key: str) -> None:
        ignored = self.settings.get("ignored_recommendations", [])
        values = list(ignored) if isinstance(ignored, list) else []
        if key not in values:
            values.append(key)
            self.settings.set("ignored_recommendations", values)
        self._render_recommendations()

    def _reset_ignored_improvements(self) -> None:
        self.settings.set("ignored_recommendations", [])
        self._render_recommendations()
        self._add_notification("informational", "Recommendations restored", "Previously ignored system improvements may appear again when supported by evidence.", route="recommendations")

    def _toggle_optional_recommendations(self) -> None:
        value = not bool(self.settings.get("show_optional_recommendations", False))
        self.settings.set("show_optional_recommendations", value)
        self._render_recommendations()

    def _ask_ai_for_improvements(self) -> None:
        self._open_route("assistant")
        if hasattr(self, "ai_question"):
            self.ai_question.set_text("Based only on the current diagnostics and live evidence, what would most improve this system? Separate required maintenance from optional capabilities and explain why.")

    def _ask_ai_about_recommendation(self, item: Recommendation) -> None:
        self._open_route("assistant")
        if hasattr(self, "ai_question"):
            self.ai_question.set_text(f"Explain whether this recommendation is worthwhile for this machine: {item.title}. Evidence: {item.summary}. Reason: {item.reason}")

    # ---------- Devices ----------

    def _devices_page(self) -> Gtk.Widget:
        overview_scroll, overview = self._content_page()
        overview.append(self._card_grid([
            ("phone_integration", "Phone Integration", "phone-symbolic"),
            ("syncthing", "Syncthing", "folder-sync-symbolic"),
            ("firmware", "Firmware & BIOS", "computer-symbolic"),
            ("opensnitch", "OpenSnitch", "network-transmit-receive-symbolic"),
            ("smart", "Disk health", "drive-harddisk-symbolic"),
        ], columns=3))
        overview.append(self._section_title("Device actions"))
        overview.append(self._action_bar(["devices.phone-integration", "devices.syncthing", "firmware.refresh", "devices.opensnitch", "install.phone-integration"]))

        phone_scroll, phone = self._content_page()
        phone.append(self._card_grid([("phone_integration", "Phone Integration", "phone-symbolic")], columns=1))
        phone.append(self._info_panel(
            "Desktop-aware phone integration",
            "SentryPulse detects Zorin Connect, GSConnect, or KDE Connect and recommends the provider that matches the current desktop and distribution.",
            "phone-symbolic",
        ))
        phone.append(self._action_bar(["devices.phone-integration", "install.phone-integration"]))

        sync_scroll, sync = self._content_page()
        sync.append(self._card_grid([("syncthing", "Syncthing service", "folder-sync-symbolic")], columns=1))
        sync.append(self._info_panel(
            "Private device synchronization",
            "Syncthing synchronizes selected folders directly between approved devices. It does not replace an offline or versioned backup.",
            "folder-sync-symbolic",
        ))
        sync.append(self._action_bar(["devices.syncthing", "install.syncthing"]))

        firmware_scroll, firmware = self._content_page()
        firmware.append(self._card_grid([
            ("firmware", "Firmware & BIOS", "computer-symbolic"),
            ("smart", "SMART disk health", "drive-harddisk-symbolic"),
        ], columns=2))
        firmware.append(self._section_title("Firmware and storage hardware"))
        firmware.append(self._action_bar(["firmware.refresh", "firmware.review", "install.fwupd", "install.smart"]))

        network_scroll, network = self._content_page()
        network.append(self._card_grid([
            ("firewall", "Incoming firewall", "network-wired-symbolic"),
            ("opensnitch", "Outbound application control", "network-transmit-receive-symbolic"),
        ], columns=2))
        network.append(self._action_bar(["security.firewall", "devices.opensnitch", "install.opensnitch"]))

        return self._major_page(
            "Devices",
            "Phone integration, synchronization, firmware and network modules share one quieter corner of the cockpit.",
            [
                ("overview", "Overview", overview_scroll),
                ("phone", "Phone", phone_scroll),
                ("sync", "Synchronization", sync_scroll),
                ("firmware", "Firmware & storage", firmware_scroll),
                ("network", "Network", network_scroll),
            ],
        )

    # ---------- Maintenance ----------

    def _maintenance_page(self) -> Gtk.Widget:
        overview_scroll, overview = self._content_page()
        overview.append(self._card_grid([
            ("updates", "APT updates", "software-update-available-symbolic"),
            ("flatpak_updates", "Flatpak updates", "package-x-generic-symbolic"),
            ("services", "Failed services", "system-run-symbolic"),
            ("storage", "Storage", "drive-harddisk-symbolic"),
            ("smart", "Disk health", "drive-harddisk-symbolic"),
            ("downloads_scan", "Malware scan timer", "alarm-symbolic"),
        ], columns=3))
        overview.append(self._section_title("Maintenance actions"))
        overview.append(self._action_bar(["maintenance.updater", "maintenance.flatpak-update", "maintenance.logs", "maintenance.cleanup"]))

        updates_scroll, updates = self._content_page()
        updates.append(self._card_grid([
            ("updates", "Operating-system updates", "software-update-available-symbolic"),
            ("flatpak_updates", "Flatpak updates", "package-x-generic-symbolic"),
            ("firmware", "Firmware updates", "computer-symbolic"),
        ], columns=3))
        updates.append(self._action_bar(["maintenance.updater", "maintenance.flatpak-update", "firmware.refresh"]))

        services_scroll, services = self._content_page()
        services.append(self._card_grid([
            ("services", "Failed services", "system-run-symbolic"),
            ("downloads_scan", "Downloads timer", "alarm-symbolic"),
            ("backup_verify", "Verification timer", "appointment-soon-symbolic"),
        ], columns=3))
        services.append(self._custom_action_bar([
            ("Show failed services", "system-run-symbolic", self._show_failed_services, "Display failed system and user units."),
            ("Show system timers", "appointment-soon-symbolic", self._show_system_timers, "Display scheduled system tasks."),
            ("Show user timers", "appointment-soon-symbolic", self._show_user_timers, "Display scheduled user tasks."),
        ]))

        logs_scroll, logs = self._content_page()
        logs.append(self._info_panel(
            "Reports are private by default",
            "Exports are written with user-only permissions. Diagnostic bundles include system status and logs, so review them before sharing.",
            "text-x-generic-symbolic",
        ))
        logs.append(self._custom_action_bar([
            ("View recent errors", "dialog-error-symbolic", self._show_recent_errors, "Display recent priority-3 boot errors."),
            ("View health report", "text-x-generic-symbolic", self._show_health_report, "Show the complete health report."),
            ("Export report", "document-save-symbolic", self._export_report, "Write text and JSON reports to Documents."),
            ("Create diagnostic bundle", "package-x-generic-symbolic", self._export_bundle, "Create a ZIP containing health data and useful logs."),
            ("Open report folder", "folder-open-symbolic", self._open_report_folder, "Open the report destination."),
        ]))

        return self._major_page(
            "Maintenance",
            "Updates, services, scheduled work, logs and reports without forcing you to memorize command names.",
            [
                ("overview", "Overview", overview_scroll),
                ("updates", "Updates", updates_scroll),
                ("services", "Services & jobs", services_scroll),
                ("logs", "Logs & reports", logs_scroll),
            ],
        )

    # ---------- AI Control ----------

    def _assistant_page(self) -> Gtk.Widget:
        control_scroll, control = self._content_page()
        control.append(self._card_grid([("local_ai", "Local AI engine", "system-search-symbolic")], columns=1))

        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        panel.add_css_class("assistant-panel")
        intro = Gtk.Label(
            label=(
                "Ask about the current diagnostic snapshot or prepare a supervised action plan. "
                "AI Control can only propose actions already registered inside SentryPulse; it never receives a free-form shell."
            ),
            xalign=0,
        )
        intro.set_wrap(True)
        intro.add_css_class("assistant-copy")
        panel.append(intro)

        permission_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        permission_row.add_css_class("ai-control-row")
        permission_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        permission_text.set_hexpand(True)
        permission_title = Gtk.Label(label="Agent permission", xalign=0)
        permission_title.add_css_class("card-title")
        permission_text.append(permission_title)
        self.ai_permission_detail = Gtk.Label(xalign=0)
        self.ai_permission_detail.set_wrap(True)
        self.ai_permission_detail.add_css_class("section-detail")
        permission_text.append(self.ai_permission_detail)
        permission_row.append(permission_text)

        current_permission = self.ai_policy.normalize_permission(
            str(self.settings.get("ai_permission_level", "recommend"))
        )
        self.ai_permission_button = Gtk.MenuButton(label=PERMISSION_LABELS[current_permission])
        self.ai_permission_button.set_size_request(190, -1)
        self.ai_permission_button.set_tooltip_text("Choose how much authority AI Control has.")

        permission_popover = Gtk.Popover()
        permission_menu = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        permission_menu.set_margin_top(8)
        permission_menu.set_margin_bottom(8)
        permission_menu.set_margin_start(8)
        permission_menu.set_margin_end(8)
        for permission_value in PERMISSION_LEVELS:
            option = Gtk.Button(label=PERMISSION_LABELS[permission_value])
            option.add_css_class("flat")
            option.set_halign(Gtk.Align.FILL)
            option.connect(
                "clicked",
                lambda _button, value=permission_value: self._set_ai_permission(value),
            )
            permission_menu.append(option)
        permission_popover.set_child(permission_menu)
        self.ai_permission_button.set_popover(permission_popover)
        permission_row.append(self.ai_permission_button)

        kill_button = Gtk.Button(label="Kill Agent", icon_name="process-stop-symbolic")
        kill_button.add_css_class("destructive-action")
        kill_button.set_tooltip_text("Immediately lock AI Control and reject future AI approvals.")
        kill_button.connect("clicked", lambda _button: self._kill_agent())
        permission_row.append(kill_button)
        panel.append(permission_row)

        question_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.assistant_entry = Gtk.Entry()
        self.assistant_entry.set_hexpand(True)
        self.assistant_entry.set_placeholder_text("Check my system and prepare the safest next steps")
        self.assistant_entry.connect("activate", lambda _entry: self._ask_assistant())
        question_row.append(self.assistant_entry)
        self.ai_ask_button = Gtk.Button(label="Ask", icon_name="system-search-symbolic")
        self.ai_ask_button.add_css_class("suggested-action")
        self.ai_ask_button.connect("clicked", lambda _button: self._ask_assistant())
        question_row.append(self.ai_ask_button)
        self.ai_build_plan_button = Gtk.Button(label="Build action plan", icon_name="view-list-symbolic")
        self.ai_build_plan_button.connect("clicked", lambda _button: self._build_ai_plan())
        question_row.append(self.ai_build_plan_button)
        panel.append(question_row)

        quick = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.ai_explain_button = Gtk.Button(label="Explain current health")
        self.ai_explain_button.connect(
            "clicked",
            lambda _button: self._set_assistant_response(
                rule_based_explanation(self.current_snapshot)
                if self.current_snapshot
                else "The health check is still running."
            ),
        )
        quick.append(self.ai_explain_button)
        self.ai_repair_button = Gtk.Button(label="Advisory repair order")
        self.ai_repair_button.connect(
            "clicked",
            lambda _button: self._set_assistant_response(
                repair_plan(self.current_snapshot)
                if self.current_snapshot
                else "The health check is still running."
            ),
        )
        quick.append(self.ai_repair_button)
        panel.append(quick)

        self.assistant_status = Gtk.Label(label="AI Control is initializing.", xalign=0)
        self.assistant_status.set_wrap(True)
        self.assistant_status.add_css_class("section-detail")
        panel.append(self.assistant_status)
        self.assistant_response = Gtk.TextView()
        self.assistant_response.set_editable(False)
        self.assistant_response.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.assistant_response.set_vexpand(True)
        self.assistant_response.add_css_class("assistant-response")
        response_scroll = Gtk.ScrolledWindow()
        response_scroll.set_min_content_height(240)
        response_scroll.set_child(self.assistant_response)
        panel.append(response_scroll)
        recommendation_heading = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        recommendation_title = Gtk.Label(label="Suggested controls", xalign=0)
        recommendation_title.add_css_class("section-title")
        recommendation_title.set_hexpand(True)
        recommendation_heading.append(recommendation_title)
        build_recommended = Gtk.Button(label="Build full plan", icon_name="view-list-symbolic")
        build_recommended.connect("clicked", lambda _button: self._build_contextual_ai_plan())
        recommendation_heading.append(build_recommended)
        panel.append(recommendation_heading)
        self.ai_recommendation_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        empty_recommendation = Gtk.Label(label="Ask a question to reveal matching registered controls.", xalign=0)
        empty_recommendation.add_css_class("empty-plan")
        self.ai_recommendation_box.append(empty_recommendation)
        panel.append(self.ai_recommendation_box)
        control.append(panel)

        plan_scroll, plan_page = self._content_page()
        plan_page.append(
            self._info_panel(
                "One registered step at a time",
                "Every proposal shows its exact command, risk, affected area and rollback guidance. No proposal runs until you approve it in Approved Execution mode.",
                "security-high-symbolic",
            )
        )
        plan_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        rebuild = Gtk.Button(label="Rebuild from current health", icon_name="view-refresh-symbolic")
        rebuild.connect("clicked", lambda _button: self._build_ai_plan())
        plan_actions.append(rebuild)
        fresh = Gtk.Button(label="Run fresh health check", icon_name="view-refresh-symbolic")
        fresh.connect("clicked", lambda _button: self.refresh_health(manual=True))
        plan_actions.append(fresh)
        plan_page.append(plan_actions)
        self.ai_plan_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        plan_page.append(self.ai_plan_box)

        audit_scroll, audit_page = self._content_page()
        audit_page.append(
            self._info_panel(
                "Append-only local audit trail",
                "AI Control records permission changes, plans, approvals, rejections and execution results. It does not store the text of your questions.",
                "text-x-generic-symbolic",
            )
        )
        audit_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        refresh_audit = Gtk.Button(label="Refresh audit", icon_name="view-refresh-symbolic")
        refresh_audit.connect("clicked", lambda _button: self._refresh_ai_audit())
        audit_actions.append(refresh_audit)
        show_audit = Gtk.Button(label="Open audit window", icon_name="document-open-symbolic")
        show_audit.connect("clicked", lambda _button: self._show_text_window("SentryPulse Control Audit", self.ai_audit.render_text()))
        audit_actions.append(show_audit)
        audit_page.append(audit_actions)
        self.ai_audit_view = Gtk.TextView()
        self.ai_audit_view.set_editable(False)
        self.ai_audit_view.set_monospace(True)
        self.ai_audit_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.ai_audit_view.set_vexpand(True)
        self.ai_audit_view.add_css_class("assistant-response")
        audit_view_scroll = Gtk.ScrolledWindow()
        audit_view_scroll.set_min_content_height(360)
        audit_view_scroll.set_child(self.ai_audit_view)
        audit_page.append(audit_view_scroll)

        safety_scroll, safety_page = self._content_page()
        safety_page.append(
            self._info_panel(
                "No arbitrary terminal authority",
                "User text is never turned into a shell command. Plans use the fixed action catalog or identity-checked runtime actions created from current procfs and systemd records, all governed by deterministic policy rules.",
                "security-high-symbolic",
            )
        )
        safety_page.append(
            self._info_panel(
                "Privileged work remains visible",
                "Package installs and service changes still use the normal desktop authorization prompt. High-risk proposals receive an additional AI approval dialog first.",
                "dialog-warning-symbolic",
            )
        )
        safety_page.append(
            self._info_panel(
                "Kill means lock",
                "Kill Agent immediately blocks new AI approvals and clears the displayed plan. An operating-system task that already started may need to finish or be stopped through the normal system tools.",
                "process-stop-symbolic",
            )
        )

        self._update_ai_control_status()
        self._render_ai_plan()
        self._refresh_ai_audit()

        return self._major_page(
            "AI Control",
            "A supervised local operations layer that explains evidence, prepares registered actions and executes only what you explicitly approve.",
            [
                ("control", "Control", control_scroll),
                ("plan", "Action plan", plan_scroll),
                ("audit", "Audit", audit_scroll),
                ("safety", "Safety", safety_scroll),
            ],
        )

    # ---------- Health refresh and notifications ----------

    def refresh_health(self, manual: bool = False) -> bool:
        if self.health_running:
            if manual:
                self._add_notification("informational", "Health check already running", "SentryPulse is still collecting system status.")
            return False
        self.health_running = True
        self.header_status.set_label("Checking system")
        for name in STATUS_CLASSES:
            self.header_status.remove_css_class(name)
        self.header_status.add_css_class("unknown")
        self.footer_checked.set_label("Last full check: running")
        self._task_started("Health check")
        future = self.executor.submit(
            collect_health,
            check_backups=bool(self.settings.get("check_backups", True)),
            check_os_updates=bool(self.settings.get("check_os_updates", True)),
            check_flatpak_updates=bool(self.settings.get("check_flatpak_updates", True)),
            check_firmware_updates=bool(self.settings.get("check_firmware_updates", True)),
        )
        future.add_done_callback(lambda completed: GLib.idle_add(self._health_finished, completed, manual))
        return False

    def _health_finished(self, future: Future, manual: bool) -> bool:
        self.health_running = False
        self._task_ended()
        try:
            snapshot = future.result()
        except Exception as exc:
            self._add_notification("critical", "Health check failed", str(exc), native=True)
            self.header_status.set_label("Check failed")
            return False
        self.current_snapshot = snapshot
        current_health_data = snapshot_to_dict(snapshot)
        self.health_changes = compare_health_snapshots(self.previous_health_data, current_health_data)
        self.previous_health_data = current_health_data
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        atomic_write_text(STATE_DIR / "last-health.json", snapshot_to_json(snapshot) + "\n", mode=0o600)
        self._render_health_changes()
        for key, result in snapshot.results.items():
            for card in self.card_registry.get(key, []):
                card.update_result(result)

        for name in STATUS_CLASSES:
            self.header_status.remove_css_class(name)
        self.header_status.add_css_class(snapshot.overall_status.replace("_", "-"))
        status_text = {
            "healthy": "Healthy",
            "attention": "Attention",
            "warning": f"{len(snapshot.issues)} warning{'s' if len(snapshot.issues) != 1 else ''}",
            "critical": f"{len(snapshot.issues)} critical item{'s' if len(snapshot.issues) != 1 else ''}",
        }.get(snapshot.overall_status, snapshot.overall_status.title())
        self.header_status.set_label(status_text)
        self.score_label.set_label(str(snapshot.score))

        if snapshot.overall_status == "healthy":
            self.hero_title.set_label("Everything important looks healthy")
            self.hero_detail.set_label("Core protection, recovery, service, storage and thermal checks passed.")
        elif snapshot.overall_status == "critical":
            self.hero_title.set_label("SentryPulse found a critical issue")
            self.hero_detail.set_label(snapshot.issues[0] if snapshot.issues else "Open the affected module for details.")
        elif snapshot.overall_status == "warning":
            self.hero_title.set_label("A few items need attention")
            self.hero_detail.set_label(snapshot.issues[0] if snapshot.issues else "Review the status cards below.")
        else:
            self.hero_title.set_label("The system is usable, with a few notices")
            self.hero_detail.set_label(snapshot.notices[0] if snapshot.notices else "Optional modules or status details need review.")

        checked = snapshot.checked_at.replace("T", " ")[:19]
        self.footer_checked.set_label(f"Last full check: {checked}")
        backup = snapshot.results.get("backup")
        power = snapshot.results.get("power")
        self.footer_backup.set_label(f"Backup: {backup.value if backup else 'unknown'}")
        self.footer_warnings.set_label(f"Warnings: {len(snapshot.issues)}")
        self.footer_power.set_label(f"Power: {power.value if power else 'unknown'}")
        self._update_ai_control_status()

        signature = tuple(snapshot.issues)
        should_announce = manual or self.initial_check or (signature and signature != self.last_issue_signature)
        if should_announce:
            if snapshot.issues:
                severity = "critical" if snapshot.overall_status == "critical" else "warning"
                title = f"System check found {len(snapshot.issues)} item{'s' if len(snapshot.issues) != 1 else ''}"
                message = snapshot.issues[0] + ("" if len(snapshot.issues) == 1 else f" • {len(snapshot.issues) - 1} more")
                route = self._route_for_first_issue(snapshot)
                self._add_notification(severity, title, message, route=route, native=snapshot.overall_status == "critical", banner=True)
            elif not self.settings.get("quiet_healthy_notifications", False):
                self._add_notification("healthy", "System check complete", f"Health score {snapshot.score}/100. No core action is required.")
        self.last_issue_signature = signature
        self.initial_check = False
        self.periodic_minutes = 0
        self._refresh_activity_summary()
        return False

    def _route_for_first_issue(self, snapshot: HealthSnapshot) -> str:
        for result in snapshot.results.values():
            if result.severity >= 2:
                return {"backup": "recommendations", "performance": "recommendations", "devices": "recommendations"}.get(result.category, result.category or "dashboard")
        return "dashboard"

    def _native_allowed(self, severity: str) -> bool:
        mode = self.settings.get("native_notifications", "critical")
        return mode == "all" or (mode == "critical" and severity == "critical")

    def _add_notification(
        self,
        severity: str,
        title: str,
        message: str,
        source: str = "system",
        *,
        route: str = "",
        native: bool = False,
        banner: bool = False,
    ) -> None:
        self.store.add(severity, title, message, source, route=route)
        self._update_bell_badge()
        toast = Adw.Toast.new(title)
        toast.set_timeout(5 if severity in {"warning", "critical"} else 3)
        if message:
            toast.set_button_label("Review" if route else "Details")
            toast.connect("button-clicked", lambda _toast: self._open_route(route) if route else self._show_text_window(title, message))
        self.toast_overlay.add_toast(toast)
        if banner:
            self.banner.show_message(severity, title, message, route)
        if native and self._native_allowed(severity):
            notification = Gio.Notification.new(title)
            notification.set_body(message)
            notification.set_icon(Gio.ThemedIcon.new("dialog-error-symbolic" if severity == "critical" else "dialog-warning-symbolic"))
            notification.set_priority(Gio.NotificationPriority.URGENT if severity == "critical" else Gio.NotificationPriority.NORMAL)
            self.app.send_notification("sentrypulse-health", notification)
            if severity == "critical" and self.settings.get("notification_sounds", True) and shutil.which("canberra-gtk-play"):
                subprocess.Popen(["canberra-gtk-play", "--id=dialog-warning"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _update_bell_badge(self) -> None:
        count = self.store.unread_count
        self.bell_badge.set_label(str(count) if count else "")
        self.bell_badge.set_visible(bool(count))
        if hasattr(self, "notification_popover"):
            self.notification_popover.refresh()
        self._refresh_activity_summary()

    def _refresh_activity_summary(self) -> None:
        if not hasattr(self, "activity_box"):
            return
        while child := self.activity_box.get_first_child():
            self.activity_box.remove(child)
        if not self.store.items:
            self.activity_box.append(self._info_panel("No recent activity", "Actions and health changes will appear here."))
            return
        for item in self.store.items[:8]:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.add_css_class("activity-row")
            icon = {
                "healthy": "emblem-default-symbolic",
                "informational": "dialog-information-symbolic",
                "attention": "dialog-information-symbolic",
                "warning": "dialog-warning-symbolic",
                "critical": "dialog-error-symbolic",
            }.get(item.severity, "dialog-information-symbolic")
            row.append(Gtk.Image.new_from_icon_name(icon))
            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            text.set_hexpand(True)
            title = Gtk.Label(label=item.title, xalign=0)
            title.add_css_class("card-title")
            text.append(title)
            body = Gtk.Label(label=item.message, xalign=0)
            body.set_wrap(True)
            body.add_css_class("section-detail")
            text.append(body)
            row.append(text)
            stamp = Gtk.Label(label=item.timestamp.replace("T", " "))
            stamp.add_css_class("notification-time")
            row.append(stamp)
            self.activity_box.append(row)

    # ---------- Actions and tasks ----------

    def _perform_action(self, action_id: str) -> None:
        spec = self.actions[action_id]
        if spec.confirm_title:
            dialog = Adw.MessageDialog.new(self, spec.confirm_title, spec.confirm_body or spec.description)
            dialog.add_response("cancel", "Cancel")
            dialog.add_response("continue", "Continue")
            dialog.set_default_response("cancel")
            dialog.set_close_response("cancel")
            dialog.set_response_appearance("continue", Adw.ResponseAppearance.SUGGESTED)
            dialog.connect("response", lambda _dialog, response: self._execute_action(spec) if response == "continue" else None)
            dialog.present()
            return
        self._execute_action(spec)

    def _execute_action(self, spec: ActionSpec, ai_proposal: ProposedAction | None = None) -> None:
        if spec.kind == "route":
            self._open_route(spec.route)
            if ai_proposal:
                self.ai_audit.record(
                    "execution_completed",
                    f"Opened registered SentryPulse section: {spec.label}.",
                    action_id=spec.id,
                    metadata={"proposal_id": ai_proposal.proposal_id},
                )
                self._refresh_ai_audit()
            return
        command = spec.command_factory()
        if not command:
            if ai_proposal:
                self.ai_audit.record(
                    "execution_blocked",
                    "The required command or package source was not found.",
                    severity="warning",
                    action_id=spec.id,
                    metadata={"proposal_id": ai_proposal.proposal_id},
                )
                self._refresh_ai_audit()
            self._add_notification("warning", f"{spec.label} unavailable", "The required command or package source was not found.", route=spec.route, banner=True)
            return
        if spec.id in LAUNCH_ACTIONS:
            if ai_proposal:
                self.ai_audit.record(
                    "execution_started",
                    f"Launching registered action: {spec.label}.",
                    action_id=spec.id,
                    metadata={"proposal_id": ai_proposal.proposal_id},
                )
            try:
                subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            except OSError as exc:
                if ai_proposal:
                    self.ai_audit.record(
                        "execution_failed",
                        str(exc),
                        severity="critical",
                        action_id=spec.id,
                        metadata={"proposal_id": ai_proposal.proposal_id},
                    )
                    self._refresh_ai_audit()
                self._add_notification("critical", f"{spec.label} failed", str(exc), route=spec.route, native=True)
                return
            if ai_proposal:
                self.ai_audit.record(
                    "execution_completed",
                    f"Registered application or tool launched: {spec.label}.",
                    action_id=spec.id,
                    metadata={"proposal_id": ai_proposal.proposal_id},
                )
                self._refresh_ai_audit()
            self._add_notification("informational", spec.label, spec.success_message, route=spec.route)
            return
        self._run_background(
            command,
            spec.label,
            spec.success_message,
            route=spec.route,
            show_output=spec.id in OUTPUT_ACTIONS,
            audit_proposal_id=ai_proposal.proposal_id if ai_proposal else "",
            audit_action_id=spec.id if ai_proposal else "",
        )

    def _run_background(
        self,
        command: list[str],
        task_name: str,
        success_message: str,
        *,
        route: str = "",
        show_output: bool = False,
        env: dict[str, str] | None = None,
        timeout: float = 3600,
        audit_proposal_id: str = "",
        audit_action_id: str = "",
    ) -> None:
        def worker() -> TaskResult:
            started = now_iso()
            code, output = run_command(command, timeout=timeout, env=env)
            return TaskResult(code, output, command, started, now_iso())

        self._task_started(task_name)
        self._add_notification("informational", f"{task_name} started", "The task is running in the background.", route=route)
        if audit_action_id:
            self.ai_audit.record(
                "execution_started",
                f"Started registered action: {task_name}.",
                action_id=audit_action_id,
                metadata={"proposal_id": audit_proposal_id},
            )
            self._refresh_ai_audit()
        future = self.executor.submit(worker)
        future.add_done_callback(
            lambda done: GLib.idle_add(
                self._task_finished,
                done,
                task_name,
                success_message,
                route,
                show_output,
                audit_proposal_id,
                audit_action_id,
            )
        )

    def _task_finished(
        self,
        future: Future,
        task_name: str,
        success_message: str,
        route: str,
        show_output: bool,
        audit_proposal_id: str,
        audit_action_id: str,
    ) -> bool:
        self._task_ended()
        try:
            result: TaskResult = future.result()
        except Exception as exc:
            if audit_action_id:
                self.ai_audit.record(
                    "execution_failed",
                    str(exc),
                    severity="critical",
                    action_id=audit_action_id,
                    metadata={"proposal_id": audit_proposal_id},
                )
                self._refresh_ai_audit()
            self._add_notification("critical", f"{task_name} failed", str(exc), route=route, native=True, banner=True)
            return False
        if result.succeeded:
            if audit_action_id:
                self.ai_audit.record(
                    "execution_completed",
                    f"Registered action completed successfully: {task_name}.",
                    action_id=audit_action_id,
                    metadata={"proposal_id": audit_proposal_id, "returncode": result.returncode},
                )
                self._refresh_ai_audit()
            self._add_notification("healthy", f"{task_name} complete", success_message, route=route)
            if show_output:
                self._show_text_window(task_name, result.output or "The command completed without text output.")
            if route == "monitor":
                GLib.timeout_add(700, lambda: (self._refresh_live_monitor(force=True), False)[1])
                GLib.timeout_add(900, lambda: (self._refresh_services(force=True), False)[1])
            if self.settings.get("refresh_after_actions", True):
                self.refresh_health()
        else:
            detail = result.output.splitlines()[-1] if result.output else f"Command exited with code {result.returncode}"
            if audit_action_id:
                self.ai_audit.record(
                    "execution_failed",
                    detail,
                    severity="critical",
                    action_id=audit_action_id,
                    metadata={"proposal_id": audit_proposal_id, "returncode": result.returncode},
                )
                self._refresh_ai_audit()
            self._add_notification("critical", f"{task_name} failed", detail, route=route, native=True, banner=True)
            if result.output:
                self._show_text_window(f"{task_name} failure details", result.output)
        return False

    def _task_started(self, label: str) -> None:
        self.active_tasks += 1
        self.task_progress.set_visible(True)
        self.task_progress.set_text(label if self.active_tasks == 1 else f"{self.active_tasks} tasks running")

    def _task_ended(self) -> None:
        self.active_tasks = max(0, self.active_tasks - 1)
        if self.active_tasks == 0:
            self.task_progress.set_visible(False)
            self.task_progress.set_fraction(0)
            self.task_progress.set_text("")
        else:
            self.task_progress.set_text(f"{self.active_tasks} tasks running")

    def _pulse_progress(self) -> bool:
        if self.active_tasks:
            self.task_progress.pulse()
        return True

    def _periodic_tick(self) -> bool:
        self.periodic_minutes += 1
        refresh_minutes = int(self.settings.get("refresh_minutes", 10))
        if refresh_minutes > 0 and self.periodic_minutes >= refresh_minutes:
            self.refresh_health()
        return True

    # ---------- Reports, commands and recovery ----------

    def _show_health_report(self) -> None:
        if not self.current_snapshot:
            self._add_notification("informational", "Health report", "The first system check is still running.")
            return
        self._show_text_window("Full Health Report", human_report(self.current_snapshot))

    def _open_health_changes(self) -> None:
        self._open_route("dashboard")
        if hasattr(self, "dashboard_substack"):
            self.dashboard_substack.set_visible_child_name("changes")

    def _render_health_changes(self) -> None:
        if not hasattr(self, "health_changes_box"):
            return
        while child := self.health_changes_box.get_first_child():
            self.health_changes_box.remove(child)
        if not self.current_snapshot:
            self.health_changes_summary.set_label("Run a full check to compare snapshots.")
            return
        if not self.health_changes:
            self.health_changes_summary.set_label("No material diagnostic changes were detected since the previous saved full check.")
            empty = Gtk.Label(label="The two snapshots report the same statuses, values, and diagnostic details.", xalign=0)
            empty.set_wrap(True)
            empty.add_css_class("empty-plan")
            self.health_changes_box.append(empty)
            return
        improved = sum(item.kind == "improved" for item in self.health_changes)
        worsened = sum(item.kind == "worsened" for item in self.health_changes)
        other = len(self.health_changes) - improved - worsened
        self.health_changes_summary.set_label(
            f"{len(self.health_changes)} observed change{'s' if len(self.health_changes) != 1 else ''} • "
            f"{improved} improved • {worsened} worsened • {other} changed or newly observed"
        )
        for change in self.health_changes:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=11)
            row.add_css_class("health-change-row")
            icon_name = {
                "improved": "emblem-default-symbolic",
                "worsened": "dialog-warning-symbolic",
                "new": "list-add-symbolic",
                "removed": "list-remove-symbolic",
            }.get(change.kind, "view-refresh-symbolic")
            row.append(Gtk.Image.new_from_icon_name(icon_name))
            text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            text_box.set_hexpand(True)
            title = Gtk.Label(label=f"{change.title} • {change.kind.title()}", xalign=0)
            title.add_css_class("card-title")
            text_box.append(title)
            values = Gtk.Label(label=f"Before: {change.before}    After: {change.after}", xalign=0)
            values.set_wrap(True)
            values.add_css_class("section-detail")
            text_box.append(values)
            detail = Gtk.Label(label=change.detail, xalign=0)
            detail.set_wrap(True)
            detail.add_css_class("card-detail")
            text_box.append(detail)
            row.append(text_box)
            self.health_changes_box.append(row)

    def _export_change_report(self) -> None:
        if not self.current_snapshot:
            self._add_notification("informational", "Change report unavailable", "Run a full health check first.")
            return
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = REPORT_DIR / f"sentrypulse-health-changes-{stamp}.txt"
        try:
            atomic_write_text(path, render_health_changes(self.health_changes), mode=0o600)
        except OSError as exc:
            self._add_notification("critical", "Change report failed", str(exc), native=True)
            return
        self._add_notification("healthy", "Change report exported", f"Saved {path.name} in Documents.", route="maintenance")

    def _show_text_window(self, title: str, content: str) -> None:
        window = Adw.Window(transient_for=self, modal=True)
        window.set_title(title)
        window.set_default_size(820, 560)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        box.append(Adw.HeaderBar())
        text = Gtk.TextView()
        text.set_editable(False)
        text.set_monospace(True)
        text.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        text.set_left_margin(12)
        text.set_right_margin(12)
        text.set_top_margin(12)
        text.set_bottom_margin(12)
        text.get_buffer().set_text(content)
        scroll = Gtk.ScrolledWindow()
        scroll.set_hexpand(True)
        scroll.set_vexpand(True)
        scroll.set_min_content_height(420)
        scroll.set_margin_top(10)
        scroll.set_margin_bottom(10)
        scroll.set_margin_start(10)
        scroll.set_margin_end(10)
        scroll.set_child(text)
        box.append(scroll)
        window.set_content(box)
        window.present()

    def _run_text_command(self, title: str, command: list[str], timeout: float = 30) -> None:
        def worker() -> tuple[int, str]:
            return run_command(command, timeout=timeout)

        self._task_started(title)
        future = self.executor.submit(worker)
        future.add_done_callback(lambda done: GLib.idle_add(self._text_command_finished, done, title))

    def _text_command_finished(self, future: Future, title: str) -> bool:
        self._task_ended()
        try:
            code, output = future.result()
        except Exception as exc:
            self._add_notification("critical", f"{title} failed", str(exc), native=True)
            return False
        self._show_text_window(title, output or f"Command exited with code {code} and returned no text.")
        return False

    def _show_failed_services(self) -> None:
        script = ["bash", "-lc", "printf '%s\\n' 'SYSTEM UNITS' '============'; systemctl --failed --no-pager --plain; printf '\\n%s\\n' 'USER UNITS' '=========='; systemctl --user --failed --no-pager --plain"]
        self._run_text_command("Failed Services", script)

    def _show_system_timers(self) -> None:
        self._run_text_command("System Timers", ["systemctl", "list-timers", "--all", "--no-pager"])

    def _show_user_timers(self) -> None:
        self._run_text_command("User Timers", ["systemctl", "--user", "list-timers", "--all", "--no-pager"])

    def _show_recent_errors(self) -> None:
        self._run_text_command("Recent Boot Errors", ["journalctl", "-p", "3", "-b", "--no-pager", "-n", "200"], timeout=30)

    def _show_restic_snapshots(self) -> None:
        repository = read_text(BACKUP_CONFIG / "repository")
        password_file = BACKUP_CONFIG / "password"
        if not repository or not password_file.exists() or not shutil.which("restic"):
            self._add_notification("warning", "Snapshots unavailable", "The Restic repository configuration or command is missing.", route="backup", banner=True)
            return
        env = {"RESTIC_REPOSITORY": repository, "RESTIC_PASSWORD_FILE": str(password_file)}
        self._run_background(["restic", "snapshots", "--compact", "--latest", "20"], "Snapshot list", "Latest snapshots collected.", route="backup", show_output=True, env=env, timeout=120)

    def _show_restore_guide(self) -> None:
        guide = """SAFE RESTORE WORKFLOW
=====================

1. Open Backup Status and confirm the repository is reachable.
2. List snapshots and identify the snapshot ID and source path.
3. Restore into a NEW empty folder. Do not restore over the original location.
4. Inspect the restored files and compare important hashes or open the files.
5. Copy only the verified items back to their intended location.

Typical command pattern:

  restic restore SNAPSHOT_ID --target "$HOME/Restic-Restore"

SentryPulse deliberately does not provide a one-click overwrite restore. Recovery should be cautious, visible and reversible.
"""
        self._show_text_window("Restore Guide", guide)

    def _export_report(self) -> None:
        if not self.current_snapshot:
            self._add_notification("informational", "Export unavailable", "The health check is still running.")
            return
        try:
            text_path, json_path = export_report(self.current_snapshot)
        except OSError as exc:
            self._add_notification("critical", "Report export failed", str(exc), native=True)
            return
        self._add_notification("healthy", "Report exported", f"Saved {text_path.name} and {json_path.name} in Documents.", route="maintenance")

    def _export_bundle(self) -> None:
        if not self.current_snapshot:
            self._add_notification("informational", "Bundle unavailable", "The health check is still running.")
            return

        live_context = live_snapshot_context(self.live_snapshot) if self.live_snapshot else None
        if live_context is not None and len(self.metric_history):
            live_context["session_history"] = self.metric_history.summary(self.history_range_seconds)
            live_context["active_threshold_alerts"] = list(self.threshold_monitor.active_keys)
        live_history_csv = self.metric_history.to_csv() if len(self.metric_history) else ""
        process_history_csv = self.process_history.to_csv()
        changes_text = render_health_changes(self.health_changes)

        def worker() -> Path:
            return export_diagnostic_bundle(
                self.current_snapshot,
                live_snapshot=live_context,
                live_history_csv=live_history_csv,
                process_history_csv=process_history_csv,
                health_changes_text=changes_text,
            )

        self._task_started("Diagnostic bundle")
        future = self.executor.submit(worker)
        future.add_done_callback(lambda done: GLib.idle_add(self._bundle_finished, done))

    def _bundle_finished(self, future: Future) -> bool:
        self._task_ended()
        try:
            path = future.result()
        except Exception as exc:
            self._add_notification("critical", "Diagnostic bundle failed", str(exc), native=True)
            return False
        self._add_notification("healthy", "Diagnostic bundle created", f"Saved {path.name} in Documents. Review it before sharing.", route="maintenance")
        return False

    def _open_report_folder(self) -> None:
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        if shutil.which("xdg-open"):
            subprocess.Popen(["xdg-open", str(REPORT_DIR)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # ---------- AI Control ----------

    def _set_assistant_response(self, text: str) -> None:
        self.assistant_response.get_buffer().set_text(text)

    def _ai_enabled(self) -> bool:
        return bool(self.settings.get("ai_enabled", True))

    def _ai_permission(self) -> str:
        return self.ai_policy.normalize_permission(str(self.settings.get("ai_permission_level", "recommend")))

    def _set_ai_permission(self, new_value: str) -> None:
        new_value = self.ai_policy.normalize_permission(new_value)
        old_value = self._ai_permission()
        if new_value != old_value:
            self.settings.set("ai_permission_level", new_value)
            self.ai_audit.record(
                "permission_changed",
                f"AI Control permission changed from {PERMISSION_LABELS[old_value]} to {PERMISSION_LABELS[new_value]}.",
                severity="warning" if new_value == "approved_execution" else "informational",
                metadata={"from": old_value, "to": new_value},
            )
        if hasattr(self, "ai_permission_button"):
            self.ai_permission_button.set_label(PERMISSION_LABELS[new_value])
            popover = self.ai_permission_button.get_popover()
            if popover is not None:
                popover.popdown()
        self._update_ai_control_status()
        self._render_ai_plan()
        self._refresh_ai_audit()

    def _update_ai_control_status(self, temporary: str = "") -> None:
        enabled = self._ai_enabled()
        permission = self._ai_permission()
        descriptions = {
            "locked": "Agent permission is locked. New questions, plans and approvals are blocked.",
            "observe": "Read-only explanations are enabled. Action planning and execution are blocked.",
            "recommend": "Explanations and registered action plans are enabled. Execution is blocked.",
            "approved_execution": "Registered actions may run only after an explicit per-step approval.",
        }
        detail = descriptions[permission] if enabled else "AI Control is switched off in Preferences. Diagnostics and manual SentryPulse actions remain available."
        if hasattr(self, "ai_permission_detail"):
            self.ai_permission_detail.set_label(detail)
        if hasattr(self, "ai_permission_button"):
            self.ai_permission_button.set_sensitive(enabled)
        for name in ("ai_ask_button", "ai_build_plan_button", "ai_explain_button", "ai_repair_button", "assistant_entry"):
            widget = getattr(self, name, None)
            if widget is not None:
                widget.set_sensitive(enabled)
        if not hasattr(self, "assistant_status"):
            return
        if not enabled:
            prefix = "AI Control off • local diagnostics remain active."
        else:
            provider = "Ollama available locally" if ollama_available() else "Rule-based local engine active"
            evidence = "live evidence enabled" if self.settings.get("ai_include_live_monitor", True) else "health snapshot only"
            prefix = f"{PERMISSION_LABELS[permission]} • {provider} • {evidence}."
        self.assistant_status.set_label(f"{temporary} {prefix}".strip() if temporary else prefix)

    def _kill_agent(self) -> None:
        old_value = self._ai_permission()
        self._set_ai_permission("locked")
        self.ai_plan = []
        self._render_ai_plan()
        self._set_assistant_response(
            "AI Control is locked. New AI questions, plans and approvals are blocked. "
            "Tasks already handed to the operating system may continue until they finish or are stopped through normal system tools."
        )
        self.ai_audit.record(
            "kill_agent",
            "Kill Agent was activated; future AI approvals were locked and the displayed plan was cleared.",
            severity="warning",
            metadata={"previous_permission": old_value},
        )
        self._update_ai_control_status("Kill Agent activated.")
        self._refresh_ai_audit()
        self._add_notification("warning", "AI Control locked", "Kill Agent blocked new AI plans and approvals.", route="assistant", banner=True)

    def _build_ai_plan(self) -> None:
        if not self._ai_enabled():
            message = "AI Control is switched off in Preferences. Turn it on before building an action plan."
            self._set_assistant_response(message)
            self.ai_audit.record("plan_blocked", message, severity="warning", metadata={"enabled": False})
            self._refresh_ai_audit()
            return
        permission = self._ai_permission()
        decision = self.ai_policy.can_recommend(permission)
        if not decision.allowed:
            self._set_assistant_response(decision.reason)
            self.ai_audit.record("plan_blocked", decision.reason, severity="warning", metadata={"permission": permission})
            self._refresh_ai_audit()
            return
        if not self.current_snapshot:
            self._set_assistant_response("The health check is still running. Build the plan after diagnostics finish.")
            return
        question = self.assistant_entry.get_text().strip()
        self.ai_plan = self.ai_engine.build_plan(
            self.current_snapshot,
            question,
            allow_install_recommendations=bool(self.settings.get("ai_allow_install_recommendations", True)),
        )
        self._set_assistant_response(self.ai_engine.summary(self.ai_plan))
        self.ai_audit.record(
            "plan_generated",
            f"Prepared {len(self.ai_plan)} registered action proposal(s); nothing was executed.",
            metadata={"count": len(self.ai_plan), "permission": permission, "health_score": self.current_snapshot.score},
        )
        self._render_ai_plan()
        self._refresh_ai_audit()

    def _render_ai_plan(self) -> None:
        if not hasattr(self, "ai_plan_box"):
            return
        while child := self.ai_plan_box.get_first_child():
            self.ai_plan_box.remove(child)
        if not self.ai_plan:
            empty = Gtk.Label(
                label="No action plan is loaded. Enter a request in Control or rebuild from the current health snapshot.",
                xalign=0,
            )
            empty.set_wrap(True)
            empty.add_css_class("empty-plan")
            self.ai_plan_box.append(empty)
            return

        can_run = self._ai_enabled() and self._ai_permission() == "approved_execution"
        for index, proposal in enumerate(self.ai_plan, start=1):
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9)
            card.add_css_class("ai-plan-card")

            header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            number = Gtk.Label(label=str(index))
            number.add_css_class("ai-step-number")
            header.append(number)
            title = Gtk.Label(label=proposal.label, xalign=0)
            title.set_hexpand(True)
            title.add_css_class("card-title")
            header.append(title)
            risk = Gtk.Label(label=RISK_LABELS.get(proposal.risk, proposal.risk.title()))
            risk.add_css_class("risk-badge")
            risk.add_css_class(f"risk-{proposal.risk}")
            header.append(risk)
            card.append(header)

            reason = Gtk.Label(label=proposal.reason, xalign=0)
            reason.set_wrap(True)
            reason.add_css_class("card-detail")
            card.append(reason)

            details = Gtk.Label(
                label=(
                    f"Affected: {proposal.affected_area}\n"
                    f"Rollback: {proposal.rollback_hint}\n"
                    f"Authorization: {'Required' if proposal.privileged else 'Not normally required'}"
                ),
                xalign=0,
            )
            details.set_wrap(True)
            details.add_css_class("section-detail")
            card.append(details)

            command_label = Gtk.Label(
                label=f"Command preview\n{proposal.command_preview}",
                xalign=0,
            )
            command_label.set_wrap(True)
            command_label.set_selectable(True)
            command_label.add_css_class("command-preview")
            card.append(command_label)

            buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            approve = Gtk.Button(label="Approve & run", icon_name="media-playback-start-symbolic")
            approve.add_css_class("suggested-action")
            approve.set_sensitive(can_run and proposal.available)
            if not can_run:
                approve.set_tooltip_text("Switch Agent permission to Approved Execution first.")
            elif not proposal.available:
                approve.set_tooltip_text("The required command or application is not currently available.")
            approve.connect("clicked", lambda _button, item=proposal: self._approve_ai_action(item))
            buttons.append(approve)
            reject = Gtk.Button(label="Reject", icon_name="window-close-symbolic")
            reject.connect("clicked", lambda _button, item=proposal: self._reject_ai_action(item))
            buttons.append(reject)
            if proposal.route:
                open_section = Gtk.Button(label="Open section", icon_name="go-next-symbolic")
                open_section.connect("clicked", lambda _button, route=proposal.route: self._open_route(route))
                buttons.append(open_section)
            card.append(buttons)
            self.ai_plan_box.append(card)

    def _approve_ai_action(self, proposal: ProposedAction) -> None:
        if not self._ai_enabled():
            self._add_notification("warning", "AI action blocked", "AI Control is switched off in Preferences.", route="assistant", banner=True)
            return
        spec = self.actions.get(proposal.action_id)
        if not spec:
            self._add_notification("critical", "AI proposal rejected", "The registered action no longer exists.", route="assistant")
            return
        decision = self.ai_policy.can_execute(self._ai_permission(), spec, self.actions)
        if not decision.allowed:
            self.ai_audit.record(
                "approval_blocked",
                decision.reason,
                severity="warning",
                action_id=proposal.action_id,
                metadata={"proposal_id": proposal.proposal_id},
            )
            self._refresh_ai_audit()
            self._add_notification("warning", "AI action blocked", decision.reason, route="assistant", banner=True)
            self._render_ai_plan()
            return

        body = (
            f"Reason: {proposal.reason}\n\n"
            f"Risk: {RISK_LABELS.get(proposal.risk, proposal.risk.title())}\n"
            f"Affected: {proposal.affected_area}\n"
            f"Authorization: {'Required' if proposal.privileged else 'Not normally required'}\n\n"
            f"Exact command:\n{proposal.command_preview}\n\n"
            f"Rollback guidance: {proposal.rollback_hint}"
        )
        dialog = Adw.MessageDialog.new(self, f"Approve AI-proposed step: {proposal.label}?", body)
        dialog.add_response("cancel", "Reject")
        dialog.add_response("approve", "Approve & run")
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance(
            "approve",
            Adw.ResponseAppearance.DESTRUCTIVE if proposal.risk == "high" else Adw.ResponseAppearance.SUGGESTED,
        )
        dialog.connect("response", lambda _dialog, response, item=proposal: self._ai_approval_response(item, response))
        dialog.present()

    def _ai_approval_response(self, proposal: ProposedAction, response: str) -> None:
        if not self._ai_enabled():
            self.ai_audit.record("approval_blocked", "AI Control was switched off before execution.", severity="warning", action_id=proposal.action_id)
            self._refresh_ai_audit()
            return
        if response != "approve":
            self.ai_audit.record(
                "proposal_rejected",
                f"Rejected proposal: {proposal.label}.",
                action_id=proposal.action_id,
                metadata={"proposal_id": proposal.proposal_id, "risk": proposal.risk},
            )
            self._refresh_ai_audit()
            return
        spec = self.actions.get(proposal.action_id)
        if not spec:
            return
        decision = self.ai_policy.can_execute(self._ai_permission(), spec, self.actions)
        if not decision.allowed:
            self.ai_audit.record("approval_blocked", decision.reason, severity="warning", action_id=proposal.action_id)
            self._add_notification("warning", "AI action blocked", decision.reason, route="assistant", banner=True)
            self._refresh_ai_audit()
            return
        self.ai_audit.record(
            "proposal_approved",
            f"Approved registered action: {proposal.label}.",
            severity="warning" if proposal.risk == "high" else "informational",
            action_id=proposal.action_id,
            metadata={"proposal_id": proposal.proposal_id, "risk": proposal.risk},
        )
        self._refresh_ai_audit()
        self._execute_action(spec, ai_proposal=proposal)

    def _reject_ai_action(self, proposal: ProposedAction) -> None:
        self.ai_plan = [item for item in self.ai_plan if item.proposal_id != proposal.proposal_id]
        self.ai_audit.record(
            "proposal_rejected",
            f"Rejected proposal: {proposal.label}.",
            action_id=proposal.action_id,
            metadata={"proposal_id": proposal.proposal_id, "risk": proposal.risk},
        )
        self._render_ai_plan()
        self._refresh_ai_audit()

    def _refresh_ai_audit(self) -> bool:
        if hasattr(self, "ai_audit_view"):
            self.ai_audit_view.get_buffer().set_text(self.ai_audit.render_text())
        return False

    def _ask_assistant(self) -> None:
        if not self._ai_enabled():
            message = "AI Control is switched off in Preferences. Turn it on before asking the local assistant."
            self._set_assistant_response(message)
            self.ai_audit.record("question_blocked", message, severity="warning", metadata={"enabled": False})
            self._refresh_ai_audit()
            return
        permission = self._ai_permission()
        if permission == "locked":
            message = "AI Control is locked. Change Agent permission before asking for an explanation."
            self._set_assistant_response(message)
            self.ai_audit.record("question_blocked", message, severity="warning", metadata={"permission": permission})
            self._refresh_ai_audit()
            return
        if not self.current_snapshot:
            self._set_assistant_response("The health check is still running. Try again after the dashboard finishes collecting diagnostics.")
            return
        question = self.assistant_entry.get_text().strip()
        self.ai_last_question = question
        provider = str(self.settings.get("assistant_provider", "auto"))
        model = str(self.settings.get("assistant_model", ""))
        use_ollama = provider == "ollama" or (provider == "auto" and ollama_available())
        include_live = bool(self.settings.get("ai_include_live_monitor", True)) and self.live_snapshot is not None
        live_context = live_snapshot_context(self.live_snapshot) if include_live and self.live_snapshot else None
        if live_context is not None and len(self.metric_history):
            live_context["session_history"] = self.metric_history.summary(self.history_range_seconds)
            live_context["active_threshold_alerts"] = list(self.threshold_monitor.active_keys)
        focus_context = self.ai_focus_context
        self.ai_focus_context = None
        self.ai_force_live_context = False
        self._update_ai_control_status("Thinking locally with live evidence…" if use_ollama and live_context else ("Thinking locally…" if use_ollama else "Building a rule-based explanation…"))
        self.ai_audit.record(
            "question_received",
            "A local diagnostic question was submitted; question text was not written to the audit trail.",
            metadata={
                "provider": "ollama" if use_ollama else "rules",
                "permission": permission,
                "live_context": bool(live_context),
                "selected_type": str(focus_context.get("type", "")) if focus_context else "",
            },
        )
        self._task_started("AI Control")

        def worker() -> str:
            if use_ollama:
                try:
                    return ask_ollama(
                        self.current_snapshot,
                        question or "Explain the current health snapshot and prioritize the next actions.",
                        model,
                        include_optional_modules=bool(self.settings.get("ai_include_optional_modules", False)),
                        live_context=live_context,
                        focus_context=focus_context,
                    )
                except RuntimeError as exc:
                    fallback = rule_based_live_explanation(live_context) if live_context else rule_based_explanation(self.current_snapshot)
                    return f"Local model unavailable: {exc}\n\n{fallback}"
            if live_context and any(term in question.lower() for term in ("cpu", "memory", "process", "temperature", "network", "disk", "activity", "service")):
                return rule_based_live_explanation(live_context)
            if "plan" in question.lower() or "first" in question.lower() or "fix" in question.lower():
                return repair_plan(self.current_snapshot)
            return rule_based_explanation(self.current_snapshot)

        future = self.executor.submit(worker)
        future.add_done_callback(lambda done: GLib.idle_add(self._assistant_finished, done))

    def _assistant_finished(self, future: Future) -> bool:
        self._task_ended()
        try:
            answer = future.result()
        except Exception as exc:
            answer = f"AI Control error: {exc}"
            self.ai_audit.record("answer_failed", str(exc), severity="critical")
        else:
            self.ai_audit.record("answer_generated", "A local explanation was generated; no privileged action was taken.")
        self._set_assistant_response(answer)
        self._render_ai_recommendations(self.ai_last_question, answer)
        self._update_ai_control_status("Answer generated locally. No privileged action was taken.")
        self._refresh_ai_audit()
        return False

    def _render_ai_recommendations(self, question: str, answer: str) -> None:
        if not hasattr(self, "ai_recommendation_box"):
            return
        while child := self.ai_recommendation_box.get_first_child():
            self.ai_recommendation_box.remove(child)
        if not self.current_snapshot:
            return
        allow_installs = bool(self.settings.get("ai_allow_install_recommendations", True))
        proposals = self.ai_engine.build_plan(
            self.current_snapshot,
            question,
            limit=4,
            allow_install_recommendations=allow_installs,
        )
        seen = {item.action_id for item in proposals}
        answer_lower = answer.lower()
        actionable_states = {"not_configured", "attention", "warning", "critical", "unknown"}
        for result in self.current_snapshot.results.values():
            if len(proposals) >= 4 or result.status not in actionable_states:
                continue
            names = {result.key.replace("_", " ").lower(), result.title.lower()}
            if not any(name and name in answer_lower for name in names):
                continue
            for item in self.ai_engine.build_plan(
                self.current_snapshot,
                result.title,
                limit=2,
                allow_install_recommendations=allow_installs,
            ):
                if item.action_id not in seen:
                    proposals.append(item)
                    seen.add(item.action_id)
                    if len(proposals) >= 4:
                        break
        proposals = [item for item in proposals if item.action_id not in self.ai_ignored_actions]
        self.ai_recommendations = proposals
        if not proposals:
            empty = Gtk.Label(label="No matching registered action is needed for this answer.", xalign=0)
            empty.add_css_class("empty-plan")
            self.ai_recommendation_box.append(empty)
            return
        for proposal in proposals:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.add_css_class("ai-recommendation-row")
            icon_name = self.actions[proposal.action_id].icon
            row.append(Gtk.Image.new_from_icon_name(icon_name))
            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            text.set_hexpand(True)
            title = Gtk.Label(label=proposal.label, xalign=0)
            title.add_css_class("card-title")
            text.append(title)
            detail = Gtk.Label(label=proposal.reason, xalign=0)
            detail.set_wrap(True)
            detail.set_lines(2)
            detail.add_css_class("section-detail")
            text.append(detail)
            row.append(text)

            primary_label = "Install" if proposal.action_id.startswith("install.") else (
                "Open" if self.actions[proposal.action_id].kind == "route" or proposal.action_id in LAUNCH_ACTIONS else "Review"
            )
            primary = Gtk.Button(label=primary_label)
            primary.add_css_class("suggested-action")
            primary.connect("clicked", lambda _button, item=proposal: self._use_ai_recommendation(item))
            row.append(primary)
            if proposal.route:
                open_section = Gtk.Button(label="Open section")
                open_section.connect("clicked", lambda _button, route=proposal.route: self._open_route(route))
                row.append(open_section)
            ignore = Gtk.Button(label="Ignore", icon_name="window-close-symbolic")
            ignore.add_css_class("flat")
            ignore.connect("clicked", lambda _button, item=proposal: self._ignore_ai_recommendation(item))
            row.append(ignore)
            self.ai_recommendation_box.append(row)

    def _build_contextual_ai_plan(self) -> None:
        if not self.ai_recommendations:
            self._build_ai_plan()
            return
        permission = self._ai_permission()
        decision = self.ai_policy.can_recommend(permission)
        if not decision.allowed:
            self._set_assistant_response(decision.reason)
            return
        self.ai_plan = list(self.ai_recommendations)
        self._set_assistant_response(self.ai_engine.summary(self.ai_plan))
        self._render_ai_plan()
        if hasattr(self, "ai_substack"):
            self.ai_substack.set_visible_child_name("plan")
        self.ai_audit.record(
            "contextual_plan_generated",
            f"Prepared {len(self.ai_plan)} action(s) from visible AI recommendations; nothing was executed.",
            metadata={"count": len(self.ai_plan), "permission": permission},
        )
        self._refresh_ai_audit()

    def _use_ai_recommendation(self, proposal: ProposedAction) -> None:
        spec = self.actions[proposal.action_id]
        if spec.kind == "route":
            self._open_route(spec.route)
            return
        self.ai_plan = [proposal]
        self._render_ai_plan()
        if self._ai_permission() == "approved_execution":
            self._approve_ai_action(proposal)
            return
        if hasattr(self, "ai_substack"):
            self.ai_substack.set_visible_child_name("plan")
        self._add_notification(
            "informational",
            f"{proposal.label} added to the action plan",
            "Review the command, switch to Approved Execution, and approve the step when ready.",
            route="assistant",
            banner=True,
        )

    def _reset_ignored_recommendations(self) -> None:
        self.ai_ignored_actions.clear()
        self.settings.set("ai_ignored_actions", [])
        self._add_notification("healthy", "AI suggestions reset", "Previously ignored registered recommendations may appear again.", route="assistant")
        if hasattr(self, "ai_recommendation_box"):
            buffer = self.assistant_response.get_buffer()
            answer = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)
            self._render_ai_recommendations(self.ai_last_question, answer)

    def _ignore_ai_recommendation(self, proposal: ProposedAction) -> None:
        self.ai_ignored_actions.add(proposal.action_id)
        self.settings.set("ai_ignored_actions", sorted(self.ai_ignored_actions))
        self.ai_audit.record(
            "recommendation_ignored",
            f"Ignored contextual recommendation: {proposal.label}.",
            action_id=proposal.action_id,
        )
        self._render_ai_recommendations(self.ai_last_question, self.assistant_response.get_buffer().get_text(
            self.assistant_response.get_buffer().get_start_iter(),
            self.assistant_response.get_buffer().get_end_iter(),
            False,
        ))
        self._refresh_ai_audit()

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
            Path(__file__).parents[3] / filename,
            Path(__file__).parents[3] / "docs" / filename,
        )
        content = next((read_text(path) for path in candidates if path.exists() and read_text(path)), f"{filename} is unavailable in this build.")
        self._show_text_window(title, content)

    def _show_release_notes(self) -> None:
        candidates = (
            Path("/usr/share/doc/sentrypulse/CHANGELOG.md"),
            Path(__file__).parents[3] / "docs" / "CHANGELOG.md",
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
