# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from unittest.mock import patch

from sentrypulse.actions import process_action_spec, service_action_spec
from sentrypulse.ai_control import AIControlEngine
from sentrypulse.live_monitor import ProcessSample, live_snapshot_context, LiveMonitorCollector
from sentrypulse.policy import AIControlPolicy
from sentrypulse.service_monitor import ServiceCollector, ServiceSample, service_command, valid_service_unit


def _start_ticks(pid: int) -> int:
    text = Path(f"/proc/{pid}/stat").read_text()
    fields = text[text.rfind(")") + 2 :].split()
    return int(fields[19])


def test_process_action_is_identity_bound_and_supervised() -> None:
    process = ProcessSample(
        pid=4321,
        name="example",
        user="tester",
        uid=os.getuid(),
        cpu_percent=12.5,
        memory_bytes=4096,
        threads=2,
        start_ticks=98765,
        command="example --work",
    )
    spec = process_action_spec(process, "TERM")
    command = spec.command_factory()
    assert command is not None
    assert command[0] == "/usr/lib/sentrypulse/sentrypulse-control-helper"
    assert command[-2:] == ["--signal", "TERM"]
    assert "98765" in command
    assert AIControlPolicy.risk_for(spec) == "medium"


def test_force_stop_is_high_risk() -> None:
    process = ProcessSample(4321, "example", "tester", os.getuid(), 0, 0, 1, 98765)
    spec = process_action_spec(process, "KILL")
    assert AIControlPolicy.risk_for(spec) == "high"
    assert "Force stop" in spec.label


def test_control_helper_rechecks_process_identity_before_signal() -> None:
    helper = Path(__file__).parents[1] / "bin" / "sentrypulse-control-helper"
    process = subprocess.Popen(["sleep", "30"])
    try:
        ticks = _start_ticks(process.pid)
        wrong = subprocess.run(
            [str(helper), "process", "--pid", str(process.pid), "--start-ticks", str(ticks + 1), "--signal", "TERM"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        assert wrong.returncode == 2
        assert process.poll() is None

        correct = subprocess.run(
            [str(helper), "process", "--pid", str(process.pid), "--start-ticks", str(ticks), "--signal", "TERM"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        assert correct.returncode == 0
        process.wait(timeout=5)
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)


def test_service_units_and_commands_are_narrowly_validated() -> None:
    assert valid_service_unit("opensnitch.service")
    assert valid_service_unit("example@worker.service")
    assert not valid_service_unit("../../bad.service")
    assert not valid_service_unit("bad;touch.service")
    assert service_command("system", "restart", "opensnitch.service") == [
        "pkexec",
        "/usr/lib/sentrypulse/sentrypulse-control-helper",
        "service",
        "--scope",
        "system",
        "--operation",
        "restart",
        "--unit",
        "opensnitch.service",
    ]
    assert service_command("system", "shell", "opensnitch.service") is None


def test_service_collector_separates_running_and_startup_state() -> None:
    def fake_run(command: list[str], timeout: float = 0, env=None):
        joined = " ".join(command)
        if "--user" in command:
            return 0, ""
        if "list-unit-files" in joined:
            return 0, "alpha.service enabled enabled\nbeta.service disabled enabled\n"
        return 0, (
            "alpha.service loaded active running Alpha worker\n"
            "beta.service loaded inactive dead Beta worker\n"
        )

    with patch("sentrypulse.service_monitor.run_command", side_effect=fake_run):
        services = ServiceCollector().sample()
    alpha = next(item for item in services if item.unit == "alpha.service")
    beta = next(item for item in services if item.unit == "beta.service")
    assert alpha.active_state == "active"
    assert alpha.unit_file_state == "enabled"
    assert beta.active_state == "inactive"
    assert beta.unit_file_state == "disabled"


def test_runtime_service_action_uses_same_ai_policy() -> None:
    service = ServiceSample("demo.service", "Demo", "loaded", "active", "running", "enabled", "system")
    spec = service_action_spec(service, "stop")
    catalog = {spec.id: spec}
    proposal = AIControlEngine(catalog).proposal_for_action(spec, "Selected from current service state.")
    assert proposal.action_id == spec.id
    assert proposal.risk == "high"
    assert proposal.privileged is True
    assert AIControlPolicy().can_execute("recommend", spec, catalog).allowed is False


def test_live_context_contains_compact_process_evidence() -> None:
    collector = LiveMonitorCollector()
    collector.sample()
    time.sleep(0.01)
    context = live_snapshot_context(collector.sample())
    assert "cpu_percent" in context
    assert "memory" in context
    assert "busiest_processes" in context
    assert "gpu" in context
    assert isinstance(context["busiest_processes"], list)


def test_ui_exposes_process_and_service_controls() -> None:
    pkg = Path(__file__).parents[1] / "src" / "sentrypulse"
    live_source = (pkg / "ui_live_monitor.py").read_text()
    dialogs_source = (pkg / "ui_dialogs.py").read_text()
    assert '("services", "Services", services_scroll)' in live_source
    assert "def _request_process_action" in live_source
    assert "def _show_service_control" in live_source
    assert "def _queue_runtime_action" in live_source
    assert '"Include Live Monitor evidence"' in dialogs_source
