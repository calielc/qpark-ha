"""Base entity for the Q-Park integration."""

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import ActiveSession
from .const import DOMAIN
from .coordinator import QParkCoordinator


class QParkEntity(CoordinatorEntity[QParkCoordinator]):
    """An entity that reports on the Q-Park account."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: QParkCoordinator, key: str) -> None:
        """Set up the unique id and device of the entity."""
        super().__init__(coordinator)
        entry_id = coordinator.config_entry.entry_id
        self._attr_unique_id = f"{entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name="Q-Park",
            manufacturer="Q-Park",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def session(self) -> ActiveSession | None:
        """Return the running session, if there is one."""
        data = self.coordinator.data
        return data[0] if data else None
