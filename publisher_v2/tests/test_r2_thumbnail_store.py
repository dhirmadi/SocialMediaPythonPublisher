"""PUB-092: rendered thumbnails persist in R2 at ``<image_folder>/_thumbs/<size>/<etag>.jpg``.

Storage-level tests on the real ``ManagedStorage``. Only the boto3 S3 client is faked: an
in-memory bucket that gives every object the MD5 ETag S3 would, raises ``NoSuchKey``/404 for a
missing key, and records every call so a test can pin the exact R2 operations a request costs.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from PIL import Image

from publisher_v2.config.runtime_settings import RuntimeSettings
from publisher_v2.config.schema import ManagedStorageConfig
from publisher_v2.services import managed_storage
from publisher_v2.services.managed_storage import ManagedStorage
from publisher_v2.services.storage_protocol import ThumbnailSize

_LOGGER = "publisher_v2.services.managed_storage"
FOLDER = "/Photos"
ORIGINAL = "Photos/img.jpg"
# Distinctive, so a leak into a log line is detectable (AC11: no credentials logged).
ACCESS_KEY = "AKIAPUB092ACCESSKEYID"  # pragma: allowlist secret
SECRET_KEY = "pub092-secret-access-key-value"  # pragma: allowlist secret


def _png(color: str) -> bytes:
    buf = io.BytesIO()
    with Image.new("RGB", (400, 300), color=color) as img:
        img.save(buf, format="PNG")
    return buf.getvalue()


def _md5(body: bytes) -> str:
    return hashlib.md5(body, usedforsecurity=False).hexdigest()


def _store_key(etag: str, size: str = "w256h256") -> str:
    """The spec'd store key (AC5/AC6), spelled out rather than taken from the code under test."""
    return f"Photos/_thumbs/{size}/{etag}.{managed_storage.THUMBNAIL_RENDER_VERSION}.jpg"


def _client_error(code: str, status: int, operation: str) -> ClientError:
    return ClientError(
        {"Error": {"Code": code, "Message": code}, "ResponseMetadata": {"HTTPStatusCode": status}}, operation
    )


class _CountingS3:
    """In-memory boto3 S3 client recording every call as ``(operation, key)``.

    Pattern of ``_CountingS3`` in ``test_managed_thumbnail_cache.py`` (copied, not imported),
    extended to a per-key bucket with real 32-hex ETags. ``errors[(operation, key)]`` makes that
    call raise; ``once_errors[(operation, key)]`` makes only the next such call raise (PUB-093 AC2);
    ``on_put`` runs inside every ``put_object``.
    """

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.calls: list[tuple[str, str]] = []
        self.errors: dict[tuple[str, str], BaseException] = {}
        self.once_errors: dict[tuple[str, str], BaseException] = {}
        self.puts: list[dict[str, Any]] = []
        self.on_put: Callable[[str], None] | None = None
        self._lock = threading.Lock()

    # -- seeding and inspection --

    def add(self, key: str, body: bytes) -> str:
        """Place an object; return its (unquoted) ETag."""
        self.objects[key] = (body, f'"{_md5(body)}"')
        return _md5(body)

    def etag(self, key: str) -> str:
        return self.objects[key][1].strip('"')

    def count(self, operation: str, key: str | None = None) -> int:
        return sum(1 for op, k in self.calls if op == operation and (key is None or k == key))

    def keys(self, operation: str) -> list[str]:
        return [k for op, k in self.calls if op == operation]

    def _record(self, operation: str, key: str) -> None:
        with self._lock:
            self.calls.append((operation, key))
            once = self.once_errors.pop((operation, key), None)
        if once is not None:
            raise once
        err = self.errors.get((operation, key))
        if err is not None:
            raise err

    # -- boto3 client surface --

    def head_object(self, **kwargs: Any) -> dict[str, Any]:
        key = kwargs["Key"]
        self._record("head_object", key)
        if key not in self.objects:
            raise _client_error("404", 404, "HeadObject")
        body, etag = self.objects[key]
        return {"ETag": etag, "ContentLength": len(body), "LastModified": None}

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        key = kwargs["Key"]
        self._record("get_object", key)
        if key not in self.objects:
            raise _client_error("NoSuchKey", 404, "GetObject")
        body, etag = self.objects[key]
        return {"Body": io.BytesIO(body), "ETag": etag, "ContentLength": len(body)}

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        key = kwargs["Key"]
        body = kwargs["Body"]
        data = body.read() if hasattr(body, "read") else bytes(body)
        self._record("put_object", key)
        if self.on_put is not None:
            self.on_put(key)
        self.puts.append({**kwargs, "Body": data})
        self.objects[key] = (data, f'"{_md5(data)}"')
        return {"ETag": f'"{_md5(data)}"'}

    def copy_object(self, **kwargs: Any) -> dict[str, Any]:
        key, src = kwargs["Key"], kwargs["CopySource"]["Key"]
        self._record("copy_object", key)
        self.objects[key] = self.objects[src]
        return {}

    def delete_object(self, **kwargs: Any) -> dict[str, Any]:
        self._record("delete_object", kwargs["Key"])
        self.objects.pop(kwargs["Key"], None)
        return {}

    def _page(self, prefix: str, delimiter: str | None) -> dict[str, Any]:
        contents: list[dict[str, Any]] = []
        common: set[str] = set()
        for key in sorted(self.objects):
            if not key.startswith(prefix):
                continue
            rest = key[len(prefix) :]
            if delimiter and delimiter in rest:
                common.add(prefix + rest.split(delimiter, 1)[0] + delimiter)
                continue
            body, etag = self.objects[key]
            contents.append({"Key": key, "Size": len(body), "LastModified": None, "ETag": etag})
        return {"Contents": contents, "CommonPrefixes": [{"Prefix": p} for p in sorted(common)], "IsTruncated": False}

    def list_objects_v2(self, **kwargs: Any) -> dict[str, Any]:
        self._record("list_objects_v2", kwargs.get("Prefix", ""))
        return self._page(kwargs.get("Prefix", ""), kwargs.get("Delimiter"))

    def get_paginator(self, _name: str) -> Any:
        fake = self

        class _Paginator:
            def paginate(self, **kwargs: Any) -> list[dict[str, Any]]:
                fake._record("list_objects_v2", kwargs.get("Prefix", ""))
                return [fake._page(kwargs.get("Prefix", ""), kwargs.get("Delimiter"))]

        return _Paginator()

    def close(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _fresh_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    # The render gate is module-global by design; never let one test's semaphore leak into another.
    monkeypatch.setattr(managed_storage, "_RENDER_GATE", None)
    # Retries back off 1 s then 2 s; a store error must not make the suite sleep.
    monkeypatch.setattr(managed_storage, "_managed_wait", lambda _state: 0.0)


@pytest.fixture
def renders(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every Pillow render (by size) while still rendering for real."""
    seen: list[str] = []
    real = managed_storage._generate_thumbnail

    def counting(image_bytes: bytes, size_str: str, fmt_str: str) -> bytes:
        seen.append(size_str)
        return real(image_bytes, size_str, fmt_str)

    monkeypatch.setattr(managed_storage, "_generate_thumbnail", counting)
    return seen


@pytest.fixture
def s3() -> _CountingS3:
    return _CountingS3()


@pytest.fixture
def build(s3: _CountingS3) -> Callable[..., ManagedStorage]:
    """A new ``ManagedStorage`` over the shared fake bucket: a new instance is a simulated restart."""

    def _build(cap: int = 2) -> ManagedStorage:
        cfg = ManagedStorageConfig(
            access_key_id=ACCESS_KEY,
            secret_access_key=SECRET_KEY,
            endpoint_url="https://example.r2.local",
            bucket="bucket-a",
            region="auto",
        )
        settings = RuntimeSettings(thumbnail_max_concurrency=cap, thumbnail_cache_ttl_seconds=900.0)
        with patch("publisher_v2.services.managed_storage.boto3") as boto:
            boto.client = MagicMock(return_value=s3)
            return ManagedStorage(cfg, settings=settings)

    return _build


def _payloads(caplog: pytest.LogCaptureFixture) -> list[tuple[int, dict[str, Any]]]:
    out: list[tuple[int, dict[str, Any]]] = []
    for rec in caplog.records:
        if rec.name != _LOGGER:
            continue
        try:
            payload = json.loads(rec.getMessage())
        except ValueError:
            continue
        out.append((rec.levelno, payload))
    return out


W256 = ThumbnailSize.W256H256


# --- AC5 -------------------------------------------------------------------------------------


async def test_stored_thumbnail_served_without_original_download(s3, build, renders) -> None:  # type: ignore[no-untyped-def]
    """AC5: a stored thumbnail costs exactly one GetObject (of itself): no HEAD, no original, no render."""
    etag = s3.add(ORIGINAL, _png("red"))
    stored = b"\xff\xd8stored-thumbnail-bytes"
    s3.add(_store_key(etag), stored)
    storage = build()

    data, effective = await storage.get_thumbnail_with_etag(FOLDER, "img.jpg", size=W256, version=etag)

    assert data == stored
    assert effective == etag
    assert s3.calls == [("get_object", _store_key(etag))]
    assert renders == []

    # The bytes are now in the in-memory cache: the next request costs nothing at all.
    s3.calls.clear()
    assert await storage.get_thumbnail(FOLDER, "img.jpg", size=W256, version=etag) == stored
    assert s3.calls == []
    assert renders == []


# --- AC6 -------------------------------------------------------------------------------------


async def test_rendered_thumbnail_is_persisted_and_survives_restart(s3, build, renders) -> None:  # type: ignore[no-untyped-def]
    """AC6: a render is written under the downloaded ETag, inside the render gate, and outlives the instance."""
    etag = s3.add(ORIGINAL, _png("red"))
    gate_held_during_write: list[bool] = []

    def _on_put(key: str) -> None:
        if key.startswith("Photos/_thumbs/"):
            gate = managed_storage._RENDER_GATE
            gate_held_during_write.append(gate is not None and gate[1].locked())

    s3.on_put = _on_put
    first = build(cap=1)  # cap 1: the gate is "locked" exactly while a render holds the slot

    data, effective = await first.get_thumbnail_with_etag(FOLDER, "img.jpg", size=W256)

    assert renders == ["w256h256"]
    assert effective == etag
    store_puts = [p for p in s3.puts if p["Key"].startswith("Photos/_thumbs/")]
    assert [p["Key"] for p in store_puts] == [_store_key(etag)]
    assert store_puts[0]["ContentType"] == "image/jpeg"
    assert store_puts[0]["Body"] == data
    assert gate_held_during_write == [True], "the store write must happen inside the PUB-091 render gate"

    # Simulated restart, request carrying the version: served from the store, no HEAD, no render.
    s3.calls.clear()
    restarted = build()
    data_v, effective_v = await restarted.get_thumbnail_with_etag(FOLDER, "img.jpg", size=W256, version=etag)
    assert (data_v, effective_v) == (data, etag)
    assert s3.calls == [("get_object", _store_key(etag))]

    # Another restart, request without a version: one HEAD of the original, then the store read.
    s3.calls.clear()
    again = build()
    data_n, effective_n = await again.get_thumbnail_with_etag(FOLDER, "img.jpg", size=W256)
    assert (data_n, effective_n) == (data, etag)
    assert s3.calls == [("head_object", ORIGINAL), ("get_object", _store_key(etag))]
    assert renders == ["w256h256"], "nothing may render after the restart"


# --- AC7 -------------------------------------------------------------------------------------


async def test_store_write_uses_downloaded_etag_not_requested_version(s3, build, renders) -> None:  # type: ignore[no-untyped-def]
    """AC7: the store key is the ETag the GetObject of the original returned, never the requested version."""
    old = _md5(_png("red"))
    new = s3.add(ORIGINAL, _png("blue"))  # the original was replaced since the listing was cached
    assert old != new
    storage = build()

    data, effective = await storage.get_thumbnail_with_etag(FOLDER, "img.jpg", size=W256, version=old)

    assert effective == new
    assert renders == ["w256h256"]
    assert s3.count("get_object", _store_key(old)) == 1  # looked for <old>, missed
    store_writes = [k for k in s3.keys("put_object") if k.startswith("Photos/_thumbs/")]
    assert store_writes == [_store_key(new)]
    assert _store_key(old) not in s3.objects
    assert s3.objects[_store_key(new)][0] == data


# --- AC8 -------------------------------------------------------------------------------------


async def test_memory_entry_with_other_etag_is_not_served_for_version(s3, build, renders) -> None:  # type: ignore[no-untyped-def]
    """AC8: a fresh memory entry for another ETag is skipped for ``version``; a matching one costs nothing."""
    etag_a = s3.add(ORIGINAL, _png("red"))
    storage = build()
    old_bytes, old_etag = await storage.get_thumbnail_with_etag(FOLDER, "img.jpg", size=W256)
    assert old_etag == etag_a

    # The original changes behind this instance's back (another worker): no invalidation here,
    # and the memory entry is well inside its TTL.
    etag_b = s3.add(ORIGINAL, _png("blue"))
    s3.calls.clear()
    renders.clear()

    new_bytes, effective = await storage.get_thumbnail_with_etag(FOLDER, "img.jpg", size=W256, version=etag_b)

    assert new_bytes != old_bytes
    assert effective == etag_b
    assert renders == ["w256h256"]
    gets = s3.keys("get_object")
    assert _store_key(etag_b) in gets and ORIGINAL in gets
    assert gets.index(_store_key(etag_b)) < gets.index(ORIGINAL), "the store is tried before a render"

    # Now the entry's ETag equals the requested version: served from memory, no storage call.
    s3.calls.clear()
    renders.clear()
    data, effective = await storage.get_thumbnail_with_etag(FOLDER, "img.jpg", size=W256, version=etag_b)
    assert (data, effective) == (new_bytes, etag_b)
    assert s3.calls == []
    assert renders == []


# --- AC9 -------------------------------------------------------------------------------------


async def test_changed_photo_gets_new_thumbnail(s3, build, renders) -> None:  # type: ignore[no-untyped-def]
    """AC9: a replaced photo renders and stores a new thumbnail; the old ETag's thumbnail is never served."""
    etag_a = s3.add(ORIGINAL, _png("red"))
    storage = build()
    red_thumb, _ = await storage.get_thumbnail_with_etag(FOLDER, "img.jpg", size=W256)
    assert _store_key(etag_a) in s3.objects

    # Replaced through the app's own write path (which invalidates the memory entry).
    blue = _png("blue")
    await storage.put_object(ORIGINAL, blue, "image/png")
    etag_b = _md5(blue)
    s3.calls.clear()
    renders.clear()

    blue_thumb, effective = await storage.get_thumbnail_with_etag(FOLDER, "img.jpg", size=W256)

    assert effective == etag_b
    assert blue_thumb != red_thumb
    assert renders == ["w256h256"]
    assert s3.objects[_store_key(etag_b)][0] == blue_thumb
    assert s3.objects[_store_key(etag_a)][0] == red_thumb  # the old one is left alone (no pruning)
    assert s3.count("get_object", _store_key(etag_a)) == 0, "the old ETag's thumbnail was consulted"

    # After a restart the same holds, with or without the new version.
    for version in (None, etag_b):
        s3.calls.clear()
        data, effective = await build().get_thumbnail_with_etag(FOLDER, "img.jpg", size=W256, version=version)
        assert (data, effective) == (blue_thumb, etag_b)
        assert s3.count("get_object", _store_key(etag_a)) == 0


# --- AC11 ------------------------------------------------------------------------------------


async def test_store_miss_is_silent_and_not_retried(s3, build, renders, caplog) -> None:  # type: ignore[no-untyped-def]
    """AC11: ``NoSuchKey`` on the store read is a plain miss: no warning, no retry, then a render."""
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    etag = s3.add(ORIGINAL, _png("red"))

    for version in (etag, None):  # with the version, and through the HEAD path
        s3.calls.clear()
        renders.clear()
        caplog.clear()
        s3.objects.pop(_store_key(etag), None)

        data, effective = await build().get_thumbnail_with_etag(FOLDER, "img.jpg", size=W256, version=version)

        assert data and effective == etag
        assert s3.count("get_object", _store_key(etag)) == 1, "a store miss must not be retried"
        assert renders == ["w256h256"]
        assert not [r for r in caplog.records if r.name == _LOGGER and r.levelno >= logging.WARNING]
        assert not [p for _lvl, p in _payloads(caplog) if p.get("message") == "thumbnail_store_error"]


@pytest.mark.parametrize("op", ["read", "write"])
@pytest.mark.parametrize(
    "error",
    [
        pytest.param(lambda operation: _client_error("AccessDenied", 403, operation), id="access_denied"),
        pytest.param(lambda operation: _client_error("InternalError", 500, operation), id="internal_error"),
    ],
)
async def test_thumbnail_store_failure_still_serves_thumbnail(s3, build, renders, caplog, op, error) -> None:  # type: ignore[no-untyped-def]
    """AC11: any other store error still returns the rendered thumbnail and logs one WARNING, credential-free."""
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    etag = s3.add(ORIGINAL, _png("red"))
    if op == "read":
        s3.errors[("get_object", _store_key(etag))] = error("GetObject")
    else:
        s3.errors[("put_object", _store_key(etag))] = error("PutObject")
    storage = build()

    data, effective = await storage.get_thumbnail_with_etag(FOLDER, "img.jpg", size=W256, version=etag)

    assert data, "the thumbnail must still be served"
    assert effective == etag
    assert renders == ["w256h256"]
    with Image.open(io.BytesIO(data)) as img:
        assert img.format == "JPEG"

    warnings = [(lvl, p) for lvl, p in _payloads(caplog) if p.get("message") == "thumbnail_store_error"]
    assert len(warnings) == 1, warnings
    level, payload = warnings[0]
    assert level == logging.WARNING
    assert payload["op"] == op
    assert payload["size"] == "w256h256"
    assert payload.get("key")
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert ACCESS_KEY not in text and SECRET_KEY not in text


# --- AC15 ------------------------------------------------------------------------------------


async def test_thumbnail_store_is_not_listed_as_images(s3, build, renders) -> None:  # type: ignore[no-untyped-def]
    """AC15: stored thumbnails never show up in the image listings the web layer builds on."""
    s3.add(ORIGINAL, _png("red"))
    s3.add("Photos/other.png", _png("green"))
    storage = build()
    for name in ("img.jpg", "other.png"):
        for size in (ThumbnailSize.W256H256, ThumbnailSize.W960H640):
            await storage.get_thumbnail(FOLDER, name, size=size, version=None)
    stored = [k for k in s3.objects if k.startswith("Photos/_thumbs/")]
    assert len(stored) == 4, f"expected the four renders to be stored, found {stored}"

    assert sorted(await storage.list_images(FOLDER)) == ["img.jpg", "other.png"]
    assert sorted(name for name, _etag in await storage.list_images_with_hashes(FOLDER)) == ["img.jpg", "other.png"]
    page = await storage.list_objects("Photos/")
    assert sorted(item["key"] for item in page["items"]) == ["Photos/img.jpg", "Photos/other.png"]


# --- AC17 ------------------------------------------------------------------------------------

_SOURCES = {"thumbnail_memory_hit", "thumbnail_store_hit", "thumbnail_render"}


async def test_thumbnail_source_is_logged_once(s3, build, renders, caplog) -> None:  # type: ignore[no-untyped-def]
    """AC17: each request logs exactly one source line; a store write logs ``thumbnail_store_write``."""
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    etag = s3.add(ORIGINAL, _png("red"))
    storage = build()

    def _sources() -> list[tuple[int, dict[str, Any]]]:
        return [(lvl, p) for lvl, p in _payloads(caplog) if p.get("message") in _SOURCES]

    # Cold: a render, and the write of its result.
    data = await storage.get_thumbnail(FOLDER, "img.jpg", size=W256)
    [(level, payload)] = _sources()
    assert (level, payload["message"]) == (logging.INFO, "thumbnail_render")
    assert payload["key"] and payload["size"] == "w256h256"
    writes = [(lvl, p) for lvl, p in _payloads(caplog) if p.get("message") == "thumbnail_store_write"]
    assert len(writes) == 1
    assert writes[0][0] == logging.INFO
    assert writes[0][1]["key"] and writes[0][1]["size"] == "w256h256"
    assert writes[0][1]["bytes"] == len(data)

    # Warm memory: a DEBUG memory hit, nothing else.
    caplog.clear()
    await storage.get_thumbnail(FOLDER, "img.jpg", size=W256, version=etag)
    [(level, payload)] = _sources()
    assert (level, payload["message"]) == (logging.DEBUG, "thumbnail_memory_hit")
    assert payload["key"] and payload["size"] == "w256h256"

    # After a restart: an INFO store hit, and no write.
    caplog.clear()
    await build().get_thumbnail(FOLDER, "img.jpg", size=W256, version=etag)
    [(level, payload)] = _sources()
    assert (level, payload["message"]) == (logging.INFO, "thumbnail_store_hit")
    assert payload["key"] and payload["size"] == "w256h256"
    assert not [p for _lvl, p in _payloads(caplog) if p.get("message") == "thumbnail_store_write"]


# --- review fixes ------------------------------------------------------------------------------


async def test_replacing_memory_entry_keeps_byte_budget_exact(s3, build, renders) -> None:  # type: ignore[no-untyped-def]
    """AC5/AC8 review fix: a version miss replaces the memory entry; its old bytes must leave the budget.

    The byte counter is what evicts under ``WEB_THUMBNAIL_CACHE_MAX_BYTES``. Counting a replaced
    entry twice drifts it upward on every photo change until the cache evicts everything.
    """
    storage = build()
    etag_a = s3.add(ORIGINAL, _png("red"))
    await storage.get_thumbnail_with_etag(FOLDER, "img.jpg", size=W256, version=etag_a)

    etag_b = s3.add(ORIGINAL, _png("blue"))  # changed behind this instance's back
    data, effective = await storage.get_thumbnail_with_etag(FOLDER, "img.jpg", size=W256, version=etag_b)
    assert effective == etag_b

    assert len(storage._thumb_cache) == 1
    assert storage._thumb_cache_bytes == sum(len(entry[0]) for entry in storage._thumb_cache.values())
    assert storage._thumb_cache_bytes == len(data)


async def test_render_labels_memory_and_store_with_downloaded_etag_not_head(s3, build, renders) -> None:  # type: ignore[no-untyped-def]
    """AC7 review fix: if the original changes between HEAD (X) and GET (Y), everything is labelled Y.

    The rendered bytes come from the GET, so the store key, the memory entry and the reported
    effective ETag must all name Y; labelling memory with X would let a later ``version=X``
    request receive Y's bytes as "immutable".
    """
    etag_y = s3.add(ORIGINAL, _png("blue"))  # what the GET returns
    etag_x = _md5(_png("red"))  # what the HEAD saw a moment earlier
    assert etag_x != etag_y
    real_head = s3.head_object

    def _stale_head(**kwargs: Any) -> dict[str, Any]:
        resp = real_head(**kwargs)
        if kwargs["Key"] == ORIGINAL:
            resp = {**resp, "ETag": f'"{etag_x}"'}
        return resp

    s3.head_object = _stale_head
    storage = build()

    data, effective = await storage.get_thumbnail_with_etag(FOLDER, "img.jpg", size=W256)

    assert renders == ["w256h256"]
    assert effective == etag_y
    store_writes = [k for k in s3.keys("put_object") if k.startswith("Photos/_thumbs/")]
    assert store_writes == [_store_key(etag_y)]
    cache_key = ("https://example.r2.local", "bucket-a", ORIGINAL, "w256h256")
    stored_bytes, _stored_at, memory_etag = storage._thumb_cache[cache_key]
    assert (stored_bytes, memory_etag) == (data, etag_y)


# --- PUB-093: thread-wait and store-get timings on the store-hit line ---------------------------


def _store_hits(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [p for _lvl, p in _payloads(caplog) if p.get("message") == "thumbnail_store_hit"]


async def test_store_hit_log_carries_thread_wait_and_get_timings(s3, build, renders, caplog) -> None:  # type: ignore[no-untyped-def]
    """PUB-093 AC1: with the only worker busy for 50 ms and a 30 ms GET, both waits are on the line.

    Real delays, no patched clock: asyncio and tenacity read the same ``time.monotonic``.
    """
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    etag = s3.add(ORIGINAL, _png("red"))
    s3.add(_store_key(etag), b"\xff\xd8stored-thumbnail-bytes")
    real_get = s3.get_object

    def _slow_get(**kwargs: Any) -> dict[str, Any]:
        time.sleep(0.03)
        return real_get(**kwargs)

    s3.get_object = _slow_get
    storage = build()

    loop = asyncio.get_running_loop()
    previous = getattr(loop, "_default_executor", None)
    if previous is not None:
        previous.shutdown(wait=False)
    # Function-scoped loop: this one-worker pool dies with the test's loop.
    loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
    busy = loop.run_in_executor(None, time.sleep, 0.05)
    try:
        data = await storage.get_thumbnail(FOLDER, "img.jpg", size=W256, version=etag)
    finally:
        await busy

    assert data == b"\xff\xd8stored-thumbnail-bytes"
    assert renders == []
    [payload] = _store_hits(caplog)
    assert isinstance(payload["thread_wait_ms"], int)
    assert isinstance(payload["store_get_ms"], int)
    assert payload["thread_wait_ms"] >= 40, payload
    assert payload["store_get_ms"] >= 25, payload


async def test_store_hit_timings_describe_successful_retry_attempt(s3, build, renders, caplog) -> None:  # type: ignore[no-untyped-def]
    """PUB-093 AC2: a 60 ms failed attempt is not counted; ``store_get_ms`` is the retry's own value."""
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    etag = s3.add(ORIGINAL, _png("red"))
    key = _store_key(etag)
    s3.add(key, b"\xff\xd8stored-thumbnail-bytes")
    s3.once_errors[("get_object", key)] = EndpointConnectionError(endpoint_url="https://example.r2.local")
    real_get = s3.get_object
    attempts: list[int] = []

    def _slow_first_get(**kwargs: Any) -> dict[str, Any]:
        attempts.append(1)
        if len(attempts) == 1:
            time.sleep(0.06)  # then the one-shot error raises inside real_get
        return real_get(**kwargs)

    s3.get_object = _slow_first_get
    storage = build()

    data = await storage.get_thumbnail(FOLDER, "img.jpg", size=W256, version=etag)

    assert data == b"\xff\xd8stored-thumbnail-bytes"
    assert s3.count("get_object", key) == 2, "setup: the first GET must fail and be retried once"
    assert renders == []
    [payload] = _store_hits(caplog)
    assert isinstance(payload["store_get_ms"], int)
    assert payload["store_get_ms"] < 50, payload


async def test_store_hit_log_fields_are_exactly_key_size_and_timings(s3, build, renders, caplog) -> None:  # type: ignore[no-untyped-def]
    """PUB-093 AC3: the store-hit line carries only these fields; no credential, URL or body."""
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    etag = s3.add(ORIGINAL, _png("red"))
    stored = b"\xff\xd8stored-thumbnail-bytes"
    s3.add(_store_key(etag), stored)

    await build().get_thumbnail(FOLDER, "img.jpg", size=W256, version=etag)

    [payload] = _store_hits(caplog)
    assert set(payload) == {"timestamp", "message", "key", "size", "thread_wait_ms", "store_get_ms"}
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert ACCESS_KEY not in text and SECRET_KEY not in text
    assert "X-Amz-" not in text
