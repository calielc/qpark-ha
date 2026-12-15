"""Services of the Q-Park integration."""

from datetime import datetime, timedelta
from typing import Any, cast

from homeassistant.const import ATTR_ENTITY_ID, ATTR_LATITUDE, ATTR_LONGITUDE
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util
from homeassistant.util import location as location_util
import probatio

from .api import ParkingType, QParkError, ZoneProvider
from .const import (
    CONF_PLATE_COUNTRY_CODE,
    CONF_ZONE_COUNTRY_CODE,
    DEFAULT_COUNTRY_CODE,
    DOMAIN,
)
from .coordinator import QParkConfigEntry, QParkCoordinator

ATTR_CONFIG_ENTRY_ID = "config_entry_id"
ATTR_ZONE_COUNTRY_CODE = "zone_country_code"
ATTR_ZONE_UID = "zone_uid"
ATTR_ZONE_CODE = "zone_code"
ATTR_ZONE_PROVIDER = "zone_provider"
ATTR_PARKING_TYPE = "parking_type"
ATTR_LICENSE_PLATE = "license_plate"
ATTR_PLATE_COUNTRY_CODE = "plate_country_code"
ATTR_PAYMENT_SETUP_ID = "payment_setup_id"
ATTR_DURATION = "duration"
ATTR_END_TIME = "end_time"
ATTR_SESSION_ID = "session_id"

ATTR_RADIUS = "radius"
ATTR_LIMIT = "limit"

SERVICE_FIND_NEARBY_ZONES = "find_nearby_zones"
SERVICE_GET_SESSION_HISTORY = "get_session_history"
SERVICE_REFRESH_NOW = "refresh_now"
SERVICE_START_SESSION = "start_session"
SERVICE_START_SESSION_IN_ZONE = "start_session_in_zone"
SERVICE_STOP_SESSION = "stop_session"
SERVICE_SET_END_TIME = "set_end_time"

PROVIDERS = [item.name.lower() for item in ZoneProvider if item is not ZoneProvider.UNKNOWN]
PARKING_TYPES = [item.name.lower() for item in ParkingType if item is not ParkingType.UNKNOWN]

_BASE = {probatio.Optional(ATTR_CONFIG_ENTRY_ID): cv.string}
_END = {
    probatio.Optional(ATTR_DURATION): probatio.All(cv.positive_int, probatio.Range(max=24 * 60)),
    probatio.Optional(ATTR_END_TIME): cv.datetime,
}

START_SCHEMA = probatio.Schema(
    {
        **_BASE,
        **_END,
        probatio.Optional(ATTR_ZONE_UID): cv.string,
        probatio.Optional(ATTR_ZONE_CODE): cv.string,
        probatio.Required(ATTR_LICENSE_PLATE): cv.string,
        probatio.Required(ATTR_PAYMENT_SETUP_ID): cv.string,
        probatio.Optional(ATTR_ZONE_COUNTRY_CODE, default="NL"): cv.string,
        probatio.Optional(ATTR_PLATE_COUNTRY_CODE, default="NL"): cv.string,
        probatio.Optional(ATTR_ZONE_PROVIDER, default="qpark"): probatio.In(PROVIDERS),
        probatio.Optional(ATTR_PARKING_TYPE, default="non_barrier"): probatio.In(PARKING_TYPES),
    }
)
START_IN_ZONE_SCHEMA = probatio.Schema(
    {
        **_BASE,
        **_END,
        probatio.Required(ATTR_ZONE_CODE): cv.string,
        probatio.Optional(ATTR_LICENSE_PLATE): cv.string,
        probatio.Optional(ATTR_PAYMENT_SETUP_ID): cv.string,
    }
)
REFRESH_SCHEMA = probatio.Schema({**_BASE})
STOP_SCHEMA = probatio.Schema({**_BASE, probatio.Optional(ATTR_SESSION_ID): cv.string})
SET_END_SCHEMA = probatio.Schema({**_BASE, **_END, probatio.Optional(ATTR_SESSION_ID): cv.string})


FIND_SCHEMA = probatio.Schema(
    {
        **_BASE,
        probatio.Optional(ATTR_ENTITY_ID): cv.entity_id,
        probatio.Optional(ATTR_LATITUDE): cv.latitude,
        probatio.Optional(ATTR_LONGITUDE): cv.longitude,
        probatio.Optional(ATTR_RADIUS, default=300): probatio.All(cv.positive_int, probatio.Range(max=5000)),
        probatio.Optional(ATTR_LIMIT, default=10): probatio.All(cv.positive_int, probatio.Range(max=50)),
    }
)


HISTORY_SCHEMA = probatio.Schema(
    {**_BASE, probatio.Optional(ATTR_LIMIT, default=10): probatio.All(cv.positive_int, probatio.Range(max=100))}
)


def _location(hass: HomeAssistant, data: dict[str, Any]) -> tuple[float, float]:
    """Return the point to search around: a tracker or zone entity, or plain coordinates."""
    if entity_id := data.get(ATTR_ENTITY_ID):
        state = hass.states.get(entity_id)
        if state is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="no_location", translation_placeholders={"entity": entity_id}
            )
        latitude, longitude = state.attributes.get(ATTR_LATITUDE), state.attributes.get(ATTR_LONGITUDE)
    else:
        latitude, longitude = data.get(ATTR_LATITUDE), data.get(ATTR_LONGITUDE)
    if latitude is None or longitude is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="no_location",
            translation_placeholders={"entity": str(entity_id or "latitude/longitude")},
        )
    return float(latitude), float(longitude)


def _get_coordinator(hass: HomeAssistant, call: ServiceCall) -> QParkCoordinator:
    """Return the coordinator the call is meant for."""
    entries: list[QParkConfigEntry] = hass.config_entries.async_loaded_entries(DOMAIN)
    wanted = call.data.get(ATTR_CONFIG_ENTRY_ID)
    if wanted:
        entries = [entry for entry in entries if entry.entry_id == wanted]
    if len(entries) != 1:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="entry_not_found")
    return entries[0].runtime_data


def _end_time(data: dict[str, Any]) -> datetime | None:
    """Return the requested end time from `duration` or `end_time`; a duration of 0 means no end time (None)."""
    if (end := data.get(ATTR_END_TIME)) is not None:
        end = dt_util.as_utc(end if end.tzinfo else end.replace(tzinfo=dt_util.DEFAULT_TIME_ZONE))
    elif (minutes := data.get(ATTR_DURATION)) is not None:
        if minutes == 0:
            return None
        end = dt_util.utcnow() + timedelta(minutes=minutes)
    else:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="end_required")
    if end <= dt_util.utcnow():
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="end_in_past")
    return end


def _session_ids(coordinator: QParkCoordinator, data: dict[str, Any]) -> list[str]:
    """Return the session to act on, or all running ones."""
    if session_id := data.get(ATTR_SESSION_ID):
        return [session_id]
    ids = [session.id for session in coordinator.data]
    if not ids:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_active_session")
    return ids


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the services."""

    async def start_session(call: ServiceCall) -> None:
        coordinator = _get_coordinator(hass, call)
        data = call.data
        zone = await coordinator.async_resolve_zone(
            zone_uid=data.get(ATTR_ZONE_UID),
            zone_code=data.get(ATTR_ZONE_CODE),
            country_code=data[ATTR_ZONE_COUNTRY_CODE],
            provider=ZoneProvider[data[ATTR_ZONE_PROVIDER].upper()],
            parking_type=ParkingType[data[ATTR_PARKING_TYPE].upper()],
        )
        await coordinator.async_start_session(
            zone=zone,
            license_plate=data[ATTR_LICENSE_PLATE],
            plate_country_code=data[ATTR_PLATE_COUNTRY_CODE],
            payment_setup_id=data[ATTR_PAYMENT_SETUP_ID],
            end=_end_time(data),
        )

    async def start_session_in_zone(call: ServiceCall) -> None:
        coordinator = _get_coordinator(hass, call)
        options = coordinator.config_entry.options
        data: dict[str, Any] = dict(call.data)
        default_plate, _country, default_payment = coordinator.start_defaults()
        plate = data.get(ATTR_LICENSE_PLATE) or default_plate
        payment_setup_id = data.get(ATTR_PAYMENT_SETUP_ID) or default_payment
        if not plate or not payment_setup_id:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="start_details_missing")
        if ATTR_END_TIME not in data and ATTR_DURATION not in data:
            data[ATTR_DURATION] = coordinator.start_duration()
        zone = await coordinator.async_resolve_zone(
            zone_uid=None,
            zone_code=data[ATTR_ZONE_CODE],
            country_code=options.get(CONF_ZONE_COUNTRY_CODE, DEFAULT_COUNTRY_CODE),
            provider=ZoneProvider.UNKNOWN,
            parking_type=ParkingType.UNKNOWN,
        )
        await coordinator.async_start_session(
            zone=zone,
            license_plate=plate,
            plate_country_code=options.get(CONF_PLATE_COUNTRY_CODE, DEFAULT_COUNTRY_CODE),
            payment_setup_id=payment_setup_id,
            end=_end_time(data),
        )

    async def refresh_now(call: ServiceCall) -> None:
        await _get_coordinator(hass, call).async_refresh_now()

    async def stop_session(call: ServiceCall) -> None:
        coordinator = _get_coordinator(hass, call)
        try:
            for session_id in _session_ids(coordinator, call.data):
                await coordinator.client.async_stop_session(session_id)
        except QParkError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="stop_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        await coordinator.async_request_refresh()

    async def set_end_time(call: ServiceCall) -> None:
        coordinator = _get_coordinator(hass, call)
        end = _end_time(call.data)
        if end is None:  # a running session needs a new end; "no end" only exists for a start
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="end_required")
        try:
            for session_id in _session_ids(coordinator, call.data):
                await coordinator.client.async_set_end_time(session_id, end)
        except QParkError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="set_end_time_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        await coordinator.async_request_refresh()

    async def find_nearby_zones(call: ServiceCall) -> ServiceResponse:
        coordinator = _get_coordinator(hass, call)
        latitude, longitude = _location(hass, call.data)
        try:
            zones = await coordinator.client.async_get_nearby_zones(
                latitude, longitude, radius=call.data[ATTR_RADIUS], limit=call.data[ATTR_LIMIT]
            )
        except QParkError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="find_zones_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        found = [
            {
                "zone_country_code": zone.country_code,
                "zone_code": zone.code,
                "zone_uid": zone.uid,
                "zone_provider": zone.provider.name.lower(),
                "name": zone.name,
                "address": zone.address,
                "city": zone.city,
                "latitude": zone.latitude,
                "longitude": zone.longitude,
                "distance": (
                    round(location_util.distance(latitude, longitude, zone.latitude, zone.longitude) or 0)
                    if zone.latitude is not None and zone.longitude is not None
                    else None
                ),
            }
            for zone in zones
        ]
        found.sort(key=lambda item: (item["distance"] is None, item["distance"] or 0))
        return cast(ServiceResponse, {"zones": found})

    async def get_session_history(call: ServiceCall) -> ServiceResponse:
        coordinator = _get_coordinator(hass, call)
        try:
            sessions = await coordinator.client.async_get_session_history()
        except QParkError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="history_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        found = [
            {
                "session_id": item.id,
                "start": item.start.isoformat() if item.start else None,
                "end": item.end.isoformat() if item.end else None,
                "zone_country_code": item.zone_country_code,
                "zone_code": item.zone_code,
                "zone_uid": item.zone_uid,
                "zone_name": item.zone_name,
                "zone_provider": item.zone_provider.name.lower(),
                "license_plate": item.license_plate,
                "price": item.price,
                "currency": item.currency,
                "payment_state": item.payment_state,
                "stop_reason": item.stop_reason,
                "payment_setup_id": item.payment_setup_id,
            }
            for item in sessions[: call.data[ATTR_LIMIT]]
        ]
        return cast(ServiceResponse, {"sessions": found})

    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_SESSION_HISTORY,
        get_session_history,
        HISTORY_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_FIND_NEARBY_ZONES, find_nearby_zones, FIND_SCHEMA, supports_response=SupportsResponse.ONLY
    )
    hass.services.async_register(DOMAIN, SERVICE_REFRESH_NOW, refresh_now, REFRESH_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_START_SESSION, start_session, START_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_START_SESSION_IN_ZONE, start_session_in_zone, START_IN_ZONE_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_STOP_SESSION, stop_session, STOP_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_SET_END_TIME, set_end_time, SET_END_SCHEMA)
