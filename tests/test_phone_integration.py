# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from sentrypulse.actions import action_catalog
from sentrypulse.ai_control import AIControlEngine
from sentrypulse.models import CheckResult, HealthSnapshot
from sentrypulse.platform_support import (
    PHONE_PROVIDERS,
    PhoneIntegrationState,
    SystemProfile,
    detect_phone_integration,
)


def _profile(*, distro: str = "ubuntu", desktop: str = "gnome", label: str = "GNOME") -> SystemProfile:
    return SystemProfile(
        distro_id=distro,
        distro_name=distro.title(),
        distro_like=("debian",),
        desktop=desktop,
        desktop_label=label,
        package_manager="apt",
    )


def test_gnome_recommends_gsconnect_outside_zorin() -> None:
    profile = _profile()

    def package_state(provider, _profile):
        package = provider.package_candidates[0]
        return package, provider.key == "gsconnect"

    with (
        patch("sentrypulse.platform_support.detect_system_profile", return_value=profile),
        patch("sentrypulse.platform_support._provider_installed", return_value=False),
        patch("sentrypulse.platform_support._install_package", side_effect=package_state),
    ):
        state = detect_phone_integration()

    assert state.provider is None
    assert state.recommended_provider is not None
    assert state.recommended_provider.name == "GSConnect"
    assert state.install_package == "gnome-shell-extension-gsconnect"
    assert state.install_available is True


def test_zorin_prefers_zorin_connect_when_available() -> None:
    profile = _profile(distro="zorin")

    def package_state(provider, _profile):
        package = provider.package_candidates[0]
        return package, provider.key == "zorin_connect"

    with (
        patch("sentrypulse.platform_support.detect_system_profile", return_value=profile),
        patch("sentrypulse.platform_support._provider_installed", return_value=False),
        patch("sentrypulse.platform_support._install_package", side_effect=package_state),
    ):
        state = detect_phone_integration()

    assert state.recommended_provider is not None
    assert state.recommended_provider.name == "Zorin Connect"
    assert state.install_package == "zorin-connect"


def test_kde_recommends_kde_connect() -> None:
    profile = _profile(distro="debian", desktop="kde", label="KDE Plasma")

    def package_state(provider, _profile):
        package = provider.package_candidates[0]
        return package, provider.key == "kde_connect"

    with (
        patch("sentrypulse.platform_support.detect_system_profile", return_value=profile),
        patch("sentrypulse.platform_support._provider_installed", return_value=False),
        patch("sentrypulse.platform_support._install_package", side_effect=package_state),
    ):
        state = detect_phone_integration()

    assert state.recommended_provider is not None
    assert state.recommended_provider.name == "KDE Connect"
    assert state.install_package == "kdeconnect"


def test_phone_health_actions_use_neutral_registered_ids() -> None:
    catalog = action_catalog()
    snapshot = HealthSnapshot.create(
        100,
        "healthy",
        {
            "phone_integration": CheckResult(
                "phone_integration",
                "Phone Integration",
                "not_configured",
                "Not installed",
                "GSConnect is recommended for GNOME",
                0,
                "Install GSConnect",
                "devices",
            )
        },
        [],
        [],
    )
    plan = AIControlEngine(catalog).build_plan(snapshot, "install phone integration")
    action_ids = {item.action_id for item in plan}
    assert "install.phone-integration" in action_ids
    assert "devices.phone-integration" in catalog
    assert "install.phone-integration" in catalog
    assert "devices.zorin-connect" in catalog  # Compatibility alias only.


def test_current_ui_uses_phone_integration_wording() -> None:
    root = Path(__file__).parents[1]
    ui = (root / "src" / "sentrypulse" / "ui.py").read_text()
    actions = (root / "src" / "sentrypulse" / "actions.py").read_text()
    assert '"phone_integration", "Phone Integration"' in ui
    assert '"devices.phone-integration"' in ui
    assert '"install.phone-integration"' in ui
    assert "Install Zorin Connect" not in ui
    assert '"Install Phone Integration"' in actions


def test_provider_catalog_is_explicit_and_small() -> None:
    assert {provider.name for provider in PHONE_PROVIDERS} == {
        "Zorin Connect",
        "GSConnect",
        "KDE Connect",
    }
