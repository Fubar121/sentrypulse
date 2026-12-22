# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from sentrypulse.actions import action_catalog
from sentrypulse.live_monitor import LiveMonitorCollector, format_bytes, format_rate
from sentrypulse.policy import AIControlPolicy


def test_live_monitor_route_is_internal_and_available() -> None:
    spec = action_catalog()["performance.live-monitor"]
    available, preview = AIControlPolicy.command_preview(spec)
    assert spec.kind == "route"
    assert spec.route == "monitor"
    assert available is True
    assert "monitor" in preview.lower()


def test_live_monitor_collects_real_procfs_snapshot() -> None:
    collector = LiveMonitorCollector()
    collector.sample()
    time.sleep(0.01)
    snapshot = collector.sample()
    assert snapshot.memory_total >= snapshot.memory_used >= 0
    assert snapshot.root_total >= snapshot.root_used >= 0
    assert snapshot.cpu_percent >= 0
    assert isinstance(snapshot.processes, list)


def test_byte_and_rate_formatting() -> None:
    assert format_bytes(1024) == "1.0 KiB"
    assert format_rate(1024) == "1.0 KiB/s"


def test_ui_contains_direct_recommendation_controls_and_about() -> None:
    pkg = Path(__file__).parents[1] / "src" / "sentrypulse"
    source = (pkg / "ui.py").read_text()
    ai_source = (pkg / "ui_ai_control.py").read_text()
    dialogs_source = (pkg / "ui_dialogs.py").read_text()
    assert 'label="Suggested controls"' in source
    assert 'primary_label = "Install"' in ai_source
    assert 'label="Ignore"' in source
    assert 'label="Build full plan"' in source
    assert 'def _show_about' in dialogs_source
    assert 'def _check_application_update' in dialogs_source


def test_live_monitor_is_a_top_level_page() -> None:
    pkg = Path(__file__).parents[1] / "src" / "sentrypulse"
    source = (pkg / "ui.py").read_text()
    live_source = (pkg / "ui_live_monitor.py").read_text()
    assert '("monitor", "Live Monitor", "utilities-system-monitor-symbolic")' in source
    assert 'self.stack.add_named(self._live_monitor_page(), "monitor")' in source
    assert 'def _live_monitor_page' in live_source
