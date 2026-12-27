"""PUB-131 phase 2: ``services.catalog_hooks.CatalogHooks`` (AC12, AC13) over the real store.

The hooks are best effort: every method swallows any exception and logs a ``catalog_hook_failed``
WARNING (``describe_error`` only). The database is in-memory SQLite; storage is the real
``ManagedStorage`` over ``CatalogS3``.
"""

from __future__ import annotations

import dataclasses
import logging
from typing import Any

import pytest
from catalog_fakes import (
    LABELS,
    MODEL,
    TENANT,
    CatalogS3,
    assert_hook_failure_logged,
    broken_store,
    catalog_app_config,
    catalog_rows,
    current_versions,
    image,
    managed_storage,
    memory_db,
    rows_by_name,
    seed_row,
    sha256,
    vision_result,
)

PATHS = catalog_app_config().storage_paths  # root Photos; Photos/archive, Photos/keep, Photos/reject


def _hooks(store: Any, *, storage: Any = None) -> Any:
    from publisher_v2.services.catalog_hooks import CatalogHooks

    return CatalogHooks(store=store, tenant=TENANT, paths=PATHS, model=MODEL, storage=storage)


def _store(factory: Any) -> Any:
    from publisher_v2.db.image_catalog_store import ImageCatalogStore

    return ImageCatalogStore(factory)


async def test_record_analysis_with_bytes_writes_row_labels_features_and_versions() -> None:
    from publisher_v2.utils.images import image_features

    body = image("red", (64, 48))
    s3 = CatalogS3()
    s3.add("Photos/a.jpg", body)
    result = vision_result()
    async with memory_db() as factory:
        await _hooks(_store(factory), storage=managed_storage(s3)).record_analysis("a.jpg", result, data=body)

        row = rows_by_name(await catalog_rows(factory))["a.jpg"]
        features = image_features(body)
        assert row.folder == "Photos"
        assert row.sha256 == sha256(body)
        assert (row.size, row.etag) == (len(body), s3.etag("Photos/a.jpg"))
        assert row.analysis == dataclasses.asdict(result.analysis)
        assert {k: getattr(row, k) for k in LABELS} == LABELS
        assert (row.width, row.height, row.orientation) == (features.width, features.height, features.orientation)
        assert row.dhash == f"{features.dhash:016x}"
        assert (row.status, row.error_category, row.attempts) == ("ok", None, 0)
        assert (row.model_version, row.prompt_version, row.schema_version) == tuple(current_versions().values())
        assert row.sidecar_written is False, "only set when the caller wrote the sidecar"


async def test_record_analysis_marks_sidecar_written_only_when_told() -> None:
    body = image("red")
    async with memory_db() as factory:
        hooks = _hooks(_store(factory))
        await hooks.record_analysis("a.jpg", vision_result(), data=body, sidecar_written=True)
        await hooks.record_analysis("b.jpg", vision_result(), data=body)

        rows = rows_by_name(await catalog_rows(factory))
        assert rows["a.jpg"].sidecar_written is True
        assert rows["b.jpg"].sidecar_written is False
        assert rows["a.jpg"].size == len(body), "without storage the size is the length of the bytes"


async def test_record_analysis_without_bytes_writes_no_sha_or_features() -> None:
    s3 = CatalogS3()
    s3.add("Photos/a.jpg", image("red"))
    async with memory_db() as factory:
        await _hooks(_store(factory), storage=managed_storage(s3)).record_analysis("a.jpg", vision_result())

        row = rows_by_name(await catalog_rows(factory))["a.jpg"]
        assert row.sha256 is None
        assert (row.width, row.height, row.dhash) == (None, None, None)
        assert row.status == "ok"
        assert row.location == LABELS["location"]


async def test_record_analysis_resolves_the_logical_folder() -> None:
    async with memory_db() as factory:
        await _hooks(_store(factory)).record_analysis("a.jpg", vision_result(), data=image("red"), folder="keep")

        assert [(r.folder, r.filename) for r in await catalog_rows(factory)] == [("Photos/keep", "a.jpg")]


async def test_record_analysis_updates_an_existing_row_in_place() -> None:
    body = image("red")
    async with memory_db() as factory:
        await seed_row(factory, folder="Photos", filename="a.jpg", body=body, status="failed", attempts=2)

        await _hooks(_store(factory)).record_analysis("a.jpg", vision_result(), data=body)

        rows = await catalog_rows(factory)
        assert len(rows) == 1
        assert (rows[0].status, rows[0].attempts) == ("ok", 0)


@pytest.mark.parametrize(
    ("source", "target", "src_folder", "dst_folder"),
    [
        pytest.param("root", "keep", "Photos", "Photos/keep", id="root-to-keep"),
        pytest.param("root", "archive", "Photos", "Photos/archive", id="root-to-archive"),
        pytest.param("keep", "root", "Photos/keep", "Photos", id="keep-to-root"),
        pytest.param("archive", "keep", "Photos/archive", "Photos/keep", id="archive-to-keep"),
    ],
)
async def test_moved_moves_the_row_and_keeps_its_analysis_size_and_etag(
    source: str, target: str, src_folder: str, dst_folder: str
) -> None:
    body = image("red")
    async with memory_db() as factory:
        await seed_row(factory, folder=src_folder, filename="a.jpg", body=body)

        await _hooks(_store(factory)).moved("a.jpg", source=source, target=target)

        rows = await catalog_rows(factory)
        assert [(r.folder, r.filename) for r in rows] == [(dst_folder, "a.jpg")]
        assert rows[0].size == len(body)
        assert rows[0].analysis == {"description": "an earlier analysis", "mood": "calm"}
        assert rows[0].tie_type == LABELS["tie_type"]


async def test_moved_replaces_a_row_already_at_the_destination() -> None:
    body = image("red")
    async with memory_db() as factory:
        await seed_row(factory, folder="Photos", filename="a.jpg", body=body)
        await seed_row(factory, folder="Photos/keep", filename="a.jpg", body=image("blue"), sha256="stale")

        await _hooks(_store(factory)).moved("a.jpg", source="root", target="keep")

        rows = await catalog_rows(factory)
        assert [(r.folder, r.filename) for r in rows] == [("Photos/keep", "a.jpg")]
        assert rows[0].sha256 == sha256(body), "the moved row wins"


async def test_moved_without_a_source_row_creates_nothing() -> None:
    async with memory_db() as factory:
        await _hooks(_store(factory)).moved("ghost.jpg", source="root", target="keep")

        assert await catalog_rows(factory) == []


async def test_moved_to_remove_deletes_the_row_and_from_remove_is_a_no_op() -> None:
    body = image("red")
    async with memory_db() as factory:
        await seed_row(factory, folder="Photos", filename="a.jpg", body=body)
        await seed_row(factory, folder="Photos", filename="b.jpg", body=body)

        hooks = _hooks(_store(factory))
        await hooks.moved("a.jpg", source="root", target="remove")
        await hooks.moved("b.jpg", source="remove", target="root")

        assert [r.filename for r in await catalog_rows(factory)] == ["b.jpg"]
        assert (await catalog_rows(factory))[0].folder == "Photos"


async def test_removed_deletes_the_row_in_the_folder_only() -> None:
    body = image("red")
    async with memory_db() as factory:
        await seed_row(factory, folder="Photos", filename="a.jpg", body=body)
        await seed_row(factory, folder="Photos/keep", filename="a.jpg", body=body)

        hooks = _hooks(_store(factory))
        await hooks.removed("a.jpg")
        await hooks.removed("missing.jpg")

        assert [(r.folder, r.filename) for r in await catalog_rows(factory)] == [("Photos/keep", "a.jpg")]


async def test_mark_changed_clears_size_and_etag_of_an_existing_row_only() -> None:
    body = image("red")
    async with memory_db() as factory:
        await seed_row(factory, folder="Photos", filename="a.jpg", body=body)

        hooks = _hooks(_store(factory))
        await hooks.mark_changed("a.jpg")
        await hooks.mark_changed("new.jpg")

        rows = await catalog_rows(factory)
        assert [r.filename for r in rows] == ["a.jpg"], "never creates a row"
        assert (rows[0].size, rows[0].etag) == (None, None)
        assert rows[0].sha256 == sha256(body), "the rest of the row is kept for the sync to compare"


async def test_mark_changed_makes_plan_select_the_image_as_changed() -> None:
    """AC13: a replaced image is re-analysed by the next sync because its size and ETag no longer match."""
    from publisher_v2.tools.catalog import run_catalog

    body = image("red")
    s3 = CatalogS3()
    s3.add("Photos/a.jpg", body)
    cfg = catalog_app_config()
    async with memory_db() as factory:
        await seed_row(factory, folder="Photos", filename="a.jpg", body=body)

        async def _plan() -> Any:
            return await run_catalog(
                command="plan",
                storage=managed_storage(s3),
                config=cfg,
                tenant=TENANT,
                session_factory=factory,
                analyzer=None,
            )

        assert (await _plan()).selected == []
        await _hooks(_store(factory)).mark_changed("a.jpg")
        assert {(f.strip("/"), n) for f, n in (await _plan()).selected} == {("Photos", "a.jpg")}


async def test_every_hook_swallows_a_failing_store_and_logs_a_scrubbed_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    hooks = _hooks(broken_store())
    for call in (
        lambda: hooks.record_analysis("a.jpg", vision_result(), data=image("red")),
        lambda: hooks.moved("a.jpg", source="root", target="keep"),
        lambda: hooks.moved("a.jpg", source="root", target="remove"),
        lambda: hooks.removed("a.jpg"),
        lambda: hooks.mark_changed("a.jpg"),
    ):
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            await call()  # does not raise
        assert_hook_failure_logged(caplog)


async def test_record_analysis_never_raises_for_an_undecodable_image() -> None:
    async with memory_db() as factory:
        await _hooks(_store(factory)).record_analysis("a.jpg", vision_result(), data=b"not an image")


async def test_a_hung_hook_call_is_cut_off_with_a_warning() -> None:
    """A stuck R2 HEAD must not hold up Analyze: the hook gives up at its timeout and logs one warning."""
    import asyncio

    from publisher_v2.services.catalog_hooks import CatalogHooks

    class _HungStorage:
        async def head_object(self, key: str) -> None:
            await asyncio.Event().wait()

    async with memory_db() as factory:
        hooks = CatalogHooks(
            store=_store(factory),
            tenant=TENANT,
            paths=PATHS,
            model=MODEL,
            storage=_HungStorage(),
            timeout=0.05,  # type: ignore[arg-type]
        )
        await asyncio.wait_for(hooks.record_analysis("a.jpg", vision_result(), data=image("red")), timeout=5)
        assert await catalog_rows(factory) == [], "nothing was written"


async def test_pub107_moved_with_a_stored_name_leaves_the_original_name_alone() -> None:
    """PUB-107 AC24: ``stored_as`` names the row at the destination; the row that has the original name stays."""
    body, other = image("red"), image("blue")
    async with memory_db() as factory:
        await seed_row(factory, folder="Photos", filename="a.jpg", body=body)
        await seed_row(factory, folder="Photos/keep", filename="a.jpg", body=other)

        await _hooks(_store(factory)).moved("a.jpg", source="root", target="keep", stored_as="a-2.jpg")

        rows = {(r.folder, r.filename): r.sha256 for r in await catalog_rows(factory)}
        assert rows == {("Photos/keep", "a.jpg"): sha256(other), ("Photos/keep", "a-2.jpg"): sha256(body)}
