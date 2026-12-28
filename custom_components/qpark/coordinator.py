"""Data update coordinator for the Q-Park integration."""

import asyncio
from collections.abc import Callable, Collection
from datetime import datetime, timedelta
import logging
import random

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError, ServiceValidationError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import location as location_util

from .api import (
    ActiveSession,
    HistorySession,
    LicensePlate,
    NearbyZone,
    ParkingType,
    PaymentSetup,
    QParkAuthError,
    QParkClient,
    QParkError,
    SellingPoint,
    Zone,
    ZoneProvider,
)
from .const import (
    CONF_AUTO_REFRESH,
    CONF_DURATION,
    CONF_LICENSE_PLATE,
    CONF_PAYMENT_SETUP_ID,
    CONF_PLATE_COUNTRY_CODE,
    CONF_SCAN_INTERVAL,
    DEFAULT_COUNTRY_CODE,
    DEFAULT_DURATION,
    DEFAULT_SCAN_INTERVAL_MINUTES,
    DOMAIN,
    MIN_SCAN_INTERVAL,
    SCAN_JITTER_SECONDS,
)

_LOGGER = logging.getLogger(__name__)

SEARCH_RADIUS = 1000  # metres around the car and the person
SEARCH_LIMIT = 50  # zones asked per point
AUTO_SELECT_DISTANCE = 200  # a zone farther away is listed but not put in the zone code box
SEARCH_COUNT = 5  # zones kept in the Nearby zone select
START_SETTLE_SECONDS = 4  # Q-Park lists a new session a few seconds after the start call
START_SETTLE_TRIES = 4

type QParkConfigEntry = ConfigEntry[QParkCoordinator]


def _default_of[T](items: list[T], key: Callable[[T], str]) -> str | None:
    """Return the value of the default item, or of the only item."""
    default = next((item for item in items if getattr(item, "is_default", False)), None)
    if default is None and len(items) == 1:
        default = items[0]
    return key(default) if default is not None else None


class QParkCoordinator(DataUpdateCoordinator[list[ActiveSession]]):
    """Poll the running parking sessions of the account."""

    config_entry: QParkConfigEntry

    def __init__(self, hass: HomeAssistant, entry: QParkConfigEntry, client: QParkClient) -> None:
        """Set up the coordinator."""
        self._auto_refresh = entry.options.get(CONF_AUTO_REFRESH, True)
        self._base_interval = timedelta(minutes=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL_MINUTES))
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=self._base_interval if self._auto_refresh else None,
        )
        self.client = client
        self._addresses: dict[tuple[str, str], str | None] = {}
        self._zone_codes: dict[tuple[str, str], str] = {}  # (country, zone id) -> the code on the signs
        self.last_session: HistorySession | None = None
        self._history_for: frozenset[str] | None = None
        self.plates: list[LicensePlate] = []  # the plates and payment methods to choose from
        self.payment_setups: list[PaymentSetup] = []
        self._choices_loaded = False
        self.zone_code = ""  # typed into the zone code text box; the Start parking button parks there
        # Set by the Find nearest zone button: the full zone behind `zone_code`, so a new zone can be started.
        self.found_zone: NearbyZone | None = None
        # The closest zones the Find nearest zone button found, with the distance in metres and the point it is from.
        self.nearby_zones: list[tuple[NearbyZone, int, str]] = []
        self.all_nearby_zones: list[tuple[NearbyZone, int, str]] = []  # every zone found, for the attributes
        self.car_tracker = ""  # entity id of the car's device tracker; empty means the person who presses the button
        # Typed into the entities of the device; empty means: use the options, and then the last session.
        self.typed_plate = ""
        self.typed_payment = ""
        self.typed_duration: float | None = None

    async def async_resolve_zone(
        self,
        *,
        zone_uid: str | None,
        zone_code: str | None,
        country_code: str,
        provider: ZoneProvider,
        parking_type: ParkingType,
    ) -> Zone:
        """Return the zone to park in, from its internal id (772.C34) and/or its public code (5190).

        With only a code, the zone must be one the account parked in before; its details come from the history.
        """
        if zone_uid:
            selling_point = SellingPoint(public_id=zone_code) if zone_code else None
            return Zone(
                country_code=country_code.upper(),
                uid=zone_uid,
                provider=provider,
                parking_type=parking_type,
                selling_point=selling_point,
            )
        if not zone_code:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="zone_required")
        try:
            known = await self.client.async_find_known_zone(zone_code)
        except QParkError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="history_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        if known is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="zone_code_unknown",
                translation_placeholders={"code": zone_code},
            )
        return known

    async def async_start_session(
        self, *, zone: Zone, license_plate: str, plate_country_code: str, payment_setup_id: str, end: datetime | None
    ) -> None:
        """Start a session (with no end time: until the latest end the zone allows), report a failure and refresh."""
        try:
            await self.client.async_start_session(
                zone=zone,
                license_plate=license_plate.upper().replace("-", ""),
                plate_country_code=plate_country_code.upper(),
                payment_setup_id=payment_setup_id,
                end=end,
            )
        except QParkError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="start_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        # The backend does not list the new session at once, so read until it shows up.
        for _ in range(START_SETTLE_TRIES):
            await asyncio.sleep(START_SETTLE_SECONDS)
            await self.async_refresh()
            if self.data:
                break
        else:
            _LOGGER.warning("Q-Park does not list the new session yet; the next scheduled read will show it")

    async def async_stop_sessions(self, session_ids: Collection[str]) -> None:
        """Stop sessions, report a failure and refresh until Q-Park no longer lists them."""
        if not session_ids:
            return
        try:
            for session_id in session_ids:
                await self.client.async_stop_session(session_id)
        except QParkError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="stop_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        # Like a new session, a stopped one stays listed for a few seconds, so read until it is gone.
        for _ in range(START_SETTLE_TRIES):
            await asyncio.sleep(START_SETTLE_SECONDS)
            await self.async_refresh()
            if not any(session.id in session_ids for session in self.data or []):
                break
        else:
            _LOGGER.warning("Q-Park still lists the stopped session; the next scheduled read will update it")

    def start_defaults(self) -> tuple[str | None, str, str | None]:
        """Return the plate, its country and the payment method to park with.

        What is chosen in the entities wins, then what is saved in the options, then the last session's, then the
        default of the account.
        """
        options = self.config_entry.options
        last = self.last_session
        plate = (
            self.typed_plate
            or options.get(CONF_LICENSE_PLATE)
            or (last.license_plate if last else None)
            or _default_of(self.plates, lambda item: item.value)
        )
        payment = (
            self.typed_payment
            or options.get(CONF_PAYMENT_SETUP_ID)
            or (last.payment_setup_id if last else None)
            or _default_of(self.payment_setups, lambda item: item.id)
        )
        return plate, options.get(CONF_PLATE_COUNTRY_CODE, DEFAULT_COUNTRY_CODE), payment

    def start_duration(self) -> float:
        """Return the minutes to park for: the number entity, else the options, else the default."""
        if self.typed_duration is not None:
            return self.typed_duration
        return float(self.config_entry.options.get(CONF_DURATION, DEFAULT_DURATION))

    def select_zone(self, zone: NearbyZone) -> None:
        """Park in this zone: put its code in the zone code box and keep the zone for the Start parking button."""
        self.found_zone = zone
        self._remember_zone_code(zone.country_code, zone.uid, zone.code)
        self.zone_code = str(zone.code)
        self.async_update_listeners()

    def clear_zones(self) -> None:
        """Forget the zones of the last search and the zone code, so an old zone never looks like the current one."""
        self.found_zone = None
        self.zone_code = ""
        self.nearby_zones = []
        self.all_nearby_zones = []
        self.async_update_listeners()

    async def async_search_zones(self, origins: list[tuple[str, float, float]]) -> None:
        """Find the closest street zones around the named points, one per code, and select the closest."""
        found: dict[str, tuple[float, NearbyZone, str]] = {}
        for _name, latitude, longitude in origins:
            try:
                zones = await self.client.async_get_nearby_zones(
                    latitude, longitude, radius=SEARCH_RADIUS, limit=SEARCH_LIMIT
                )
            except QParkError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="find_zones_failed",
                    translation_placeholders={"error": str(err)},
                ) from err
            for zone in zones:
                if not zone.code or zone.latitude is None or zone.longitude is None:
                    continue  # garages have no code; only street zones can be started here
                distance, source = min(
                    (location_util.distance(lat, lon, zone.latitude, zone.longitude) or 0, name)
                    for name, lat, lon in origins
                )
                if zone.code not in found or distance < found[zone.code][0]:
                    found[zone.code] = (distance, zone, source)
        ranked = sorted(found.values(), key=lambda item: item[0])[:SEARCH_LIMIT]
        if not ranked:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_zone_nearby",
                translation_placeholders={"radius": str(SEARCH_RADIUS)},
            )
        self.all_nearby_zones = [(zone, round(distance), source) for distance, zone, source in ranked]
        self.nearby_zones = self.all_nearby_zones[:SEARCH_COUNT]
        closest, distance, _source = self.nearby_zones[0]
        if distance <= AUTO_SELECT_DISTANCE:
            self.select_zone(closest)
        else:
            self.async_update_listeners()  # the list changed; the person picks a zone from it

    async def async_refresh_now(self) -> None:
        """Read the running session and the last session right now, and fail loudly when that does not work."""
        self._history_for = None
        self._choices_loaded = False
        await self.async_refresh()
        if not self.last_update_success:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="refresh_failed")

    def address_of(self, session: ActiveSession | HistorySession) -> str | None:
        """Return the street address of the zone of a session, once it is known."""
        return self._addresses.get((session.zone_country_code or "", session.zone_uid or ""))

    def zone_code_of(self, session: ActiveSession | HistorySession) -> str | None:
        """Return the code of the zone of a session: its own, else one learned from the history or a zone search."""
        if session.zone_code:
            return session.zone_code
        return self._zone_codes.get(((session.zone_country_code or "").upper(), session.zone_uid or ""))

    def _remember_zone_code(self, country_code: str | None, uid: str | None, code: str | None) -> None:
        if country_code and uid and code:
            self._zone_codes[(country_code.upper(), uid)] = code

    async def _async_update_data(self) -> list[ActiveSession]:
        """Fetch the running sessions and the addresses of their zones."""
        if self._auto_refresh:
            # A new random offset for every read, so many installations do not all call Q-Park at the same moment.
            offset = timedelta(seconds=random.uniform(-SCAN_JITTER_SECONDS, SCAN_JITTER_SECONDS))
            self.update_interval = max(MIN_SCAN_INTERVAL, self._base_interval + offset)
        try:
            sessions = await self.client.async_get_active_sessions()
        except QParkAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except QParkError as err:
            raise UpdateFailed(f"Error talking to Q-Park: {err}") from err
        for session in sessions:
            await self._async_load_address(session)
        await self._async_load_last_session(frozenset(session.id for session in sessions))
        await self._async_load_choices()
        return sessions

    async def _async_load_choices(self) -> None:
        """Read the registered plates and the payment methods once, and again on Refresh now."""
        if self._choices_loaded:
            return
        try:
            plates = await self.client.async_get_license_plates()
            setups = await self.client.async_get_payment_setups()
        except QParkError as err:
            _LOGGER.debug("No plates or payment methods: %s", err)
            return
        self.plates, self.payment_setups = plates, setups
        self._choices_loaded = True

    async def _async_load_last_session(self, running: frozenset[str]) -> None:
        """Look up the last ended session when the first poll runs or a session starts or ends."""
        if running == self._history_for:
            return
        try:
            history = await self.client.async_get_session_history()
        except QParkError as err:
            _LOGGER.debug("No session history: %s", err)
            return
        self._history_for = running
        for item in history:
            self._remember_zone_code(item.zone_country_code, item.zone_uid, item.zone_code)
        ended = [(item.end, item) for item in history if item.end is not None]
        self.last_session = max(ended, key=lambda pair: pair[0])[1] if ended else None
        if self.last_session is not None:
            await self._async_load_address(self.last_session)

    async def _async_load_address(self, session: ActiveSession | HistorySession) -> None:
        """Look up the address of a zone once; a failed lookup must not break the session sensors."""
        if session.zone_address or not session.zone_country_code or not session.zone_uid:
            return  # the session names its own address, or the zone cannot be looked up
        key = (session.zone_country_code, session.zone_uid)
        if key in self._addresses:
            return
        try:
            self._addresses[key] = await self.client.async_get_zone_address(*key)
        except QParkError as err:
            _LOGGER.debug("No address for zone %s: %s", key, err)
