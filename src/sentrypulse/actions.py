# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .platform_support import detect_phone_integration, phone_settings_command
from .util import HOME, first_existing_command


@dataclass(frozen=True, slots=True)
class ActionSpec:
    id: str
    label: str
    icon: str
    description: str
    command_factory: Callable[[], list[str] | None]
    success_message: str
    privileged: bool = False
    confirm_title: str = ""
    confirm_body: str = ""
    route: str = ""
    kind: str = "command"


ALLOWED_APT_PACKAGES = {
    "apparmor",
    "apparmor-utils",
    "clamav",
    "clamav-daemon",
    "clamav-freshclam",
    "fwupd",
    "gamemode",
    "gufw",
    "libgamemodeauto0",
    "lynis",
    "mangohud",
    "opensnitch",
    "restic",
    "rclone",
    "smartmontools",
    "syncthing",
    "systemd-zram-generator",
    "timeshift",
    "ufw",
    "zram-tools",
    "zorin-connect",
    "gnome-shell-extension-zorin-connect",
    "gnome-shell-extension-gsconnect",
    "kdeconnect",
}


def user_command(*names: str) -> list[str] | None:
    found = first_existing_command(names)
    return [found] if found else None


def apt_install(*packages: str) -> list[str] | None:
    if not packages or any(package not in ALLOWED_APT_PACKAGES for package in packages):
        return None
    if not shutil.which("pkexec") or not shutil.which("apt-get"):
        return None
    return ["pkexec", "apt-get", "install", "-y", *packages]


def systemctl_start(unit: str) -> list[str] | None:
    if not shutil.which("pkexec") or not shutil.which("systemctl"):
        return None
    return ["pkexec", "systemctl", "start", unit]


def systemctl_enable_now(unit: str) -> list[str] | None:
    if not shutil.which("pkexec") or not shutil.which("systemctl"):
        return None
    return ["pkexec", "systemctl", "enable", "--now", unit]


def user_systemctl(*args: str) -> list[str] | None:
    if not shutil.which("systemctl"):
        return None
    return ["systemctl", "--user", *args]


def launch_command(*commands: list[str]) -> list[str] | None:
    for command in commands:
        if command and shutil.which(command[0]):
            return command
    return None


def open_uri(uri: str) -> list[str] | None:
    return ["xdg-open", uri] if shutil.which("xdg-open") else None


def flatseal_command() -> list[str] | None:
    if shutil.which("flatseal"):
        return ["flatseal"]
    if shutil.which("flatpak"):
        code = subprocess.run(
            ["flatpak", "info", "com.github.tchx84.Flatseal"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        ).returncode
        if code == 0:
            return ["flatpak", "run", "com.github.tchx84.Flatseal"]
    return None


def flatseal_install_command() -> list[str] | None:
    if not shutil.which("flatpak"):
        return None
    return ["flatpak", "install", "-y", "flathub", "com.github.tchx84.Flatseal"]


def power_profile(profile: str) -> list[str] | None:
    if profile not in {"power-saver", "balanced", "performance"}:
        return None
    return ["powerprofilesctl", "set", profile] if shutil.which("powerprofilesctl") else None


def find_backup_command(*names: str) -> list[str] | None:
    return user_command(*names)


def startup_enable_command() -> list[str] | None:
    return user_command("sentrypulse-startup-enable")


def startup_disable_command() -> list[str] | None:
    return user_command("sentrypulse-startup-disable")


def phone_integration_install_command() -> list[str] | None:
    state = detect_phone_integration()
    if state.profile.package_manager != "apt" or not state.install_available or not state.install_package:
        return None
    return apt_install(state.install_package)


def action_catalog() -> dict[str, ActionSpec]:
    catalog = {
        "backup.run": ActionSpec(
            "backup.run", "Run backup now", "folder-download-symbolic",
            "Create a new encrypted Restic snapshot.",
            lambda: find_backup_command("restic-home-backup"),
            "A new encrypted snapshot completed successfully.", route="backup",
        ),
        "backup.verify": ActionSpec(
            "backup.verify", "Quick verification", "emblem-default-symbolic",
            "Check the Restic repository structure.",
            lambda: (cmd + ["--quick"]) if (cmd := find_backup_command("restic-home-verify")) else None,
            "Repository structure verification passed.", route="backup",
        ),
        "backup.restore-test": ActionSpec(
            "backup.restore-test", "Run test restore", "document-revert-symbolic",
            "Restore a verification marker and compare its hash.",
            lambda: (
                (cmd + ["--full"])
                if (cmd := find_backup_command("restic-home-verify"))
                else find_backup_command("restic-home-test-restore", "restic-home-restore-test")
            ),
            "The test restore completed successfully.", route="backup",
        ),
        "backup.status": ActionSpec(
            "backup.status", "Backup status", "view-list-symbolic",
            "Show backup schedule, freshness and proof status.",
            lambda: find_backup_command("backup-status", "restic-home-status", "backup-verify-status"),
            "Backup status collected.", route="backup",
        ),
        "backup.timeshift": ActionSpec(
            "backup.timeshift", "Open Timeshift", "document-revert-symbolic",
            "Review or create system snapshots.",
            lambda: launch_command(["timeshift-launcher"], ["timeshift-gtk"]),
            "Timeshift opened.", route="backup",
        ),
        "security.scan": ActionSpec(
            "security.scan", "Scan Downloads", "edit-find-symbolic",
            "Start the configured ClamAV Downloads scan service.",
            lambda: systemctl_start("clamav-downloads-scan.service"),
            "The Downloads scan completed.", privileged=True, route="security",
        ),
        "security.firewall": ActionSpec(
            "security.firewall", "Open Firewall", "network-wired-symbolic",
            "Open GUFW to review incoming and outgoing rules.",
            lambda: launch_command(["gufw"]), "Firewall settings opened.", route="security",
        ),
        "security.flatseal": ActionSpec(
            "security.flatseal", "Open Flatseal", "preferences-system-privacy-symbolic",
            "Review Flatpak application permissions.", flatseal_command,
            "Flatseal opened.", route="security",
        ),
        "security.lynis": ActionSpec(
            "security.lynis", "Run Lynis audit", "security-high-symbolic",
            "Run a read-only local security audit. The terminal stays visible.",
            lambda: launch_command(["x-terminal-emulator", "-e", "sudo", "lynis", "audit", "system"]),
            "Lynis audit launched.", route="security",
        ),
        "security.repair-clamav": ActionSpec(
            "security.repair-clamav", "Repair antivirus services", "emblem-system-symbolic",
            "Enable and start the ClamAV scanner and updater.",
            lambda: ["pkexec", "systemctl", "enable", "--now", "clamav-daemon.service", "clamav-freshclam.service"] if shutil.which("pkexec") else None,
            "ClamAV services were enabled and started.", privileged=True,
            confirm_title="Repair antivirus services?",
            confirm_body="This enables and starts clamav-daemon and clamav-freshclam.", route="security",
        ),
        "firmware.refresh": ActionSpec(
            "firmware.refresh", "Refresh firmware", "software-update-available-symbolic",
            "Refresh LVFS firmware metadata.",
            lambda: ["fwupdmgr", "refresh", "--force"] if shutil.which("fwupdmgr") else None,
            "Firmware metadata refreshed.", route="devices",
        ),
        "firmware.review": ActionSpec(
            "firmware.review", "Review firmware", "computer-symbolic",
            "Open the firmware application when available.",
            lambda: launch_command(["gnome-firmware"], ["fwupdmgr", "get-updates"]),
            "Firmware review opened.", route="devices",
        ),
        "devices.phone-integration": ActionSpec(
            "devices.phone-integration", "Open Phone Integration", "phone-symbolic",
            "Open the installed phone-integration provider.",
            phone_settings_command,
            "Phone integration settings opened.", route="devices",
        ),
        "devices.syncthing": ActionSpec(
            "devices.syncthing", "Open Syncthing", "folder-sync-symbolic",
            "Open the local Syncthing control panel.",
            lambda: open_uri("http://127.0.0.1:8384"),
            "Syncthing opened.", route="devices",
        ),
        "devices.opensnitch": ActionSpec(
            "devices.opensnitch", "Open OpenSnitch", "network-transmit-receive-symbolic",
            "Open outbound application firewall monitoring.",
            lambda: launch_command(["opensnitch-ui"]),
            "OpenSnitch opened.", route="devices",
        ),
        "performance.live-monitor": ActionSpec(
            "performance.live-monitor", "Open Live Monitor", "utilities-system-monitor-symbolic",
            "Inspect live CPU, memory, disk, network, temperature and process activity inside SentryPulse.",
            lambda: None,
            "Live Monitor opened.", route="monitor", kind="route",
        ),
        "performance.easyeffects": ActionSpec(
            "performance.easyeffects", "Open EasyEffects", "audio-speakers-symbolic",
            "Manage PipeWire audio effects and profiles.",
            lambda: launch_command(["easyeffects"], ["flatpak", "run", "com.github.wwmm.easyeffects"]),
            "EasyEffects opened.", route="performance",
        ),
        "power.saver": ActionSpec(
            "power.saver", "Power saver", "battery-level-20-symbolic",
            "Reduce power use and heat.", lambda: power_profile("power-saver"),
            "Power saver profile activated.", route="performance",
        ),
        "power.balanced": ActionSpec(
            "power.balanced", "Balanced", "battery-good-symbolic",
            "Use the balanced system profile.", lambda: power_profile("balanced"),
            "Balanced power profile activated.", route="performance",
        ),
        "power.performance": ActionSpec(
            "power.performance", "Performance", "speedometer-symbolic",
            "Use the performance profile when supported.", lambda: power_profile("performance"),
            "Performance power profile activated.", route="performance",
        ),
        "maintenance.updater": ActionSpec(
            "maintenance.updater", "Open Software Updater", "software-update-available-symbolic",
            "Review and install operating-system updates.",
            lambda: launch_command(["update-manager"], ["gnome-software", "--mode=updates"]),
            "Software Updater opened.", route="maintenance",
        ),
        "maintenance.flatpak-update": ActionSpec(
            "maintenance.flatpak-update", "Update Flatpaks", "software-update-available-symbolic",
            "Install available Flatpak updates.",
            lambda: ["flatpak", "update", "-y"] if shutil.which("flatpak") else None,
            "Flatpak applications were updated.", route="maintenance",
        ),
        "maintenance.logs": ActionSpec(
            "maintenance.logs", "Open Logs", "text-x-generic-symbolic",
            "Open the system log viewer.",
            lambda: launch_command(["gnome-logs"]), "Logs opened.", route="maintenance",
        ),
        "maintenance.cleanup": ActionSpec(
            "maintenance.cleanup", "Open Disk Usage", "drive-harddisk-symbolic",
            "Inspect large folders before deleting anything.",
            lambda: launch_command(["baobab"]), "Disk Usage Analyzer opened.", route="maintenance",
        ),
        "install.ufw": ActionSpec(
            "install.ufw", "Install firewall", "network-wired-symbolic",
            "Install UFW and its graphical interface.", lambda: apt_install("ufw", "gufw"),
            "UFW and GUFW were installed.", privileged=True,
            confirm_title="Install firewall tools?", confirm_body="APT will install UFW and GUFW from configured repositories.", route="security",
        ),
        "install.clamav": ActionSpec(
            "install.clamav", "Install antivirus", "security-medium-symbolic",
            "Install the ClamAV daemon and definition updater.", lambda: apt_install("clamav", "clamav-daemon", "clamav-freshclam"),
            "ClamAV was installed.", privileged=True,
            confirm_title="Install ClamAV?", confirm_body="APT will install the ClamAV scanner, daemon and updater.", route="security",
        ),
        "install.lynis": ActionSpec(
            "install.lynis", "Install Lynis", "security-high-symbolic",
            "Install the local security-audit tool.", lambda: apt_install("lynis"),
            "Lynis was installed.", privileged=True,
            confirm_title="Install Lynis?", confirm_body="APT will install Lynis from configured repositories.", route="security",
        ),
        "install.flatseal": ActionSpec(
            "install.flatseal", "Install Flatseal", "preferences-system-privacy-symbolic",
            "Install Flatseal from Flathub.", flatseal_install_command,
            "Flatseal was installed.", confirm_title="Install Flatseal?", confirm_body="Flatpak will install Flatseal from Flathub.", route="security",
        ),
        "install.syncthing": ActionSpec(
            "install.syncthing", "Install Syncthing", "folder-sync-symbolic",
            "Install peer-to-peer device synchronization.", lambda: apt_install("syncthing"),
            "Syncthing was installed.", privileged=True,
            confirm_title="Install Syncthing?", confirm_body="APT will install Syncthing from configured repositories.", route="devices",
        ),
        "install.opensnitch": ActionSpec(
            "install.opensnitch", "Install OpenSnitch", "network-transmit-receive-symbolic",
            "Try to install the outbound application firewall.", lambda: apt_install("opensnitch"),
            "OpenSnitch was installed.", privileged=True,
            confirm_title="Install OpenSnitch?", confirm_body="APT will try to install OpenSnitch. Availability depends on configured repositories.", route="devices",
        ),
        "install.smart": ActionSpec(
            "install.smart", "Install disk health tools", "drive-harddisk-symbolic",
            "Install smartmontools for SMART diagnostics.", lambda: apt_install("smartmontools"),
            "smartmontools was installed.", privileged=True,
            confirm_title="Install smartmontools?", confirm_body="APT will install SMART disk-health tools.", route="maintenance",
        ),
        "install.zram": ActionSpec(
            "install.zram", "Install ZRAM", "memory-symbolic",
            "Install systemd-zram-generator for compressed swap.", lambda: apt_install("systemd-zram-generator"),
            "ZRAM tooling was installed. A restart may be required.", privileged=True,
            confirm_title="Install ZRAM support?", confirm_body="APT will install systemd-zram-generator. A restart may be required.", route="performance",
        ),
        "install.gaming": ActionSpec(
            "install.gaming", "Install gaming tools", "applications-games-symbolic",
            "Install GameMode and MangoHud.", lambda: apt_install("gamemode", "libgamemodeauto0", "mangohud"),
            "GameMode and MangoHud were installed.", privileged=True,
            confirm_title="Install gaming tools?", confirm_body="APT will install GameMode, its preload library and MangoHud.", route="performance",
        ),
        "install.timeshift": ActionSpec(
            "install.timeshift", "Install Timeshift", "document-revert-symbolic",
            "Install Timeshift for system snapshots.", lambda: apt_install("timeshift"),
            "Timeshift was installed.", privileged=True,
            confirm_title="Install Timeshift?", confirm_body="APT will install Timeshift from configured repositories.", route="backup",
        ),
        "install.fwupd": ActionSpec(
            "install.fwupd", "Install firmware tools", "computer-symbolic",
            "Install fwupd for firmware and BIOS monitoring.", lambda: apt_install("fwupd"),
            "fwupd was installed.", privileged=True,
            confirm_title="Install fwupd?", confirm_body="APT will install firmware-update tooling.", route="devices",
        ),
        "install.backup-tools": ActionSpec(
            "install.backup-tools", "Install backup tools", "folder-remote-symbolic",
            "Install Restic and rclone. Repository configuration remains explicit.", lambda: apt_install("restic", "rclone"),
            "Restic and rclone were installed.", privileged=True,
            confirm_title="Install backup tools?", confirm_body="APT will install Restic and rclone. This does not create or overwrite a repository.", route="backup",
        ),
        "install.phone-integration": ActionSpec(
            "install.phone-integration", "Install Phone Integration", "phone-symbolic",
            "Install the provider recommended for this desktop and distribution.", phone_integration_install_command,
            "Phone integration was installed.", privileged=True,
            confirm_title="Install phone integration?",
            confirm_body="APT will install the provider recommended for this desktop from configured repositories.",
            route="devices",
        ),
    }

    # Compatibility aliases keep older plans and ignored-action settings valid without
    # exposing distro-specific wording in the current interface.
    catalog["devices.zorin-connect"] = ActionSpec(
        "devices.zorin-connect", catalog["devices.phone-integration"].label,
        catalog["devices.phone-integration"].icon, catalog["devices.phone-integration"].description,
        catalog["devices.phone-integration"].command_factory, catalog["devices.phone-integration"].success_message,
        route="devices",
    )
    catalog["install.zorin-connect"] = ActionSpec(
        "install.zorin-connect", catalog["install.phone-integration"].label,
        catalog["install.phone-integration"].icon, catalog["install.phone-integration"].description,
        catalog["install.phone-integration"].command_factory, catalog["install.phone-integration"].success_message,
        privileged=True, confirm_title=catalog["install.phone-integration"].confirm_title,
        confirm_body=catalog["install.phone-integration"].confirm_body, route="devices",
    )
    return catalog


def process_action_spec(process, signal_name: str) -> ActionSpec:
    """Create an identity-bound process action from a procfs sample."""
    from .live_monitor import process_control_command

    signal_name = signal_name.upper()
    force = signal_name == "KILL"
    verb = "Force stop" if force else "End"
    action_id = f"process.{process.pid}.{process.start_ticks}.{'kill' if force else 'term'}"
    description = (
        f"Send {'SIGKILL' if force else 'SIGTERM'} to {process.name} (PID {process.pid}) after rechecking its process identity."
    )
    confirm_body = (
        f"Process: {process.name}\nPID: {process.pid}\nUser: {process.user}\n\n"
        + (
            "Force stop does not allow the process to save work or clean up. Use it only when a normal End request failed."
            if force
            else "A normal End request allows the process to shut down cleanly, but unsaved work may still be lost."
        )
    )
    return ActionSpec(
        action_id,
        f"{verb} {process.name}",
        "process-stop-symbolic",
        description,
        lambda item=process, sig=signal_name: process_control_command(item, sig),
        f"{process.name} received {'SIGKILL' if force else 'SIGTERM'}.",
        privileged=not process.is_current_user,
        confirm_title=f"{verb} {process.name}?",
        confirm_body=confirm_body,
        route="monitor",
    )


def service_action_spec(service, operation: str) -> ActionSpec:
    """Create a validated systemd service action from a collected unit."""
    from .service_monitor import service_command

    operation = operation.lower()
    labels = {
        "start": "Start",
        "stop": "Stop",
        "restart": "Restart",
        "enable": "Enable at boot",
        "disable": "Disable at boot",
    }
    if operation not in labels:
        raise ValueError(f"Unsupported service operation: {operation}")
    action_id = f"service.{service.scope}.{operation}.{service.unit}"
    warning = {
        "start": "The service will be started now.",
        "stop": "Stopping a service can interrupt applications, networking, security, or system functions.",
        "restart": "The service will briefly stop and start again.",
        "enable": "The service will be enabled for future boots. This does not necessarily start it now.",
        "disable": "The service will no longer start automatically. It may continue running until stopped.",
    }[operation]
    return ActionSpec(
        action_id,
        f"{labels[operation]} {service.unit}",
        "emblem-system-symbolic",
        f"{labels[operation]} the collected {service.scope} systemd service {service.unit}.",
        lambda item=service, op=operation: service_command(item.scope, op, item.unit),
        f"Service operation completed: {labels[operation]} {service.unit}.",
        privileged=service.scope == "system",
        confirm_title=f"{labels[operation]} {service.unit}?",
        confirm_body=(
            f"Service: {service.unit}\nScope: {service.scope}\nCurrent state: {service.display_state}\n"
            f"Startup: {service.startup_label}\n\n{warning}"
        ),
        route="monitor",
    )
