# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import patch

from sentrypulse.changes import compare_health_snapshots, render_health_changes
from sentrypulse.history import MetricHistory, ProcessHistoryTracker, ThresholdMonitor
from sentrypulse.live_monitor import GPUStats, LiveMonitorCollector, ProcessSample


def _snapshot():
    collector = LiveMonitorCollector()
    collector.sample()
    time.sleep(0.01)
    return collector.sample()


def test_metric_and_process_history_are_bounded_and_exportable() -> None:
    snapshot = _snapshot()
    metrics = MetricHistory(max_points=30)
    metrics.add(snapshot)
    assert metrics.series("cpu_percent")
    assert "cpu_percent" in metrics.summary()
    assert "cpu_percent" in metrics.to_csv().splitlines()[0]

    tracker = ProcessHistoryTracker(max_points=10)
    process = ProcessSample(4321, "demo", "tester", 1000, 12.0, 4096, 2, 9988)
    tracker.update([process], snapshot.sampled_at)
    summary = tracker.summary_for(process)
    assert summary is not None
    assert summary.peak_cpu == 12.0
    assert "peak_cpu_percent" in tracker.to_csv().splitlines()[0]


def test_threshold_monitor_requires_sustained_crossing_and_recovers() -> None:
    snapshot = _snapshot()
    snapshot.cpu_percent = 95.0
    monitor = ThresholdMonitor(sustain_samples=3)
    thresholds = {
        "cpu_percent": 90,
        "memory_percent": 100,
        "temperature_c": 200,
        "gpu_percent": 100,
        "gpu_temperature_c": 200,
        "disk_free_percent": 0,
    }
    assert monitor.evaluate(snapshot, thresholds) == []
    assert monitor.evaluate(snapshot, thresholds) == []
    events = monitor.evaluate(snapshot, thresholds)
    assert [event.key for event in events] == ["cpu"]
    assert monitor.active_keys == ("cpu",)
    snapshot.cpu_percent = 20.0
    recovery = monitor.evaluate(snapshot, thresholds)
    assert recovery and recovery[0].state == "recovered"


def test_gpu_nvidia_smi_parser() -> None:
    output = "Example GPU, 44, 512, 8192, 61, 82.5"
    with patch("sentrypulse.live_monitor.shutil.which", return_value="/usr/bin/nvidia-smi"), patch(
        "sentrypulse.live_monitor.run_command", return_value=(0, output)
    ):
        gpu = LiveMonitorCollector._read_gpu()
    assert gpu == GPUStats(True, "Example GPU", "NVIDIA", 44.0, 512 * 1024 * 1024, 8192 * 1024 * 1024, 61.0, 82.5, "nvidia-smi")


def test_health_comparison_reports_observed_improvement() -> None:
    previous = {
        "score": 80,
        "results": {"service": {"title": "Service", "status": "warning", "value": "Failed", "detail": "Unit failed"}},
    }
    current = {
        "score": 95,
        "results": {"service": {"title": "Service", "status": "healthy", "value": "Active", "detail": "Unit running"}},
    }
    changes = compare_health_snapshots(previous, current)
    assert changes[0].key == "health_score"
    assert any(item.key == "service" and item.kind == "improved" for item in changes)
    assert "IMPROVED" in render_health_changes(changes)


def test_ui_removes_duplicate_header_update_and_exposes_history() -> None:
    pkg = Path(__file__).parents[1] / "src" / "sentrypulse"
    ui_source = (pkg / "ui.py").read_text()
    live_source = (pkg / "ui_live_monitor.py").read_text()
    dialogs_source = (pkg / "ui_dialogs.py").read_text()
    header = ui_source[ui_source.index("def _build_header"):ui_source.index("def _build_navigation")]
    assert "Check for SentryPulse updates" not in header
    assert 'about.set_tooltip_text("About, release notes and SentryPulse updates")' in header
    assert '("history", "History & alerts", history_scroll)' in live_source
    assert 'label="What changed?"' in ui_source
    assert 'stack.add_titled(monitor_scroll, "monitor", "Live Monitor")' in dialogs_source
