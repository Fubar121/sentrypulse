# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import threading
from typing import Any
from uuid import uuid4

from .models import NotificationItem
from .util import STATE_DIR, load_json, now_iso, save_json


class NotificationStore:
    """Persistent notification state with coalesced background writes.

    GTK callbacks mutate the in-memory list immediately. Disk persistence is
    serialized on a tiny worker so an fsync cannot freeze the interface. When
    several changes arrive together, only the newest pending snapshot is kept.
    """

    def __init__(self, limit: int = 200) -> None:
        self.path = STATE_DIR / "notifications.json"
        self.limit = limit
        self.items: list[NotificationItem] = []
        self._save_lock = threading.Lock()
        self._pending_payload: list[dict[str, Any]] | None = None
        self._writer_running = False
        self._save_idle = threading.Event()
        self._save_idle.set()
        self.last_save_error = ""
        self.load()

    def load(self) -> None:
        raw = load_json(self.path, [])
        items: list[NotificationItem] = []
        if isinstance(raw, list):
            for item in raw:
                if not isinstance(item, dict):
                    continue
                try:
                    items.append(NotificationItem(**item))
                except TypeError:
                    continue
        self.items = items[: self.limit]

    def _snapshot(self) -> list[dict[str, Any]]:
        return [item.as_dict() for item in self.items[: self.limit]]

    def save(self) -> None:
        """Queue the newest state for serialized background persistence."""
        payload = self._snapshot()
        with self._save_lock:
            self._pending_payload = payload
            self._save_idle.clear()
            if self._writer_running:
                return
            self._writer_running = True
        threading.Thread(
            target=self._write_pending,
            name="sentrypulse-notification-save",
            daemon=False,
        ).start()

    def _write_pending(self) -> None:
        while True:
            with self._save_lock:
                payload = self._pending_payload
                self._pending_payload = None
                if payload is None:
                    self._writer_running = False
                    self._save_idle.set()
                    return
            try:
                save_json(self.path, payload)
                self.last_save_error = ""
            except OSError as exc:
                # The UI state remains valid. A later mutation retries using the
                # newest full snapshot instead of replaying stale operations.
                self.last_save_error = str(exc)

    def wait_for_pending_save(self, timeout: float = 2.0) -> bool:
        """Wait for tests or orderly shutdown paths to observe persistence."""
        return self._save_idle.wait(timeout)

    def add(
        self,
        severity: str,
        title: str,
        message: str,
        source: str = "system",
        *,
        route: str = "",
        action_label: str = "",
        action_id: str = "",
        unread: bool = True,
    ) -> NotificationItem:
        item = NotificationItem(
            id=str(uuid4()),
            severity=severity,
            title=title,
            message=message,
            source=source,
            timestamp=now_iso("minutes"),
            unread=unread,
            route=route,
            action_label=action_label,
            action_id=action_id,
        )
        self.items.insert(0, item)
        self.items = self.items[: self.limit]
        self.save()
        return item

    def mark_read(self, item_id: str) -> None:
        for item in self.items:
            if item.id == item_id:
                item.unread = False
                break
        self.save()

    def mark_all_read(self) -> None:
        for item in self.items:
            item.unread = False
        self.save()

    def clear_read(self) -> None:
        self.items = [item for item in self.items if item.unread]
        self.save()

    def clear_all(self) -> None:
        self.items = []
        self.save()

    @property
    def unread_count(self) -> int:
        return sum(1 for item in self.items if item.unread)
