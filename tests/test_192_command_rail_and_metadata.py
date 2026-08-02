# SPDX-License-Identifier: MPL-2.0
from pathlib import Path
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]


def test_sentinel_uses_bottom_command_rail_without_duplicate_status():
    text = (ROOT / "src/sentrypulse/sentinel.py").read_text()
    assert "def _build_command_bar" in text
    assert "System Briefing" in text
    assert "Exit Sentinel" in text
    assert "Kill Agent" in text
    assert 'self._panel("QUICK ACTIONS"' not in text
    assert "self.nominal_label" not in text
    assert "self.left_status" not in text
    assert "root.set_margin_bottom(0)" in text


def test_appstream_declares_license_developer_rating_and_release():
    path = ROOT / "data/io.sentrypulse.app.metainfo.xml"
    root = ET.parse(path).getroot()
    assert root.findtext("project_license") == "MPL-2.0"
    assert root.findtext("metadata_license") == "CC0-1.0"
    assert root.find("developer/name") is not None
    assert root.find("content_rating") is not None
    releases = root.find("releases")
    assert releases is not None
    assert releases.find("release[@version='1.9.2']") is not None


def test_repository_plan_is_honest_about_current_distribution():
    text = (ROOT / "REPOSITORY-PLAN.md").read_text()
    assert "aptly" in text
    assert "Until the repository exists" in text
    assert "Do not use `apt-key`" in text
