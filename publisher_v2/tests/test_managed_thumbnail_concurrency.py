"""PUB-091 (#345): process-wide cap on managed-storage thumbnail renders.

Opening the admin grid fired ~40 thumbnail requests on distinct keys at once; each
downloaded the full original and rendered it in the thread pool, with nothing but
the pool size bounding memory. These tests pin the cap, its interaction with the
cache, its failure paths and the render log used to tune it.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import threading
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from publisher_v2.config.runtime_settings import RuntimeSettings
from publisher_v2.config.schema import ManagedStorageConfig
from publisher_v2.core.exceptions import StorageError
from publisher_v2.services import managed_storage
from publisher_v2.services.managed_storage import ManagedStorage
from publisher_v2.services.storage_protocol import FileMetadata

_LOGGER = "publisher_v2.services.managed_storage"


def _png() -> bytes:
    buf = io.BytesIO()
    with Image.new("RGB", (100, 60), color="red") as img:
        img.save(buf, format="PNG")
    return buf.getvalue()


class _Renders:
    """Counts download+render spans in flight across every storage instance."""

    def __init__(self) -> None:
        self.in_flight = 0
        self.peak = 0
        self.lock = threading.Lock()
        self.release = asyncio.Event()
        self.release.set()

    def enter(self) -> None:
        with self.lock:
            self.in_flight += 1
            self.peak = max(self.peak, self.in_flight)

    def exit(self) -> None:
        with self.lock:
            self.in_flight -= 1

    async def wait_for_in_flight(self, n: int) -> None:
        for _ in range(500):
            if self.in_flight >= n:
                return
            await asyncio.sleep(0.002)
        raise AssertionError(f"expected {n} renders in flight, saw {self.in_flight}")


@pytest.fixture(autouse=True)
def _fresh_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    # The gate is module-global by design; never let one test's semaphore leak into another.
    monkeypatch.setattr(managed_storage, "_RENDER_GATE", None)


@pytest.fixture
def renders(monkeypatch: pytest.MonkeyPatch) -> _Renders:
    state = _Renders()
    real = managed_storage._generate_thumbnail

    def counting_generate(image_bytes: bytes, size_str: str, fmt_str: str) -> bytes:
        try:
            return real(image_bytes, size_str, fmt_str)
        finally:
            state.exit()

    monkeypatch.setattr(managed_storage, "_generate_thumbnail", counting_generate)
    return state


def _offline_empty_store(storage: ManagedStorage) -> None:
    """Keep the real boto client offline: the R2 thumbnail store (PUB-092) is empty and writes vanish.

    Downloads and HEADs are stubbed below; since PUB-092 the thumbnail path also reads and writes
    ``<folder>/_thumbs/...`` through the client, which would otherwise try the fake endpoint over
    the network. The client object itself stays real (``test_boto_pool_matches_thread_pool_ceiling``).
    """
    from botocore.exceptions import ClientError

    def _missing(code: str, operation: str):  # type: ignore[no-untyped-def]
        def _raise(**_kwargs: object) -> None:
            raise ClientError(
                {"Error": {"Code": code, "Message": "Not Found"}, "ResponseMetadata": {"HTTPStatusCode": 404}},
                operation,
            )

        return _raise

    storage.client.get_object = _missing("NoSuchKey", "GetObject")
    storage.client.head_object = _missing("404", "HeadObject")
    storage.client.put_object = lambda **_kwargs: {}


def _storage(renders: _Renders, cap: int, bucket: str = "bucket-a", io_threads: int = 12) -> ManagedStorage:
    cfg = ManagedStorageConfig(
        access_key_id="k",
        secret_access_key="s",
        endpoint_url="https://example.r2.local",
        bucket=bucket,
        region="auto",
    )
    storage = ManagedStorage(cfg, settings=RuntimeSettings(thumbnail_max_concurrency=cap, io_threads=io_threads))
    _offline_empty_store(storage)
    image = _png()

    async def download(folder: str, filename: str) -> bytes:
        renders.enter()
        await renders.release.wait()
        return image

    storage.download_image = AsyncMock(side_effect=download)  # type: ignore[method-assign]
    storage.get_file_metadata = AsyncMock(
        return_value=FileMetadata(file_id="k", revision="etag-1", modified_at=None, size=None)
    )  # type: ignore[method-assign]
    return storage


def _render_logs(caplog: pytest.LogCaptureFixture) -> list[dict]:
    payloads = []
    for rec in caplog.records:
        if rec.name != _LOGGER:
            continue
        try:
            payload = json.loads(rec.getMessage())
        except ValueError:
            continue
        if payload.get("message") == "thumbnail_render":
            payloads.append(payload)
    return payloads


async def test_distinct_key_renders_never_exceed_the_cap(renders: _Renders) -> None:
    storage = _storage(renders, cap=2)
    results = await asyncio.gather(*(storage.get_thumbnail("/Photos", f"img{i}.jpg") for i in range(8)))
    assert len(results) == 8 and all(results)
    assert renders.peak == 2


async def test_cache_hits_are_served_while_the_cap_is_saturated(renders: _Renders) -> None:
    storage = _storage(renders, cap=2)
    primed = await storage.get_thumbnail("/Photos", "hit.jpg")

    renders.release.clear()
    blocked = [asyncio.create_task(storage.get_thumbnail("/Photos", f"busy{i}.jpg")) for i in range(2)]
    await renders.wait_for_in_flight(2)

    assert await asyncio.wait_for(storage.get_thumbnail("/Photos", "hit.jpg"), timeout=1) == primed

    renders.release.set()
    assert all(await asyncio.gather(*blocked))


async def test_failed_render_releases_its_slot(renders: _Renders) -> None:
    storage = _storage(renders, cap=1)
    working_download = storage.download_image.side_effect  # type: ignore[union-attr]
    storage.download_image.side_effect = StorageError("R2 unavailable")  # type: ignore[union-attr]
    with pytest.raises(StorageError):
        await storage.get_thumbnail("/Photos", "broken.jpg")

    storage.download_image.side_effect = working_download  # type: ignore[union-attr]
    assert await asyncio.wait_for(storage.get_thumbnail("/Photos", "next.jpg"), timeout=1)


async def test_cancelled_waiter_does_not_leak_a_slot(renders: _Renders) -> None:
    storage = _storage(renders, cap=2)
    renders.release.clear()
    holders = [asyncio.create_task(storage.get_thumbnail("/Photos", f"hold{i}.jpg")) for i in range(2)]
    await renders.wait_for_in_flight(2)
    waiter = asyncio.create_task(storage.get_thumbnail("/Photos", "queued.jpg"))
    await asyncio.sleep(0.01)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter

    renders.release.set()
    await asyncio.gather(*holders)

    renders.peak = 0
    renders.release.clear()
    fresh = [asyncio.create_task(storage.get_thumbnail("/Photos", f"fresh{i}.jpg")) for i in range(2)]
    await renders.wait_for_in_flight(2)
    renders.release.set()
    assert all(await asyncio.gather(*fresh))
    assert renders.peak == 2


async def test_cap_is_shared_across_storage_instances(renders: _Renders) -> None:
    tenant_a = _storage(renders, cap=2, bucket="bucket-a")
    tenant_b = _storage(renders, cap=2, bucket="bucket-b")
    calls = [tenant_a.get_thumbnail("/Photos", f"a{i}.jpg") for i in range(4)]
    calls += [tenant_b.get_thumbnail("/Photos", f"b{i}.jpg") for i in range(4)]
    assert all(await asyncio.gather(*calls))
    assert renders.peak == 2


def test_gate_survives_an_event_loop_change(renders: _Renders) -> None:
    storage = _storage(renders, cap=1)

    async def contended(prefix: str) -> list[bytes]:
        # Two calls on cap=1 force a real wait, which is what binds a semaphore to
        # its loop; a single uncontended call would never touch the dead loop.
        return await asyncio.gather(*(storage.get_thumbnail("/Photos", f"{prefix}{i}.jpg") for i in range(2)))

    assert all(asyncio.run(contended("first")))
    # A fresh loop must get a fresh gate rather than awaiting one bound to the dead loop.
    renders.release = asyncio.Event()
    renders.release.set()
    assert all(asyncio.run(contended("second")))


async def test_render_logs_queue_wait_and_render_time(renders: _Renders, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=_LOGGER)
    storage = _storage(renders, cap=1)
    renders.release.clear()
    first = asyncio.create_task(storage.get_thumbnail("/Photos", "one.jpg"))
    await renders.wait_for_in_flight(1)
    second = asyncio.create_task(storage.get_thumbnail("/Photos", "two.jpg"))
    await asyncio.sleep(0.05)
    renders.release.set()
    await asyncio.gather(first, second)

    logs = _render_logs(caplog)
    assert len(logs) == 2
    for payload in logs:
        assert isinstance(payload["queue_wait_ms"], int) and payload["queue_wait_ms"] >= 0
        assert isinstance(payload["render_ms"], int) and payload["render_ms"] >= 0
    by_key = {payload["key"]: payload for payload in logs}
    assert by_key["Photos/two.jpg"]["queue_wait_ms"] > 0


async def test_cache_hit_logs_no_render(renders: _Renders, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=_LOGGER)
    storage = _storage(renders, cap=2)
    await storage.get_thumbnail("/Photos", "img.jpg")
    await storage.get_thumbnail("/Photos", "img.jpg")
    assert len(_render_logs(caplog)) == 1


@pytest.mark.parametrize(("io_threads", "pool"), [(12, 32), (64, 64)])
def test_boto_pool_matches_thread_pool_ceiling(renders: _Renders, io_threads: int, pool: int) -> None:
    """PUB-093 AC8: the boto connection pool is never smaller than the thread pool: ``max(32, N)``."""
    storage = _storage(renders, cap=2, io_threads=io_threads)
    assert storage.client.meta.config.max_pool_connections == pool


# --- PUB-093 AC7: store reads in flight follow the installed thread pool -------------------------


async def test_concurrent_store_reads_bounded_by_io_threads(renders: _Renders) -> None:
    """PUB-093 AC7: with N threads, N store reads run in ``get_object`` at once, never N + 1.

    Distinct keys (the per-key single-flight lock would serialise one key) and trusted versions,
    so no HEAD runs and each read is exactly one blocking GET in the thread pool.
    """
    from publisher_v2.web.io_executor import install_io_executor

    n = 4
    install_io_executor(asyncio.get_running_loop(), n)
    storage = _storage(renders, cap=2)

    release = threading.Event()
    lock = threading.Lock()
    state = {"in_flight": 0, "peak": 0}

    def _blocking_get(**_kwargs: object) -> dict[str, object]:
        with lock:
            state["in_flight"] += 1
            state["peak"] = max(state["peak"], state["in_flight"])
        try:
            release.wait(timeout=5)
        finally:
            with lock:
                state["in_flight"] -= 1
        return {"Body": io.BytesIO(b"\xff\xd8stored"), "ETag": '"x"', "ContentLength": 8}

    storage.client.get_object = _blocking_get
    versions = [f"{i:032x}" for i in range(n + 2)]
    tasks: list[asyncio.Task[bytes]] = []
    try:
        tasks = [
            asyncio.create_task(storage.get_thumbnail("/Photos", f"img{i}.jpg", version=versions[i]))
            for i in range(n + 2)
        ]
        for _ in range(1000):
            if state["in_flight"] >= n:
                break
            await asyncio.sleep(0.002)
        assert state["in_flight"] == n, f"expected {n} reads in get_object, saw {state['in_flight']}"
        await asyncio.sleep(0.05)
        assert state["in_flight"] == n, f"an N+1th read entered get_object: {state['in_flight']}"
    finally:
        release.set()
    results = await asyncio.wait_for(asyncio.gather(*tasks), timeout=5)
    assert len(results) == n + 2 and all(r == b"\xff\xd8stored" for r in results)
    assert state["peak"] == n
    assert renders.peak == 0, "a store hit must not render"
