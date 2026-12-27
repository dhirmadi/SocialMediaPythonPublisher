"""PUB-107 AC9: a store that cannot be reached surfaces as ``StorageError`` from every storage method.

``test_pub056_storage_call_helper.py`` faults one request of a method at a time and proves the retries;
here the whole store is out, for every method the spec names plus the two PUB-107 adds.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from botocore.exceptions import BotoCoreError, ClientError, ConnectionClosedError, ReadTimeoutError
from catalog_fakes import R2_ENDPOINT, CatalogS3, managed_storage

from publisher_v2.core.exceptions import StorageError

FOLDER = "Photos"
KEY = f"{FOLDER}/a.jpg"

ERRORS = [
    pytest.param(ReadTimeoutError(endpoint_url=R2_ENDPOINT), id="ReadTimeoutError"),
    pytest.param(ConnectionClosedError(endpoint_url=R2_ENDPOINT), id="ConnectionClosedError"),
]
CALLS: dict[str, tuple[Any, ...]] = {
    "list_images": (FOLDER,),
    "list_images_with_hashes": (FOLDER,),
    "download_image": (FOLDER, "a.jpg"),
    "get_temporary_link": (FOLDER, "a.jpg"),
    "get_file_metadata": (FOLDER, "a.jpg"),
    "write_sidecar_text": (FOLDER, "a.jpg", "caption"),
    "download_sidecar_if_exists": (FOLDER, "a.jpg"),
    "archive_image": (FOLDER, "a.jpg", f"{FOLDER}/archive"),
    "move_image_with_sidecars": (FOLDER, "a.jpg", "keep"),
    "delete_file_with_sidecar": (FOLDER, "a.jpg"),
    "list_objects": (f"{FOLDER}/",),
    "put_object": (KEY, b"bytes", "image/jpeg"),
    "delete_object": (KEY,),
    "move_object": (KEY, f"{FOLDER}/b.jpg"),
}
NEW_CALLS: dict[str, tuple[Any, ...]] = {
    "move_between_folders": (FOLDER, f"{FOLDER}/keep", "a.jpg"),
    "names_with_stem": (FOLDER, "a.jpg"),
}


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("publisher_v2.services.managed_storage._managed_wait", lambda _state: 0.0)


@pytest.fixture
def s3() -> CatalogS3:
    bucket = CatalogS3()
    bucket.add(KEY, b"image")
    bucket.add(f"{FOLDER}/a.txt", b"caption")
    return bucket


async def _assert_outage_is_a_storage_error(
    s3: CatalogS3, method: str, args: tuple[Any, ...], error: BotoCoreError
) -> None:
    before = dict(s3.objects)
    s3.outage = error
    call: Callable[..., Awaitable[Any]] | None = getattr(managed_storage(s3), method, None)
    assert call is not None, f"ManagedStorage has no {method} yet"

    with pytest.raises((StorageError, BotoCoreError)) as raised:
        await call(*args)

    assert isinstance(raised.value, StorageError), f"{type(raised.value).__name__} escaped raw"
    assert raised.value.__cause__ is error
    assert s3.objects == before


@pytest.mark.parametrize("error", ERRORS)
@pytest.mark.parametrize("method", CALLS)
async def test_pub107_managed_transport_errors_become_storage_error(
    s3: CatalogS3, method: str, error: BotoCoreError
) -> None:
    """AC9: the caller receives ``StorageError``, never a raw botocore error."""
    await _assert_outage_is_a_storage_error(s3, method, CALLS[method], error)


@pytest.mark.parametrize("error", ERRORS)
@pytest.mark.parametrize("method", NEW_CALLS)
async def test_pub107_new_storage_methods_wrap_transport_errors(
    s3: CatalogS3, method: str, error: BotoCoreError
) -> None:
    """AC9 for the library move and the stem listing this item adds."""
    await _assert_outage_is_a_storage_error(s3, method, NEW_CALLS[method], error)


async def test_pub107_head_object_keeps_its_contract(s3: CatalogS3) -> None:
    """AC9: ``head_object`` still reads an S3 error answer as absent, and lets a transport error through."""
    storage = managed_storage(s3)
    s3.fail_head[KEY] = ClientError({"Error": {"Code": "403", "Message": "m"}}, "HeadObject")
    assert await storage.head_object(KEY) is None

    s3.fail_head.clear()
    s3.outage = ReadTimeoutError(endpoint_url=R2_ENDPOINT)
    with pytest.raises(ReadTimeoutError):
        await storage.head_object(KEY)
