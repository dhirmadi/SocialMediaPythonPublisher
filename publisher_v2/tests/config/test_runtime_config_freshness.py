"""How long a cached runtime config may stand in for the orchestrator, and when it must not.

- A host the orchestrator answers 404 for (or reports as not bound to publisher_v2) loses its
  cached config: once the negative entry has expired, a later outage does not bring it back.
- During an outage (``OrchestratorUnavailableError``) the cached config is served for at most
  3600 s past its freshness expiry; every such serve logs a WARNING
  ``runtime_config_stale_served`` with the host and the whole-second age past expiry.
- Any other fetch failure (bad payload, ``ConfigurationError``) is never answered from the
  cache: it surfaces as ``OrchestratorUnavailableError`` and is logged by error class only.

Only the orchestrator HTTP boundary is faked (``httpx.MockTransport``); the cache is real and its
clock (``time.time``) is controlled by the test.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest

from publisher_v2.config.orchestrator_client import OrchestratorClient
from publisher_v2.config.source import OrchestratorConfigSource
from publisher_v2.core.exceptions import OrchestratorUnavailableError, TenantNotFoundError

Handler = Callable[[httpx.Request], Awaitable[httpx.Response]]

# The Dropbox app credentials come from the environment (root conftest fixture).
pytestmark = pytest.mark.usefixtures("mock_dropbox_env")

RUNTIME_TTL_SECONDS = 600
NEGATIVE_TTL_SECONDS = 60
STALE_LIMIT_SECONDS = 3600
SOURCE_LOGGER = "publisher_v2.config.source"
STALE_EVENT = "runtime_config_stale_served"
ORCH_URL = "https://orch.test"
ORCH_CALLER_VALUE = "orch-caller-value"
TENANT = "freshtenant"
STORAGE_ROOT = f"/Photos/{TENANT}"
STORAGE_REF = "storage-ref-1"
AI_REF = "ai-ref-1"
CONFIG_VERSION = "cfg-version-1"


class _Clock:
    """Controllable replacement for ``time.time`` (the clock ``RuntimeConfigCache`` reads)."""

    def __init__(self, start: float = 1_800_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    c = _Clock()
    monkeypatch.setattr(time, "time", c)
    return c


def _runtime_payload() -> dict[str, Any]:
    return {
        "schema_version": 2,
        "tenant": TENANT,
        "app_type": "publisher_v2",
        "config_version": CONFIG_VERSION,
        "ttl_seconds": RUNTIME_TTL_SECONDS,
        "config": {
            "features": {
                "publish_enabled": False,
                "analyze_caption_enabled": True,
                "keep_enabled": True,
                "remove_enabled": True,
                "auto_view_enabled": False,
            },
            "storage": {"provider": "dropbox", "credentials_ref": STORAGE_REF, "paths": {"root": STORAGE_ROOT}},
            "publishers": [],
            "ai": {"credentials_ref": AI_REF, "vision_model": "gpt-4o", "caption_model": "gpt-4o-mini"},
            "content": {"archive": True, "debug": False, "hashtag_string": "#x"},
        },
    }


class _Orchestrator:
    """Fake orchestrator HTTP endpoint answering according to a mutable ``mode``."""

    def __init__(self, mode: str = "ok") -> None:
        self.mode = mode
        self.runtime_calls = 0

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/runtime/by-host":
            self.runtime_calls += 1
            payload = _runtime_payload()
            if self.mode == "ok":
                return httpx.Response(200, json=payload)
            if self.mode == "404":
                return httpx.Response(404, json={"error": "not found"})
            if self.mode == "503":
                return httpx.Response(503, json={"error": "unavailable"})
            if self.mode == "unbound":
                payload["app_type"] = "some_other_app"
                return httpx.Response(200, json=payload)
            if self.mode == "invalid_config":
                payload["config"]["features"] = "not-a-mapping"
                return httpx.Response(200, json=payload)
            if self.mode == "unsupported_provider":
                payload["config"]["storage"]["provider"] = "ftp"
                return httpx.Response(200, json=payload)
            if self.mode == "dotdot_path":
                payload["config"]["storage"]["paths"]["archive"] = "../elsewhere"
                return httpx.Response(200, json=payload)
        if request.url.path == "/v1/credentials/resolve":
            return httpx.Response(
                200, json={"provider": "dropbox", "version": "v1", "refresh_token": "rt", "expires_at": None}
            )
        return httpx.Response(500, json={"error": "unexpected"})


def _make_source(handler: Handler, monkeypatch: pytest.MonkeyPatch) -> OrchestratorConfigSource:
    monkeypatch.setenv("ORCHESTRATOR_BASE_URL", ORCH_URL)
    monkeypatch.setenv("ORCHESTRATOR_SERVICE_TOKEN", ORCH_CALLER_VALUE)
    monkeypatch.setenv("ORCHESTRATOR_BASE_DOMAIN", "shibari.photo")
    monkeypatch.setenv("ORCHESTRATOR_PREFER_POST", "true")

    src = OrchestratorConfigSource()
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url=ORCH_URL)
    orch = OrchestratorClient(base_url=ORCH_URL, service_token=ORCH_CALLER_VALUE, prefer_post=True, client=client)

    async def _no_sleep(delay_ms: int) -> None:
        return None

    # Retry backoff on 5xx must not slow the suite down.
    orch._sleep = _no_sleep  # type: ignore[method-assign]
    src._client = orch  # type: ignore[attr-defined]
    return src


def _payload(record: logging.LogRecord) -> dict[str, Any]:
    try:
        payload = json.loads(record.getMessage())
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _stale_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == SOURCE_LOGGER and STALE_EVENT in r.getMessage()]


async def _warm(src: OrchestratorConfigSource, orch: _Orchestrator, host: str) -> None:
    orch.mode = "ok"
    rc = await src.get_config(host)
    assert rc.tenant == TENANT


@pytest.mark.asyncio
async def test_not_found_evicts_cached_config(monkeypatch: pytest.MonkeyPatch, clock: _Clock) -> None:
    """After a 404, an expired negative entry plus an outage must not revive the old config."""
    orch = _Orchestrator()
    src = _make_source(orch, monkeypatch)
    host = "gone.shibari.photo"
    await _warm(src, orch, host)

    clock.advance(RUNTIME_TTL_SECONDS + 1)
    orch.mode = "404"
    with pytest.raises(TenantNotFoundError):
        await src.get_config(host)

    # The negative entry lapses; the orchestrator is now unreachable. Still well inside the stale
    # window, so only eviction on the 404 keeps the old config from being served.
    clock.advance(NEGATIVE_TTL_SECONDS + 1)
    orch.mode = "503"
    with pytest.raises(OrchestratorUnavailableError):
        await src.get_config(host)


@pytest.mark.asyncio
async def test_unbound_host_evicts_cached_config(monkeypatch: pytest.MonkeyPatch, clock: _Clock) -> None:
    """A host reported as not bound to publisher_v2 loses its cached config the same way."""
    orch = _Orchestrator()
    src = _make_source(orch, monkeypatch)
    host = "moved.shibari.photo"
    await _warm(src, orch, host)

    clock.advance(RUNTIME_TTL_SECONDS + 1)
    orch.mode = "unbound"
    with pytest.raises(TenantNotFoundError, match="not bound to publisher_v2"):
        await src.get_config(host)

    clock.advance(NEGATIVE_TTL_SECONDS + 1)
    orch.mode = "503"
    with pytest.raises(OrchestratorUnavailableError):
        await src.get_config(host)


@pytest.mark.asyncio
async def test_unavailable_serves_stale_within_limit_and_logs(
    monkeypatch: pytest.MonkeyPatch, clock: _Clock, caplog: pytest.LogCaptureFixture
) -> None:
    """Inside the window the cached config is served, and each serve logs host and age only."""
    orch = _Orchestrator()
    src = _make_source(orch, monkeypatch)
    host = "outage.shibari.photo"
    await _warm(src, orch, host)

    caplog.set_level(logging.DEBUG, logger=SOURCE_LOGGER)
    orch.mode = "503"

    clock.advance(RUNTIME_TTL_SECONDS + 3000)
    first = await src.get_config(host)
    assert first.tenant == TENANT

    # Exactly at the limit is still "at most 3600 s past expiry".
    clock.advance(STALE_LIMIT_SECONDS - 3000)
    second = await src.get_config(host)
    assert second.tenant == TENANT

    records = _stale_records(caplog)
    assert len(records) == 2, f"expected one {STALE_EVENT} record per stale serve, got {len(records)}"
    for record, expected_age in zip(records, (3000, STALE_LIMIT_SECONDS), strict=True):
        assert record.levelno == logging.WARNING
        payload = _payload(record)
        assert payload.get("message") == STALE_EVENT
        assert payload.get("host") == host
        assert payload.get("stale_age_seconds") == expected_age
        text = record.getMessage()
        for config_value in (STORAGE_ROOT, STORAGE_REF, AI_REF, CONFIG_VERSION, "gpt-4o"):
            assert config_value not in text, f"stale-serve log line carries config content: {config_value!r}"

    assert src._runtime_cache.stats.stale_serve_total == 2  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_unavailable_beyond_limit_serves_nothing(
    monkeypatch: pytest.MonkeyPatch, clock: _Clock, caplog: pytest.LogCaptureFixture
) -> None:
    """Past 3600 s beyond expiry an outage raises and nothing stale is served or logged as served."""
    orch = _Orchestrator()
    src = _make_source(orch, monkeypatch)
    host = "longoutage.shibari.photo"
    await _warm(src, orch, host)

    caplog.set_level(logging.DEBUG, logger=SOURCE_LOGGER)
    orch.mode = "503"
    clock.advance(RUNTIME_TTL_SECONDS + STALE_LIMIT_SECONDS + 1)

    with pytest.raises(OrchestratorUnavailableError):
        await src.get_config(host)

    assert _stale_records(caplog) == []
    assert src._runtime_cache.stats.stale_serve_total == 0  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_other_failures_never_serve_stale(
    monkeypatch: pytest.MonkeyPatch, clock: _Clock, caplog: pytest.LogCaptureFixture
) -> None:
    """Parse, validation and configuration failures surface as unavailable, never as the cached config."""
    orch = _Orchestrator()
    src = _make_source(orch, monkeypatch)
    host = "badpayload.shibari.photo"
    await _warm(src, orch, host)

    caplog.set_level(logging.DEBUG, logger=SOURCE_LOGGER)
    clock.advance(RUNTIME_TTL_SECONDS + 1)

    # mode -> (error class describe_error names, text from the error message that must stay out of logs)
    cases = {
        "invalid_config": ("ValidationError", "not-a-mapping"),
        "unsupported_provider": ("ConfigurationError", "Unsupported storage provider"),
        "dotdot_path": ("ConfigurationError", "which is not allowed"),
    }
    for mode, (error_class, message_text) in cases.items():
        caplog.clear()
        orch.mode = mode
        with pytest.raises(OrchestratorUnavailableError):
            await src.get_config(host)

        assert _stale_records(caplog) == [], f"{mode}: served the cached config"
        source_lines = [r.getMessage() for r in caplog.records if r.name == SOURCE_LOGGER]
        assert any(error_class in line for line in source_lines), (
            f"{mode}: no log line naming {error_class}: {source_lines}"
        )
        assert not any(message_text in line for line in source_lines), f"{mode}: log carries the error message"

    assert src._runtime_cache.stats.stale_serve_total == 0  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_raised_error_carries_no_exception_text(monkeypatch: pytest.MonkeyPatch, clock: _Clock) -> None:
    """The raised ``OrchestratorUnavailableError`` does not repeat the underlying error's message."""
    marker = "zq-marker-7731"
    orch = _Orchestrator()

    async def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/runtime/by-host" and orch.mode == "marker":
            orch.runtime_calls += 1
            payload = _runtime_payload()
            payload["config"]["storage"]["provider"] = marker
            return httpx.Response(200, json=payload)
        return await orch(request)

    src = _make_source(_handler, monkeypatch)

    # With no cached config and with an expired one: the raised error never carries the marker.
    for host, warm in (("coldmarker.shibari.photo", False), ("warmmarker.shibari.photo", True)):
        if warm:
            await _warm(src, orch, host)
            clock.advance(RUNTIME_TTL_SECONDS + 1)
        orch.mode = "marker"
        with pytest.raises(OrchestratorUnavailableError) as excinfo:
            await src.get_config(host)
        assert excinfo.value.__cause__ is not None, "precondition: the payload failed to parse"
        assert marker in str(excinfo.value.__cause__), "precondition: the underlying error names the marker"
        assert marker not in str(excinfo.value)
        assert marker not in repr(excinfo.value)
