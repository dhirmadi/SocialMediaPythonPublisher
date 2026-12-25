"""PUB-131 phase 2, AC21: a successful web upload requests a debounced background catalog sync.

Two layers:

- ``CatalogSyncScheduler`` (``services/catalog_sync.py``) on its own, with an injected fake clock:
  ``sleep`` parks the caller until the test advances time, so no test waits for real. One
  background task per tenant; each request pushes the deadline to now + debounce; requests during a
  run queue exactly one follow-up; a held tenant lock is retried via the injected sleep.
- the upload route through the real app (``library_upload`` harness), where the scheduler on
  ``app.state.catalog_sync`` is built with the fake clock and ``run_service_catalog_sync`` is
  replaced by a recorder (the one seam: the real run needs OpenAI and a database).

``run_service_catalog_sync`` itself runs the real ``tools.catalog.run_catalog`` over ``CatalogS3``,
a faked OpenAI client and in-memory SQLite.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from caption_pipeline_fakes import FakeOpenAI, install_fake_openai
from catalog_fakes import (
    LABELS,
    MODEL,
    TENANT,
    CatalogS3,
    catalog_app_config,
    catalog_rows,
    image,
    managed_storage,
    memory_db,
    png,
    seed_row,
    vision_reply,
)

from publisher_v2.config.runtime_settings import RuntimeSettings
from publisher_v2.services.catalog_sync import CatalogSyncScheduler
from publisher_v2.tools.catalog import CatalogRun

OK = CatalogRun(0, [], {})
HELD = CatalogRun(1, [], {}, lock_held=True)


# --- fake clock -------------------------------------------------------------------------------


async def settle() -> None:
    """Let every ready task run (cooperative yields only; no timer)."""
    for _ in range(25):
        await asyncio.sleep(0)


class FakeClock:
    """``sleep`` parks until ``advance`` moves ``monotonic`` past the wake-up time."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []
        self._sleepers: list[tuple[float, asyncio.Future[None]]] = []

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        if seconds <= 0:
            await asyncio.sleep(0)
            return
        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._sleepers.append((self.now + seconds, waiter))
        await waiter

    async def advance(self, seconds: float) -> None:
        self.now += seconds
        due = [w for wake, w in self._sleepers if wake <= self.now]
        self._sleepers = [(wake, w) for wake, w in self._sleepers if wake > self.now]
        for waiter in due:
            if not waiter.done():
                waiter.set_result(None)
        await settle()


async def drain(scheduler: CatalogSyncScheduler, clock: FakeClock, *, step: float = 30.0, limit: int = 200) -> None:
    """Advance time in ``step``s until the scheduler has nothing waiting or running."""
    idle = asyncio.ensure_future(scheduler.wait_idle())
    for _ in range(limit):
        await settle()
        if idle.done():
            break
        await clock.advance(step)
    assert idle.done(), "the scheduler never went idle"
    await idle


class Runs:
    """A ``run`` callable: counts calls and answers from ``outcomes`` (the last repeats); exceptions are raised."""

    def __init__(self, *outcomes: CatalogRun | BaseException) -> None:
        self.outcomes = list(outcomes) or [OK]
        self.calls = 0

    async def __call__(self) -> CatalogRun | None:
        self.calls += 1
        outcome = self.outcomes[min(self.calls, len(self.outcomes)) - 1]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
async def scheduler(clock: FakeClock) -> AsyncIterator[CatalogSyncScheduler]:
    sched = CatalogSyncScheduler(debounce_seconds=60, sleep=clock.sleep, monotonic=clock.monotonic)
    yield sched
    await sched.aclose()


# --- the scheduler on its own -------------------------------------------------------------------


async def test_scheduler_runs_once_when_the_debounce_has_passed(
    scheduler: CatalogSyncScheduler, clock: FakeClock
) -> None:
    runs = Runs()

    assert scheduler.request(TENANT, runs) is None, "request is synchronous and returns at once"
    await clock.advance(59)
    assert runs.calls == 0
    await clock.advance(1)
    await scheduler.wait_idle()

    assert runs.calls == 1


async def test_each_request_pushes_the_deadline_to_now_plus_debounce(
    scheduler: CatalogSyncScheduler, clock: FakeClock
) -> None:
    runs = Runs()

    for _ in range(4):
        scheduler.request(TENANT, runs)
        await clock.advance(40)  # always inside the quiet period of the last request
    assert runs.calls == 0
    await clock.advance(19)
    assert runs.calls == 0
    await clock.advance(1)
    await scheduler.wait_idle()

    assert runs.calls == 1, "a burst is one run, 60 s after the last request"


async def test_requests_during_a_run_queue_exactly_one_follow_up(
    scheduler: CatalogSyncScheduler, clock: FakeClock
) -> None:
    started, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def run() -> CatalogRun:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return OK

    scheduler.request(TENANT, run)
    await clock.advance(60)
    await asyncio.wait_for(started.wait(), 5)
    assert calls == 1
    for _ in range(6):
        scheduler.request(TENANT, run)
    release.set()
    await drain(scheduler, clock)

    assert calls == 2, "one follow-up, however many requests arrived during the run"
    await clock.advance(3600)
    assert calls == 2


async def test_tenants_are_debounced_and_run_separately(scheduler: CatalogSyncScheduler, clock: FakeClock) -> None:
    run_a, run_b = Runs(), Runs()

    scheduler.request("tenant-a", run_a)
    await clock.advance(30)
    scheduler.request("tenant-b", run_b)
    await clock.advance(30)
    assert (run_a.calls, run_b.calls) == (1, 0), "tenant-a's quiet period ended; tenant-b's has not"
    await drain(scheduler, clock)

    assert (run_a.calls, run_b.calls) == (1, 1)


async def test_lock_held_queues_exactly_one_follow_up_run(scheduler: CatalogSyncScheduler, clock: FakeClock) -> None:
    runs = Runs(HELD, HELD, OK)

    scheduler.request(TENANT, runs)
    await clock.advance(60)
    assert runs.calls == 1, "the first attempt found the tenant lock held"
    for _ in range(5):  # uploads while the scheduler waits to retry
        scheduler.request(TENANT, runs)
    await drain(scheduler, clock)

    assert runs.calls == 3, "held, held, then one run that got the lock: requests meanwhile add no extra run"
    assert 30.0 in clock.sleeps, "the retry waits retry_seconds through the injected sleep"
    await clock.advance(3600)
    assert runs.calls == 3


async def test_lock_held_gives_up_with_a_warning_after_max_retries(
    clock: FakeClock, caplog: pytest.LogCaptureFixture
) -> None:
    sched = CatalogSyncScheduler(
        debounce_seconds=60, sleep=clock.sleep, monotonic=clock.monotonic, retry_seconds=30, max_lock_retries=3
    )
    runs = Runs(HELD)
    try:
        with caplog.at_level(logging.WARNING):
            sched.request(TENANT, runs)
            await clock.advance(60)
            await drain(sched, clock)
        assert runs.calls == 4, "the first try plus max_lock_retries retries"
        assert any(r.levelno == logging.WARNING and "catalog_sync" in r.getMessage() for r in caplog.records)
    finally:
        await sched.aclose()


async def test_failed_run_logs_a_scrubbed_warning_and_never_propagates(
    scheduler: CatalogSyncScheduler, clock: FakeClock, caplog: pytest.LogCaptureFixture
) -> None:
    runs = Runs(RuntimeError("boom secret-token-123"), CatalogRun(1, [], {}), OK)

    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            scheduler.request(TENANT, runs)
            await clock.advance(60)
            await scheduler.wait_idle()

    assert runs.calls == 3, "the scheduler survives a raising run and a run that exited 1"
    warnings = "\n".join(r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)
    assert "RuntimeError" in warnings
    assert "secret-token-123" not in warnings
    assert len([r for r in caplog.records if r.levelno == logging.WARNING and "catalog_sync" in r.getMessage()]) >= 2


async def test_aclose_cancels_waiting_and_running_tasks_cleanly(clock: FakeClock) -> None:
    sched = CatalogSyncScheduler(debounce_seconds=60, sleep=clock.sleep, monotonic=clock.monotonic)
    waiting = Runs()
    started = asyncio.Event()

    async def blocks() -> CatalogRun:
        started.set()
        await asyncio.Event().wait()
        return OK

    sched.request("waiting", waiting)
    sched.request("running", blocks)
    await clock.advance(60)
    await asyncio.wait_for(started.wait(), 5)
    assert waiting.calls == 1
    sched.request("waiting", waiting)  # debouncing again while the other tenant's run is blocked

    await sched.aclose()
    await asyncio.wait_for(sched.wait_idle(), 5)
    await clock.advance(3600)

    assert waiting.calls == 1, "the pending run was cancelled, not fired"


# --- settings ---------------------------------------------------------------------------------


def test_catalog_sync_settings_default_to_on_and_sixty_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    from publisher_v2.config.runtime_settings import load_runtime_settings

    defaults = RuntimeSettings()
    assert defaults.catalog_sync_on_upload is True
    assert defaults.catalog_sync_debounce_seconds == 60

    monkeypatch.delenv("CATALOG_SYNC_ON_UPLOAD", raising=False)
    monkeypatch.delenv("CATALOG_SYNC_DEBOUNCE_SECONDS", raising=False)
    assert load_runtime_settings().catalog_sync_on_upload is True
    assert load_runtime_settings().catalog_sync_debounce_seconds == 60
    monkeypatch.setenv("CATALOG_SYNC_ON_UPLOAD", "false")
    monkeypatch.setenv("CATALOG_SYNC_DEBOUNCE_SECONDS", "5")
    loaded = load_runtime_settings()
    assert loaded.catalog_sync_on_upload is False
    assert loaded.catalog_sync_debounce_seconds == 5


# --- the upload route -------------------------------------------------------------------------


class SyncHarness:
    """The scheduler on ``app.state`` (fake clock) and a recorder in place of the real service sync."""

    def __init__(self, clock: FakeClock, scheduler: CatalogSyncScheduler) -> None:
        self.clock = clock
        self.scheduler = scheduler
        self.services: list[Any] = []
        self.behaviour: Callable[[], Awaitable[CatalogRun | None]] = self._ok

    async def _ok(self) -> CatalogRun:
        return OK

    async def run(self, service: Any) -> CatalogRun | None:
        self.services.append(service)
        return await self.behaviour()


@pytest.fixture
async def sync_harness(monkeypatch: pytest.MonkeyPatch, clock: FakeClock) -> AsyncIterator[SyncHarness]:
    from publisher_v2.web.app import app

    sched = CatalogSyncScheduler(debounce_seconds=60, sleep=clock.sleep, monotonic=clock.monotonic)
    harness = SyncHarness(clock, sched)
    monkeypatch.setattr(app.state, "catalog_sync", sched, raising=False)
    monkeypatch.setattr("publisher_v2.web.catalog_sync.run_service_catalog_sync", harness.run)
    yield harness
    await sched.aclose()


async def _upload(harness: Any, name: str, size: tuple[int, int] = (40, 30), query: str = "") -> Any:
    return await harness.post(harness.body(harness.png(*size), filename=name), query=query)


async def test_successful_upload_requests_sync_and_failed_upload_does_not(
    library_upload: Any, sync_harness: SyncHarness
) -> None:
    from publisher_v2.web.dependencies import get_service

    clock, sched = sync_harness.clock, sync_harness.scheduler

    # A refused upload (415 unsupported extension) requests nothing.
    refused = await _upload(library_upload, "notes.txt")
    assert refused.status_code == 415
    await clock.advance(600)
    assert sync_harness.services == []

    # A stored upload requests a sync, which runs after the quiet period with the app's service.
    stored = await _upload(library_upload, "a.png")
    assert stored.status_code == 200, stored.text
    await clock.advance(59)
    assert sync_harness.services == []
    await clock.advance(1)
    await sched.wait_idle()
    assert len(sync_harness.services) == 1
    assert sync_harness.services[0] is get_service()

    # A conflicting upload (409, exists, no overwrite) requests nothing more.
    conflict = await _upload(library_upload, "a.png")
    assert conflict.status_code == 409
    await drain(sched, clock)
    await clock.advance(600)
    assert len(sync_harness.services) == 1


async def test_burst_of_uploads_starts_one_sync_after_quiet_period(
    library_upload: Any, sync_harness: SyncHarness
) -> None:
    clock, sched = sync_harness.clock, sync_harness.scheduler

    for i in range(4):
        res = await _upload(library_upload, f"burst{i}.png", (40 + i, 30))
        assert res.status_code == 200, res.text
        await clock.advance(20)
    assert sync_harness.services == []
    await clock.advance(39)  # 59 s since the last upload
    assert sync_harness.services == []
    await clock.advance(1)
    await drain(sched, clock)

    assert len(sync_harness.services) == 1
    await clock.advance(3600)
    assert len(sync_harness.services) == 1


async def test_upload_response_does_not_wait_for_sync(
    library_upload: Any, monkeypatch: pytest.MonkeyPatch, clock: FakeClock
) -> None:
    from publisher_v2.web.app import app

    sched = CatalogSyncScheduler(debounce_seconds=0, sleep=clock.sleep, monotonic=clock.monotonic)
    monkeypatch.setattr(app.state, "catalog_sync", sched, raising=False)
    started, release = asyncio.Event(), asyncio.Event()
    finished: list[bool] = []

    async def blocked_run(service: Any) -> CatalogRun:
        started.set()
        await release.wait()
        finished.append(True)
        return OK

    monkeypatch.setattr("publisher_v2.web.catalog_sync.run_service_catalog_sync", blocked_run)
    try:
        response = await asyncio.wait_for(_upload(library_upload, "slow.png"), 10)

        assert response.status_code == 200, response.text
        await asyncio.wait_for(started.wait(), 10)
        assert finished == [], "the sync is still running although the response is already back"
        release.set()
        await asyncio.wait_for(sched.wait_idle(), 10)
        assert finished == [True]
    finally:
        release.set()
        await sched.aclose()


async def test_sync_failure_logs_warning_and_never_affects_uploads(
    library_upload: Any, sync_harness: SyncHarness, caplog: pytest.LogCaptureFixture
) -> None:
    clock, sched = sync_harness.clock, sync_harness.scheduler
    outcomes: list[Any] = [RuntimeError("boom secret-token-123"), CatalogRun(1, [], {})]

    async def behaviour() -> CatalogRun:
        outcome = outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    sync_harness.behaviour = behaviour
    with caplog.at_level(logging.WARNING):
        for i in range(2):
            res = await _upload(library_upload, f"f{i}.png", (40 + i, 30))
            assert res.status_code == 200, res.text
            await clock.advance(60)
            await sched.wait_idle()
        again = await _upload(library_upload, "after.png", (50, 30))
        assert again.status_code == 200

    assert len(sync_harness.services) == 2
    warnings = "\n".join(r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)
    assert "RuntimeError" in warnings
    assert "secret-token-123" not in warnings


async def test_first_upload_creates_the_scheduler_on_app_state(
    library_upload: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from publisher_v2.web.app import app

    monkeypatch.setenv("CATALOG_SYNC_DEBOUNCE_SECONDS", "3600")
    monkeypatch.delattr(app.state, "catalog_sync", raising=False)
    monkeypatch.setattr("publisher_v2.web.catalog_sync.run_service_catalog_sync", AsyncMock(return_value=OK))
    try:
        res = await _upload(library_upload, "lazy.png")
        assert res.status_code == 200, res.text

        sched = app.state.catalog_sync
        assert isinstance(sched, CatalogSyncScheduler)
    finally:
        sched = getattr(app.state, "catalog_sync", None)
        if sched is not None:
            await sched.aclose()
        with contextlib.suppress(AttributeError):
            del app.state.catalog_sync


async def test_app_shutdown_cancels_a_pending_sync(
    managed_real_app: Callable[..., Any], clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from publisher_v2.web.app import app

    managed_real_app()
    sched = CatalogSyncScheduler(debounce_seconds=60, sleep=clock.sleep, monotonic=clock.monotonic)
    runs = Runs()
    # The lifespan's setup_logging replaces the root handlers with one bound to this test's captured
    # stderr; left behind, it breaks later tests ("I/O operation on closed file"). Put them back.
    root = logging.getLogger()
    saved_handlers, saved_level = list(root.handlers), root.level
    try:
        async with app.router.lifespan_context(app):
            app.state.catalog_sync = sched
            sched.request(TENANT, runs)
            await settle()
        # Shutdown ran: the waiting task is gone and never fires.
        await asyncio.wait_for(sched.wait_idle(), 5)
        await clock.advance(3600)
        assert runs.calls == 0
    finally:
        root.handlers[:] = saved_handlers
        root.setLevel(saved_level)
        await sched.aclose()
        with contextlib.suppress(AttributeError):
            del app.state.catalog_sync


async def test_upload_route_overwrite_marks_row_changed_and_requests_sync(
    library_upload: Any, sync_harness: SyncHarness
) -> None:
    from publisher_v2.db.image_catalog_store import ImageCatalogStore
    from publisher_v2.services.catalog_hooks import CatalogHooks
    from publisher_v2.web.dependencies import get_service

    old = png("red")
    library_upload.s3.add("tenant/instance/over.png", old)
    service = get_service()
    async with memory_db() as factory:
        service.catalog_hooks = CatalogHooks(
            store=ImageCatalogStore(factory), tenant="default", paths=service.config.storage_paths, model=MODEL
        )
        await seed_row(factory, folder="tenant/instance", filename="over.png", body=old, tenant="default")

        res = await _upload(library_upload, "over.png", (44, 30), query="?overwrite=true")

        assert res.status_code == 200, res.text
        row = (await catalog_rows(factory, "default"))[0]
        assert (row.size, row.etag) == (None, None)


# --- run_service_catalog_sync -----------------------------------------------------------------


class CountingFactory:
    """A session factory that counts how many store sessions are open at once."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.kw = inner.kw  # tenant_lock reads ``bind`` from here
        self.open = 0
        self.max_open = 0
        self.sessions = 0

    def __call__(self) -> Any:
        owner, session = self, self.inner()

        class _Counted:
            async def __aenter__(self) -> Any:
                owner.open += 1
                owner.sessions += 1
                owner.max_open = max(owner.max_open, owner.open)
                return await session.__aenter__()

            async def __aexit__(self, *exc: Any) -> Any:
                try:
                    return await session.__aexit__(*exc)
                finally:
                    owner.open -= 1

        return _Counted()


def _service(
    s3: CatalogS3, *, settings: RuntimeSettings | None = None, storage: Any = None, analyzer: Any = "real"
) -> Any:
    from publisher_v2.services.ai import VisionAnalyzerOpenAI

    cfg = catalog_app_config()
    ai = None if analyzer is None else SimpleNamespace(analyzer=VisionAnalyzerOpenAI(cfg.openai))
    return SimpleNamespace(
        config=cfg,
        storage=storage if storage is not None else managed_storage(s3),
        _tenant=TENANT,
        _settings=settings or RuntimeSettings(),
        _ensure_ai_service=AsyncMock(return_value=ai),
    )


@pytest.mark.parametrize("reason", ["disabled", "no_database", "no_openai_key", "no_managed_storage"])
async def test_disabled_or_missing_db_or_key_skips_with_info_log(
    reason: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    from publisher_v2.web.catalog_sync import run_service_catalog_sync

    s3 = CatalogS3()
    s3.add("Photos/a.jpg", image("red"))
    fake = install_fake_openai(monkeypatch, FakeOpenAI(script=[vision_reply()]))
    kwargs: dict[str, Any] = {}
    if reason == "disabled":
        kwargs["settings"] = RuntimeSettings(catalog_sync_on_upload=False)
    if reason == "no_openai_key":
        kwargs["analyzer"] = None
    if reason == "no_managed_storage":
        kwargs["storage"] = MagicMock(name="unmanaged_storage")
    service = _service(s3, **kwargs)
    async with memory_db() as factory:
        monkeypatch.setattr("publisher_v2.db._session_factory", None if reason == "no_database" else factory)

        with caplog.at_level(logging.INFO):
            result = await run_service_catalog_sync(service)

        assert result is None
        skipped = [r for r in caplog.records if "catalog_sync_skipped" in r.getMessage()]
        assert len(skipped) == 1
        assert skipped[0].levelno == logging.INFO
        assert f'"reason": "{reason}"' in skipped[0].getMessage()
        assert s3.calls == [] and fake.calls == [], "a skipped sync touches neither storage nor OpenAI"
        assert await catalog_rows(factory) == []
        assert capsys.readouterr().out == ""


async def test_service_sync_runs_the_catalog_for_the_web_tenant_with_at_most_two_connections(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The web sync is the CLI's ``run_catalog`` sync: rows written, nothing printed, sessions sequential.

    On SQLite ``tenant_lock`` holds no connection, so its one Postgres connection cannot be observed
    here; the store's sessions are counted instead and must never overlap. With the lock's single
    connection that is at most 2 connections in use, so the web pool (3 + 5 overflow) is not starved.
    """
    from publisher_v2.web.catalog_sync import run_service_catalog_sync

    s3 = CatalogS3()
    s3.add("Photos/a.jpg", image("red"))
    s3.add("Photos/b.jpg", image("blue"))
    fake = install_fake_openai(monkeypatch, FakeOpenAI(script=[vision_reply()]))
    service = _service(s3)
    async with memory_db() as factory:
        counting = CountingFactory(factory)
        monkeypatch.setattr("publisher_v2.db._session_factory", counting)

        run = await run_service_catalog_sync(service)

        assert run is not None and run.exit_code == 0 and run.lock_held is False
        rows = await catalog_rows(factory, TENANT)
        assert [(r.folder, r.filename, r.status) for r in rows] == [
            ("Photos", "a.jpg", "ok"),
            ("Photos", "b.jpg", "ok"),
        ]
        assert {k: getattr(rows[0], k) for k in LABELS} == LABELS
        assert len(fake.calls) == 2
        assert counting.sessions > 0
        assert counting.max_open <= 1, "store sessions are sequential: the lock plus the store need at most 2"
        assert capsys.readouterr().out == "", "the web sync prints no summary"


async def test_request_catalog_sync_never_raises() -> None:
    from publisher_v2.web.catalog_sync import request_catalog_sync

    assert request_catalog_sync(object(), object()) is None  # type: ignore[arg-type]
