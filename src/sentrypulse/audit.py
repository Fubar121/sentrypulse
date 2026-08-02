# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .util import STATE_DIR, now_iso


@dataclass(frozen=True, slots=True)
class AuditEntry:
    timestamp: str
    event: str
    severity: str
    message: str
    action_id: str = ""
    metadata: dict[str, Any] | None = None


class AuditLog:
    """Append-only local JSONL audit trail for supervised AI, process and service actions."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (STATE_DIR / "ai-control-audit.jsonl")
        self._lock = threading.Lock()

    def record(
        self,
        event: str,
        message: str,
        *,
        severity: str = "informational",
        action_id: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> None:
        entry = AuditEntry(now_iso(), event, severity, message, action_id, metadata or {})
        payload = (json.dumps(asdict(entry), ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            descriptor = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.write(descriptor, payload)
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            os.chmod(self.path, 0o600)

    def recent(self, limit: int = 200) -> list[AuditEntry]:
        try:
            lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        entries: list[AuditEntry] = []
        for line in lines[-max(1, limit):]:
            try:
                raw = json.loads(line)
                entries.append(
                    AuditEntry(
                        timestamp=str(raw.get("timestamp", "")),
                        event=str(raw.get("event", "unknown")),
                        severity=str(raw.get("severity", "informational")),
                        message=str(raw.get("message", "")),
                        action_id=str(raw.get("action_id", "")),
                        metadata=raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {},
                    )
                )
            except (ValueError, TypeError):
                continue
        return entries

    def render_text(self, limit: int = 200) -> str:
        entries = self.recent(limit)
        if not entries:
            return "No supervised control audit events have been recorded yet."
        lines = [f"SentryPulse control audit trail: {self.path}", ""]
        for item in reversed(entries):
            action = f" [{item.action_id}]" if item.action_id else ""
            lines.append(f"{item.timestamp}  {item.severity.upper():13}  {item.event}{action}")
            lines.append(f"  {item.message}")
            if item.metadata:
                compact = ", ".join(f"{key}={value}" for key, value in sorted(item.metadata.items()))
                lines.append(f"  {compact}")
            lines.append("")
        return "\n".join(lines).rstrip()
