"""Constants for the PlayStation Network integration."""

from datetime import timedelta

DOMAIN = "playstation_network"

CONF_NPSSO = "npsso"
CONF_ACCOUNT_ID = "account_id"
CONF_EXPOSE_ATTRIBUTES_AS_ENTITIES = "attributes_as_entities"
CONF_PS5_HOST = "ps5_host"
CONF_POWER_SENSOR = "power_sensor"
CONF_REST_MODE_THRESHOLD = "rest_mode_threshold"
DEFAULT_REST_MODE_THRESHOLD = 10.0
CONF_CONSOLE_ON_THRESHOLD = "console_on_threshold"
DEFAULT_CONSOLE_ON_THRESHOLD = 40.0
CONF_FRIENDS_ONLINE = "friends_online"
CONF_NOTIFY_GROUPS = "notify_groups"

NPSSO_LINK = "https://ca.account.sony.com/api/v1/ssocookie"
PSN_LINK = "https://playstation.com"

POWER_SENSOR_DEBOUNCE_SECONDS = 5
PS5_QUERY_TIMEOUT = 3.0
DEVICE_SCAN_INTERVAL = timedelta(seconds=30)

PRESENCE_INTERVAL_ON = timedelta(seconds=15)
PRESENCE_INTERVAL_OFF = timedelta(seconds=60)
GAME_INTERVAL = timedelta(minutes=5)
GAME_END_DELAY = 60
ACCOUNT_INTERVAL = timedelta(minutes=15)
LIBRARY_INTERVAL = timedelta(days=1)
LIBRARY_START_DELAY = 180
FRIENDS_INTERVAL = timedelta(minutes=5)
GROUPS_INTERVAL = timedelta(hours=6)

# A title survives a PSN outage for at most this long while the console is on.
TITLE_HOLD_SECONDS = 30 * 60

RATE_WINDOW_SECONDS = 15 * 60
# Hard limit of the shared limiter inside PSNAWP.
RATE_LIMIT_REQUESTS = 300
# Bulk work waits while this many requests were sent within the window. Playing
# needs about 75 more, so both together stay below the target of 150.
BACKGROUND_REQUEST_BUDGET = 70
REQUEST_TIMEOUT = 20
