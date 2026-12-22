"""One shared view on the console: is it on, and what is running."""

from __future__ import annotations

from collections.abc import Callable
from time import monotonic
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later, async_track_state_change_event

from .console_status import parse_power_value
from .const import (
    CONF_CONSOLE_ON_THRESHOLD,
    CONF_POWER_SENSOR,
    DEFAULT_CONSOLE_ON_THRESHOLD,
    POWER_SENSOR_DEBOUNCE_SECONDS,
    PRESENCE_INTERVAL_OFF,
    PRESENCE_INTERVAL_ON,
    TITLE_HOLD_SECONDS,
)
from .models import ActiveTitle
from .player_state import (
    active_console_title,
    derive_console_on,
    derive_power_evidence,
    is_console_title,
)

if TYPE_CHECKING:
    from .console_coordinator import Ps5ConsoleCoordinator
    from .coordinator import PresenceCoordinator


class Listenable:
    """Notify callbacks about changes."""

    def __init__(self) -> None:
        """Start without listeners."""
        self._listeners: list[CALLBACK_TYPE] = []

    @callback
    def async_add_listener(self, listener: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Add a callback and return its remover."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def async_notify(self) -> None:
        """Call all listeners."""
        for listener in list(self._listeners):
            listener()


class PowerEvidence:
    """Debounced statement derived from a power sensor.

    A console in use reports new watt values continuously. Only a changed
    statement starts the timer; raw values could postpone it indefinitely.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entity_id: str | None,
        classify: Callable[[float | None], bool | None],
        on_change: CALLBACK_TYPE,
    ) -> None:
        """Initialize without evidence."""
        self.watts: float | None = None
        self.value: bool | None = None
        self._hass = hass
        self._entity_id = entity_id
        self._classify = classify
        self._on_change = on_change
        self._pending: bool | None = None
        self._cancel_timer: CALLBACK_TYPE | None = None
        self._unsubscribe: CALLBACK_TYPE | None = None

    @callback
    def async_start(self) -> None:
        """Read the sensor and follow its changes."""
        if self._entity_id is None:
            return
        self.async_read()
        self._unsubscribe = async_track_state_change_event(
            self._hass, [self._entity_id], self._handle_change
        )

    @callback
    def async_stop(self) -> None:
        """Stop the subscription and a pending change."""
        self._cancel()
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None

    @callback
    def async_read(self) -> None:
        """Apply the current sensor value without delay."""
        if self._entity_id is not None:
            self.watts = self._current_watts()
            self.value = self._classify(self.watts)

    def _current_watts(self) -> float | None:
        state = self._hass.states.get(self._entity_id)
        return parse_power_value(state.state if state else None)

    @callback
    def _cancel(self) -> None:
        if self._cancel_timer is not None:
            self._cancel_timer()
            self._cancel_timer = None

    @callback
    def _handle_change(self, _event: Any) -> None:
        value = self._classify(self._current_watts())
        if self._cancel_timer is not None:
            if value == self._pending:
                return
            self._cancel()
        if value == self.value:
            return
        self._pending = value
        self._cancel_timer = async_call_later(
            self._hass, POWER_SENSOR_DEBOUNCE_SECONDS, self._apply
        )

    @callback
    def _apply(self, _now: Any) -> None:
        self._cancel_timer = None
        self.async_read()
        self._on_change()


def option_threshold(entry: ConfigEntry, key: str, default: float) -> float:
    """Return a positive watt threshold from the options."""
    value = parse_power_value(entry.options.get(key))
    return value if value is not None and value > 0 else default


class ConsoleMonitor(Listenable):
    """Combine local status, power and PSN according to ADR 0003 and 0004."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        local: Ps5ConsoleCoordinator | None,
        presence: PresenceCoordinator,
    ) -> None:
        """Initialize the evidence sources."""
        super().__init__()
        self._hass = hass
        self._entry = entry
        self._local = local
        self._presence = presence
        threshold = option_threshold(
            entry, CONF_CONSOLE_ON_THRESHOLD, DEFAULT_CONSOLE_ON_THRESHOLD
        )
        self._power = PowerEvidence(
            hass,
            entry.options.get(CONF_POWER_SENSOR),
            lambda watts: derive_power_evidence(watts, threshold),
            self._async_evaluate,
        )
        self._was_on = False
        # The title may be used. False once the hold ended during an outage.
        self._title_valid = True
        self._cancel_hold: CALLBACK_TYPE | None = None
        self._unsubscribe: list[CALLBACK_TYPE] = []

    @callback
    def async_start(self) -> None:
        """Follow all sources."""
        self._power.async_start()
        self._was_on = self.is_on
        # Set the polling interval before the first listener starts the polling.
        self._async_evaluate()
        if self._local is not None:
            self._unsubscribe.append(
                self._local.async_add_listener(self._async_evaluate)
            )
        self._unsubscribe.append(
            self._presence.async_add_listener(self._async_evaluate)
        )

    @callback
    def async_stop(self) -> None:
        """Remove listeners and timers."""
        self._power.async_stop()
        self._async_end_hold_timer()
        while self._unsubscribe:
            self._unsubscribe.pop()()

    @property
    def local_status(self) -> str | None:
        """Return AWAKE, STANDBY or None."""
        status = self._local.data if self._local is not None else None
        return getattr(status, "value", status)

    @property
    def has_physical_evidence(self) -> bool:
        """Return whether the state is known without PSN."""
        return (
            self.local_status in ("AWAKE", "STANDBY") or self._power.value is not None
        )

    @property
    def is_on(self) -> bool:
        """Return whether the console is on."""
        return derive_console_on(
            self.local_status, self._power.value, self._presence.data
        )

    @property
    def title(self) -> ActiveTitle | None:
        """Return the title running on the console."""
        if not self._title_valid or not self.is_on:
            return None
        return active_console_title(self._presence.data)

    @property
    def current_title(self) -> ActiveTitle | None:
        """Return the running title, including games on a PC."""
        title = self._presence.data.title
        if title is None or is_console_title(title):
            return self.title
        return title if self._title_valid and self._presence.data.available else None

    @callback
    def _async_evaluate(self) -> None:
        """React to new evidence and inform the consumers."""
        is_on = self.is_on
        if self._presence.last_update_success:
            self._async_end_hold_timer()
            self._title_valid = True
        elif self._title_valid:
            if not is_on:
                self._title_valid = False
                self._async_end_hold_timer()
            elif self._cancel_hold is None:
                elapsed = monotonic() - self._presence.last_success
                self._cancel_hold = async_call_later(
                    self._hass,
                    max(TITLE_HOLD_SECONDS - elapsed, 0),
                    self._async_expire_hold,
                )
        self._presence.update_interval = (
            PRESENCE_INTERVAL_ON if is_on else PRESENCE_INTERVAL_OFF
        )
        if is_on and not self._was_on and self.has_physical_evidence:
            self._entry.async_create_background_task(
                self._hass,
                self._presence.async_request_refresh(),
                "psn presence after console start",
            )
        self._was_on = is_on
        self.async_notify()

    @callback
    def _async_expire_hold(self, _now: Any) -> None:
        self._cancel_hold = None
        self._title_valid = False
        self.async_notify()

    @callback
    def _async_end_hold_timer(self) -> None:
        if self._cancel_hold is not None:
            self._cancel_hold()
            self._cancel_hold = None
