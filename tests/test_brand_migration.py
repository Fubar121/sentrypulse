# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from sentrypulse import APP_ID, APP_NAME, __version__
from sentrypulse import util


def test_sentrypulse_identity_is_complete() -> None:
    assert APP_NAME == "SentryPulse"
    assert APP_ID == "io.sentrypulse.app"
    assert __version__ == "1.9.5"

    root = Path(__file__).parents[1]
    desktop = (root / "data" / "sentrypulse.desktop").read_text()
    control = (root / "packaging" / "DEBIAN" / "control").read_text()
    ui = "".join(p.read_text() for p in sorted((root / "src" / "sentrypulse").glob("ui*.py")))

    assert "Name=SentryPulse" in desktop
    assert "Exec=sentrypulse" in desktop
    assert "Icon=io.sentrypulse.app" in desktop
    assert "StartupWMClass=io.sentrypulse.app" in desktop
    assert "Package: sentrypulse" in control
    assert "Provides: zorin-mission-control" in control
    assert "Replaces: zorin-mission-control" in control
    assert "Breaks: zorin-mission-control" in control
    assert "Mission Control" not in ui


def test_legacy_user_data_is_copied_without_deleting_source(tmp_path: Path) -> None:
    config_root = tmp_path / "config"
    state_root = tmp_path / "state"
    cache_root = tmp_path / "cache"
    old_config = config_root / "zorin-mission-control"
    new_config = config_root / "sentrypulse"
    old_state = state_root / "zorin-mission-control"
    new_state = state_root / "sentrypulse"
    old_cache = cache_root / "zorin-mission-control"
    new_cache = cache_root / "sentrypulse"

    old_config.mkdir(parents=True)
    old_state.mkdir(parents=True)
    old_cache.mkdir(parents=True)
    (old_config / "settings.json").write_text(json.dumps({"ai_enabled": False}))
    (old_state / "ai-control-audit.jsonl").write_text('{"event":"legacy"}\n')
    (old_cache / "sample.cache").write_text("cached")

    autostart = config_root / "autostart"
    autostart.mkdir(parents=True)
    legacy_entry = autostart / "zorin-mission-control-health.desktop"
    legacy_entry.write_text(
        "Name=Zorin Mission Control Health\n"
        "Exec=zorin-mission-control-health --startup --notify\n"
        "Icon=com.zorinmissioncontrol.app\n"
    )

    with (
        patch.object(util, "XDG_CONFIG_ROOT", config_root),
        patch.object(util, "CONFIG_DIR", new_config),
        patch.object(util, "STATE_DIR", new_state),
        patch.object(util, "CACHE_DIR", new_cache),
        patch.object(util, "LEGACY_CONFIG_DIR", old_config),
        patch.object(util, "LEGACY_STATE_DIR", old_state),
        patch.object(util, "LEGACY_CACHE_DIR", old_cache),
    ):
        assert util.migrate_legacy_user_data() is True

    assert json.loads((new_config / "settings.json").read_text())["ai_enabled"] is False
    assert (new_state / "ai-control-audit.jsonl").read_text() == '{"event":"legacy"}\n'
    assert (new_cache / "sample.cache").read_text() == "cached"
    assert not legacy_entry.exists(), "The active legacy autostart entry must not run twice"
    assert (autostart / "zorin-mission-control-health.desktop.disabled-by-sentrypulse").exists()

    migrated_entry = (autostart / "sentrypulse-health.desktop").read_text()
    assert "Name=SentryPulse Health" in migrated_entry
    assert "Exec=sentrypulse-health" in migrated_entry
    assert "Icon=io.sentrypulse.app" in migrated_entry
    assert (new_config / ".migrated-from-zorin-mission-control").exists()
