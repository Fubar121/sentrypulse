# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import patch

from sentrypulse.models import NotificationItem
from sentrypulse.notifications import NotificationStore


def _item(item_id: str, unread: bool) -> NotificationItem:
    return NotificationItem(
        id=item_id,
        severity="informational",
        title=f"Message {item_id}",
        message="Test notification",
        source="test",
        timestamp="2026-07-30T23:00-04:00",
        unread=unread,
    )


def test_clear_read_returns_before_slow_atomic_save(tmp_path: Path) -> None:
    real_writes: list[list[dict[str, object]]] = []

    def slow_save(_path: Path, data: list[dict[str, object]]) -> None:
        time.sleep(0.20)
        real_writes.append(data)

    with patch("sentrypulse.notifications.STATE_DIR", tmp_path), patch(
        "sentrypulse.notifications.save_json", side_effect=slow_save
    ):
        store = NotificationStore()
        store.items = [_item("read", False), _item("unread", True)]
        started = time.monotonic()
        store.clear_read()
        elapsed = time.monotonic() - started

        assert elapsed < 0.10
        assert [item.id for item in store.items] == ["unread"]
        assert store.wait_for_pending_save(1.0)
        assert real_writes[-1][0]["id"] == "unread"


def test_rapid_notification_changes_coalesce_to_latest_snapshot(tmp_path: Path) -> None:
    writes: list[list[dict[str, object]]] = []

    def slow_save(_path: Path, data: list[dict[str, object]]) -> None:
        time.sleep(0.05)
        writes.append(data)

    with patch("sentrypulse.notifications.STATE_DIR", tmp_path), patch(
        "sentrypulse.notifications.save_json", side_effect=slow_save
    ):
        store = NotificationStore()
        store.items = [_item("one", False), _item("two", True)]
        store.clear_read()
        store.add("healthy", "Newest", "Newest state", source="test")
        store.mark_all_read()

        assert store.wait_for_pending_save(1.0)
        assert writes
        final = writes[-1]
        assert len(final) == 2
        assert all(item["unread"] is False for item in final)


def test_notification_popover_handlers_do_not_double_refresh() -> None:
    source = (Path(__file__).parents[1] / "src" / "sentrypulse" / "widgets.py").read_text()
    block = source[source.index("    def _mark_all_read"):source.index("    def refresh")]
    assert "self.refresh()" not in block
    assert block.count("self.on_changed()") == 4
