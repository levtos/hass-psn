"""Config flow for the PlayStation Network integration."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import probatio
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector
from psnawp_api.core.psnawp_exceptions import (
    PSNAWPServerError,
    PSNAWPTooManyRequestsError,
)
from psnawp_api.utils.misc import parse_npsso_token

from .api import AUTH_ERRORS, PsnApi, RateLimitedError
from .const import (
    CONF_ACCOUNT_ID,
    CONF_CONSOLE_ON_THRESHOLD,
    CONF_EXPOSE_ATTRIBUTES_AS_ENTITIES,
    CONF_FRIENDS_ONLINE,
    CONF_NOTIFY_GROUPS,
    CONF_NPSSO,
    CONF_POWER_SENSOR,
    CONF_PS5_HOST,
    CONF_REST_MODE_THRESHOLD,
    DEFAULT_CONSOLE_ON_THRESHOLD,
    DEFAULT_REST_MODE_THRESHOLD,
    DOMAIN,
    NPSSO_LINK,
    PSN_LINK,
)

_LOGGER = logging.getLogger(__name__)

TITLE = "Playstation Network"
NPSSO_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_NPSSO): selector.TextSelector(
            selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
        )
    }
)
PLACEHOLDERS = {"npsso_link": NPSSO_LINK, "psn_link": PSN_LINK}


class CannotConnect(HomeAssistantError):
    """PSN is not reachable."""


class InvalidAuth(HomeAssistantError):
    """PSN rejected the NPSSO code."""


async def validate_input(hass: HomeAssistant, data: dict[str, Any]) -> dict[str, Any]:
    """Sign in and return the entry data. Accepts the code or the whole JSON."""
    try:
        npsso = parse_npsso_token(data[CONF_NPSSO].strip())
        if not isinstance(npsso, str) or not npsso:
            raise InvalidAuth
        api = PsnApi(hass, npsso)
        await api.async_setup()
        await api.async_request(api.identify)
    except (*AUTH_ERRORS, KeyError) as error:
        raise InvalidAuth from error
    except (
        OSError,  # includes all connection errors of requests
        PSNAWPServerError,
        PSNAWPTooManyRequestsError,
        RateLimitedError,
    ) as error:
        raise CannotConnect from error
    return {
        CONF_NPSSO: npsso,
        CONF_USERNAME: api.online_id,
        CONF_ACCOUNT_ID: api.account_id,
    }


class PlaystationNetworkConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for PlayStation Network."""

    VERSION = 4

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> PlaystationNetworkOptionsFlowHandler:
        """Get the options flow for this handler."""
        return PlaystationNetworkOptionsFlowHandler()

    async def _async_validate(
        self, user_input: dict[str, Any], errors: dict[str, str]
    ) -> dict[str, Any] | None:
        """Return entry data, or fill the errors."""
        try:
            return await validate_input(self.hass, user_input)
        except CannotConnect:
            errors["base"] = "cannot_connect"
        except InvalidAuth:
            errors["base"] = "invalid_auth"
        except Exception as error:  # noqa: BLE001
            # The message could contain a PSN response, so name only the type.
            _LOGGER.error("Unexpected error in PSN sign-in: %s", type(error).__name__)
            errors["base"] = "unknown"
        return None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input:
            data = await self._async_validate(user_input, errors)
            if data is not None:
                await self.async_set_unique_id(data[CONF_USERNAME])
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=TITLE,
                    data=data,
                    options={CONF_EXPOSE_ATTRIBUTES_AS_ENTITIES: True},
                )
        return self.async_show_form(
            step_id="user",
            data_schema=NPSSO_SCHEMA,
            errors=errors,
            description_placeholders=PLACEHOLDERS,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Perform reauth upon an API authentication error."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new NPSSO code."""
        return await self._async_step_new_code("reauth_confirm", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Replace the NPSSO code before it expires."""
        return await self._async_step_new_code("reconfigure", user_input)

    async def _async_step_new_code(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        entry = (
            self._get_reauth_entry()
            if self.source == SOURCE_REAUTH
            else self._get_reconfigure_entry()
        )
        errors: dict[str, str] = {}
        if user_input:
            data = await self._async_validate(user_input, errors)
            if data is not None:
                if not _is_same_account(entry, data):
                    return self.async_abort(reason="unique_id_mismatch")
                # Keep the stored name: all unique IDs depend on it.
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={
                        CONF_NPSSO: data[CONF_NPSSO],
                        CONF_ACCOUNT_ID: data[CONF_ACCOUNT_ID],
                    },
                )
        return self.async_show_form(
            step_id=step_id,
            data_schema=NPSSO_SCHEMA,
            errors=errors,
            description_placeholders=PLACEHOLDERS,
        )


def _is_same_account(entry: ConfigEntry, data: Mapping[str, Any]) -> bool:
    """Compare the account ID; the online ID can be changed at PSN."""
    if known := entry.data.get(CONF_ACCOUNT_ID):
        return known == data[CONF_ACCOUNT_ID]
    names = {
        name.lower()
        for name in (entry.unique_id, entry.data.get(CONF_USERNAME))
        if name
    }
    return data[CONF_USERNAME].lower() in names


class PlaystationNetworkOptionsFlowHandler(OptionsFlowWithReload):
    """Handle PlayStation Network options."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        return await self.async_step_entities(user_input)

    async def async_step_entities(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show and store all options."""
        current = self.config_entry.options
        if user_input is not None:
            options = {**current, **user_input}
            # Cleared optional fields are missing in the input.
            for key in (CONF_PS5_HOST, CONF_POWER_SENSOR):
                value = (user_input.get(key) or "").strip()
                if value:
                    options[key] = value
                else:
                    options.pop(key, None)
            self._remove_unused_entities(options)
            return self.async_create_entry(title="", data=options)

        def switch(key: str) -> dict[probatio.Optional, type]:
            return {probatio.Optional(key, default=current.get(key, False)): bool}

        def watts(key: str, default: float, minimum: float) -> dict[Any, Any]:
            return {
                probatio.Required(
                    key, default=current.get(key, default)
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=minimum,
                        step=0.1,
                        mode=selector.NumberSelectorMode.BOX,
                        unit_of_measurement="W",
                    )
                )
            }

        return self.async_show_form(
            step_id="entities",
            data_schema=probatio.Schema(
                {
                    **switch(CONF_EXPOSE_ATTRIBUTES_AS_ENTITIES),
                    probatio.Optional(
                        CONF_PS5_HOST,
                        description={"suggested_value": current.get(CONF_PS5_HOST)},
                    ): selector.TextSelector(
                        selector.TextSelectorConfig(type=selector.TextSelectorType.TEXT)
                    ),
                    probatio.Optional(
                        CONF_POWER_SENSOR,
                        description={"suggested_value": current.get(CONF_POWER_SENSOR)},
                    ): selector.EntitySelector(
                        selector.EntitySelectorConfig(
                            domain=Platform.SENSOR,
                            device_class=SensorDeviceClass.POWER,
                        )
                    ),
                    **watts(CONF_REST_MODE_THRESHOLD, DEFAULT_REST_MODE_THRESHOLD, 0),
                    **watts(CONF_CONSOLE_ON_THRESHOLD, DEFAULT_CONSOLE_ON_THRESHOLD, 1),
                    **switch(CONF_FRIENDS_ONLINE),
                    **switch(CONF_NOTIFY_GROUPS),
                }
            ),
            last_step=True,
        )

    @callback
    def _remove_unused_entities(self, options: Mapping[str, Any]) -> None:
        """Remove entities of switched-off options from the registry."""
        registry = er.async_get(self.hass)
        for entity in er.async_entries_for_config_entry(
            registry, self.config_entry.entry_id
        ):
            unused = (
                (
                    entity.domain == Platform.SENSOR
                    and entity.unique_id.endswith("_attr")
                    and not options.get(CONF_EXPOSE_ATTRIBUTES_AS_ENTITIES)
                )
                or (
                    entity.domain == Platform.SENSOR
                    and entity.unique_id.endswith("_friends_online")
                    and not options.get(CONF_FRIENDS_ONLINE)
                )
                or (
                    entity.domain == Platform.NOTIFY
                    and not options.get(CONF_NOTIFY_GROUPS)
                )
            )
            if unused:
                registry.async_remove(entity.entity_id)
