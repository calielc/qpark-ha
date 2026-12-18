"""Sensors for the running Q-Park parking session."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .api import ActiveSession, HistorySession
from .coordinator import QParkConfigEntry, QParkCoordinator
from .entity import QParkEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class QParkSensorDescription(SensorEntityDescription):
    """Describe a session sensor."""

    value_fn: Callable[[QParkCoordinator, ActiveSession], datetime | float | str | None]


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
        key="session_end",
        translation_key="session_end",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda _, item: item.end or item.allowed_until,
    ),
    QParkSensorDescription(
        key="session_price",
        translation_key="session_price",
        device_class=SensorDeviceClass.MONETARY,
        suggested_display_precision=2,
        value_fn=lambda _, item: item.price,
    ),
    QParkSensorDescription(
        key="session_zone",
        translation_key="session_zone",
        value_fn=lambda _, item: item.zone_name or item.zone_uid,
    ),
    QParkSensorDescription(
        key="session_zone_code",
        translation_key="session_zone_code",
        value_fn=lambda coordinator, item: coordinator.zone_code_of(item),
    ),
    QParkSensorDescription(
        key="session_address",
        translation_key="session_address",
        value_fn=lambda coordinator, item: coordinator.address_of(item),
    ),
    QParkSensorDescription(
        key="session_license_plate",
        translation_key="session_license_plate",
        value_fn=lambda _, item: item.license_plate,
    ),
)


@dataclass(frozen=True, kw_only=True)
class QParkLastSessionDescription(SensorEntityDescription):
    """Describe a sensor of the last ended session."""

    value_fn: Callable[[QParkCoordinator, HistorySession], datetime | float | str | None]


LAST_SESSION_SENSORS = (
    QParkLastSessionDescription(
        key="last_session_start",
        translation_key="last_session_start",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda _, item: item.start,
    ),
    QParkLastSessionDescription(
        key="last_session_end",
        translation_key="last_session_end",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda _, item: item.end,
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
        key="last_session_zone",
        translation_key="last_session_zone",
        value_fn=lambda _, item: item.zone_name or item.zone_uid,
    ),
    QParkLastSessionDescription(
        key="last_session_zone_code",
        translation_key="last_session_zone_code",
        value_fn=lambda coordinator, item: coordinator.zone_code_of(item),
    ),
    QParkLastSessionDescription(
        key="last_session_address",
        translation_key="last_session_address",
        value_fn=lambda coordinator, item: coordinator.address_of(item),
    ),
    QParkLastSessionDescription(
        key="last_session_license_plate",
        translation_key="last_session_license_plate",
        value_fn=lambda _, item: item.license_plate,
    ),
    QParkLastSessionDescription(
        key="last_session_fee",
        translation_key="last_session_fee",
        device_class=SensorDeviceClass.MONETARY,
        suggested_display_precision=2,
        value_fn=lambda _, item: item.price,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: QParkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    coordinator = entry.runtime_data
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
