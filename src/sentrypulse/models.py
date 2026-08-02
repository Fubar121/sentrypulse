# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any


@dataclass(slots=True)
class CheckResult:
    key: str
    title: str
    status: str
    value: str
    detail: str
    severity: int = 0
    action_hint: str = ""
    category: str = "system"
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def healthy(self) -> bool:
        return self.status in {"healthy", "informational"}

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class HealthSnapshot:
    checked_at: str
    score: int
    overall_status: str
    results: dict[str, CheckResult]
    issues: list[str]
    notices: list[str]

    @classmethod
    def create(
        cls,
        score: int,
        overall_status: str,
        results: dict[str, CheckResult],
        issues: list[str],
        notices: list[str],
    ) -> "HealthSnapshot":
        return cls(
            checked_at=datetime.now().astimezone().isoformat(timespec="seconds"),
            score=score,
            overall_status=overall_status,
            results=results,
            issues=issues,
            notices=notices,
        )


@dataclass(slots=True)
class TaskResult:
    returncode: int
    output: str
    command: list[str]
    started_at: str
    finished_at: str

    @property
    def succeeded(self) -> bool:
        return self.returncode == 0


@dataclass(slots=True)
class NotificationItem:
    id: str
    severity: str
    title: str
    message: str
    source: str
    timestamp: str
    unread: bool = True
    route: str = ""
    action_label: str = ""
    action_id: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)
