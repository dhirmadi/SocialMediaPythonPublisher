"""PUB-097 (#364): the tenant middleware resolves the tenant only for requests that match a route.

Scanner traffic (``GET /.env``) used to trigger an orchestrator runtime lookup before routing
404'd it, which wakes the orchestrator's Eco dyno. Only the orchestrator-backed config source
(an external service) is faked here; the real app, middleware stack and route table are used.
"""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from publisher_v2.core.exceptions import OrchestratorUnavailableError, TenantNotFoundError

HOST = "t1.example.test"


@pytest.fixture
def source(monkeypatch: pytest.MonkeyPatch) -> Iterator[AsyncMock]:
    """A config source that fails every lookup with tenant-not-found, so no route ever runs."""
    monkeypatch.setenv("WEB_SESSION_SECRET", "test-secret")
    monkeypatch.setenv("ORCHESTRATOR_BASE_URL", "https://orch.example.test")
    monkeypatch.delenv("CONFIG_SOURCE", raising=False)
    fake = AsyncMock()
    fake.get_config.side_effect = TenantNotFoundError("nope")
    with patch("publisher_v2.web.middleware.get_config_source", return_value=fake):
        yield fake


@pytest.fixture
def client(source: AsyncMock) -> TestClient:
    from publisher_v2.web.app import app

    return TestClient(app, follow_redirects=False)


@pytest.mark.parametrize(
    ("path", "status"),
    [
        # Scanner paths match no route: the router 404s them (AC1).
        ("/.env", 404),
        ("/wp-admin/phpinfo.php", 404),
        # Health probes stay exempt, as before PUB-097 (AC6).
        ("/health", 200),
        ("/health/live", 200),
    ],
)
def test_exempt_paths_skip_orchestrator_lookup(client: TestClient, source: AsyncMock, path: str, status: int) -> None:
    res = client.get(path, headers={"Host": HOST})

    assert res.status_code == status
    source.get_config.assert_not_called()


def test_wrong_method_skips_orchestrator_lookup(client: TestClient, source: AsyncMock) -> None:
    res = client.post("/", headers={"Host": HOST})

    assert res.status_code == 405
    source.get_config.assert_not_called()


@pytest.mark.parametrize("path", ["/", "/api/images/list", "/auth/login"])
def test_routed_paths_resolve_tenant(client: TestClient, source: AsyncMock, path: str) -> None:
    res = client.get(path, headers={"Host": HOST})

    # The fake source fails every lookup, so the request stops at the tenant 404, not in the route.
    assert res.status_code == 404
    assert res.json() == {"error": "Not found"}
    source.get_config.assert_awaited_once_with(HOST)


@pytest.mark.parametrize("path", ["/", "/api/images/list", "/auth/login"])
def test_head_on_a_get_route_resolves_tenant(client: TestClient, source: AsyncMock, path: str) -> None:
    """FastAPI runs the GET handler for HEAD (0.170.0), so it needs the tenant exactly as GET does.

    Without the lookup the handler would fall back to the standalone service and login policy.
    """
    res = client.head(path, headers={"Host": HOST})

    assert res.status_code == 404
    source.get_config.assert_awaited_once_with(HOST)


@pytest.mark.parametrize(("path", "status"), [("/.env", 404), ("/api/library/upload", 405), ("/health/live", 200)])
def test_head_without_a_get_route_skips_orchestrator_lookup(
    client: TestClient, source: AsyncMock, path: str, status: int
) -> None:
    res = client.head(path, headers={"Host": HOST})

    assert res.status_code == status
    source.get_config.assert_not_called()


def test_routed_unknown_host_returns_tenant_404(client: TestClient, source: AsyncMock) -> None:
    res = client.get("/api/images/list", headers={"Host": "unknown.example.test"})

    assert res.status_code == 404
    assert res.json() == {"error": "Not found"}
    source.get_config.assert_awaited_once_with("unknown.example.test")


def test_routed_orchestrator_unavailable_returns_503(client: TestClient, source: AsyncMock) -> None:
    source.get_config.side_effect = OrchestratorUnavailableError("down")

    res = client.get("/api/images/list", headers={"Host": HOST})

    assert res.status_code == 503
    assert res.json() == {"error": "Service unavailable"}
