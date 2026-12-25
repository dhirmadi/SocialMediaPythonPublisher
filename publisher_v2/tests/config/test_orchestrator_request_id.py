"""The config source sends the current request ID with each orchestrator call.

Only the orchestrator's HTTP API is faked. The source comes from the builder of
``test_orchestrator_negative_cache``, so both files run it on the same configuration.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from unittest.mock import patch

import httpx
import pytest
from caption_pipeline_fakes import managed_credential_reply
from test_orchestrator_negative_cache import _make_source, _valid_runtime_payload

UUID4 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
RUNTIME, CREDENTIALS = "/v1/runtime/by-host", "/v1/credentials/resolve"


class _Api:
    """Answers runtime and credential calls; records each call's path and ``X-Request-Id``."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.url.path, request.headers.get("X-Request-Id", "")))
        if request.url.path == RUNTIME:
            return httpx.Response(200, json=_valid_runtime_payload())
        return httpx.Response(200, json=managed_credential_reply())


@pytest.mark.parametrize("current", ["req-orch.1", None], ids=["current_id", "no_id"])
async def test_orchestrator_calls_carry_the_request_id(monkeypatch: pytest.MonkeyPatch, current: str | None) -> None:
    """Runtime lookup, credential resolution and readiness probe send the current ID, else a fresh UUID."""
    api = _Api()
    source = _make_source(api, monkeypatch)

    async def _all_three_calls() -> None:
        await source.get_config("xxx.shibari.photo")
        await source.check_connectivity()

    if current is None:
        await _all_three_calls()
    else:
        from publisher_v2.utils.logging import correlation_id_var

        token = correlation_id_var.set(current)
        try:
            await _all_three_calls()
        finally:
            correlation_id_var.reset(token)

    paths = [path for path, _id in api.calls]
    assert paths[0] == paths[-1] == RUNTIME, paths
    assert len(paths) >= 3 and set(paths[1:-1]) == {CREDENTIALS}, paths
    ids = [request_id for _path, request_id in api.calls]
    if current is None:
        assert all(UUID4.fullmatch(request_id) for request_id in ids), ids
        assert len(set(ids)) == len(ids), "each call gets its own ID"
    else:
        assert set(ids) == {current}


@pytest.fixture
def _fresh_tenant_factory() -> Iterator[None]:
    """Keep the process-wide tenant service factory out of the neighbouring tests."""
    from publisher_v2.web.middleware import reset_tenant_service_factory

    reset_tenant_service_factory()
    yield
    reset_tenant_service_factory()


async def test_incoming_request_id_reaches_the_orchestrator(
    monkeypatch: pytest.MonkeyPatch, _fresh_tenant_factory: None
) -> None:
    """The ``X-Request-ID`` of a web request is sent with the runtime lookup and the credential call."""
    from publisher_v2.web.app import app

    api = _Api()
    source = _make_source(api, monkeypatch)
    with patch("publisher_v2.web.middleware.get_config_source", return_value=source):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://xxx.shibari.photo") as client:
            res = await client.get("/api/config/features", headers={"X-Request-ID": "req-chain"})

    assert res.status_code == 200, res.text
    assert res.headers["x-correlation-id"] == "req-chain"
    assert {path for path, _id in api.calls} == {RUNTIME, CREDENTIALS}
    assert {request_id for _path, request_id in api.calls} == {"req-chain"}
