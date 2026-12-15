"""Diagnostics for the Q-Park integration."""

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import (
    CONF_ACCESS_TOKEN,
    CONF_API_KEY,
    CONF_EXPIRES_AT,
    CONF_REFRESH_TOKEN,
)
from .coordinator import QParkConfigEntry

TO_REDACT = {CONF_API_KEY, CONF_ACCESS_TOKEN, CONF_REFRESH_TOKEN, CONF_EXPIRES_AT}
SESSION_REDACT = {"license_plate", "id", "zone_uid"}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: QParkConfigEntry) -> dict[str, Any]:
    """Return diagnostics with credentials and plates redacted."""
    sessions = [
        async_redact_data(
            {
                "id": item.id,
                "zone_uid": item.zone_uid,
                "license_plate": item.license_plate,
                "parking_state": item.parking_state,
                "payment_state": item.payment_state,
                "start": item.start,
                "end": item.end,
            },
            SESSION_REDACT,
        )
        for item in entry.runtime_data.data
    ]
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "active_sessions": sessions,
    }
