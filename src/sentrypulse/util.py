# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

APP_DIR_NAME = "sentrypulse"
LEGACY_APP_DIR_NAME = "zorin-mission-control"
HOME = Path.home()
XDG_CONFIG_ROOT = Path(os.environ.get("XDG_CONFIG_HOME", HOME / ".config"))
XDG_STATE_ROOT = Path(os.environ.get("XDG_STATE_HOME", HOME / ".local/state"))
XDG_CACHE_ROOT = Path(os.environ.get("XDG_CACHE_HOME", HOME / ".cache"))
CONFIG_DIR = XDG_CONFIG_ROOT / APP_DIR_NAME
STATE_DIR = XDG_STATE_ROOT / APP_DIR_NAME
CACHE_DIR = XDG_CACHE_ROOT / APP_DIR_NAME
REPORT_DIR = HOME / "Documents" / "SentryPulse Reports"
LEGACY_CONFIG_DIR = XDG_CONFIG_ROOT / LEGACY_APP_DIR_NAME
LEGACY_STATE_DIR = XDG_STATE_ROOT / LEGACY_APP_DIR_NAME
LEGACY_CACHE_DIR = XDG_CACHE_ROOT / LEGACY_APP_DIR_NAME


def now_iso(timespec: str = "seconds") -> str:
    return datetime.now().astimezone().isoformat(timespec=timespec)


def run_command(
    args: list[str],
    *,
    timeout: float = 8.0,
    env: dict[str, str] | None = None,
) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env={**os.environ, "LC_ALL": "C", **(env or {})},
        )
    except FileNotFoundError:
        return 127, f"Command not found: {args[0] if args else '(empty command)'}"
    except subprocess.TimeoutExpired:
        return 124, f"Command timed out after {timeout:g} seconds"
    except OSError as exc:
        return 126, str(exc)
    output = (proc.stdout or "").strip()
    error = (proc.stderr or "").strip()
    if error:
        output = f"{output}\n{error}".strip()
    return proc.returncode, output


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def path_age_seconds(path: Path) -> int | None:
    try:
        return max(0, int(time.time() - path.stat().st_mtime))
    except OSError:
        return None


def human_age(path: Path) -> str:
    seconds = path_age_seconds(path)
    if seconds is None:
        return "never"
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return f"{days}d {hours}h ago"
    if hours:
        return f"{hours}h {minutes}m ago"
    if minutes:
        return f"{minutes}m ago"
    return "just now"


def load_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return default


def atomic_write_text(path: Path, text: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_name, mode)
        os.replace(temp_name, path)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass


def save_json(path: Path, data: Any, mode: int = 0o600) -> None:
    atomic_write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n", mode=mode)


def _copy_legacy_tree(source: Path, destination: Path) -> bool:
    """Copy legacy user data without deleting it, keeping rollback possible."""
    if not source.exists():
        return False
    destination.mkdir(parents=True, exist_ok=True)
    copied = False
    for item in source.iterdir():
        target = destination / item.name
        if target.exists():
            continue
        try:
            if item.is_dir():
                shutil.copytree(item, target)
            else:
                shutil.copy2(item, target)
            copied = True
        except OSError:
            continue
    return copied


def migrate_legacy_user_data() -> bool:
    """Import pre-rename settings and state on first SentryPulse launch.

    The old directories are intentionally left in place so a package rollback does
    not discard preferences or the AI audit trail.
    """
    marker_path = CONFIG_DIR / ".migrated-from-zorin-mission-control"
    if marker_path.exists():
        return False

    migrated = False
    migrated |= _copy_legacy_tree(LEGACY_CONFIG_DIR, CONFIG_DIR)
    migrated |= _copy_legacy_tree(LEGACY_STATE_DIR, STATE_DIR)
    migrated |= _copy_legacy_tree(LEGACY_CACHE_DIR, CACHE_DIR)

    legacy_autostart = XDG_CONFIG_ROOT / "autostart" / "zorin-mission-control-health.desktop"
    current_autostart = XDG_CONFIG_ROOT / "autostart" / "sentrypulse-health.desktop"
    if legacy_autostart.exists() and not current_autostart.exists():
        try:
            text = legacy_autostart.read_text(encoding="utf-8", errors="replace")
            text = text.replace("Zorin Mission Control", "SentryPulse")
            text = text.replace("zorin-mission-control-health", "sentrypulse-health")
            text = text.replace("com.zorinmissioncontrol.app", "io.sentrypulse.app")
            atomic_write_text(current_autostart, text, mode=0o644)
            disabled = legacy_autostart.with_name(legacy_autostart.name + ".disabled-by-sentrypulse")
            suffix = 1
            while disabled.exists():
                disabled = legacy_autostart.with_name(
                    legacy_autostart.name + f".disabled-by-sentrypulse-{suffix}"
                )
                suffix += 1
            legacy_autostart.rename(disabled)
            migrated = True
        except OSError:
            pass

    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        marker_path,
        "SentryPulse imported legacy user settings and state.\n" if migrated else "No legacy user data was found.\n",
        mode=0o600,
    )
    return migrated


def command_exists(command: str) -> bool:
    from shutil import which

    return which(command) is not None


def first_existing_command(names: Iterable[str]) -> str | None:
    from shutil import which

    for name in names:
        candidate = HOME / ".local/bin" / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
        found = which(name)
        if found:
            return found
    return None
