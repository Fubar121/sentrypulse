# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import json
import platform
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from .health import snapshot_to_dict
from .models import HealthSnapshot
from .util import REPORT_DIR, STATE_DIR, atomic_write_text, read_text, run_command


def _safe_command(args: list[str], timeout: float = 10) -> str:
    _code, output = run_command(args, timeout=timeout)
    return output


def human_report(snapshot: HealthSnapshot) -> str:
    lines = [
        "SENTRYPULSE DIAGNOSTIC REPORT",
        "=" * 41,
        f"Generated: {snapshot.checked_at}",
        f"Health score: {snapshot.score}/100",
        f"Overall status: {snapshot.overall_status}",
        f"Host: {platform.node()}",
        f"Platform: {platform.platform()}",
        f"Kernel: {platform.release()}",
        "",
        "CHECK RESULTS",
        "-------------",
    ]
    for item in snapshot.results.values():
        lines.extend([
            f"[{item.status.upper()}] {item.title}",
            f"  Value: {item.value}",
            f"  Detail: {item.detail}",
            f"  Suggested action: {item.action_hint or 'None'}",
            "",
        ])
    if snapshot.issues:
        lines.extend(["ISSUES", "------", *[f"- {issue}" for issue in snapshot.issues], ""])
    if snapshot.notices:
        lines.extend(["NOTICES", "-------", *[f"- {notice}" for notice in snapshot.notices], ""])
    return "\n".join(lines).rstrip() + "\n"


def export_report(snapshot: HealthSnapshot, destination: Path | None = None) -> tuple[Path, Path]:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base = destination or REPORT_DIR / f"sentrypulse-report-{stamp}"
    text_path = base.with_suffix(".txt")
    json_path = base.with_suffix(".json")
    atomic_write_text(text_path, human_report(snapshot), mode=0o600)
    atomic_write_text(json_path, json.dumps(snapshot_to_dict(snapshot), indent=2) + "\n", mode=0o600)
    return text_path, json_path


def export_diagnostic_bundle(
    snapshot: HealthSnapshot,
    *,
    live_snapshot: dict[str, Any] | None = None,
    live_history_csv: str = "",
    process_history_csv: str = "",
    health_changes_text: str = "",
) -> Path:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    work = REPORT_DIR / f"bundle-{stamp}"
    work.mkdir(parents=True, exist_ok=True)
    text_path, json_path = export_report(snapshot, work / "health-report")

    sections = {
        "failed-system-units.txt": _safe_command(["systemctl", "--failed", "--no-pager", "--plain"]),
        "failed-user-units.txt": _safe_command(["systemctl", "--user", "--failed", "--no-pager", "--plain"]),
        "timers.txt": _safe_command(["systemctl", "list-timers", "--all", "--no-pager"]),
        "user-timers.txt": _safe_command(["systemctl", "--user", "list-timers", "--all", "--no-pager"]),
        "kernel.txt": _safe_command(["uname", "-a"]),
        "os-release.txt": read_text(Path("/etc/os-release")),
        "disk-usage.txt": _safe_command(["df", "-hT"]),
        "memory.txt": _safe_command(["free", "-h"]),
        "network.txt": _safe_command(["ip", "-brief", "address"]),
        "recent-errors.txt": _safe_command(["journalctl", "-p", "3", "-b", "--no-pager", "-n", "150"], timeout=15),
    }
    for filename, content in sections.items():
        atomic_write_text(work / filename, content + ("\n" if content and not content.endswith("\n") else ""), mode=0o600)

    state_health = STATE_DIR / "last-health.json"
    if state_health.exists():
        atomic_write_text(work / "previous-health.json", read_text(state_health) + "\n", mode=0o600)
    if live_snapshot is not None:
        atomic_write_text(work / "live-monitor.json", json.dumps(live_snapshot, indent=2) + "\n", mode=0o600)
    if live_history_csv:
        atomic_write_text(work / "live-history.csv", live_history_csv, mode=0o600)
    if process_history_csv:
        atomic_write_text(work / "process-history.csv", process_history_csv, mode=0o600)
    if health_changes_text:
        atomic_write_text(work / "health-changes.txt", health_changes_text, mode=0o600)

    zip_path = REPORT_DIR / f"sentrypulse-diagnostics-{stamp}.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(work.iterdir()):
            archive.write(path, arcname=path.name)
    for path in work.iterdir():
        path.unlink()
    work.rmdir()
    return zip_path
