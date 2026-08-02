# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import shlex
from dataclasses import dataclass

from .actions import ActionSpec

PERMISSION_LEVELS = ("locked", "observe", "recommend", "approved_execution")
PERMISSION_LABELS = {
    "locked": "Locked",
    "observe": "Observe",
    "recommend": "Recommend",
    "approved_execution": "Approved Execution",
}

RISK_LABELS = {
    "low": "Low risk",
    "medium": "Medium risk",
    "high": "High risk",
}

MEDIUM_RISK_ACTIONS = {
    "backup.run",
    "backup.verify",
    "backup.restore-test",
    "firmware.refresh",
    "maintenance.flatpak-update",
    "power.saver",
    "power.balanced",
    "power.performance",
    "security.scan",
    "security.lynis",
}

HIGH_RISK_ACTIONS = {
    "security.repair-clamav",
}

ROLLBACK_HINTS = {
    "power.saver": "Switch back to the Balanced power profile.",
    "power.performance": "Switch back to the Balanced power profile.",
    "power.balanced": "Select the previous power profile.",
    "maintenance.flatpak-update": "Flatpak updates are not automatically rolled back; review affected app history first.",
    "firmware.refresh": "Metadata refresh changes no firmware and needs no rollback.",
    "backup.run": "A new Restic snapshot is additive; existing snapshots are not overwritten.",
    "backup.verify": "Verification is read-only and needs no rollback.",
    "backup.restore-test": "The test restores into temporary storage and removes it afterward.",
    "security.scan": "The configured scan reports findings and does not silently delete files.",
}

AFFECTED_AREAS = {
    "backup": "Encrypted backup repository and local backup state",
    "security": "Security services or security applications",
    "performance": "Current user performance and power settings",
    "devices": "Device integration and firmware tooling",
    "maintenance": "Package, update, storage, or maintenance tools",
    "monitor": "Built-in live system monitoring",
}


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    allowed: bool
    reason: str


class AIControlPolicy:
    """Deterministic permission and risk policy for AI-proposed actions."""

    @staticmethod
    def normalize_permission(value: str) -> str:
        return value if value in PERMISSION_LEVELS else "recommend"

    @staticmethod
    def risk_for(spec: ActionSpec) -> str:
        if spec.id.startswith("process."):
            return "high" if spec.id.endswith(".kill") or spec.privileged else "medium"
        if spec.id.startswith("service."):
            if ".stop." in spec.id or ".disable." in spec.id or spec.privileged:
                return "high"
            return "medium"
        if spec.privileged or spec.id.startswith("install.") or spec.id in HIGH_RISK_ACTIONS:
            return "high"
        if spec.id in MEDIUM_RISK_ACTIONS:
            return "medium"
        return "low"

    @staticmethod
    def command_preview(spec: ActionSpec) -> tuple[bool, str]:
        if spec.kind == "route":
            return True, f"Open SentryPulse section: {spec.route}"
        try:
            command = spec.command_factory()
        except Exception as exc:  # defensive: preview must never crash the UI
            return False, f"Preview unavailable: {exc}"
        if not command:
            return False, "Required command or application is not currently available."
        return True, shlex.join(command)

    @staticmethod
    def rollback_hint(spec: ActionSpec) -> str:
        if spec.id in ROLLBACK_HINTS:
            return ROLLBACK_HINTS[spec.id]
        if spec.id.startswith("process."):
            return "A terminated process cannot be resumed by SentryPulse. Relaunch the application or service if needed."
        if spec.id.startswith("service."):
            if ".stop." in spec.id:
                return "Start the same service again after reviewing why it was stopped."
            if ".disable." in spec.id:
                return "Enable the same service again if it should start at boot."
            if ".enable." in spec.id:
                return "Disable the same service if automatic startup is not wanted."
            return "Review the service status and restart or stop it if the new state is not acceptable."
        if spec.id.startswith("install."):
            return "Removal is never automatic. Review the installed packages before choosing a manual rollback."
        if spec.id.startswith(("devices.", "performance.", "maintenance.", "security.", "firmware.")):
            return "This opens or runs a registered SentryPulse tool; review its own changes before rollback."
        return "No automatic rollback is defined. SentryPulse will verify system health after execution."

    @staticmethod
    def affected_area(spec: ActionSpec) -> str:
        if spec.id.startswith("process."):
            return "Selected running process and any unsaved work owned by it"
        if spec.id.startswith("service."):
            return "Selected systemd service and the applications or system functions that depend on it"
        route = (spec.route or spec.id.split(".", 1)[0]).split("/", 1)[0]
        return AFFECTED_AREAS.get(route, "Registered SentryPulse component")

    @staticmethod
    def can_recommend(permission: str) -> PolicyDecision:
        normalized = AIControlPolicy.normalize_permission(permission)
        if normalized in {"recommend", "approved_execution"}:
            return PolicyDecision(True, "Action planning is enabled.")
        if normalized == "observe":
            return PolicyDecision(False, "Observe mode can explain diagnostics but cannot build executable plans.")
        return PolicyDecision(False, "AI Control is locked.")

    @staticmethod
    def can_execute(permission: str, spec: ActionSpec, catalog: dict[str, ActionSpec]) -> PolicyDecision:
        normalized = AIControlPolicy.normalize_permission(permission)
        if normalized != "approved_execution":
            return PolicyDecision(False, "Switch AI Control to Approved Execution before approving a registered action.")
        if spec.id not in catalog:
            return PolicyDecision(False, "The action is not present in the registered SentryPulse catalog.")
        available, detail = AIControlPolicy.command_preview(spec)
        if not available:
            return PolicyDecision(False, detail)
        return PolicyDecision(True, "The action is registered and still requires explicit approval.")
