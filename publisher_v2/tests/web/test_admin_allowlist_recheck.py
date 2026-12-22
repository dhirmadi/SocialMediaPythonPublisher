"""An admin cookie counts only while its email is on the tenant's current Auth0 allowlist.

Each admin check compares the cookie's ``email`` claim, ignoring letter case, with the allowlist
in force for the request: the tenant's runtime config in orchestrated mode, the environment in
standalone mode. Once the email is off the list, ``GET /api/admin/status`` reports not admin and
admin-gated routes answer exactly as they do for a request without a cookie. A cookie without an
``email`` claim never counts as admin.

Everything runs through the real ``publisher_v2.web.app.app`` and the real auth helpers. In
orchestrated mode the orchestrator is the external system: its config source and the tenant
service factory are replaced at the middleware's lookup (as in ``test_route_auth_matrix.py``),
and the runtime config they return carries a real ``Auth0Config`` whose allowlist the test edits.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from publisher_v2.config.web_env import load_web_and_auth0_from_env
from publisher_v2.web.auth import ADMIN_COOKIE_NAME, mint_admin_cookie_value

TENANT = "tenant-a"
TENANT_HOST = "tenant-a.shibari.photo"
ADMIN_ROUTE = "/api/config/voice-profile"
ADMIN_A = "admin.a@example.test"
ADMIN_B = "admin.b@example.test"


class _Orchestrated:
    """Resolves every request to one orchestrator tenant whose allowlist the test can change."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, allowlist: list[str]) -> None:
        monkeypatch.delenv("CONFIG_SOURCE", raising=False)
        monkeypatch.setenv("ORCHESTRATOR_BASE_URL", "https://orch.test")
        _web, auth0 = load_web_and_auth0_from_env()
        assert auth0 is not None, "Auth0 env must be configured for the tenant's admin login"
        self._auth0 = auth0
        self.config = SimpleNamespace(auth0=None, features=SimpleNamespace(auto_view_enabled=False))
        self.set_allowlist(allowlist)
        runtime = SimpleNamespace(host=TENANT_HOST, tenant=TENANT, config=self.config)
        config = self.config

        class _FakeOrchestratorSource:
            def is_orchestrated(self) -> bool:
                return True

            async def get_config(self, _host: str) -> SimpleNamespace:
                return runtime

        class _FakeFactory:
            async def get_service(self, _source: object, _runtime: object) -> SimpleNamespace:
                return SimpleNamespace(config=config)

        monkeypatch.setattr("publisher_v2.web.middleware.get_config_source", lambda: _FakeOrchestratorSource())
        monkeypatch.setattr(
            "publisher_v2.web.middleware._tenant_service_factory", lambda _settings=None: _FakeFactory()
        )

    def set_allowlist(self, emails: list[str]) -> None:
        """What the orchestrator now returns as the tenant's ``auth.allowed_emails``."""
        self.config.auth0 = self._auth0.model_copy(update={"admin_emails": ",".join(emails)})


def _client(host: str = "testserver") -> TestClient:
    from publisher_v2.web.app import app

    client = TestClient(app, base_url=f"http://{host}", raise_server_exceptions=False)
    client.headers.update({"X-Requested-With": "XMLHttpRequest"})
    return client


def _cookie(*, email: str | None, tenant: str | None = TENANT, host: str = TENANT_HOST) -> dict[str, str]:
    return {ADMIN_COOKIE_NAME: mint_admin_cookie_value(tenant=tenant, host=host, email=email)}


def _admin_status(client: TestClient, cookies: dict[str, str] | None) -> bool:
    client.cookies.clear()
    for name, value in (cookies or {}).items():
        client.cookies.set(name, value)
    res = client.get("/api/admin/status")
    assert res.status_code == 200, res.text
    return bool(res.json()["admin"])


def _route_answer(client: TestClient, cookies: dict[str, str] | None) -> tuple[int, Any]:
    client.cookies.clear()
    for name, value in (cookies or {}).items():
        client.cookies.set(name, value)
    res = client.get(ADMIN_ROUTE)
    try:
        body: Any = res.json()
    except ValueError:
        body = res.text
    return res.status_code, body


def _assert_same_as_no_cookie(client: TestClient, cookies: dict[str, str]) -> None:
    without = _route_answer(client, None)
    assert without[0] in (401, 403), f"baseline without a cookie must be refused, got {without}"
    assert _route_answer(client, cookies) == without


@pytest.fixture
def auth0_env(managed_admin_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Real app env with Auth0 configured (``managed_admin_client`` sets it); its client is unused."""
    yield


@pytest.fixture
def orchestrated(auth0_env: None, monkeypatch: pytest.MonkeyPatch) -> Callable[[list[str]], _Orchestrated]:
    return lambda allowlist: _Orchestrated(monkeypatch, allowlist)


def test_removed_email_loses_admin(orchestrated: Callable[[list[str]], _Orchestrated]) -> None:
    """A cookie minted for A stops counting once the tenant's allowlist no longer holds A."""
    tenant = orchestrated([ADMIN_A, ADMIN_B])
    client = _client()
    cookies = _cookie(email=ADMIN_A)

    assert _admin_status(client, cookies) is True, "precondition: A is on the allowlist"

    tenant.set_allowlist([ADMIN_B])

    assert _admin_status(client, cookies) is False
    _assert_same_as_no_cookie(client, cookies)


def test_allowlist_check_ignores_case(orchestrated: Callable[[list[str]], _Orchestrated]) -> None:
    """Case differences between the cookie's email and the allowlist do not matter, either way."""
    tenant = orchestrated(["Admin.A@Example.TEST"])
    client = _client()
    cookies = _cookie(email="ADMIN.a@example.test")

    assert _admin_status(client, cookies) is True

    tenant.set_allowlist(["ADMIN.B@EXAMPLE.TEST"])

    assert _admin_status(client, cookies) is False
    _assert_same_as_no_cookie(client, cookies)


def test_cookie_without_email_is_not_admin(orchestrated: Callable[[list[str]], _Orchestrated]) -> None:
    """A correctly signed and bound cookie with no email claim does not count as admin."""
    orchestrated([ADMIN_A])
    client = _client()
    cookies = _cookie(email=None)

    assert _admin_status(client, cookies) is False
    _assert_same_as_no_cookie(client, cookies)


def test_standalone_env_allowlist_rechecked(auth0_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Standalone: the cookie's email is checked against the environment's allowlist."""
    from publisher_v2.config.source import get_config_source
    from publisher_v2.web.dependencies import get_service

    monkeypatch.setenv("ADMIN_LOGIN_EMAILS", f"{ADMIN_A},{ADMIN_B}")
    get_config_source.cache_clear()
    get_service.cache_clear()
    client = _client()
    cookies = _cookie(email=ADMIN_A, tenant=None, host="testserver")

    assert _admin_status(client, cookies) is True, "precondition: A is on the env allowlist"

    # The operator removes A from the env allowlist (the process picks up the new environment).
    monkeypatch.setenv("ADMIN_LOGIN_EMAILS", ADMIN_B)
    get_config_source.cache_clear()
    get_service.cache_clear()

    assert _admin_status(client, cookies) is False
    _assert_same_as_no_cookie(client, cookies)


def test_half_configured_auth0_is_not_admin(auth0_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Standalone with Auth0 domain and client id but no client credential: a listed email is not admin."""
    from publisher_v2.config.source import get_config_source
    from publisher_v2.web.dependencies import get_service

    monkeypatch.setenv("ADMIN_LOGIN_EMAILS", ADMIN_A)
    monkeypatch.delenv("AUTH0_CLIENT_SECRET", raising=False)
    get_config_source.cache_clear()
    get_service.cache_clear()
    client = _client()
    cookies = _cookie(email=ADMIN_A, tenant=None, host="testserver")

    assert _admin_status(client, cookies) is False
