"""Camera entities for the Victure integration."""

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import VictureAccount, VictureConfigEntry
from .const import CONF_CAMERAS, DOMAIN
from .proxy import signal


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VictureConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add an entity for each camera on the account."""
    async_add_entities(
        VictureCamera(entry.runtime_data, device_id, device)
        for device_id, device in entry.data[CONF_CAMERAS].items()
    )


class VictureCamera(Camera):
    """One Victure camera, streamed over the LAN by its own engine."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False
    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(
        self, account: VictureAccount, device_id: str, device: dict[str, str]
    ) -> None:
        super().__init__()
        self._feed = account.feeds[device_id]
        self._url = account.stream_url(device_id)
        self._device_id = device_id
        self._attr_unique_id = device_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            manufacturer="Victure",
            model=device["model"],
            name=device["name"] or device["model"],
        )

    async def async_added_to_hass(self) -> None:
        """Follow the camera as it comes and goes."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, signal(self._device_id), self.async_write_ha_state
            )
        )

    @property
    def available(self) -> bool:
        """Whether the camera is sending."""
        return self._feed.streaming

    @property
    def use_stream_for_stills(self) -> bool:
        """Stills come from the same stream."""
        return True

    async def stream_source(self) -> str:
        """The loopback URL that carries this camera's MPEG-TS."""
        return self._url
