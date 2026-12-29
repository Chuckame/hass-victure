"""Config flow for Victure: sign in once, and keep what the LAN needs."""

import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from . import DEFAULTS
from .const import (
    CONF_AUDIO,
    CONF_CAMERAS,
    CONF_COUNTRY_CODE,
    CONF_H264,
    CONF_PAN_STEP,
    CONF_TILT_STEP,
    DEFAULT_COUNTRY_CODE,
    DOMAIN,
)
from .engine import cloud

_LOGGER = logging.getLogger(__name__)

SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
        vol.Required(CONF_COUNTRY_CODE, default=DEFAULT_COUNTRY_CODE): str,
    }
)
# The engine stops the motor after a second whatever it is asked.
STEP = NumberSelector(
    NumberSelectorConfig(min=0.05, max=1, step=0.05, unit_of_measurement="s")
)
OPTIONS = vol.Schema(
    {
        vol.Required(CONF_H264): bool,
        vol.Required(CONF_AUDIO): bool,
        vol.Required(CONF_PAN_STEP): STEP,
        vol.Required(CONF_TILT_STEP): STEP,
    }
)


class VictureConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Victure."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(entry: ConfigEntry) -> "VictureOptionsFlow":
        """The stream's options."""
        return VictureOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Collect the Victure account login."""
        return await self._async_step_account("user", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Read the account again, to pick up a camera that was added."""
        return await self._async_step_account("reconfigure", user_input)

    async def _async_step_account(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        """Sign in, and keep the cameras. The password is not kept."""
        errors: dict[str, str] = {}
        if user_input is not None:
            username = user_input[CONF_USERNAME].strip()
            try:
                found = await self.hass.async_add_executor_job(
                    cloud.cameras,
                    username,
                    user_input[CONF_PASSWORD],
                    user_input[CONF_COUNTRY_CODE].strip().lstrip("+"),
                )
            except cloud.LoginError:
                errors["base"] = "invalid_auth"
            except (OSError, RuntimeError, ValueError, KeyError) as error:
                _LOGGER.warning("Could not read the account: %r", error)
                errors["base"] = "cannot_connect"
            else:
                if found:
                    return await self._async_finish(username, found)
                errors["base"] = "no_devices"
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                SCHEMA, user_input
            ),
            errors=errors,
        )

    async def _async_finish(
        self, username: str, found: list[cloud.Camera]
    ) -> ConfigFlowResult:
        """Create the entry, or write the new camera list into the old one."""
        data = {
            CONF_CAMERAS: {
                camera.uuid: {
                    "name": camera.name,
                    "model": camera.model,
                    "secret": camera.secret,
                }
                for camera in found
            }
        }
        await self.async_set_unique_id(username.casefold())
        if self.source == SOURCE_RECONFIGURE:
            self._abort_if_unique_id_mismatch()
            return self.async_update_reload_and_abort(
                self._get_reconfigure_entry(), data=data
            )
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=username, data=data)


class VictureOptionsFlow(OptionsFlowWithReload):
    """Choose what the stream carries."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the options, and reload the entry when they change."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS, DEFAULTS | dict(self.config_entry.options)
            ),
        )
