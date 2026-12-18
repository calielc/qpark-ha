"""Sensors for the running Q-Park parking session."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .api import ActiveSession, HistorySession
from .const import DOMAIN
from .coordinator import QParkConfigEntry, QParkCoordinator
from .entity import QParkEntity

PARALLEL_UPDATES = 0

# Sensors an earlier version made; they are now attributes of the zone code sensors and are removed.
OBSOLETE_KEYS = (
    "session_end",
    "session_zone",
    "session_address",
    "session_license_plate",
    "last_session_end",
    "last_session_zone",
    "last_session_address",
    "last_session_license_plate",
)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


@dataclass(frozen=True, kw_only=True)
class QParkSensorDescription(SensorEntityDescription):
    """Describe a session sensor."""

    value_fn: Callable[[QParkCoordinator, ActiveSession], datetime | float | str | None]
    attributes_fn: Callable[[QParkCoordinator, ActiveSession], dict[str, Any]] | None = None


SENSORS = (
    QParkSensorDescription(
        key="session_start",
        translation_key="session_start",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda _, item: item.start,
    ),
    QParkSensorDescription(
        key="session_duration",
        translation_key="session_duration",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        suggested_display_precision=0,
        value_fn=lambda _, item: (dt_util.utcnow() - item.start).total_seconds() / 60 if item.start else None,
    ),
    QParkSensorDescription(
        key="session_price",
        translation_key="session_price",
        device_class=SensorDeviceClass.MONETARY,
        suggested_display_precision=2,
        value_fn=lambda _, item: item.price,
    ),
    QParkSensorDescription(
        key="session_zone_code",
        translation_key="session_zone_code",
        value_fn=lambda coordinator, item: coordinator.zone_code_of(item),
        attributes_fn=lambda coordinator, item: {
            "zone_name": item.zone_name,
            "zone_uid": item.zone_uid,
            "address": item.zone_address or coordinator.address_of(item),
            "city": item.zone_city,
            "license_plate": item.license_plate,
            "session_end": _iso(item.end or item.allowed_until),
        },
    ),
)


@dataclass(frozen=True, kw_only=True)
class QParkLastSessionDescription(SensorEntityDescription):
    """Describe a sensor of the last ended session."""

    value_fn: Callable[[QParkCoordinator, HistorySession], datetime | float | str | None]
    attributes_fn: Callable[[QParkCoordinator, HistorySession], dict[str, Any]] | None = None


LAST_SESSION_SENSORS = (
    QParkLastSessionDescription(
        key="last_session_start",
        translation_key="last_session_start",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda _, item: item.start,
    ),
    QParkLastSessionDescription(
        key="last_session_duration",
        translation_key="last_session_duration",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        suggested_display_precision=0,
        value_fn=lambda _, item: (item.end - item.start).total_seconds() / 60 if item.start and item.end else None,
    ),
    QParkLastSessionDescription(
        key="last_session_fee",
        translation_key="last_session_fee",
        device_class=SensorDeviceClass.MONETARY,
        suggested_display_precision=2,
        value_fn=lambda _, item: item.price,
    ),
    QParkLastSessionDescription(
        key="last_session_zone_code",
        translation_key="last_session_zone_code",
        value_fn=lambda coordinator, item: coordinator.zone_code_of(item),
        attributes_fn=lambda coordinator, item: {
            "zone_name": item.zone_name,
            "zone_uid": item.zone_uid,
            "address": item.zone_address or coordinator.address_of(item),
            "city": item.zone_city,
            "license_plate": item.license_plate,
            "session_end": _iso(item.end),
        },
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: QParkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    coordinator = entry.runtime_data
    registry = er.async_get(hass)
    for key in OBSOLETE_KEYS:
        if entity_id := registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{key}"):
            registry.async_remove(entity_id)
    async_add_entities(QParkSessionSensor(coordinator, description) for description in SENSORS)
    async_add_entities(QParkLastSessionSensor(coordinator, description) for description in LAST_SESSION_SENSORS)


class QParkSessionSensor(QParkEntity, SensorEntity):
    """A value of the running session; unknown when none runs."""

    entity_description: QParkSensorDescription

    def __init__(self, coordinator: QParkCoordinator, description: QParkSensorDescription) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> datetime | float | str | None:
        """Return the value of the running session."""
        if (session := self.session) is None:
            return None
        return self.entity_description.value_fn(self.coordinator, session)

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Return the currency of the price."""
        if self.entity_description.device_class is SensorDeviceClass.MONETARY:
            return self.session.currency if self.session else None
        return super().native_unit_of_measurement

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the other values of the running session, on the zone code sensor."""
        fn = self.entity_description.attributes_fn
        return fn(self.coordinator, session) if fn and (session := self.session) else None


class QParkLastSessionSensor(QParkEntity, SensorEntity):
    """A value of the last ended session; unknown until one has ended."""

    entity_description: QParkLastSessionDescription

    def __init__(self, coordinator: QParkCoordinator, description: QParkLastSessionDescription) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> datetime | float | str | None:
        """Return the value of the last ended session."""
        if (last := self.coordinator.last_session) is None:
            return None
        return self.entity_description.value_fn(self.coordinator, last)

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Return the currency of the fee."""
        if self.entity_description.device_class is SensorDeviceClass.MONETARY:
            return self.coordinator.last_session.currency if self.coordinator.last_session else None
        return super().native_unit_of_measurement

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the other values of the last ended session, on the zone code sensor."""
        fn = self.entity_description.attributes_fn
        return fn(self.coordinator, last) if fn and (last := self.coordinator.last_session) else None
