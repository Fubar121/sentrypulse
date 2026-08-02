# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import argparse
import shutil
import subprocess
import time
from pathlib import Path

from .health import collect_health, snapshot_to_json
from .reports import export_diagnostic_bundle, export_report, human_report
from .settings import SettingsStore
from .util import STATE_DIR, atomic_write_text


def _write_snapshot(payload: str) -> None:
    atomic_write_text(STATE_DIR / "last-health.json", payload + ("\n" if not payload.endswith("\n") else ""), mode=0o600)


def _notify(title: str, body: str, *, critical: bool, settings: SettingsStore) -> None:
    sound_enabled = bool(settings.get("notification_sounds", True))
    if critical and sound_enabled and shutil.which("canberra-gtk-play"):
        subprocess.Popen(
            ["canberra-gtk-play", "--id=dialog-warning", "--description=SentryPulse warning"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    if shutil.which("notify-send"):
        subprocess.run(
            [
                "notify-send",
                "--app-name=SentryPulse",
                f"--urgency={'critical' if critical else 'normal'}",
                "--icon=io.sentrypulse.app",
                title,
                body,
            ],
            check=False,
            timeout=10,
        )


def _summary(snapshot) -> tuple[str, str, bool]:
    if not snapshot.issues:
        backup = snapshot.results.get("backup")
        firewall = snapshot.results.get("firewall")
        facts = [
            f"Score {snapshot.score}/100",
            f"Backup {backup.value.lower()}" if backup else "Backup checked",
            f"Firewall {firewall.value.lower()}" if firewall else "Firewall checked",
        ]
        if snapshot.notices:
            facts.append(f"{len(snapshot.notices)} notice{'s' if len(snapshot.notices) != 1 else ''}")
        else:
            facts.append("0 warnings")
        return "System check complete", "Everything important looks healthy.\n" + " • ".join(facts), False

    count = len(snapshot.issues)
    title = f"System check found {count} item{'s' if count != 1 else ''}"
    visible = snapshot.issues[:3]
    body = "\n".join(f"• {item}" for item in visible)
    if count > len(visible):
        body += f"\n• {count - len(visible)} more in SentryPulse"
    return title, body, snapshot.overall_status == "critical"


def main() -> int:
    parser = argparse.ArgumentParser(description="SentryPulse health and reporting utility")
    parser.add_argument("--json", action="store_true", help="Print complete structured health JSON")
    parser.add_argument("--summary", action="store_true", help="Print a human-readable report")
    parser.add_argument("--notify", action="store_true", help="Send a concise grouped desktop notification")
    parser.add_argument("--startup", action="store_true", help="Wait briefly for the desktop session before checking")
    parser.add_argument("--export", metavar="PATH", help="Export text and JSON reports using PATH as the filename base")
    parser.add_argument("--bundle", action="store_true", help="Create a privacy-conscious diagnostic ZIP bundle")
    args = parser.parse_args()

    if args.startup:
        time.sleep(25)

    settings = SettingsStore()
    snapshot = collect_health(
        check_backups=bool(settings.get("check_backups", True)),
        check_os_updates=bool(settings.get("check_os_updates", True)),
        check_flatpak_updates=bool(settings.get("check_flatpak_updates", True)),
        check_firmware_updates=bool(settings.get("check_firmware_updates", True)),
    )
    payload = snapshot_to_json(snapshot)
    _write_snapshot(payload)

    printed = False
    if args.json:
        print(payload)
        printed = True
    if args.summary:
        print(human_report(snapshot), end="")
        printed = True
    if args.export:
        text_path, json_path = export_report(snapshot, Path(args.export).expanduser())
        print(text_path)
        print(json_path)
        printed = True
    if args.bundle:
        print(export_diagnostic_bundle(snapshot))
        printed = True
    if args.notify:
        title, body, critical = _summary(snapshot)
        if not (settings.get("quiet_healthy_notifications", False) and not snapshot.issues):
            _notify(title, body, critical=critical, settings=settings)
    if not any((args.json, args.summary, args.notify, args.export, args.bundle)):
        print(payload)
        printed = True

    return 1 if snapshot.issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
