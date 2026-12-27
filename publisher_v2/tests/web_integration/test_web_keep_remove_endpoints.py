from __future__ import annotations

import pytest
from admin_identity import ADMIN_EMAIL
from fastapi.testclient import TestClient

from publisher_v2.web.app import app
from publisher_v2.web.auth import ADMIN_COOKIE_NAME, mint_admin_cookie_value


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, env_first_config: None) -> TestClient:
    # #137: Auth0 is the only admin login; there is no password to set.
    monkeypatch.setenv("AUTH0_DOMAIN", "test.auth0.com")
    monkeypatch.setenv("AUTH0_CLIENT_ID", "cid")
    monkeypatch.setenv("ADMIN_LOGIN_EMAILS", ADMIN_EMAIL)
    monkeypatch.setenv("AUTH0_CLIENT_SECRET", "sec")
    # Disable secure cookies for test client (uses HTTP, not HTTPS)
    monkeypatch.setenv("WEB_SECURE_COOKIES", "false")
    return TestClient(app)


_CSRF = {"X-Requested-With": "XMLHttpRequest"}


def test_keep_remove_endpoint_success_flow(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    # Become admin (#137: Auth0 is the only login; Auth0-mode cookie stands in for its callback)
    client.cookies.set(ADMIN_COOKIE_NAME, mint_admin_cookie_value(host="testserver", mode="auth0", email=ADMIN_EMAIL))
    assert client.get("/api/admin/status").json()["admin"] is True

    # Mock orchestrator methods to avoid real storage calls
    from publisher_v2.web.app import get_service

    svc = get_service()
    # #91 (SEC-11): filename ops validate against the image listing —
    # stub it so no real storage call happens.
    from unittest.mock import AsyncMock as _AsyncMock

    monkeypatch.setattr(svc.storage, "list_images_with_hashes", _AsyncMock(return_value=[("test.jpg", "")]))

    kept: list[str] = []
    removed: list[str] = []

    async def _fake_keep(filename: str, *, preview_mode: bool = False, dry_run: bool = False) -> None:
        kept.append(filename)

    async def _fake_remove(filename: str, *, preview_mode: bool = False, dry_run: bool = False) -> None:
        removed.append(filename)

    monkeypatch.setattr(svc.orchestrator, "keep_image", _fake_keep)
    monkeypatch.setattr(svc.orchestrator, "remove_image", _fake_remove)
    svc.config.features.keep_enabled = True
    svc.config.features.remove_enabled = True

    # Keep
    res = client.post("/api/images/test.jpg/keep", headers=_CSRF)
    assert res.status_code == 200, res.text
    assert (kept, removed) == (["test.jpg"], [])

    # Remove
    res = client.post("/api/images/test.jpg/remove", headers=_CSRF)
    assert res.status_code == 200, res.text
    assert (kept, removed) == (["test.jpg"], ["test.jpg"])
