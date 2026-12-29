"""Buttons that turn a camera one small step."""

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import DEFAULTS, VictureConfigEntry
from .const import CONF_CAMERAS, CONF_PAN_STEP, CONF_TILT_STEP
from .proxy import Feed, signal

# The models that the Victure app offers to turn; it only pans the SC100.
PAN = ("PC530", "PC540", "PC650", "PC660", "SC100", "SC210", "SC220")
TILT = tuple(model for model in PAN if model != "SC100")
# Each direction, the models that turn that way, and the option that says how far.
DIRECTIONS = {
    "left": (PAN, CONF_PAN_STEP),
    "right": (PAN, CONF_PAN_STEP),
    "up": (TILT, CONF_TILT_STEP),
    "down": (TILT, CONF_TILT_STEP),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VictureConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the buttons of each camera that has motors."""
    options = DEFAULTS | dict(entry.options)
    async_add_entities(
        VictureMove(
            entry.runtime_data.feeds[device_id],
            device_id,
            direction,
            options[step],
        )
        for device_id, device in entry.data[CONF_CAMERAS].items()
        for direction, (models, step) in DIRECTIONS.items()
        if device["model"].upper().startswith(models)
    )


class VictureMove(ButtonEntity):
    """Turn the camera one step in one direction."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self, feed: Feed, device_id: str, direction: str, step: float
    ) -> None:
        self._feed = feed
        self._device_id = device_id
        self._direction = direction
        self._step = step
        self._attr_unique_id = f"{device_id}_{direction}"
        self._attr_translation_key = direction
        self._attr_device_info = feed.device_info

    async def async_added_to_hass(self) -> None:
        """Follow the camera as it comes and goes."""
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, signal(self._device_id), self.async_write_ha_state
            )
        )

    @property
    def available(self) -> bool:
        """The command travels on the call that carries the stream."""
        return self._feed.streaming

    async def async_press(self) -> None:
        """Turn one step."""
        await self._feed.async_move(self._direction, self._step)
