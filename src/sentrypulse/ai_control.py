# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

from dataclasses import dataclass
from secrets import token_hex

from .actions import ActionSpec
from .models import CheckResult, HealthSnapshot
from .policy import AIControlPolicy


@dataclass(frozen=True, slots=True)
class ProposedAction:
    proposal_id: str
    action_id: str
    label: str
    description: str
    reason: str
    risk: str
    command_preview: str
    available: bool
    privileged: bool
    affected_area: str
    rollback_hint: str
    route: str


KEYWORD_ACTIONS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("backup", "restic"), ("backup.status", "backup.verify")),
    (("restore", "restore test"), ("backup.restore-test",)),
    (("snapshot", "timeshift"), ("backup.timeshift",)),
    (("firewall", "ufw"), ("security.firewall",)),
    (("antivirus", "clamav", "virus"), ("security.scan",)),
    (("security audit", "lynis", "audit"), ("security.lynis",)),
    (("update", "updates", "upgrade"), ("maintenance.updater", "maintenance.flatpak-update")),
    (("storage", "disk space", "cleanup", "clean up"), ("maintenance.cleanup",)),
    (("logs", "boot error", "errors"), ("maintenance.logs",)),
    (("firmware", "bios"), ("firmware.refresh", "firmware.review")),
    (("syncthing", "sync devices"), ("devices.syncthing",)),
    (("install phone integration", "install gsconnect", "install kde connect", "install zorin connect"), ("install.phone-integration",)),
    (("phone", "phone integration", "zorin connect", "gsconnect", "kde connect"), ("devices.phone-integration",)),
    (("opensnitch", "outbound firewall"), ("devices.opensnitch",)),
    (("gaming", "game mode", "mangohud"), ("performance.live-monitor", "power.performance")),
    (("performance", "faster"), ("performance.live-monitor", "power.performance")),
    (("balanced",), ("power.balanced",)),
    (("power saver", "battery"), ("power.saver",)),
)


def _result_actions(result: CheckResult) -> tuple[str, ...]:
    key = result.key
    value = result.value.lower()
    detail = result.detail.lower()
    if key == "firewall":
        return ("install.ufw",) if "not installed" in value else ("security.firewall",)
    if key == "clamav":
        return ("install.clamav",) if "not installed" in value else ("security.repair-clamav", "security.scan")
    if key == "downloads_scan":
        return ("security.scan",)
    if key == "lynis":
        return ("install.lynis",) if "not installed" in value else ("security.lynis",)
    if key == "flatseal":
        return ("install.flatseal",) if "not installed" in value else ("security.flatseal",)
    if key == "backup":
        return ("backup.run", "backup.status")
    if key == "backup_verify":
        return ("backup.verify", "backup.restore-test")
    if key == "timeshift":
        return ("install.timeshift",) if "not installed" in value else ("backup.timeshift",)
    if key == "storage":
        return ("maintenance.cleanup",)
    if key == "smart":
        return ("install.smart",) if "missing" in value or "install" in detail else ()
    if key == "services":
        return ("maintenance.logs",)
    if key == "temperature":
        return ("performance.live-monitor", "power.balanced")
    if key == "zram":
        return ("install.zram",) if "not installed" in value else ("performance.live-monitor",)
    if key == "updates":
        return ("maintenance.updater",)
    if key == "flatpak_updates":
        return ("maintenance.flatpak-update",)
    if key == "firmware":
        return ("firmware.refresh", "firmware.review")
    if key == "syncthing":
        return ("install.syncthing",) if "not installed" in value else ("devices.syncthing",)
    if key == "opensnitch":
        return ("install.opensnitch",) if "not installed" in value else ("devices.opensnitch",)
    if key == "phone_integration":
        return ("install.phone-integration",) if "not installed" in value else ("devices.phone-integration",)
    if key in {"gamemode", "mangohud"}:
        return ("install.gaming",) if "not installed" in value else ("performance.live-monitor",)
    return ()


class AIControlEngine:
    """Builds plans only from registered SentryPulse actions."""

    def __init__(self, catalog: dict[str, ActionSpec]) -> None:
        self.catalog = catalog
        self.policy = AIControlPolicy()

    def build_plan(
        self,
        snapshot: HealthSnapshot,
        question: str = "",
        limit: int = 8,
        *,
        allow_install_recommendations: bool = True,
    ) -> list[ProposedAction]:
        query = question.strip().lower()
        ordered_ids: list[str] = []
        reasons: dict[str, str] = {}

        def add(action_id: str, reason: str) -> None:
            if not allow_install_recommendations and action_id.startswith("install."):
                return
            if action_id in self.catalog and action_id not in ordered_ids:
                ordered_ids.append(action_id)
                reasons[action_id] = reason

        for keywords, action_ids in KEYWORD_ACTIONS:
            if any(keyword in query for keyword in keywords):
                for action_id in action_ids:
                    add(action_id, "Matched the requested task using the registered action catalog.")

        general_request = not query or any(word in query for word in ("health", "fix", "safe", "attention", "first", "plan"))
        if general_request or not ordered_ids:
            results = sorted(snapshot.results.values(), key=lambda item: (-item.severity, item.title.lower()))
            for result in results:
                if result.severity < 1:
                    continue
                for action_id in _result_actions(result):
                    add(action_id, f"{result.title}: {result.detail}")

        proposals: list[ProposedAction] = []
        for action_id in ordered_ids[: max(1, limit)]:
            spec = self.catalog[action_id]
            available, preview = self.policy.command_preview(spec)
            proposals.append(
                ProposedAction(
                    proposal_id=token_hex(6),
                    action_id=spec.id,
                    label=spec.label,
                    description=spec.description,
                    reason=reasons.get(spec.id, "Selected from the current diagnostic evidence."),
                    risk=self.policy.risk_for(spec),
                    command_preview=preview,
                    available=available,
                    privileged=spec.privileged or preview.startswith(("pkexec ", "sudo ")) or " sudo " in f" {preview} ",
                    affected_area=self.policy.affected_area(spec),
                    rollback_hint=self.policy.rollback_hint(spec),
                    route=spec.route,
                )
            )
        return proposals

    def proposal_for_action(self, spec: ActionSpec, reason: str) -> ProposedAction:
        """Wrap a runtime-collected action in the same deterministic approval model."""
        available, preview = self.policy.command_preview(spec)
        return ProposedAction(
            proposal_id=token_hex(6),
            action_id=spec.id,
            label=spec.label,
            description=spec.description,
            reason=reason,
            risk=self.policy.risk_for(spec),
            command_preview=preview,
            available=available,
            privileged=spec.privileged or preview.startswith(("pkexec ", "sudo ")) or " sudo " in f" {preview} ",
            affected_area=self.policy.affected_area(spec),
            rollback_hint=self.policy.rollback_hint(spec),
            route=spec.route,
        )

    @staticmethod
    def summary(plan: list[ProposedAction]) -> str:
        if not plan:
            return "No registered action matched the request or current diagnostic warnings."
        lines = [f"Prepared {len(plan)} registered action{'s' if len(plan) != 1 else ''}. Nothing has been executed."]
        for index, item in enumerate(plan, start=1):
            availability = "ready" if item.available else "unavailable"
            privilege = " • authorization required" if item.privileged else ""
            lines.append(f"{index}. {item.label} — {item.risk} risk • {availability}{privilege}. {item.reason}")
        lines.append("Open Action Plan to inspect commands, approve one step at a time, or reject them.")
        return "\n".join(lines)
