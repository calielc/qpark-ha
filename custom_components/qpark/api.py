"""Async client for the Q-Park mobile backend.

This module has no Home Assistant imports, so it can be used and tested on its
own. It talks to the same backend as the Q-Park mobile app: OpenID Connect
(authorization code with PKCE) for login, then REST calls with a bearer token
and the app's API Management subscription key.
"""

import base64
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import IntEnum
import hashlib
import json
import re
import secrets
import time
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlparse

import aiohttp

IDP_URL = "https://idp.q-park.com"
AUTHORIZE_URL = f"{IDP_URL}/connect/authorize"
TOKEN_URL = f"{IDP_URL}/connect/token"
API_URL = "https://cloudapi-prod.q-park.com"
CLIENT_ID = "com.qpark.mobilpark.android.code"
REDIRECT_URI = "android.mobilpark.qpark.com:/oauth2redirect"
SCOPE = "openid profile offline_access mobileapp-pass-scope"

API_KEY_HEADER = "Ocp-Apim-Subscription-Key"
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)
TOKEN_EXPIRY_MARGIN = 60  # seconds

ACCESS_DEVICE_ANPR = 1
# The zone search lives in the "Facilities" service, served under "locations" (confirmed against the live backend).
FACILITIES_SERVICE = "locations"


class ZoneProvider(IntEnum):
    """Who runs a zone; the values are the ones the backend serialises."""

    UNKNOWN = 0
    QPARK = 1
    NPR = 2
    BPR = 3


class ParkingType(IntEnum):
    """Whether a zone has a barrier; the values are the ones the backend serialises."""

    UNKNOWN = 0
    BARRIER = 1
    NON_BARRIER = 2


class QParkError(Exception):
    """Base error for the Q-Park client."""


class QParkAuthError(QParkError):
    """The login is invalid, expired or revoked."""


class QParkConnectionError(QParkError):
    """The backend could not be reached."""


class QParkApiError(QParkError):
    """The backend refused or failed a request."""

    def __init__(self, message: str, status: int | None = None) -> None:
        """Store the HTTP status next to the message."""
        super().__init__(message)
        self.status = status


@dataclass(frozen=True, slots=True, kw_only=True)
class Tokens:
    """An OAuth token set."""

    access_token: str
    refresh_token: str
    expires_at: float

    @property
    def expired(self) -> bool:
        """Return True if the access token is (almost) expired."""
        return time.time() >= self.expires_at - TOKEN_EXPIRY_MARGIN


@dataclass(frozen=True, slots=True, kw_only=True)
class PkceChallenge:
    """One PKCE login attempt."""

    verifier: str
    challenge: str
    state: str


@dataclass(frozen=True, slots=True, kw_only=True)
class SellingPoint:
    """The sign a street zone is sold under; its public id (5190) is the code printed on the signs."""

    id: str | None = None
    public_id: str | None = None
    name: str | None = None

    def as_payload(self) -> dict[str, Any]:
        """Return the JSON payload of the selling point."""
        return {"Id": self.id, "PublicId": self.public_id, "Name": self.name}

    @classmethod
    def from_api(cls, value: Any) -> SellingPoint | None:
        """Build a selling point from a backend object, or None when there is none."""
        item = _lower_keys(value)
        if not item:
            return None
        return cls(id=_text(item.get("id")), public_id=_text(item.get("publicid")), name=_text(item.get("name")))


@dataclass(frozen=True, slots=True, kw_only=True)
class Zone:
    """A parking zone as the mobile contract describes it."""

    country_code: str
    uid: str
    provider: ZoneProvider = ZoneProvider.QPARK
    parking_type: ParkingType = ParkingType.NON_BARRIER
    selling_point: SellingPoint | None = None

    def as_payload(self) -> dict[str, Any]:
        """Return the JSON payload of the zone."""
        return {
            "CountryCode": self.country_code,
            "UID": self.uid,
            "Provider": self.provider,
            "SellingPoint": self.selling_point.as_payload() if self.selling_point else None,
            "ParkingType": self.parking_type,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class ActiveSession:
    """A running parking session."""

    id: str
    start: datetime | None = None
    end: datetime | None = None
    allowed_until: datetime | None = None
    zone_country_code: str | None = None
    zone_uid: str | None = None
    zone_name: str | None = None
    zone_code: str | None = None
    zone_address: str | None = None
    zone_city: str | None = None
    license_plate: str | None = None
    price: float | None = None
    currency: str | None = None
    session_type: str | int | None = None
    parking_state: str | int | None = None
    payment_state: str | int | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> ActiveSession:
        """Build a session from a backend JSON object (keys are case blind)."""
        item = _lower_keys(data)
        zone = _lower_keys(item.get("zone"))
        device = _lower_keys(item.get("entryaccessdevice"))
        price = _lower_keys(item.get("estimatedprice"))
        amount = price.get("totalamount")
        selling_point = SellingPoint.from_api(zone.get("sellingpoint"))
        city, address = _split_point_name(selling_point.name if selling_point else None)
        return cls(
            id=str(item.get("id", "")),
            start=_parse_datetime(item.get("sessionstartutc")),
            end=_parse_datetime(item.get("predefinedenddateutc")) or _parse_datetime(item.get("sessionendutc")),
            allowed_until=_parse_datetime(item.get("parkingalloweduntilutc")),
            zone_country_code=_text(zone.get("countrycode")),
            zone_uid=_text(zone.get("uid")),
            zone_name=_text(zone.get("name") or zone.get("description")),
            zone_code=_text(zone.get("publicid")) or (selling_point.public_id if selling_point else None),
            zone_address=address,
            zone_city=city,
            license_plate=_text(device.get("value")),
            price=float(amount) if isinstance(amount, int | float) else None,
            currency=_text(price.get("currency")),
            session_type=item.get("type"),
            parking_state=item.get("parkingstate"),
            payment_state=item.get("paymentstate"),
            raw=dict(data),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class NearbyZone:
    """A parking zone found around a location."""

    country_code: str
    uid: str
    name: str | None = None
    address: str | None = None
    city: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    provider: ZoneProvider = ZoneProvider.QPARK
    selling_point: SellingPoint | None = None

    @property
    def code(self) -> str | None:
        """Return the public code of the zone, the one on the signs and in the app."""
        return self.selling_point.public_id if self.selling_point else None

    @classmethod
    def from_physical(cls, data: Mapping[str, Any], country_code: str | None = None) -> NearbyZone:
        """Build a zone from a Q-Park physical zone (keys are case blind)."""
        item = _lower_keys(data)
        address = _lower_keys(item.get("address"))
        latitude, longitude = _coordinates(address.get("location"))
        return cls(
            country_code=(_text(address.get("country")) or country_code or "").upper(),
            uid=str(item.get("physicalzoneuid", "")),
            name=_text(item.get("commercialname")),
            address=_text(address.get("address")),
            city=_text(address.get("city")),
            latitude=latitude,
            longitude=longitude,
        )

    @classmethod
    def from_external(cls, data: Mapping[str, Any]) -> NearbyZone:
        """Build a zone from a street parking zone of another operator, from its first selling point."""
        return cls.from_external_points(data)[0]

    @classmethod
    def from_external_points(cls, data: Mapping[str, Any]) -> list[NearbyZone]:
        """Build one entry per selling point of a street zone (each has its own code and position).

        A zone without selling points gives one entry without a code. The name of a selling point reads
        "City - Street 12"; that gives the city and the street address.
        """
        item = _lower_keys(data)
        points: list[dict[str, Any] | None] = [
            point for point in item.get("sellingpoints") or [] if isinstance(point, dict)
        ] or [None]
        provider = _provider(item.get("zoneprovider"))
        country = str(item.get("countrycode", "")).upper()
        # Sessions use the "<parent>.<code>" id (772.C34), not the bare external code (C34).
        uid = str(item.get("id") or item.get("externalid", ""))
        name = _text(item.get("name"))
        found: list[NearbyZone] = []
        for point in points:
            selling_point = SellingPoint.from_api(point)
            latitude, longitude = _coordinates(_lower_keys(point).get("location"))
            city, address = _split_point_name(selling_point.name if selling_point else None)
            found.append(
                cls(
                    country_code=country,
                    uid=uid,
                    name=name,
                    address=address,
                    city=city,
                    latitude=latitude,
                    longitude=longitude,
                    provider=provider,
                    selling_point=selling_point,
                )
            )
        return found


def _split_point_name(name: str | None) -> tuple[str | None, str | None]:
    """Split a selling point name such as "Utrecht - Keizerstraat 33BIS" into the city and the address.

    A name without a dash is only the city."""
    if not name:
        return None, None
    if " - " not in name:
        return _text(name), None  # older sessions name only the city
    city, address = name.split(" - ", 1)
    return _text(city), _text(address)


@dataclass(frozen=True, slots=True, kw_only=True)
class HistorySession:
    """A parking session that has ended."""

    id: str
    start: datetime | None = None
    end: datetime | None = None
    zone_country_code: str | None = None
    zone_uid: str | None = None
    zone_name: str | None = None
    zone_provider: ZoneProvider = ZoneProvider.UNKNOWN
    zone_code: str | None = None
    zone_address: str | None = None
    zone_city: str | None = None
    zone: Zone | None = None
    license_plate: str | None = None
    price: float | None = None
    currency: str | None = None
    payment_state: str | None = None
    stop_reason: str | None = None
    payment_setup_id: str | None = None

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> HistorySession:
        """Build a session from a backend JSON object (keys are case blind)."""
        item = _lower_keys(data)
        zone = _lower_keys(item.get("zone"))
        price = _lower_keys(item.get("totalprice"))
        amount = price.get("totalamount")
        country = (_text(zone.get("countrycode")) or "").upper() or None
        uid = _text(zone.get("uid"))
        provider = _provider(zone.get("provider"))
        selling_point = SellingPoint.from_api(zone.get("sellingpoint"))
        city, address = _split_point_name(selling_point.name if selling_point else None)
        return cls(
            id=str(item.get("id", "")),
            start=_parse_datetime(item.get("sessionstartutc")),
            end=_parse_datetime(item.get("sessionendutc")),
            zone_country_code=country,
            zone_uid=uid,
            zone_name=_text(zone.get("name")),
            zone_provider=provider,
            zone_code=_text(zone.get("publicid")) or (selling_point.public_id if selling_point else None),
            zone_address=address,
            zone_city=city,
            zone=(
                Zone(
                    country_code=country,
                    uid=uid,
                    provider=provider,
                    parking_type=_parking_type(zone.get("parkingtype")),
                    selling_point=selling_point,
                )
                if country and uid
                else None
            ),
            license_plate=_text(_lower_keys(item.get("entryaccessdevice")).get("value")),
            price=float(amount) if isinstance(amount, int | float) else None,
            currency=_text(price.get("currency")),
            payment_state=_text(item.get("paymentstate")),
            stop_reason=_text(item.get("stopreason")),
            payment_setup_id=_text(_lower_keys(item.get("paymentsetup")).get("id")),
        )


def _provider(value: Any) -> ZoneProvider:
    """Return the provider from a backend value, which is a name ("NPR") or a number."""
    if isinstance(value, str) and value.upper() in ZoneProvider.__members__:
        return ZoneProvider[value.upper()]
    if isinstance(value, int) and value in set(ZoneProvider):
        return ZoneProvider(value)
    return ZoneProvider.UNKNOWN


def _start_payload(
    zone: Zone, access_device: dict[str, Any], payment_setup_id: str, end: datetime, *, user_specified: bool
) -> dict[str, Any]:
    """Return the body of a start or validate call; both take the same fields."""
    return {
        "PaymentSetupId": payment_setup_id,
        "Zone": zone.as_payload(),
        "AccessDevice": access_device,
        "EndDateTimeUTC": end.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "EntryRightId": None,
        "ParkingProfileType": None,
        "TariffTypeId": None,
        "UserSpecifiedEndTime": user_specified,
    }


def _plate_key(value: str) -> str:
    """Return a plate without dashes or spaces and in upper case, for comparing."""
    return "".join(char for char in value.upper() if char.isalnum())


def _parking_type(value: Any) -> ParkingType:
    """Return the parking type from a backend name such as "NonBarrier"."""
    wanted = str(value).replace("_", "").upper()
    return next((item for item in ParkingType if item.name.replace("_", "") == wanted), ParkingType.UNKNOWN)


def _coordinates(value: Any) -> tuple[float | None, float | None]:
    """Return (latitude, longitude) from a backend point, which may use either spelling."""
    point = _lower_keys(value)
    latitude = point.get("latitude", point.get("y"))
    longitude = point.get("longitude", point.get("x"))
    if isinstance(latitude, int | float) and isinstance(longitude, int | float):
        return float(latitude), float(longitude)
    return None, None


def _lower_keys(value: Any) -> dict[str, Any]:
    """Return a dict with lower case keys, or an empty dict."""
    if not isinstance(value, Mapping):
        return {}
    return {str(key).lower(): item for key, item in value.items()}


def _text(value: Any) -> str | None:
    """Return a non-empty string or None."""
    if value is None or value == "":
        return None
    return str(value)


def _parse_datetime(value: Any) -> datetime | None:
    """Parse a backend timestamp; naive values are UTC."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def _format_wire_datetime(value: datetime) -> str:
    """Format a UTC datetime like the app does (invariant culture)."""
    return value.astimezone(UTC).strftime("%m/%d/%Y %H:%M:%S")


def generate_pkce() -> PkceChallenge:
    """Create the verifier, challenge and state for one login attempt."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return PkceChallenge(verifier=verifier, challenge=challenge, state=secrets.token_urlsafe(16))


def build_authorize_url(pkce: PkceChallenge) -> str:
    """Return the login URL the user opens in a browser."""
    query = urlencode(
        {
            "response_type": "code",
            "client_id": CLIENT_ID,
            "redirect_uri": REDIRECT_URI,
            "scope": SCOPE,
            "code_challenge": pkce.challenge,
            "code_challenge_method": "S256",
            "state": pkce.state,
            "prompt": "login",
        },
        quote_via=quote,
    )
    return f"{AUTHORIZE_URL}?{query}"


def parse_redirect(value: str, expected_state: str | None = None) -> str:
    """Return the authorization code from a pasted redirect URL or bare code."""
    value = value.strip()
    if "code=" not in value and "://" not in value and ":/" not in value:
        if not value:
            raise QParkAuthError("No authorization code given")
        return value
    params = parse_qs(urlparse(value).query)
    if not params.get("code"):
        raise QParkAuthError("The URL has no authorization code")
    if expected_state and params.get("state", [expected_state])[0] != expected_state:
        raise QParkAuthError("The login state does not match")
    return params["code"][0]


def jwt_claims(token: str) -> dict[str, Any]:
    """Return the (unverified) claims of a JWT, or an empty dict."""
    try:
        payload = token.split(".")[1]
        padded = payload + "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded))
    except IndexError, ValueError:
        return {}
    return claims if isinstance(claims, dict) else {}


async def _token_request(session: aiohttp.ClientSession, form: Mapping[str, str]) -> dict[str, Any]:
    """Call the token endpoint and return its JSON body."""
    try:
        async with session.post(TOKEN_URL, data={**form, "client_id": CLIENT_ID}, timeout=REQUEST_TIMEOUT) as response:
            body = await response.json(content_type=None)
            if response.status in (400, 401):
                raise QParkAuthError(str(body.get("error", "invalid_grant")))
            if response.status >= 400:
                raise QParkApiError(f"Token endpoint returned {response.status}")
    except (TimeoutError, aiohttp.ClientError) as err:
        raise QParkConnectionError(str(err)) from err
    if not isinstance(body, dict) or "access_token" not in body:
        raise QParkApiError("Token endpoint returned an unexpected body")
    return body


def _tokens_from_body(body: Mapping[str, Any], fallback_refresh: str = "") -> Tokens:
    """Convert a token endpoint body into a token set."""
    return Tokens(
        access_token=str(body["access_token"]),
        refresh_token=str(body.get("refresh_token") or fallback_refresh),
        expires_at=time.time() + float(body.get("expires_in", 3600)),
    )


async def async_exchange_code(
    session: aiohttp.ClientSession, code: str, verifier: str
) -> tuple[Tokens, dict[str, Any]]:
    """Trade an authorization code for tokens; also return the id token claims."""
    body = await _token_request(
        session,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "code_verifier": verifier,
        },
    )
    tokens = _tokens_from_body(body)
    if not tokens.refresh_token:
        raise QParkAuthError("The login returned no refresh token")
    return tokens, jwt_claims(str(body.get("id_token", tokens.access_token)))


_FORM_TOKEN = re.compile(
    r'name="__RequestVerificationToken"[^>]*value="([^"]+)"|value="([^"]+)"[^>]*name="__RequestVerificationToken"'
)
MAX_LOGIN_REDIRECTS = 8
OPEN_END_FALLBACK = timedelta(hours=24)


async def async_login_with_password(
    session: aiohttp.ClientSession, username: str, password: str, pkce: PkceChallenge
) -> str:
    """Log in on the Q-Park identity server like the app's login page does; return the authorization code.

    The session must keep cookies (the login page sets an anti-forgery cookie) and is only used for this login.
    The password is sent to the identity server and is not kept.
    """
    try:
        async with session.get(build_authorize_url(pkce), timeout=REQUEST_TIMEOUT) as response:
            page = await response.text()
            return_url = parse_qs(urlparse(str(response.url)).query).get("ReturnUrl", [""])[0]
        match = _FORM_TOKEN.search(page)
        if not match or not return_url:
            raise QParkApiError("The Q-Park login page has an unexpected layout")
        method, url = "POST", f"{IDP_URL}/Account/Login"
        data: dict[str, str] | None = {
            "ReturnUrl": return_url,
            "Username": username,
            "Password": password,
            "__RequestVerificationToken": match.group(1) or match.group(2),
            "button": "login",
        }
        for _ in range(MAX_LOGIN_REDIRECTS):
            async with session.request(
                method, url, data=data, allow_redirects=False, timeout=REQUEST_TIMEOUT
            ) as response:
                location = response.headers.get("Location")
            if not location:
                raise QParkAuthError("The e-mail address or password was not accepted")
            if location.startswith(REDIRECT_URI.split(":", 1)[0]):
                if "error=" in location:
                    raise QParkAuthError("The login was refused")
                return parse_redirect(location, pkce.state)
            method, url, data = "GET", urljoin(url, location), None
    except (TimeoutError, aiohttp.ClientError) as err:
        raise QParkConnectionError(str(err)) from err
    raise QParkApiError("The Q-Park login did not finish")


TokenCallback = Callable[[Tokens], Awaitable[None] | None]


@dataclass(frozen=True, slots=True, kw_only=True)
class LicensePlate:
    """A plate registered in the account."""

    value: str
    country_code: str | None
    name: str | None
    type: int
    is_default: bool

    @classmethod
    def from_api(cls, data: Any) -> LicensePlate:
        """Build a plate from a backend item; the backend's casing differs between calls."""
        item = _lower_keys(data)
        return cls(
            value=str(item.get("value") or ""),
            country_code=_text(item.get("countrycode")),
            name=_text(item.get("name")),
            type=int(item["type"]) if isinstance(item.get("type"), int) else ACCESS_DEVICE_ANPR,
            is_default=bool(item.get("isdefault")),
        )

    @property
    def label(self) -> str:
        """Return the text to show for the plate."""
        return f"{self.value} ({self.name})" if self.name and self.name != self.value else self.value


@dataclass(frozen=True, slots=True, kw_only=True)
class PaymentSetup:
    """A payment method saved in the account. The full value (an IBAN or card number) is never kept."""

    id: str
    kind: str
    last_digits: str
    active: bool
    is_default: bool

    @classmethod
    def from_api(cls, data: Any) -> PaymentSetup:
        """Build a payment method from a backend item."""
        item = _lower_keys(data)
        method = _lower_keys(item.get("paymentmethod"))
        value = str(item.get("value") or "")
        return cls(
            id=str(item.get("id") or ""),
            kind=_text(method.get("type")) or "Payment method",
            last_digits=value[-4:],
            active=str(item.get("status", "Active")).lower() == "active",
            is_default=bool(item.get("isdefault")),
        )

    @property
    def label(self) -> str:
        """Return the text to show: the kind and the last characters, never the whole value."""
        text = f"{self.kind} ···{self.last_digits}" if self.last_digits else self.kind
        return f"{text} (default)" if self.is_default else text


class QParkClient:
    """Client for the sessions part of the Q-Park mobile backend."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        api_key: str,
        tokens: Tokens,
        *,
        language: str = "en",
        on_tokens: TokenCallback | None = None,
    ) -> None:
        """Create a client; `on_tokens` is called whenever tokens are renewed."""
        self._session = session
        self._api_key = api_key
        self._tokens = tokens
        self._language = language
        self._on_tokens = on_tokens

    @property
    def tokens(self) -> Tokens:
        """Return the current tokens."""
        return self._tokens

    async def _async_access_token(self) -> str:
        """Return a valid access token, refreshing it when needed."""
        if self._tokens.expired:
            body = await _token_request(
                self._session,
                {
                    "grant_type": "refresh_token",
                    "refresh_token": self._tokens.refresh_token,
                },
            )
            self._tokens = _tokens_from_body(body, self._tokens.refresh_token)
            if self._on_tokens is not None:
                result = self._on_tokens(self._tokens)
                if result is not None:
                    await result
        return self._tokens.access_token

    async def _request(
        self,
        method: str,
        service: str,
        path: str,
        *,
        json_body: Any = None,
    ) -> Any:
        """Send one request and return the unwrapped result."""
        token = await self._async_access_token()
        headers = {
            "Authorization": f"Bearer {token}",
            API_KEY_HEADER: self._api_key,
            "Accept": "application/json",
        }
        url = f"{API_URL}/{service}/{path}"
        try:
            async with self._session.request(
                method,
                url,
                headers=headers,
                json=json_body,
                timeout=REQUEST_TIMEOUT,
            ) as response:
                text = await response.text()
                status = response.status
        except (TimeoutError, aiohttp.ClientError) as err:
            raise QParkConnectionError(str(err)) from err
        return _unwrap(status, text)

    async def async_get_active_sessions(self) -> list[ActiveSession]:
        """Return the running sessions of the account."""
        result = await self._request(
            "GET",
            "sessionhistory",
            f"v1/sessions/active?language={quote(self._language)}",
        )
        if not isinstance(result, list):
            return []
        return [ActiveSession.from_api(item) for item in result if isinstance(item, dict)]

    async def async_get_session_history(self) -> list[HistorySession]:
        """Return the ended sessions of the account, newest first."""
        result = await self._request("GET", "sessionhistory", f"v1/sessions/ended?language={quote(self._language)}")
        if not isinstance(result, list):
            return []
        return [HistorySession.from_api(item) for item in result if isinstance(item, dict)]

    async def async_find_known_zone(self, code: str) -> Zone | None:
        """Return the zone with this public code (5190) or id (772.C34) from the parking history, if any."""
        for item in await self.async_get_session_history():
            if item.zone and code in (item.zone_code, item.zone_uid):
                return item.zone
        return None

    async def async_get_nearby_zones(
        self, latitude: float, longitude: float, *, radius: int = 300, limit: int = 10
    ) -> list[NearbyZone]:
        """Return the Q-Park and street parking zones within `radius` metres."""
        query = f"latitude={latitude}&longitude={longitude}&radiusInMeter={radius}&limit={limit}"
        own = await self._request(
            "GET", FACILITIES_SERVICE, f"v1/facilities/qpark/inradius?{query}&language={quote(self._language)}"
        )
        external = await self._request("GET", FACILITIES_SERVICE, f"v1/facilities/external/inradius?{query}")
        zones = (
            [NearbyZone.from_physical(item) for item in own if isinstance(item, dict)] if isinstance(own, list) else []
        )
        if isinstance(external, list):
            zones += [
                zone for item in external if isinstance(item, dict) for zone in NearbyZone.from_external_points(item)
            ]
        return zones

    async def async_get_zone_address(self, country_code: str, uid: str) -> str | None:
        """Return the street address of a Q-Park zone, or None when it has none."""
        result = await self._request(
            "GET",
            FACILITIES_SERVICE,
            f"v1/facilities/qpark?zoneUID={quote(uid)}&zoneCountryCode={quote(country_code)}"
            f"&language={quote(self._language)}",
        )
        zone = NearbyZone.from_physical(result if isinstance(result, dict) else {}, country_code)
        parts = [part for part in (zone.address, zone.city) if part]
        return ", ".join(parts) or None

    async def async_start_session(
        self,
        *,
        zone: Zone,
        license_plate: str,
        plate_country_code: str,
        payment_setup_id: str,
        end: datetime | None,
    ) -> ActiveSession:
        """Start a street parking session that ends at `end`, or when `end` is None at the latest end allowed."""
        access_device = await self._async_access_device(license_plate, plate_country_code)
        user_specified = end is not None
        if end is None:
            end = await self._async_latest_end(zone, access_device, payment_setup_id)
        payload = _start_payload(zone, access_device, payment_setup_id, end, user_specified=user_specified)
        result = await self._request("POST", "mstpsessiontracking", "v1/mobile/sessions/start", json_body=payload)
        return ActiveSession.from_api(result if isinstance(result, dict) else {})

    async def _async_latest_end(self, zone: Zone, access_device: dict[str, Any], payment_setup_id: str) -> datetime:
        """Return how late the zone allows parking, the way the app does it; no end time has no meaning for Q-Park.

        The app asks the backend to validate the session and uses `ParkingAllowedUntil`. The backend leaves that
        empty (year 1) at times when it has no limit to give, for example at night, and then the end is 24 hours away.
        """
        now = datetime.now(UTC)
        fallback = now + OPEN_END_FALLBACK
        payload = _start_payload(zone, access_device, payment_setup_id, fallback, user_specified=False)
        try:
            result = await self._request(
                "POST", "mstpsessiontracking", "v1/mobile/sessions/validate", json_body=payload
            )
        except QParkApiError:
            return fallback
        allowed = _parse_datetime(_lower_keys(result).get("parkingalloweduntil"))
        return allowed if allowed is not None and allowed > now else fallback

    async def _async_access_device(self, license_plate: str, country_code: str) -> dict[str, Any]:
        """Return the plate as the backend wants it: a copy of the plate registered in the account.

        The backend rejects a start whose plate differs from a registered one (the country code is lower case
        there and the registered plate carries a name), so an exact copy is sent when the plate is registered.
        """
        wanted = _plate_key(license_plate)
        for plate in await self.async_get_license_plates():
            if _plate_key(plate.value) == wanted:
                return {
                    "Type": plate.type,
                    "Value": plate.value,
                    "CountryCode": plate.country_code or country_code,
                    "Name": plate.name,
                }
        return {"Type": ACCESS_DEVICE_ANPR, "Value": license_plate, "CountryCode": country_code, "Name": None}

    async def async_get_license_plates(self) -> list[LicensePlate]:
        """Return the plates registered in the account."""
        result = await self._request("GET", "access", "v1/LicensePlates")
        plates = (LicensePlate.from_api(item) for item in result) if isinstance(result, list) else ()
        return [plate for plate in plates if plate.value]

    async def async_get_payment_setups(self) -> list[PaymentSetup]:
        """Return the payment methods saved in the account (only active ones can pay)."""
        result = await self._request("GET", "payments", "v1/payments/paymentsetups")
        setups = (PaymentSetup.from_api(item) for item in result) if isinstance(result, list) else ()
        return [setup for setup in setups if setup.id and setup.active]

    async def async_stop_session(self, session_id: str) -> None:
        """Stop a running session."""
        await self._request(
            "POST",
            "mstpsessiontracking",
            f"v1/mobile/sessions/{quote(session_id)}/stop",
            json_body=session_id,
        )

    async def async_set_end_time(self, session_id: str, end: datetime) -> None:
        """Change the planned end of a running session."""
        stamp = quote(_format_wire_datetime(end), safe="")
        await self._request(
            "POST",
            "mstpsessiontracking",
            f"v1/mobile/sessions/{quote(session_id)}/setendtime?sessionEndDateTimeUtc={stamp}",
        )


def _unwrap(status: int, text: str) -> Any:
    """Return the result of a backend response or raise the matching error."""
    try:
        body = json.loads(text) if text.strip() else None
    except ValueError:
        body = None
    if status in (401, 403):
        raise QParkAuthError(f"Access refused ({status})")
    envelope = _lower_keys(body)
    error = envelope.get("error")
    if status >= 400 or error:
        message = json.dumps(error) if error else (text[:200] or f"HTTP {status}")
        raise QParkApiError(message, status)
    if "result" in envelope:
        return envelope["result"]
    return body
