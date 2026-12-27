"""PUB-056 AC3a: behaviour the removed Dropbox-only tests proved, proven on ``ManagedStorage``.

Only behaviour no other managed-storage test asserts lives here. The boto3 client is a
``MagicMock`` raising real botocore errors; everything above it is the real code.
"""

from __future__ import annotations

import io
from collections.abc import Awaitable, Callable, Iterator
from typing import Any
from unittest.mock import MagicMock, call, patch

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from catalog_fakes import script_listing
from PIL import Image

from publisher_v2.config.schema import ManagedStorageConfig
from publisher_v2.core.exceptions import StorageError
from publisher_v2.services.managed_storage import ManagedStorage

BUCKET = "test-bucket"
FOLDER = "tenant/images"
IMAGE_KEY = f"{FOLDER}/a.jpg"
SIDECAR_KEY = f"{FOLDER}/a.txt"

StorageCall = Callable[[ManagedStorage], Awaitable[Any]]


def _config() -> ManagedStorageConfig:
    return ManagedStorageConfig(
        access_key_id="AKID",
        secret_access_key="SECRET",  # pragma: allowlist secret
        endpoint_url="https://storage.invalid",
        bucket=BUCKET,
        region="auto",
    )


def _client_error(code: str, status: int) -> ClientError:
    response: Any = {"Error": {"Code": code, "Message": code}, "ResponseMetadata": {"HTTPStatusCode": status}}
    return ClientError(response, "Operation")


def _operation(s3_client: MagicMock, name: str) -> MagicMock:
    """The mock behind one S3 operation; listings go through the paginator."""
    if name == "paginate":
        return s3_client.get_paginator.return_value.paginate
    return getattr(s3_client, name)


def _copy(src: str, dst: str) -> Any:
    return call.copy_object(Bucket=BUCKET, Key=dst, CopySource={"Bucket": BUCKET, "Key": src})


def _delete(key: str) -> Any:
    return call.delete_object(Bucket=BUCKET, Key=key)


def _writes(s3_client: MagicMock) -> list[Any]:
    """The copies and deletes sent, in order (without the stem listings PUB-107 added before them)."""
    return [c for c in s3_client.mock_calls if c[0] in ("copy_object", "delete_object")]


@pytest.fixture
def s3_client() -> MagicMock:
    return MagicMock()


@pytest.fixture
def storage(s3_client: MagicMock) -> Iterator[ManagedStorage]:
    with patch("publisher_v2.services.managed_storage.boto3") as boto:
        boto.client.return_value = s3_client
        yield ManagedStorage(_config())


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record the waits between attempts instead of sleeping."""
    recorded: list[float] = []

    async def _sleep(seconds: float) -> None:
        recorded.append(seconds)

    monkeypatch.setattr("asyncio.sleep", _sleep)
    return recorded


@pytest.mark.parametrize(
    ("operation", "act", "message"),
    [
        pytest.param("paginate", lambda s: s.list_images(FOLDER), "Failed to list images:", id="list_images"),
        pytest.param(
            "paginate",
            lambda s: s.list_images_with_hashes(FOLDER),
            "Failed to list images with hashes",
            id="list_images_with_hashes",
        ),
        pytest.param(
            "head_object", lambda s: s.get_file_metadata(FOLDER, "a.jpg"), "Failed to get metadata", id="metadata"
        ),
        pytest.param(
            "generate_presigned_url",
            lambda s: s.get_temporary_link(FOLDER, "a.jpg"),
            "Failed to get temporary link",
            id="temporary_link",
        ),
        pytest.param("get_object", lambda s: s.get_thumbnail(FOLDER, "a.jpg"), "Failed to download", id="thumbnail"),
        pytest.param(
            "put_object",
            lambda s: s.write_sidecar_text(FOLDER, "a.jpg", "caption"),
            "Failed to upload sidecar",
            id="write_sidecar",
        ),
        pytest.param(
            "copy_object",
            lambda s: s.archive_image(FOLDER, "a.jpg", f"{FOLDER}/archive"),
            "Failed to archive",
            id="archive",
        ),
        pytest.param(
            "copy_object", lambda s: s.move_image_with_sidecars(FOLDER, "a.jpg", "keep"), "Failed to move", id="move"
        ),
        pytest.param(
            "delete_object",
            lambda s: s.delete_file_with_sidecar(FOLDER, "a.jpg"),
            "Failed to delete a.jpg",
            id="delete_with_sidecar",
        ),
        pytest.param(
            "list_objects_v2", lambda s: s.list_objects(f"{FOLDER}/"), "Failed to list objects", id="list_objects"
        ),
        pytest.param(
            "put_object", lambda s: s.put_object(IMAGE_KEY, b"x", "image/jpeg"), "Failed to put object", id="put_object"
        ),
        pytest.param(
            "delete_object", lambda s: s.delete_object(IMAGE_KEY), "Failed to delete object", id="delete_object"
        ),
        pytest.param(
            "copy_object", lambda s: s.move_object(IMAGE_KEY, f"{FOLDER}/b.jpg"), "Failed to move", id="move_object"
        ),
    ],
)
async def test_pub056_client_error_becomes_storage_error(
    storage: ManagedStorage, s3_client: MagicMock, waits: list[float], operation: str, act: StorageCall, message: str
) -> None:
    """A permanent S3 error surfaces as ``StorageError`` with its cause, after one attempt."""
    error = _client_error("AccessDenied", 403)
    s3_client.head_object.return_value = {}
    script_listing(s3_client, [IMAGE_KEY, SIDECAR_KEY])
    _operation(s3_client, operation).side_effect = error

    with pytest.raises(StorageError, match=message) as raised:
        await act(storage)

    assert raised.value.__cause__ is error
    assert _operation(s3_client, operation).call_count == 1
    assert waits == []


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(_client_error("AccessDenied", 403), id="denied"),
        pytest.param(_client_error("InternalError", 500), id="server-error"),
        pytest.param(EndpointConnectionError(endpoint_url="https://storage.invalid"), id="connection"),
    ],
)
async def test_pub056_unreadable_sidecar_raises_storage_error(
    storage: ManagedStorage, s3_client: MagicMock, waits: list[float], error: Exception
) -> None:
    """Only absence is ``None``: a sidecar that could not be read raises."""
    s3_client.get_object.side_effect = error

    with pytest.raises(StorageError, match="Failed to download sidecar") as raised:
        await storage.download_sidecar_if_exists(FOLDER, "a.jpg")

    assert raised.value.__cause__ is error


_MOVES = [
    pytest.param(
        lambda s: s.archive_image(FOLDER, "a.jpg", f"{FOLDER}/archive"), f"{FOLDER}/archive", id="archive_image"
    ),
    pytest.param(
        lambda s: s.move_image_with_sidecars(FOLDER, "a.jpg", "keep"), f"{FOLDER}/keep", id="move_image_with_sidecars"
    ),
]


@pytest.mark.parametrize(("act", "target"), _MOVES)
async def test_pub056_move_without_sidecar_succeeds(
    storage: ManagedStorage, s3_client: MagicMock, act: StorageCall, target: str
) -> None:
    """The image moves; a sidecar that is gone by the time it is copied raises nothing and is not deleted."""
    script_listing(s3_client, [IMAGE_KEY, SIDECAR_KEY])

    def _copy_object(**kwargs: Any) -> dict[str, Any]:
        if kwargs["CopySource"]["Key"] == SIDECAR_KEY:
            raise _client_error("NoSuchKey", 404)
        return {}

    s3_client.copy_object.side_effect = _copy_object

    await act(storage)

    assert _writes(s3_client) == [
        _copy(IMAGE_KEY, f"{target}/a.jpg"),
        _copy(SIDECAR_KEY, f"{target}/a.txt"),
        _delete(IMAGE_KEY),
    ]


@pytest.mark.parametrize(("act", "target"), _MOVES)
async def test_pub056_move_takes_the_sidecar_along(
    storage: ManagedStorage, s3_client: MagicMock, act: StorageCall, target: str
) -> None:
    """Image and sidecar both land in the target folder, no original deleted before both copies."""
    script_listing(s3_client, [IMAGE_KEY, SIDECAR_KEY])
    await act(storage)

    assert _writes(s3_client) == [
        _copy(IMAGE_KEY, f"{target}/a.jpg"),
        _copy(SIDECAR_KEY, f"{target}/a.txt"),
        _delete(SIDECAR_KEY),
        _delete(IMAGE_KEY),
    ]


@pytest.mark.parametrize(
    "act",
    [
        pytest.param(lambda s: s.archive_image(FOLDER, "a.jpg", f"{FOLDER}/archive"), id="archive_image"),
        pytest.param(lambda s: s.move_image_with_sidecars(FOLDER, "a.jpg", "keep"), id="move_image_with_sidecars"),
        pytest.param(lambda s: s.move_object(IMAGE_KEY, f"{FOLDER}/b.jpg"), id="move_object"),
    ],
)
async def test_pub056_failed_copy_keeps_the_original(
    storage: ManagedStorage, s3_client: MagicMock, act: StorageCall
) -> None:
    """When the image copy fails, no delete is sent."""
    script_listing(s3_client, [IMAGE_KEY, SIDECAR_KEY])
    s3_client.copy_object.side_effect = _client_error("AccessDenied", 403)

    with pytest.raises(StorageError):
        await act(storage)

    s3_client.copy_object.assert_called_once()
    s3_client.delete_object.assert_not_called()


@pytest.mark.parametrize(
    ("operation", "act"),
    [
        pytest.param("paginate", lambda s: s.list_images(FOLDER), id="list_images"),
        pytest.param("paginate", lambda s: s.list_images_with_hashes(FOLDER), id="list_images_with_hashes"),
        pytest.param("get_object", lambda s: s.download_image(FOLDER, "a.jpg"), id="download_image"),
        pytest.param("get_object", lambda s: s.download_sidecar_if_exists(FOLDER, "a.jpg"), id="download_sidecar"),
        pytest.param("head_object", lambda s: s.get_file_metadata(FOLDER, "a.jpg"), id="metadata"),
        pytest.param("put_object", lambda s: s.write_sidecar_text(FOLDER, "a.jpg", "caption"), id="write_sidecar"),
        pytest.param("copy_object", lambda s: s.archive_image(FOLDER, "a.jpg", f"{FOLDER}/archive"), id="archive"),
        pytest.param("copy_object", lambda s: s.move_image_with_sidecars(FOLDER, "a.jpg", "keep"), id="move"),
        pytest.param("delete_object", lambda s: s.delete_file_with_sidecar(FOLDER, "a.jpg"), id="delete_with_sidecar"),
    ],
)
async def test_pub056_transient_error_attempts_are_bounded(
    storage: ManagedStorage, s3_client: MagicMock, waits: list[float], operation: str, act: StorageCall
) -> None:
    """A throttle that never ends costs three attempts, waiting 1s and then 2s."""
    script_listing(s3_client, [IMAGE_KEY, SIDECAR_KEY])
    _operation(s3_client, operation).side_effect = _client_error("SlowDown", 503)

    with pytest.raises(StorageError):
        await act(storage)

    assert _operation(s3_client, operation).call_count == 3
    assert waits == [1.0, 2.0]


async def test_pub056_listings_match_extensions_in_any_case(storage: ManagedStorage, s3_client: MagicMock) -> None:
    """Camera names such as ``photo.JPG`` are listed by both methods; other files by neither."""
    names = ("photo.JPG", "scan.Jpeg", "shot.PNG", "document.TXT")
    s3_client.get_paginator.return_value.paginate.return_value = [
        {"Contents": [{"Key": f"{FOLDER}/{name}", "ETag": f'"etag-{name}"'} for name in names]}
    ]

    assert await storage.list_images(FOLDER) == ["photo.JPG", "scan.Jpeg", "shot.PNG"]
    assert await storage.list_images_with_hashes(FOLDER) == [
        ("photo.JPG", "etag-photo.JPG"),
        ("scan.Jpeg", "etag-scan.Jpeg"),
        ("shot.PNG", "etag-shot.PNG"),
    ]


async def test_pub056_metadata_identifies_the_file_by_its_key(storage: ManagedStorage, s3_client: MagicMock) -> None:
    """The file id written to sidecars is the object key."""
    s3_client.head_object.return_value = {"ETag": '"e1"'}

    assert (await storage.get_file_metadata(FOLDER, "a.jpg")).file_id == IMAGE_KEY


@pytest.mark.parametrize("method", ["get_thumbnail", "get_thumbnail_with_etag"])
async def test_pub056_thumbnail_defaults_to_w960h640(
    storage: ManagedStorage, s3_client: MagicMock, method: str
) -> None:
    """Without a size, a photo larger than every thumbnail size is fitted into 960x640."""
    original = io.BytesIO()
    Image.new("RGB", (1800, 1200), "red").save(original, format="JPEG")
    s3_client.head_object.return_value = {}
    s3_client.get_object.return_value = {"Body": io.BytesIO(original.getvalue())}

    result = await getattr(storage, method)(FOLDER, "a.jpg")

    data = result[0] if method == "get_thumbnail_with_etag" else result
    with Image.open(io.BytesIO(data)) as thumbnail:
        assert (thumbnail.format, thumbnail.size) == ("JPEG", (960, 640))


def test_pub056_client_has_bounded_timeouts() -> None:
    """The real boto3 client gives up on a silent server, on connect and on read."""
    config = ManagedStorage(_config()).client.meta.config

    assert (config.connect_timeout, config.read_timeout) == (30, 60)
