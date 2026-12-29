"""The Victure integration: camera entities fed straight from the LAN."""

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import (
    CONF_AUDIO,
    CONF_CAMERAS,
    CONF_H264,
    CONF_PAN_STEP,
    CONF_TILT_STEP,
)
from .proxy import Feed, async_serve

PLATFORMS = [Platform.BUTTON, Platform.CAMERA]
# A step is how long the motor runs for one press, in seconds. On a PC530 these
# are 5 to 7% of the picture; the tilt is the faster of the two.
DEFAULTS = {
    CONF_H264: True,
    CONF_AUDIO: True,
    CONF_PAN_STEP: 0.2,
    CONF_TILT_STEP: 0.1,
}

type VictureConfigEntry = ConfigEntry[VictureAccount]


@dataclass(frozen=True)
class VictureAccount:
    """The feed of each camera, and the port that serves them."""

    feeds: dict[str, Feed]
    port: int

    def stream_url(self, device_id: str) -> str:
        """Where a reader finds this camera's MPEG-TS."""
        return f"http://127.0.0.1:{self.port}/{device_id}"


async def async_setup_entry(
    hass: HomeAssistant, entry: VictureConfigEntry
) -> bool:
    """Set up Victure from a config entry, without the cloud."""
    options = DEFAULTS | dict(entry.options)
    feeds = {
        device_id: Feed(hass, device_id, device, options)
        for device_id, device in entry.data[CONF_CAMERAS].items()
    }
    port = await async_serve(hass, entry, feeds)
    entry.runtime_data = VictureAccount(feeds, port)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: VictureConfigEntry
) -> bool:
    """Unload a config entry; its calls and its server close with it."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
