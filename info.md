HA-PSN exposes PlayStation Network account data and, optionally, a distinct physical PS5 Console Status.

Version 1.0.0 is a complete overhaul. Game values always show the running or last
played game, also with the console off, during a PSN outage and after a restart.
New are values for trophies, account, library and sessions, an event for each new
trophy, and optional entities for friends and message groups. Play Duration is now
a number in hours. All existing entity IDs and options stay. Requires Home
Assistant 2026.12.

Version 0.11.0 splits the media player into a console player and a PlayStation App
player with fixed identities. The console player uses the local PS5 status first,
then power (new option, 40 W by default), then PSN. The PlayStation App can no
longer turn the console on or replace its player after a restart.

Version 0.10.3 removes the deprecated connection-class constant for HA 2026.11,
updates tested PSNAWP/rate-limiter dependencies, and reduces polling during
consecutive PSN server failures to a maximum five-minute interval. Successful
refreshes immediately restore normal polling.

Version 0.10.0 separates the existing PSN-oriented Status sensor from the new Console Status sensor. Configure an optional PS5 host or IP address for local `AWAKE`/`STANDBY` detection. An optional Home Assistant power sensor can provide fallback evidence that an unreachable console is offline.

Version 0.10.1 adds a 45-second runtime transition grace so temporary local discovery gaps during real PS5 power-state changes do not visibly flap through unavailable or Offline. Live verification of the corrected transitions remains open.

Version 0.10.2 adds bounded recovery for temporary PSN network and server errors.
One failed read per poll may be retried after two seconds, without an ERROR log
if it succeeds. Failed refreshes retain the last complete snapshot, mark PSN
entities unavailable, and recover through normal polling. Repeated failures are
deduplicated by Home Assistant. Authentication, permission errors and rate
limits are handled separately; HTTP 429 delays polling for 15 minutes.
