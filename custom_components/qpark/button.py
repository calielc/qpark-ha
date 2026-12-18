"""Buttons to start and stop a parking session and to read Q-Park now."""

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.const import ATTR_LATITUDE, ATTR_LONGITUDE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util
from homeassistant.util import location as location_util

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

FIND_RADIUS = 500  # metres around the person
FIND_LIMIT = 20


async def async_setup_entry(
    hass: HomeAssistant,
    entry: QParkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the button."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            QParkStartButton(coordinator),
            QParkStopButton(coordinator),
            QParkRefreshButton(coordinator),
            QParkFindZoneButton(coordinator),
        ]
    )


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
        found = self.coordinator.found_zone
        if found and typed and found.code == typed:
            # The code came from the Find nearest zone button: it also knows the zone id, so a new zone works.
            zone = await self.coordinator.async_resolve_zone(
                zone_uid=found.uid,
                zone_code=found.code,
                country_code=found.country_code,
                provider=found.provider,
                parking_type=ParkingType.NON_BARRIER,
            )
        else:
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


class QParkFindZoneButton(QParkEntity, ButtonEntity):
    """Fills the zone code with the street zone closest to the car, or else to the person who presses the button."""

    _attr_translation_key = "find_nearest_zone"

    def __init__(self, coordinator: QParkCoordinator) -> None:
        """Initialise the button."""
        super().__init__(coordinator, "find_nearest_zone")

    def _search_location(self) -> tuple[float, float]:
        """Return the car's position when its tracker has one, else the position of the person who pressed."""
        if tracker := self.coordinator.car_tracker:
            state = self.hass.states.get(tracker)
            if state is not None:
                latitude, longitude = state.attributes.get(ATTR_LATITUDE), state.attributes.get(ATTR_LONGITUDE)
                if latitude is not None and longitude is not None:
                    return float(latitude), float(longitude)
        return self._pressing_person_location()

    def _pressing_person_location(self) -> tuple[float, float]:
        """Return the position of the person that belongs to the user who pressed the button."""
        user_id = self._context.user_id if self._context else None
        if user_id is None:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_pressing_user")
        for state in self.hass.states.async_all("person"):
            if state.attributes.get("user_id") != user_id:
                continue
            latitude, longitude = state.attributes.get(ATTR_LATITUDE), state.attributes.get(ATTR_LONGITUDE)
            if latitude is None or longitude is None:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="no_location",
                    translation_placeholders={"entity": state.entity_id},
                )
            return float(latitude), float(longitude)
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_person_for_user")

    async def async_press(self) -> None:
        """Look up the zones around the person and keep the closest one that has a code."""
        latitude, longitude = self._search_location()
        try:
            zones = await self.coordinator.client.async_get_nearby_zones(
                latitude, longitude, radius=FIND_RADIUS, limit=FIND_LIMIT
            )
        except QParkError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="find_zones_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        candidates = [
            (location_util.distance(latitude, longitude, zone.latitude, zone.longitude) or 0, zone)
            for zone in zones
            if zone.code and zone.latitude is not None and zone.longitude is not None
        ]
        if not candidates:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_zone_nearby",
                translation_placeholders={"radius": str(FIND_RADIUS)},
            )
        zone = min(candidates, key=lambda item: item[0])[1]
        self.coordinator.found_zone = zone
        self.coordinator.zone_code = str(zone.code)
        self.coordinator.async_update_listeners()


class QParkRefreshButton(QParkEntity, ButtonEntity):
    """Reads the sessions, history, plates and payment methods from Q-Park now, like the refresh_now action."""

    _attr_translation_key = "refresh_now"

    def __init__(self, coordinator: QParkCoordinator) -> None:
        """Initialise the button."""
        super().__init__(coordinator, "refresh_now")

    async def async_press(self) -> None:
        """Read Q-Park again."""
        await self.coordinator.async_refresh_now()
