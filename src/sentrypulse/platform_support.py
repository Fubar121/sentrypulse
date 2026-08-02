# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from .util import HOME, read_text, run_command


@dataclass(frozen=True, slots=True)
class SystemProfile:
    distro_id: str
    distro_name: str
    distro_like: tuple[str, ...]
    desktop: str
    desktop_label: str
    package_manager: str


@dataclass(frozen=True, slots=True)
class PhoneProvider:
    key: str
    name: str
    package_candidates: tuple[str, ...]
    commands: tuple[str, ...]
    extension_tokens: tuple[str, ...]
    preferred_desktops: tuple[str, ...]
    zorin_only: bool = False


@dataclass(frozen=True, slots=True)
class PhoneIntegrationState:
    profile: SystemProfile
    provider: PhoneProvider | None
    recommended_provider: PhoneProvider | None
    installed: bool
    active: bool
    install_package: str
    install_available: bool


PHONE_PROVIDERS: tuple[PhoneProvider, ...] = (
    PhoneProvider(
        key="zorin_connect",
        name="Zorin Connect",
        package_candidates=("zorin-connect", "gnome-shell-extension-zorin-connect"),
        commands=("zorin-connect",),
        extension_tokens=("zorin-connect", "zorinconnect"),
        preferred_desktops=("gnome",),
        zorin_only=True,
    ),
    PhoneProvider(
        key="gsconnect",
        name="GSConnect",
        package_candidates=("gnome-shell-extension-gsconnect",),
        commands=(),
        extension_tokens=("gsconnect",),
        preferred_desktops=("gnome",),
    ),
    PhoneProvider(
        key="kde_connect",
        name="KDE Connect",
        package_candidates=("kdeconnect",),
        commands=("kdeconnect-app", "kdeconnect-cli", "kdeconnect-indicator", "kdeconnectd"),
        extension_tokens=(),
        preferred_desktops=("kde", "plasma", "other"),
    ),
)


def _read_os_release(path: Path = Path("/etc/os-release")) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in read_text(path).splitlines():
        if not line or line.lstrip().startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _detect_desktop() -> tuple[str, str]:
    raw = ":".join(
        value
        for value in (
            os.environ.get("XDG_CURRENT_DESKTOP", ""),
            os.environ.get("XDG_SESSION_DESKTOP", ""),
            os.environ.get("DESKTOP_SESSION", ""),
        )
        if value
    ).lower()
    if any(token in raw for token in ("kde", "plasma")):
        return "kde", "KDE Plasma"
    if any(token in raw for token in ("gnome", "zorin", "ubuntu", "pop")):
        return "gnome", "GNOME"
    return "other", "Other desktop"


def _detect_package_manager() -> str:
    for command, name in (
        ("apt-get", "apt"),
        ("dnf", "dnf"),
        ("pacman", "pacman"),
        ("zypper", "zypper"),
    ):
        if shutil.which(command):
            return name
    return "unknown"


def detect_system_profile() -> SystemProfile:
    release = _read_os_release()
    distro_id = release.get("ID", "unknown").strip().lower() or "unknown"
    distro_name = release.get("PRETTY_NAME") or release.get("NAME") or distro_id.title()
    distro_like = tuple(part.lower() for part in release.get("ID_LIKE", "").split() if part)
    desktop, desktop_label = _detect_desktop()
    return SystemProfile(
        distro_id=distro_id,
        distro_name=distro_name,
        distro_like=distro_like,
        desktop=desktop,
        desktop_label=desktop_label,
        package_manager=_detect_package_manager(),
    )


def package_installed(package: str, package_manager: str | None = None) -> bool:
    manager = package_manager or _detect_package_manager()
    if manager == "apt" and shutil.which("dpkg-query"):
        code, output = run_command(["dpkg-query", "-W", "-f=${Status}", package], timeout=4)
        return code == 0 and "install ok installed" in output
    if manager in {"dnf", "zypper"} and shutil.which("rpm"):
        code, _ = run_command(["rpm", "-q", package], timeout=4)
        return code == 0
    if manager == "pacman" and shutil.which("pacman"):
        code, _ = run_command(["pacman", "-Q", package], timeout=4)
        return code == 0
    return False


def package_available(package: str, package_manager: str | None = None) -> bool:
    manager = package_manager or _detect_package_manager()
    if manager == "apt" and shutil.which("apt-cache"):
        code, output = run_command(["apt-cache", "show", package], timeout=6)
        return code == 0 and bool(output.strip())
    if manager == "dnf" and shutil.which("dnf"):
        code, _ = run_command(["dnf", "--quiet", "info", package], timeout=8)
        return code == 0
    if manager == "pacman" and shutil.which("pacman"):
        code, _ = run_command(["pacman", "-Si", package], timeout=8)
        return code == 0
    if manager == "zypper" and shutil.which("zypper"):
        code, _ = run_command(["zypper", "--non-interactive", "info", package], timeout=8)
        return code == 0
    return False


def _extension_directories() -> tuple[Path, ...]:
    roots = (
        Path("/usr/share/gnome-shell/extensions"),
        HOME / ".local" / "share" / "gnome-shell" / "extensions",
    )
    found: list[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        try:
            found.extend(path for path in root.iterdir() if path.is_dir())
        except OSError:
            continue
    return tuple(found)


def _provider_installed(provider: PhoneProvider, profile: SystemProfile) -> bool:
    if any(package_installed(package, profile.package_manager) for package in provider.package_candidates):
        return True
    if any(shutil.which(command) for command in provider.commands):
        return True
    directory_names = " ".join(path.name.lower() for path in _extension_directories())
    return any(token in directory_names for token in provider.extension_tokens)


def _provider_active(provider: PhoneProvider) -> bool:
    if provider.extension_tokens and shutil.which("gnome-extensions"):
        code, output = run_command(["gnome-extensions", "list", "--enabled"], timeout=5)
        if code == 0:
            enabled = output.lower()
            if any(token in enabled for token in provider.extension_tokens):
                return True

    if shutil.which("pgrep"):
        patterns = {
            "zorin_connect": "zorin.?connect|gsconnect",
            "gsconnect": "gsconnect",
            "kde_connect": "kdeconnectd|kdeconnect-indicator|kdeconnect-app",
        }
        pattern = patterns.get(provider.key, provider.key)
        code, _ = run_command(["pgrep", "-f", pattern], timeout=4)
        if code == 0:
            return True
    return False


def _install_package(provider: PhoneProvider, profile: SystemProfile) -> tuple[str, bool]:
    for package in provider.package_candidates:
        if package_available(package, profile.package_manager):
            return package, True
    return (provider.package_candidates[0] if provider.package_candidates else "", False)


def _recommended_provider(profile: SystemProfile) -> tuple[PhoneProvider | None, str, bool]:
    preferred: list[PhoneProvider] = []
    if profile.distro_id == "zorin":
        preferred.extend(provider for provider in PHONE_PROVIDERS if provider.key == "zorin_connect")
    preferred.extend(
        provider
        for provider in PHONE_PROVIDERS
        if profile.desktop in provider.preferred_desktops and provider not in preferred
    )
    preferred.extend(provider for provider in PHONE_PROVIDERS if provider not in preferred)

    for provider in preferred:
        if provider.zorin_only and profile.distro_id != "zorin":
            continue
        package, available = _install_package(provider, profile)
        if available:
            return provider, package, True

    for provider in preferred:
        if not provider.zorin_only or profile.distro_id == "zorin":
            package = provider.package_candidates[0] if provider.package_candidates else ""
            return provider, package, False
    return None, "", False


def detect_phone_integration() -> PhoneIntegrationState:
    profile = detect_system_profile()
    installed_provider: PhoneProvider | None = None
    for provider in PHONE_PROVIDERS:
        if _provider_installed(provider, profile):
            installed_provider = provider
            break

    recommended, install_package, install_available = _recommended_provider(profile)
    provider = installed_provider
    active = _provider_active(provider) if provider else False
    return PhoneIntegrationState(
        profile=profile,
        provider=provider,
        recommended_provider=recommended,
        installed=provider is not None,
        active=active,
        install_package=install_package,
        install_available=install_available,
    )


def phone_settings_command() -> list[str] | None:
    state = detect_phone_integration()
    provider = state.provider
    if provider and provider.key == "kde_connect":
        candidates = (
            ["kdeconnect-app"],
            ["kdeconnect-indicator"],
            ["systemsettings6", "kcm_kdeconnect"],
            ["systemsettings5", "kcm_kdeconnect"],
            ["kcmshell6", "kcm_kdeconnect"],
            ["kcmshell5", "kcm_kdeconnect"],
        )
    else:
        candidates = (
            ["gnome-extensions-app"],
            ["gnome-control-center", "sharing"],
        )
    for command in candidates:
        if shutil.which(command[0]):
            return command
    return None
