"""Text box for the zone code the Start parking button parks in."""

from homeassistant.components.text import TextEntity, TextMode
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .coordinator import QParkConfigEntry, QParkCoordinator
from .entity import QParkEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: QParkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the text box."""
    async_add_entities([QParkZoneCodeText(entry.runtime_data)])


class QParkZoneCodeText(QParkEntity, TextEntity, RestoreEntity):
    """The zone code (for example 5190) to park in; empty means the zone saved in the options."""

    _attr_translation_key = "zone_code"
    _attr_mode = TextMode.TEXT
    _attr_native_min = 0
    _attr_native_max = 32

    def __init__(self, coordinator: QParkCoordinator) -> None:
        """Initialise the text box."""
        super().__init__(coordinator, "zone_code")

    @property
    def native_value(self) -> str:
        """Return the zone code."""
        return self.coordinator.zone_code

    async def async_added_to_hass(self) -> None:
        """Bring back the zone code from before a restart."""
        await super().async_added_to_hass()
        if (last := await self.async_get_last_state()) is not None and last.state not in ("unknown", "unavailable"):
            self.coordinator.zone_code = last.state

    async def async_set_value(self, value: str) -> None:
        """Save the zone code and let the Start parking button notice."""
        self.coordinator.zone_code = value.strip()
        self.coordinator.async_update_listeners()
