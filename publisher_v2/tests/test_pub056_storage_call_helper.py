"""PUB-056 part B (#274): every S3 call of ``ManagedStorage`` goes through one helper.

One place translates errors, retries transient faults per S3 call, and moves objects. The real
``ManagedStorage`` runs over one of three fakes of the store:

- a ``MagicMock`` client scripted per request (call order and faults);
- ``CatalogS3``, an in-memory bucket (state after a failed move);
- a real boto3 client against a loopback HTTP server (what really goes over the wire).
"""

from __future__ import annotations

import ast
import io
import secrets
import threading
from collections.abc import Awaitable, Callable, Iterable, Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import repeat
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    ConnectionClosedError,
    EndpointConnectionError,
    IncompleteReadError,
    ReadTimeoutError,
    ResponseStreamingError,
)
from catalog_fakes import CatalogS3, image, managed_storage

from publisher_v2.config.schema import ManagedStorageConfig
from publisher_v2.core.exceptions import StorageError
from publisher_v2.services.managed_storage import ManagedStorage
from publisher_v2.services.storage_protocol import FileMetadata

SRC = Path(__file__).resolve().parents[1] / "src" / "publisher_v2"

ENDPOINT = "https://storage.invalid"
FOLDER = "tenant/images"
PREFIX = f"{FOLDER}/"
IMAGE_KEY = f"{FOLDER}/a.jpg"
SIDECAR_KEY = f"{FOLDER}/a.txt"
DATA = b"stored-bytes"
FINGERPRINT = "0123456789abcdef" * 2

StorageCall = Callable[[ManagedStorage], Awaitable[Any]]
# (S3 operation, key). A copy is named by its source key, a listing by its prefix.
Request = tuple[str, str]


def _config(endpoint: str = ENDPOINT) -> ManagedStorageConfig:
    return ManagedStorageConfig(
        access_key_id=secrets.token_hex(10),
        secret_access_key=secrets.token_hex(20),
        endpoint_url=endpoint,
        bucket="test-bucket",
        region="auto",
    )


def _client_error(code: str, status: int) -> ClientError:
    response: Any = {"Error": {"Code": code, "Message": code}, "ResponseMetadata": {"HTTPStatusCode": status}}
    return ClientError(response, "Operation")


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("publisher_v2.services.managed_storage._managed_wait", lambda _state: 0.0)


class _Script:
    """Answers a ``MagicMock`` S3 client and records every request, in order.

    ``faults[request]`` holds the errors the next such requests raise; ``body_faults[request]`` the
    errors raised while the body of a GET is read. Any other request succeeds.
    """

    def __init__(self) -> None:
        self.requests: list[Request] = []
        self.faults: dict[Request, Iterator[Exception]] = {}
        self.body_faults: dict[Request, Iterator[Exception]] = {}
        self.uploaded: list[bytes] = []
        self.client = MagicMock()
        self.client.get_paginator.return_value.paginate.side_effect = self._pages
        self.client.list_objects_v2.side_effect = lambda **kw: self._answer(
            "list", kw["Prefix"], self._page(kw["Prefix"])
        )
        self.client.get_object.side_effect = self._get
        self.client.head_object.side_effect = lambda **kw: self._answer(
            "head", kw["Key"], {"ETag": '"e1"', "ContentLength": len(DATA)}
        )
        self.client.put_object.side_effect = self._put
        self.client.copy_object.side_effect = lambda **kw: self._answer("copy", kw["CopySource"]["Key"], {})
        self.client.delete_object.side_effect = lambda **kw: self._answer("delete", kw["Key"], {})

    def fail(self, request: Request, errors: Iterable[Exception], *, in_body: bool = False) -> None:
        (self.body_faults if in_body else self.faults)[request] = iter(errors)

    def _answer(self, operation: str, key: str, answer: dict[str, Any]) -> dict[str, Any]:
        request = (operation, key)
        self.requests.append(request)
        error = next(self.faults.get(request, iter(())), None)
        if error is not None:
            raise error
        return answer

    @staticmethod
    def _page(prefix: str) -> dict[str, Any]:
        """The image folder lists the image; a stem listing (PUB-107) the image and its sidecar."""
        keys = [IMAGE_KEY] if prefix == PREFIX else [key for key in (IMAGE_KEY, SIDECAR_KEY) if key.startswith(prefix)]
        return {"Contents": [{"Key": key, "Size": len(DATA), "ETag": '"e1"'} for key in keys], "IsTruncated": False}

    def _pages(self, **kwargs: Any) -> Iterator[dict[str, Any]]:
        # As in boto: the request goes out when the page is taken, not when paginate() is called.
        yield self._answer("list", kwargs["Prefix"], self._page(kwargs["Prefix"]))

    def _get(self, **kwargs: Any) -> dict[str, Any]:
        answer = self._answer("get", kwargs["Key"], {"ETag": '"e1"', "ContentLength": len(DATA)})
        error = next(self.body_faults.get(("get", kwargs["Key"]), iter(())), None)
        body: Any = io.BytesIO(DATA)
        if error is not None:
            body = MagicMock()
            body.read.side_effect = error
        return {**answer, "Body": body}

    def _put(self, **kwargs: Any) -> dict[str, Any]:
        body = kwargs["Body"]
        self.uploaded.append(body.read() if hasattr(body, "read") else bytes(body))
        return self._answer("put", kwargs["Key"], {})


@pytest.fixture
def s3() -> _Script:
    return _Script()


@pytest.fixture
def storage(s3: _Script) -> ManagedStorage:
    with patch("publisher_v2.services.managed_storage.boto3") as boto:
        boto.client.return_value = s3.client
        return ManagedStorage(_config())


@dataclass(frozen=True)
class _Method:
    """One storage call, the request of it that is made to fail, and what it returns on success."""

    id: str
    act: StorageCall
    request: Request
    result: Any = None


async def _delete_outcome(storage: ManagedStorage) -> tuple[bool, bool]:
    outcome: Any = await storage.delete_file_with_sidecar(FOLDER, "a.jpg")
    return outcome.found, outcome.sidecar_removed


_RETRIED = [
    _Method("list_images", lambda s: s.list_images(FOLDER), ("list", PREFIX), ["a.jpg"]),
    _Method(
        "list_images_with_hashes", lambda s: s.list_images_with_hashes(FOLDER), ("list", PREFIX), [("a.jpg", "e1")]
    ),
    _Method("download_image", lambda s: s.download_image(FOLDER, "a.jpg"), ("get", IMAGE_KEY), DATA),
    _Method(
        "get_file_metadata",
        lambda s: s.get_file_metadata(FOLDER, "a.jpg"),
        ("head", IMAGE_KEY),
        FileMetadata(file_id=IMAGE_KEY, revision="e1", modified_at=None, size=len(DATA)),
    ),
    _Method("write_sidecar_text", lambda s: s.write_sidecar_text(FOLDER, "a.jpg", "caption"), ("put", SIDECAR_KEY)),
    _Method(
        "download_sidecar_if_exists",
        lambda s: s.download_sidecar_if_exists(FOLDER, "a.jpg"),
        ("get", SIDECAR_KEY),
        DATA,
    ),
    # PUB-107: a move returns the stored filename, a delete what it found and removed.
    _Method(
        "archive_image",
        lambda s: s.archive_image(FOLDER, "a.jpg", f"{FOLDER}/archive"),
        ("copy", IMAGE_KEY),
        "a.jpg",
    ),
    _Method(
        "move_image_with_sidecars",
        lambda s: s.move_image_with_sidecars(FOLDER, "a.jpg", "keep"),
        ("copy", IMAGE_KEY),
        "a.jpg",
    ),
    _Method("delete_file_with_sidecar", _delete_outcome, ("delete", IMAGE_KEY), (True, True)),
    _Method("delete_file_with_sidecar_on_the_sidecar", _delete_outcome, ("delete", SIDECAR_KEY), (True, True)),
    _Method(
        "list_objects",
        lambda s: s.list_objects(PREFIX),
        ("list", PREFIX),
        {
            "items": [{"key": IMAGE_KEY, "size": len(DATA), "last_modified": None, "etag": "e1"}],
            "cursor": None,
            "is_truncated": False,
        },
    ),
    _Method("put_object", lambda s: s.put_object(IMAGE_KEY, DATA, "image/jpeg"), ("put", IMAGE_KEY)),
    _Method("delete_object", lambda s: s.delete_object(IMAGE_KEY), ("delete", IMAGE_KEY)),
    _Method("move_object", lambda s: s.move_object(IMAGE_KEY, f"{FOLDER}/b.jpg"), ("copy", IMAGE_KEY)),
]
_NOT_RETRIED = [
    _Method("object_exists", lambda s: s.object_exists(IMAGE_KEY), ("head", IMAGE_KEY)),
    _Method("sidecar_exists", lambda s: s.sidecar_exists(FOLDER, "a.jpg"), ("head", SIDECAR_KEY)),
]

_TRANSPORT_ERRORS: list[Exception] = [
    EndpointConnectionError(endpoint_url=ENDPOINT),
    ReadTimeoutError(endpoint_url=ENDPOINT),
    ConnectionClosedError(endpoint_url=ENDPOINT),
]


@pytest.mark.parametrize("error", _TRANSPORT_ERRORS, ids=lambda error: type(error).__name__)
@pytest.mark.parametrize("method", [*_RETRIED, *_NOT_RETRIED], ids=lambda method: method.id)
async def test_pub056_transport_errors_become_storage_error(
    storage: ManagedStorage, s3: _Script, method: _Method, error: Exception
) -> None:
    """AC9: a store that cannot be reached surfaces as ``StorageError``, never as a raw botocore error."""
    s3.fail(method.request, repeat(error))

    with pytest.raises((StorageError, BotoCoreError)) as raised:
        await method.act(storage)

    assert isinstance(raised.value, StorageError), f"{type(raised.value).__name__} escaped raw"
    assert raised.value.__cause__ is error


_FAULTS = [
    *(pytest.param(error, False, id=type(error).__name__) for error in _TRANSPORT_ERRORS),
    pytest.param(_client_error("TooManyRequests", 429), False, id="429"),
    pytest.param(_client_error("ServiceUnavailable", 503), False, id="503"),
]
_BODY_FAULTS = [
    pytest.param(IncompleteReadError(actual_bytes=3, expected_bytes=len(DATA)), True, id="short-body"),
    pytest.param(ResponseStreamingError(error="connection dropped"), True, id="dropped-body"),
    pytest.param(ReadTimeoutError(endpoint_url=ENDPOINT), True, id="silent-body"),
]


@pytest.mark.parametrize(
    ("method", "error", "in_body"),
    [
        pytest.param(method, *fault.values, id=f"{method.id}-{fault.id}")
        for method in _RETRIED
        for fault in [*_FAULTS, *(_BODY_FAULTS if method.request[0] == "get" else [])]
    ],
)
async def test_pub056_transient_faults_are_retried_per_call(
    storage: ManagedStorage, s3: _Script, method: _Method, error: Exception, in_body: bool
) -> None:
    """AC9a: two faults, then success: the failing request is sent three times and every request is counted."""
    s3.fail(method.request, [error, error], in_body=in_body)

    result = await method.act(storage)

    assert result == method.result
    assert s3.requests.count(method.request) == 3
    assert {request: s3.requests.count(request) for request in s3.requests if request != method.request} == {
        request: 1 for request in s3.requests if request != method.request
    }, "only the failing request is repeated"
    assert storage.drain_ops_count() == len(s3.requests)


async def test_pub056_retried_upload_resends_the_whole_body(storage: ManagedStorage, s3: _Script) -> None:
    """AC9a: each attempt of a ``bytearray`` upload reads the body from its first byte."""
    error = _client_error("ServiceUnavailable", 503)
    s3.fail(("put", IMAGE_KEY), [error, error])

    await storage.put_object(IMAGE_KEY, bytearray(DATA), "image/jpeg")

    assert s3.uploaded == [DATA, DATA, DATA]


# --- a real boto3 client over loopback ----------------------------------------------------


@pytest.fixture
def unavailable_server(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, list[str]]]:
    """A loopback server that answers every request with 503: its URL and the HTTP methods it received."""
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(name, "127.0.0.1")
    received: list[str] = []

    class _Unavailable(BaseHTTPRequestHandler):
        def _reply(self) -> None:
            received.append(self.command)
            self.send_response(503)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = do_HEAD = _reply  # noqa: N815

        def log_message(self, format: str, *args: Any) -> None:
            """Keep the test output clean."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Unavailable)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", received
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


async def test_pub056_real_client_sends_one_request_per_attempt(
    unavailable_server: tuple[str, list[str]],
) -> None:
    """AC9b: boto resends nothing by itself, so three attempts are three requests and three operations."""
    url, received = unavailable_server
    storage = ManagedStorage(_config(url))
    try:
        with pytest.raises(StorageError):
            await storage.download_image(FOLDER, "a.jpg")
    finally:
        await storage.aclose()

    assert received == ["GET"] * 3
    assert storage.drain_ops_count() == 3


@pytest.mark.parametrize(
    ("act", "answer"),
    [
        pytest.param(lambda s: s.head_object(IMAGE_KEY), None, id="head_object"),
        pytest.param(lambda s: s.exists(IMAGE_KEY), False, id="exists"),
        pytest.param(
            lambda s: s.has_stored_thumbnail(FOLDER, "w256h256", FINGERPRINT), False, id="has_stored_thumbnail"
        ),
        pytest.param(lambda s: s.object_exists(IMAGE_KEY), StorageError, id="object_exists"),
        pytest.param(lambda s: s.sidecar_exists(FOLDER, "a.jpg"), StorageError, id="sidecar_exists"),
    ],
)
async def test_pub056_existence_checks_are_not_retried(
    unavailable_server: tuple[str, list[str]], act: StorageCall, answer: Any
) -> None:
    """AC9a: on a 503 an existence check answers as before, after one request over the wire."""
    url, received = unavailable_server
    storage = ManagedStorage(_config(url))
    try:
        if answer is StorageError:
            with pytest.raises(StorageError):
                await act(storage)
        else:
            assert await act(storage) is answer
    finally:
        await storage.aclose()

    assert received == ["HEAD"]
    assert storage.drain_ops_count() == 1


# --- moves --------------------------------------------------------------------------------

_MOVES = [
    pytest.param(
        lambda s: s.archive_image(FOLDER, "a.jpg", f"{FOLDER}/archive"), f"{FOLDER}/archive", id="archive_image"
    ),
    pytest.param(
        lambda s: s.move_image_with_sidecars(FOLDER, "a.jpg", "keep"), f"{FOLDER}/keep", id="move_image_with_sidecars"
    ),
]
_MOVE_STEPS: list[Request] = [
    ("copy", IMAGE_KEY),
    ("copy", SIDECAR_KEY),
    ("delete", SIDECAR_KEY),
    ("delete", IMAGE_KEY),
]


def _split_listings(requests: list[Request], target: str) -> list[Request]:
    """The requests after the two stem listings (source and destination, PUB-107) a move starts with."""
    assert sorted(requests[:2]) == sorted([("list", f"{FOLDER}/a"), ("list", f"{target}/a")])
    return requests[2:]


@pytest.mark.parametrize(("act", "target"), _MOVES)
async def test_pub056_move_copies_everything_before_deleting(
    storage: ManagedStorage, s3: _Script, act: StorageCall, target: str
) -> None:
    """AC9c: both copies come first; then the sidecar is deleted, and the image last."""
    await act(storage)

    assert _split_listings(s3.requests, target) == _MOVE_STEPS


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(_client_error("AccessDenied", 403), id="403"),
        pytest.param(ReadTimeoutError(endpoint_url=ENDPOINT), id="ReadTimeoutError"),
        pytest.param(EndpointConnectionError(endpoint_url=ENDPOINT), id="EndpointConnectionError"),
    ],
)
@pytest.mark.parametrize(("act", "target"), _MOVES)
async def test_pub056_failed_sidecar_copy_keeps_sources_and_can_be_repeated(
    act: StorageCall, target: str, error: ClientError | BotoCoreError
) -> None:
    """AC9d: a sidecar that cannot be copied fails the move with nothing deleted; a repeat completes it."""
    bucket = CatalogS3()
    bucket.add(IMAGE_KEY, b"image")
    bucket.add(SIDECAR_KEY, b"caption")
    bucket.fail_copy[SIDECAR_KEY] = error
    storage = managed_storage(bucket)

    with pytest.raises(StorageError) as raised:
        await act(storage)

    assert raised.value.__cause__ is error
    assert bucket.count("delete_object") == 0
    assert (bucket.objects[IMAGE_KEY], bucket.objects[SIDECAR_KEY]) == (b"image", b"caption")

    bucket.fail_copy.clear()
    await act(storage)

    assert bucket.objects == {f"{target}/a.jpg": b"image", f"{target}/a.txt": b"caption"}


@pytest.mark.parametrize("step", range(4), ids=["copy_image", "copy_sidecar", "delete_sidecar", "delete_image"])
@pytest.mark.parametrize(("act", "target"), _MOVES)
async def test_pub056_move_retries_only_the_failed_step(
    storage: ManagedStorage, s3: _Script, act: StorageCall, target: str, step: int
) -> None:
    """AC9e: one transient fault repeats that request and no other."""
    s3.fail(_MOVE_STEPS[step], [_client_error("ServiceUnavailable", 503)])

    await act(storage)

    assert _split_listings(s3.requests, target) == [*_MOVE_STEPS[: step + 1], *_MOVE_STEPS[step:]]
    assert storage.drain_ops_count() == 7, "two listings, four steps and one repeat"


async def test_pub056_delete_surfaces_a_refused_sidecar_delete() -> None:
    """PUB-107 AC19 reverses PUB-056's trap 6: a refused sidecar delete raises and the image stays."""
    bucket = CatalogS3()
    bucket.add(IMAGE_KEY, b"image")
    bucket.add(SIDECAR_KEY, b"caption")
    bucket.fail_delete[SIDECAR_KEY] = CatalogS3.error("AccessDenied", "DeleteObject", 403)

    with pytest.raises(StorageError) as raised:
        await managed_storage(bucket).delete_file_with_sidecar(FOLDER, "a.jpg")

    assert raised.value.__cause__ is bucket.fail_delete[SIDECAR_KEY]
    assert bucket.count("delete_object", SIDECAR_KEY) == 1
    assert bucket.count("delete_object", IMAGE_KEY) == 0
    assert bucket.objects == {IMAGE_KEY: b"image", SIDECAR_KEY: b"caption"}


def test_pub056_copy_object_is_called_in_one_place() -> None:
    """AC10: one copy+delete implementation serves every move."""
    places = [
        f"{path.relative_to(SRC)}:{node.lineno}"
        for path in sorted(SRC.rglob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Attribute) and node.attr == "copy_object"
    ]

    assert len(places) == 1, places


# --- thumbnails ---------------------------------------------------------------------------


@pytest.mark.parametrize(("with_version", "heads"), [(True, 0), (False, 1)], ids=["version", "no-version"])
async def test_pub056_cold_thumbnail_costs_one_original_get(with_version: bool, heads: int) -> None:
    """AC11: a render downloads the original once; only a request without ``version`` needs a HEAD."""
    bucket = CatalogS3()
    bucket.add(IMAGE_KEY, image("red"))
    etag = bucket.etag(IMAGE_KEY)
    storage = managed_storage(bucket)

    _data, effective = await storage.get_thumbnail_with_etag(FOLDER, "a.jpg", version=etag if with_version else None)

    assert effective == etag
    assert bucket.count("get_object", IMAGE_KEY) == 1
    assert bucket.count("head_object") == heads
    assert storage.drain_ops_count() == len(bucket.calls)


def test_pub056_last_get_etags_is_gone(storage: ManagedStorage) -> None:
    """AC11: the ETag travels with the download; no second record of it is kept."""
    assert not hasattr(storage, "_last_get_etags")
