"""One ID joins the lines of a request, and each request ends with one ``http_request`` line.

The real app runs over ``httpx.ASGITransport`` (or uvicorn on loopback) with the real services and
workflow, configured by the shared fixtures of ``web/conftest.py``. Fakes sit at the external
clients only: S3, OpenAI, ``telegram.Bot``, SMTP, the identity provider and the config
source. Lines are read from the handlers ``setup_logging`` installs.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import re
import socket
import sys
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from admin_identity import ADMIN_EMAIL
from catalog_fakes import memory_db
from fastapi import FastAPI
from json_lines import configured_root, events, parse_lines
from starlette.routing import Route

from publisher_v2.core.exceptions import OrchestratorUnavailableError, TenantNotFoundError
from publisher_v2.web.app import app
from publisher_v2.web.dependencies import get_request_service

from .conftest import (
    FETLIFE_PUBLISHER,
    IMAGE_FOLDER,
    MANAGED_KEY_PREFIX,
    TELEGRAM_PUBLISHER,
    FakeS3,
    RealAppEnv,
)

MARKER = "ZQXREQMARK"
UUID4 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
#: Logs from inside the fake S3 client, which the app calls on a worker thread.
CLIENT_LOGGER = "fake_s3_client"
REQUEST_LINE_KEYS = {
    "timestamp",
    "level",
    "logger",
    "message",
    "method",
    "route",
    "status",
    "duration_ms",
    "correlation_id",
}

AdminClient = Callable[..., httpx.AsyncClient]


def _request_line(output: str) -> dict[str, Any]:
    """The only ``http_request`` line of ``output``."""
    lines = events(output, "http_request")
    assert len(lines) == 1, f"expected one http_request line, got {len(lines)}: {output[-1500:]}"
    return lines[0]


def _log_from_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make each fake S3 download write a plain line, on the worker thread that runs it."""
    original = FakeS3.get_object
    main = threading.get_ident()

    def _download(self: FakeS3, **kwargs: Any) -> dict[str, Any]:
        assert threading.get_ident() != main, "the client is expected to run on a worker thread"
        logging.getLogger(CLIENT_LOGGER).info("download %s", kwargs["Key"].rsplit(".", 1)[-1])
        return original(self, **kwargs)

    monkeypatch.setattr(FakeS3, "get_object", _download)


def _orchestrated_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave standalone mode; the test patches ``get_config_source`` with its own source."""
    monkeypatch.setenv("ORCHESTRATOR_BASE_URL", "https://orch.example.test")
    monkeypatch.delenv("CONFIG_SOURCE", raising=False)


# --- one ID per request -------------------------------------------------------------------------


@pytest.mark.parametrize("sent", ["req-publish.1", None], ids=["header", "generated"])
async def test_publish_lines_share_the_returned_id(
    monkeypatch: pytest.MonkeyPatch,
    real_app_env: Callable[..., RealAppEnv],
    admin_asgi_client: AdminClient,
    sent: str | None,
) -> None:
    """Every line of a publish, worker threads included, and the history rows carry the returned ID."""
    from sqlalchemy import select

    from publisher_v2.db.models import CaptionHistory

    env = real_app_env(
        publishers=[TELEGRAM_PUBLISHER, FETLIFE_PUBLISHER],
        captions={"telegram": "Rope and a slow evening.", "email": "A slow evening."},
        text_caption="A slow evening.",
    )
    _log_from_client(monkeypatch)
    async with memory_db() as factory:
        monkeypatch.setattr("publisher_v2.db._session_factory", factory)
        _handler, stream = configured_root()

        res = await admin_asgi_client().post(
            "/api/images/img.jpg/publish", headers={"X-Request-ID": sent} if sent else {}
        )

        assert res.status_code == 200, res.text
        assert len(env.sent) == 1, "the workflow published"
        async with factory() as session:
            stored = (await session.execute(select(CaptionHistory.correlation_id))).scalars().all()

    [returned] = res.headers.get_list("x-correlation-id")
    if sent:
        assert returned == sent
    else:
        assert UUID4.fullmatch(returned)
    assert len(stored) == 2
    assert set(stored) == {returned}
    entries = parse_lines(stream.getvalue())
    seen = {(entry["logger"], entry["message"]) for entry in entries}
    assert {
        (CLIENT_LOGGER, "download jpg"),
        ("publisher_v2.workflow", "workflow_timing"),
        ("publisher_v2.publishers.telegram", "publisher_publish"),
        ("publisher_v2.publishers.email", "publisher_publish"),
        ("publisher_v2.web", "web_publish"),
    } <= seen, sorted(seen)
    assert len(events(stream.getvalue(), "http_request")) == 1
    assert [entry for entry in entries if entry.get("correlation_id") != returned] == []


@pytest.mark.parametrize(
    "sent",
    [
        pytest.param("sk" + "-" + "a1" * 12, id="model_key"),
        pytest.param("r8" + "_" + "a1" * 12, id="replicate_key"),
        pytest.param("sl" + "." + "a1" * 55, id="storage_key"),
    ],
)
async def test_key_shaped_request_id_is_replaced(
    managed_real_app: Callable[..., FakeS3], admin_asgi_client: AdminClient, sent: str
) -> None:
    """A header value the redaction would alter is not taken as the ID; a generated one is used."""
    managed_real_app()
    _handler, stream = configured_root()

    res = await admin_asgi_client().get("/api/config/features", headers={"X-Request-ID": sent})

    assert res.status_code == 200
    returned = res.headers["x-correlation-id"]
    assert UUID4.fullmatch(returned), "the header value was returned"
    assert _request_line(stream.getvalue())["correlation_id"] == returned
    assert sent not in stream.getvalue()


@pytest.mark.parametrize("sent", [True, False], ids=["header", "generated"])
async def test_simultaneous_requests_keep_their_own_id(
    monkeypatch: pytest.MonkeyPatch,
    real_app_env: Callable[..., RealAppEnv],
    admin_asgi_client: AdminClient,
    sent: bool,
) -> None:
    """Two requests held inside the storage client at the same moment log under their own IDs."""
    env = real_app_env()
    both_inside = threading.Barrier(2, timeout=5)
    link = FakeS3.generate_presigned_url
    [image] = env.files.values()
    env.s3.objects.clear()
    for name in ("one", "two"):
        env.s3.add(f"{IMAGE_FOLDER.strip('/')}/{name}.jpg", image)

    def _held_link(self: FakeS3, method: str, Params: dict[str, Any], **kwargs: Any) -> str:  # noqa: N803
        both_inside.wait()
        logging.getLogger(CLIENT_LOGGER).info("link %s", Params["Key"].rsplit("/", 1)[1])
        return link(self, method, Params, **kwargs)

    monkeypatch.setattr(FakeS3, "generate_presigned_url", _held_link)
    client = admin_asgi_client()
    _handler, stream = configured_root()

    responses = await asyncio.gather(
        *(
            client.get(f"/api/images/{name}.jpg", headers={"X-Request-ID": f"req-{name}"} if sent else {})
            for name in ("one", "two")
        )
    )

    assert [res.status_code for res in responses] == [200, 200], [res.text for res in responses]
    ids = [res.headers["x-correlation-id"] for res in responses]
    if sent:
        assert ids == ["req-one", "req-two"]
    assert ids[0] != ids[1]
    output = stream.getvalue()
    for name, request_id in zip(("one", "two"), ids, strict=True):
        [line] = events(output, f"link {name}.jpg")
        assert line["correlation_id"] == request_id
    assert sorted(line["correlation_id"] for line in events(output, "http_request")) == sorted(ids)


# --- outside a request ----------------------------------------------------------------------------


@pytest.mark.parametrize("fails", [False, True], ids=["success", "error"])
async def test_cli_run_uses_one_generated_id(
    monkeypatch: pytest.MonkeyPatch,
    real_app_env: Callable[..., RealAppEnv],
    capsys: pytest.CaptureFixture[str],
    fails: bool,
) -> None:
    """All lines of a CLI run's workflow share one generated ID, which is gone once the run ends."""
    from publisher_v2.app import main_async

    env = real_app_env(captions={"telegram": "A slow evening."}, text_caption="A slow evening.")
    _log_from_client(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["app.py"])
    if fails:

        def _failing_download(_self: FakeS3, **_kwargs: Any) -> Any:
            logging.getLogger(CLIENT_LOGGER).info("download fails")
            raise RuntimeError(MARKER)

        monkeypatch.setattr(FakeS3, "get_object", _failing_download)
        with pytest.raises(RuntimeError):
            await main_async()
    else:
        assert await main_async() == 0
        assert len(env.sent) == 1

    entries = parse_lines(capsys.readouterr().err)
    ids = {entry["correlation_id"] for entry in entries if "correlation_id" in entry}
    assert len(ids) == 1, ids
    assert UUID4.fullmatch(next(iter(ids)))
    run = [entry for entry in entries if entry["logger"] in ("publisher_v2.workflow", CLIENT_LOGGER)]
    assert CLIENT_LOGGER in {entry["logger"] for entry in run}, "the worker-thread line was captured"
    assert [entry for entry in run if "correlation_id" not in entry] == []
    if not fails:
        [published] = [entry for entry in entries if entry["message"] == "publisher_publish"]
        assert published["correlation_id"] in ids

    from publisher_v2.utils.logging import current_correlation_id

    assert current_correlation_id() is None


async def test_catalog_sync_does_not_carry_the_request_id(monkeypatch: pytest.MonkeyPatch, library_upload: Any) -> None:
    """The background sync an upload starts logs without that upload's ID."""
    from publisher_v2.services.catalog_sync import CatalogSyncScheduler

    monkeypatch.setenv("CATALOG_SYNC_ON_UPLOAD", "true")
    monkeypatch.setattr("publisher_v2.db._session_factory", None)
    scheduler = CatalogSyncScheduler(0)
    monkeypatch.setattr(app.state, "catalog_sync", scheduler, raising=False)
    _handler, stream = configured_root()

    res = await library_upload.post(
        library_upload.body(library_upload.png(8, 8), filename="new.png"), headers={"X-Request-ID": "req-upload"}
    )
    await asyncio.wait_for(scheduler.wait_idle(), timeout=5)

    assert res.status_code == 200, res.text
    # No database here, so the sync ends with this line; it is written by the background task.
    [skipped] = events(stream.getvalue(), "catalog_sync_skipped")
    assert res.headers.get("x-correlation-id") == "req-upload"
    assert _request_line(stream.getvalue())["correlation_id"] == "req-upload"
    assert "correlation_id" not in skipped


async def _line_from_task(stream: io.StringIO, event: str) -> dict[str, Any]:
    """The first ``event`` line, once a background task has written it."""
    for _ in range(1000):
        if lines := events(stream.getvalue(), event):
            return lines[0]
        await asyncio.sleep(0.005)
    raise AssertionError(f"no {event} line was written: {stream.getvalue()!r}")


@pytest.mark.parametrize("task", ["usage_drainer", "storage_ops_drain", "storage_ops_periodic"])
async def test_meter_tasks_do_not_carry_the_request_id(monkeypatch: pytest.MonkeyPatch, task: str) -> None:
    """A meter's background task, started while a request ID is set, logs without that ID."""
    from publisher_v2.core.models import AIUsage
    from publisher_v2.services.storage_ops_meter import StorageOpsMeter
    from publisher_v2.services.usage_meter import UsageMeter
    from publisher_v2.utils.logging import correlation_id_var

    monkeypatch.setattr("publisher_v2.services.storage_ops_meter.FLUSH_INTERVAL_SECONDS", 0.01)
    client = AsyncMock()
    storage = MagicMock()
    storage.drain_ops_count.return_value = 3
    meter: UsageMeter | StorageOpsMeter
    _handler, stream = configured_root()

    var_token = correlation_id_var.set("req-meter")
    try:
        logging.getLogger(CLIENT_LOGGER).info("in the request")
        if task == "usage_drainer":
            # The drainer only logs when a post fails.
            client.post_usage.side_effect = RuntimeError(MARKER)
            meter = UsageMeter(client=client, tenant_id="tenant-a")
            await meter.emit(AIUsage(response_id="r1", total_tokens=5, prompt_tokens=3, completion_tokens=2))
            event = "usage_metering_failed"
        else:
            meter = StorageOpsMeter(client=client, tenant_id="tenant-a", storage=storage)
            if task == "storage_ops_drain":
                await meter.flush()
                event = "storage_ops_flush_ok"
            else:
                meter.start_periodic_flush()
                # Written by ``flush``, which nothing but the periodic task calls here.
                event = "storage_ops_flush_attempt"
    finally:
        correlation_id_var.reset(var_token)

    try:
        line = await _line_from_task(stream, event)
    finally:
        await meter.aclose()

    [in_request] = events(stream.getvalue(), "in the request")
    assert in_request["correlation_id"] == "req-meter"
    assert "correlation_id" not in line


# --- the request line -------------------------------------------------------------------------------

BIG_BODY = b"x" * (1024 * 1024 + 1)
PUBLISH_ROUTE = "/api/images/{filename}/publish"


@pytest.mark.parametrize(
    ("method", "path", "options", "status", "route"),
    [
        pytest.param("GET", "/api/config/features", {}, 200, "/api/config/features", id="200"),
        pytest.param("POST", "/api/images/pic.jpg/publish", {"admin": False}, 401, PUBLISH_ROUTE, id="401"),
        pytest.param("POST", "/api/images/pic.jpg/publish", {"xrw": ""}, 403, PUBLISH_ROUTE, id="403_before_routing"),
        pytest.param("GET", "/wp-login.php", {}, 404, "unmatched", id="404_unmatched"),
        pytest.param("GET", "/api/images/pic.jpg/publish", {}, 405, PUBLISH_ROUTE, id="405"),
        pytest.param("POST", "/api/images/pic.jpg/publish", {"content": BIG_BODY}, 413, PUBLISH_ROUTE, id="413"),
        pytest.param(
            "DELETE", "/api/images/pic.jpg/publish", {"content": BIG_BODY}, 413, PUBLISH_ROUTE, id="413_wrong_method"
        ),
        pytest.param("GET", "/api/images/list", {"unknown_host": True}, 404, "/api/images/list", id="unknown_host"),
        pytest.param("GET", "/api/library/objects", {}, 200, "/api/library/objects", id="library"),
        pytest.param(
            "POST",
            "/api/library/objects/pic.jpg/move",
            {"content": BIG_BODY},
            413,
            "/api/library/objects/{filename}/move",
            id="library_413",
        ),
    ],
)
async def test_one_request_line_per_request(
    monkeypatch: pytest.MonkeyPatch,
    managed_real_app: Callable[..., FakeS3],
    admin_asgi_client: AdminClient,
    method: str,
    path: str,
    options: dict[str, Any],
    status: int,
    route: str,
) -> None:
    """Any request, also one refused before routing, ends with one line and returns its ID."""
    managed_real_app(objects=[f"{MANAGED_KEY_PREFIX}/pic.jpg"])
    source = AsyncMock()
    source.get_config.side_effect = TenantNotFoundError("nope")
    if options.get("unknown_host"):
        _orchestrated_mode(monkeypatch)
    headers = {"X-Request-ID": "req-line"}
    if "xrw" in options:
        headers["X-Requested-With"] = options["xrw"]
    client = admin_asgi_client(admin=options.get("admin", True))
    _handler, stream = configured_root()

    with patch("publisher_v2.web.middleware.get_config_source", return_value=source):
        res = await client.request(method, path, headers=headers, content=options.get("content"))

    assert res.status_code == status, res.text
    assert source.get_config.await_count == (1 if options.get("unknown_host") else 0)
    line = _request_line(stream.getvalue())
    assert set(line) == REQUEST_LINE_KEYS
    assert (line["level"], line["method"], line["route"], line["status"]) == ("INFO", method, route, status)
    assert type(line["duration_ms"]) is int and 0 <= line["duration_ms"] < 60_000
    assert line["correlation_id"] == "req-line"
    assert res.headers.get_list("x-correlation-id") == ["req-line"]


async def test_unknown_method_is_logged_as_other(
    managed_real_app: Callable[..., FakeS3], admin_asgi_client: AdminClient
) -> None:
    """The method is free text on the wire: only known HTTP methods are written as they are."""
    managed_real_app()
    client = admin_asgi_client()

    # FastAPI answers HEAD on a GET route since 0.170.0; the others have no handler here.
    for method, logged, status in (
        ("OPTIONS", "OPTIONS", 405),
        ("HEAD", "HEAD", 200),
        ("PATCH", "PATCH", 405),
        (MARKER, "OTHER", 405),
    ):
        _handler, stream = configured_root()
        res = await client.request(method, "/api/config/features")
        assert res.status_code == status, method
        line = _request_line(stream.getvalue())
        assert (line["method"], line["status"]) == (logged, status)
        assert line["route"] == "/api/config/features"
        assert MARKER not in json.dumps(line)


class _BrokenRoute(Route):
    """A route that cannot be matched."""

    def matches(self, scope: Any) -> Any:
        raise LookupError(MARKER)


@pytest.mark.parametrize(
    ("outcome", "status"),
    [
        pytest.param(None, 418, id="answered"),
        pytest.param(RuntimeError, 500, id="error"),
        pytest.param(asyncio.CancelledError, None, id="cancelled"),
    ],
)
async def test_route_lookup_failure_keeps_the_request_line(
    outcome: type[BaseException] | None, status: int | None
) -> None:
    """When no template can be found the line says ``unmatched``, and the request ends as it would have."""
    from publisher_v2.web.middleware_request_log import RequestLogMiddleware

    original = outcome("original") if outcome is not None else None

    async def _inner(_scope: Any, _receive: Any, send: Any) -> None:
        if original is not None:
            raise original
        await send({"type": "http.response.start", "status": 418, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def _receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    sent: list[Any] = []

    async def _send(message: Any) -> None:
        sent.append(message["type"])

    broken = FastAPI()
    broken.router.routes[:] = [_BrokenRoute("/x", endpoint=_inner)]
    scope = {**_publish_scope(), "app": broken}
    _handler, stream = configured_root()

    raised: BaseException | None = None
    try:
        await RequestLogMiddleware(_inner)(scope, _receive, _send)
    except BaseException as exc:
        raised = exc

    assert raised is original
    assert sent == ([] if original else ["http.response.start", "http.response.body"])
    line = _request_line(stream.getvalue())
    assert set(line) == REQUEST_LINE_KEYS
    assert (line["route"], line["status"], line["correlation_id"]) == ("unmatched", status, "req-gone")
    assert MARKER not in stream.getvalue()


@pytest.mark.parametrize(
    ("path", "route"),
    [
        pytest.param(f"/api/images/{MARKER}.jpg", "/api/images/{filename}", id="file_name"),
        pytest.param(f"/{MARKER}/{MARKER}.php", "unmatched", id="unmatched"),
    ],
)
async def test_request_line_holds_no_path_query_or_address(
    managed_real_app: Callable[..., FakeS3], path: str, route: str
) -> None:
    """The line names the route template; path, query string and client address stay out."""
    from publisher_v2.web.auth import ADMIN_COOKIE_NAME, mint_admin_cookie_value

    managed_real_app()
    transport = httpx.ASGITransport(app=app, client=("203.0.113.9", 4711))
    cookies = {ADMIN_COOKIE_NAME: mint_admin_cookie_value(host="testserver", email=ADMIN_EMAIL)}
    _handler, stream = configured_root()

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver", cookies=cookies) as client:
        res = await client.get(
            path, params={"q": MARKER}, headers={"X-Forwarded-For": "198.51.100.7", "User-Agent": MARKER}
        )

    assert res.status_code == 404
    line = _request_line(stream.getvalue())
    assert set(line) == REQUEST_LINE_KEYS
    assert (line["route"], line["status"]) == (route, 404)
    text = json.dumps(line)
    for absent in (MARKER, "203.0.113.9", "198.51.100.7"):
        assert absent not in text


def _publish_scope() -> dict[str, Any]:
    from publisher_v2.web.auth import ADMIN_COOKIE_NAME, mint_admin_cookie_value

    cookie = mint_admin_cookie_value(host="testserver", email=ADMIN_EMAIL)
    headers = {
        "host": "testserver",
        "cookie": f"{ADMIN_COOKIE_NAME}={cookie}",
        "origin": "http://testserver",
        "x-requested-with": "XMLHttpRequest",
        "content-type": "application/json",
        "x-request-id": "req-gone",
    }
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/images/pic.jpg/publish",
        "raw_path": b"/api/images/pic.jpg/publish",
        "query_string": b"",
        "root_path": "",
        "headers": [(name.encode(), value.encode()) for name, value in headers.items()],
        "client": ("127.0.0.1", 1),
        "server": ("testserver", 80),
        "state": {},
    }


async def test_cancelled_request_is_logged_without_status(managed_real_app: Callable[..., FakeS3]) -> None:
    """A request cancelled while its body is awaited is logged once with ``status`` null; a disconnect once too."""
    managed_real_app()
    _handler, stream = configured_root()
    waiting = asyncio.Event()
    sent: list[dict[str, Any]] = []

    async def _never_sends_the_body() -> dict[str, Any]:
        waiting.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async def _send(message: Any) -> None:
        sent.append(message)

    request = asyncio.create_task(app(_publish_scope(), _never_sends_the_body, _send))
    await asyncio.wait_for(waiting.wait(), timeout=5)
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request

    assert sent == []
    line = _request_line(stream.getvalue())
    assert set(line) == REQUEST_LINE_KEYS
    assert line["status"] is None
    assert (line["method"], line["route"], line["correlation_id"]) == ("POST", PUBLISH_ROUTE, "req-gone")

    # Cancelled once the response has started: the 200 already sent is not the outcome.
    _handler, stream = configured_root()
    sending = asyncio.Event()
    started: list[int] = []

    async def _stuck_send(message: Any) -> None:
        if message["type"] == "http.response.start":
            started.append(message["status"])
            return
        sending.set()
        await asyncio.Event().wait()

    async def _no_body() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    path = "/api/config/features"
    scope = {**_publish_scope(), "method": "GET", "path": path, "raw_path": path.encode()}
    request = asyncio.create_task(app(scope, _no_body, _stuck_send))
    await asyncio.wait_for(sending.wait(), timeout=5)
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request

    assert started == [200]
    line = _request_line(stream.getvalue())
    assert (line["route"], line["status"]) == (path, None)

    # A client that goes away: whatever the app makes of it, there is one line for the request.
    _handler, stream = configured_root()

    async def _disconnected() -> dict[str, Any]:
        return {"type": "http.disconnect"}

    raised = False
    try:
        await app(_publish_scope(), _disconnected, _send)
    except Exception:
        raised = True

    line = _request_line(stream.getvalue())
    answered = [message["status"] for message in sent if message["type"] == "http.response.start"]
    assert line["status"] == (answered[0] if answered else 500 if raised else None)
    assert line["route"] == PUBLISH_ROUTE


async def test_successful_health_check_is_not_logged(
    monkeypatch: pytest.MonkeyPatch, managed_real_app: Callable[..., FakeS3], admin_asgi_client: AdminClient
) -> None:
    """A passing health check leaves no request line; a failing one does."""
    managed_real_app()
    client = admin_asgi_client(admin=False)
    _handler, stream = configured_root()

    for path in ("/health/live", "/health/ready", "/health"):
        assert (await client.get(path)).status_code == 200, path
    _orchestrated_mode(monkeypatch)
    source = AsyncMock()
    source.check_connectivity.side_effect = OrchestratorUnavailableError("down")
    with patch("publisher_v2.web.app.get_config_source", return_value=source):
        failing = await client.get("/health/ready")

    assert failing.status_code == 503
    line = _request_line(stream.getvalue())
    assert (line["route"], line["status"]) == ("/health/ready", 503)


# --- uvicorn on loopback ----------------------------------------------------------------------------


@contextlib.contextmanager
def _served() -> Iterator[str]:
    """The app under uvicorn with its default log config, on a free loopback port; yields the base URL."""
    import uvicorn

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        # Listening before uvicorn starts queues the first connection until the app is up.
        sock.listen()
        server = uvicorn.Server(uvicorn.Config(app, lifespan="on"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        port = sock.getsockname()[1]
        thread.start()
        try:
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive(), "uvicorn did not stop"


def _app_lines(err: str) -> list[dict[str, Any]]:
    """The lines from the first one after ``setup_logging`` on (uvicorn writes text before that)."""
    lines = err.splitlines(keepends=True)
    start = next((i for i, line in enumerate(lines) if "web_server_start" in line), None)
    assert start is not None, f"startup was not captured: {err[-600:]}"
    return parse_lines("".join(lines[start:]))


def test_uvicorn_access_line_is_not_written(
    real_app_env: Callable[..., RealAppEnv], capsys: pytest.CaptureFixture[str]
) -> None:
    """Under uvicorn the ``http_request`` line is the only one per request."""
    real_app_env()

    with _served() as base_url:
        assert httpx.get(f"{base_url}/api/config/features?q={MARKER}", timeout=10).status_code == 200

    captured = capsys.readouterr()
    # uvicorn's access handler writes to stdout.
    assert "HTTP/1.1" not in captured.out + captured.err
    entries = _app_lines(captured.err)
    [line] = [entry for entry in entries if entry["message"] == "http_request"]
    assert (line["route"], line["status"]) == ("/api/config/features", 200)
    assert MARKER not in captured.out + captured.err
    assert "uvicorn.access" not in {entry["logger"] for entry in entries}


def _break_listing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail when the app reads a listing page, where the real client sends its request."""

    def _fail(_self: FakeS3, _prefix: str, _delimiter: str | None) -> Any:
        raise RuntimeError(f"listing failed {MARKER}")

    monkeypatch.setattr(FakeS3, "_page", _fail)


async def test_mapped_500_line_has_a_traceback(
    monkeypatch: pytest.MonkeyPatch, real_app_env: Callable[..., RealAppEnv], admin_asgi_client: AdminClient
) -> None:
    """An unexpected error answered by the route's own 500 logs one ERROR line with the traceback."""
    real_app_env()
    _break_listing(monkeypatch)
    _handler, stream = configured_root()

    res = await admin_asgi_client().get("/api/images/random", headers={"X-Request-ID": "req-mapped"})

    assert res.status_code == 500
    assert res.json() == {"detail": "Internal error (ref req-mapped)"}
    output = stream.getvalue()
    assert MARKER not in output
    [line] = [entry for entry in parse_lines(output) if entry["level"] == "ERROR"]
    assert line["message"] == "web_random_image_error"
    assert (line["error"], line["error_type"]) == ("RuntimeError", "RuntimeError")
    assert line["correlation_id"] == "req-mapped"
    assert "RuntimeError" in line["traceback"].splitlines()
    assert "in get_random_image" in line["traceback"]
    assert [entry for entry in parse_lines(output) if "traceback" in entry] == [line]

    # An expected refusal is not an error: no traceback.
    _handler, stream = configured_root()
    empty = {"Contents": [], "CommonPrefixes": [], "IsTruncated": False}
    monkeypatch.setattr(FakeS3, "_page", lambda _self, _prefix, _delimiter: empty)
    missing = await admin_asgi_client().get("/api/images/random")
    assert missing.status_code == 404
    assert _request_line(stream.getvalue())["status"] == 404
    assert [entry for entry in parse_lines(stream.getvalue()) if "traceback" in entry] == []


def test_unhandled_error_writes_one_traceback_line_with_the_id(
    monkeypatch: pytest.MonkeyPatch, real_app_env: Callable[..., RealAppEnv], capsys: pytest.CaptureFixture[str]
) -> None:
    """An error no route maps gives uvicorn's one traceback line, under the request's ID.

    PUB-110 AC5 gave ``/api/images/list``, used here before, the error mapping. The error now comes from
    looking up the tenant's service, which happens before any route's own handling.
    """
    real_app_env()

    def _no_service() -> Any:
        raise RuntimeError(f"service lookup failed {MARKER}")

    monkeypatch.setitem(app.dependency_overrides, get_request_service, _no_service)

    with _served() as base_url:
        res = httpx.get(f"{base_url}/api/config/features", headers={"X-Request-ID": "req-unhandled"}, timeout=10)

    assert (res.status_code, res.text) == (500, "Internal Server Error")
    captured = capsys.readouterr()
    assert MARKER not in captured.out + captured.err
    entries = _app_lines(captured.err)
    [line] = [entry for entry in entries if "traceback" in entry]
    assert (line["level"], line["logger"]) == ("ERROR", "uvicorn.error")
    assert line["message"].startswith("Exception in ASGI application")
    assert line["correlation_id"] == "req-unhandled"
    assert "RuntimeError" in line["traceback"].splitlines()
    [request_line] = [entry for entry in entries if entry["message"] == "http_request"]
    assert (request_line["route"], request_line["status"]) == ("/api/config/features", 500)
    assert request_line["correlation_id"] == "req-unhandled"


# --- login events -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("event", "email", "verified", "masked"),
    [
        pytest.param("auth_login_success", ADMIN_EMAIL, True, "a***@example.test", id="success"),
        pytest.param("auth_access_denied", "stranger@elsewhere.example", True, "s***@elsewhere.example", id="denied"),
        pytest.param("auth_callback_unverified_email", ADMIN_EMAIL, False, "a***@example.test", id="unverified"),
    ],
)
async def test_login_events_mask_the_email(
    real_app_env: Callable[..., RealAppEnv],
    admin_asgi_client: AdminClient,
    event: str,
    email: str,
    verified: bool,
    masked: str,
) -> None:
    """Login lines hold the masked address only; the session cookie keeps the real one."""
    from publisher_v2.web.auth import ADMIN_COOKIE_NAME, _load_admin_cookie

    real_app_env()
    _handler, stream = configured_root()
    with patch("publisher_v2.web.routers.auth.oauth") as oauth:
        oauth._registry = {"auth0": True}
        oauth.auth0 = AsyncMock()
        oauth.auth0.authorize_access_token.return_value = {"userinfo": {"email": email, "email_verified": verified}}
        res = await admin_asgi_client(admin=False).get("/auth/callback?code=c&state=s")

    assert res.status_code == 303
    cookie = _load_admin_cookie(res.cookies.get(ADMIN_COOKIE_NAME))
    if event == "auth_login_success":
        assert cookie is not None and cookie["email"] == email
    else:
        assert cookie is None
    output = stream.getvalue()
    assert event in output
    assert email not in output
    [line] = events(output, event)
    assert line["email"] == masked


async def _callback(client: httpx.AsyncClient, params: dict[str, str], failure: Exception | None = None) -> Any:
    with patch("publisher_v2.web.routers.auth.oauth") as oauth:
        oauth._registry = {"auth0": True}
        oauth.auth0 = AsyncMock()
        oauth.auth0.authorize_access_token.side_effect = failure
        return await client.get("/auth/callback", params=params)


async def test_callback_error_text_masks_addresses(
    real_app_env: Callable[..., RealAppEnv], admin_asgi_client: AdminClient
) -> None:
    """Addresses in the provider's description are masked before it is cut to 200 characters."""
    real_app_env()
    client = admin_asgi_client(admin=False)
    address = "stranger@elsewhere.example"
    masked = "s***@elsewhere.example"
    filler = "x" * 190
    cases = {
        "user stranger@elsewhere.example (Second.User+tag@Mail-1.example) refused": (
            "user s***@elsewhere.example (S***@Mail-1.example) refused"
        ),
        f"<{address}>,{address}": f"<{masked}>,{masked}",
        # Cut first, the address would lose its domain and no longer be recognised.
        f"{filler} {address}": f"{filler} {masked}"[:200],
        "no address @ all": "no address @ all",
    }

    for description, expected in cases.items():
        _handler, stream = configured_root()
        res = await _callback(client, {"error": "access_denied", "error_description": description})
        assert res.status_code == 303
        assert res.headers["location"] == "/?auth_error=access_denied"
        [line] = events(stream.getvalue(), "auth_callback_error")
        assert line["desc"] == expected
        assert "stranger" not in stream.getvalue()

    # A local part longer than an address allows is still masked from its start.
    for length in (65, 100, 600):
        local = ("qz7" * length)[:length]
        _handler, stream = configured_root()
        await _callback(client, {"error": "access_denied", "error_description": f"user {local}@elsewhere.example no"})
        [line] = events(stream.getvalue(), "auth_callback_error")
        assert line["desc"].startswith("user ")
        assert "qz7" not in stream.getvalue(), f"{length} characters: {line['desc']}"

    for description in ("a" * 60_000, "a." * 30_000, "a@" * 14_000):
        start = time.perf_counter()
        await _callback(client, {"error": "access_denied", "error_description": description})
        elapsed = time.perf_counter() - start
        assert elapsed < 1, f"{len(description)} characters took {elapsed:.2f}s"


async def test_callback_exception_line_has_a_traceback(
    real_app_env: Callable[..., RealAppEnv], admin_asgi_client: AdminClient
) -> None:
    """A failing callback still redirects, and its one ERROR line has the traceback."""
    real_app_env()
    _handler, stream = configured_root()

    res = await _callback(admin_asgi_client(admin=False), {"code": "c", "state": "s"}, RuntimeError(MARKER))

    assert res.status_code == 303
    assert res.headers["location"] == "/?auth_error=callback_failed"
    output = stream.getvalue()
    assert MARKER not in output
    [line] = [entry for entry in parse_lines(output) if entry["level"] == "ERROR"]
    assert (line["message"], line["error"]) == ("auth_callback_exception", "RuntimeError")
    assert "RuntimeError" in line["traceback"].splitlines()
    assert "in callback" in line["traceback"]
