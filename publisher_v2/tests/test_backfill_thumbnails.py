"""PUB-092 AC16: ``publisher_v2.tools.backfill_thumbnails`` pre-builds a tenant's thumbnail store.

``backfill(storage, prefix, dry_run=...)`` runs on the real ``ManagedStorage``; only the boto3
S3 client is faked (an in-memory bucket with real MD5 ETags that records every call). The module
is imported inside each test so the rest of the suite collects before it exists.

Counting unit (assumed, see the PUB-092 test report): ``built``/``skipped``/``failed`` and
``would_build`` count thumbnails, i.e. one per (image, size); every image has two sizes.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess  # nosec B404 - fixed argv, no shell
import sys
import threading
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError
from PIL import Image

from publisher_v2.config.runtime_settings import RuntimeSettings
from publisher_v2.config.schema import ManagedStorageConfig
from publisher_v2.services import managed_storage
from publisher_v2.services.managed_storage import ManagedStorage

SIZES = ("w256h256", "w960h640")
SRC = Path(__file__).resolve().parents[1] / "src"


def _png(color: str) -> bytes:
    buf = io.BytesIO()
    with Image.new("RGB", (400, 300), color=color) as img:
        img.save(buf, format="PNG")
    return buf.getvalue()


def _md5(body: bytes) -> str:
    return hashlib.md5(body, usedforsecurity=False).hexdigest()


def _store_key(etag: str, size: str) -> str:
    return f"Photos/_thumbs/{size}/{etag}.{managed_storage.THUMBNAIL_RENDER_VERSION}.jpg"


class _CountingS3:
    """In-memory boto3 S3 client recording every call as ``(operation, key)`` (local copy, not shared)."""

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.calls: list[tuple[str, str]] = []
        self._lock = threading.Lock()

    def add(self, key: str, body: bytes) -> str:
        self.objects[key] = (body, f'"{_md5(body)}"')
        return _md5(body)

    def count(self, operation: str, key: str | None = None) -> int:
        return sum(1 for op, k in self.calls if op == operation and (key is None or k == key))

    def _record(self, operation: str, key: str) -> None:
        with self._lock:
            self.calls.append((operation, key))

    @staticmethod
    def _missing(code: str, operation: str) -> ClientError:
        return ClientError(
            {"Error": {"Code": code, "Message": "Not Found"}, "ResponseMetadata": {"HTTPStatusCode": 404}}, operation
        )

    def head_object(self, **kwargs: Any) -> dict[str, Any]:
        key = kwargs["Key"]
        self._record("head_object", key)
        if key not in self.objects:
            raise self._missing("404", "HeadObject")
        body, etag = self.objects[key]
        return {"ETag": etag, "ContentLength": len(body), "LastModified": None}

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        key = kwargs["Key"]
        self._record("get_object", key)
        if key not in self.objects:
            raise self._missing("NoSuchKey", "GetObject")
        body, etag = self.objects[key]
        return {"Body": io.BytesIO(body), "ETag": etag, "ContentLength": len(body)}

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        key = kwargs["Key"]
        body = kwargs["Body"]
        data = body.read() if hasattr(body, "read") else bytes(body)
        self._record("put_object", key)
        self.objects[key] = (data, f'"{_md5(data)}"')
        return {"ETag": f'"{_md5(data)}"'}

    def copy_object(self, **kwargs: Any) -> dict[str, Any]:
        self._record("copy_object", kwargs["Key"])
        return {}

    def delete_object(self, **kwargs: Any) -> dict[str, Any]:
        self._record("delete_object", kwargs["Key"])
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
    monkeypatch.setattr(managed_storage, "_RENDER_GATE", None)
    monkeypatch.setattr(managed_storage, "_managed_wait", lambda _state: 0.0)


class _Peak:
    def __init__(self) -> None:
        self.now = 0
        self.peak = 0
        self.total = 0
        self.lock = threading.Lock()


@pytest.fixture
def renders(monkeypatch: pytest.MonkeyPatch) -> _Peak:
    """Count Pillow renders and the most that ran at once (they run in worker threads)."""
    state = _Peak()
    real = managed_storage._generate_thumbnail

    def counting(image_bytes: bytes, size_str: str, fmt_str: str) -> bytes:
        with state.lock:
            state.now += 1
            state.total += 1
            state.peak = max(state.peak, state.now)
        try:
            import time

            time.sleep(0.01)  # long enough for concurrent renders to overlap
            return real(image_bytes, size_str, fmt_str)
        finally:
            with state.lock:
                state.now -= 1

    monkeypatch.setattr(managed_storage, "_generate_thumbnail", counting)
    return state


def _seed(s3: _CountingS3) -> dict[str, str]:
    """Three images directly in Photos/ (alpha already fully stored), plus things that are not images."""
    etags = {
        "alpha.jpg": s3.add("Photos/alpha.jpg", _png("red")),
        "bravo.jpg": s3.add("Photos/bravo.jpg", _png("green")),
        "charlie.png": s3.add("Photos/charlie.png", _png("blue")),
    }
    for size in SIZES:
        s3.add(_store_key(etags["alpha.jpg"], size), b"\xff\xd8already-stored-" + size.encode())
    s3.add("Photos/alpha.txt", b"caption sidecar")
    s3.add("Photos/archive/old.jpg", _png("white"))  # nested: not directly in the folder
    return etags


def _storage(s3: _CountingS3, cap: int = 2) -> ManagedStorage:
    cfg = ManagedStorageConfig(
        access_key_id="k", secret_access_key="s", endpoint_url="https://example.r2.local", bucket="b", region="auto"
    )
    with patch("publisher_v2.services.managed_storage.boto3") as boto:
        boto.client = MagicMock(return_value=s3)
        return ManagedStorage(cfg, settings=RuntimeSettings(thumbnail_max_concurrency=cap))


async def test_backfill_skips_existing_and_builds_missing(renders: _Peak) -> None:
    """AC16: missing thumbnails are built through ``get_thumbnail`` under the listing ETag; stored ones are skipped."""
    from publisher_v2.tools.backfill_thumbnails import backfill

    s3 = _CountingS3()
    etags = _seed(s3)
    storage = _storage(s3, cap=2)

    versions_seen: list[tuple[str, str | None]] = []
    real_with_etag = storage.get_thumbnail_with_etag

    async def spy(folder, filename, size=None, format=None, version=None):  # type: ignore[no-untyped-def]
        versions_seen.append((filename, version))
        kwargs = {"version": version}
        if size is not None:
            kwargs["size"] = size
        if format is not None:
            kwargs["format"] = format
        return await real_with_etag(folder, filename, **kwargs)

    storage.get_thumbnail_with_etag = spy  # type: ignore[method-assign]

    result = await backfill(storage, "Photos", dry_run=False)

    assert result == {"built": 4, "skipped": 2, "failed": 0}
    for name in ("bravo.jpg", "charlie.png"):
        for size in SIZES:
            assert _store_key(etags[name], size) in s3.objects, (name, size)
    # Skips cost one HEAD on each store key and never touch the original.
    for size in SIZES:
        assert s3.count("head_object", _store_key(etags["alpha.jpg"], size)) == 1
    assert s3.count("get_object", "Photos/alpha.jpg") == 0
    # Nothing outside the folder's images is touched, and nothing is stored for them.
    assert not [k for op, k in s3.calls if "archive/" in k or k.endswith(".txt")]
    assert renders.total == 4
    assert renders.peak <= 2, "more renders ran at once than WEB_THUMBNAIL_MAX_CONCURRENCY"
    # One render path: builds go through ManagedStorage's thumbnail call, versioned by the listing ETag.
    assert sorted(set(versions_seen)) == [("bravo.jpg", etags["bravo.jpg"]), ("charlie.png", etags["charlie.png"])]

    # A second run builds nothing and writes nothing.
    s3.calls.clear()
    again = await backfill(_storage(s3, cap=2), "Photos", dry_run=False)
    assert again == {"built": 0, "skipped": 6, "failed": 0}
    assert s3.count("put_object") == 0
    assert renders.total == 4


async def test_backfill_dry_run_writes_nothing(
    renders: _Peak, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC16: ``--dry-run`` makes no writes and reports what it would build, also through ``main``."""
    from publisher_v2.tools.backfill_thumbnails import backfill, main

    s3 = _CountingS3()
    _seed(s3)
    before = dict(s3.objects)

    result = await backfill(_storage(s3), "Photos", dry_run=True)

    assert result["would_build"] == 4
    assert result["built"] == 0
    assert result["skipped"] == 2
    assert result["failed"] == 0
    assert s3.count("put_object") == s3.count("copy_object") == s3.count("delete_object") == 0
    assert s3.objects == before

    # The CLI: credentials from the environment, a JSON summary on stdout, still no writes.
    for key, value in {
        "R2_ACCESS_KEY_ID": "ak",
        "R2_SECRET_ACCESS_KEY": "sk",  # pragma: allowlist secret
        "R2_ENDPOINT_URL": "https://example.r2.local",
        "R2_BUCKET_NAME": "b",
    }.items():
        monkeypatch.setenv(key, value)
    s3.calls.clear()
    with patch("publisher_v2.services.managed_storage.boto3") as boto:
        boto.client = MagicMock(return_value=s3)
        code = await _run_main_in_thread(main, ["--prefix", "/Photos", "--dry-run"])

    assert code == 0
    summaries = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip().startswith("{")]
    summary = next(s for s in summaries if "built" in s)
    assert summary["built"] == 0 and summary["skipped"] == 2 and summary["failed"] == 0
    assert summary["would_build"] == 4
    assert s3.count("put_object") == 0
    assert s3.objects == before


async def _run_main_in_thread(main, argv: list[str]) -> int:  # type: ignore[no-untyped-def]
    """``main`` is synchronous and may start its own event loop, so run it off this test's loop."""
    import asyncio

    return await asyncio.to_thread(main, argv)


async def test_backfill_counts_failed_when_store_write_does_not_land(
    renders: _Peak, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC16 review fix: a thumbnail whose store PUT fails was not built; it counts as ``failed``.

    The web path swallows store-write errors (AC11) and still serves the render, but the
    backfill's only job is the stored object, so ``built`` must mean "now in the store", and
    the CLI must exit non-zero.
    """
    from publisher_v2.tools.backfill_thumbnails import backfill, main

    s3 = _CountingS3()
    _seed(s3)
    real_put = s3.put_object

    def _denied_for_store(**kwargs: Any) -> dict[str, Any]:
        if "/_thumbs/" in kwargs["Key"]:
            s3._record("put_object", kwargs["Key"])
            raise ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "denied"}, "ResponseMetadata": {"HTTPStatusCode": 403}},
                "PutObject",
            )
        return real_put(**kwargs)

    s3.put_object = _denied_for_store  # type: ignore[method-assign]

    result = await backfill(_storage(s3), "Photos", dry_run=False)

    assert result == {"built": 0, "skipped": 2, "failed": 4}
    assert not [
        k for k in s3.objects if k.startswith("Photos/_thumbs/") and "already-stored" not in str(s3.objects[k][0])
    ]

    for key, value in {
        "R2_ACCESS_KEY_ID": "ak",
        "R2_SECRET_ACCESS_KEY": "sk",  # pragma: allowlist secret
        "R2_ENDPOINT_URL": "https://example.r2.local",
        "R2_BUCKET_NAME": "b",
    }.items():
        monkeypatch.setenv(key, value)
    with patch("publisher_v2.services.managed_storage.boto3") as boto:
        boto.client = MagicMock(return_value=s3)
        code = await _run_main_in_thread(main, ["--prefix", "/Photos"])

    assert code == 1
    summaries = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip().startswith("{")]
    summary = next(s for s in summaries if "built" in s)
    assert summary["failed"] == 4 and summary["built"] == 0


def test_pub056_backfill_help_runs(tmp_path: Path) -> None:
    """PUB-056 AC4a: the documented module invocation starts in a fresh interpreter."""
    done = subprocess.run(  # noqa: S603  # nosec B603 - fixed argv, no shell
        [sys.executable, "-m", "publisher_v2.tools.backfill_thumbnails", "--help"],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(SRC)},
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert done.returncode == 0, done.stderr
    assert "--prefix" in done.stdout and "--dry-run" in done.stdout


async def test_pub056_storage_env_maps_each_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    """PUB-056: each ``R2_*`` variable reaches its own client argument, and the bucket every request."""
    from publisher_v2.tools._managed_storage_env import build_managed_storage_from_env

    for name in ("ACCESS_KEY_ID", "SECRET_ACCESS_KEY", "ENDPOINT_URL", "BUCKET_NAME", "REGION"):
        monkeypatch.setenv(f"R2_{name}", f"value-of-{name}")

    with patch("publisher_v2.services.managed_storage.boto3") as boto:
        storage = build_managed_storage_from_env()
        await storage.put_object("k", b"data", "image/jpeg")

    arguments = boto.client.call_args.kwargs
    assert {name: value for name, value in arguments.items() if name != "config"} == {
        "aws_access_key_id": "value-of-ACCESS_KEY_ID",
        "aws_secret_access_key": "value-of-SECRET_ACCESS_KEY",  # pragma: allowlist secret
        "endpoint_url": "value-of-ENDPOINT_URL",
        "region_name": "value-of-REGION",
    }
    assert boto.client.return_value.put_object.call_args.kwargs["Bucket"] == "value-of-BUCKET_NAME"
