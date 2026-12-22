# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from sentrypulse.actions import action_catalog
from sentrypulse.ai_control import AIControlEngine
from sentrypulse.audit import AuditLog
from sentrypulse.models import CheckResult, HealthSnapshot
from sentrypulse.policy import AIControlPolicy


class AIControlTests(unittest.TestCase):
    def setUp(self) -> None:
        self.catalog = action_catalog()
        self.snapshot = HealthSnapshot.create(
            70,
            "warning",
            {
                "backup_verify": CheckResult(
                    "backup_verify", "Backup proof", "warning", "Proof overdue",
                    "Restore proof is stale", 2, "Run verification", "backup"
                ),
                "updates": CheckResult(
                    "updates", "System updates", "attention", "3 available",
                    "Updates are available", 1, "Open Software Updater", "maintenance"
                ),
            },
            ["Backup proof needs attention"],
            ["System updates are available"],
        )

    def test_plan_uses_registered_actions_only(self) -> None:
        plan = AIControlEngine(self.catalog).build_plan(self.snapshot, "fix anything safe")
        self.assertTrue(plan)
        self.assertTrue(all(item.action_id in self.catalog for item in plan))
        self.assertIn("backup.verify", {item.action_id for item in plan})

    def test_recommend_mode_cannot_execute(self) -> None:
        policy = AIControlPolicy()
        spec = self.catalog["backup.verify"]
        self.assertFalse(policy.can_execute("recommend", spec, self.catalog).allowed)

    def test_audit_is_append_only_and_private(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "audit.jsonl"
            audit = AuditLog(path)
            audit.record("test", "event")
            audit.record("test_two", "event two")
            self.assertEqual(len(audit.recent()), 2)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()


def test_permission_menu_is_explicit_and_visible() -> None:
    from pathlib import Path

    ui_source = (Path(__file__).parents[1] / "src" / "sentrypulse" / "ui.py").read_text()
    assert "Gtk.MenuButton(label=PERMISSION_LABELS[current_permission])" in ui_source
    assert "set_size_request(190, -1)" in ui_source
    assert "ai_permission_drop" not in ui_source
    assert "_ai_permission_changed" not in ui_source


def test_install_recommendations_can_be_disabled() -> None:
    catalog = action_catalog()
    snapshot = HealthSnapshot.create(
        95,
        "attention",
        {
            "syncthing": CheckResult(
                "syncthing",
                "Syncthing",
                "not_configured",
                "Not installed",
                "Optional module is not configured",
                1,
                "Install Syncthing",
                "devices",
            )
        },
        [],
        ["Syncthing is optional"],
    )
    plan = AIControlEngine(catalog).build_plan(
        snapshot,
        "fix anything safe",
        allow_install_recommendations=False,
    )
    assert all(not item.action_id.startswith("install.") for item in plan)


def test_preferences_center_is_visible_and_sectioned() -> None:
    from pathlib import Path

    pkg = Path(__file__).parents[1] / "src" / "sentrypulse"
    ui_source = (pkg / "ui_dialogs.py").read_text()
    nav_source = (pkg / "ui.py").read_text()
    assert 'header.set_title_widget(Gtk.Label(label="Preferences & Tools"))' in ui_source
    assert 'stack.set_vexpand(True)' in ui_source
    assert 'stack.add_titled(ai_scroll, "ai", "AI Control")' in ui_source
    assert 'stack.add_titled(recommendations_scroll, "recommendations", "Recommendations")' in ui_source
    assert '("recommendations", "Recommendations", "starred-symbolic")' in nav_source
    assert 'stack.add_titled(updates_scroll, "updates", "Updates")' in ui_source


def test_new_preference_defaults_are_safe() -> None:
    from sentrypulse.settings import DEFAULTS

    assert DEFAULTS["ai_enabled"] is True
    assert DEFAULTS["ai_include_optional_modules"] is False
    assert DEFAULTS["ai_include_live_monitor"] is True
    assert DEFAULTS["ai_allow_install_recommendations"] is True
    assert DEFAULTS["check_backups"] is True
    assert DEFAULTS["refresh_after_actions"] is True


def test_text_windows_expand_to_fill_dialog() -> None:
    from pathlib import Path

    ui_source = (Path(__file__).parents[1] / "src" / "sentrypulse" / "ui.py").read_text()
    assert "scroll.set_vexpand(True)" in ui_source
    assert "scroll.set_hexpand(True)" in ui_source
    assert "scroll.set_min_content_height(420)" in ui_source


def test_opensnitch_recognizes_current_and_legacy_units() -> None:
    from pathlib import Path

    health_source = (Path(__file__).parents[1] / "src" / "sentrypulse" / "health.py").read_text()
    assert '("opensnitch.service", "opensnitchd.service")' in health_source
    assert '"Interface only"' in health_source
    assert '"Daemon installed, service missing"' in health_source


def test_opensnitch_current_service_reports_active() -> None:
    from unittest.mock import patch
    from sentrypulse import health

    def active(unit: str, *, user: bool = False) -> bool:
        return unit == "opensnitch.service" and not user

    with (
        patch.object(health.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}" if name in {"opensnitch-ui", "opensnitchd"} else None),
        patch.object(health, "_package_installed", return_value=False),
        patch.object(health, "_systemctl_active", side_effect=active),
        patch.object(health, "_systemctl_enabled", return_value=True),
        patch.object(health, "_systemctl_unit_exists", return_value=True),
    ):
        result = health._check_opensnitch()

    assert result.status == "healthy"
    assert result.value == "Active"
    assert result.metadata["active"] is True
    assert "opensnitch.service" in result.detail


def test_opensnitch_gui_only_is_reported_precisely() -> None:
    from unittest.mock import patch
    from sentrypulse import health

    with (
        patch.object(health.shutil, "which", side_effect=lambda name: "/usr/bin/opensnitch-ui" if name == "opensnitch-ui" else None),
        patch.object(health, "_package_installed", return_value=False),
        patch.object(health, "_systemctl_active", return_value=False),
        patch.object(health, "_systemctl_enabled", return_value=False),
        patch.object(health, "_systemctl_unit_exists", return_value=False),
    ):
        result = health._check_opensnitch()

    assert result.status == "informational"
    assert result.value == "Interface only"
    assert result.metadata["gui_present"] is True
    assert result.metadata["daemon_present"] is False
