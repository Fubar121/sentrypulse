# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import glob
import json
import os
import platform
import shutil
from pathlib import Path
from typing import Callable, Iterable

from .models import CheckResult, HealthSnapshot
from .platform_support import detect_phone_integration
from .util import HOME, human_age, path_age_seconds, read_text, run_command

BACKUP_CONFIG = HOME / ".config" / "restic-home-backup"
BACKUP_STATE = HOME / ".local" / "state" / "restic-home-backup"


def _result(
    key: str,
    title: str,
    status: str,
    value: str,
    detail: str,
    severity: int = 0,
    action_hint: str = "",
    category: str = "system",
    **metadata,
) -> CheckResult:
    return CheckResult(key, title, status, value, detail, severity, action_hint, category, metadata)


def _systemctl_active(unit: str, *, user: bool = False) -> bool:
    args = ["systemctl"]
    if user:
        args.append("--user")
    args.extend(["is-active", "--quiet", unit])
    code, _ = run_command(args, timeout=4)
    return code == 0


def _systemctl_enabled(unit: str, *, user: bool = False) -> bool:
    args = ["systemctl"]
    if user:
        args.append("--user")
    args.extend(["is-enabled", "--quiet", unit])
    code, _ = run_command(args, timeout=4)
    return code == 0


def _systemctl_unit_exists(unit: str, *, user: bool = False) -> bool:
    args = ["systemctl"]
    if user:
        args.append("--user")
    args.extend(["show", unit, "--property=LoadState", "--value"])
    code, output = run_command(args, timeout=4)
    return code == 0 and output.strip() not in {"", "not-found"}


def _package_installed(name: str) -> bool:
    code, output = run_command(["dpkg-query", "-W", "-f=${Status}", name], timeout=4)
    return code == 0 and "install ok installed" in output


def _check_apparmor() -> CheckResult:
    lsm = [name.strip() for name in read_text(Path("/sys/kernel/security/lsm")).split(",")]
    active = "apparmor" in lsm
    service = _systemctl_active("apparmor.service")
    if active and service:
        return _result("apparmor", "AppArmor", "healthy", "Enforcing", "Kernel confinement and policy service are active", category="security")
    if active:
        return _result("apparmor", "AppArmor", "attention", "Kernel active", "AppArmor is loaded, but its service state could not be confirmed", 1, category="security")
    return _result("apparmor", "AppArmor", "critical", "Inactive", "AppArmor is not present in the active Linux security modules", 3, "Review boot security settings", "security")


def _check_firewall() -> CheckResult:
    enabled = "ENABLED=yes" in read_text(Path("/etc/ufw/ufw.conf"))
    if enabled:
        return _result("firewall", "Firewall", "healthy", "Active", "UFW incoming protection is enabled", category="security")
    if not _package_installed("ufw"):
        return _result("firewall", "Firewall", "critical", "Not installed", "UFW is not installed", 3, "Install UFW", "security")
    return _result("firewall", "Firewall", "warning", "Disabled", "UFW is installed but not enabled", 2, "Enable firewall", "security")


def _latest_clamav_db() -> Path | None:
    candidates: list[Path] = []
    for pattern in ("/var/lib/clamav/daily.cld", "/var/lib/clamav/daily.cvd"):
        candidates.extend(Path(p) for p in glob.glob(pattern))
    valid = [path for path in candidates if path.exists()]
    return max(valid, key=lambda path: path.stat().st_mtime, default=None)


def _check_clamav() -> CheckResult:
    if not _package_installed("clamav-daemon"):
        return _result("clamav", "Antivirus", "critical", "Not installed", "ClamAV daemon is not installed", 3, "Install ClamAV", "security")
    daemon = _systemctl_active("clamav-daemon.service")
    updater = _systemctl_active("clamav-freshclam.service")
    db = _latest_clamav_db()
    db_age = path_age_seconds(db) if db else None
    if daemon and updater and db_age is not None and db_age <= 172800:
        return _result("clamav", "Antivirus", "healthy", "Protected", f"Definitions updated {human_age(db)}", category="security")
    details: list[str] = []
    if not daemon:
        details.append("scanner inactive")
    if not updater:
        details.append("updater inactive")
    if db_age is None:
        details.append("definitions unavailable")
    elif db_age > 172800:
        details.append(f"definitions {human_age(db)}")
    severity = 3 if not daemon or db_age is None else 2
    return _result("clamav", "Antivirus", "critical" if severity == 3 else "warning", "Needs attention", ", ".join(details), severity, "Repair antivirus services", "security")


def _check_download_scan() -> CheckResult:
    timer = _systemctl_active("clamav-downloads-scan.timer") or _systemctl_enabled("clamav-downloads-scan.timer")
    threat = Path("/var/lib/clamav/downloads-threat-found")
    if threat.exists():
        detail = read_text(threat) or "A recent scan recorded a detection"
        return _result("downloads_scan", "Downloads scan", "critical", "Threat recorded", detail[:180], 3, "Review scan results", "security")
    if timer:
        return _result("downloads_scan", "Downloads scan", "healthy", "Scheduled", "Automatic Downloads scanning is enabled", category="security")
    return _result("downloads_scan", "Downloads scan", "warning", "Not scheduled", "The automatic scan timer is missing or inactive", 2, "Enable scan timer", "security")


def _check_lynis() -> CheckResult:
    if shutil.which("lynis"):
        log = Path("/var/log/lynis.log")
        return _result("lynis", "Security audit", "healthy", "Lynis ready", f"Latest local audit log: {human_age(log)}" if log.exists() else "Ready to run a local audit", category="security")
    return _result("lynis", "Security audit", "not_configured", "Not installed", "Lynis is optional and can be added from SentryPulse", action_hint="Install Lynis", category="security")


def _check_flatseal() -> CheckResult:
    installed = shutil.which("flatseal") is not None
    if not installed and shutil.which("flatpak"):
        code, output = run_command(["flatpak", "info", "com.github.tchx84.Flatseal"], timeout=5)
        installed = code == 0 and bool(output)
    if installed:
        return _result("flatseal", "Flatpak permissions", "healthy", "Flatseal ready", "Per-application Flatpak permissions can be reviewed", category="security")
    return _result("flatseal", "Flatpak permissions", "not_configured", "Not installed", "Flatseal is an optional permission manager", action_hint="Install Flatseal", category="security")


def _check_backup() -> CheckResult:
    repository = read_text(BACKUP_CONFIG / "repository")
    password_file = BACKUP_CONFIG / "password"
    password_ok = password_file.is_file() and password_file.stat().st_size > 0
    timer_ok = _systemctl_active("restic-home-backup.timer", user=True) or _systemctl_enabled("restic-home-backup.timer", user=True)
    stamp = BACKUP_STATE / "last-success"
    age = path_age_seconds(stamp)
    configured = bool(repository and password_ok)
    destination = "Google Drive, encrypted" if repository.startswith("rclone:gdrive:") else "Encrypted repository"
    if configured and timer_ok and age is not None and age <= 604800:
        return _result("backup", "Encrypted backup", "healthy", "Current", f"{destination} • last success {human_age(stamp)}", category="backup", repository=repository)
    details: list[str] = []
    if not configured:
        details.append("configuration incomplete")
    if not timer_ok:
        details.append("timer inactive")
    if age is None:
        details.append("no successful run recorded")
    elif age > 604800:
        details.append(f"last success {human_age(stamp)}")
    severity = 3 if not configured else 2
    return _result("backup", "Encrypted backup", "critical" if severity == 3 else "warning", "Needs attention", ", ".join(details), severity, "Open backup setup", "backup", repository=repository)


def _check_backup_verification() -> CheckResult:
    structure = BACKUP_STATE / "last-check-success"
    data = BACKUP_STATE / "last-data-check-success"
    restore = BACKUP_STATE / "last-restore-success"
    failure_markers = [BACKUP_STATE / name for name in ("check-failure", "full-failure", "restore-failure")]
    present_failures = [path.name for path in failure_markers if path.exists()]
    if present_failures:
        return _result("backup_verify", "Backup proof", "critical", "Verification failed", f"Failure markers: {', '.join(present_failures)}", 3, "Run verification", "backup")
    limits = ((structure, 14 * 86400), (data, 45 * 86400), (restore, 45 * 86400))
    missing = [path.name for path, _ in limits if not path.exists()]
    stale = [path.name for path, limit in limits if (age := path_age_seconds(path)) is not None and age > limit]
    if not missing and not stale:
        return _result("backup_verify", "Backup proof", "healthy", "Restore proven", f"Latest test restore {human_age(restore)}", category="backup")
    detail = "Verification history incomplete" if missing else "One or more checks are overdue"
    return _result("backup_verify", "Backup proof", "warning", "Proof overdue", detail, 2, "Run verification", "backup", missing=missing, stale=stale)


def _check_timeshift() -> CheckResult:
    if not shutil.which("timeshift") and not shutil.which("timeshift-launcher"):
        return _result("timeshift", "System snapshots", "not_configured", "Not installed", "Timeshift system snapshots are optional", action_hint="Install Timeshift", category="backup")

    config_detected = any(path.exists() for path in (
        Path("/etc/timeshift/timeshift.json"),
        Path("/etc/timeshift.json"),
    ))
    code, output = run_command(["timeshift", "--list"], timeout=12) if shutil.which("timeshift") else (127, "")
    if code == 0:
        count = sum(1 for line in output.splitlines() if line.strip().startswith(("0", "1", "2")) and ">" in line)
        if count:
            return _result("timeshift", "System snapshots", "healthy", "Configured", f"{count} snapshot{'s' if count != 1 else ''} listed", category="backup", configured=True, snapshots=count)
        detail = "Timeshift configuration is present; no snapshots were listed" if config_detected else "Timeshift is installed and ready to configure"
        return _result("timeshift", "System snapshots", "informational", "Configured" if config_detected else "Installed", detail, category="backup", configured=config_detected)

    if config_detected:
        return _result("timeshift", "System snapshots", "healthy", "Configured", "Timeshift configuration was detected; listing snapshots may require administrator access", category="backup", configured=True)
    return _result("timeshift", "System snapshots", "informational", "Installed", "Timeshift is installed, but configuration could not be confirmed without opening it", category="backup", configured=False)


def _check_storage() -> CheckResult:
    try:
        total, used, free = shutil.disk_usage("/")
        percent = round((used / total) * 100)
        free_gib = free / (1024**3)
    except OSError:
        return _result("storage", "Storage", "unknown", "Unavailable", "Filesystem usage could not be read", 1, category="maintenance")
    if percent >= 95:
        return _result("storage", "Storage", "critical", f"{percent}% used", f"Only {free_gib:.1f} GiB remains on the root filesystem", 3, "Free disk space", "maintenance")
    if percent >= 85:
        return _result("storage", "Storage", "warning", f"{percent}% used", f"{free_gib:.1f} GiB free; consider cleaning up soon", 2, "Review storage", "maintenance")
    return _result("storage", "Storage", "healthy", f"{percent}% used", f"{free_gib:.1f} GiB free on the root filesystem", category="maintenance")


def _check_smart() -> CheckResult:
    if not shutil.which("smartctl"):
        return _result("smart", "Disk health", "not_configured", "smartmontools missing", "Install smartmontools for drive-health diagnostics", action_hint="Install smartmontools", category="maintenance")
    code, output = run_command(["smartctl", "--scan-open"], timeout=6)
    if code == 0 and output:
        devices = [line.split()[0] for line in output.splitlines() if line.startswith("/dev/")]
        return _result("smart", "Disk health", "healthy", f"{len(devices)} drive{'s' if len(devices) != 1 else ''}", "SMART-capable storage detected", category="maintenance", devices=devices)
    return _result("smart", "Disk health", "informational", "Tool ready", "Administrator access may be required to read drive health", category="maintenance")


def _failed_units(args: list[str]) -> list[str]:
    code, output = run_command(args, timeout=6)
    if code not in (0, 1):
        return []
    units: list[str] = []
    for line in output.splitlines():
        fields = line.split()
        if fields and fields[0].endswith((".service", ".timer", ".mount", ".socket", ".target")):
            units.append(fields[0])
    return units


def _check_services() -> CheckResult:
    system_units = _failed_units(["systemctl", "--failed", "--no-legend", "--plain"])
    user_units = _failed_units(["systemctl", "--user", "--failed", "--no-legend", "--plain"])
    units = system_units + user_units
    if not units:
        return _result("services", "Services", "healthy", "0 failed", "System and user services are clear", category="maintenance")
    preview = ", ".join(units[:3])
    if len(units) > 3:
        preview += f" and {len(units) - 3} more"
    return _result("services", "Services", "warning", f"{len(units)} failed", preview, 2, "Review failed services", "maintenance", units=units)


def _check_kernel() -> CheckResult:
    kernel = platform.release()
    if "xanmod" in kernel.lower():
        return _result("kernel", "Kernel", "healthy", kernel, "XanMod performance kernel is active", category="performance")
    return _result("kernel", "Kernel", "informational", kernel, "A generic kernel is active; the fallback remains useful", category="performance")


def _check_power() -> CheckResult:
    code, output = run_command(["powerprofilesctl", "get"], timeout=4)
    if code == 0 and output:
        label = output.replace("-", " ").title()
        return _result("power", "Power profile", "healthy", label, "Power profile is managed by power-profiles-daemon", category="performance", profile=output)
    return _result("power", "Power profile", "unknown", "Unavailable", "power-profiles-daemon was not detected", 1, category="performance")


def _check_program(key: str, title: str, command: str, detail: str, category: str) -> CheckResult:
    if shutil.which(command):
        return _result(key, title, "healthy", "Ready", detail, category=category)
    return _result(key, title, "not_configured", "Not installed", f"{title} is optional", action_hint=f"Install {title}", category=category)


def _check_temperature() -> CheckResult:
    temperatures: list[float] = []
    for temp_path in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
        try:
            raw = float(temp_path.read_text().strip())
            value = raw / 1000 if raw > 1000 else raw
            if 0 < value < 150:
                temperatures.append(value)
        except (OSError, ValueError):
            continue
    if not temperatures:
        return _result("temperature", "Temperature", "unknown", "Unavailable", "No readable thermal zone was found", 1, category="performance")
    value = max(temperatures)
    if value >= 95:
        return _result("temperature", "Temperature", "critical", f"{value:.0f}°C", "Thermal level is critically high", 3, "Reduce load and inspect cooling", "performance")
    if value >= 85:
        return _result("temperature", "Temperature", "warning", f"{value:.0f}°C", "The system is running hot", 2, "Inspect thermal load", "performance")
    return _result("temperature", "Temperature", "healthy", f"{value:.0f}°C", "Current peak thermal-zone reading", category="performance")


def _check_zram() -> CheckResult:
    code, output = run_command(["swapon", "--show=NAME,TYPE,SIZE", "--noheadings"], timeout=4)
    if code == 0 and any("zram" in line.lower() for line in output.splitlines()):
        return _result("zram", "Compressed swap", "healthy", "ZRAM active", "Memory pressure can spill into compressed RAM", category="performance")
    if _package_installed("systemd-zram-generator") or _package_installed("zram-tools"):
        return _result("zram", "Compressed swap", "attention", "Installed, inactive", "ZRAM tooling is installed but no active device was found", 1, "Review ZRAM", "performance")
    return _result("zram", "Compressed swap", "not_configured", "Not installed", "ZRAM is an optional performance module", action_hint="Install ZRAM", category="performance")


def _check_updates() -> CheckResult:
    code, output = run_command(["apt", "list", "--upgradable"], timeout=15)
    if code not in (0, 100):
        return _result("updates", "System updates", "unknown", "Unavailable", "Package update status could not be read", 1, category="maintenance")
    count = sum(1 for line in output.splitlines() if "/" in line and not line.startswith("Listing"))
    if count == 0:
        return _result("updates", "System updates", "healthy", "Up to date", "No APT package upgrades are currently listed", category="maintenance")
    return _result("updates", "System updates", "attention", f"{count} available", "Review and install updates when convenient", 1, "Open Software Updater", "maintenance", count=count)


def _check_flatpak_updates() -> CheckResult:
    if not shutil.which("flatpak"):
        return _result("flatpak_updates", "Flatpak updates", "not_configured", "Flatpak absent", "No Flatpak installation was detected", category="maintenance")
    code, output = run_command(["flatpak", "remote-ls", "--updates", "--columns=application"], timeout=15)
    if code != 0:
        return _result("flatpak_updates", "Flatpak updates", "unknown", "Unavailable", "Flatpak update status could not be read", 1, category="maintenance")
    count = len([line for line in output.splitlines() if line.strip()])
    if count:
        return _result("flatpak_updates", "Flatpak updates", "attention", f"{count} available", "Flatpak applications have updates available", 1, "Update Flatpaks", "maintenance")
    return _result("flatpak_updates", "Flatpak updates", "healthy", "Up to date", "Flatpak applications are current", category="maintenance")


def _check_firmware() -> CheckResult:
    if not shutil.which("fwupdmgr"):
        return _result("firmware", "Firmware", "not_configured", "fwupd missing", "Firmware and BIOS monitoring is unavailable", action_hint="Install fwupd", category="devices")
    code, output = run_command(["fwupdmgr", "get-updates", "--no-unreported-check"], timeout=20)
    lower = output.lower()
    if code == 0 and ("no upgrades" in lower or "no updates" in lower or "up to date" in lower):
        return _result("firmware", "Firmware", "healthy", "Up to date", "No firmware upgrades are currently reported", category="devices")
    if code == 0 and output:
        return _result("firmware", "Firmware", "attention", "Review available", "fwupd reported firmware information or an available update", 1, "Review firmware", "devices")
    return _result("firmware", "Firmware", "informational", "Monitoring ready", "fwupd is installed; refresh metadata to check again", category="devices")


def _check_phone_integration() -> CheckResult:
    state = detect_phone_integration()
    profile = state.profile
    metadata = {
        "provider": state.provider.name if state.provider else "",
        "recommended_provider": state.recommended_provider.name if state.recommended_provider else "",
        "desktop": profile.desktop_label,
        "distribution": profile.distro_name,
        "package_manager": profile.package_manager,
        "installed": state.installed,
        "active": state.active,
        "install_package": state.install_package,
        "install_available": state.install_available,
    }

    if state.provider and state.active:
        return _result(
            "phone_integration", "Phone Integration", "healthy",
            f"{state.provider.name} active",
            f"{state.provider.name} is installed and active on {profile.desktop_label}",
            category="devices", **metadata,
        )
    if state.provider:
        return _result(
            "phone_integration", "Phone Integration", "informational",
            f"{state.provider.name} installed",
            f"{state.provider.name} is installed; its active session was not confirmed",
            action_hint="Open Phone Integration", category="devices", **metadata,
        )

    recommended = state.recommended_provider.name if state.recommended_provider else "a compatible provider"
    if state.install_available and profile.package_manager == "apt":
        detail = f"{recommended} is recommended for {profile.desktop_label} on {profile.distro_name}"
        action_hint = f"Install {recommended}"
    elif state.install_available:
        detail = f"{recommended} is available, but automatic installation is not yet enabled for {profile.package_manager}"
        action_hint = "Review Phone Integration"
    else:
        detail = f"No phone-integration provider was detected; {recommended} is the desktop-matched recommendation"
        action_hint = "Review Phone Integration"
    return _result(
        "phone_integration", "Phone Integration", "not_configured", "Not installed",
        detail, action_hint=action_hint, category="devices", **metadata,
    )


def _check_optional_service(key: str, title: str, command: str, units: tuple[str, ...], category: str = "devices") -> CheckResult:
    binary_present = shutil.which(command) is not None
    package_present = _package_installed(key)
    if not binary_present and not package_present:
        return _result(key, title, "not_configured", "Not installed", "Optional module is not configured", action_hint=f"Install {title}", category=category, installed=False)

    active_units = [unit for unit in units if _systemctl_active(unit) or _systemctl_active(unit, user=True)]
    enabled_units = [unit for unit in units if _systemctl_enabled(unit) or _systemctl_enabled(unit, user=True)]
    existing_units = [unit for unit in units if _systemctl_unit_exists(unit) or _systemctl_unit_exists(unit, user=True)]
    if active_units:
        return _result(key, title, "healthy", "Active", f"Service is running: {', '.join(active_units)}", category=category, installed=True, configured=True, enabled=bool(enabled_units), active=True)
    if enabled_units:
        return _result(key, title, "attention", "Enabled, inactive", f"Service is configured to start but is not currently running: {', '.join(enabled_units)}", 1, f"Open {title}", category, installed=True, configured=True, enabled=True, active=False)
    if existing_units:
        return _result(key, title, "informational", "Installed, inactive", f"Service unit detected but not enabled or active: {', '.join(existing_units)}", category=category, installed=True, configured=True, enabled=False, active=False)
    return _result(key, title, "informational", "Interface installed", "The application is present, but no matching background service unit was detected", category=category, installed=True, configured=False, enabled=False, active=False)


def _check_opensnitch() -> CheckResult:
    """Report the OpenSnitch GUI and daemon separately and support unit aliases."""
    title = "OpenSnitch"
    category = "devices"
    gui_present = bool(shutil.which("opensnitch-ui")) or any(
        _package_installed(name) for name in ("python3-opensnitch-ui", "opensnitch-ui")
    )
    daemon_present = bool(shutil.which("opensnitchd")) or _package_installed("opensnitch")
    units = ("opensnitch.service", "opensnitchd.service")

    active_units = [unit for unit in units if _systemctl_active(unit)]
    enabled_units = [unit for unit in units if _systemctl_enabled(unit)]
    existing_units = [unit for unit in units if _systemctl_unit_exists(unit)]

    if active_units:
        gui_note = " GUI available." if gui_present else ""
        return _result(
            "opensnitch", title, "healthy", "Active",
            f"Outbound-control daemon is running: {', '.join(active_units)}.{gui_note}".strip(),
            category=category, installed=True, configured=True,
            enabled=bool(enabled_units), active=True, gui_present=gui_present,
            daemon_present=True, units=active_units,
        )
    if enabled_units:
        return _result(
            "opensnitch", title, "attention", "Enabled, inactive",
            f"The daemon is enabled but not running: {', '.join(enabled_units)}",
            1, "Open OpenSnitch", category, installed=True, configured=True,
            enabled=True, active=False, gui_present=gui_present,
            daemon_present=daemon_present, units=enabled_units,
        )
    if existing_units:
        return _result(
            "opensnitch", title, "informational", "Installed, inactive",
            f"Daemon service detected but not enabled or active: {', '.join(existing_units)}",
            category=category, installed=True, configured=True,
            enabled=False, active=False, gui_present=gui_present,
            daemon_present=daemon_present, units=existing_units,
        )
    if daemon_present:
        return _result(
            "opensnitch", title, "attention", "Daemon installed, service missing",
            "The OpenSnitch daemon is present, but neither opensnitch.service nor opensnitchd.service was detected",
            1, "Open OpenSnitch", category, installed=True, configured=False,
            enabled=False, active=False, gui_present=gui_present,
            daemon_present=True,
        )
    if gui_present:
        return _result(
            "opensnitch", title, "informational", "Interface only",
            "The OpenSnitch interface is installed, but the outbound-control daemon was not detected",
            category=category, installed=True, configured=False,
            enabled=False, active=False, gui_present=True,
            daemon_present=False,
        )
    return _result(
        "opensnitch", title, "not_configured", "Not installed",
        "OpenSnitch is an optional outbound application firewall",
        action_hint="Install OpenSnitch", category=category,
        installed=False, configured=False, enabled=False, active=False,
        gui_present=False, daemon_present=False,
    )


def _check_local_ai() -> CheckResult:
    if shutil.which("ollama"):
        active = _systemctl_active("ollama.service") or _systemctl_active("ollama.service", user=True)
        code, output = run_command(["ollama", "list"], timeout=8)
        models = max(0, len(output.splitlines()) - 1) if code == 0 and output else 0
        if active or code == 0:
            return _result("local_ai", "Local assistant", "healthy", f"Ollama ready • {models} model{'s' if models != 1 else ''}", "Private local explanations are available", category="assistant", models=models)
        return _result("local_ai", "Local assistant", "attention", "Ollama installed", "The local model service is not responding", 1, "Start Ollama", "assistant")
    return _result("local_ai", "Local assistant", "not_configured", "Rule-based mode", "SentryPulse can explain diagnostics without a model; Ollama is optional", action_hint="Install Ollama manually", category="assistant")


def _score(results: Iterable[CheckResult]) -> int:
    weights = {
        "apparmor": 11,
        "firewall": 10,
        "clamav": 10,
        "downloads_scan": 6,
        "backup": 13,
        "backup_verify": 13,
        "timeshift": 4,
        "storage": 8,
        "smart": 4,
        "services": 7,
        "firmware": 5,
        "temperature": 5,
        "updates": 4,
    }
    factors = {
        "healthy": 1.0,
        "informational": 0.95,
        "attention": 0.82,
        "unknown": 0.68,
        "not_configured": 0.75,
        "warning": 0.38,
        "critical": 0.0,
    }
    weighted = 0.0
    total = 0
    for item in results:
        if item.metadata.get("disabled") or item.key not in weights:
            continue
        weight = weights[item.key]
        total += weight
        weighted += weight * factors.get(item.status, 0.5)
    return round((weighted / total) * 100) if total else 0


def _disabled_check(key: str, title: str, category: str) -> CheckResult:
    return _result(key, title, "informational", "Disabled", "This diagnostic is disabled in SentryPulse preferences", category=category, disabled=True)


def collect_health(
    *,
    check_backups: bool = True,
    check_os_updates: bool = True,
    check_flatpak_updates: bool = True,
    check_firmware_updates: bool = True,
) -> HealthSnapshot:
    checks: list[Callable[[], CheckResult]] = [
        _check_apparmor,
        _check_firewall,
        _check_clamav,
        _check_download_scan,
        _check_lynis,
        _check_flatseal,
        _check_backup if check_backups else lambda: _disabled_check("backup", "Encrypted backup", "backup"),
        _check_backup_verification if check_backups else lambda: _disabled_check("backup_verify", "Backup proof", "backup"),
        _check_timeshift if check_backups else lambda: _disabled_check("timeshift", "System snapshots", "backup"),
        _check_storage,
        _check_smart,
        _check_services,
        _check_kernel,
        _check_power,
        lambda: _check_program("gamemode", "GameMode", "gamemoderun", "Performance switching is available for games", "performance"),
        lambda: _check_program("mangohud", "MangoHud", "mangohud", "Gaming telemetry overlay is available", "performance"),
        _check_temperature,
        _check_zram,
        _check_updates if check_os_updates else lambda: _disabled_check("updates", "System updates", "maintenance"),
        _check_flatpak_updates if check_flatpak_updates else lambda: _disabled_check("flatpak_updates", "Flatpak updates", "maintenance"),
        _check_firmware if check_firmware_updates else lambda: _disabled_check("firmware", "Firmware", "devices"),
        _check_phone_integration,
        _check_opensnitch,
        lambda: _check_optional_service("syncthing", "Syncthing", "syncthing", ("syncthing.service", "syncthing@.service")),
        _check_local_ai,
    ]

    results: dict[str, CheckResult] = {}
    for check in checks:
        try:
            item = check()
        except Exception as exc:  # Diagnostics must degrade gracefully.
            name = getattr(check, "__name__", "diagnostic")
            item = _result(name, "Diagnostic", "unknown", "Unavailable", str(exc), 1)
        results[item.key] = item

    issues = [f"{item.title}: {item.detail}" for item in results.values() if item.severity >= 2]
    notices = [f"{item.title}: {item.detail}" for item in results.values() if item.severity == 1]
    score = _score(results.values())
    if any(item.severity >= 3 for item in results.values()):
        overall = "critical"
    elif issues:
        overall = "warning"
    elif notices:
        overall = "attention"
    else:
        overall = "healthy"
    return HealthSnapshot.create(score, overall, results, issues, notices)


def snapshot_to_dict(snapshot: HealthSnapshot) -> dict:
    return {
        "checked_at": snapshot.checked_at,
        "score": snapshot.score,
        "overall_status": snapshot.overall_status,
        "issues": snapshot.issues,
        "notices": snapshot.notices,
        "system": {
            "hostname": platform.node(),
            "platform": platform.platform(),
            "kernel": platform.release(),
            "python": platform.python_version(),
        },
        "results": {key: item.as_dict() for key, item in snapshot.results.items()},
    }


def snapshot_to_json(snapshot: HealthSnapshot) -> str:
    return json.dumps(snapshot_to_dict(snapshot), indent=2)
