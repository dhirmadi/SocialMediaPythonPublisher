"""PUB-131 phase 2, AC13: moves, removals and overwrites keep the catalog row in step.

Keep, publish-archive and the library move change the row's folder; Remove and the library delete
delete the row; an upload that overwrites marks the row changed so the next sync re-analyses it.
Every hook is best effort: a failing catalog write logs a warning and the action still succeeds.

Real ``CatalogHooks`` over the real store (in-memory SQLite). The workflow runs on the suite's
dummy storage; the library helpers run on the real ``ManagedStorage`` over ``CatalogS3``.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from caption_pipeline_fakes import BaseDummyPublisher, BaseDummyStorage, make_app_config, stub_ai_service
from catalog_fakes import (
    MODEL,
    TENANT,
    CatalogS3,
    assert_hook_failure_logged,
    broken_store,
    catalog_app_config,
    catalog_rows,
    image,
    managed_storage,
    memory_db,
    png,
    seed_row,
)
from fastapi import HTTPException

from publisher_v2.core.workflow import WorkflowOrchestrator
from publisher_v2.db.image_catalog_store import ImageCatalogStore
from publisher_v2.services.catalog_hooks import CatalogHooks
from publisher_v2.web.routers import library

CFG = make_app_config(
    storage_paths={
        "image_folder": "/Photos",
        "archive_folder": "archive",
        "folder_keep": "keep",
        "folder_remove": "reject",
    },
    content={"archive": True},
    features={"delete_enabled": True},
)
BODY = image("red")


def _hooks(store: Any, *, tenant: str = TENANT) -> CatalogHooks:
    return CatalogHooks(store=store, tenant=tenant, paths=CFG.storage_paths, model=MODEL)


def _workflow(hooks: CatalogHooks, storage: Any, publishers: list[Any] | None = None) -> WorkflowOrchestrator:
    return WorkflowOrchestrator(
        CFG,
        storage,
        stub_ai_service(),
        publishers or [],
        tenant=TENANT,
        catalog_hooks=hooks,
    )  # type: ignore[arg-type]


class _Storage(BaseDummyStorage):
    def __init__(self, images: list[str] | None = None) -> None:
        super().__init__(images=images or ["test.jpg"], content=BODY)
        self.deleted: list[str] = []

    async def delete_file_with_sidecar(self, folder: str, filename: str) -> SimpleNamespace:
        self.deleted.append(filename)
        return SimpleNamespace(found=True, sidecar_removed=False)  # the fields of DeleteOutcome (PUB-107)


def _library_service(s3: CatalogS3, hooks: Any) -> Any:
    """What the library helpers read from a ``WebImageService``: config, storage, listing cache, hooks."""
    return SimpleNamespace(
        config=catalog_app_config(),
        storage=managed_storage(s3),
        catalog_hooks=hooks,
        invalidate_image_listing=lambda: None,
        ensure_known_image=AsyncMock(return_value=None),
        _tenant=TENANT,  # PUB-107: the stem lock is keyed on (tenant, stem)
    )


def _where(rows: list[Any]) -> list[tuple[str, str]]:
    return [(r.folder, r.filename) for r in rows]


async def test_keep_publish_archive_and_library_move_update_folder() -> None:
    s3 = CatalogS3()
    for key in ("Photos/c.jpg", "Photos/keep/d.jpg"):
        s3.add(key, BODY)
    async with memory_db() as factory:
        hooks = _hooks(ImageCatalogStore(factory))
        for name in ("a.jpg", "test.jpg", "c.jpg"):
            await seed_row(factory, folder="Photos", filename=name, body=BODY)
        await seed_row(factory, folder="Photos/keep", filename="d.jpg", body=BODY)

        # Keep (web Keep button, CLI --keep): the row follows the image into the keep folder.
        await _workflow(hooks, _Storage()).keep_image("a.jpg", preview_mode=False, dry_run=False)

        # Publish with archive: all platforms succeed, the image is archived, the row follows.
        storage = _Storage()
        result = await _workflow(hooks, storage, [BaseDummyPublisher()]).execute()
        assert result.archived is True and storage.archives == 1

        # Library move: root -> archive, and keep -> root.
        service = _library_service(s3, hooks)
        await library._move_in_storage(service, "c.jpg", "archive", "root")
        await library._move_in_storage(service, "d.jpg", "root", "keep")

        assert _where(await catalog_rows(factory)) == [
            ("Photos/keep", "a.jpg"),
            ("Photos/archive", "c.jpg"),
            ("Photos", "d.jpg"),
            ("Photos/archive", "test.jpg"),
        ]


async def test_remove_and_library_delete_delete_row() -> None:
    s3 = CatalogS3()
    for key in ("Photos/c.jpg", "Photos/d.jpg"):
        s3.add(key, BODY)
    async with memory_db() as factory:
        hooks = _hooks(ImageCatalogStore(factory))
        for name in ("a.jpg", "b.jpg", "c.jpg", "d.jpg", "keepme.jpg"):
            await seed_row(factory, folder="Photos", filename=name, body=BODY)
        storage = _Storage()

        # Remove (moves the image to the reject folder) deletes the row: rejects are not catalogued.
        await _workflow(hooks, storage).remove_image("a.jpg", preview_mode=False, dry_run=False)
        assert storage.moves == [("/Photos", "a.jpg", "reject")]
        # Permanent delete.
        await _workflow(hooks, storage).delete_image("b.jpg", preview_mode=False, dry_run=False)
        assert storage.deleted == ["b.jpg"]

        # Library delete, and a library move into the remove folder.
        service = _library_service(s3, hooks)
        await library._delete_from_storage(service, "c.jpg")
        await library._move_in_storage(service, "d.jpg", "remove", "root")

        assert _where(await catalog_rows(factory)) == [("Photos", "keepme.jpg")]


async def test_preview_and_dry_run_curation_leaves_rows_alone() -> None:
    async with memory_db() as factory:
        hooks = _hooks(ImageCatalogStore(factory))
        await seed_row(factory, folder="Photos", filename="a.jpg", body=BODY)
        workflow = _workflow(hooks, _Storage())

        for flags in ({"preview_mode": True, "dry_run": False}, {"preview_mode": False, "dry_run": True}):
            await workflow.keep_image("a.jpg", **flags)
            await workflow.remove_image("a.jpg", **flags)
            await workflow.delete_image("a.jpg", **flags)

        assert _where(await catalog_rows(factory)) == [("Photos", "a.jpg")]


async def test_upload_overwrite_marks_row_changed() -> None:
    s3 = CatalogS3()
    old = png("red")
    for name in ("over.png", "kept.png"):
        s3.add(f"Photos/{name}", old)
    async with memory_db() as factory:
        service = _library_service(s3, _hooks(ImageCatalogStore(factory)))
        for name in ("over.png", "kept.png"):
            await seed_row(factory, folder="Photos", filename=name, body=old)

        # Without overwrite the upload is refused (409) and the row is left alone.
        with pytest.raises(HTTPException) as refused:
            await library._upload_to_storage(service, "kept.png", png("blue"), "image/png")
        assert refused.value.status_code == 409
        # With overwrite the image is replaced and the row's size and ETag are cleared.
        await library._upload_to_storage(service, "over.png", png("green"), "image/png", overwrite=True)
        # A first upload (even with overwrite) creates no row: the sync finds it by listing.
        await library._upload_to_storage(service, "new.png", png("cyan"), "image/png", overwrite=True)

        rows = {r.filename: r for r in await catalog_rows(factory)}
        assert sorted(rows) == ["kept.png", "over.png"]
        assert (rows["over.png"].size, rows["over.png"].etag) == (None, None)
        assert rows["over.png"].status == "ok"
        assert rows["kept.png"].size == len(old)
        assert rows["kept.png"].etag is not None


async def test_hook_write_failure_does_not_fail_the_action(caplog: pytest.LogCaptureFixture) -> None:
    s3 = CatalogS3()
    for key in ("Photos/c.jpg", "Photos/d.jpg", "Photos/e.jpg"):
        s3.add(key, BODY)
    hooks = _hooks(broken_store())
    storage = _Storage()
    service = _library_service(s3, hooks)

    with caplog.at_level(logging.WARNING):
        await _workflow(hooks, storage).keep_image("a.jpg", preview_mode=False, dry_run=False)
        await _workflow(hooks, storage).remove_image("b.jpg", preview_mode=False, dry_run=False)
        await _workflow(hooks, storage).delete_image("b.jpg", preview_mode=False, dry_run=False)
        result = await _workflow(hooks, storage, [BaseDummyPublisher()]).execute()
        moved = await library._move_in_storage(service, "c.jpg", "keep", "root")
        deleted = await library._delete_from_storage(service, "d.jpg")
        uploaded = await library._upload_to_storage(service, "e.jpg", BODY, "image/jpeg", overwrite=True)

    assert storage.moves == [("/Photos", "a.jpg", "keep"), ("/Photos", "b.jpg", "reject")]
    assert storage.deleted == ["b.jpg"]
    assert result.success is True and result.archived is True
    assert moved == {"moved": "c.jpg", "destination": "keep"}
    assert deleted["deleted"] == "d.jpg"
    assert uploaded["key"] == "Photos/e.jpg"
    assert "Photos/keep/c.jpg" in s3.objects and "Photos/d.jpg" not in s3.objects
    assert_hook_failure_logged(caplog)
