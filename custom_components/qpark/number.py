"""Number box for how long the Start parking button parks."""

import contextlib

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import UnitOfTime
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
    """Set up the number box."""
    async_add_entities([QParkDurationNumber(entry.runtime_data)])


class QParkDurationNumber(QParkEntity, NumberEntity, RestoreEntity):
    """The minutes the Start parking button parks for; 0 means no end time (until the latest end the zone allows)."""

    _attr_translation_key = "duration"
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_max_value = 1440
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES

    def __init__(self, coordinator: QParkCoordinator) -> None:
        """Initialise the number box."""
        super().__init__(coordinator, "duration")

    @property
    def native_value(self) -> float:
        """Return the minutes in use: what was set here, else the saved option, else the default."""
        return self.coordinator.start_duration()

    @property
    def extra_state_attributes(self) -> dict[str, bool]:
        """Tell whether the value was set here; only then it is brought back after a restart."""
        return {"custom": self.coordinator.typed_duration is not None}

    async def async_added_to_hass(self) -> None:
        """Bring back a duration that was set here, not one that came from the options."""
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.attributes.get("custom") and last.state not in ("unknown", "unavailable"):
            with contextlib.suppress(ValueError):
                self.coordinator.typed_duration = float(last.state)

    async def async_set_native_value(self, value: float) -> None:
        """Save the duration and let the Start parking button notice."""
        self.coordinator.typed_duration = value
        self.coordinator.async_update_listeners()
