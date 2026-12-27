"""Tests of the Q-Park actions, the stop button and the diagnostics."""

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker, AiohttpClientMockResponse

from custom_components.qpark.api import API_URL
from custom_components.qpark.const import DOMAIN
from custom_components.qpark.coordinator import START_SETTLE_TRIES
from custom_components.qpark.diagnostics import async_get_config_entry_diagnostics

from .conftest import (
    ACTIVE_SESSION,
    ACTIVE_URL,
    API_KEY,
    HISTORY_URL,
    PAYMENTS_URL,
    PLATES_URL,
    SESSION_ID,
    START_URL,
    ZONE_URL,
)

SESSIONS = f"{API_URL}/mstpsessiontracking/v1/mobile/sessions"
START_DATA = {"zone_uid": "7011", "license_plate": "AB123C", "payment_setup_id": "pay-1"}


async def _setup(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, sessions: list[dict]
) -> None:
    aioclient_mock.get(ACTIVE_URL, json={"Result": sessions})
    aioclient_mock.get(ZONE_URL, json={"Result": {}})
    aioclient_mock.get(HISTORY_URL, json={"Result": []})
    aioclient_mock.get(PLATES_URL, json={"Result": []})
    aioclient_mock.get(PAYMENTS_URL, json={"Result": []})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _posts(aioclient_mock: AiohttpClientMocker) -> list[tuple]:
    return [call for call in aioclient_mock.mock_calls if call[0] == "POST"]


async def test_start_maps_the_provider_and_parking_type(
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
            **START_DATA,
            "zone_country_code": "be",
            "zone_provider": "npr",
            "parking_type": "barrier",
            "plate_country_code": "be",
            "duration": 45,
        },
        blocking=True,
    )

    # Assert
    body = _posts(aioclient_mock)[-1][2]
    assert body["Zone"] == {"CountryCode": "BE", "UID": "7011", "Provider": 2, "SellingPoint": None, "ParkingType": 1}
    assert body["AccessDevice"]["CountryCode"] == "BE"


async def test_start_with_an_end_time_converts_to_utc(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange: the test time zone is US/Pacific, which is UTC-8 in December.
    await _setup(hass, entry, aioclient_mock, [])
    aioclient_mock.post(START_URL, json={"Result": ACTIVE_SESSION})

    # Act
    await hass.services.async_call(
        DOMAIN, "start_session", {**START_DATA, "end_time": "2099-12-15 13:00:00"}, blocking=True
    )

    # Assert
    assert _posts(aioclient_mock)[-1][2]["EndDateTimeUTC"] == "2099-12-15T21:00:00Z"


async def test_an_end_time_in_the_past_is_refused(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [])

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "start_session", {**START_DATA, "end_time": "2000-01-01 00:00:00"}, blocking=True
        )

    assert not _posts(aioclient_mock)


async def test_an_unknown_account_is_refused(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [ACTIVE_SESSION])

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "stop_session", {"config_entry_id": "nope"}, blocking=True)


async def test_stop_without_an_id_stops_every_running_session(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    second = {**ACTIVE_SESSION, "Id": "99999999-aaaa-bbbb-cccc-dddddddddddd"}
    await _setup(hass, entry, aioclient_mock, [ACTIVE_SESSION, second])
    aioclient_mock.post(f"{SESSIONS}/{SESSION_ID}/stop", json={"Result": {}})
    aioclient_mock.post(f"{SESSIONS}/{second['Id']}/stop", json={"Result": {}})

    # Act
    await hass.services.async_call(DOMAIN, "stop_session", {"config_entry_id": entry.entry_id}, blocking=True)

    # Assert
    assert [call[1].path for call in _posts(aioclient_mock)] == [
        f"/mstpsessiontracking/v1/mobile/sessions/{SESSION_ID}/stop",
        f"/mstpsessiontracking/v1/mobile/sessions/{second['Id']}/stop",
    ]


async def test_stop_with_an_id_stops_only_that_session(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    await _setup(hass, entry, aioclient_mock, [ACTIVE_SESSION])
    aioclient_mock.post(f"{SESSIONS}/other-id/stop", json={"Result": {}})

    # Act
    await hass.services.async_call(DOMAIN, "stop_session", {"session_id": "other-id"}, blocking=True)

    # Assert
    assert [call[1].path for call in _posts(aioclient_mock)] == [
        "/mstpsessiontracking/v1/mobile/sessions/other-id/stop"
    ]


async def _stop_while_listed(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    *,
    listed_reads: int,
    stop: tuple[str, str, dict],
) -> list:
    """Stop the running session while Q-Park still lists it for the first `listed_reads` reads after the stop.

    Returns the reads of the running sessions after the stop (the setup reads are not counted).
    """
    await _setup(hass, entry, aioclient_mock, [ACTIVE_SESSION])
    reads = []

    async def running(method, url, data):
        reads.append(url)
        sessions = [ACTIVE_SESSION] if len(reads) <= listed_reads else []
        return AiohttpClientMockResponse(method, url, json={"Result": sessions})

    aioclient_mock.clear_requests()
    aioclient_mock.post(f"{SESSIONS}/{SESSION_ID}/stop", json={"Result": {}})
    aioclient_mock.get(ACTIVE_URL, side_effect=running)
    aioclient_mock.get(ZONE_URL, json={"Result": {}})
    aioclient_mock.get(HISTORY_URL, json={"Result": []})
    aioclient_mock.get(PLATES_URL, json={"Result": []})
    aioclient_mock.get(PAYMENTS_URL, json={"Result": []})

    await hass.services.async_call(*stop, blocking=True)
    return reads


async def test_stop_reads_again_until_the_session_is_gone(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Act: Q-Park still lists the session on the first read after the stop, and not on the second
    reads = await _stop_while_listed(hass, entry, aioclient_mock, listed_reads=1, stop=(DOMAIN, "stop_session", {}))

    # Assert
    assert len(reads) == 2
    assert hass.states.get("binary_sensor.q_park_active_session").state == "off"


async def test_stop_button_reads_again_until_the_session_is_gone(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Act
    reads = await _stop_while_listed(
        hass,
        entry,
        aioclient_mock,
        listed_reads=1,
        stop=("button", "press", {"entity_id": "button.q_park_stop_parking"}),
    )

    # Assert
    assert len(reads) == 2
    assert hass.states.get("binary_sensor.q_park_active_session").state == "off"


async def test_stop_gives_up_reading_when_the_session_stays_listed(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Act: Q-Park never drops the session within the tries
    reads = await _stop_while_listed(hass, entry, aioclient_mock, listed_reads=99, stop=(DOMAIN, "stop_session", {}))

    # Assert: it stops after the tries and leaves the next poll to correct the state
    assert len(reads) == START_SETTLE_TRIES
    assert hass.states.get("binary_sensor.q_park_active_session").state == "on"


async def test_stopping_no_sessions_does_nothing(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [])
    calls = len(aioclient_mock.mock_calls)

    await entry.runtime_data.async_stop_sessions([])

    assert len(aioclient_mock.mock_calls) == calls


async def test_stop_failure_is_reported(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [ACTIVE_SESSION])
    aioclient_mock.post(f"{SESSIONS}/{SESSION_ID}/stop", status=400, json={"Error": {"Message": "too late"}})

    with pytest.raises(HomeAssistantError, match="too late"):
        await hass.services.async_call(DOMAIN, "stop_session", {}, blocking=True)


async def test_button_failure_is_reported(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [ACTIVE_SESSION])
    aioclient_mock.post(f"{SESSIONS}/{SESSION_ID}/stop", status=500, text="down")

    with pytest.raises(HomeAssistantError, match="down"):
        await hass.services.async_call("button", "press", {"entity_id": "button.q_park_stop_parking"}, blocking=True)


async def test_set_end_time_converts_to_utc_and_uses_the_app_format(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange: US/Pacific is UTC-8 in December, so 13:00 local is 21:00 UTC.
    await _setup(hass, entry, aioclient_mock, [ACTIVE_SESSION])
    aioclient_mock.post(f"{SESSIONS}/{SESSION_ID}/setendtime", json={"Result": {}})

    # Act
    await hass.services.async_call(DOMAIN, "set_end_time", {"end_time": "2099-12-15 13:00:00"}, blocking=True)

    # Assert
    assert _posts(aioclient_mock)[-1][1].query["sessionEndDateTimeUtc"] == "12/15/2099 21:00:00"


async def test_set_end_time_needs_an_end_and_a_session(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [])

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "set_end_time", {}, blocking=True)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "set_end_time", {"duration": 30}, blocking=True)


async def test_set_end_time_failure_is_reported(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [ACTIVE_SESSION])
    aioclient_mock.post(f"{SESSIONS}/{SESSION_ID}/setendtime", status=400, json={"Error": {"Message": "nope"}})

    with pytest.raises(HomeAssistantError, match="nope"):
        await hass.services.async_call(DOMAIN, "set_end_time", {"duration": 30}, blocking=True)


async def test_diagnostics_redact_credentials_and_plates(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange
    await _setup(hass, entry, aioclient_mock, [ACTIVE_SESSION])

    # Act
    result = await async_get_config_entry_diagnostics(hass, entry)

    # Assert
    text = str(result)
    for secret in (API_KEY, "access-1", "refresh-1", "AB123C", SESSION_ID, "7011"):
        assert secret not in text
    assert result["entry"]["api_key"] == "**REDACTED**"
    assert result["active_sessions"][0]["parking_state"] == 1
