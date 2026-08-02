# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass

from .util import run_command

UNIT_PATTERN = re.compile(r"^[A-Za-z0-9@_.:+-]+\.service$")
SERVICE_OPERATIONS = {"start", "stop", "restart", "enable", "disable"}


@dataclass(frozen=True, slots=True)
class ServiceSample:
    unit: str
    description: str
    load_state: str
    active_state: str
    sub_state: str
    unit_file_state: str
    scope: str = "system"

    @property
    def display_state(self) -> str:
        if self.active_state == "failed":
            return "Failed"
        if self.active_state == "active":
            return "Active"
        if self.active_state == "activating":
            return "Starting"
        if self.active_state == "deactivating":
            return "Stopping"
        return "Inactive"

    @property
    def startup_label(self) -> str:
        state = self.unit_file_state or "unknown"
        return state.replace("-", " ").title()


class ServiceCollector:
    """Read systemd service state without changing it."""

    def sample(self, limit: int = 160) -> list[ServiceSample]:
        services = self._collect_scope("system")
        services.extend(self._collect_scope("user"))
        priority = {"failed": 0, "activating": 1, "active": 2, "deactivating": 3, "inactive": 4}
        services.sort(key=lambda item: (priority.get(item.active_state, 5), item.scope != "system", item.unit.lower()))
        return services[: max(1, limit)]

    def _collect_scope(self, scope: str) -> list[ServiceSample]:
        prefix = ["systemctl"] if scope == "system" else ["systemctl", "--user"]
        code, output = run_command(
            [*prefix, "list-units", "--type=service", "--all", "--no-legend", "--no-pager", "--plain"],
            timeout=20,
        )
        if code != 0:
            return []

        file_states = self._unit_file_states(prefix)
        samples: list[ServiceSample] = []
        for raw_line in output.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            fields = line.split(None, 4)
            if len(fields) < 4:
                continue
            unit, load_state, active_state, sub_state = fields[:4]
            description = fields[4] if len(fields) == 5 else ""
            if not valid_service_unit(unit):
                continue
            samples.append(
                ServiceSample(
                    unit=unit,
                    description=description,
                    load_state=load_state,
                    active_state=active_state,
                    sub_state=sub_state,
                    unit_file_state=file_states.get(unit, "unknown"),
                    scope=scope,
                )
            )
        return samples

    @staticmethod
    def _unit_file_states(prefix: list[str]) -> dict[str, str]:
        code, output = run_command(
            [*prefix, "list-unit-files", "--type=service", "--no-legend", "--no-pager", "--plain"],
            timeout=20,
        )
        if code != 0:
            return {}
        states: dict[str, str] = {}
        for raw_line in output.splitlines():
            fields = raw_line.split()
            if len(fields) >= 2 and valid_service_unit(fields[0]):
                states[fields[0]] = fields[1]
        return states


def valid_service_unit(unit: str) -> bool:
    return bool(UNIT_PATTERN.fullmatch(unit)) and ".." not in unit and "/" not in unit


def service_command(scope: str, operation: str, unit: str) -> list[str] | None:
    if scope not in {"system", "user"} or operation not in SERVICE_OPERATIONS or not valid_service_unit(unit):
        return None
    helper = "/usr/lib/sentrypulse/sentrypulse-control-helper"
    command = [helper, "service", "--scope", scope, "--operation", operation, "--unit", unit]
    if scope == "system":
        return ["pkexec", *command]
    return command


def service_details_command(service: ServiceSample) -> list[str]:
    prefix = ["systemctl"] if service.scope == "system" else ["systemctl", "--user"]
    return [*prefix, "status", service.unit, "--no-pager", "--full"]


def service_logs_command(service: ServiceSample) -> list[str]:
    prefix = ["journalctl"] if service.scope == "system" else ["journalctl", "--user"]
    return [*prefix, "-u", service.unit, "-n", "160", "--no-pager", "--output=short-iso"]
