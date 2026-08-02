# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0

from __future__ import annotations

from dataclasses import dataclass

THEME_VALUES = ("system", "light", "dark", "sentinel")
THEME_LABELS = {
    "system": "System",
    "light": "Light",
    "dark": "Dark",
    "sentinel": "Sentinel",
}


@dataclass(frozen=True, slots=True)
class DesignTokens:
    """Shared layout values for SentryPulse-created GTK widgets.

    GTK CSS remains the authority for colors and typography. These values keep
    programmatic margins and timing consistent across windows and modes.
    """

    page_margin: int = 28
    compact_margin: int = 18
    card_spacing: int = 12
    section_spacing: int = 16
    transition_ms: int = 180
    sentinel_refresh_ms: int = 1000
    sentinel_animation_ms: int = 48


TOKENS = DesignTokens()


def normalize_theme(value: str) -> str:
    value = str(value or "system").strip().lower()
    return value if value in THEME_VALUES else "system"
