"""Shared fixtures for the Q-Park tests."""

import base64
import json
import time
from types import SimpleNamespace
from typing import Any

import habluetooth.util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.qpark.api import API_URL
from custom_components.qpark.const import (
    CONF_ACCESS_TOKEN,
    CONF_API_KEY,
    CONF_EXPIRES_AT,
    CONF_REFRESH_TOKEN,
    DOMAIN,
)

# habluetooth 10 removed recover_adapter, but the test plugin still patches it, and patch() needs the name to exist.
# Remove this when pytest-homeassistant-custom-component no longer patches it.
if not hasattr(habluetooth.util, "recover_adapter"):
    habluetooth.util.recover_adapter = None

API_KEY = "test-api-key"
SESSION_ID = "11111111-2222-3333-4444-555555555555"
ACTIVE_URL = f"{API_URL}/sessionhistory/v1/sessions/active?language=en"
START_URL = f"{API_URL}/mstpsessiontracking/v1/mobile/sessions/start"
PLATES_URL = f"{API_URL}/access/v1/LicensePlates"
PAYMENTS_URL = f"{API_URL}/payments/v1/payments/paymentsetups"
VALIDATE_URL = f"{API_URL}/mstpsessiontracking/v1/mobile/sessions/validate"
HISTORY_URL = f"{API_URL}/sessionhistory/v1/sessions/ended?language=en"
ZONE_URL = f"{API_URL}/locations/v1/facilities/qpark?zoneUID=7011&zoneCountryCode=NL&language=en"
STOP_URL = f"{API_URL}/mstpsessiontracking/v1/mobile/sessions/{SESSION_ID}/stop"

ACTIVE_SESSION: dict[str, Any] = {
    "Id": SESSION_ID,
    "SessionStartUTC": "2099-12-15T10:00:00",
    "PredefinedEndDateUTC": "2099-12-15T12:00:00Z",
    "Zone": {"CountryCode": "NL", "UID": "7011", "Name": "Centrum"},
    "EntryAccessDevice": {"Type": 1, "Value": "AB123C"},
    "EstimatedPrice": {"TotalAmount": 4.5, "Currency": "EUR"},
    "ParkingState": 1,
    "PaymentState": 0,
    "Type": 2,
}


@pytest.fixture(autouse=True)
def _enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant load the integration under test."""


@pytest.fixture(autouse=True)
def jitter(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Replace the random read offset with a fixed one (0 seconds); tests change seconds."""
    state = SimpleNamespace(seconds=0.0)
    monkeypatch.setattr(
        "custom_components.qpark.coordinator.random", SimpleNamespace(uniform=lambda _low, _high: state.seconds)
    )
    return state


def make_jwt(claims: dict[str, Any]) -> str:
    """Return an unsigned JWT with the given claims."""

    def part(data: dict[str, Any]) -> str:
        raw = json.dumps(data).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    return f"{part({'alg': 'none'})}.{part(claims)}.sig"


@pytest.fixture
def token_body() -> dict[str, Any]:
    """Return a token endpoint response."""
    return {
        "access_token": "access-1",
        "refresh_token": "refresh-1",
        "expires_in": 3600,
        "id_token": make_jwt({"sub": "user-1", "email": "me@example.com"}),
    }


@pytest.fixture
def entry() -> MockConfigEntry:
    """Return a configured entry with valid tokens."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id="user-1",
        title="me@example.com",
        data={
            CONF_API_KEY: API_KEY,
            CONF_ACCESS_TOKEN: "access-1",
            CONF_REFRESH_TOKEN: "refresh-1",
            CONF_EXPIRES_AT: time.time() + 3600,
        },
    )


@pytest.fixture(autouse=True)
def no_settle_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not wait for the backend to list a new session in tests."""
    monkeypatch.setattr("custom_components.qpark.coordinator.START_SETTLE_SECONDS", 0)
