![GitHub Release](https://img.shields.io/github/v/release/Levtos/hass-psn)
![GitHub Downloads (all assets, all releases)](https://img.shields.io/github/downloads/Levtos/hass-psn/total)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://brands.home-assistant.io/playstation_network/dark_logo.png">
  <img alt="PlayStation Network logo" src="https://brands.home-assistant.io/playstation_network/logo.png">
</picture>

## HA-PSN – [PlayStation Network](https://www.psn.com/) for Home Assistant

This is the standalone `Levtos/hass-psn` distribution of the PlayStation Network integration for Home Assistant.

The internal Home Assistant domain remains `playstation_network`. This preserves the existing integration identity while the project is developed and released independently as **HA-PSN**.

This project builds on the original work by [JackJPowell](https://github.com/JackJPowell/hass-psn). It is not affiliated with Sony or Home Assistant.

## Installation

There are two main ways to install this custom component within your Home Assistant instance:

1. Using HACS (see https://hacs.xyz/ for installation instructions if you do not already have it installed):

   [![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Levtos&repository=hass-psn&category=Integration)

   Or

   1. From within Home Assistant, click on the link to **HACS**
   2. Click on **Integrations**
   3. Click on the vertical ellipsis in the top right and select **Custom repositories**
   4. Enter `https://github.com/Levtos/hass-psn` and select **Integration**
   5. Click the **ADD** button and install **HA-PSN**
   6. Restart Home Assistant and then proceed with the configuration.

2. Manual installation:
   1. Download or clone this repository.
   2. Copy `custom_components/playstation_network` into the same path on your Home Assistant instance.
   3. Restart Home Assistant and then proceed with the configuration.

## Configuration

After installing the custom component and restarting:

1. Go to **Settings** -> **Devices & Services** -> **Integrations**.
2. Click **+ ADD INTEGRATION**.
3. Search for **Playstation Network** and select it.
4. Supply the NPSSO code from your PlayStation account.

HA-PSN needs Home Assistant 2026.12 or newer. When the code expires, Home Assistant asks for a new one. You can also replace it earlier with **Reconfigure**; both accept only the account of the entry.

To obtain an NPSSO code:

1. Log in to [PlayStation](https://playstation.com).
2. Open [the Sony SSO cookie endpoint](https://ca.account.sony.com/api/v1/ssocookie).
3. Copy the value after `npsso`, or the whole displayed text.

## Entities

All entities belong to one device. Names are available in English and German. Values of the last game, the account and the session are stored: they stay visible while the console is off, during a PSN outage and after a restart.

### Status and players

| Entity | Content |
| --- | --- |
| Status | PSN status: `Playing`, `Online` or `Offline` |
| Console Status | Physical console: `Playing`, `Online`, `Rest Mode` or `Offline` |
| PS5 Console (or PS4 Console) | Media player with the running game; attributes with format, genres and concept ID |
| PlayStation App | Media player, on while PSN reports the app as primary device |

### Running or last played game

| Entity | Content |
| --- | --- |
| Last Played, First Played | Time |
| Average Play Time per Start | Minutes |
| Game Trophies Earned, Total, Open | Number; "Earned" has the DLC progress as attribute `dlc` |
| Easiest Open Trophy | Open trophy that most players have; hidden trophies stay hidden |
| Game Cover | Image |

With the option **Create additional attributes as entities**:

| Entity | Content |
| --- | --- |
| Title, Platform, Description, Genres, Content Rating | Text |
| Star Rating, Play Count | Number |
| Play Duration | Total hours, for example `57.0` |
| Trophy Title Progress, Trophy Level Progress | Percent |
| Total and Earned Platinum, Gold, Silver, Bronze Trophies | Number in this game |

### Trophies

| Entity | Content |
| --- | --- |
| Last Trophy | Name; attributes with type, game, rarity, earn rate, time and text |
| Last Trophy (image) | Image |
| Rarest Trophy | Earned trophy that the fewest players have |
| Trophy Earned (event) | Fires once per new trophy. The event type is `bronze`, `silver`, `gold` or `platinum`; attributes with name, text, game, rarity, earn rate and time |

### Account

| Entity | Content |
| --- | --- |
| Trophy Level | Level; attributes with all trophies and the level progress |
| Trophies, Platinum, Gold, Silver, Bronze Trophies | Number of the account |
| Last Online | Time |
| Games, Completed Games, Total Play Time | Library, updated once a day |
| Most Played Game | Name; attribute `top_games` with the top 10 |
| Playstation Plus | Sensor (`Active`, `Inactive`) and binary sensor |
| About Me, Avatar | Text and image |

### Session, measured by Home Assistant

| Entity | Content |
| --- | --- |
| Session Start, Session Duration | Current or last session |
| Play Time Today, Play Time Last 7 Days | Hours with a running game |

### Optional, off by default

| Option | Entity |
| --- | --- |
| Show friends online | Friends Online: number; names as attribute `online_friends` |
| Create notify entities for message groups | One notify entity for each existing PSN group |

### Example: light up on a platinum trophy

```yaml
triggers:
  - trigger: state
    entity_id: event.my_account_trophy_earned
    not_from: unavailable
conditions:
  - "{{ trigger.to_state.attributes.event_type == 'platinum' }}"
actions:
  - action: scene.turn_on
    target:
      entity_id: scene.platinum
```

## How the console state is determined

### Physical Console Status

Set an optional **PS5 host or IP address** in the integration options to query the console directly on the local network. A fixed or DHCP-reserved address is recommended. The status query uses `ps5-remoteplay` and does not require Remote Play pairing or credentials.

The physical status follows these rules:

- Local `STANDBY` -> `Rest Mode`.
- Local `AWAKE` with an active PSN title -> `Playing`.
- Local `AWAKE` without an active title -> `Online`.
- No local response plus valid power at or below the configured threshold -> `Offline`.
- No local response plus high, missing, or invalid power -> entity unavailable.

After previously valid local evidence, a temporary discovery gap keeps the last Console Status for up to 45 seconds. New local `AWAKE` or `STANDBY` evidence is applied immediately; after the grace expires, the normal power fallback and availability rules resume. This grace is runtime-only and is not persisted across Home Assistant restarts.

The optional power sensor is fallback evidence for `Offline`; it does not detect `Rest Mode`. PSN alone never creates a positive physical console state, so using the PlayStation mobile app cannot make an unreachable console appear online. Without a configured PS5 host, the existing PSN entities continue to work unchanged; the Console Status entity requires conclusive local or low-power evidence to become available.

### Media players

Both media players always exist and keep a fixed identity, no matter which device PSN reports when Home Assistant starts. The console is on or off according to the first available evidence:

1. Local PS5 response: `AWAKE` -> on, `STANDBY` -> off.
2. Power sensor: at or above **Console counts as on from (watts)** -> on, below -> off. The default is 40 W. Changes are applied after 5 seconds.
3. PSN: on only when PSN reports the account online on a PS5 or PS4.

A console that is on shows `playing` with a running PS5 or PS4 title, otherwise `on` with "Browsing the menu". A console that is off never shows a title. The PlayStation App or a PC alone never turns the console on.

PSN only names one primary device at a time. While you play on the console, the app player can therefore be off although the app is open, and the other way round.

## Requests and PSN outages

PSN data is read in independent stages, see [ADR 0004](docs/adr/0004-polling-stages-and-held-values.md). While you play, the presence is read every 15 seconds and the game every 5 minutes; otherwise the presence is read every minute. This takes about 70 requests in 15 minutes of play. PSN allows 300.

If only a part is missing, for example the trophies of a game, everything else keeps working. When the presence cannot be read:

- **Status** and the app player become unavailable.
- The console player stays available if a local answer or a power value exists. A running title is kept for at most 30 minutes, or until the console is switched off.
- All other values stay as they were.

A temporary failure is retried once after two seconds. Repeated server errors delay the next poll to at most five minutes. After HTTP 429 all PSN requests pause for 15 minutes. HTTP 401 and an expired NPSSO code request a new sign-in. HTTP 403 is treated as a missing permission.

Do not enable debug logging for `psnawp`: that library logs access tokens. The downloadable diagnostics contain no codes, tokens, names or addresses.

## Messages

The action `notify.playstation_network` sends a message to one or more online IDs given as `target`. With the option **Create notify entities for message groups**, `notify.send_message` can also send to existing groups.

## Development focus

The initial standalone line focuses on reliable Home Assistant compatibility, useful game metadata for media logic, and selected features that are valuable for this installation. Core changes will be reviewed and adopted selectively rather than copied wholesale.

## About this project

HA-PSN is an independent community project based on the original PlayStation Network integration. It is not associated with Sony, Sony Interactive Entertainment, or Home Assistant.
