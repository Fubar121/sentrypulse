# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from .models import HealthSnapshot, CheckResult


@dataclass(frozen=True, slots=True)
class Recommendation:
    key: str
    title: str
    summary: str
    reason: str
    priority: str
    benefit: str
    risk: str = "Low"
    action_id: str = ""
    route: str = "dashboard"
    optional: bool = False


_ACTIONS = {
    "updates": ("maintenance.updater", "maintenance"),
    "flatpak_updates": ("maintenance.flatpak-update", "maintenance"),
    "firmware": ("firmware.review", "maintenance"),
    "services": ("maintenance.services", "maintenance"),
    "storage": ("maintenance.cleanup", "maintenance"),
    "smart": ("install.smart", "recommendations"),
    "firewall": ("security.firewall", "security"),
    "backup": ("backup.status", "recommendations"),
    "backup_verify": ("backup.verify", "recommendations"),
    "timeshift": ("install.timeshift", "recommendations"),
    "zram": ("install.zram", "recommendations"),
    "phone_integration": ("install.phone-integration", "recommendations"),
    "syncthing": ("install.syncthing", "recommendations"),
    "opensnitch": ("install.opensnitch", "recommendations"),
    "gamemode": ("install.gaming", "recommendations"),
    "mangohud": ("install.gaming", "recommendations"),
    "local_ai": ("", "assistant"),
}

_OPTIONAL_KEYS = {
    "timeshift", "zram", "phone_integration", "syncthing", "opensnitch",
    "gamemode", "mangohud", "flatseal", "lynis", "local_ai",
}

_BENEFITS = {
    "updates": "Security fixes and software reliability",
    "flatpak_updates": "Current application fixes",
    "firmware": "Hardware stability and security",
    "services": "Reliable startup and background operation",
    "storage": "Working space and predictable performance",
    "smart": "Earlier warning of storage failure",
    "firewall": "Reduced unsolicited network exposure",
    "backup": "Recovery from deletion, corruption, or device loss",
    "backup_verify": "Evidence that backups can actually be restored",
    "timeshift": "Faster recovery from system configuration failures",
    "zram": "More graceful behavior under memory pressure",
    "phone_integration": "Optional phone notifications and file exchange",
    "syncthing": "Optional private synchronization between devices",
    "opensnitch": "Optional per-application outbound network visibility",
    "gamemode": "Optional game-focused performance tuning",
    "mangohud": "Optional gaming performance telemetry",
    "local_ai": "Optional local natural-language explanations",
}


def _priority_for(result: CheckResult) -> str:
    if result.severity >= 3 or result.status == "critical":
        return "Critical"
    if result.severity >= 2 or result.status == "warning":
        return "High"
    if result.severity == 1 or result.status == "attention":
        return "Medium"
    return "Optional"


def _recommendation(result: CheckResult, *, optional: bool = False) -> Recommendation:
    action_id, route = _ACTIONS.get(result.key, ("", result.category or "dashboard"))
    title = result.action_hint or f"Review {result.title}"
    return Recommendation(
        key=result.key,
        title=title,
        summary=f"{result.title}: {result.value}",
        reason=result.detail,
        priority="Optional" if optional else _priority_for(result),
        benefit=_BENEFITS.get(result.key, "Improved system reliability and clarity"),
        risk="Medium" if action_id.startswith("install.") else "Low",
        action_id=action_id,
        route=route,
        optional=optional,
    )


def generate_recommendations(
    snapshot: HealthSnapshot,
    *,
    include_optional: bool = False,
    ignored_keys: Iterable[str] = (),
) -> list[Recommendation]:
    """Turn detected evidence into a small, ordered improvement list.

    Missing optional providers are not recommendations by default. They only
    appear when the user asks to see optional ideas. Actual warnings and
    degraded configured providers always remain visible.
    """
    ignored = set(ignored_keys)
    items: list[Recommendation] = []

    for result in snapshot.results.values():
        if result.key in ignored:
            continue
        is_optional = result.key in _OPTIONAL_KEYS
        missing_optional = is_optional and result.status == "not_configured"
        if missing_optional and not include_optional:
            continue
        if result.severity >= 1:
            items.append(_recommendation(result, optional=False))
        elif missing_optional and include_optional:
            items.append(_recommendation(result, optional=True))

    # Backup is a universal capability, but provider choice is not. When no
    # usable backup is detected, recommend choosing a strategy rather than
    # prescribing Restic or any other specific product.
    backup = snapshot.results.get("backup")
    if backup and backup.key not in ignored and backup.status == "not_configured":
        items = [item for item in items if item.key != "backup"]
        items.append(Recommendation(
            key="backup",
            title="Choose a backup strategy",
            summary="No current file-backup provider was detected",
            reason="SentryPulse does not require a particular backup product. Select a provider that matches the machine and storage destination.",
            priority="High",
            benefit="Recovery from accidental deletion, corruption, or device loss",
            risk="Low",
            route="recommendations",
        ))

    rank = {"Critical": 0, "High": 1, "Medium": 2, "Optional": 3}
    items.sort(key=lambda item: (rank.get(item.priority, 9), item.title.lower()))
    return items
