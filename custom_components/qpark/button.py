"""Buttons to start and stop a parking session and to read Q-Park now."""

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .api import ParkingType, QParkError, ZoneProvider
from .const import (
    CONF_PARKING_TYPE,
    CONF_ZONE_CODE,
    CONF_ZONE_COUNTRY_CODE,
    CONF_ZONE_PROVIDER,
    CONF_ZONE_UID,
    DEFAULT_COUNTRY_CODE,
    DOMAIN,
)
from .coordinator import QParkConfigEntry, QParkCoordinator
from .entity import QParkEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: QParkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the button."""
    coordinator = entry.runtime_data
    async_add_entities([QParkStartButton(coordinator), QParkStopButton(coordinator), QParkRefreshButton(coordinator)])


class QParkStartButton(QParkEntity, ButtonEntity):
    """Starts a session; the plate and payment method come from the options or else from the last session."""

    _attr_translation_key = "start_session"

    def __init__(self, coordinator: QParkCoordinator) -> None:
        """Initialise the button."""
        super().__init__(coordinator, "start_session")

    @property
    def _options(self) -> Mapping[str, Any]:
        return self.coordinator.config_entry.options

    @property
    def available(self) -> bool:
        """Usable once the defaults are saved and while no session runs."""
        has_zone = bool(
            self.coordinator.zone_code or self._options.get(CONF_ZONE_UID) or self._options.get(CONF_ZONE_CODE)
        )
        plate, _country, payment = self.coordinator.start_defaults()
        return super().available and not self.coordinator.data and has_zone and bool(plate) and bool(payment)

    async def async_press(self) -> None:
        """Start a session for the saved duration."""
        options = self._options
        typed = self.coordinator.zone_code
        zone = await self.coordinator.async_resolve_zone(
            # A code typed into the text box wins over the zone saved in the options.
            zone_uid=None if typed else options.get(CONF_ZONE_UID),
            zone_code=typed or options.get(CONF_ZONE_CODE),
            country_code=options.get(CONF_ZONE_COUNTRY_CODE, DEFAULT_COUNTRY_CODE),
            provider=ZoneProvider[options.get(CONF_ZONE_PROVIDER, "qpark").upper()],
            parking_type=ParkingType[options.get(CONF_PARKING_TYPE, "non_barrier").upper()],
        )
        plate, country, payment = self.coordinator.start_defaults()
        minutes = self.coordinator.start_duration()  # 0 means no end time
        await self.coordinator.async_start_session(
            zone=zone,
            license_plate=str(plate),
            plate_country_code=country,
            payment_setup_id=str(payment),
            end=dt_util.utcnow() + timedelta(minutes=minutes) if minutes > 0 else None,
        )


class QParkStopButton(QParkEntity, ButtonEntity):
    """Stops every running parking session."""

    _attr_translation_key = "stop_session"

    def __init__(self, coordinator: QParkCoordinator) -> None:
        """Initialise the button."""
        super().__init__(coordinator, "stop_session")

    @property
    def available(self) -> bool:
        """Only usable while a session is running."""
        return super().available and bool(self.coordinator.data)

    async def async_press(self) -> None:
        """Stop the running sessions."""
        try:
            for item in self.coordinator.data:
                await self.coordinator.client.async_stop_session(item.id)
        except QParkError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="stop_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        await self.coordinator.async_request_refresh()


class QParkRefreshButton(QParkEntity, ButtonEntity):
    """Reads the sessions, history, plates and payment methods from Q-Park now, like the refresh_now action."""

    _attr_translation_key = "refresh_now"

    def __init__(self, coordinator: QParkCoordinator) -> None:
        """Initialise the button."""
        super().__init__(coordinator, "refresh_now")

    async def async_press(self) -> None:
        """Read Q-Park again."""
        await self.coordinator.async_refresh_now()
