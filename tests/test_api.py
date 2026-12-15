"""Tests of the Q-Park API client, against a fake backend on a local port."""

import base64
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
import hashlib
import json
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import aiohttp
from aiohttp import web
import pytest

from custom_components.qpark import api
from custom_components.qpark.api import (
    API_KEY_HEADER,
    CLIENT_ID,
    REDIRECT_URI,
    ActiveSession,
    ParkingType,
    QParkApiError,
    QParkAuthError,
    QParkClient,
    QParkConnectionError,
    Tokens,
    Zone,
    ZoneProvider,
    async_exchange_code,
    async_login_with_password,
    build_authorize_url,
    generate_pkce,
    jwt_claims,
    parse_redirect,
)

from .conftest import ACTIVE_SESSION, API_KEY, SESSION_ID, make_jwt

ACTIVE_PATH = "/sessionhistory/v1/sessions/active"
START_PATH = "/mstpsessiontracking/v1/mobile/sessions/start"
STOP_PATH = f"/mstpsessiontracking/v1/mobile/sessions/{SESSION_ID}/stop"
END_PATH = f"/mstpsessiontracking/v1/mobile/sessions/{SESSION_ID}/setendtime"
TOKEN_PATH = "/connect/token"
PLATES_PATH = "/access/v1/LicensePlates"
PAYMENTS_PATH = "/payments/v1/payments/paymentsetups"


@dataclass
class Recorded:
    """One request the fake backend received."""

    method: str
    path: str
    query: dict[str, str]
    headers: dict[str, str]
    body: Any


@dataclass
class FakeBackend:
    """A fake Q-Park backend: canned replies by path, and a log of requests."""

    replies: dict[str, tuple[int, str]] = field(default_factory=dict)
    requests: list[Recorded] = field(default_factory=list)

    def reply(self, path: str, payload: Any = None, *, status: int = 200, text: str | None = None) -> None:
        """Set the reply for a path."""
        self.replies[path] = (status, text if text is not None else json.dumps(payload))

    async def handle(self, request: web.Request) -> web.Response:
        """Record the request and answer it."""
        if request.content_type == "application/json":
            body = await request.json()
        else:
            body = dict(await request.post())
        self.requests.append(Recorded(request.method, request.path, dict(request.query), dict(request.headers), body))
        if request.path not in self.replies:
            return web.Response(status=404)
        status, text = self.replies[request.path]
        return web.Response(status=status, text=text, content_type="application/json")

    def last(self, path: str) -> Recorded:
        """Return the last request made to a path."""
        return next(item for item in reversed(self.requests) if item.path == path)


@pytest.fixture
async def backend(
    socket_enabled: None, aiohttp_server: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> FakeBackend:
    """Start the fake backend and point the client at it."""
    fake = FakeBackend()
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", fake.handle)
    server = await aiohttp_server(app)
    base = str(server.make_url("")).rstrip("/")
    monkeypatch.setattr(api, "API_URL", base)
    monkeypatch.setattr(api, "TOKEN_URL", f"{base}{TOKEN_PATH}")
    return fake


@pytest.fixture
async def session() -> AsyncIterator[aiohttp.ClientSession]:
    """Return a client session."""
    async with aiohttp.ClientSession() as client_session:
        yield client_session


def _tokens(*, expired: bool = False) -> Tokens:
    return Tokens(
        access_token="access-1",
        refresh_token="refresh-1",
        expires_at=time.time() + (-10 if expired else 3600),
    )


def test_pkce_challenge_matches_verifier() -> None:
    # Arrange / Act
    pkce = generate_pkce()

    # Assert
    digest = hashlib.sha256(pkce.verifier.encode()).digest()
    assert pkce.challenge == base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    assert 43 <= len(pkce.verifier) <= 128
    assert generate_pkce().state != pkce.state


def test_authorize_url_has_the_app_parameters() -> None:
    # Arrange
    pkce = generate_pkce()

    # Act
    url = urlparse(build_authorize_url(pkce))

    # Assert
    query = parse_qs(url.query)
    assert url.netloc == "idp.q-park.com"
    assert query["client_id"] == [CLIENT_ID]
    assert query["redirect_uri"] == [REDIRECT_URI]
    assert query["code_challenge"] == [pkce.challenge]
    assert query["code_challenge_method"] == ["S256"]
    assert query["state"] == [pkce.state]


@pytest.mark.parametrize(
    ("value", "state", "code"),
    [
        (f"{REDIRECT_URI}?code=a1B2&state=s-9", "s-9", "a1B2"),
        (f"{REDIRECT_URI}?code=a1B2", "s-9", "a1B2"),
        (f"{REDIRECT_URI}?state=s-9&code=z%2F9", "s-9", "z/9"),
        ("  bare-code-7  ", "s-9", "bare-code-7"),
    ],
)
def test_parse_redirect_accepts_a_url_or_a_bare_code(value: str, state: str, code: str) -> None:
    assert parse_redirect(value, state) == code


@pytest.mark.parametrize(
    "value",
    [f"{REDIRECT_URI}?code=abc&state=other", f"{REDIRECT_URI}?error=access_denied", "", "   "],
)
def test_parse_redirect_rejects_bad_input(value: str) -> None:
    with pytest.raises(QParkAuthError):
        parse_redirect(value, "s-9")


def test_jwt_claims() -> None:
    assert jwt_claims(make_jwt({"sub": "x", "n": 3})) == {"sub": "x", "n": 3}
    assert jwt_claims("not-a-jwt") == {}
    assert jwt_claims("a.!!!.c") == {}
    assert jwt_claims(f"a.{base64.urlsafe_b64encode(b'[1]').decode()}.c") == {}


def test_active_session_parsing_is_case_blind() -> None:
    # Act
    item = ActiveSession.from_api(ACTIVE_SESSION)
    lowered = ActiveSession.from_api({key.lower(): value for key, value in ACTIVE_SESSION.items()})

    # Assert
    assert item.id == SESSION_ID
    assert item.end == datetime(2099, 12, 15, 12, 0, tzinfo=UTC)
    assert item.start == datetime(2099, 12, 15, 10, 0, tzinfo=UTC)
    assert (item.zone_uid, item.zone_name, item.zone_country_code) == ("7011", "Centrum", "NL")
    assert item.license_plate == "AB123C"
    assert (item.price, item.currency) == (4.5, "EUR")
    assert lowered.id == item.id
    assert lowered.end == item.end


def test_active_session_survives_missing_and_odd_fields() -> None:
    # Act
    item = ActiveSession.from_api(
        {"Id": "x", "SessionStartUTC": "not a date", "Zone": "oops", "EstimatedPrice": {"TotalAmount": "4"}}
    )

    # Assert
    assert item.id == "x"
    assert item.start is None
    assert item.zone_uid is None
    assert item.price is None


def test_zone_payload_uses_the_wire_values() -> None:
    # Act
    zone = Zone(country_code="BE", uid="42", provider=ZoneProvider.NPR, parking_type=ParkingType.BARRIER)

    # Assert
    assert json.loads(json.dumps(zone.as_payload())) == {
        "CountryCode": "BE",
        "UID": "42",
        "Provider": 2,
        "SellingPoint": None,
        "ParkingType": 1,
    }


def test_tokens_expire_a_minute_early() -> None:
    now = time.time()
    assert Tokens(access_token="a", refresh_token="r", expires_at=now + 30).expired
    assert not Tokens(access_token="a", refresh_token="r", expires_at=now + 120).expired


async def test_exchange_code_returns_tokens_and_claims(
    backend: FakeBackend, session: aiohttp.ClientSession, token_body: dict[str, Any]
) -> None:
    # Arrange
    backend.reply(TOKEN_PATH, token_body)

    # Act
    tokens, claims = await async_exchange_code(session, "code-1", "verifier-1")

    # Assert
    assert tokens.refresh_token == "refresh-1"
    assert tokens.access_token == "access-1"
    assert claims["sub"] == "user-1"
    form = backend.last(TOKEN_PATH).body
    assert form["grant_type"] == "authorization_code"
    assert form["code"] == "code-1"
    assert form["code_verifier"] == "verifier-1"
    assert form["client_id"] == CLIENT_ID
    assert form["redirect_uri"] == REDIRECT_URI


@pytest.mark.parametrize(
    ("status", "payload", "error"),
    [
        (400, {"error": "invalid_grant"}, QParkAuthError),
        (401, {"error": "invalid_client"}, QParkAuthError),
        (500, {}, QParkApiError),
        (200, {"unexpected": True}, QParkApiError),
        (200, {"access_token": "a"}, QParkAuthError),
    ],
)
async def test_exchange_code_failures(
    backend: FakeBackend,
    session: aiohttp.ClientSession,
    status: int,
    payload: dict[str, Any],
    error: type[Exception],
) -> None:
    # Arrange
    backend.reply(TOKEN_PATH, payload, status=status)

    # Act / Assert
    with pytest.raises(error):
        await async_exchange_code(session, "bad", "v")


async def test_active_sessions_sends_the_credentials(backend: FakeBackend, session: aiohttp.ClientSession) -> None:
    # Arrange
    backend.reply(ACTIVE_PATH, {"Result": [ACTIVE_SESSION]})

    # Act
    result = await QParkClient(session, API_KEY, _tokens(), language="nl").async_get_active_sessions()

    # Assert
    request = backend.last(ACTIVE_PATH)
    assert [item.id for item in result] == [SESSION_ID]
    assert request.method == "GET"
    assert request.query == {"language": "nl"}
    assert request.headers["Authorization"] == "Bearer access-1"
    assert request.headers[API_KEY_HEADER] == API_KEY


@pytest.mark.parametrize("reply", [{"Result": []}, {"Result": None}, {}])
async def test_no_sessions_is_an_empty_list(
    backend: FakeBackend, session: aiohttp.ClientSession, reply: dict[str, Any]
) -> None:
    backend.reply(ACTIVE_PATH, reply)

    assert await QParkClient(session, API_KEY, _tokens()).async_get_active_sessions() == []


async def test_empty_body_is_an_empty_list(backend: FakeBackend, session: aiohttp.ClientSession) -> None:
    backend.reply(ACTIVE_PATH, text="")

    assert await QParkClient(session, API_KEY, _tokens()).async_get_active_sessions() == []


async def test_a_bare_list_without_envelope_is_accepted(backend: FakeBackend, session: aiohttp.ClientSession) -> None:
    backend.reply(ACTIVE_PATH, [ACTIVE_SESSION])

    result = await QParkClient(session, API_KEY, _tokens()).async_get_active_sessions()

    assert [item.id for item in result] == [SESSION_ID]


async def test_a_valid_token_is_not_refreshed(backend: FakeBackend, session: aiohttp.ClientSession) -> None:
    # Arrange
    backend.reply(ACTIVE_PATH, {"Result": []})

    # Act
    await QParkClient(session, API_KEY, _tokens()).async_get_active_sessions()

    # Assert
    assert all(item.path != TOKEN_PATH for item in backend.requests)


async def test_an_expired_token_is_refreshed_before_the_call_and_reported(
    backend: FakeBackend, session: aiohttp.ClientSession
) -> None:
    # Arrange
    seen: list[Tokens] = []
    backend.reply(TOKEN_PATH, {"access_token": "access-2", "refresh_token": "refresh-2", "expires_in": 600})
    backend.reply(ACTIVE_PATH, {"Result": []})
    client = QParkClient(session, API_KEY, _tokens(expired=True), on_tokens=seen.append)

    # Act
    await client.async_get_active_sessions()

    # Assert
    assert [item.path for item in backend.requests] == [TOKEN_PATH, ACTIVE_PATH]
    assert backend.last(TOKEN_PATH).body["refresh_token"] == "refresh-1"
    assert backend.last(ACTIVE_PATH).headers["Authorization"] == "Bearer access-2"
    assert [item.refresh_token for item in seen] == ["refresh-2"]
    assert client.tokens.access_token == "access-2"


async def test_an_async_token_callback_is_awaited(backend: FakeBackend, session: aiohttp.ClientSession) -> None:
    # Arrange
    seen: list[str] = []

    async def remember(tokens: Tokens) -> None:
        seen.append(tokens.access_token)

    backend.reply(TOKEN_PATH, {"access_token": "access-9"})
    backend.reply(ACTIVE_PATH, {"Result": []})

    # Act
    await QParkClient(session, API_KEY, _tokens(expired=True), on_tokens=remember).async_get_active_sessions()

    # Assert
    assert seen == ["access-9"]


async def test_a_refresh_without_a_new_refresh_token_keeps_the_old_one(
    backend: FakeBackend, session: aiohttp.ClientSession
) -> None:
    # Arrange
    backend.reply(TOKEN_PATH, {"access_token": "access-3"})
    backend.reply(ACTIVE_PATH, {"Result": []})
    client = QParkClient(session, API_KEY, _tokens(expired=True))

    # Act
    await client.async_get_active_sessions()

    # Assert
    assert client.tokens.refresh_token == "refresh-1"


async def test_a_revoked_refresh_token_is_an_auth_error(backend: FakeBackend, session: aiohttp.ClientSession) -> None:
    backend.reply(TOKEN_PATH, {"error": "invalid_grant"}, status=400)

    with pytest.raises(QParkAuthError):
        await QParkClient(session, API_KEY, _tokens(expired=True)).async_get_active_sessions()


@pytest.mark.parametrize(
    ("status", "error"),
    [(401, QParkAuthError), (403, QParkAuthError), (400, QParkApiError), (404, QParkApiError), (500, QParkApiError)],
)
async def test_http_errors(
    backend: FakeBackend, session: aiohttp.ClientSession, status: int, error: type[Exception]
) -> None:
    backend.reply(ACTIVE_PATH, {"Error": {"Message": "no"}}, status=status)

    with pytest.raises(error):
        await QParkClient(session, API_KEY, _tokens()).async_get_active_sessions()


async def test_an_error_in_the_envelope_is_raised_even_on_http_200(
    backend: FakeBackend, session: aiohttp.ClientSession
) -> None:
    backend.reply(ACTIVE_PATH, {"Error": {"Message": "boom"}})

    with pytest.raises(QParkApiError, match="boom"):
        await QParkClient(session, API_KEY, _tokens()).async_get_active_sessions()


async def test_a_plain_text_error_body_is_kept_in_the_message(
    backend: FakeBackend, session: aiohttp.ClientSession
) -> None:
    backend.reply(ACTIVE_PATH, text="gateway exploded", status=502)

    with pytest.raises(QParkApiError, match="gateway exploded") as raised:
        await QParkClient(session, API_KEY, _tokens()).async_get_active_sessions()

    assert raised.value.status == 502


async def test_an_unreachable_backend_is_a_connection_error(
    socket_enabled: None, session: aiohttp.ClientSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api, "API_URL", "http://127.0.0.1:9")

    with pytest.raises(QParkConnectionError):
        await QParkClient(session, API_KEY, _tokens()).async_get_active_sessions()


async def test_start_session_sends_the_app_payload(backend: FakeBackend, session: aiohttp.ClientSession) -> None:
    # Arrange
    backend.reply(START_PATH, {"Result": ACTIVE_SESSION})
    backend.reply(PLATES_PATH, {"Result": [{"type": 1, "value": "ZZ999Z", "countryCode": "nl"}]})

    # Act
    started = await QParkClient(session, API_KEY, _tokens()).async_start_session(
        zone=Zone(country_code="NL", uid="7011", provider=ZoneProvider.NPR, parking_type=ParkingType.BARRIER),
        license_plate="AB123C",
        plate_country_code="BE",
        payment_setup_id="pay-1",
        end=datetime(2099, 12, 15, 12, 30, tzinfo=UTC),
    )

    # Assert
    request = backend.last(START_PATH)
    assert request.method == "POST"
    assert started.id == SESSION_ID
    assert request.body == {
        "PaymentSetupId": "pay-1",
        "Zone": {"CountryCode": "NL", "UID": "7011", "Provider": 2, "SellingPoint": None, "ParkingType": 1},
        "AccessDevice": {"Type": 1, "Value": "AB123C", "CountryCode": "BE", "Name": None},
        "EndDateTimeUTC": "2099-12-15T12:30:00Z",
        "EntryRightId": None,
        "ParkingProfileType": None,
        "TariffTypeId": None,
        "UserSpecifiedEndTime": True,
    }


@pytest.mark.parametrize("typed", ["ab-123-c", "AB123C", "ab 123 c"])
async def test_start_session_copies_the_registered_plate(
    backend: FakeBackend, session: aiohttp.ClientSession, typed: str
) -> None:
    # Arrange
    backend.reply(START_PATH, {"Result": ACTIVE_SESSION})
    backend.reply(
        PLATES_PATH,
        {
            "Result": [
                {"type": 1, "value": "ZZ999Z", "countryCode": "be"},
                {"type": 1, "value": "AB123C", "countryCode": "nl", "name": "Car"},
            ]
        },
    )

    # Act
    await QParkClient(session, API_KEY, _tokens()).async_start_session(
        zone=Zone(country_code="NL", uid="7011"),
        license_plate=typed,
        plate_country_code="NL",
        payment_setup_id="pay-1",
        end=datetime(2099, 12, 15, 12, 30, tzinfo=UTC),
    )

    # Assert
    assert backend.last(START_PATH).body["AccessDevice"] == {
        "Type": 1,
        "Value": "AB123C",
        "CountryCode": "nl",
        "Name": "Car",
    }


@pytest.mark.parametrize("reply", [{"Result": None}, {"Result": {}}])
async def test_start_session_without_registered_plates_sends_the_plate_as_given(
    backend: FakeBackend, session: aiohttp.ClientSession, reply: dict[str, Any]
) -> None:
    backend.reply(START_PATH, {"Result": ACTIVE_SESSION})
    backend.reply(PLATES_PATH, reply)

    await QParkClient(session, API_KEY, _tokens()).async_start_session(
        zone=Zone(country_code="NL", uid="7011"),
        license_plate="AB123C",
        plate_country_code="NL",
        payment_setup_id="pay-1",
        end=datetime(2099, 12, 15, 12, 30, tzinfo=UTC),
    )

    assert backend.last(START_PATH).body["AccessDevice"] == {
        "Type": 1,
        "Value": "AB123C",
        "CountryCode": "NL",
        "Name": None,
    }


async def test_start_session_with_an_odd_reply_still_returns_a_session(
    backend: FakeBackend, session: aiohttp.ClientSession
) -> None:
    backend.reply(START_PATH, {"Result": None})
    backend.reply(PLATES_PATH, {"Result": []})

    started = await QParkClient(session, API_KEY, _tokens()).async_start_session(
        zone=Zone(country_code="NL", uid="1"),
        license_plate="X",
        plate_country_code="NL",
        payment_setup_id="p",
        end=datetime(2099, 1, 1, tzinfo=UTC),
    )

    assert started.id == ""


async def test_stop_session_posts_the_id_as_the_body(backend: FakeBackend, session: aiohttp.ClientSession) -> None:
    # Arrange
    backend.reply(STOP_PATH, {"Result": {}})

    # Act
    await QParkClient(session, API_KEY, _tokens()).async_stop_session(SESSION_ID)

    # Assert
    request = backend.last(STOP_PATH)
    assert request.method == "POST"
    assert request.body == SESSION_ID


async def test_set_end_time_uses_the_invariant_culture_format(
    backend: FakeBackend, session: aiohttp.ClientSession
) -> None:
    # Arrange
    backend.reply(END_PATH, {"Result": {}})

    # Act
    await QParkClient(session, API_KEY, _tokens()).async_set_end_time(
        SESSION_ID, datetime(2099, 3, 4, 17, 5, 9, tzinfo=UTC)
    )

    # Assert
    request = backend.last(END_PATH)
    assert request.method == "POST"
    assert request.query == {"sessionEndDateTimeUtc": "03/04/2099 17:05:09"}


# --- login with e-mail address and password ---------------------------------------------------------------------

LOGIN_PAGE = '<form><input name="__RequestVerificationToken" type="hidden" value="form-token-1" /></form>'


@dataclass
class FakeIdentityServer:
    """A fake Q-Park login: the authorize page, the login form and the redirect with the code."""

    password: str = "correct-password"
    mode: str = "ok"  # ok | refuse | loop | no_form
    posts: list[dict[str, str]] = field(default_factory=list)
    cookies_seen: list[bool] = field(default_factory=list)

    async def authorize(self, request: web.Request) -> web.Response:
        """Send the browser to the login page, like the real authorize endpoint."""
        state = request.query["state"]
        return_url = f"/connect/authorize/callback?state={state}"
        raise web.HTTPFound(f"/Account/Login?ReturnUrl={return_url}")

    async def login_page(self, request: web.Request) -> web.Response:
        """Show the login form and set the anti-forgery cookie."""
        if self.mode == "no_form":
            return web.Response(text="<html>maintenance</html>", content_type="text/html")
        response = web.Response(text=LOGIN_PAGE, content_type="text/html")
        response.set_cookie("antiforgery", "cookie-1")
        return response

    async def login(self, request: web.Request) -> web.Response:
        """Check the form and redirect on to the callback, or show the form again."""
        form = {key: str(value) for key, value in (await request.post()).items()}
        self.posts.append(form)
        self.cookies_seen.append(request.cookies.get("antiforgery") == "cookie-1")
        if form.get("Password") != self.password or form.get("button") != "login":
            return web.Response(text=LOGIN_PAGE, content_type="text/html")
        raise web.HTTPFound(form["ReturnUrl"])

    async def callback(self, request: web.Request) -> web.Response:
        """Redirect to the app link with the code, or loop, or refuse."""
        if self.mode == "loop":
            raise web.HTTPFound("/connect/authorize/callback?state=" + request.query["state"])
        if self.mode == "refuse":
            raise web.HTTPFound(f"{REDIRECT_URI}?error=access_denied&state={request.query['state']}")
        raise web.HTTPFound(f"{REDIRECT_URI}?code=the-code&state={request.query['state']}")


@pytest.fixture
async def identity(
    socket_enabled: None, aiohttp_server: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> FakeIdentityServer:
    """Start the fake login and point the client at it."""
    fake = FakeIdentityServer()
    app = web.Application()
    app.router.add_get("/connect/authorize", fake.authorize)
    app.router.add_get("/connect/authorize/callback", fake.callback)
    app.router.add_get("/Account/Login", fake.login_page)
    app.router.add_post("/Account/Login", fake.login)
    server = await aiohttp_server(app)
    base = str(server.make_url("")).rstrip("/")
    monkeypatch.setattr(api, "IDP_URL", base)
    monkeypatch.setattr(api, "AUTHORIZE_URL", f"{base}/connect/authorize")
    return fake


async def test_password_login_returns_the_code(identity: FakeIdentityServer) -> None:
    # Arrange
    pkce = generate_pkce()

    # Act: the test server is an IP address, which aiohttp only accepts cookies from with an unsafe jar.
    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as login_session:
        code = await async_login_with_password(login_session, "me@example.com", "correct-password", pkce)

    # Assert
    assert code == "the-code"
    assert len(identity.posts) == 1
    assert identity.posts[0]["Username"] == "me@example.com"
    assert identity.posts[0]["Password"] == "correct-password"
    assert identity.posts[0]["button"] == "login"
    assert identity.posts[0]["__RequestVerificationToken"] == "form-token-1"
    assert pkce.state in identity.posts[0]["ReturnUrl"]
    assert identity.cookies_seen == [True]


async def test_wrong_password_is_an_auth_error(identity: FakeIdentityServer) -> None:
    async with aiohttp.ClientSession() as login_session:
        with pytest.raises(QParkAuthError, match="not accepted"):
            await async_login_with_password(login_session, "me@example.com", "wrong", generate_pkce())


async def test_a_refused_login_is_an_auth_error(identity: FakeIdentityServer) -> None:
    identity.mode = "refuse"

    async with aiohttp.ClientSession() as login_session:
        with pytest.raises(QParkAuthError, match="refused"):
            await async_login_with_password(login_session, "me@example.com", "correct-password", generate_pkce())


async def test_a_login_page_without_the_form_is_an_api_error(identity: FakeIdentityServer) -> None:
    identity.mode = "no_form"

    async with aiohttp.ClientSession() as login_session:
        with pytest.raises(QParkApiError, match="unexpected layout"):
            await async_login_with_password(login_session, "me@example.com", "correct-password", generate_pkce())


async def test_a_login_that_never_reaches_the_app_link_gives_up(identity: FakeIdentityServer) -> None:
    identity.mode = "loop"

    async with aiohttp.ClientSession() as login_session:
        with pytest.raises(QParkApiError, match="did not finish"):
            await async_login_with_password(login_session, "me@example.com", "correct-password", generate_pkce())


async def test_login_reports_an_unreachable_server(socket_enabled: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "AUTHORIZE_URL", "http://127.0.0.1:9/connect/authorize")

    async with aiohttp.ClientSession() as login_session:
        with pytest.raises(QParkConnectionError):
            await async_login_with_password(login_session, "me@example.com", "x", generate_pkce())


async def test_the_token_request_reports_an_unreachable_server(
    socket_enabled: None, session: aiohttp.ClientSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api, "TOKEN_URL", "http://127.0.0.1:9/connect/token")

    with pytest.raises(QParkConnectionError):
        await async_exchange_code(session, "code", "verifier")


async def test_registered_plates_and_active_payment_methods_are_listed(
    backend: FakeBackend, session: aiohttp.ClientSession
) -> None:
    # Arrange
    backend.reply(
        PLATES_PATH,
        {
            "Result": [
                {"type": 1, "value": "AB123C", "countryCode": "nl", "name": "3008", "isDefault": True},
                {},
                "junk",
            ]
        },
    )
    backend.reply(
        PAYMENTS_PATH,
        {
            "Result": [
                {"id": "p1", "paymentMethod": {"type": "SepaDD"}, "status": "Active", "value": "NL00BANK0123456767"},
                {"id": "p2", "status": "Inactive", "value": "1111"},
                {"id": "p3", "status": "Active", "isDefault": True},
                {"status": "Active"},
            ]
        },
    )
    client = QParkClient(session, API_KEY, _tokens())

    # Act
    plates = await client.async_get_license_plates()
    setups = await client.async_get_payment_setups()

    # Assert
    assert [(plate.label, plate.is_default) for plate in plates] == [("AB123C (3008)", True)]
    assert [(setup.id, setup.label) for setup in setups] == [
        ("p1", "SepaDD ···6767"),
        ("p3", "Payment method (default)"),
    ]


@pytest.mark.parametrize("reply", [{"Result": None}, {"Result": {}}])
async def test_odd_plate_and_payment_lists_are_empty(
    backend: FakeBackend, session: aiohttp.ClientSession, reply: dict[str, Any]
) -> None:
    backend.reply(PLATES_PATH, reply)
    backend.reply(PAYMENTS_PATH, reply)
    client = QParkClient(session, API_KEY, _tokens())

    assert await client.async_get_license_plates() == []
    assert await client.async_get_payment_setups() == []


VALIDATE_PATH = "/mstpsessiontracking/v1/mobile/sessions/validate"


def _start_open_ended(session: aiohttp.ClientSession) -> Any:
    return QParkClient(session, API_KEY, _tokens()).async_start_session(
        zone=Zone(country_code="NL", uid="7011"),
        license_plate="AB123C",
        plate_country_code="NL",
        payment_setup_id="pay-1",
        end=None,
    )


async def test_start_without_end_uses_the_latest_end_the_zone_allows(
    backend: FakeBackend, session: aiohttp.ClientSession
) -> None:
    # Arrange
    backend.reply(START_PATH, {"Result": ACTIVE_SESSION})
    backend.reply(PLATES_PATH, {"Result": []})
    backend.reply(VALIDATE_PATH, {"Result": {"parkingAllowedUntil": "2099-12-15T21:00:00", "totalAmount": 1.5}})

    # Act
    started = await _start_open_ended(session)

    # Assert
    assert started.id == SESSION_ID
    validate = backend.last(VALIDATE_PATH).body
    start = backend.last(START_PATH).body
    assert validate["UserSpecifiedEndTime"] is False
    assert start["EndDateTimeUTC"] == "2099-12-15T21:00:00Z"
    assert start["UserSpecifiedEndTime"] is False
    assert {key: value for key, value in start.items() if key not in ("EndDateTimeUTC", "UserSpecifiedEndTime")} == {
        key: value for key, value in validate.items() if key not in ("EndDateTimeUTC", "UserSpecifiedEndTime")
    }


@pytest.mark.parametrize(
    "validate_reply",
    [
        {"Result": {"parkingAllowedUntil": "0001-01-01T00:00:00"}},
        {"Result": {"parkingAllowedUntil": "2001-01-01T00:00:00"}},
        {"Result": {}},
        {"Result": None},
    ],
)
async def test_start_without_end_falls_back_to_24_hours(
    backend: FakeBackend, session: aiohttp.ClientSession, validate_reply: dict[str, Any]
) -> None:
    backend.reply(START_PATH, {"Result": ACTIVE_SESSION})
    backend.reply(PLATES_PATH, {"Result": []})
    backend.reply(VALIDATE_PATH, validate_reply)

    await _start_open_ended(session)

    end = datetime.fromisoformat(backend.last(START_PATH).body["EndDateTimeUTC"].replace("Z", "+00:00"))
    assert 23 * 3600 < (end - datetime.now(UTC)).total_seconds() <= 24 * 3600


async def test_start_without_end_still_starts_when_the_validation_is_refused(
    backend: FakeBackend, session: aiohttp.ClientSession
) -> None:
    backend.reply(START_PATH, {"Result": ACTIVE_SESSION})
    backend.reply(PLATES_PATH, {"Result": []})
    backend.reply(VALIDATE_PATH, {"Error": {"Message": "nope"}}, status=400)

    started = await _start_open_ended(session)

    assert started.id == SESSION_ID
    assert backend.last(START_PATH).body["UserSpecifiedEndTime"] is False
