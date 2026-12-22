# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from .actions import ActionSpec, action_catalog
from .ai_control import AIControlEngine, ProposedAction
from .audit import AuditLog
from .assistant import fast_voice_command
from .changes import HealthChange, compare_health_snapshots, render_health_changes
from .design import normalize_theme
from .health import BACKUP_CONFIG, collect_health, snapshot_to_dict, snapshot_to_json
from .history import MetricHistory, ProcessHistoryTracker, ThresholdMonitor
from .live_monitor import LiveMonitorCollector, LiveSnapshot, live_snapshot_context
from .models import HealthSnapshot, TaskResult
from .notifications import NotificationStore
from .policy import AIControlPolicy
from .recommendations import Recommendation, generate_recommendations
from .reports import export_diagnostic_bundle, export_report, human_report
from .sentinel import SentinelWindow
from .service_monitor import ServiceCollector
from .settings import SettingsStore
from .ui_ai_control import AIControlMixin, LAUNCH_ACTIONS
from .ui_dialogs import DialogsMixin
from .ui_live_monitor import LiveMonitorMixin
from .util import REPORT_DIR, STATE_DIR, load_json, now_iso, read_text, run_command
from .voice import VoiceController
from .widgets import InlineBanner, NotificationPopover, STATUS_CLASSES, StatusCard

OUTPUT_ACTIONS = {"backup.status"}


class SentryPulseWindow(LiveMonitorMixin, AIControlMixin, DialogsMixin, Adw.ApplicationWindow):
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

