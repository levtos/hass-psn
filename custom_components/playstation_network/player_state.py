"""Identity and state decisions for the console and app media players (HA-free)."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any

PS5 = "PS5"
PS4 = "PS4"
MOBILE_APP = "MOBILE_APP"
CONSOLE_PLATFORMS = (PS5, PS4)


def player_unique_id(username: str, platform: str) -> str:
    """Return the fixed unique ID of a media player."""
    return f"{username.lower()}_{platform.lower()}_console"


def select_console_platform(username: str, existing_unique_ids: Collection[str]) -> str:
    """Choose the console identity from registered players, never from live data."""
    if (
        player_unique_id(username, PS4) in existing_unique_ids
        and player_unique_id(username, PS5) not in existing_unique_ids
    ):
        return PS4
    return PS5


def is_online_on(data: Mapping[str, Any], *platforms: str) -> bool:
    """Return whether PSN reports its primary device online on a platform."""
    platform = data.get("platform") or {}
    return (
        platform.get("onlineStatus") == "online"
        and platform.get("platform") in platforms
    )


def derive_power_evidence(power: float | None, threshold: float) -> bool | None:
    """Return on/off evidence from power, or None without a valid value."""
    return None if power is None else power >= threshold


def derive_console_on(
    local_status: str | None,
    power_evidence: bool | None,
    data: Mapping[str, Any],
) -> bool:
    """Decide whether the console is on: local status, then power, then PSN."""
    if local_status == "AWAKE":
        return True
    if local_status == "STANDBY":
        return False
    if power_evidence is not None:
        return power_evidence
    return is_online_on(data, *CONSOLE_PLATFORMS)


def active_console_title(data: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Return the running PS5/PS4 title, independent of the primary PSN device."""
    title = data.get("title_metadata") or {}
    if (
        data.get("available") is True
        and title.get("npTitleId") is not None
        and str(title.get("format")).upper() in CONSOLE_PLATFORMS
    ):
        return title
    return None
