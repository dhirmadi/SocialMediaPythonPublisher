"""Request handling limits of the web app: credentials before body parsing, body caps, standard headers.

Every request goes through the real ``publisher_v2.web.app.app`` with the real auth, CSRF,
tenant and security-header middleware. The request service is the route-auth matrix's stub
(real ``ManagedStorage`` over the shared ``FakeS3``, publish/AI work stubbed on the service),
so a request that gets past auth reaches a 200 and any publish or move is observable.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from admin_identity import ADMIN_EMAIL

from publisher_v2.config.schema import Auth0Config, ManagedStorageConfig
from publisher_v2.core.exceptions import ConfigurationError
from publisher_v2.web.auth import ADMIN_COOKIE_NAME, mint_admin_cookie_value
from publisher_v2.web.dependencies import get_request_service

from .conftest import MANAGED_KEY_PREFIX, UPLOAD_CHUNK, FakeS3
from .test_route_auth_matrix import AUTH0, _StubService

ONE_MIB = 1024 * 1024
PERMISSIONS_POLICY = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"

# Header-auth values built at runtime; the wrong one never verifies.
GOOD_BEARER_VALUE = "limits-" + "a" * 24
WRONG_BEARER_VALUE = "x" + "y" * 20
SESSION_KEY_VALUE = "session-key-" + "s" * 16
AUTH0_CLIENT_VALUE = "client-" + "c" * 16

PUBLISH_URL = "/api/images/img.jpg/publish"
VOICE_URL = "/api/config/voice-profile"
MOVE_URL = "/api/library/objects/img.jpg/move"
DELIVERY_URL = "/api/images/img.jpg/delivery"  # PUB-110

# (url, a body the route accepts)
JSON_ROUTES: dict[str, tuple[str, dict[str, Any]]] = {
    "publish": (PUBLISH_URL, {"caption": "hello"}),
    "voice-profile": (VOICE_URL, {"voice_profile": ["a line."]}),
    "library-move": (MOVE_URL, {"target_folder": "keep"}),
    "delivery": (DELIVERY_URL, {"platform": "email", "choice": "arrived", "token": "t"}),
}

# Dyno configurations whose anonymous answer differs per route (401, 403 or 503).
AUTH_CONFIGS: dict[str, Callable[[], dict[str, str]]] = {
    "header auth and Auth0": lambda: {"WEB_AUTH_TOKEN": GOOD_BEARER_VALUE, **AUTH0},
    "header auth only": lambda: {"WEB_AUTH_TOKEN": GOOD_BEARER_VALUE},
}

CREDENTIALS: dict[str, Callable[[], dict[str, str]]] = {
    "no credentials": lambda: {},
    "wrong bearer": lambda: {"Authorization": "Bearer " + WRONG_BEARER_VALUE},
}

INVALID_JSON = b"{not json"

_RESET_KEYS = (
    "WEB_AUTH_TOKEN",
    "WEB_AUTH_USER",
    "WEB_AUTH_PASS",
    "WEB_REQUIRE_HEADER_AUTH_WITH_COOKIE",
    "WEB_ALLOW_UNAUTHENTICATED",
    "FEATURE_AUTO_VIEW",
    "FEATURE_LIBRARY",
    "ORCHESTRATOR_BASE_URL",
    *AUTH0,
)


class _CountingBody:
    """A request body streamed in chunks; records how many bytes the app pulled."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pulled = 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for i in range(0, len(self.data), UPLOAD_CHUNK):
            piece = self.data[i : i + UPLOAD_CHUNK]
            self.pulled += len(piece)
            yield piece


def _oversize_json(size: int = ONE_MIB + 64 * 1024) -> bytes:
    """A syntactically valid JSON body of about ``size`` bytes."""
    return json.dumps({"caption": "a" * size}).encode()


class _Web:
    """The real app with one stub service behind it; builds clients per credential shape."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, s3: FakeS3, stub: _StubService) -> None:
        self._monkeypatch = monkeypatch
        self.s3 = s3
        self.stub = stub
        self._clients: list[httpx.AsyncClient] = []

    def configure(self, env: dict[str, str]) -> None:
        for key in _RESET_KEYS:
            self._monkeypatch.delenv(key, raising=False)
        self._monkeypatch.setenv("WEB_SESSION_SECRET", SESSION_KEY_VALUE)
        self._monkeypatch.setenv("WEB_SECURE_COOKIES", "false")
        for key, value in env.items():
            self._monkeypatch.setenv(key, value)

    def client(self, *, cookie: bool = False, xrw: bool = True) -> httpx.AsyncClient:
        from publisher_v2.web.app import app

        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
            headers={"X-Requested-With": "XMLHttpRequest"} if xrw else {},
            cookies={ADMIN_COOKIE_NAME: mint_admin_cookie_value(host="testserver", email=ADMIN_EMAIL)}
            if cookie
            else {},
        )
        self._clients.append(client)
        return client

    async def aclose(self) -> None:
        for client in self._clients:
            await client.aclose()

    def nothing_changed(self) -> None:
        """No publish, no delivery choice, no stored voice profile, no storage move."""
        self.stub.publish_image.assert_not_awaited()
        self.stub.resolve_delivery.assert_not_awaited()
        assert self.stub.config.content.voice_profile is None
        assert self.s3.copied == []
        assert self.s3.deleted == []


@pytest.fixture
async def web(monkeypatch: pytest.MonkeyPatch, env_first_config: None, _clear_rate_limit: None) -> AsyncIterator[_Web]:
    from publisher_v2.services.managed_storage import ManagedStorage
    from publisher_v2.web.app import app

    s3 = FakeS3()
    s3.add(f"{MANAGED_KEY_PREFIX}/img.jpg")
    monkeypatch.setattr("publisher_v2.services.managed_storage.boto3.client", lambda *a, **k: s3)
    storage = ManagedStorage(
        ManagedStorageConfig(
            access_key_id="ak", secret_access_key="sk", endpoint_url="https://r2.example", bucket="bucket"
        )
    )
    stub = _StubService(storage)
    harness = _Web(monkeypatch, s3, stub)
    harness.configure({"WEB_AUTH_TOKEN": GOOD_BEARER_VALUE, **AUTH0})
    app.dependency_overrides[get_request_service] = lambda: stub
    yield harness
    await harness.aclose()
    app.dependency_overrides.clear()


# --- AC1: credentials are checked before the body is parsed -----------------------------------------


@pytest.mark.parametrize("credentials", CREDENTIALS, ids=str)
@pytest.mark.parametrize("config", AUTH_CONFIGS, ids=str)
@pytest.mark.parametrize("route", JSON_ROUTES, ids=str)
async def test_invalid_json_from_anonymous_gets_auth_status(
    web: _Web, route: str, config: str, credentials: str
) -> None:
    """Invalid JSON from a caller without valid credentials gets the same auth answer as a valid body."""
    web.configure(AUTH_CONFIGS[config]())
    url, valid_body = JSON_ROUTES[route]
    headers = CREDENTIALS[credentials]()
    client = web.client()

    valid = await client.post(url, json=valid_body, headers=headers)
    invalid = await client.post(url, content=INVALID_JSON, headers={**headers, "Content-Type": "application/json"})

    assert valid.status_code in (401, 403, 503), valid.text
    assert invalid.status_code != 422, invalid.text
    assert invalid.status_code == valid.status_code, invalid.text
    assert invalid.json()["detail"] == valid.json()["detail"]
    web.nothing_changed()


@pytest.mark.parametrize("route", JSON_ROUTES, ids=str)
async def test_cookie_request_without_csrf_token_still_403(web: _Web, route: str) -> None:
    """A cookie request without the CSRF signal is refused by CSRF first, whatever its body."""
    url, valid_body = JSON_ROUTES[route]
    client = web.client(cookie=True, xrw=False)

    valid = await client.post(url, json=valid_body)
    invalid = await client.post(url, content=INVALID_JSON, headers={"Content-Type": "application/json"})

    assert valid.status_code == 403, valid.text
    assert invalid.status_code == 403, invalid.text
    assert invalid.json()["detail"] == valid.json()["detail"]
    web.nothing_changed()


# --- AC2: request bodies are capped ------------------------------------------------------------------


@pytest.mark.parametrize("route", JSON_ROUTES, ids=str)
async def test_declared_oversize_body_returns_413(web: _Web, route: str) -> None:
    """A declared Content-Length over 1 MiB is refused with 413 before any body byte is pulled."""
    url, _valid = JSON_ROUTES[route]
    body = _CountingBody(_oversize_json())
    assert len(body.data) > ONE_MIB

    res = await web.client(cookie=True).post(
        url,
        content=body,
        headers={"Content-Type": "application/json", "Content-Length": str(len(body.data))},
    )

    assert res.status_code == 413, res.text[:300]
    assert "detail" in res.json()
    assert body.pulled == 0, f"{body.pulled} body bytes were read before the refusal"
    web.nothing_changed()


async def test_chunked_oversize_body_returns_413_without_running_handler(web: _Web) -> None:
    """A chunked body (no Content-Length) from an admin that passes 1 MiB gets 413; the handler never runs."""
    body = _CountingBody(_oversize_json())

    res = await web.client(cookie=True).post(PUBLISH_URL, content=body, headers={"Content-Type": "application/json"})

    assert "content-length" not in {k.lower() for k in res.request.headers}
    assert res.status_code == 413, res.text[:300]
    assert "detail" in res.json()
    web.nothing_changed()


async def test_oversize_body_refused_before_tenant_lookup(web: _Web) -> None:
    """A declared-oversize body gets 413 before the tenant middleware looks up any settings or config."""
    from publisher_v2.web import middleware

    calls: list[str] = []
    real_settings = middleware.get_runtime_settings
    real_source = middleware.get_config_source

    def settings_spy(request: Any) -> Any:
        calls.append("settings")
        return real_settings(request)

    def source_spy() -> Any:
        calls.append("config source")
        return real_source()

    admin = web.client(cookie=True)
    with (
        patch("publisher_v2.web.middleware.get_runtime_settings", settings_spy),
        patch("publisher_v2.web.middleware.get_config_source", source_spy),
    ):
        body = _CountingBody(_oversize_json())
        res = await admin.post(
            PUBLISH_URL,
            content=body,
            headers={"Content-Type": "application/json", "Content-Length": str(len(body.data))},
        )
        assert res.status_code == 413, res.text[:300]
        assert calls == [], f"tenant resolution ran before the body cap: {calls}"

        # Control: a request within the cap does reach the tenant middleware, so the spy is wired.
        ok = await admin.post(PUBLISH_URL, json={"caption": "hello"})
        assert ok.status_code == 200, ok.text[:300]
        assert "settings" in calls


async def test_upload_not_capped_by_json_limit(library_upload) -> None:  # type: ignore[no-untyped-def]
    """An upload over 1 MiB but within its own limit goes through; one declared over that limit does not."""
    payload = library_upload.png(700, 700, noise=True)
    assert ONE_MIB < len(payload) < 2 * ONE_MIB, len(payload)

    res = await library_upload.post(library_upload.body(payload, filename="big.png"))

    assert res.status_code == 200, res.text[:300]
    assert len(library_upload.s3.puts) == 1
    assert library_upload.s3.puts[0]["Size"] == len(payload)

    # The upload's own cap (2 MB here, set by the fixture) plus the multipart allowance still
    # applies to a declared length: refused before the body is read.
    over = library_upload.body(library_upload.png(10, 10), filename="huge.png", pad_to=3 * ONE_MIB)
    res = await library_upload.post(over, headers={"Content-Length": str(len(over.data))})

    assert res.status_code == 413, res.text[:300]
    assert over.pulled == 0, f"{over.pulled} body bytes were read before the refusal"
    assert len(library_upload.s3.puts) == 1


# --- AC3: standard response headers -----------------------------------------------------------------


async def test_permissions_policy_on_every_response(web: _Web) -> None:
    """HTML, API, error and 413 responses all carry the Permissions-Policy header."""
    anonymous = web.client()
    responses = {
        "html index": await anonymous.get("/"),
        "api json": await anonymous.get("/api/admin/status"),
        "api 401": await anonymous.post(PUBLISH_URL, json={"caption": "hello"}),
        "unknown path 404": await anonymous.get("/api/does-not-exist"),
        "413": await web.client(cookie=True).post(
            PUBLISH_URL, content=_oversize_json(), headers={"Content-Type": "application/json"}
        ),
    }

    assert responses["html index"].status_code == 200
    assert responses["html index"].headers["content-type"].startswith("text/html")
    assert responses["api json"].status_code == 200
    assert responses["api 401"].status_code == 401
    assert responses["unknown path 404"].status_code == 404
    for name, res in responses.items():
        if name != "413":
            assert res.headers.get("permissions-policy") == PERMISSIONS_POLICY, name
    assert responses["413"].status_code == 413
    assert responses["413"].headers.get("permissions-policy") == PERMISSIONS_POLICY


async def test_api_responses_are_no_store(web: _Web) -> None:
    """``/api/`` responses that set no Cache-Control of their own carry ``no-store``."""
    anonymous = web.client()
    admin = web.client(cookie=True)
    responses = {
        "admin status": await anonymous.get("/api/admin/status"),
        "features": await anonymous.get("/api/config/features"),
        "image list": await admin.get("/api/images/list"),
        "image details": await admin.get("/api/images/img.jpg"),
        "api 401": await anonymous.post(PUBLISH_URL, json={"caption": "hello"}),
    }

    for name, res in responses.items():
        assert res.status_code in (200, 401), f"{name}: {res.status_code} {res.text[:200]}"
        assert res.headers.get("cache-control") == "no-store", name

    # Only /api/ paths get the default: the HTML page is not marked no-store.
    index = await anonymous.get("/")
    assert index.status_code == 200
    assert "no-store" not in index.headers.get("cache-control", ""), index.headers.get("cache-control")


THUMB_FP = "0123456789abcdef" * 2  # a valid 32-hex fingerprint
SHORT_CACHE = "private, max-age=3600"
LONG_CACHE = "private, max-age=31536000, immutable"


async def test_thumbnail_keeps_own_cache_headers(web: _Web) -> None:
    """The thumbnail route keeps its Cache-Control, ETag and 304 behaviour, and gets Permissions-Policy."""

    async def _trusted(_filename: str, v: str | None) -> str | None:
        return v if v == THUMB_FP else None

    web.stub.trusted_thumbnail_version = AsyncMock(side_effect=_trusted)
    web.stub.get_thumbnail_with_etag = AsyncMock(return_value=(b"\xff\xd8thumb", THUMB_FP))
    admin = web.client(cookie=True)  # auto-view is off in the stub, so viewing needs admin

    plain = await admin.get("/api/images/img.jpg/thumbnail")
    assert plain.status_code == 200, plain.text[:200]
    assert plain.headers["cache-control"] == SHORT_CACHE
    assert "cookie" in plain.headers.get("vary", "").lower()
    assert "etag" not in plain.headers

    url = f"/api/images/img.jpg/thumbnail?size=w256h256&v={THUMB_FP}"
    versioned = await admin.get(url)
    assert versioned.status_code == 200, versioned.text[:200]
    assert versioned.headers["cache-control"] == LONG_CACHE
    assert versioned.headers["etag"] == f'"{THUMB_FP}-w256h256"'

    calls_before = web.stub.get_thumbnail_with_etag.await_count
    not_modified = await admin.get(url, headers={"If-None-Match": f'"{THUMB_FP}-w256h256"'})
    assert not_modified.status_code == 304
    assert not_modified.content == b""
    assert not_modified.headers["cache-control"] == LONG_CACHE
    assert not_modified.headers["etag"] == f'"{THUMB_FP}-w256h256"'
    assert web.stub.get_thumbnail_with_etag.await_count == calls_before

    for res in (plain, versioned, not_modified):
        assert res.headers.get("permissions-policy") == PERMISSIONS_POLICY


# --- AC4: the orchestrator URL must use https outside local hosts ------------------------------------


def _orchestrator_env(monkeypatch: pytest.MonkeyPatch, base_url: str) -> None:
    monkeypatch.setenv("ORCHESTRATOR_BASE_URL", base_url)
    monkeypatch.setenv("ORCHESTRATOR_SERVICE_TOKEN", "svc-" + "z" * 16)
    monkeypatch.setenv("ORCHESTRATOR_BASE_DOMAIN", "shibari.photo")


@pytest.mark.parametrize(
    "base_url",
    [
        "http://orch.example.test",
        "http://orch.example.test:8080/",
        "HTTP://orch.example.test",
        "http://localhost.example.test",
        "http://127.0.0.1.example.test",
        "ftp://orch.example.test",
        "orch.example.test",
        "https://",
        "http://",
    ],
)
def test_plain_http_orchestrator_url_refused(monkeypatch: pytest.MonkeyPatch, base_url: str) -> None:
    """A non-https orchestrator URL on a non-local host stops the config source from being built."""
    from publisher_v2.config.source import OrchestratorConfigSource

    _orchestrator_env(monkeypatch, base_url)

    with pytest.raises(ConfigurationError):
        OrchestratorConfigSource()


@pytest.mark.parametrize(
    "base_url",
    [
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://[::1]:8000",
        "https://orch.example.test",
    ],
)
def test_local_http_orchestrator_url_allowed(monkeypatch: pytest.MonkeyPatch, base_url: str) -> None:
    """http on localhost, 127.0.0.1 or ::1, and any https URL, are accepted."""
    from publisher_v2.config.source import OrchestratorConfigSource

    _orchestrator_env(monkeypatch, base_url)

    source = OrchestratorConfigSource()

    assert source.base_url == base_url


# --- AC5: login callback error values ----------------------------------------------------------------

ALLOWED_CALLBACK_ERRORS = (
    "access_denied",
    "login_required",
    "consent_required",
    "interaction_required",
    "unauthorized",
)


@pytest.fixture
def callback_client() -> Iterator[httpx.Client]:
    """The real app with Auth0 configured on the request service and the OAuth client faked."""
    from fastapi.testclient import TestClient

    from publisher_v2.web.app import app

    service = MagicMock()
    service.config.auth0 = Auth0Config(
        domain="test.auth0.com",
        client_id="test-client-id",
        client_secret=AUTH0_CLIENT_VALUE,
        callback_url="http://testserver/auth/callback",
        admin_emails="admin@example.com",
    )
    with patch("publisher_v2.web.routers.auth.oauth") as oauth:
        oauth._registry = {"auth0": True}
        oauth.auth0 = AsyncMock()
        app.dependency_overrides[get_request_service] = lambda request=None: service
        try:
            with TestClient(app) as client:
                yield client
        finally:
            app.dependency_overrides.clear()
        oauth.auth0.authorize_access_token.assert_not_awaited()


def _callback_error_events(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    out = []
    for rec in caplog.records:
        try:
            payload = json.loads(rec.getMessage())
        except ValueError:
            continue
        if isinstance(payload, dict) and payload.get("message") == "auth_callback_error":
            out.append(payload)
    return out


@pytest.mark.parametrize(
    "value",
    ["<b>pay here</b>", "server_error", "Access_Denied", "access_denied extra", "callback_failed&x=1", "x" * 500],
)
def test_unknown_callback_error_maps_to_callback_failed(
    callback_client: httpx.Client, caplog: pytest.LogCaptureFixture, value: str
) -> None:
    """A provider error value outside the allow-list redirects to the generic code; the log is bounded."""
    caplog.set_level(logging.DEBUG)
    description = "Visit https://pay.example.test now " + "d" * 400

    res = callback_client.get(
        "/auth/callback", params={"error": value, "error_description": description}, follow_redirects=False
    )

    assert res.status_code == 303
    assert res.headers["location"] == "/?auth_error=callback_failed"
    events = _callback_error_events(caplog)
    assert len(events) == 1, caplog.text
    event = events[0]
    assert event["error"] == "callback_failed"
    assert value not in json.dumps(event)
    assert len(event["desc"]) <= 200


@pytest.mark.parametrize("value", ALLOWED_CALLBACK_ERRORS)
def test_allowed_callback_error_passes_through(
    callback_client: httpx.Client, caplog: pytest.LogCaptureFixture, value: str
) -> None:
    """An allow-listed provider error value is passed to the page unchanged."""
    caplog.set_level(logging.DEBUG)
    description = "e" * 450

    res = callback_client.get(
        "/auth/callback", params={"error": value, "error_description": description}, follow_redirects=False
    )

    assert res.status_code == 303
    assert res.headers["location"] == f"/?auth_error={value}"
    events = _callback_error_events(caplog)
    assert len(events) == 1, caplog.text
    assert events[0]["error"] == value
    assert len(events[0]["desc"]) <= 200


INDEX_HTML = (
    Path(__file__).resolve().parents[2] / "src" / "publisher_v2" / "web" / "templates" / "index.html"
)  # publisher_v2/src/publisher_v2/web/templates/index.html

KNOWN_AUTH_ERROR_CODES = (
    "auth_not_configured",
    "no_email_provided",
    "email_unverified",
    "access_denied",
    "callback_failed",
    "login_required",
    "consent_required",
    "interaction_required",
    "unauthorized",
)


def test_page_never_displays_raw_auth_error() -> None:
    """The page maps each known ``auth_error`` code to fixed text and never shows the raw query value."""
    html = INDEX_HTML.read_text(encoding="utf-8")
    read = re.search(r"""(\w+)\s*=\s*\w+\.get\(\s*['"]auth_error['"]\s*\)""", html)
    assert read, "the page no longer reads the auth_error query parameter"
    raw_name = read.group(1)
    # Everything the page does with the value after reading it, up to the end of that script block.
    after = html[read.end() : html.find("</script>", read.end())]

    raw = re.escape(raw_name)
    concatenated = re.search(rf"""\+\s*{raw}\b|\b{raw}\s*\+|\$\{{\s*{raw}\s*\}}""", after)
    assert not concatenated, f"the raw auth_error value is concatenated into text: {concatenated.group(0)!r}"
    shown_directly = re.search(rf"""(showToast|textContent\s*=|innerText\s*=|innerHTML\s*=)\s*\(?\s*{raw}\b""", after)
    assert not shown_directly, f"the raw auth_error value is displayed: {shown_directly.group(0)!r}"

    # The raw value is only tested for presence, checked as a key and used to index the fixed messages.
    allowed_uses = [
        m.span()
        for pattern in (
            rf"""if\s*\(\s*{raw}\s*\)""",
            rf"""hasOwnProperty\.call\(\s*\w+\s*,\s*{raw}\s*\)""",
            rf"""\w+\[\s*{raw}\s*\]""",
        )
        for m in re.finditer(pattern, after)
    ]
    uses = [m.start() for m in re.finditer(rf"""\b{raw}\b""", after)]
    assert uses, "the page no longer uses the auth_error value"
    for pos in uses:
        assert any(lo <= pos < hi for lo, hi in allowed_uses), (
            f"the raw auth_error value is used outside a lookup: {after[max(0, pos - 60) : pos + 20]!r}"
        )
    # Unknown codes fall back to a fixed string literal.
    fallback = re.search(
        rf"""hasOwnProperty\.call\(\s*(\w+)\s*,\s*{raw}\s*\)\s*\?\s*\1\[\s*{raw}\s*\]\s*:\s*(['"`])[^'"`$]+\2\s*;""",
        after,
    )
    assert fallback, "unknown auth_error codes no longer fall back to a fixed message"

    for code in KNOWN_AUTH_ERROR_CODES:
        mapped = re.search(rf"""['"]?\b{code}\b['"]?\s*:\s*['"`][^'"`$]+['"`]""", html)
        assert mapped, f"known auth_error code {code!r} has no fixed message on the page"


# --- AC7: string length limits on request bodies -----------------------------------------------------

OVERLONG_PUBLISH_BODIES: dict[str, dict[str, Any]] = {
    "caption over 4096": {"caption": "c" * 4097},
    "11 platforms": {"platforms": [f"p{i}" for i in range(11)]},
    "platform name over 32": {"platforms": ["p" * 33]},
    "11 captions": {"captions": {f"p{i}": "c" for i in range(11)}},
    "captions key over 32": {"captions": {"k" * 33: "c"}},
    "captions value over 4096": {"captions": {"telegram": "c" * 4097}},
}


@pytest.mark.parametrize("case", OVERLONG_PUBLISH_BODIES, ids=str)
async def test_overlong_caption_refused_before_publish(web: _Web, case: str) -> None:
    """An admin publish body with a field over its limit gets 422 and nothing is published."""
    res = await web.client(cookie=True).post(PUBLISH_URL, json=OVERLONG_PUBLISH_BODIES[case])

    assert res.status_code == 422, res.text[:300]
    web.nothing_changed()

    # At the limits the body is accepted.
    at_limit = {
        "platforms": ["p" * 32 for _ in range(10)],
        "caption": "c" * 4096,
        "captions": {f"{i:02d}" + "k" * 30: "c" * 4096 for i in range(10)},
    }
    res = await web.client(cookie=True).post(PUBLISH_URL, json=at_limit)
    assert res.status_code == 200, res.text[:300]
    web.stub.publish_image.assert_awaited_once()


async def test_overlong_voice_profile_entry_refused(web: _Web) -> None:
    """A voice-profile entry over 2200 characters gets 422; the 20-entry rule keeps its 400."""
    admin = web.client(cookie=True)

    res = await admin.post(VOICE_URL, json={"voice_profile": ["ok", "v" * 2201]})
    assert res.status_code == 422, res.text[:300]
    assert web.stub.config.content.voice_profile is None

    res = await admin.post(VOICE_URL, json={"voice_profile": [f"line {i}" for i in range(21)]})
    assert res.status_code == 400, res.text[:300]
    assert web.stub.config.content.voice_profile is None

    res = await admin.post(VOICE_URL, json={"voice_profile": ["v" * 2200]})
    assert res.status_code == 200, res.text[:300]
    assert web.stub.config.content.voice_profile == ["v" * 2200]


@pytest.mark.parametrize("field", ["target_folder", "source_folder"])
async def test_overlong_folder_name_refused(web: _Web, field: str) -> None:
    """A move with a folder name over 64 characters gets 422 and nothing is moved."""
    body = {"target_folder": "keep", "source_folder": "root", field: "f" * 65}

    res = await web.client(cookie=True).post(MOVE_URL, json=body)

    assert res.status_code == 422, res.text[:300]
    web.nothing_changed()


# --- Route wiring: marked endpoints run their check before the body -----------------------------------


def _all_routes(routes: list[Any]) -> Iterator[Any]:
    """Routes declared on the app and inside included routers (FastAPI keeps those as a nested branch)."""
    for route in routes:
        nested = getattr(route, "original_router", None)
        if nested is not None:
            yield from _all_routes(nested.routes)
        else:
            yield route


def test_marked_endpoints_use_guarded_route() -> None:
    """Every endpoint marked to check credentials before the body is served by ``GuardedRoute``.

    PUB-110 AC13 added the delivery choice, which also checks the admin before it reads the body.
    """
    from fastapi.routing import APIRoute

    from publisher_v2.web.app import app
    from publisher_v2.web.routing import _GUARD_ATTR, GuardedRoute

    marked: set[tuple[str, frozenset[str]]] = set()
    for route in _all_routes(app.routes):
        if not isinstance(route, APIRoute) or getattr(route.endpoint, _GUARD_ATTR, None) is None:
            continue
        assert isinstance(route, GuardedRoute), f"{route.path} is marked but served by {type(route).__name__}"
        marked.add((route.path, frozenset(route.methods)))

    assert marked == {
        ("/api/images/{filename}/publish", frozenset({"POST"})),
        ("/api/images/{filename}/delivery", frozenset({"POST"})),
        ("/api/config/voice-profile", frozenset({"POST"})),
        ("/api/library/objects/{filename}/move", frozenset({"POST"})),
    }
