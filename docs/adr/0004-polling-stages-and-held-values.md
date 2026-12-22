# ADR 0004: Polling stages, held values and fixed contracts

- Status: accepted
- Date: 2026-12-22
- Scope: [Issue #18](https://github.com/Levtos/hass-psn/issues/18)
- Changes: ADR 0003, only the availability of the console player during a PSN outage

## Context

One coordinator read everything every 30 seconds, at least 7 requests while playing. A single failing part, such as a game without trophy data, made all entities unavailable. Game values disappeared as soon as the console was off.

## Decision

### Stages

| Stage | When | Failure means |
| --- | --- | --- |
| Presence | every 15 s while the console is on, otherwise every 60 s; immediately when local status or power shows that the console was switched on | PSN is unavailable |
| Game | on a title change, every 5 min while playing, once 60 s after the game | old values stay |
| Store details | once per title, then stored | old values stay |
| Account | every 15 min and after a new trophy | old values stay |
| Library | 3 min after the start, at most once a day | old values stay, retry after 1 h |
| Friends, groups | optional: every 5 min, every 6 h | old values stay |

All stages share one PSNAWP session and its limiter (300 requests per 15 minutes). Requests run one after the other. Library work waits while 70 or more requests were sent in the last 15 minutes. Presence therefore waits for a few running requests at most. Measured in the tests: 68 requests in 15 minutes of play, at most 122 with a library of 202 games being read.

After HTTP 429 no stage sends a request for 15 minutes. One retry per refresh, the backoff for server errors and the handling of authentication errors are unchanged.

### Parts

Within a stage each part may fail on its own. Private or missing data costs only this part. Temporary failures also delay the next attempt of the stage. A game without a trophy set has zero trophies; this is known, not unknown.

### Held values

Game, trophy, account and session values are stored locally and are available immediately after a restart, also without PSN. The game shown is the running one, otherwise the newest of the PSN statistics or the last one seen by Home Assistant, whichever is later. A sensor is `unknown` only when there has never been a value.

### Running title during an outage

The console player stays available as long as a local answer or a valid power value exists. A running title is kept until the console is switched off or PSN reports something else, for at most 30 minutes since the last PSN answer.

### Trophies

The newest and the rarest trophy of each game are stored. A trophy list is read again only when the summary of the game changed. An event fires for each trophy that was earned after Home Assistant started and was not reported yet. Trophies earned while Home Assistant was not running, or just before a restart, are therefore not reported as events, but appear as last trophy. Name and text of a hidden trophy are shown only after it was earned.

### Sessions

Play time is measured locally while a title is running, on a PS5, PS4 or PC. Gaps of up to 5 minutes, such as a restart, count when a title is still running afterwards. A break of more than 15 minutes starts a new session. Days change at midnight in the Home Assistant time zone.

## Contracts

- Domain, all unique IDs from 0.11.0 and the single device. The account name used for them is stored in the entry and no longer follows a changed online ID.
- Console player: states, "Browsing the menu" and the evidence order of ADR 0003. It never shows the last played game.
- `Status` and `Console Status`: values and meaning. A held title does not count as `Playing` there.
- Existing options and their values.

## Consequences

- An entry migrated to version 4 cannot be used by 0.11.0. A downgrade needs a backup.
- The first library run of an account with many games can take some hours, because it uses only free requests. Until then the rarest trophy may still change.
- Trophy earn rates outside the current game are as old as the last read of that game.
