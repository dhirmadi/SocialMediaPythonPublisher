"""PUB-093: the web lifespan sizes the event loop's default thread pool from ``WEB_IO_THREADS``.

Every store read is a blocking boto3 call run through ``asyncio.to_thread``; left alone, the
pool is ``min(32, cpu + 4)`` (12 threads on the production Eco dyno). These tests pin the
``install_io_executor`` helper, where the lifespan calls it, its startup log line, and that the
pool outlives the lifespan's own shutdown block.

Every test runs on pytest-asyncio's function-scoped loop (or a loop it builds itself), so an
installed executor dies with the test; none is installed on a module- or session-scoped loop.
The helper module is imported inside each test so that, before it exists, only these tests fail.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from unittest.mock import patch

import pytest


def _thread_name() -> str:
    return threading.current_thread().name


def _json_payloads(caplog: pytest.LogCaptureFixture) -> list[tuple[int, dict[str, Any]]]:
    out: list[tuple[int, dict[str, Any]]] = []
    for rec in caplog.records:
        try:
            payload = json.loads(rec.getMessage())
        except ValueError:
            continue
        if isinstance(payload, dict):
            out.append((rec.levelno, payload))
    return out


def _stderr_payloads(err: str, message: str) -> list[dict[str, Any]]:
    """JSON payloads of ``message`` lines in the lifespan's stderr (``asctime - name - LEVEL - {json}``)."""
    out: list[dict[str, Any]] = []
    for line in err.splitlines():
        if message not in line or "{" not in line:
            continue
        try:
            payload = json.loads(line[line.index("{") :])
        except ValueError:
            continue
        if payload.get("message") == message:
            out.append(payload)
    return out


def _no_standalone_service() -> Any:
    raise RuntimeError("no standalone config in this test")


@pytest.fixture
def lifespan_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WEB_IO_THREADS", "8")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DYNO", raising=False)


# --- AC5 -------------------------------------------------------------------------------------


async def test_install_io_executor_runs_to_thread_on_pv2_io_threads() -> None:
    """AC5: after the helper runs on the running loop, ``to_thread`` work runs on ``pv2-io`` threads."""
    from publisher_v2.web.io_executor import install_io_executor

    executor = install_io_executor(asyncio.get_running_loop(), 4)

    assert isinstance(executor, ThreadPoolExecutor)
    name = await asyncio.to_thread(_thread_name)
    assert name.startswith("pv2-io"), name


# --- AC6 -------------------------------------------------------------------------------------


async def test_install_io_executor_shuts_down_replaced_executor(caplog: pytest.LogCaptureFixture) -> None:
    """AC6: an existing default executor is shut down and an ``io_executor_replaced`` warning logged."""
    from publisher_v2.web.io_executor import install_io_executor

    caplog.set_level(logging.DEBUG)
    loop = asyncio.get_running_loop()
    lazily_created = getattr(loop, "_default_executor", None)
    if lazily_created is not None:
        lazily_created.shutdown(wait=False)
    first = ThreadPoolExecutor(max_workers=1)
    loop.set_default_executor(first)

    install_io_executor(loop, 4)

    with pytest.raises(RuntimeError):
        first.submit(_thread_name)
    replaced = [(lvl, p) for lvl, p in _json_payloads(caplog) if p.get("message") == "io_executor_replaced"]
    assert len(replaced) == 1, replaced
    assert replaced[0][0] == logging.WARNING
    # The replacement is the one ``to_thread`` now uses.
    assert (await asyncio.to_thread(_thread_name)).startswith("pv2-io")


def test_install_io_executor_logs_no_warning_on_fresh_loop(caplog: pytest.LogCaptureFixture) -> None:
    """AC6: a loop that never created a default executor gets one without a replacement warning."""
    from publisher_v2.web.io_executor import install_io_executor

    caplog.set_level(logging.DEBUG)
    loop = asyncio.new_event_loop()
    try:
        assert getattr(loop, "_default_executor", None) is None, "setup: the new loop must have no executor"
        install_io_executor(loop, 4)
        name = loop.run_until_complete(asyncio.to_thread(_thread_name))
        assert name.startswith("pv2-io"), name
    finally:
        loop.run_until_complete(loop.shutdown_default_executor())
        loop.close()

    assert not [p for _lvl, p in _json_payloads(caplog) if p.get("message") == "io_executor_replaced"]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


# --- AC9 -------------------------------------------------------------------------------------


async def test_lifespan_installs_io_executor_before_init_db_and_get_service(lifespan_env: None) -> None:
    """AC9: the lifespan installs the pool from the settings snapshot, before ``init_db`` and the service build."""
    from publisher_v2.web import io_executor
    from publisher_v2.web.app import app, lifespan

    order: list[str] = []
    installed: list[tuple[Any, int]] = []
    real_install = io_executor.install_io_executor

    def _spy_install(*args: Any, **kwargs: Any) -> ThreadPoolExecutor:
        loop = args[0] if args else kwargs["loop"]
        n = args[1] if len(args) > 1 else kwargs["n"]
        order.append("install_io_executor")
        installed.append((loop, n))
        return real_install(*args, **kwargs)

    def _record_init_db(*_args: Any, **_kwargs: Any) -> None:
        order.append("init_db")

    def _record_get_service() -> Any:
        order.append("get_service")
        return _no_standalone_service()

    with (
        patch("publisher_v2.web.app.install_io_executor", _spy_install),
        patch("publisher_v2.db.init_db", _record_init_db),
        patch("publisher_v2.web.app.get_service", _record_get_service),
    ):
        async with lifespan(app):
            settings = app.state.runtime_settings

    assert order == ["install_io_executor", "init_db", "get_service"]
    assert settings.io_threads == 8
    assert installed == [(asyncio.get_running_loop(), settings.io_threads)]


# --- AC10 ------------------------------------------------------------------------------------


async def test_lifespan_logs_io_executor_installed_with_thread_count(
    lifespan_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC10: startup logs ``io_executor_installed`` with ``threads`` equal to ``io_threads``.

    caplog cannot be used: the lifespan's ``setup_logging`` replaces the root handlers and drops
    caplog's. Its own handler writes to the stderr pytest is capturing.
    """
    from publisher_v2.web.app import app, lifespan

    with patch("publisher_v2.web.app.get_service", _no_standalone_service):
        async with lifespan(app):
            pass

    installed = _stderr_payloads(capsys.readouterr().err, "io_executor_installed")
    assert len(installed) == 1, installed
    assert installed[0]["threads"] == 8


# --- AC11 ------------------------------------------------------------------------------------


class _ThreadHoppingFactory:
    """Tenant factory stand-in whose ``shutdown`` hops to a thread, as ``ManagedStorage.aclose`` does."""

    def __init__(self) -> None:
        self.shutdown_thread: str | None = None

    async def shutdown(self) -> None:
        self.shutdown_thread = await asyncio.to_thread(_thread_name)


async def test_to_thread_works_during_and_after_lifespan_shutdown(lifespan_env: None) -> None:
    """AC11: the installed pool serves the shutdown block's ``to_thread`` calls and outlives the lifespan.

    The lifespan must not shut the executor down itself; the loop's ``shutdown_default_executor``
    (run by ``asyncio.run`` / ``asyncio.Runner``) does. The ``pv2-io`` thread name proves these
    calls ran on the pool the lifespan installed, not on a lazily created default.
    """
    from publisher_v2.web.app import app, lifespan

    factory = _ThreadHoppingFactory()
    with (
        patch("publisher_v2.web.middleware.reset_tenant_service_factory", return_value=factory),
        patch("publisher_v2.web.app.get_service", _no_standalone_service),
    ):
        async with lifespan(app):
            pass

    assert factory.shutdown_thread is not None, "the shutdown block's to_thread call failed"
    assert factory.shutdown_thread.startswith("pv2-io"), factory.shutdown_thread
    after = await asyncio.to_thread(_thread_name)
    assert after.startswith("pv2-io"), after
