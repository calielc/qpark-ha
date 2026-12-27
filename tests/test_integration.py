"""Tests of setup, entities and services of the Q-Park integration."""

from datetime import timedelta

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.qpark.const import DOMAIN, SCAN_INTERVAL

from .conftest import (
    ACTIVE_SESSION,
    ACTIVE_URL,
    HISTORY_URL,
    PAYMENTS_URL,
    PLATES_URL,
    SESSION_ID,
    START_URL,
    STOP_URL,
    ZONE_URL,
)

BINARY = "binary_sensor.q_park_active_session"
STOP_BUTTON = "button.q_park_stop_parking"


async def _setup(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    sessions: list[dict],
) -> None:
    aioclient_mock.get(ACTIVE_URL, json={"Result": sessions})
    aioclient_mock.get(ZONE_URL, json={"Result": {}})
    aioclient_mock.get(HISTORY_URL, json={"Result": []})
    aioclient_mock.get(PLATES_URL, json={"Result": []})
    aioclient_mock.get(PAYMENTS_URL, json={"Result": []})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_session_running(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [ACTIVE_SESSION])

    assert hass.states.get(BINARY).state == STATE_ON
    attributes = hass.states.get("sensor.q_park_active_session_zone_code").attributes
    assert attributes["zone_name"] == "Centrum"
    assert attributes["license_plate"] == "AB123C"
    price = hass.states.get("sensor.q_park_active_session_estimated_price")
    assert price.state == "4.5"
    assert price.attributes["unit_of_measurement"] == "EUR"
    assert attributes["session_end"].startswith("2099-12-15T12:00")
    assert hass.states.get(STOP_BUTTON).state != STATE_UNAVAILABLE


async def test_no_session(hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    await _setup(hass, entry, aioclient_mock, [])

    assert hass.states.get(BINARY).state == STATE_OFF
    assert hass.states.get("sensor.q_park_active_session_zone_code").state == STATE_UNKNOWN
    assert "zone_name" not in hass.states.get("sensor.q_park_active_session_zone_code").attributes
    assert hass.states.get(STOP_BUTTON).state == STATE_UNAVAILABLE


async def test_state_follows_polling(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [])
    assert hass.states.get(BINARY).state == STATE_OFF

    aioclient_mock.clear_requests()
    aioclient_mock.get(ACTIVE_URL, json={"Result": [ACTIVE_SESSION]})
    aioclient_mock.get(ZONE_URL, json={"Result": {}})
    aioclient_mock.get(HISTORY_URL, json={"Result": []})
    aioclient_mock.get(PLATES_URL, json={"Result": []})
    aioclient_mock.get(PAYMENTS_URL, json={"Result": []})
    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL + timedelta(seconds=1))
    await hass.async_block_till_done()

    assert hass.states.get(BINARY).state == STATE_ON


async def test_rejected_login_starts_reauth(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(ACTIVE_URL, status=401, json={"message": "denied"})
    entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert any(hass.config_entries.flow.async_progress_by_handler(DOMAIN))


async def test_backend_down_retries_setup(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(ACTIVE_URL, status=500, json={"Error": {"Message": "down"}})
    entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_unload(hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    await _setup(hass, entry, aioclient_mock, [])

    assert await hass.config_entries.async_unload(entry.entry_id)

    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_stop_button(hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    await _setup(hass, entry, aioclient_mock, [ACTIVE_SESSION])
    aioclient_mock.post(STOP_URL, json={"Result": {}})

    await hass.services.async_call("button", "press", {"entity_id": STOP_BUTTON}, blocking=True)

    posts = [call for call in aioclient_mock.mock_calls if call[0] == "POST"]
    assert posts[-1][1].path.endswith(f"{SESSION_ID}/stop")


async def test_start_service(hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    await _setup(hass, entry, aioclient_mock, [])
    aioclient_mock.post(START_URL, json={"Result": ACTIVE_SESSION})

    await hass.services.async_call(
        DOMAIN,
        "start_session",
        {
            "zone_uid": "7011",
            "license_plate": "ab-123-c",
            "payment_setup_id": "pay-1",
            "duration": 60,
        },
        blocking=True,
    )

    post = next(call for call in aioclient_mock.mock_calls if call[0] == "POST")
    assert post[2]["Zone"]["UID"] == "7011"
    assert post[2]["AccessDevice"]["Value"] == "AB123C"
    assert post[2]["PaymentSetupId"] == "pay-1"


async def test_start_needs_an_end(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [])

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "start_session",
            {"zone_uid": "7011", "license_plate": "AB123C", "payment_setup_id": "p"},
            blocking=True,
        )


async def test_start_error_is_reported(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [])
    aioclient_mock.post(START_URL, status=400, json={"Error": {"Message": "no funds"}})

    with pytest.raises(HomeAssistantError, match="no funds"):
        await hass.services.async_call(
            DOMAIN,
            "start_session",
            {
                "zone_uid": "7011",
                "license_plate": "AB123C",
                "payment_setup_id": "p",
                "duration": 30,
            },
            blocking=True,
        )


async def test_stop_service_without_session(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [])

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "stop_session", {}, blocking=True)


async def test_entities_are_registered(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    await _setup(hass, entry, aioclient_mock, [])

    registry = er.async_get(hass)
    unique_ids = {item.unique_id for item in er.async_entries_for_config_entry(registry, entry.entry_id)}
    assert len(unique_ids) == 19
    assert {
        f"{entry.entry_id}_session_price",
        f"{entry.entry_id}_start_session",
        f"{entry.entry_id}_zone_code",
        f"{entry.entry_id}_license_plate",
        f"{entry.entry_id}_payment_method",
        f"{entry.entry_id}_duration",
        f"{entry.entry_id}_session_duration",
        f"{entry.entry_id}_last_session_fee",
    } <= unique_ids


async def test_sensors_of_an_earlier_version_are_removed(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    # Arrange: an older version registered the address and plate sensors.
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    old = {
        key: registry.async_get_or_create("sensor", DOMAIN, f"{entry.entry_id}_{key}", config_entry=entry).entity_id
        for key in ("session_address", "last_session_license_plate", "session_zone")
    }

    # Act
    await _setup(hass, entry, aioclient_mock, [])

    # Assert
    assert all(registry.async_get(entity_id) is None for entity_id in old.values())
    assert registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_session_zone_code") is not None
