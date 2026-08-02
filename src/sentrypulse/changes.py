# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


STATUS_RANK = {
    "healthy": 0,
    "informational": 0,
    "not_configured": 1,
    "attention": 1,
    "unknown": 2,
    "warning": 3,
    "critical": 4,
}


@dataclass(frozen=True, slots=True)
class HealthChange:
    key: str
    title: str
    kind: str
    before: str
    after: str
    detail: str


def compare_health_snapshots(previous: dict[str, Any], current: dict[str, Any]) -> list[HealthChange]:
    """Compare serialized health snapshots without inventing missing state."""
    if not isinstance(previous, dict) or not isinstance(current, dict):
        return []
    old_results = previous.get("results")
    new_results = current.get("results")
    if not isinstance(old_results, dict) or not isinstance(new_results, dict):
        return []

    changes: list[HealthChange] = []
    for key in sorted(set(old_results) | set(new_results)):
        old = old_results.get(key)
        new = new_results.get(key)
        if not isinstance(old, dict):
            if isinstance(new, dict):
                changes.append(HealthChange(
                    key,
                    str(new.get("title", key)),
                    "new",
                    "Not present",
                    str(new.get("value", new.get("status", "Unknown"))),
                    str(new.get("detail", "A new diagnostic result appeared.")),
                ))
            continue
        if not isinstance(new, dict):
            changes.append(HealthChange(
                key,
                str(old.get("title", key)),
                "removed",
                str(old.get("value", old.get("status", "Unknown"))),
                "Not present",
                "This diagnostic result is no longer present in the current snapshot.",
            ))
            continue

        old_status = str(old.get("status", "unknown"))
        new_status = str(new.get("status", "unknown"))
        old_value = str(old.get("value", old_status))
        new_value = str(new.get("value", new_status))
        old_detail = str(old.get("detail", ""))
        new_detail = str(new.get("detail", ""))
        if old_status == new_status and old_value == new_value and old_detail == new_detail:
            continue
        old_rank = STATUS_RANK.get(old_status, 2)
        new_rank = STATUS_RANK.get(new_status, 2)
        kind = "improved" if new_rank < old_rank else "worsened" if new_rank > old_rank else "changed"
        detail = new_detail if new_detail != old_detail else f"Status changed from {old_status} to {new_status}."
        changes.append(HealthChange(key, str(new.get("title", old.get("title", key))), kind, old_value, new_value, detail))

    old_score = previous.get("score")
    new_score = current.get("score")
    if isinstance(old_score, int) and isinstance(new_score, int) and old_score != new_score:
        kind = "improved" if new_score > old_score else "worsened"
        changes.insert(0, HealthChange(
            "health_score",
            "Overall health score",
            kind,
            str(old_score),
            str(new_score),
            f"The overall score changed by {new_score - old_score:+d} points.",
        ))
    return changes


def render_health_changes(changes: list[HealthChange]) -> str:
    if not changes:
        return "No material diagnostic changes were detected between the two most recent full health checks.\n"
    lines = ["SENTRYPULSE HEALTH CHANGES", "=" * 31, ""]
    for item in changes:
        lines.extend([
            f"[{item.kind.upper()}] {item.title}",
            f"  Before: {item.before}",
            f"  After:  {item.after}",
            f"  Detail: {item.detail}",
            "",
        ])
    return "\n".join(lines).rstrip() + "\n"
