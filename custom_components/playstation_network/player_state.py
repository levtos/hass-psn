"""Identity and state decisions for the console and app media players (HA-free)."""

from __future__ import annotations

from collections.abc import Collection

from .models import ActiveTitle, Presence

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


def is_online_on(presence: Presence, *platforms: str) -> bool:
    """Return whether PSN reports its primary device online on a platform."""
    return presence.online_status == "online" and presence.platform in platforms


def derive_power_evidence(power: float | None, threshold: float) -> bool | None:
    """Return on/off evidence from power, or None without a valid value."""
    return None if power is None else power >= threshold


def derive_console_on(
    local_status: str | None,
    power_evidence: bool | None,
    presence: Presence,
) -> bool:
    """Decide whether the console is on: local status, then power, then PSN."""
    if local_status == "AWAKE":
        return True
    if local_status == "STANDBY":
        return False
    if power_evidence is not None:
        return power_evidence
    return is_online_on(presence, *CONSOLE_PLATFORMS)


def is_console_title(title: ActiveTitle) -> bool:
    """Return whether a title runs on a PS5 or PS4."""
    return (title.format or "").upper() in CONSOLE_PLATFORMS


def active_console_title(presence: Presence) -> ActiveTitle | None:
    """Return the running PS5/PS4 title, independent of the primary PSN device."""
    title = presence.title
    if presence.available and title is not None and is_console_title(title):
        return title
    return None
