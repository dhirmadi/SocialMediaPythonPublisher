"""PUB-063: ``ManagedStorage.object_exists`` tells "absent" from "could not tell".

The boto3 client is a ``MagicMock`` raising real botocore errors. Every error here carries the key,
the endpoint or a marker in its text, so a ``StorageError`` that repeats it is caught.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import BotoCoreError, ClientError, EndpointConnectionError, ReadTimeoutError

from publisher_v2.config.schema import ManagedStorageConfig
from publisher_v2.core.exceptions import StorageError
from publisher_v2.services import managed_storage
from publisher_v2.services.managed_storage import ManagedStorage

KEY = "tenant/instance/private-name.jpg"
MARKER = "ZQXS3MESSAGE"
ENDPOINT = f"https://{MARKER}.r2.example/{KEY}"
HEAD_ANSWER = {"ContentLength": 3, "ETag": '"e"', "LastModified": None}


def _client_error(code: str | None, status: int) -> ClientError:
    """A HeadObject ``ClientError``; ``code=None`` gives an empty ``Error`` dict."""
    error = {} if code is None else {"Code": code, "Message": f"{MARKER} {KEY}"}
    response: Any = {"Error": error, "ResponseMetadata": {"HTTPStatusCode": status}}
    return ClientError(response, "HeadObject")


@pytest.fixture
def s3_client() -> MagicMock:
    return MagicMock()


@pytest.fixture
def storage(s3_client: MagicMock, monkeypatch: pytest.MonkeyPatch) -> Iterator[ManagedStorage]:
    """The real ``ManagedStorage`` on a mocked client; a retry, if any, would not wait."""
    monkeypatch.setattr(managed_storage, "_managed_wait", lambda _state: 0.0)
    config = ManagedStorageConfig(
        access_key_id="AKID",
        secret_access_key="SECRET",  # pragma: allowlist secret
        endpoint_url="https://test.r2.cloudflarestorage.com",
        bucket="test-bucket",
        region="auto",
    )
    with patch("publisher_v2.services.managed_storage.boto3") as boto:
        boto.client.return_value = s3_client
        yield ManagedStorage(config)


def _assert_one_head(storage: ManagedStorage, s3_client: MagicMock, key: str = KEY) -> None:
    """Exactly one HEAD reached the client, for ``key``, and exactly one operation was counted."""
    s3_client.head_object.assert_called_once_with(Bucket="test-bucket", Key=key)
    assert storage.drain_ops_count() == 1


def _assert_wraps(raised: StorageError, cause: Exception) -> None:
    """The error keeps its cause, names only the cause's class, and repeats none of its text."""
    assert raised.__cause__ is cause
    text = str(raised)
    assert type(cause).__name__ in text
    assert MARKER not in text
    assert KEY not in text
    assert "private-name" not in text


@pytest.mark.parametrize(
    ("code", "status"),
    [("403", 403), ("SlowDown", 503), ("503", 503), ("InternalError", 500), (None, 400)],
    ids=["403", "SlowDown", "503", "InternalError", "empty-error"],
)
async def test_pub063_object_exists_raises_on_non_404(
    storage: ManagedStorage, s3_client: MagicMock, code: str | None, status: int
) -> None:
    """AC1: any ClientError that is not "no such object" raises StorageError, after one HEAD."""
    error = _client_error(code, status)
    s3_client.head_object.side_effect = error

    with pytest.raises(StorageError) as raised:
        await storage.object_exists(KEY)

    _assert_wraps(raised.value, error)
    _assert_one_head(storage, s3_client)


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        pytest.param(HEAD_ANSWER, True, id="present"),
        pytest.param(_client_error("404", 404), False, id="404"),
        pytest.param(_client_error("NoSuchKey", 404), False, id="NoSuchKey"),
        pytest.param(_client_error("NotFound", 404), False, id="NotFound"),
    ],
)
async def test_pub063_object_exists_true_and_false(
    storage: ManagedStorage, s3_client: MagicMock, answer: dict[str, Any] | ClientError, expected: bool
) -> None:
    """AC2: the store's own answers are a real bool, with no retry on absence."""
    s3_client.head_object.side_effect = [answer]

    assert await storage.object_exists(KEY) is expected

    s3_client.head_object.assert_called_once_with(Bucket="test-bucket", Key=KEY)


@pytest.mark.parametrize(
    "error",
    [
        # Not a botocore ConnectionError: the tuple the other methods catch lets it escape.
        pytest.param(ReadTimeoutError(endpoint_url=ENDPOINT), id="ReadTimeoutError"),
        pytest.param(EndpointConnectionError(endpoint_url=ENDPOINT), id="EndpointConnectionError"),
    ],
)
async def test_pub063_object_exists_wraps_transport_errors(
    storage: ManagedStorage, s3_client: MagicMock, error: BotoCoreError
) -> None:
    """AC3: a transport fault raises StorageError, never the raw botocore error."""
    s3_client.head_object.side_effect = error

    with pytest.raises(StorageError) as raised:
        await storage.object_exists(KEY)

    _assert_wraps(raised.value, error)


@pytest.mark.parametrize(("code", "status"), [("403", 403), ("SlowDown", 503), ("503", 503)])
async def test_pub063_head_object_contract_unchanged(
    storage: ManagedStorage, s3_client: MagicMock, caplog: pytest.LogCaptureFixture, code: str, status: int
) -> None:
    """AC4: ``head_object`` still turns a non-404 ClientError into None plus one warning."""
    s3_client.head_object.side_effect = _client_error(code, status)

    with caplog.at_level(logging.DEBUG, logger=managed_storage.logger.name):
        assert await storage.head_object(KEY) is None

    records = [r for r in caplog.records if r.name == managed_storage.logger.name]
    assert [r.levelno for r in records] == [logging.WARNING]
    payload = json.loads(records[0].getMessage())
    assert payload["message"] == "head_object_failed"
    assert payload["code"] == code


@pytest.mark.parametrize(
    ("answer", "raises"),
    [
        pytest.param(HEAD_ANSWER, False, id="present"),
        pytest.param(_client_error("404", 404), False, id="404"),
        pytest.param(_client_error("SlowDown", 503), True, id="SlowDown"),
        pytest.param(_client_error("503", 503), True, id="503"),
        pytest.param(EndpointConnectionError(endpoint_url=ENDPOINT), True, id="EndpointConnectionError"),
    ],
)
async def test_pub063_object_exists_counts_one_op(
    storage: ManagedStorage, s3_client: MagicMock, answer: dict[str, Any] | Exception, raises: bool
) -> None:
    """AC8: one call is one HEAD and one counted operation, also for the faults other methods retry."""
    if isinstance(answer, Exception):
        s3_client.head_object.side_effect = answer
    else:
        s3_client.head_object.return_value = answer
    assert storage.drain_ops_count() == 0

    if raises:
        with pytest.raises(StorageError):
            await storage.object_exists(KEY)
    else:
        await storage.object_exists(KEY)

    _assert_one_head(storage, s3_client)


async def test_pub063_sidecar_exists_wraps_read_timeout(storage: ManagedStorage, s3_client: MagicMock) -> None:
    """``sidecar_exists`` follows the same rule for its own key: a timeout is a StorageError."""
    error = ReadTimeoutError(endpoint_url=ENDPOINT)
    s3_client.head_object.side_effect = error

    with pytest.raises(StorageError) as raised:
        await storage.sidecar_exists("tenant/instance", "private-name.jpg")

    _assert_wraps(raised.value, error)
    _assert_one_head(storage, s3_client, key="tenant/instance/private-name.txt")
