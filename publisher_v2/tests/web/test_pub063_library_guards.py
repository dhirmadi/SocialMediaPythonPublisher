"""PUB-063: the upload and move guards refuse the write when the store cannot say whether a name is taken.

Real ``publisher_v2.web.app.app``, env-first config and ``ManagedStorage``; only the boto3 client is
``FakeS3``. Its ``head_object`` is wrapped so that one key is faulted and every other key answers.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from botocore.exceptions import ClientError, EndpointConnectionError, ReadTimeoutError

from .conftest import MANAGED_KEY_PREFIX as ROOT
from .conftest import FakeS3

UNKNOWN_DETAIL = "Could not confirm whether the file exists. Please retry."
EVENT = "library_existence_check_failed"
MARKER = "ZQXS3MESSAGE"
ORIGINAL = b"the image that must survive"
ROOT_KEY = f"{ROOT}/a.jpg"
ARCHIVE_KEY = f"{ROOT}/archive/a.jpg"


def _client_error(error: dict[str, str], status: int) -> ClientError:
    response: Any = {"Error": error, "ResponseMetadata": {"HTTPStatusCode": status}}
    return ClientError(response, "HeadObject")


# (fault on the destination HEAD, the event's fields besides message, timestamp and operation)
FAULTS = [
    pytest.param(
        _client_error({"Code": "403", "Message": MARKER}, 403), {"error_type": "ClientError", "code": "403"}, id="403"
    ),
    pytest.param(_client_error({}, 400), {"error_type": "ClientError", "code": "unknown"}, id="no-code"),
    # A code that is not a plain token could carry anything: only the fixed placeholder is logged.
    pytest.param(
        _client_error({"Code": f"{MARKER} a.jpg", "Message": MARKER}, 400),
        {"error_type": "ClientError", "code": "unrecognised"},
        id="unsafe-code",
    ),
    # A transport fault has no S3 code, so the event has no ``code`` field.
    pytest.param(
        ReadTimeoutError(endpoint_url=f"https://{MARKER}.example"), {"error_type": "ReadTimeoutError"}, id="timeout"
    ),
    pytest.param(
        EndpointConnectionError(endpoint_url=f"https://{MARKER}.example"),
        {"error_type": "EndpointConnectionError"},
        id="no-connection",
    ),
]


def _record_heads(monkeypatch: pytest.MonkeyPatch, s3: FakeS3, faults: dict[str, Exception]) -> list[str]:
    """Raise ``faults[key]`` for a HEAD of ``key``, answer the rest; return the list of headed keys."""
    heads: list[str] = []
    answer = s3.head_object

    def _head(**kwargs: Any) -> dict[str, Any]:
        heads.append(kwargs["Key"])
        if kwargs["Key"] in faults:
            raise faults[kwargs["Key"]]
        return answer(**kwargs)

    monkeypatch.setattr(s3, "head_object", _head)
    return heads


def _assert_refused(response: httpx.Response, s3: FakeS3) -> None:
    """503 with exactly the fixed detail, and no write of any kind reached the client."""
    assert response.status_code == 503, response.text
    assert response.json() == {"detail": UNKNOWN_DETAIL}
    assert MARKER not in response.text
    assert MARKER not in str(response.headers)
    assert (s3.calls["put_object"], s3.calls["copy_object"], s3.calls["delete_object"]) == (0, 0, 0)


def _assert_logged_once(caplog: pytest.LogCaptureFixture, operation: str, fields: dict[str, str]) -> None:
    """One event with exactly the specified fields: no key, filename or message text."""
    payloads = [json.loads(r.getMessage()) for r in caplog.records if EVENT in r.getMessage()]
    assert len(payloads) == 1, payloads
    payload = payloads[0]
    assert payload.pop("timestamp")
    assert payload == {"message": EVENT, "operation": operation, **fields}
    assert MARKER not in caplog.text


@pytest.mark.parametrize(("fault", "fields"), FAULTS)
async def test_pub063_upload_refuses_when_existence_unknown(
    library_upload: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fault: Exception,
    fields: dict[str, str],
) -> None:
    """AC5: an upload over an existing name is refused, not written, when the HEAD is faulted."""
    s3 = library_upload.s3
    s3.add(ROOT_KEY, ORIGINAL)
    heads = _record_heads(monkeypatch, s3, {ROOT_KEY: fault})

    with caplog.at_level(logging.DEBUG):
        response = await library_upload.post(library_upload.body(library_upload.png(8, 8), filename="a.jpg"))

    _assert_refused(response, s3)
    assert s3.objects == {ROOT_KEY: (ORIGINAL, len(ORIGINAL))}
    assert heads == [ROOT_KEY], "one HEAD, no retry"
    _assert_logged_once(caplog, "upload", fields)


@pytest.mark.parametrize(("fault", "fields"), FAULTS)
async def test_pub063_move_refuses_when_existence_unknown(
    managed_real_app: Callable[..., FakeS3],
    admin_asgi_client: Callable[..., httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fault: Exception,
    fields: dict[str, str],
) -> None:
    """AC6: a move is refused before any copy or delete when the destination HEAD is faulted."""
    s3 = managed_real_app()
    s3.add(ROOT_KEY, b"source image")
    s3.add(ARCHIVE_KEY, ORIGINAL)
    before = dict(s3.objects)
    heads = _record_heads(monkeypatch, s3, {ARCHIVE_KEY: fault})

    with caplog.at_level(logging.DEBUG):
        response = await admin_asgi_client().post("/api/library/objects/a.jpg/move", json={"target_folder": "archive"})

    _assert_refused(response, s3)
    assert s3.objects == before
    assert heads == [ARCHIVE_KEY], "one HEAD, no retry"
    _assert_logged_once(caplog, "move", fields)


async def test_pub063_guards_unchanged_when_store_answers(
    library_upload: Any,
    admin_asgi_client: Callable[..., httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC7: 409 on a taken name, 200 on a free one, and ``overwrite=true`` replaces without a HEAD."""
    s3 = library_upload.s3
    s3.add(ROOT_KEY, ORIGINAL)
    s3.add(ARCHIVE_KEY, ORIGINAL)
    heads = _record_heads(monkeypatch, s3, {})
    client = admin_asgi_client()
    new = library_upload.png(8, 8)

    async def _upload(filename: str, query: str = "") -> httpx.Response:
        return await library_upload.post(library_upload.body(new, filename=filename), query=query)

    async def _move(filename: str) -> httpx.Response:
        return await client.post(f"/api/library/objects/{filename}/move", json={"target_folder": "archive"})

    with caplog.at_level(logging.DEBUG):
        taken = await _upload("a.jpg")
        assert taken.status_code == 409, taken.text
        assert taken.json()["detail"] == "File already exists: a.jpg. Retry with ?overwrite=true to replace it."
        assert s3.objects[ROOT_KEY][0] == ORIGINAL

        free = await _upload("b.jpg")
        assert free.status_code == 200, free.text
        assert s3.objects[f"{ROOT}/b.jpg"][0] == new
        assert heads == [ROOT_KEY, f"{ROOT}/b.jpg"]

        heads.clear()
        replaced = await _upload("a.jpg", "?overwrite=true")
        assert replaced.status_code == 200, replaced.text
        assert s3.objects[ROOT_KEY][0] == new
        assert heads == [], "overwrite=true must not check existence"

        collision = await _move("a.jpg")
        assert collision.status_code == 409, collision.text
        assert collision.json()["detail"] == (
            "File already exists in archive: a.jpg. If an earlier move failed halfway, this copy is the complete one: "
            "keep it and remove the one in root. Otherwise delete it first to replace it."
        )
        assert s3.objects[ARCHIVE_KEY][0] == ORIGINAL
        assert s3.objects[ROOT_KEY][0] == new

        moved = await _move("b.jpg")
        assert moved.status_code == 200, moved.text
        assert s3.objects[f"{ROOT}/archive/b.jpg"][0] == new
        assert f"{ROOT}/b.jpg" not in s3.objects

    assert EVENT not in caplog.text


@pytest.mark.parametrize(("operation", "client_call"), [("upload", "put_object"), ("move", "copy_object")])
async def test_pub063_write_faults_are_not_reported_as_unknown_existence(
    library_upload: Any,
    admin_asgi_client: Callable[..., httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    operation: str,
    client_call: str,
) -> None:
    """A fault in the write itself is not reported as an unknown existence.

    PUB-107 AC19: it answers 503 too, with other text and without the S3 error text.
    """
    s3 = library_upload.s3
    destination = ROOT_KEY
    if operation == "move":
        s3.add(ROOT_KEY, ORIGINAL)
        destination = ARCHIVE_KEY
    before = dict(s3.objects)
    heads = _record_heads(monkeypatch, s3, {})
    writes: list[str] = []

    def _fail(**kwargs: Any) -> None:
        writes.append(kwargs["Key"])
        raise _client_error({"Code": "403", "Message": MARKER}, 403)

    monkeypatch.setattr(s3, client_call, _fail)

    with caplog.at_level(logging.DEBUG):
        if operation == "upload":
            response = await library_upload.post(library_upload.body(library_upload.png(8, 8), filename="a.jpg"))
        else:
            response = await admin_asgi_client().post(
                "/api/library/objects/a.jpg/move", json={"target_folder": "archive"}
            )

    assert response.status_code == 503, response.text
    assert response.json()["detail"] != UNKNOWN_DETAIL
    assert MARKER not in response.text and MARKER not in str(response.headers)
    assert heads == [destination], "the existence check ran and answered"
    assert writes == [destination], "the write was attempted"
    assert s3.objects == before
    assert EVENT not in caplog.text
