"""Tests of the Q-Park config flow."""

from typing import Any
from unittest.mock import patch

from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.qpark.api import TOKEN_URL, QParkApiError, QParkAuthError, QParkConnectionError
from custom_components.qpark.const import CONF_API_KEY, CONF_REFRESH_TOKEN, DOMAIN

from .conftest import ACTIVE_URL, API_KEY, HISTORY_URL, PAYMENTS_URL, PLATES_URL

LOGIN = "custom_components.qpark.config_flow.async_login_with_password"
USER_INPUT = {CONF_API_KEY: API_KEY, "username": "me@example.com", "password": "secret-pass"}


async def _start(hass: HomeAssistant) -> str:
    """Open the flow and return its id."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["step_id"] == "user"
    return result["flow_id"]


async def test_full_flow(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    token_body: dict[str, Any],
) -> None:
    aioclient_mock.post(TOKEN_URL, json=token_body)
    aioclient_mock.get(ACTIVE_URL, json={"Result": []})
    aioclient_mock.get(HISTORY_URL, json={"Result": []})
    aioclient_mock.get(PLATES_URL, json={"Result": []})
    aioclient_mock.get(PAYMENTS_URL, json={"Result": []})
    flow_id = await _start(hass)

    with patch(LOGIN, return_value="abc") as login:
        result = await hass.config_entries.flow.async_configure(flow_id, USER_INPUT)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "me@example.com"
    assert result["result"].unique_id == "user-1"
    assert result["data"][CONF_API_KEY] == API_KEY
    assert result["data"][CONF_REFRESH_TOKEN] == "refresh-1"
    assert login.call_args.args[1:3] == ("me@example.com", "secret-pass")


async def test_the_password_is_not_stored(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    token_body: dict[str, Any],
) -> None:
    aioclient_mock.post(TOKEN_URL, json=token_body)
    aioclient_mock.get(ACTIVE_URL, json={"Result": []})
    aioclient_mock.get(HISTORY_URL, json={"Result": []})
    aioclient_mock.get(PLATES_URL, json={"Result": []})
    aioclient_mock.get(PAYMENTS_URL, json={"Result": []})
    flow_id = await _start(hass)

    with patch(LOGIN, return_value="abc"):
        result = await hass.config_entries.flow.async_configure(flow_id, USER_INPUT)

    assert "secret-pass" not in str(result["data"])
    assert "password" not in result["data"]
    assert "username" not in result["data"]


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (QParkAuthError("no"), "invalid_auth"),
        (QParkConnectionError("down"), "cannot_connect"),
        (QParkApiError("odd"), "unknown"),
    ],
)
async def test_login_errors_are_shown_and_the_form_recovers(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    token_body: dict[str, Any],
    error: Exception,
    expected: str,
) -> None:
    flow_id = await _start(hass)

    with patch(LOGIN, side_effect=error):
        result = await hass.config_entries.flow.async_configure(flow_id, USER_INPUT)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected}

    aioclient_mock.post(TOKEN_URL, json=token_body)
    aioclient_mock.get(ACTIVE_URL, json={"Result": []})
    aioclient_mock.get(HISTORY_URL, json={"Result": []})
    aioclient_mock.get(PLATES_URL, json={"Result": []})
    aioclient_mock.get(PAYMENTS_URL, json={"Result": []})
    with patch(LOGIN, return_value="abc"):
        result = await hass.config_entries.flow.async_configure(flow_id, USER_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_token_rejected(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.post(TOKEN_URL, status=400, json={"error": "invalid_grant"})
    flow_id = await _start(hass)

    with patch(LOGIN, return_value="abc"):
        result = await hass.config_entries.flow.async_configure(flow_id, USER_INPUT)

    assert result["errors"] == {"base": "invalid_auth"}


async def test_wrong_api_key_is_reported(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    token_body: dict[str, Any],
) -> None:
    aioclient_mock.post(TOKEN_URL, json=token_body)
    aioclient_mock.get(ACTIVE_URL, status=401, json={"message": "Access denied"})
    flow_id = await _start(hass)

    with patch(LOGIN, return_value="abc"):
        result = await hass.config_entries.flow.async_configure(flow_id, USER_INPUT)

    assert result["errors"] == {"base": "invalid_auth"}


async def test_a_token_without_a_subject_is_an_error(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    token_body: dict[str, Any],
) -> None:
    token_body["id_token"] = "not.a-jwt.at-all"
    aioclient_mock.post(TOKEN_URL, json=token_body)
    aioclient_mock.get(ACTIVE_URL, json={"Result": []})
    flow_id = await _start(hass)

    with patch(LOGIN, return_value="abc"):
        result = await hass.config_entries.flow.async_configure(flow_id, USER_INPUT)

    assert result["errors"] == {"base": "unknown"}


async def test_account_can_only_be_added_once(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    token_body: dict[str, Any],
    entry: MockConfigEntry,
) -> None:
    entry.add_to_hass(hass)
    aioclient_mock.post(TOKEN_URL, json=token_body)
    aioclient_mock.get(ACTIVE_URL, json={"Result": []})
    aioclient_mock.get(HISTORY_URL, json={"Result": []})
    aioclient_mock.get(PLATES_URL, json={"Result": []})
    aioclient_mock.get(PAYMENTS_URL, json={"Result": []})
    flow_id = await _start(hass)

    with patch(LOGIN, return_value="abc"):
        result = await hass.config_entries.flow.async_configure(flow_id, USER_INPUT)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth_asks_for_the_login_again_and_updates_the_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    token_body: dict[str, Any],
    entry: MockConfigEntry,
) -> None:
    entry.add_to_hass(hass)
    token_body["refresh_token"] = "refresh-new"
    aioclient_mock.post(TOKEN_URL, json=token_body)
    aioclient_mock.get(ACTIVE_URL, json={"Result": []})
    aioclient_mock.get(HISTORY_URL, json={"Result": []})
    aioclient_mock.get(PLATES_URL, json={"Result": []})
    aioclient_mock.get(PAYMENTS_URL, json={"Result": []})

    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    assert hass.config_entries.flow.async_get(result["flow_id"])["context"]["source"] == SOURCE_REAUTH
    with patch(LOGIN, return_value="abc"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"username": "me@example.com", "password": "secret-pass"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_REFRESH_TOKEN] == "refresh-new"


async def test_reauth_shows_login_errors(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)

    with patch(LOGIN, side_effect=QParkAuthError("no")):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"username": "me@example.com", "password": "wrong"}
        )

    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "invalid_auth"}


async def test_the_setup_form_links_to_the_readme(hass: HomeAssistant) -> None:
    # Act
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})

    # Assert: the text of the form tells where to find the API key.
    assert result["step_id"] == "user"
    assert result["description_placeholders"] == {"readme_url": "https://github.com/calielc/qpark-ha#setup"}
