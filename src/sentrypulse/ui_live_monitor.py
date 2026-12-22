# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

from concurrent.futures import Future
from datetime import datetime

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk, Pango  # noqa: E402

from .actions import ActionSpec, process_action_spec, service_action_spec
from .ai_control import ProposedAction
from .history import ThresholdEvent
from .live_monitor import LiveSnapshot, ProcessSample, format_bytes, format_rate, format_uptime
from .policy import RISK_LABELS
from .service_monitor import ServiceSample, service_details_command, service_logs_command
from .util import REPORT_DIR, atomic_write_text
from .widgets import HistoryChart


class LiveMonitorMixin:
    """Live Monitor, Processes, Services, History charts and threshold alerts."""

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

