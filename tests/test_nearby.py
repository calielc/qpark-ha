"""Tests of the zone search, the address sensor, the start button and the options flow."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from homeassistant.core import Context, HomeAssistant, State
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
import probatio
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed, mock_restore_cache
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.qpark.api import API_URL, NearbyZone, ZoneProvider
from custom_components.qpark.const import DOMAIN, SCAN_INTERVAL

from .conftest import (
    ACTIVE_SESSION,
    ACTIVE_URL,
    HISTORY_URL,
    PAYMENTS_URL,
    PLATES_URL,
    START_URL,
    VALIDATE_URL,
    ZONE_URL,
)

ENDED_ZONE_URL = f"{API_URL}/locations/v1/facilities/qpark?zoneUID=772.C34&zoneCountryCode=NL&language=en"
OWN_URL = f"{API_URL}/locations/v1/facilities/qpark/inradius"
EXTERNAL_URL = f"{API_URL}/locations/v1/facilities/external/inradius"

OWN_ZONE = {
    "PhysicalZoneUid": "7011",
    "CommercialName": "Centrum",
    "Address": {
        "Country": "nl",
        "Address": "Stationsplein 1",
        "City": "Utrecht",
        "Location": {"Latitude": 52.0907, "Longitude": 5.1214},
    },
}
EXTERNAL_ZONE = {
    "Id": "772.C34",
    "ExternalId": "C34",
    "CountryCode": "nl",
    "Name": "Straat A",
    "ZoneProvider": 2,
    "SellingPoints": [
        {"Id": "sp1", "PublicId": "5190", "Name": "Eindhoven", "Location": {"Latitude": 52.0911, "Longitude": 5.1218}}
    ],
}
OPTIONS = {
    "zone_uid": "7011",
    "zone_country_code": "nl",
    "zone_provider": "qpark",
    "parking_type": "barrier",
    "license_plate": "ab-123-c",
    "plate_country_code": "nl",
    "payment_setup_id": "pay-1",
    "duration": 45,
}


async def _setup(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    sessions: list[dict[str, Any]],
    options: dict[str, Any] | None = None,
) -> None:
    aioclient_mock.get(ACTIVE_URL, json={"Result": sessions})
    aioclient_mock.get(ZONE_URL, json={"Result": OWN_ZONE})
    aioclient_mock.get(ENDED_ZONE_URL, json={"Result": OWN_ZONE})
    aioclient_mock.get(HISTORY_URL, json={"Result": []})
    aioclient_mock.get(PLATES_URL, json={"Result": []})
    aioclient_mock.get(PAYMENTS_URL, json={"Result": []})
    entry.add_to_hass(hass)
    if options:
        hass.config_entries.async_update_entry(entry, options=options)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def test_zone_parsing_covers_both_sources() -> None:
    # Act
    own = NearbyZone.from_physical(OWN_ZONE)
    external = NearbyZone.from_external(EXTERNAL_ZONE)
    odd = NearbyZone.from_external({"ZoneProvider": 99, "SellingPoints": []})

    # Assert
    assert (own.country_code, own.uid, own.name, own.address, own.city) == (
        "NL",
        "7011",
        "Centrum",
        "Stationsplein 1",
        "Utrecht",
    )
    assert (own.latitude, own.longitude) == (52.0907, 5.1214)
    assert (external.country_code, external.uid, external.provider) == ("NL", "772.C34", ZoneProvider.NPR)
    assert (external.latitude, external.longitude) == (52.0911, 5.1218)
    assert (odd.provider, odd.latitude) == (ZoneProvider.UNKNOWN, None)
    assert NearbyZone.from_external({"ZoneProvider": "BPR"}).provider is ZoneProvider.BPR
    assert NearbyZone.from_external({"zoneProvider": "npr"}).provider is ZoneProvider.NPR


async def test_find_nearby_zones_by_tracker_sorted_by_distance(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    await _setup(hass, entry, aioclient_mock, [])
    aioclient_mock.get(
        f"{OWN_URL}?latitude=52.09&longitude=5.12&radiusInMeter=250&limit=5&language=en",
        json={"Result": [OWN_ZONE]},
    )
    aioclient_mock.get(
        f"{EXTERNAL_URL}?latitude=52.09&longitude=5.12&radiusInMeter=250&limit=5",
        json={"Result": [EXTERNAL_ZONE, {"Id": "no-point", "CountryCode": "NL"}]},
    )
    hass.states.async_set("device_tracker.car", "not_home", {"latitude": 52.09, "longitude": 5.12})

    # Act
    result = await hass.services.async_call(
        DOMAIN,
        "find_nearby_zones",
        {"entity_id": "device_tracker.car", "radius": 250, "limit": 5},
        blocking=True,
        return_response=True,
    )

    # Assert
    zones = result["zones"]
    assert [zone["zone_uid"] for zone in zones] == ["7011", "772.C34", "no-point"]
    assert zones[1]["zone_code"] == "5190"
    assert zones[0]["zone_code"] is None
    assert zones[0]["zone_provider"] == "qpark"
    assert zones[1]["zone_provider"] == "npr"
    assert zones[0]["distance"] < zones[1]["distance"]
    assert zones[2]["distance"] is None
    assert zones[0]["address"] == "Stationsplein 1"


async def test_find_nearby_zones_by_coordinates_with_defaults(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    await _setup(hass, entry, aioclient_mock, [])
    aioclient_mock.get(
        f"{OWN_URL}?latitude=51.5&longitude=4.5&radiusInMeter=300&limit=10&language=en", json={"Result": []}
    )
    aioclient_mock.get(f"{EXTERNAL_URL}?latitude=51.5&longitude=4.5&radiusInMeter=300&limit=10", json={"Result": None})

    # Act
    result = await hass.services.async_call(
        DOMAIN, "find_nearby_zones", {"latitude": 51.5, "longitude": 4.5}, blocking=True, return_response=True
    )

    # Assert
    assert result == {"zones": []}


@pytest.mark.parametrize(
    "data",
    [{}, {"latitude": 51.5}, {"entity_id": "device_tracker.ghost"}, {"entity_id": "device_tracker.no_gps"}],
)
async def test_find_nearby_zones_needs_a_location(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, data: dict[str, Any]
) -> None:
    await _setup(hass, entry, aioclient_mock, [])
    hass.states.async_set("device_tracker.no_gps", "home", {})

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "find_nearby_zones", data, blocking=True, return_response=True)


async def test_find_nearby_zones_failure_is_reported(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [])
    aioclient_mock.get(
        f"{OWN_URL}?latitude=51.5&longitude=4.5&radiusInMeter=300&limit=10&language=en", status=500, text="down"
    )

    with pytest.raises(HomeAssistantError, match="down"):
        await hass.services.async_call(
            DOMAIN, "find_nearby_zones", {"latitude": 51.5, "longitude": 4.5}, blocking=True, return_response=True
        )


async def test_address_sensor_shows_the_zone_address(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange / Act
    await _setup(hass, entry, aioclient_mock, [ACTIVE_SESSION])

    # Assert
    assert hass.states.get("sensor.q_park_active_session_zone_code").attributes["address"] == "Stationsplein 1, Utrecht"


async def test_address_lookup_failure_leaves_the_sensors_working(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    aioclient_mock.get(ACTIVE_URL, json={"Result": [ACTIVE_SESSION]})
    aioclient_mock.get(ZONE_URL, status=500, text="down")
    aioclient_mock.get(HISTORY_URL, json={"Result": []})
    aioclient_mock.get(PLATES_URL, json={"Result": []})
    aioclient_mock.get(PAYMENTS_URL, json={"Result": []})
    entry.add_to_hass(hass)

    # Act
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Assert
    assert hass.states.get("sensor.q_park_active_session_zone_code").attributes["address"] is None
    assert hass.states.get("sensor.q_park_active_session_zone_code").attributes["zone_name"] == "Centrum"


async def test_a_session_without_zone_codes_has_no_address(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [{**ACTIVE_SESSION, "Zone": {}}])

    assert hass.states.get("sensor.q_park_active_session_zone_code").attributes["address"] is None


async def test_start_button_needs_the_options_and_no_running_session(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange / Act
    await _setup(hass, entry, aioclient_mock, [])

    # Assert
    assert hass.states.get("button.q_park_start_parking").state == "unavailable"


async def test_start_button_is_unavailable_while_a_session_runs(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [ACTIVE_SESSION], OPTIONS)

    assert hass.states.get("button.q_park_start_parking").state == "unavailable"


async def test_start_button_starts_with_the_saved_options(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    await _setup(hass, entry, aioclient_mock, [], OPTIONS)
    aioclient_mock.post(START_URL, json={"Result": ACTIVE_SESSION})

    # Act
    await hass.services.async_call("button", "press", {"entity_id": "button.q_park_start_parking"}, blocking=True)

    # Assert
    body = next(call[2] for call in aioclient_mock.mock_calls if call[0] == "POST")
    assert body["Zone"] == {"CountryCode": "NL", "UID": "7011", "Provider": 1, "SellingPoint": None, "ParkingType": 1}
    assert body["AccessDevice"] == {"Type": 1, "Value": "AB123C", "CountryCode": "NL", "Name": None}
    assert body["PaymentSetupId"] == "pay-1"


async def test_start_button_failure_is_reported(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [], {**OPTIONS, "zone_country_code": "BE"})
    aioclient_mock.post(START_URL, status=400, json={"Error": {"Message": "no funds"}})

    with pytest.raises(HomeAssistantError, match="no funds"):
        await hass.services.async_call("button", "press", {"entity_id": "button.q_park_start_parking"}, blocking=True)


async def test_options_flow_saves_the_defaults(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    await _setup(hass, entry, aioclient_mock, [])

    # Act
    form = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(form["flow_id"], OPTIONS)

    # Assert
    assert form["type"] is FlowResultType.FORM
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["zone_uid"] == "7011"
    assert entry.options["duration"] == 45


ENDED = {
    "id": "9ee22760-0000-0000-0000-000000000001",
    "sessionStartUTC": "2026-11-25T15:42:51.6241948Z",
    "sessionEndUTC": "2026-11-25T15:54:33.0439438Z",
    "paymentState": "Success",
    "stopReason": "StoppedByUser",
    "paymentSetup": {"id": "pay-9", "value": "hidden"},
    "zone": {
        "countryCode": "nl",
        "uid": "772.C34",
        "name": "Woensel",
        "provider": "NPR",
        "publicId": "5190",
        "parkingType": "NonBarrier",
        "sellingPoint": {"id": "sp1", "publicId": "5190", "name": "Eindhoven"},
    },
    "entryAccessDevice": {"value": "AB123C"},
    "totalPrice": {"totalAmount": 0.1, "currency": "EUR"},
}


async def test_get_session_history_returns_the_ended_sessions(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    aioclient_mock.get(HISTORY_URL, json={"Result": [ENDED, {**ENDED, "id": "second"}, "junk"]})
    await _setup(hass, entry, aioclient_mock, [])

    # Act
    result = await hass.services.async_call(
        DOMAIN, "get_session_history", {"limit": 2}, blocking=True, return_response=True
    )

    # Assert
    assert [item["session_id"] for item in result["sessions"]] == [ENDED["id"], "second"]
    assert result["sessions"][0] == {
        "session_id": ENDED["id"],
        "start": "2026-11-25T15:42:51.624194+00:00",
        "end": "2026-11-25T15:54:33.043943+00:00",
        "zone_country_code": "NL",
        "zone_code": "5190",
        "zone_uid": "772.C34",
        "zone_name": "Woensel",
        "zone_provider": "npr",
        "license_plate": "AB123C",
        "price": 0.1,
        "currency": "EUR",
        "payment_state": "Success",
        "stop_reason": "StoppedByUser",
        "payment_setup_id": "pay-9",
    }


@pytest.mark.parametrize("reply", [{"Result": None}, {"Result": {}}])
async def test_get_session_history_without_a_list_is_empty(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, reply: dict[str, Any]
) -> None:
    aioclient_mock.get(HISTORY_URL, json=reply)
    await _setup(hass, entry, aioclient_mock, [])

    result = await hass.services.async_call(DOMAIN, "get_session_history", {}, blocking=True, return_response=True)

    assert result == {"sessions": []}


async def test_get_session_history_failure_is_reported(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(HISTORY_URL, status=500, text="down")
    await _setup(hass, entry, aioclient_mock, [])

    with pytest.raises(HomeAssistantError, match="down"):
        await hass.services.async_call(DOMAIN, "get_session_history", {}, blocking=True, return_response=True)


async def test_start_with_only_a_zone_code_uses_the_zone_from_the_history(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    aioclient_mock.get(HISTORY_URL, json={"Result": [{**ENDED, "id": "other", "zone": {"uid": "x"}}, ENDED]})
    await _setup(hass, entry, aioclient_mock, [])
    aioclient_mock.post(START_URL, json={"Result": ACTIVE_SESSION})

    # Act
    await hass.services.async_call(
        DOMAIN,
        "start_session",
        {"zone_code": "5190", "license_plate": "ab-123-c", "payment_setup_id": "pay-9", "duration": 30},
        blocking=True,
    )

    # Assert
    body = next(call[2] for call in aioclient_mock.mock_calls if call[0] == "POST")
    assert body["Zone"] == {
        "CountryCode": "NL",
        "UID": "772.C34",
        "Provider": 2,
        "SellingPoint": {"Id": "sp1", "PublicId": "5190", "Name": "Eindhoven"},
        "ParkingType": 2,
    }


async def test_start_with_a_zone_id_and_code_sends_the_selling_point(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    await _setup(hass, entry, aioclient_mock, [])
    aioclient_mock.post(START_URL, json={"Result": ACTIVE_SESSION})

    # Act
    await hass.services.async_call(
        DOMAIN,
        "start_session",
        {
            "zone_uid": "772.C34",
            "zone_code": "5190",
            "zone_provider": "npr",
            "parking_type": "non_barrier",
            "license_plate": "AB123C",
            "payment_setup_id": "pay-9",
            "duration": 30,
        },
        blocking=True,
    )

    # Assert
    body = next(call[2] for call in aioclient_mock.mock_calls if call[0] == "POST")
    assert body["Zone"]["UID"] == "772.C34"
    assert body["Zone"]["SellingPoint"] == {"Id": None, "PublicId": "5190", "Name": None}


@pytest.mark.parametrize(
    ("data", "error"),
    [({}, "Give a zone code"), ({"zone_code": "9999"}, "9999 is not in your parking history")],
)
async def test_start_needs_a_known_zone(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    data: dict[str, Any],
    error: str,
) -> None:
    aioclient_mock.get(HISTORY_URL, json={"Result": [ENDED]})
    await _setup(hass, entry, aioclient_mock, [])

    with pytest.raises(ServiceValidationError, match=error):
        await hass.services.async_call(
            DOMAIN,
            "start_session",
            {**data, "license_plate": "AB123C", "payment_setup_id": "pay-9", "duration": 30},
            blocking=True,
        )


async def test_zone_code_lookup_failure_is_reported(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(HISTORY_URL, status=500, text="down")
    await _setup(hass, entry, aioclient_mock, [])

    with pytest.raises(HomeAssistantError, match="down"):
        await hass.services.async_call(
            DOMAIN,
            "start_session",
            {"zone_code": "5190", "license_plate": "AB123C", "payment_setup_id": "pay-9", "duration": 30},
            blocking=True,
        )


async def test_start_button_works_with_only_a_zone_code(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    options = {k: v for k, v in OPTIONS.items() if k != "zone_uid"} | {"zone_code": "5190"}
    aioclient_mock.get(HISTORY_URL, json={"Result": [ENDED]})
    await _setup(hass, entry, aioclient_mock, [], options)
    aioclient_mock.post(START_URL, json={"Result": ACTIVE_SESSION})

    # Act
    await hass.services.async_call("button", "press", {"entity_id": "button.q_park_start_parking"}, blocking=True)

    # Assert
    body = next(call[2] for call in aioclient_mock.mock_calls if call[0] == "POST")
    assert body["Zone"]["UID"] == "772.C34"


async def test_zone_code_text_drives_the_start_button(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange: the saved options name another zone and have no zone code.
    aioclient_mock.get(HISTORY_URL, json={"Result": [ENDED]})
    await _setup(hass, entry, aioclient_mock, [], OPTIONS)
    aioclient_mock.post(START_URL, json={"Result": ACTIVE_SESSION})

    # Act
    await hass.services.async_call(
        "text", "set_value", {"entity_id": "text.q_park_zone_code", "value": " 5190 "}, blocking=True
    )
    await hass.services.async_call("button", "press", {"entity_id": "button.q_park_start_parking"}, blocking=True)

    # Assert
    assert hass.states.get("text.q_park_zone_code").state == "5190"
    body = next(call[2] for call in aioclient_mock.mock_calls if call[0] == "POST")
    assert body["Zone"]["UID"] == "772.C34"
    assert body["Zone"]["SellingPoint"]["PublicId"] == "5190"


async def test_typing_a_zone_code_makes_the_start_button_available(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange: plate and payment method are saved, the zone is not.
    options = {k: v for k, v in OPTIONS.items() if k != "zone_uid"}
    await _setup(hass, entry, aioclient_mock, [], options)
    assert hass.states.get("button.q_park_start_parking").state == "unavailable"

    # Act
    await hass.services.async_call(
        "text", "set_value", {"entity_id": "text.q_park_zone_code", "value": "5190"}, blocking=True
    )

    # Assert
    assert hass.states.get("button.q_park_start_parking").state == "unknown"


async def test_zone_code_text_is_restored_after_a_restart(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    mock_restore_cache(hass, [State("text.q_park_zone_code", "4711")])

    # Act
    await _setup(hass, entry, aioclient_mock, [])

    # Assert
    assert hass.states.get("text.q_park_zone_code").state == "4711"


async def test_start_in_zone_uses_the_saved_plate_payment_and_duration(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    aioclient_mock.get(HISTORY_URL, json={"Result": [ENDED]})
    await _setup(hass, entry, aioclient_mock, [], OPTIONS)
    aioclient_mock.post(START_URL, json={"Result": ACTIVE_SESSION})

    # Act
    await hass.services.async_call(DOMAIN, "start_session_in_zone", {"zone_code": "5190"}, blocking=True)

    # Assert
    body = next(call[2] for call in aioclient_mock.mock_calls if call[0] == "POST")
    assert body["Zone"]["UID"] == "772.C34"
    assert body["AccessDevice"]["Value"] == "AB123C"
    assert body["PaymentSetupId"] == "pay-1"
    start = datetime.fromisoformat(body["EndDateTimeUTC"])
    assert 44 * 60 < (start - datetime.now(UTC)).total_seconds() <= 45 * 60


async def test_start_in_zone_takes_its_own_plate_payment_and_end(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    aioclient_mock.get(HISTORY_URL, json={"Result": [ENDED]})
    await _setup(hass, entry, aioclient_mock, [])
    aioclient_mock.post(START_URL, json={"Result": ACTIVE_SESSION})

    # Act
    await hass.services.async_call(
        DOMAIN,
        "start_session_in_zone",
        {
            "zone_code": "5190",
            "license_plate": "xy-99-z",
            "payment_setup_id": "pay-7",
            "end_time": "2099-12-15 13:00:00",
        },
        blocking=True,
    )

    # Assert
    body = next(call[2] for call in aioclient_mock.mock_calls if call[0] == "POST")
    assert body["AccessDevice"]["Value"] == "XY99Z"
    assert body["PaymentSetupId"] == "pay-7"
    assert body["EndDateTimeUTC"] == "2099-12-15T21:00:00Z"


async def test_start_in_zone_needs_a_plate_and_a_payment_method(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [])

    with pytest.raises(ServiceValidationError, match="license plate and a payment method"):
        await hass.services.async_call(DOMAIN, "start_session_in_zone", {"zone_code": "5190"}, blocking=True)


async def test_start_in_zone_needs_a_zone_code(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [], OPTIONS)

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(DOMAIN, "start_session_in_zone", {}, blocking=True)


async def test_last_session_sensors_show_the_most_recently_ended_session(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange: the older session is listed first on purpose.
    older = {**ENDED, "id": "older", "sessionEndUTC": "2026-10-01T10:00:00Z", "totalPrice": {"totalAmount": 9.9}}
    aioclient_mock.get(HISTORY_URL, json={"Result": [older, ENDED, {"id": "never-ended"}]})

    # Act
    await _setup(hass, entry, aioclient_mock, [])

    # Assert
    assert hass.states.get("sensor.q_park_previous_session_start").state == "2026-11-25T15:42:51+00:00"
    attributes = hass.states.get("sensor.q_park_previous_session_zone_code").attributes
    assert attributes["session_end"].startswith("2026-11-25T15:54:33")
    assert attributes["zone_name"] == "Woensel"
    assert attributes["address"] == "Stationsplein 1, Utrecht"
    assert attributes["license_plate"] == "AB123C"
    duration = hass.states.get("sensor.q_park_previous_session_duration")
    assert float(duration.state) == pytest.approx(11.7, abs=0.1)
    assert duration.attributes["unit_of_measurement"] == "min"
    fee = hass.states.get("sensor.q_park_previous_session_fee")
    assert fee.state == "0.1"
    assert fee.attributes["unit_of_measurement"] == "EUR"


async def test_last_session_sensors_are_unknown_without_history(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [])

    for key in ("start", "duration", "zone_code", "fee"):
        assert hass.states.get(f"sensor.q_park_previous_session_{key}").state == "unknown"
    assert "zone_name" not in hass.states.get("sensor.q_park_previous_session_zone_code").attributes


async def test_history_failure_leaves_the_last_session_unknown_and_is_retried(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    aioclient_mock.get(HISTORY_URL, status=500, text="down")
    await _setup(hass, entry, aioclient_mock, [])
    assert "zone_name" not in hass.states.get("sensor.q_park_previous_session_zone_code").attributes

    # Act: the next poll finds the history working again.
    aioclient_mock.clear_requests()
    aioclient_mock.get(ACTIVE_URL, json={"Result": []})
    aioclient_mock.get(HISTORY_URL, json={"Result": [ENDED]})
    aioclient_mock.get(ENDED_ZONE_URL, json={"Result": OWN_ZONE})
    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL + timedelta(seconds=1))
    await hass.async_block_till_done()

    # Assert
    assert hass.states.get("sensor.q_park_previous_session_zone_code").attributes["zone_name"] == "Woensel"


async def test_history_is_read_again_only_when_a_session_starts_or_ends(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    await _setup(hass, entry, aioclient_mock, [])
    history_calls = lambda: sum(1 for call in aioclient_mock.mock_calls if call[1].path.endswith("/sessions/ended"))  # noqa: E731
    assert history_calls() == 1

    # Act: a poll with nothing changed, then a poll where a session has started.
    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL + timedelta(seconds=1))
    await hass.async_block_till_done()
    unchanged = history_calls()
    aioclient_mock.clear_requests()
    aioclient_mock.get(ACTIVE_URL, json={"Result": [ACTIVE_SESSION]})
    aioclient_mock.get(ZONE_URL, json={"Result": {}})
    aioclient_mock.get(HISTORY_URL, json={"Result": [ENDED]})
    aioclient_mock.get(ENDED_ZONE_URL, json={"Result": OWN_ZONE})
    async_fire_time_changed(hass, dt_util.utcnow() + 2 * SCAN_INTERVAL + timedelta(seconds=2))
    await hass.async_block_till_done()

    # Assert
    assert unchanged == 1
    assert history_calls() == 1
    assert hass.states.get("sensor.q_park_previous_session_zone_code").attributes["zone_name"] == "Woensel"


async def test_duration_sensor_counts_minutes_since_the_start(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    started = (dt_util.utcnow() - timedelta(minutes=42, seconds=20)).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Act
    await _setup(hass, entry, aioclient_mock, [{**ACTIVE_SESSION, "SessionStartUTC": started}])

    # Assert
    state = hass.states.get("sensor.q_park_active_session_duration")
    assert float(state.state) == pytest.approx(42, abs=1)
    assert state.attributes["unit_of_measurement"] == "min"


async def test_duration_sensor_is_unknown_without_a_start_time(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [{k: v for k, v in ACTIVE_SESSION.items() if k != "SessionStartUTC"}])

    assert hass.states.get("sensor.q_park_active_session_duration").state == "unknown"


async def test_refresh_now_reads_the_running_and_the_last_session_at_once(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    await _setup(hass, entry, aioclient_mock, [])
    assert "zone_name" not in hass.states.get("sensor.q_park_previous_session_zone_code").attributes
    aioclient_mock.clear_requests()
    aioclient_mock.get(ACTIVE_URL, json={"Result": []})
    aioclient_mock.get(HISTORY_URL, json={"Result": [ENDED]})
    aioclient_mock.get(ENDED_ZONE_URL, json={"Result": OWN_ZONE})
    aioclient_mock.get(PLATES_URL, json={"Result": PLATES})
    aioclient_mock.get(PAYMENTS_URL, json={"Result": PAYMENTS})

    # Act: no poll interval has passed and the set of running sessions did not change.
    await hass.services.async_call(DOMAIN, "refresh_now", {}, blocking=True)

    # Assert
    assert hass.states.get("sensor.q_park_previous_session_zone_code").attributes["zone_name"] == "Woensel"
    assert [call[1].path for call in aioclient_mock.mock_calls].count("/sessionhistory/v1/sessions/ended") == 1


async def test_refresh_now_reports_a_failure(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [])
    aioclient_mock.clear_requests()
    aioclient_mock.get(ACTIVE_URL, status=500, text="down")

    with pytest.raises(HomeAssistantError, match="Could not read the parking data"):
        await hass.services.async_call(DOMAIN, "refresh_now", {}, blocking=True)


async def test_reads_every_five_minutes_by_default(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [])

    assert entry.runtime_data.update_interval == timedelta(minutes=5)


async def test_the_interval_option_sets_the_base_interval(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [], {"scan_interval": 10})

    assert entry.runtime_data.update_interval == timedelta(minutes=10)


@pytest.mark.parametrize(("offset", "expected"), [(-60.0, 240), (-12.5, 287.5), (45.0, 345), (60.0, 360)])
async def test_every_read_is_moved_by_a_random_offset_of_up_to_a_minute(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    jitter: SimpleNamespace,
    offset: float,
    expected: float,
) -> None:
    # Arrange
    jitter.seconds = offset

    # Act
    await _setup(hass, entry, aioclient_mock, [])

    # Assert
    assert entry.runtime_data.update_interval == timedelta(seconds=expected)


async def test_a_short_interval_never_drops_below_half_a_minute(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, jitter: SimpleNamespace
) -> None:
    # Arrange: one minute minus the full one minute offset would be zero.
    jitter.seconds = -60.0

    # Act
    await _setup(hass, entry, aioclient_mock, [], {"scan_interval": 1})

    # Assert
    assert entry.runtime_data.update_interval == timedelta(seconds=30)


async def test_turning_auto_refresh_off_stops_the_timer_but_not_refresh_now(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    await _setup(hass, entry, aioclient_mock, [], {"auto_refresh": False})
    coordinator = entry.runtime_data
    calls_after_setup = len(aioclient_mock.mock_calls)

    # Act: a long time passes, then the user asks for a read.
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=3))
    await hass.async_block_till_done()
    calls_after_waiting = len(aioclient_mock.mock_calls)
    await hass.services.async_call(DOMAIN, "refresh_now", {}, blocking=True)

    # Assert
    assert coordinator.update_interval is None
    assert calls_after_waiting == calls_after_setup
    assert len(aioclient_mock.mock_calls) > calls_after_waiting


async def test_auto_refresh_is_on_by_default(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [])

    assert entry.runtime_data.update_interval is not None


async def test_start_button_falls_back_to_the_plate_and_payment_of_the_last_session(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange: nothing saved but the zone; the last session was parked with AB123C and payment method pay-9.
    aioclient_mock.get(HISTORY_URL, json={"Result": [ENDED]})
    await _setup(hass, entry, aioclient_mock, [], {"zone_code": "5190"})
    assert hass.states.get("button.q_park_start_parking").state == "unknown"
    aioclient_mock.post(VALIDATE_URL, json={"Result": {}})
    aioclient_mock.post(START_URL, json={"Result": ACTIVE_SESSION})

    # Act
    await hass.services.async_call("button", "press", {"entity_id": "button.q_park_start_parking"}, blocking=True)

    # Assert
    body = next(call[2] for call in aioclient_mock.mock_calls if call[0] == "POST" and call[1].path.endswith("/start"))
    assert body["AccessDevice"]["Value"] == "AB123C"
    assert body["PaymentSetupId"] == "pay-9"
    assert body["Zone"]["UID"] == "772.C34"


async def test_saved_plate_and_payment_win_over_the_last_session(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(HISTORY_URL, json={"Result": [ENDED]})
    await _setup(hass, entry, aioclient_mock, [], OPTIONS)
    aioclient_mock.post(START_URL, json={"Result": ACTIVE_SESSION})

    await hass.services.async_call("button", "press", {"entity_id": "button.q_park_start_parking"}, blocking=True)

    body = next(call[2] for call in aioclient_mock.mock_calls if call[0] == "POST")
    assert body["PaymentSetupId"] == "pay-1"


async def test_start_button_stays_unavailable_without_any_plate_or_payment_method(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange: a zone is saved, but nothing is saved and there is no last session to copy from.
    await _setup(hass, entry, aioclient_mock, [], {"zone_code": "5190"})

    # Assert
    assert hass.states.get("button.q_park_start_parking").state == "unavailable"


async def test_start_in_zone_falls_back_to_the_last_session_too(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(HISTORY_URL, json={"Result": [ENDED]})
    await _setup(hass, entry, aioclient_mock, [])
    aioclient_mock.post(VALIDATE_URL, json={"Result": {}})
    aioclient_mock.post(START_URL, json={"Result": ACTIVE_SESSION})

    await hass.services.async_call(DOMAIN, "start_session_in_zone", {"zone_code": "5190"}, blocking=True)

    body = next(call[2] for call in aioclient_mock.mock_calls if call[0] == "POST" and call[1].path.endswith("/start"))
    assert body["AccessDevice"]["Value"] == "AB123C"
    assert body["PaymentSetupId"] == "pay-9"


PLATES = [
    {"type": 1, "value": "AB123C", "countryCode": "nl", "name": "3008", "isDefault": True},
    {"type": 1, "value": "XY99Z", "countryCode": "nl", "isDefault": False},
]
PAYMENTS = [
    {
        "id": "pay-1",
        "paymentMethod": {"type": "SepaDD"},
        "status": "Active",
        "value": "NL00BANK0123456767",
        "isDefault": True,
    },
    {"id": "pay-2", "paymentMethod": {"type": "Card"}, "status": "Active", "value": "4242", "isDefault": False},
    {"id": "pay-3", "paymentMethod": {"type": "Card"}, "status": "Inactive", "value": "0000"},
]


async def _setup_with_choices(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    options: dict[str, Any] | None = None,
) -> None:
    """Set up with two plates and two active payment methods (one more is inactive)."""
    aioclient_mock.get(PLATES_URL, json={"Result": PLATES})
    aioclient_mock.get(PAYMENTS_URL, json={"Result": PAYMENTS})
    await _setup(hass, entry, aioclient_mock, [], options)


async def test_plate_and_payment_method_are_selectors_among_the_controls(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange / Act
    await _setup_with_choices(hass, entry, aioclient_mock, {"zone_code": "5190"})
    registry = er.async_get(hass)

    # Assert
    plate = hass.states.get("select.q_park_license_plate")
    payment = hass.states.get("select.q_park_payment_method")
    assert plate.attributes["options"] == ["Automatic", "AB123C (3008)", "XY99Z"]
    assert payment.attributes["options"] == ["Automatic", "SepaDD ···6767 (default)", "Card ···4242"]
    assert plate.state == payment.state == "Automatic"
    for entity_id in ("select.q_park_license_plate", "select.q_park_payment_method"):
        assert registry.async_get(entity_id).entity_category is None  # controls, not configuration
    assert registry.async_get("text.q_park_zone_code").entity_category is None


async def test_automatic_uses_the_default_plate_and_payment_method_of_the_account(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange: only the zone is saved, there is no last session, but the account has a default plate and payment.
    await _setup_with_choices(hass, entry, aioclient_mock, {"zone_uid": "7011"})
    aioclient_mock.post(START_URL, json={"Result": ACTIVE_SESSION})

    # Act
    assert hass.states.get("button.q_park_start_parking").state == "unknown"
    aioclient_mock.post(VALIDATE_URL, json={"Result": {}})
    await hass.services.async_call("button", "press", {"entity_id": "button.q_park_start_parking"}, blocking=True)

    # Assert
    assert hass.states.get("select.q_park_license_plate").attributes["in_use"] == "AB123C"
    assert hass.states.get("select.q_park_payment_method").attributes["in_use"] == "pay-1"
    body = next(call[2] for call in aioclient_mock.mock_calls if call[0] == "POST")
    assert body["AccessDevice"]["Value"] == "AB123C"
    assert body["PaymentSetupId"] == "pay-1"


async def test_chosen_plate_and_payment_method_are_used_and_automatic_undoes_it(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    await _setup_with_choices(hass, entry, aioclient_mock, OPTIONS)
    aioclient_mock.post(START_URL, json={"Result": ACTIVE_SESSION})

    # Act
    await hass.services.async_call(
        "select", "select_option", {"entity_id": "select.q_park_license_plate", "option": "XY99Z"}, blocking=True
    )
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": "select.q_park_payment_method", "option": "Card ···4242"},
        blocking=True,
    )

    # Assert
    assert hass.states.get("select.q_park_license_plate").state == "XY99Z"
    assert hass.states.get("select.q_park_payment_method").state == "Card ···4242"
    await hass.services.async_call("button", "press", {"entity_id": "button.q_park_start_parking"}, blocking=True)
    body = next(call[2] for call in aioclient_mock.mock_calls if call[0] == "POST")
    assert body["AccessDevice"]["Value"] == "XY99Z"
    assert body["PaymentSetupId"] == "pay-2"

    # Act: back to automatic, which is the saved plate of the options again.
    await hass.services.async_call(
        "select", "select_option", {"entity_id": "select.q_park_license_plate", "option": "Automatic"}, blocking=True
    )
    assert hass.states.get("select.q_park_license_plate").attributes["in_use"] == "ab-123-c"


async def test_a_choice_that_is_no_longer_on_offer_shows_as_unknown(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup_with_choices(hass, entry, aioclient_mock)

    entry.runtime_data.typed_plate = "GONE"
    entry.runtime_data.async_update_listeners()
    await hass.async_block_till_done()

    assert hass.states.get("select.q_park_license_plate").state == "unknown"


async def test_the_choices_are_restored_after_a_restart(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange: one choice that is still offered, one that is gone.
    mock_restore_cache(
        hass,
        [State("select.q_park_license_plate", "XY99Z"), State("select.q_park_payment_method", "Card ···9999")],
    )

    # Act
    await _setup_with_choices(hass, entry, aioclient_mock)

    # Assert
    assert hass.states.get("select.q_park_license_plate").state == "XY99Z"
    assert hass.states.get("select.q_park_payment_method").state == "Automatic"


async def test_a_failing_plate_list_leaves_only_automatic_and_refresh_now_reads_it_again(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    aioclient_mock.get(PLATES_URL, status=500, text="down")
    await _setup(hass, entry, aioclient_mock, [])
    assert hass.states.get("select.q_park_license_plate").attributes["options"] == ["Automatic"]
    aioclient_mock.clear_requests()
    aioclient_mock.get(ACTIVE_URL, json={"Result": []})
    aioclient_mock.get(HISTORY_URL, json={"Result": []})
    aioclient_mock.get(PLATES_URL, json={"Result": PLATES})
    aioclient_mock.get(PAYMENTS_URL, json={"Result": PAYMENTS})

    # Act
    await hass.services.async_call(DOMAIN, "refresh_now", {}, blocking=True)

    # Assert
    assert hass.states.get("select.q_park_license_plate").attributes["options"] == [
        "Automatic",
        "AB123C (3008)",
        "XY99Z",
    ]


async def test_the_duration_is_a_number_control(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange / Act: the options save 45 minutes.
    await _setup(hass, entry, aioclient_mock, [], OPTIONS)

    # Assert
    assert float(hass.states.get("number.q_park_parking_duration").state) == 45


async def test_the_duration_that_is_set_wins_and_is_used_by_the_button(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    await _setup(hass, entry, aioclient_mock, [], OPTIONS)
    aioclient_mock.post(START_URL, json={"Result": ACTIVE_SESSION})

    # Act
    await hass.services.async_call(
        "number", "set_value", {"entity_id": "number.q_park_parking_duration", "value": 20}, blocking=True
    )
    await hass.services.async_call("button", "press", {"entity_id": "button.q_park_start_parking"}, blocking=True)

    # Assert
    body = next(call[2] for call in aioclient_mock.mock_calls if call[0] == "POST")
    end = datetime.fromisoformat(body["EndDateTimeUTC"])
    assert 19 * 60 < (end - datetime.now(UTC)).total_seconds() <= 20 * 60


async def test_the_duration_is_restored_after_a_restart(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    mock_restore_cache(hass, [State("number.q_park_parking_duration", "30.0", {"custom": True})])

    await _setup(hass, entry, aioclient_mock, [])

    assert float(hass.states.get("number.q_park_parking_duration").state) == 30


async def test_a_restored_duration_that_is_not_a_number_is_ignored(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    mock_restore_cache(hass, [State("number.q_park_parking_duration", "soon", {"custom": True})])

    await _setup(hass, entry, aioclient_mock, [])

    assert float(hass.states.get("number.q_park_parking_duration").state) == 0


async def test_a_duration_of_zero_starts_without_an_end_time(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    await _setup(hass, entry, aioclient_mock, [], OPTIONS)
    aioclient_mock.post(VALIDATE_URL, json={"Result": {"parkingAllowedUntil": "2099-12-15T21:00:00"}})
    aioclient_mock.post(START_URL, json={"Result": ACTIVE_SESSION})

    # Act
    await hass.services.async_call(
        "number", "set_value", {"entity_id": "number.q_park_parking_duration", "value": 0}, blocking=True
    )
    await hass.services.async_call("button", "press", {"entity_id": "button.q_park_start_parking"}, blocking=True)

    # Assert: the end is the latest the zone allows, and it is not an end the user chose.
    assert float(hass.states.get("number.q_park_parking_duration").state) == 0
    body = next(call[2] for call in aioclient_mock.mock_calls if call[0] == "POST" and call[1].path.endswith("/start"))
    assert body["EndDateTimeUTC"] == "2099-12-15T21:00:00Z"
    assert body["UserSpecifiedEndTime"] is False


async def test_start_in_zone_with_duration_zero_has_no_end_time(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(HISTORY_URL, json={"Result": [ENDED]})
    await _setup(hass, entry, aioclient_mock, [])
    aioclient_mock.post(VALIDATE_URL, json={"Result": {"parkingAllowedUntil": "0001-01-01T00:00:00"}})
    aioclient_mock.post(START_URL, json={"Result": ACTIVE_SESSION})

    await hass.services.async_call(DOMAIN, "start_session_in_zone", {"zone_code": "5190", "duration": 0}, blocking=True)

    body = next(call[2] for call in aioclient_mock.mock_calls if call[0] == "POST" and call[1].path.endswith("/start"))
    assert body["UserSpecifiedEndTime"] is False
    end = datetime.fromisoformat(body["EndDateTimeUTC"])
    assert 23 * 3600 < (end - datetime.now(UTC)).total_seconds() <= 24 * 3600


async def test_start_session_with_duration_zero_has_no_end_time(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [])
    aioclient_mock.post(VALIDATE_URL, json={"Result": {}})
    aioclient_mock.post(START_URL, json={"Result": ACTIVE_SESSION})

    await hass.services.async_call(
        DOMAIN,
        "start_session",
        {"zone_uid": "7011", "license_plate": "AB123C", "payment_setup_id": "pay-1", "duration": 0},
        blocking=True,
    )

    body = next(call[2] for call in aioclient_mock.mock_calls if call[0] == "POST" and call[1].path.endswith("/start"))
    assert body["UserSpecifiedEndTime"] is False


async def test_a_running_session_cannot_get_no_end_time(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [ACTIVE_SESSION])

    with pytest.raises(ServiceValidationError, match="duration or an end time"):
        await hass.services.async_call(DOMAIN, "set_end_time", {"duration": 0}, blocking=True)


async def test_an_empty_duration_in_the_options_means_no_end_time(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    await _setup(hass, entry, aioclient_mock, [])
    form = await hass.config_entries.options.async_init(entry.entry_id)
    assert form["data_schema"].schema  # the form is shown

    # Act: the duration field was cleared, so the form sends none.
    result = await hass.config_entries.options.async_configure(form["flow_id"], {"zone_code": "5190"})

    # Assert
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["duration"] == 0
    await hass.async_block_till_done()  # the entry reloads with the new options
    assert float(hass.states.get("number.q_park_parking_duration").state) == 0


async def test_the_options_form_suggests_no_end_time_until_something_is_saved(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [])

    form = await hass.config_entries.options.async_init(entry.entry_id)

    duration = next(key for key in form["data_schema"].schema if str(key) == "duration")
    assert duration.description == {"suggested_value": 0}


async def test_a_duration_that_came_from_the_options_is_not_restored_as_if_set_here(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange: the last state shows 60 minutes, but it was not set on the device (no "custom" mark).
    mock_restore_cache(hass, [State("number.q_park_parking_duration", "60.0", {"custom": False})])

    # Act: the options now say 45.
    await _setup(hass, entry, aioclient_mock, [], OPTIONS)

    # Assert
    state = hass.states.get("number.q_park_parking_duration")
    assert float(state.state) == 45
    assert state.attributes["custom"] is False


async def test_the_custom_mark_shows_after_the_duration_is_set_on_the_device(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [], OPTIONS)

    await hass.services.async_call(
        "number", "set_value", {"entity_id": "number.q_park_parking_duration", "value": 15}, blocking=True
    )

    assert hass.states.get("number.q_park_parking_duration").attributes["custom"] is True


async def test_after_a_start_the_session_is_read_until_the_backend_lists_it(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange: the first reads after the start still show nothing, as the real backend does.
    await _setup(hass, entry, aioclient_mock, [], OPTIONS)
    aioclient_mock.clear_requests()
    aioclient_mock.get(ACTIVE_URL, json={"Result": []})
    aioclient_mock.get(HISTORY_URL, json={"Result": []})
    aioclient_mock.get(PLATES_URL, json={"Result": []})
    aioclient_mock.get(PAYMENTS_URL, json={"Result": []})
    aioclient_mock.post(START_URL, json={"Result": ACTIVE_SESSION})

    # Act
    await hass.services.async_call("button", "press", {"entity_id": "button.q_park_start_parking"}, blocking=True)
    reads = [call for call in aioclient_mock.mock_calls if call[1].path.endswith("/sessions/active")]

    # Assert: it keeps reading, and stops after the last try.
    assert len(reads) == 4


async def test_the_refresh_button_reads_q_park_now(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    await _setup(hass, entry, aioclient_mock, [])
    assert hass.states.get("binary_sensor.q_park_active_session").state == "off"
    aioclient_mock.clear_requests()
    aioclient_mock.get(ACTIVE_URL, json={"Result": [ACTIVE_SESSION]})
    aioclient_mock.get(ZONE_URL, json={"Result": OWN_ZONE})
    aioclient_mock.get(HISTORY_URL, json={"Result": []})
    aioclient_mock.get(PLATES_URL, json={"Result": []})
    aioclient_mock.get(PAYMENTS_URL, json={"Result": []})

    # Act
    await hass.services.async_call("button", "press", {"entity_id": "button.q_park_refresh_now"}, blocking=True)

    # Assert
    assert hass.states.get("binary_sensor.q_park_active_session").state == "on"


FIND_QUERY = "latitude=52.09&longitude=5.12&radiusInMeter=1000&limit=50"


def _mock_zones(aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(f"{OWN_URL}?{FIND_QUERY}&language=en", json={"Result": [OWN_ZONE]})
    aioclient_mock.get(f"{EXTERNAL_URL}?{FIND_QUERY}", json={"Result": [EXTERNAL_ZONE]})


async def _admin_id(hass: HomeAssistant, name: str) -> str:
    user = await hass.auth.async_create_user(name, group_ids=["system-admin"])
    return user.id


async def _press_find(hass: HomeAssistant, user_id: str | None) -> None:
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": "button.q_park_find_nearest_zone"},
        blocking=True,
        context=Context(user_id=user_id),
    )


async def test_find_nearest_zone_uses_the_car_tracker(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    await _setup(hass, entry, aioclient_mock, [])
    _mock_zones(aioclient_mock)
    hass.states.async_set("device_tracker.car", "not_home", {"latitude": 52.09, "longitude": 5.12})
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": "select.q_park_car_tracker", "option": "device_tracker.car"},
        blocking=True,
    )

    # Act
    await _press_find(hass, None)

    # Assert: the street zone with a code is chosen, and the box shows its code.
    assert hass.states.get("text.q_park_zone_code").state == "5190"
    assert entry.runtime_data.found_zone.uid == "772.C34"


async def test_find_nearest_zone_falls_back_to_the_person_who_presses(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    await _setup(hass, entry, aioclient_mock, [])
    _mock_zones(aioclient_mock)
    me, other = await _admin_id(hass, "me"), await _admin_id(hass, "other")
    hass.states.async_set("person.me", "not_home", {"user_id": me, "latitude": 52.09, "longitude": 5.12})
    hass.states.async_set("person.other", "not_home", {"user_id": other, "latitude": 1.0, "longitude": 1.0})

    # Act
    await _press_find(hass, me)

    # Assert
    assert hass.states.get("text.q_park_zone_code").state == "5190"


@pytest.mark.parametrize("has_user", [False, True])
async def test_find_nearest_zone_needs_a_user_with_a_person(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, has_user: bool
) -> None:
    # Arrange
    await _setup(hass, entry, aioclient_mock, [])
    user_id = await _admin_id(hass, "nobody") if has_user else None

    # Act / Assert
    with pytest.raises(ServiceValidationError):
        await _press_find(hass, user_id)


async def test_find_nearest_zone_reports_an_empty_search(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    await _setup(hass, entry, aioclient_mock, [])
    aioclient_mock.get(f"{OWN_URL}?{FIND_QUERY}&language=en", json={"Result": [OWN_ZONE]})  # a garage has no code
    aioclient_mock.get(f"{EXTERNAL_URL}?{FIND_QUERY}", json={"Result": []})
    me = await _admin_id(hass, "me")
    hass.states.async_set("person.me", "not_home", {"user_id": me, "latitude": 52.09, "longitude": 5.12})

    # Act / Assert
    with pytest.raises(ServiceValidationError):
        await _press_find(hass, me)


async def test_start_parking_uses_the_zone_the_find_button_found(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange: a new zone, not in the history, found around the car.
    await _setup(hass, entry, aioclient_mock, [], {**OPTIONS, "zone_uid": None})
    _mock_zones(aioclient_mock)
    aioclient_mock.post(START_URL, json={"Result": ACTIVE_SESSION})
    hass.states.async_set("device_tracker.car", "not_home", {"latitude": 52.09, "longitude": 5.12})
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": "select.q_park_car_tracker", "option": "device_tracker.car"},
        blocking=True,
    )
    await _press_find(hass, None)

    # Act
    await hass.services.async_call("button", "press", {"entity_id": "button.q_park_start_parking"}, blocking=True)

    # Assert: the start call named the zone id found by the button.
    start_calls = [call for call in aioclient_mock.mock_calls if call[0] == "POST" and call[1].path.endswith("start")]
    assert any("772.C34" in str(call[2]) for call in start_calls)


def _street_zone(code: str, latitude: float) -> dict[str, Any]:
    return {
        "Id": f"uid-{code}",
        "CountryCode": "NL",
        "Name": f"Street {code}",
        "ZoneProvider": 2,
        "SellingPoints": [{"Id": f"sp{code}", "PublicId": code, "Location": {"Latitude": latitude, "Longitude": 5.12}}],
    }


async def test_nearby_zone_select_lists_the_closest_five_around_the_car_and_the_person(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange: the person is at 52.09, the car at 52.10. Zone 1111 is found from both points.
    await _setup(hass, entry, aioclient_mock, [])
    person_zones = [_street_zone(code, lat) for code, lat in (("1111", 52.0905), ("2222", 52.0910), ("3333", 52.0920))]
    car_zones = [_street_zone(code, lat) for code, lat in (("1111", 52.0905), ("4444", 52.1001), ("5555", 52.1003))]
    car_zones += [_street_zone("6666", 52.1010), _street_zone("7777", 52.1020)]
    aioclient_mock.get(f"{OWN_URL}?{FIND_QUERY}&language=en", json={"Result": []})
    aioclient_mock.get(f"{EXTERNAL_URL}?{FIND_QUERY}", json={"Result": person_zones})
    car_query = "latitude=52.1&longitude=5.12&radiusInMeter=1000&limit=50"
    aioclient_mock.get(f"{OWN_URL}?{car_query}&language=en", json={"Result": []})
    aioclient_mock.get(f"{EXTERNAL_URL}?{car_query}", json={"Result": car_zones})
    hass.states.async_set("device_tracker.car", "not_home", {"latitude": 52.1, "longitude": 5.12})
    me = await _admin_id(hass, "me")
    hass.states.async_set("person.me", "not_home", {"user_id": me, "latitude": 52.09, "longitude": 5.12})
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": "select.q_park_car_tracker", "option": "device_tracker.car"},
        blocking=True,
    )

    # Act
    await _press_find(hass, me)

    # Assert: five distinct codes, closest first, and the closest is already chosen.
    state = hass.states.get("select.q_park_nearby_zone")
    options = state.attributes["options"]
    codes = [zone["zone_code"] for zone in state.attributes["zones"][:5]]
    assert len(codes) == 5
    assert len(set(codes)) == 5
    assert options[2] == "1111 - Street 1111"
    assert [option.split(" - ")[0] for option in options] == codes
    assert state.attributes["zones"][2]["measured_from"] == "me"
    assert state.attributes["zones"][2]["distance"] == 56
    assert codes[:3] == ["4444", "5555", "1111"]  # 1111 is listed once, at its distance from the closer point
    assert "3333" not in codes
    assert "7777" not in codes
    assert state.state == options[0]
    assert hass.states.get("text.q_park_zone_code").state == "4444"
    assert state.attributes["zone_code"] == "4444"
    assert state.attributes["zone_name"] == "Street 4444"
    assert state.attributes["measured_from"] == "the car"
    assert state.attributes["distance"] == round(state.attributes["zones"][0]["distance"])
    assert state.attributes["zone_uid"] == "uid-4444"
    assert state.attributes["zone_provider"] == "npr"
    # The attribute keeps every zone found, also the ones that did not fit in the list.
    assert len(state.attributes["zones"]) == 7
    assert {zone["zone_code"] for zone in state.attributes["zones"]} >= {"3333", "7777"}

    # Act: choose another zone from the list.
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": "select.q_park_nearby_zone", "option": options[2]},
        blocking=True,
    )

    # Assert
    assert hass.states.get("text.q_park_zone_code").state == codes[2]
    assert hass.states.get("select.q_park_nearby_zone").attributes["zone_code"] == codes[2]
    assert entry.runtime_data.found_zone.uid == f"uid-{codes[2]}"


ENDED_SESSION = {
    "Id": "ended-1",
    "SessionStartUTC": "2099-12-14T10:00:00",
    "SessionEndUTC": "2099-12-14T11:00:00",
    "Zone": {"CountryCode": "nl", "UID": "7011", "Provider": 1, "SellingPoint": {"PublicId": "5190"}},
}


async def test_the_previous_and_active_session_show_the_zone_code_from_the_history(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange: Q-Park sends no code for the running session, only the zone id the history knows.
    aioclient_mock.get(HISTORY_URL, json={"Result": [ENDED_SESSION]})
    entry.add_to_hass(hass)
    aioclient_mock.get(ACTIVE_URL, json={"Result": [ACTIVE_SESSION]})
    aioclient_mock.get(ZONE_URL, json={"Result": OWN_ZONE})
    aioclient_mock.get(PLATES_URL, json={"Result": []})
    aioclient_mock.get(PAYMENTS_URL, json={"Result": []})

    # Act
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Assert
    assert hass.states.get("sensor.q_park_previous_session_zone_code").state == "5190"
    assert hass.states.get("sensor.q_park_active_session_zone_code").state == "5190"


async def test_the_active_session_zone_code_comes_from_q_park_when_it_sends_one(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    session = {**ACTIVE_SESSION, "Zone": {**ACTIVE_SESSION["Zone"], "SellingPoint": {"PublicId": "6000"}}}

    # Act
    await _setup(hass, entry, aioclient_mock, [session])

    # Assert: the code of the running session is its own, and nothing ended yet.
    assert hass.states.get("sensor.q_park_active_session_zone_code").state == "6000"
    assert hass.states.get("sensor.q_park_previous_session_zone_code").state == "unknown"


async def test_a_zone_farther_than_200_metres_is_listed_but_not_selected(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange: the only zone is about 550 metres away.
    await _setup(hass, entry, aioclient_mock, [])
    aioclient_mock.get(f"{OWN_URL}?{FIND_QUERY}&language=en", json={"Result": []})
    aioclient_mock.get(f"{EXTERNAL_URL}?{FIND_QUERY}", json={"Result": [_street_zone("8888", 52.095)]})
    me = await _admin_id(hass, "me")
    hass.states.async_set("person.me", "not_home", {"user_id": me, "latitude": 52.09, "longitude": 5.12})

    # Act
    await _press_find(hass, me)

    # Assert: it is on the list with its distance, but the zone code box stays empty.
    state = hass.states.get("select.q_park_nearby_zone")
    assert state.attributes["options"] == ["8888 - Street 8888"]
    assert state.attributes["zones"][0]["distance"] > 200
    assert state.state == "unknown"
    assert hass.states.get("text.q_park_zone_code").state == ""
    assert entry.runtime_data.found_zone is None

    # Act: choosing it by hand works.
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": "select.q_park_nearby_zone", "option": "8888 - Street 8888"},
        blocking=True,
    )

    # Assert
    assert hass.states.get("text.q_park_zone_code").state == "8888"


async def test_a_search_forgets_the_zone_of_an_earlier_one(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange: 8888 was chosen before, and is still on the list but about 550 metres away.
    await _setup(hass, entry, aioclient_mock, [])
    aioclient_mock.get(f"{OWN_URL}?{FIND_QUERY}&language=en", json={"Result": []})
    aioclient_mock.get(f"{EXTERNAL_URL}?{FIND_QUERY}", json={"Result": [_street_zone("8888", 52.095)]})
    me = await _admin_id(hass, "me")
    hass.states.async_set("person.me", "not_home", {"user_id": me, "latitude": 52.09, "longitude": 5.12})
    await _press_find(hass, me)
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": "select.q_park_nearby_zone", "option": "8888 - Street 8888"},
        blocking=True,
    )
    assert hass.states.get("text.q_park_zone_code").state == "8888"

    # Act
    await _press_find(hass, me)

    # Assert: it is listed again, but no longer chosen.
    state = hass.states.get("select.q_park_nearby_zone")
    assert state.attributes["options"] == ["8888 - Street 8888"]
    assert state.state == "unknown"
    assert "zone_code" not in state.attributes
    assert hass.states.get("text.q_park_zone_code").state == ""
    assert entry.runtime_data.found_zone is None


@pytest.mark.parametrize("has_location", [False, True])
async def test_a_failed_search_leaves_the_zone_list_and_the_zone_code_empty(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, has_location: bool
) -> None:
    # Arrange: a first search selects 5190; the next one has no location, or finds nothing.
    await _setup(hass, entry, aioclient_mock, [])
    _mock_zones(aioclient_mock)
    me = await _admin_id(hass, "me")
    person = {"user_id": me, "latitude": 52.09, "longitude": 5.12}
    hass.states.async_set("person.me", "not_home", person)
    await _press_find(hass, me)
    assert hass.states.get("text.q_park_zone_code").state == "5190"
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{OWN_URL}?{FIND_QUERY}&language=en", json={"Result": []})
    aioclient_mock.get(f"{EXTERNAL_URL}?{FIND_QUERY}", json={"Result": []})
    hass.states.async_set("person.me", "not_home", person if has_location else {"user_id": me})

    # Act
    with pytest.raises(ServiceValidationError):
        await _press_find(hass, me)

    # Assert
    state = hass.states.get("select.q_park_nearby_zone")
    assert state.state == "unknown"
    assert state.attributes["options"] == []
    assert state.attributes["zones"] == []
    assert hass.states.get("text.q_park_zone_code").state == ""


REAL_SHAPE_ZONE = {
    "id": "772.A11",
    "externalId": "A11",
    "parentId": "772",
    "type": "BETAALDP",
    "zoneProvider": "NPR",
    "countryCode": "nl",
    "areas": [{"location": {"latitude": 51.44, "longitude": 5.47}}],
    "sellingPoints": [
        {
            "id": "a",
            "publicId": "5112",
            "name": "Eindhoven - Stationsweg 54",
            "location": {"latitude": 51.4417, "longitude": 5.4815},
        },
        {
            "id": "b",
            "publicId": "5127",
            "name": "Eindhoven - Gagelstraat 6",
            "location": {"latitude": 51.4410, "longitude": 5.4712},
        },
    ],
    "name": "Centrum - uurtarief A",
}


def test_every_selling_point_of_a_street_zone_is_its_own_zone_with_city_and_address() -> None:
    # Act
    zones = NearbyZone.from_external_points(REAL_SHAPE_ZONE)
    odd = NearbyZone.from_external_points({"id": "9.1", "sellingPoints": [{"publicId": "1", "name": "Eindhoven"}]})

    # Assert
    assert [(zone.code, zone.uid, zone.address, zone.city) for zone in zones] == [
        ("5112", "772.A11", "Stationsweg 54", "Eindhoven"),
        ("5127", "772.A11", "Gagelstraat 6", "Eindhoven"),
    ]
    assert zones[1].name == "Centrum - uurtarief A"
    assert (zones[1].latitude, zones[1].longitude) == (51.4410, 5.4712)
    assert NearbyZone.from_external(REAL_SHAPE_ZONE).code == "5112"
    assert (odd[0].address, odd[0].city) == (None, "Eindhoven")


async def test_the_closest_selling_point_of_a_zone_gives_the_code_with_its_address(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange: the person stands next to the second selling point of the zone.
    await _setup(hass, entry, aioclient_mock, [])
    query = "latitude=51.441&longitude=5.4712&radiusInMeter=1000&limit=50"
    aioclient_mock.get(f"{OWN_URL}?{query}&language=en", json={"Result": []})
    aioclient_mock.get(f"{EXTERNAL_URL}?{query}", json={"Result": [REAL_SHAPE_ZONE]})
    me = await _admin_id(hass, "me")
    hass.states.async_set("person.me", "not_home", {"user_id": me, "latitude": 51.441, "longitude": 5.4712})

    # Act
    await _press_find(hass, me)

    # Assert
    state = hass.states.get("select.q_park_nearby_zone")
    assert state.state == "5127 - Centrum - uurtarief A"
    assert state.attributes["address"] == "Gagelstraat 6"
    assert state.attributes["city"] == "Eindhoven"
    assert [zone["zone_code"] for zone in state.attributes["zones"]] == ["5127", "5112"]
    assert hass.states.get("text.q_park_zone_code").state == "5127"


HISTORY_ZONE = {
    "uid": "772.C34",
    "countryCode": "nl",
    "name": "Rest Eindhoven - WoenselXL",
    "publicId": "5190",
    "sellingPoint": {"publicId": "5190", "name": "Eindhoven - Winkelcentrum Woensel 290 A"},
}


async def test_the_zone_code_sensors_carry_the_address_and_city_the_session_names(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange: both the running and the ended session name their street in the selling point.
    ended = {**ENDED_SESSION, "Zone": HISTORY_ZONE}
    running = {**ACTIVE_SESSION, "Zone": {**HISTORY_ZONE, "Name": "Rest Eindhoven - WoenselXL"}}
    aioclient_mock.get(HISTORY_URL, json={"Result": [ended]})
    aioclient_mock.get(ACTIVE_URL, json={"Result": [running]})
    aioclient_mock.get(PLATES_URL, json={"Result": []})
    aioclient_mock.get(PAYMENTS_URL, json={"Result": []})
    entry.add_to_hass(hass)

    # Act
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Assert: no zone lookup was needed.
    for sensor in ("active", "previous"):
        attributes = hass.states.get(f"sensor.q_park_{sensor}_session_zone_code").attributes
        assert attributes["address"] == "Winkelcentrum Woensel 290 A"
        assert attributes["city"] == "Eindhoven"
    assert not [call for call in aioclient_mock.mock_calls if "facilities" in str(call[1])]
