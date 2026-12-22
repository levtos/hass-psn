# ADR 0003: Separate media players for the console and the PlayStation App

- Status: accepted; availability during a PSN outage changed by [ADR 0004](0004-polling-stages-and-held-values.md)
- Date: 2026-12-22
- Scope: [Issue #16](https://github.com/Levtos/hass-psn/issues/16)
- Extends: ADR 0002, which kept media-player changes out of scope

## Context

The single media player derived its unique ID, name and state from the PSN `primaryPlatformInfo`. When the PlayStation App was the primary device during startup, Home Assistant registered a different entity and the console player stayed unavailable. Without platform data no player was created at all. At runtime the app could turn the console player on although the console had no power.

PSNAWP requests presence with `type=primary`. PSN therefore reports exactly one primary device. It cannot prove that another device is off, and it cannot report the console and the app at the same time.

## Decision

Two media players are always created:

- Console: `<username>_ps5_console`, "PS5 Console". If the config entry only has a registered `<username>_ps4_console`, that identity is kept as "PS4 Console".
- App: `<username>_mobile_app_console`, "PlayStation App".

Identities are chosen once during setup and never derived from live data. The version 1 migration of `PS5_console` uses the fixed PS5 ID.

The first available evidence decides whether the console is on:

1. Local status: `AWAKE` is on, `STANDBY` is off.
2. Valid power: at or above `console_on_threshold` (default 40 W) is on, below is off.
3. PSN: online on PS5 or PS4 is on, anything else is off. `MOBILE_APP` or `PSPC` alone never turn the console on.

A console that is on is `playing` when PSN reports an active title with format PS5 or PS4, even if the primary device is `MOBILE_APP`. Otherwise it is `on`. A console that is off exposes no title.

The app player is `on` when PSN reports `MOBILE_APP` online, otherwise `off`. It never exposes a title.

Power is debounced for 5 seconds on the derived on/off evidence instead of on raw watts. Continuous watt changes during use therefore cannot postpone the update.

## Consequences

- Existing console and app registry entries, including entity IDs, areas and history, are reused.
- Because of `type=primary`, the app player shows whether the app is the primary device, not whether it is open.
- The console player has no transition grace. A missing local response falls back to power immediately, then to PSN.
- Both players keep the PSN availability rule: during a PSN outage they are unavailable. Console Status remains the source that is independent of PSN.
- Console Status, `rest_mode_threshold` and polling intervals are unchanged.
