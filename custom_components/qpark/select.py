"""Selectors for the plate and the payment method the Start parking button uses."""

from collections.abc import Callable
from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .api import NearbyZone
from .coordinator import QParkConfigEntry, QParkCoordinator
from .entity import QParkEntity

PARALLEL_UPDATES = 0

AUTOMATIC = "Automatic"  # the saved or last-session value; a dynamic list cannot be translated
PERSON_WHO_PRESSES = "Person who presses"  # no car tracker: search around the user who presses the button


async def async_setup_entry(
    hass: HomeAssistant,
    entry: QParkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the selectors."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            QParkChoiceSelect(
                coordinator,
                key="license_plate",
                attribute="typed_plate",
                choices=lambda: {plate.label: plate.value for plate in coordinator.plates},
                in_use=lambda: coordinator.start_defaults()[0],
            ),
            QParkChoiceSelect(
                coordinator,
                key="payment_method",
                attribute="typed_payment",
                choices=lambda: {setup.label: setup.id for setup in coordinator.payment_setups},
                in_use=lambda: coordinator.start_defaults()[2],
            ),
            QParkCarTrackerSelect(coordinator),
            QParkNearbyZoneSelect(coordinator),
        ]
    )


class QParkCarTrackerSelect(QParkEntity, SelectEntity, RestoreEntity):
    """The device tracker of the car; the Find nearest zone button searches around it when it has a position."""

    _attr_translation_key = "car_tracker"

    def __init__(self, coordinator: QParkCoordinator) -> None:
        """Initialise the selector."""
        super().__init__(coordinator, "car_tracker")

    @property
    def options(self) -> list[str]:
        """Return the person option and every device tracker (and the chosen one, even when it is gone)."""
        trackers = set(self.hass.states.async_entity_ids("device_tracker"))
        if self.coordinator.car_tracker:
            trackers.add(self.coordinator.car_tracker)
        return [PERSON_WHO_PRESSES, *sorted(trackers)]

    @property
    def current_option(self) -> str:
        """Return the chosen tracker, or the person option when none is chosen."""
        return self.coordinator.car_tracker or PERSON_WHO_PRESSES

    async def async_added_to_hass(self) -> None:
        """Bring back the choice from before a restart."""
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state.startswith("device_tracker."):
            self.coordinator.car_tracker = last.state

    async def async_select_option(self, option: str) -> None:
        """Save the choice."""
        self.coordinator.car_tracker = "" if option == PERSON_WHO_PRESSES else option
        self.coordinator.async_update_listeners()


def _describe(zone: NearbyZone, distance: int, source: str) -> dict[str, Any]:
    """Return the details of a found zone as attributes."""
    return {
        "zone_code": zone.code,
        "zone_name": zone.name,
        "address": zone.address,
        "city": zone.city,
        "distance": distance,
        "measured_from": source,
        "zone_uid": zone.uid,
        "zone_provider": zone.provider.name.lower(),
        "latitude": zone.latitude,
        "longitude": zone.longitude,
    }


class QParkNearbyZoneSelect(QParkEntity, SelectEntity):
    """The closest zones the Find nearest zone button found; choosing one parks in it."""

    _attr_translation_key = "nearby_zone"

    def __init__(self, coordinator: QParkCoordinator) -> None:
        """Initialise the selector."""
        super().__init__(coordinator, "nearby_zone")

    def _labels(self) -> dict[str, NearbyZone]:
        """Return a label per found zone: the code and the address (or the name), such as "5190 Stationsplein 1"."""
        labels: dict[str, NearbyZone] = {}
        for zone, _distance, _source in self.coordinator.nearby_zones:
            where = zone.address or zone.name or zone.city
            labels[f"{zone.code} {where}" if where else str(zone.code)] = zone
        return labels

    @property
    def options(self) -> list[str]:
        """Return the labels of the zones found, closest first."""
        return list(self._labels())

    @property
    def current_option(self) -> str | None:
        """Return the label of the zone in the zone code box, or None when it is not one of these."""
        return next((label for label, zone in self._labels().items() if zone.code == self.coordinator.zone_code), None)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Show the chosen zone and every zone found, with distance and where it is measured from."""
        zones = [_describe(*item) for item in self.coordinator.all_nearby_zones]
        chosen = next((zone for zone in zones if zone["zone_code"] == self.coordinator.zone_code), {})
        return {**chosen, "zones": zones}

    async def async_select_option(self, option: str) -> None:
        """Park in the chosen zone: its code goes into the zone code box."""
        if (zone := self._labels().get(option)) is not None:
            self.coordinator.select_zone(zone)


class QParkChoiceSelect(QParkEntity, SelectEntity, RestoreEntity):
    """Chooses one of the account's plates or payment methods; Automatic uses the saved or last-session one."""

    def __init__(
        self,
        coordinator: QParkCoordinator,
        *,
        key: str,
        attribute: str,
        choices: Callable[[], dict[str, str]],
        in_use: Callable[[], str | None],
    ) -> None:
        """Initialise the selector."""
        super().__init__(coordinator, key)
        self._attr_translation_key = key
        self._attribute = attribute
        self._choices = choices
        self._in_use = in_use

    @property
    def options(self) -> list[str]:
        """Return Automatic and the labels of what the account has."""
        return [AUTOMATIC, *self._choices()]

    @property
    def current_option(self) -> str | None:
        """Return the chosen label, Automatic when nothing is chosen, or None when the choice is gone."""
        chosen = getattr(self.coordinator, self._attribute)
        if not chosen:
            return AUTOMATIC
        return next((label for label, value in self._choices().items() if value == chosen), None)

    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        """Show the plate or payment method id the Start parking button will use."""
        return {"in_use": self._in_use()}

    async def async_added_to_hass(self) -> None:
        """Bring back the choice from before a restart, when it is still on offer."""
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and (value := self._choices().get(last.state)):
            setattr(self.coordinator, self._attribute, value)

    async def async_select_option(self, option: str) -> None:
        """Save the choice and let the Start parking button notice."""
        setattr(self.coordinator, self._attribute, self._choices().get(option, ""))
        self.coordinator.async_update_listeners()
