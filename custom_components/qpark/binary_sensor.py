"""Binary sensor: is a parking session running."""

from collections.abc import Mapping
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.binary_sensor.const import BinarySensorDeviceClass
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import QParkConfigEntry, QParkCoordinator
from .entity import QParkEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: QParkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensor."""
    async_add_entities([QParkSessionActive(entry.runtime_data)])


class QParkSessionActive(QParkEntity, BinarySensorEntity):
    """On while at least one parking session is running."""

    _attr_translation_key = "session_active"
    _attr_device_class = BinarySensorDeviceClass.RUNNING

    def __init__(self, coordinator: QParkCoordinator) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator, "session_active")

    @property
    def is_on(self) -> bool:
        """Return True if a session is running."""
        return bool(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> Mapping[str, Any] | None:
        """Return the ids of the running sessions."""
        return {"session_ids": [item.id for item in self.coordinator.data]}
