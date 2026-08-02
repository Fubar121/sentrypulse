# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from .design import TOKENS
from .live_monitor import LiveSnapshot, format_bytes, format_rate, format_uptime
from .policy import PERMISSION_LABELS
from .voice import VoiceController


class Sparkline(Gtk.DrawingArea):
    """Small low-cost telemetry history line used by the Sentinel HUD."""

    def __init__(self, accent: tuple[float, float, float], capacity: int = 48) -> None:
        super().__init__()
        self.accent = accent
        self.values: deque[float] = deque(maxlen=capacity)
        self.maximum = 100.0
        self.set_size_request(110, 32)
        self.set_hexpand(True)
        self.set_draw_func(self._draw)

    def push(self, value: float, maximum: float | None = None) -> None:
        if maximum is not None and maximum > 0:
            self.maximum = maximum
        self.values.append(max(0.0, float(value)))
        self.queue_draw()

    def _draw(self, _area: Gtk.DrawingArea, cr: object, width: int, height: int) -> None:
        cr.set_source_rgba(0.03, 0.06, 0.075, 0.88)
        cr.rectangle(0, 0, width, height)
        cr.fill()
        cr.set_source_rgba(*self.accent, 0.10)
        for fraction in (0.25, 0.5, 0.75):
            y = height * fraction
            cr.move_to(0, y)
            cr.line_to(width, y)
            cr.stroke()
        if len(self.values) < 2:
            return
        maximum = max(self.maximum, max(self.values), 1.0)
        step = width / max(1, len(self.values) - 1)
        cr.set_source_rgba(*self.accent, 0.96)
        cr.set_line_width(1.8)
        for index, value in enumerate(self.values):
            x = index * step
            y = height - 4 - (min(value, maximum) / maximum) * (height - 8)
            if index == 0:
                cr.move_to(x, y)
            else:
                cr.line_to(x, y)
        cr.stroke()


class SentinelCore(Gtk.DrawingArea):
    """Animated, state-aware Sentinel core rendered entirely with Cairo."""

    def __init__(self) -> None:
        super().__init__()
        self.phase = 0.0
        self.health_fraction = 0.88
        self.alert_level = "healthy"
        self.activity_state = "observing"
        self.set_size_request(260, 210)
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.set_draw_func(self._draw)

    def advance(self, elapsed_seconds: float) -> None:
        cycles = {"observing": 0.18, "listening": 0.34, "thinking": 0.42, "speaking": 0.26, "diagnosing": 0.40, "acting": 0.52, "verifying": 0.28}.get(self.activity_state, 0.20)
        self.phase = math.tau * elapsed_seconds * cycles
        self.queue_draw()

    def set_state(self, health_fraction: float, alert_level: str, activity_state: str = "observing") -> None:
        self.health_fraction = max(0.0, min(1.0, health_fraction))
        self.alert_level = alert_level
        self.activity_state = activity_state
        self.queue_draw()

    def _draw(self, _area: Gtk.DrawingArea, cr: object, width: int, height: int) -> None:
        size = min(width, height)
        cx, cy = width / 2, height / 2
        radius = max(92.0, size * 0.30)
        pulse = 0.5 + 0.5 * math.sin(self.phase)

        cr.set_source_rgb(0.006, 0.014, 0.019)
        cr.rectangle(0, 0, width, height)
        cr.fill()

        # Subtle HUD grid and crosshair.
        cr.set_source_rgba(0.95, 0.19, 0.07, 0.06)
        for x in range(0, width, 32):
            cr.move_to(x, 0); cr.line_to(x, height)
        for y in range(0, height, 32):
            cr.move_to(0, y); cr.line_to(width, y)
        cr.stroke()
        cr.set_source_rgba(1.0, 0.24, 0.06, 0.22)
        cr.move_to(0, cy); cr.line_to(width, cy)
        cr.move_to(cx, 0); cr.line_to(cx, height)
        cr.stroke()

        if self.alert_level in {"critical", "warning"}:
            accent = (1.0, 0.08, 0.05)
        elif self.alert_level == "attention":
            accent = (1.0, 0.42, 0.04)
        else:
            accent = (1.0, 0.20, 0.055)

        # Radar rings, segmented arcs and rotating sweep.
        for idx in range(10):
            rr = radius * (0.35 + idx * 0.105)
            alpha = 0.08 + (idx % 3) * 0.035
            cr.set_source_rgba(*accent, alpha)
            cr.set_line_width(1.0 if idx % 2 else 1.5)
            cr.arc(cx, cy, rr, 0, math.tau)
            cr.stroke()
        sweep = self.phase * 0.62
        cr.set_source_rgba(*accent, 0.40)
        cr.set_line_width(2.0)
        cr.move_to(cx, cy)
        cr.line_to(cx + math.cos(sweep) * radius * 1.52, cy + math.sin(sweep) * radius * 1.52)
        cr.stroke()

        for idx in range(4):
            rr = radius * (1.08 + idx * 0.12)
            offset = self.phase * (0.18 + idx * 0.04)
            cr.set_source_rgba(*accent, 0.18 + idx * 0.025)
            cr.set_line_width(1.6)
            cr.arc(cx, cy, rr, offset, offset + math.pi * (0.26 + idx * 0.07))
            cr.stroke()
            cr.arc(cx, cy, rr, offset + math.pi, offset + math.pi * (1.26 + idx * 0.07))
            cr.stroke()

        # Main luminous lens ring.
        cr.set_source_rgba(*accent, 0.14 + pulse * 0.09)
        cr.set_line_width(radius * (0.15 + pulse * 0.015))
        cr.arc(cx, cy, radius * 0.82, 0, math.tau)
        cr.stroke()
        cr.set_source_rgba(*accent, 0.95)
        cr.set_line_width(max(3.0, radius * 0.025))
        cr.arc(cx, cy, radius * 0.82, 0, math.tau)
        cr.stroke()

        # Health arc, orbiting node and breathing center.
        cr.set_source_rgba(*accent, 0.82)
        cr.set_line_width(max(5.0, radius * 0.035))
        cr.arc(cx, cy, radius * 1.03, -math.pi / 2, -math.pi / 2 + math.tau * self.health_fraction)
        cr.stroke()
        orbit = self.phase * 0.72
        ox = cx + math.cos(orbit) * radius * 1.03
        oy = cy + math.sin(orbit) * radius * 1.03
        cr.set_source_rgba(1, 0.55, 0.15, 0.95)
        cr.arc(ox, oy, 4.5 + pulse * 2.5, 0, math.tau)
        cr.fill()

        for scale, alpha in ((0.36, 0.10), (0.25, 0.20), (0.14, 0.82), (0.06, 1.0)):
            cr.set_source_rgba(*accent, alpha + pulse * min(0.18, alpha))
            cr.arc(cx, cy, radius * (scale + pulse * 0.012), 0, math.tau)
            cr.fill()
        cr.set_source_rgba(1.0, 0.88, 0.58, 0.85)
        cr.arc(cx, cy, radius * (0.025 + pulse * 0.008), 0, math.tau)
        cr.fill()


class SentinelWindow(Gtk.ApplicationWindow):
    """Immersive Sentinel HUD; execution authority remains in normal controls."""

    def __init__(
        self,
        application: Adw.Application,
        parent: Gtk.Window,
        snapshot_provider: Callable[[], LiveSnapshot | None],
        health_provider: Callable[[], object | None],
        permission_provider: Callable[[], str],
        pending_plan_provider: Callable[[], int],
        on_refresh: Callable[[], None],
        on_open_plan: Callable[[], None],
        on_kill_agent: Callable[[], None],
        on_close_mode: Callable[[], None] | None = None,
        on_voice_request: Callable[[str, Callable[[str], None], Callable[[str], None]], None] | None = None,
        voice_controller: VoiceController | None = None,
        speak_briefings: bool = True,
        motion_enabled: bool = True,
        start_fullscreen: bool = False,
        start_maximized: bool = True,
        initial_width: int = 1540,
        initial_height: int = 900,
        on_geometry_changed: Callable[[dict[str, int | bool]], None] | None = None,
    ) -> None:
        super().__init__(application=application)
        self.parent_window = parent
        self.snapshot_provider = snapshot_provider
        self.health_provider = health_provider
        self.permission_provider = permission_provider
        self.pending_plan_provider = pending_plan_provider
        self.on_refresh = on_refresh
        self.on_open_plan = on_open_plan
        self.on_kill_agent = on_kill_agent
        self.on_close_mode = on_close_mode
        self.on_voice_request = on_voice_request
        self.voice_controller = voice_controller
        self.speak_briefings = speak_briefings
        self.voice_state = "idle"
        self.motion_enabled = motion_enabled
        self.start_fullscreen = start_fullscreen
        self.start_maximized = start_maximized
        self.on_geometry_changed = on_geometry_changed
        self._close_notified = False
        self._ever_visible = False
        self._last_snapshot_signature = ""
        self._last_alert = "healthy"
        self._log_lines: deque[str] = deque(maxlen=8)
        self._started_at = time.monotonic()
        self._animation_started = time.monotonic()
        self._responsive_mode = ""
        self._last_layout_size = (-1, -1)

        self.set_title("SentryPulse Sentinel Mode")
        self.set_default_size(max(900, int(initial_width)), max(560, int(initial_height)))
        # Keep the WM free to fit Sentinel inside the actual work area.
        # Larger child requests previously forced maximized windows under docks/panels.
        self.set_size_request(720, 480)
        self.set_decorated(True)
        titlebar = Adw.HeaderBar()
        titlebar.set_title_widget(Gtk.Label(label="SentryPulse Sentinel Mode"))
        titlebar.add_css_class("sentinel-titlebar")
        self.set_titlebar(titlebar)
        self.add_css_class("sentinel-mode")
        self.set_child(self._build())
        self.connect("close-request", self._on_close)
        self.connect("notify::visible", self._on_visible_changed)
        self.connect("notify::fullscreened", self._on_fullscreen_changed)

        key = Gtk.EventControllerKey()
        key.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key)

        GLib.timeout_add(TOKENS.sentinel_animation_ms, self._animate)
        GLib.timeout_add(TOKENS.sentinel_refresh_ms, self._refresh)
        GLib.timeout_add_seconds(1, self._tick_clock)
        GLib.timeout_add(250, self._responsive_tick)
        if self.start_fullscreen:
            self.fullscreen()
        elif self.start_maximized:
            self.maximize()
        self._append_log("Sentinel interface initialized.")
        self._refresh()

    @staticmethod
    def _label(text: str, css: str, xalign: float = 0.0) -> Gtk.Label:
        label = Gtk.Label(label=text, xalign=xalign)
        label.add_css_class(css)
        return label

    def _build(self) -> Gtk.Widget:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.root_box = root
        root.add_css_class("sentinel-root")
        root.set_margin_bottom(0)
        root.append(self._build_header())

        body = Gtk.Grid(column_spacing=12, row_spacing=12)
        self.body_grid = body
        body.set_margin_top(10); body.set_margin_bottom(8)
        body.set_margin_start(14); body.set_margin_end(14)
        body.set_hexpand(True); body.set_vexpand(True)

        self.telemetry_widget = self._build_telemetry_column()
        self.core_widget = self._build_core_column()
        self.status_widget = self._build_status_column()
        self.telemetry_scroll = self._scroll_column(self.telemetry_widget, 250)
        self.status_scroll = self._scroll_column(self.status_widget, 270)
        body.attach(self.telemetry_scroll, 0, 0, 1, 1)
        body.attach(self.core_widget, 1, 0, 1, 1)
        body.attach(self.status_scroll, 2, 0, 1, 1)
        body.set_column_homogeneous(False)

        self.body_scroll = Gtk.ScrolledWindow()
        self.body_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.body_scroll.set_propagate_natural_height(False)
        self.body_scroll.set_hexpand(True); self.body_scroll.set_vexpand(True)
        self.body_scroll.set_child(body)
        self.body_scroll.add_css_class("sentinel-body-scroll")
        root.append(self.body_scroll)

        self.command_bar = self._build_command_bar()
        root.append(self.command_bar)
        return root

    @staticmethod
    def _scroll_column(child: Gtk.Widget, minimum_width: int) -> Gtk.ScrolledWindow:
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_propagate_natural_height(False)
        scroll.set_min_content_width(minimum_width)
        scroll.set_hexpand(False)
        scroll.set_vexpand(True)
        scroll.set_child(child)
        scroll.add_css_class("sentinel-side-scroll")
        return scroll

    def _build_header(self) -> Gtk.Widget:
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        header.add_css_class("sentinel-header")
        brand = self._label("SENTRY", "sentinel-brand")
        header.append(brand)
        pulse = self._label("PULSE", "sentinel-brand-accent")
        header.append(pulse)
        header.append(self._label("⌁", "sentinel-wave"))
        header.append(self._label("SENTINEL MODE", "sentinel-mode-title"))
        spacer = Gtk.Box(); spacer.set_hexpand(True); header.append(spacer)
        self.clock_label = self._label("--:--:--", "sentinel-clock", 1)
        header.append(self.clock_label)
        self.header_uptime = self._label("UPTIME: --", "sentinel-clock", 1)
        header.append(self.header_uptime)
        return header

    def _build_telemetry_column(self) -> Gtk.Widget:
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.telemetry_column = column
        column.set_hexpand(True); column.set_vexpand(False)
        column.append(self._section_header("SYSTEM TELEMETRY", "utilities-system-monitor-symbolic"))
        self.metric_labels: dict[str, Gtk.Label] = {}
        self.metric_sub_labels: dict[str, Gtk.Label] = {}
        self.sparklines: dict[str, Sparkline] = {}
        definitions = (
            ("cpu", "CPU", "processor-symbolic", (1.0, 0.10, 0.08)),
            ("memory", "MEMORY", "drive-harddisk-symbolic", (1.0, 0.50, 0.04)),
            ("disk", "STORAGE", "media-floppy-symbolic", (0.38, 0.90, 0.18)),
            ("network", "NETWORK", "network-wired-symbolic", (0.05, 0.60, 1.0)),
            ("temperature", "TEMPERATURES", "weather-clear-symbolic", (1.0, 0.43, 0.03)),
        )
        for key, title, icon, accent in definitions:
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            card.add_css_class("sentinel-metric-card")
            top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            image = Gtk.Image.new_from_icon_name(icon); image.add_css_class("sentinel-card-icon")
            top.append(image)
            name = self._label(title, "sentinel-card-title"); name.set_hexpand(True); top.append(name)
            card.append(top)
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            values = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1); values.set_size_request(96, -1)
            primary = self._label("WAITING", f"sentinel-value-{key}")
            secondary = self._label("Collecting telemetry", "sentinel-value-sub")
            values.append(primary); values.append(secondary); row.append(values)
            spark = Sparkline(accent); row.append(spark)
            card.append(row); column.append(card)
            self.metric_labels[key] = primary; self.metric_sub_labels[key] = secondary; self.sparklines[key] = spark
        uptime = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        uptime.add_css_class("sentinel-metric-card")
        uptime.append(self._label("◷  UPTIME", "sentinel-card-title"))
        self.metric_labels["uptime"] = self._label("WAITING", "sentinel-value-disk")
        uptime.append(self.metric_labels["uptime"]); column.append(uptime)
        return column

    def _build_core_column(self) -> Gtk.Widget:
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        column.set_hexpand(True); column.set_vexpand(True)
        heading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        heading.append(self._label("SENTINEL CORE", "sentinel-core-title", 0.5))
        self.observing_label = self._label("• OBSERVING", "sentinel-observing", 0.5)
        heading.append(self.observing_label); column.append(heading)
        self.core = SentinelCore()
        self.core.set_size_request(260, 210)
        column.append(self.core)
        log = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        log.add_css_class("sentinel-log-panel")
        log_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title = self._label("▣  SENTINEL LOG", "sentinel-section-title"); title.set_hexpand(True)
        log_header.append(title); log_header.append(self._label("● LIVE", "sentinel-live", 1)); log.append(log_header)
        self.log_view = Gtk.TextView(); self.log_view.set_editable(False); self.log_view.set_cursor_visible(False)
        self.log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR); self.log_view.add_css_class("sentinel-log")
        scroll = Gtk.ScrolledWindow(); scroll.set_min_content_height(105); scroll.set_max_content_height(155); scroll.set_vexpand(False); scroll.set_child(self.log_view)
        self.log_scroll = scroll
        log.append(scroll); column.append(log)
        return column

    def _build_status_column(self) -> Gtk.Widget:
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.status_column = column
        column.set_hexpand(True); column.set_vexpand(False)
        status = self._panel("SENTINEL STATUS", "security-high-symbolic")
        self.status_values: dict[str, Gtk.Label] = {}
        for key, title in (("mode", "Mode"), ("confidence", "AI Confidence"), ("health", "System Health"), ("threat", "Threat Level"), ("permission", "Autonomy Level")):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            name = self._label(f"{title}:", "sentinel-status-name"); name.set_hexpand(True); row.append(name)
            value = self._label("--", "sentinel-status-value", 1); row.append(value); status.append(row); self.status_values[key] = value
        column.append(status)

        permissions = self._panel("PERMISSIONS (ACTIVE)", "changes-prevent-symbolic")
        self.permission_rows: dict[str, Gtk.Label] = {}
        for key, title in (("observe", "Observe System"), ("diagnose", "Diagnose Issues"), ("recommend", "Recommend Actions"), ("execute", "Execute Actions"), ("high", "High Risk Actions")):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            name = self._label(title, "sentinel-status-name"); name.set_hexpand(True); row.append(name)
            value = self._label("--", "sentinel-permission", 1); row.append(value); permissions.append(row); self.permission_rows[key] = value
        column.append(permissions)

        approvals = self._panel("PENDING APPROVALS", "appointment-soon-symbolic")
        self.pending_big = self._label("0", "sentinel-pending-big")
        approvals.append(self.pending_big)
        self.approval_label = self._label("No pending actions", "sentinel-value-sub")
        approvals.append(self.approval_label); column.append(approvals)

        return column


    def _build_command_bar(self) -> Gtk.Widget:
        # A grid lets the rail reflow without imposing a large minimum width.
        grid = Gtk.Grid(column_spacing=8, row_spacing=6)
        grid.add_css_class("sentinel-command-bar")

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
        self.command_actions_box = actions
        self.command_action_buttons: list[Gtk.Button] = []
        for title, icon, callback in (
            ("System Briefing", "dialog-information-symbolic", lambda: self._generate_briefing(force=True)),
            ("Refresh Telemetry", "view-refresh-symbolic", self.on_refresh),
            ("Open Action Plan", "view-list-symbolic", self.on_open_plan),
        ):
            button = self._compact_action_button(title, icon)
            button.connect("clicked", lambda _b, cb=callback: cb())
            actions.append(button)
            self.command_action_buttons.append(button)

        self.voice_button = self._compact_action_button("Push to Talk", "audio-input-microphone-symbolic")
        self.voice_button.connect("clicked", self._toggle_voice)
        self.voice_button.set_sensitive(bool(self.voice_controller and self.voice_controller.capabilities.stt_ready and self.on_voice_request))
        actions.append(self.voice_button)
        self.command_action_buttons.append(self.voice_button)

        state_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        state_box.add_css_class("sentinel-command-status")
        state_box.set_hexpand(True)
        self.command_state = self._label("● OBSERVING", "sentinel-command-state", 0.5)
        state_box.append(self.command_state)
        self.voice_privacy_label = self._label("MICROPHONE OFF • PUSH-TO-TALK ONLY", "sentinel-footnote", 0.5)
        state_box.append(self.voice_privacy_label)
        self.command_approvals = self._label("APPROVAL QUEUE 0", "sentinel-command-approvals", 0.5)
        state_box.append(self.command_approvals)
        self.command_status_box = state_box

        emergency = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.command_emergency_box = emergency
        exit_button = Gtk.Button(label="Exit Sentinel")
        exit_button.add_css_class("sentinel-exit")
        exit_button.connect("clicked", lambda _button: self.close())
        emergency.append(exit_button)
        self.exit_button = exit_button
        kill = Gtk.Button(label="Kill Agent")
        kill.add_css_class("sentinel-kill")
        kill.connect("clicked", lambda _button: self._kill_agent())
        emergency.append(kill)
        self.kill_button = kill

        self.command_grid = grid
        self._layout_command_bar("large")
        return grid

    def _layout_command_bar(self, mode: str) -> None:
        for child in (self.command_actions_box, self.command_status_box, self.command_emergency_box):
            parent = child.get_parent()
            if parent is self.command_grid:
                self.command_grid.remove(child)
        if mode in {"large", "standard"}:
            self.command_grid.attach(self.command_actions_box, 0, 0, 1, 1)
            self.command_grid.attach(self.command_status_box, 1, 0, 1, 1)
            self.command_grid.attach(self.command_emergency_box, 2, 0, 1, 1)
            self.command_status_box.set_visible(True)
        elif mode == "compact":
            self.command_grid.attach(self.command_actions_box, 0, 0, 1, 1)
            self.command_grid.attach(self.command_emergency_box, 1, 0, 1, 1)
            self.command_grid.attach(self.command_status_box, 0, 1, 2, 1)
            self.command_status_box.set_visible(True)
        else:
            self.command_grid.attach(self.command_actions_box, 0, 0, 1, 1)
            self.command_grid.attach(self.command_emergency_box, 1, 0, 1, 1)
            self.command_status_box.set_visible(False)

    def _responsive_tick(self) -> bool:
        if not self.get_visible():
            return True
        width, height = self.get_width(), self.get_height()
        if width <= 0 or height <= 0:
            return True
        if (width, height) != self._last_layout_size:
            self._last_layout_size = (width, height)
            self._apply_responsive_layout(width, height)
        return True

    def _apply_responsive_layout(self, width: int, height: int) -> None:
        # GTK reports logical pixels here, already accounting for display scale.
        if width < 760:
            mode = "narrow"
        elif width < 1080 or height < 650:
            mode = "compact"
        elif width < 1380 or height < 790:
            mode = "standard"
        else:
            mode = "large"

        changed = mode != self._responsive_mode
        if changed:
            for name in ("sentinel-layout-large", "sentinel-layout-standard", "sentinel-layout-compact", "sentinel-layout-narrow"):
                self.root_box.remove_css_class(name)
            self.root_box.add_css_class(f"sentinel-layout-{mode}")
            self._responsive_mode = mode

            # Reflow the three principal regions without cloning stateful widgets.
            for child in (self.telemetry_scroll, self.core_widget, self.status_scroll):
                if child.get_parent() is self.body_grid:
                    self.body_grid.remove(child)
            if mode in {"large", "standard"}:
                self.body_grid.attach(self.telemetry_scroll, 0, 0, 1, 1)
                self.body_grid.attach(self.core_widget, 1, 0, 1, 1)
                self.body_grid.attach(self.status_scroll, 2, 0, 1, 1)
            elif mode == "compact":
                self.body_grid.attach(self.telemetry_scroll, 0, 0, 1, 1)
                self.body_grid.attach(self.core_widget, 1, 0, 1, 1)
                self.body_grid.attach(self.status_scroll, 0, 1, 2, 1)
            else:
                self.body_grid.attach(self.core_widget, 0, 0, 1, 1)
                self.body_grid.attach(self.telemetry_scroll, 0, 1, 1, 1)
                self.body_grid.attach(self.status_scroll, 0, 2, 1, 1)
            self._layout_command_bar(mode)

        # Size continuously, not only when crossing a breakpoint. This is the
        # important part: fixed child minimums can otherwise defeat the WM's
        # usable work area even though the layout mode changed correctly.
        body_budget = max(230, height - (150 if mode in {"large", "standard"} else 185))
        if mode == "large":
            side_width = max(250, min(330, int(width * 0.22)))
            core_w = max(320, min(560, width - side_width * 2 - 80))
            core_h = max(230, min(410, body_budget - 150))
            log_min, log_max = 78, min(135, max(88, body_budget // 4))
        elif mode == "standard":
            side_width = max(220, min(285, int(width * 0.21)))
            core_w = max(280, min(460, width - side_width * 2 - 70))
            core_h = max(190, min(310, body_budget - 125))
            log_min, log_max = 62, min(105, max(72, body_budget // 5))
        elif mode == "compact":
            side_width = max(190, min(260, int(width * 0.31)))
            core_w = max(250, width - side_width - 55)
            core_h = max(170, min(260, body_budget // 2))
            log_min, log_max = 52, 78
        else:
            side_width = max(0, width - 36)
            core_w = max(220, width - 36)
            core_h = max(160, min(230, body_budget // 3))
            log_min, log_max = 48, 68

        self.telemetry_scroll.set_min_content_width(0)
        self.status_scroll.set_min_content_width(0)
        self.telemetry_scroll.set_max_content_width(side_width if mode != "narrow" else -1)
        self.status_scroll.set_max_content_width(side_width if mode in {"large", "standard"} else -1)
        self.core.set_size_request(core_w, core_h)
        self.log_scroll.set_min_content_height(log_min)
        self.log_scroll.set_max_content_height(log_max)

        show_sparklines = mode in {"large", "standard"} and height >= 700
        for spark in self.sparklines.values():
            spark.set_visible(show_sparklines)
        for label in getattr(self, "command_action_labels", []):
            label.set_visible(mode not in {"compact", "narrow"} or width >= 930)
        for button in self.command_action_buttons:
            button.set_hexpand(mode in {"compact", "narrow"})
        self.exit_button.set_hexpand(False)
        self.kill_button.set_hexpand(False)

    def _compact_action_button(self, title: str, icon: str) -> Gtk.Button:
        button = Gtk.Button()
        if not hasattr(self, "command_action_labels"):
            self.command_action_labels: list[Gtk.Label] = []
        button.add_css_class("sentinel-command-action")
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
        content.append(Gtk.Image.new_from_icon_name(icon))
        label = self._label(title, "sentinel-action-label")
        self.command_action_labels.append(label)
        content.append(label)
        button.set_child(content)
        return button

    def _action_button(self, title: str, icon: str) -> Gtk.Button:
        button = Gtk.Button()
        button.add_css_class("sentinel-action")
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        content.append(Gtk.Image.new_from_icon_name(icon))
        label = self._label(title, "sentinel-action-label")
        label.set_hexpand(True)
        content.append(label)
        content.append(Gtk.Image.new_from_icon_name("go-next-symbolic"))
        button.set_child(content)
        return button

    def _section_header(self, title: str, icon: str) -> Gtk.Widget:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.add_css_class("sentinel-section-band")
        row.append(Gtk.Image.new_from_icon_name(icon)); row.append(self._label(title, "sentinel-section-title"))
        return row

    def _panel(self, title: str, icon: str) -> Gtk.Box:
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        panel.add_css_class("sentinel-panel")
        panel.append(self._section_header(title, icon))
        return panel

    def _append_log(self, message: str, alert: bool = False) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        marker = "!" if alert else " "
        self._log_lines.append(f"{stamp} {marker}  {message}")
        if hasattr(self, "log_view"):
            self.log_view.get_buffer().set_text("\n".join(self._log_lines))

    def _notify_mode_closed(self) -> None:
        if self._close_notified: return
        self._close_notified = True
        if self.on_close_mode: self.on_close_mode()

    def _save_geometry(self) -> None:
        if self.on_geometry_changed is None:
            return
        payload: dict[str, int | bool] = {
            "maximized": bool(self.is_maximized()),
            "fullscreen": bool(self.is_fullscreen()),
        }
        if not self.is_maximized() and not self.is_fullscreen():
            payload["width"] = max(980, self.get_width())
            payload["height"] = max(620, self.get_height())
        self.on_geometry_changed(payload)

    def _on_close(self, _window: Gtk.Window) -> bool:
        self._save_geometry()
        if self.voice_controller:
            self.voice_controller.cancel_recording(); self.voice_controller.stop_speaking()
        self._notify_mode_closed(); return False

    def _on_visible_changed(self, _window: Gtk.Window, _param: object) -> None:
        if self.get_visible(): self._ever_visible = True
        elif self._ever_visible: self._notify_mode_closed()

    def _on_fullscreen_changed(self, _window: Gtk.Window, _param: object) -> None:
        return

    def _on_key_pressed(self, _controller: Gtk.EventControllerKey, keyval: int, _keycode: int, _state: Gdk.ModifierType) -> bool:
        if keyval == Gdk.KEY_Escape:
            if self.is_fullscreen():
                self.unfullscreen()
            else:
                self.close()
            return True
        if keyval == Gdk.KEY_F11:
            self.unfullscreen() if self.is_fullscreen() else self.fullscreen()
            return True
        return False

    def _kill_agent(self) -> None:
        self.on_kill_agent(); self._append_log("Agent locked by operator.", alert=True); self._refresh()

    def _animate(self) -> bool:
        if not self.get_visible(): return False
        if self.motion_enabled: self.core.advance(time.monotonic() - self._animation_started)
        return True

    def _tick_clock(self) -> bool:
        if not self.get_visible(): return False
        self.clock_label.set_label(datetime.now().strftime("%H:%M:%S"))
        snapshot = self.snapshot_provider()
        if snapshot is not None: self.header_uptime.set_label(f"UPTIME: {format_uptime(snapshot.uptime_seconds)}")
        return True

    def _refresh(self) -> bool:
        if not self.get_visible(): return False
        snapshot = self.snapshot_provider(); permission = self.permission_provider(); pending = self.pending_plan_provider()
        permission_label = PERMISSION_LABELS.get(permission, permission.title())
        self.pending_big.set_label(str(pending)); self.approval_label.set_label("No pending actions" if pending == 0 else f"{pending} supervised action{'s' if pending != 1 else ''} waiting")
        if hasattr(self, "command_approvals"):
            self.command_approvals.set_label(f"APPROVAL QUEUE {pending}")
        self.status_values["mode"].set_label("Locked" if permission == "locked" else "Observing")
        self.status_values["confidence"].set_label("High" if snapshot is not None else "Waiting")
        self.status_values["permission"].set_label(permission_label)
        can_observe = permission != "locked"
        for key in ("observe", "diagnose", "recommend"):
            self.permission_rows[key].set_label("✓" if can_observe else "LOCKED")
        self.permission_rows["execute"].set_label("Requires Approval")
        self.permission_rows["high"].set_label("Requires Approval")
        if snapshot is None:
            self.status_values["health"].set_label("Initializing"); self.status_values["threat"].set_label("Unknown")
            return True

        mem = snapshot.memory_used / snapshot.memory_total * 100 if snapshot.memory_total else 0.0
        disk = snapshot.root_used / snapshot.root_total * 100 if snapshot.root_total else 0.0
        temp = snapshot.temperature_c
        gpu = snapshot.gpu
        self.metric_labels["cpu"].set_label(f"{snapshot.cpu_percent:.0f}%")
        self.metric_sub_labels["cpu"].set_label(f"Load {snapshot.load_average[0]:.2f}")
        self.metric_labels["memory"].set_label(f"{mem:.0f}%")
        self.metric_sub_labels["memory"].set_label(f"{format_bytes(snapshot.memory_used)} / {format_bytes(snapshot.memory_total)}")
        self.metric_labels["disk"].set_label(f"{disk:.0f}%")
        self.metric_sub_labels["disk"].set_label(f"{format_bytes(snapshot.root_used)} / {format_bytes(snapshot.root_total)}")
        self.metric_labels["network"].set_label(f"↓ {format_rate(snapshot.network_rx_rate)}")
        self.metric_sub_labels["network"].set_label(f"↑ {format_rate(snapshot.network_tx_rate)}")
        self.metric_labels["temperature"].set_label(f"CPU  {temp:.0f}°C" if temp is not None else "CPU  --")
        gpu_temp = f"GPU  {gpu.temperature_c:.0f}°C" if gpu.available and gpu.temperature_c is not None else "GPU  --"
        self.metric_sub_labels["temperature"].set_label(gpu_temp)
        self.metric_labels["uptime"].set_label(format_uptime(snapshot.uptime_seconds))
        self.sparklines["cpu"].push(snapshot.cpu_percent, 100)
        self.sparklines["memory"].push(mem, 100)
        self.sparklines["disk"].push(disk, 100)
        self.sparklines["network"].push(snapshot.network_rx_rate + snapshot.network_tx_rate)
        self.sparklines["temperature"].push(temp or 0, 110)

        alert = "healthy"
        if temp is not None and temp >= 90: alert = "critical"
        elif snapshot.cpu_percent >= 95 or mem >= 95 or disk >= 95: alert = "warning"
        elif snapshot.cpu_percent >= 80 or mem >= 85 or disk >= 90: alert = "attention"
        health_fraction = max(0.18, min(0.98, 1.0 - max(snapshot.cpu_percent, mem, disk) / 140.0))
        self.core.set_state(health_fraction, alert, self.voice_state if self.voice_state != "idle" else "observing")
        health_text = {"healthy": "Optimal", "attention": "Attention", "warning": "Warning", "critical": "Critical"}[alert]
        threat = "None" if alert == "healthy" else ("Elevated" if alert == "attention" else "High")
        self.status_values["health"].set_label(health_text); self.status_values["threat"].set_label(threat)
        if hasattr(self, "command_state"):
            self.command_state.set_label("● ALL SYSTEMS NOMINAL" if alert == "healthy" else f"● SYSTEM {health_text.upper()}")

        top = max(snapshot.processes, key=lambda p: p.cpu_percent, default=None)
        signature = f"{round(snapshot.cpu_percent)}:{round(mem)}:{round(disk)}:{round(temp or -1)}:{top.name if top else ''}"
        if signature != self._last_snapshot_signature:
            self._last_snapshot_signature = signature
            self._append_log(f"Telemetry refreshed. CPU {snapshot.cpu_percent:.0f}%, memory {mem:.0f}%, storage {disk:.0f}%.", alert != "healthy")
        if alert != self._last_alert:
            self._append_log(f"System state changed to {health_text}.", alert != "healthy"); self._last_alert = alert
        self._generate_briefing(force=False)
        return True

    def _voice_availability_text(self) -> str:
        if self.voice_controller is None:
            return "Voice is disabled in Preferences."
        caps = self.voice_controller.capabilities
        if caps.stt_ready:
            return f"Offline recognition ready ({caps.stt_backend}); microphone activates only while recording."
        return caps.detail or "Configure an offline speech-recognition model in Preferences."

    def _set_voice_state(self, state: str, text: str) -> None:
        self.voice_state = state
        labels = {"idle": "OBSERVING", "listening": "LISTENING", "thinking": "THINKING", "speaking": "SPEAKING"}
        self.observing_label.set_label(f"• {labels.get(state, state.upper())}")
        if hasattr(self, "voice_text"): self.voice_text.set_label(text)
        if hasattr(self, "voice_privacy_label"):
            self.voice_privacy_label.set_label("MICROPHONE ACTIVE • PUSH-TO-TALK ONLY" if state == "listening" else "NO MICROPHONE ACTIVE • MICROPHONE OFF • PUSH-TO-TALK ONLY")
        if hasattr(self, "command_state") and state != "idle":
            self.command_state.set_label(f"● {labels.get(state, state.upper())}")

    def _toggle_voice(self, _button: Gtk.Button) -> None:
        if self.voice_controller is None or self.on_voice_request is None:
            return
        if not self.voice_controller.recording:
            try:
                self.voice_controller.start_recording()
            except RuntimeError as exc:
                self._append_log(str(exc), alert=True); self.voice_text.set_label(str(exc)); return
            self._set_voice_state("listening", "Listening locally. Press again to stop and transcribe.")
            self.voice_button.set_label("Stop & Transcribe")
            self._append_log("Push-to-talk microphone activated.")
            return
        self.voice_button.set_sensitive(False)
        self._set_voice_state("thinking", "Transcribing offline…")
        def worker() -> None:
            try: text = self.voice_controller.stop_and_transcribe()
            except Exception as exc: GLib.idle_add(self._voice_failed, str(exc)); return
            GLib.idle_add(self._voice_transcribed, text)
        import threading
        threading.Thread(target=worker, daemon=True, name="sentrypulse-stt").start()

    def _voice_failed(self, message: str) -> bool:
        self.voice_button.set_sensitive(True); self.voice_button.set_label("Push to Talk")
        self._set_voice_state("idle", message); self._append_log(f"Voice request failed: {message}", alert=True)
        if self.voice_controller and self.speak_briefings and self.voice_controller.capabilities.tts_ready:
            spoken = f"Voice request failed. {message}"
            self._set_voice_state("speaking", "Speaking the voice error locally. Microphone remains off.")
            self.voice_controller.speak_async(spoken, lambda error: GLib.idle_add(self._speech_finished, error))
        return False

    def _voice_transcribed(self, text: str) -> bool:
        self.voice_button.set_label("Push to Talk")
        self._set_voice_state("thinking", f"Heard: {text}")
        self._append_log(f"Operator: {text}")
        assert self.on_voice_request is not None
        # The UI request handler already marshals completion back to GTK. Passing
        # the methods directly avoids a second idle callback that could swallow
        # the speech handoff on some GLib versions.
        self.on_voice_request(text, self._voice_answered, self._voice_failed)
        return False

    def _voice_answered(self, answer: str) -> bool:
        self.voice_button.set_sensitive(True)
        concise = " ".join(answer.split())
        self._append_log(f"Sentinel: {concise[:260]}" + ("…" if len(concise) > 260 else ""))
        if self.voice_controller and self.speak_briefings and self.voice_controller.capabilities.tts_ready:
            self._set_voice_state("speaking", "Speaking locally. Microphone remains off.")
            self.voice_controller.speak_async(concise, lambda error: GLib.idle_add(self._speech_finished, error))
        else:
            self._set_voice_state("idle", "Answer generated locally. Speech output is off or unavailable.")
        return False

    def _speech_finished(self, error: str | None) -> bool:
        self._set_voice_state("idle", error or "Ready for push-to-talk.")
        if error: self._append_log(f"Speech output failed: {error}", alert=True)
        return False

    def _generate_briefing(self, force: bool) -> None:
        snapshot = self.snapshot_provider()
        if snapshot is None:
            self._append_log("Live telemetry is not available yet.", alert=True); return
        mem = snapshot.memory_used / snapshot.memory_total * 100 if snapshot.memory_total else 0.0
        disk = snapshot.root_used / snapshot.root_total * 100 if snapshot.root_total else 0.0
        busiest = sorted(snapshot.processes, key=lambda p: (p.cpu_percent, p.memory_bytes), reverse=True)[:1]
        busy = f"{busiest[0].name} at {busiest[0].cpu_percent:.1f}% CPU" if busiest else "no dominant process"
        briefing = f"Briefing: CPU {snapshot.cpu_percent:.1f} percent, memory {mem:.1f} percent, storage {disk:.1f} percent; {busy}."
        self._append_log(briefing)
        if force and self.voice_controller and self.speak_briefings and self.voice_controller.capabilities.tts_ready:
            self._set_voice_state("speaking", "Speaking system briefing locally.")
            self.voice_controller.speak_async(briefing, lambda error: GLib.idle_add(self._speech_finished, error))
