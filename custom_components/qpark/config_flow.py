"""Config flow for the Q-Park integration."""

from collections.abc import Mapping
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession, async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
import probatio

from .api import (
    QParkAuthError,
    QParkClient,
    QParkConnectionError,
    QParkError,
    async_exchange_code,
    async_login_with_password,
    generate_pkce,
)
from .const import (
    CONF_ACCESS_TOKEN,
    CONF_API_KEY,
    CONF_AUTO_REFRESH,
    CONF_DURATION,
    CONF_EXPIRES_AT,
    CONF_LICENSE_PLATE,
    CONF_PARKING_TYPE,
    CONF_PAYMENT_SETUP_ID,
    CONF_PLATE_COUNTRY_CODE,
    CONF_REFRESH_TOKEN,
    CONF_SCAN_INTERVAL,
    CONF_ZONE_CODE,
    CONF_ZONE_COUNTRY_CODE,
    CONF_ZONE_PROVIDER,
    CONF_ZONE_UID,
    DEFAULT_COUNTRY_CODE,
    DEFAULT_DURATION,
    DEFAULT_SCAN_INTERVAL_MINUTES,
    DOMAIN,
    README_URL,
)
from .services import PARKING_TYPES, PROVIDERS

_LOGGER = logging.getLogger(__name__)

CONF_USERNAME = "username"
CONF_PASSWORD = "password"


class QParkOptionsFlow(OptionsFlowWithReload):
    """Save what the "Start parking" button parks with."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the zone, plate, payment method and duration."""
        if user_input is not None:
            # An empty duration means no end time, the same as 0.
            return self.async_create_entry(data={**user_input, CONF_DURATION: user_input.get(CONF_DURATION) or 0})
        text = TextSelector(TextSelectorConfig())
        schema = probatio.Schema(
            {
                probatio.Optional(CONF_ZONE_CODE): text,
                probatio.Optional(CONF_ZONE_UID): text,
                probatio.Optional(CONF_ZONE_COUNTRY_CODE, default=DEFAULT_COUNTRY_CODE): text,
                probatio.Optional(CONF_ZONE_PROVIDER, default="qpark"): SelectSelector(
                    SelectSelectorConfig(options=PROVIDERS, translation_key="zone_provider")
                ),
                probatio.Optional(CONF_PARKING_TYPE, default="non_barrier"): SelectSelector(
                    SelectSelectorConfig(options=PARKING_TYPES, translation_key="parking_type")
                ),
                probatio.Optional(CONF_LICENSE_PLATE): text,
                probatio.Optional(CONF_PLATE_COUNTRY_CODE, default=DEFAULT_COUNTRY_CODE): text,
                probatio.Optional(CONF_PAYMENT_SETUP_ID): text,
                probatio.Optional(CONF_AUTO_REFRESH, default=True): BooleanSelector(),
                probatio.Optional(CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL_MINUTES): NumberSelector(
                    NumberSelectorConfig(min=1, max=60, unit_of_measurement="min", mode=NumberSelectorMode.BOX)
                ),
                probatio.Optional(CONF_DURATION): NumberSelector(
                    NumberSelectorConfig(min=0, max=1440, unit_of_measurement="min", mode=NumberSelectorMode.BOX)
                ),
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                schema, {CONF_DURATION: DEFAULT_DURATION, **self.config_entry.options}
            ),
        )


class QParkConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the login of a Q-Park account.

    The e-mail address and password are sent to the Q-Park login once, to get tokens. Only the tokens are stored.
    """

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> QParkOptionsFlow:
        """Return the options flow."""
        return QParkOptionsFlow()

    def __init__(self) -> None:
        """Initialise the flow."""
        self._api_key: str = ""

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the app's API key and the Q-Park login."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._api_key = user_input[CONF_API_KEY].strip()
            result = await self._async_login(user_input[CONF_USERNAME].strip(), user_input[CONF_PASSWORD], errors)
            if result is not None:
                return result
        schema = probatio.Schema(
            {
                probatio.Required(CONF_API_KEY): TextSelector(TextSelectorConfig()),
                probatio.Required(CONF_USERNAME): TextSelector(TextSelectorConfig(type=TextSelectorType.EMAIL)),
                probatio.Required(CONF_PASSWORD): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                schema, {CONF_API_KEY: self._api_key, CONF_USERNAME: (user_input or {}).get(CONF_USERNAME)}
            ),
            errors=errors,
            description_placeholders={"readme_url": README_URL},
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Start a new login for an existing entry."""
        self._api_key = entry_data[CONF_API_KEY]
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the Q-Park login again."""
        errors: dict[str, str] = {}
        if user_input is not None:
            result = await self._async_login(user_input[CONF_USERNAME].strip(), user_input[CONF_PASSWORD], errors)
            if result is not None:
                return result
        schema = probatio.Schema(
            {
                probatio.Required(CONF_USERNAME): TextSelector(TextSelectorConfig(type=TextSelectorType.EMAIL)),
                probatio.Required(CONF_PASSWORD): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
            }
        )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=self.add_suggested_values_to_schema(
                schema, {CONF_USERNAME: (user_input or {}).get(CONF_USERNAME) or self._reauth_title()}
            ),
            errors=errors,
        )

    def _reauth_title(self) -> str | None:
        """Return the e-mail address of the entry that needs a new login, to suggest it."""
        return self._get_reauth_entry().title if self.source == "reauth" else None

    async def _async_login(self, username: str, password: str, errors: dict[str, str]) -> ConfigFlowResult | None:
        """Log in; return the finished flow result, or None with an error set when the form must show again."""
        pkce = generate_pkce()
        try:
            # A session of its own: the login needs cookies, and they must not leak into the shared session.
            async with async_create_clientsession(self.hass) as login_session:
                code = await async_login_with_password(login_session, username, password, pkce)
            session = async_get_clientsession(self.hass)
            tokens, claims = await async_exchange_code(session, code, pkce.verifier)
            # Proves that the API key works with this login.
            await QParkClient(session, self._api_key, tokens).async_get_active_sessions()
        except QParkAuthError:
            errors["base"] = "invalid_auth"
        except QParkConnectionError:
            errors["base"] = "cannot_connect"
        except QParkError:
            _LOGGER.exception("Unexpected Q-Park error during login")
            errors["base"] = "unknown"
        else:
            subject = claims.get("sub")
            if not subject:
                errors["base"] = "unknown"
                return None
            await self.async_set_unique_id(str(subject))
            data = {
                CONF_API_KEY: self._api_key,
                CONF_ACCESS_TOKEN: tokens.access_token,
                CONF_REFRESH_TOKEN: tokens.refresh_token,
                CONF_EXPIRES_AT: tokens.expires_at,
            }
            if self.source == "reauth":
                self._abort_if_unique_id_mismatch()
                return self.async_update_reload_and_abort(self._get_reauth_entry(), data_updates=data)
            self._abort_if_unique_id_configured()
            title = claims.get("email") or claims.get("name") or username or "Q-Park"
            return self.async_create_entry(title=str(title), data=data)
        return None
