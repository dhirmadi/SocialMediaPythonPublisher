"""PUB-131 scope 3 / D3: ``ImageCatalogStore`` over the real ``pv2_image_catalog`` model.

Rows are keyed by path (tenant, folder, filename); the same bytes at a second path get their own
row with the analysis copied (no OpenAI call). Store writes raise: only the phase-2 hooks swallow
errors. The database is in-memory SQLite with ``Base.metadata.create_all``.
"""

from __future__ import annotations

import pytest
from catalog_fakes import LABELS, MODEL, TENANT, catalog_rows, memory_db
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

ANALYSIS = {"description": "A kneeling figure in jute rope", "mood": "patient", "tags": ["rope_art"]}


def _values(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "sha256": "a" * 64,
        "size": 1234,
        "etag": "etag-one",
        "analysis": dict(ANALYSIS),
        "status": "ok",
        "error_category": None,
        "attempts": 0,
        "sidecar_written": True,
        "width": 640,
        "height": 480,
        "orientation": "landscape",
        "dhash": "00ff00ff00ff00ff",
        "captured_at": None,
        "model_version": MODEL,
        "prompt_version": "p1",
        "schema_version": "s1",
        **LABELS,
    }
    values.update(overrides)
    return values


async def test_upsert_keys_by_path_and_duplicate_sha_copies_analysis() -> None:
    """D3: one row per (tenant, folder, filename); a duplicate's row copies the analysis by SHA-256."""
    from publisher_v2.db.image_catalog_store import ImageCatalogStore

    async with memory_db() as factory:
        store = ImageCatalogStore(factory)

        await store.upsert(TENANT, "Photos", "a.jpg", **_values(status="empty_reply", attempts=1))
        await store.upsert(TENANT, "Photos", "a.jpg", **_values())
        await store.upsert("tenant-b", "Photos", "a.jpg", **_values(sha256="b" * 64))
        await store.upsert(TENANT, "Photos/keep", "a.jpg", **_values(sha256="c" * 64))

        rows = await catalog_rows(factory)
        assert [(r.folder, r.filename) for r in rows] == [("Photos", "a.jpg"), ("Photos/keep", "a.jpg")]
        root = rows[0]
        assert root.status == "ok", "the second upsert updates the same path's row"
        assert root.attempts == 0
        assert root.analysis == ANALYSIS
        assert root.tie_type == "chest_harness"
        assert root.intensity == 3
        assert len(await catalog_rows(factory, tenant="tenant-b")) == 1

        got = await store.get(TENANT, "Photos", "a.jpg")
        assert got is not None and got.sha256 == "a" * 64
        assert await store.get(TENANT, "Photos", "missing.jpg") is None
        assert [r.filename for r in await store.find_by_sha(TENANT, "a" * 64)] == ["a.jpg"]
        assert await store.find_by_sha("tenant-b", "a" * 64) == []

        # The same bytes at a second path: a new row with the analysis, labels, features and versions copied.
        copied = await store.copy_analysis(
            TENANT, "a" * 64, folder="Photos/archive", filename="a-copy.jpg", size=1234, etag="etag-two"
        )
        assert copied is True
        dup = await store.get(TENANT, "Photos/archive", "a-copy.jpg")
        assert dup is not None
        assert dup.sha256 == "a" * 64
        assert dup.etag == "etag-two"
        assert dup.analysis == ANALYSIS
        assert dup.status == "ok"
        assert {k: getattr(dup, k) for k in LABELS} == LABELS
        assert (dup.width, dup.height, dup.orientation, dup.dhash) == (640, 480, "landscape", "00ff00ff00ff00ff")
        assert (dup.model_version, dup.prompt_version, dup.schema_version) == (MODEL, "p1", "s1")
        assert dup.sidecar_written is False, "copying an analysis writes no sidecar"
        # The source row is untouched.
        source = await store.get(TENANT, "Photos", "a.jpg")
        assert source is not None and source.etag == "etag-one"

        # No row with that SHA-256 (or only in another tenant): nothing to copy.
        assert (
            await store.copy_analysis(TENANT, "f" * 64, folder="Photos", filename="new.jpg", size=1, etag="x") is False
        )
        assert (
            await store.copy_analysis("tenant-c", "a" * 64, folder="Photos", filename="x.jpg", size=1, etag="x")
            is False
        )
        assert await store.get(TENANT, "Photos", "new.jpg") is None


async def test_store_write_errors_propagate() -> None:
    """Scope 3: a failing write raises to the caller (the CLI counts it, AC19); nothing is swallowed."""
    from publisher_v2.db.image_catalog_store import ImageCatalogStore

    # A database without the catalog table: every statement fails.
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False, class_=AsyncSession)
    try:
        store = ImageCatalogStore(factory)
        with pytest.raises(SQLAlchemyError):
            await store.upsert(TENANT, "Photos", "a.jpg", **_values())
        with pytest.raises(SQLAlchemyError):
            await store.copy_analysis(TENANT, "a" * 64, folder="Photos", filename="b.jpg", size=1, etag="x")
    finally:
        await engine.dispose()


async def test_mark_changed_clears_size_and_etag_of_an_existing_row_only() -> None:
    """Phase 2 (AC13): an overwritten upload clears size and ETag so ``plan`` sees the image as changed."""
    from publisher_v2.db.image_catalog_store import ImageCatalogStore

    async with memory_db() as factory:
        store = ImageCatalogStore(factory)
        await store.upsert(TENANT, "Photos", "a.jpg", **_values())
        await store.upsert("tenant-b", "Photos", "a.jpg", **_values())

        await store.mark_changed(TENANT, "Photos", "a.jpg")
        await store.mark_changed(TENANT, "Photos", "missing.jpg")

        row = await store.get(TENANT, "Photos", "a.jpg")
        assert row is not None and (row.size, row.etag) == (None, None)
        assert row.sha256 == "a" * 64 and row.analysis == ANALYSIS, "only the fingerprint is cleared"
        other = await store.get("tenant-b", "Photos", "a.jpg")
        assert other is not None and (other.size, other.etag) == (1234, "etag-one"), "other tenants are untouched"
        assert await store.get(TENANT, "Photos", "missing.jpg") is None, "never creates a row"


# --- PUB-133: publish history and the flow snapshot ---------------------------------------


def _utc(value: object) -> object:
    """SQLite hands timezone-aware columns back naive; read them as UTC."""
    from datetime import UTC, datetime

    assert isinstance(value, datetime)
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


async def test_mark_published_stamps_all_rows_with_sha_and_keeps_newer() -> None:
    """AC2: every row of the tenant with that sha256 gets the timestamp unless it already has a newer one."""
    from datetime import UTC, datetime, timedelta

    from publisher_v2.db.image_catalog_store import ImageCatalogStore

    sha = "a" * 64
    at = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
    async with memory_db() as factory:
        store = ImageCatalogStore(factory)
        await store.upsert(TENANT, "Photos", "never.jpg", **_values(sha256=sha))
        await store.upsert(
            TENANT, "Photos/archive", "older.jpg", **_values(sha256=sha, last_published_at=at - timedelta(days=9))
        )
        await store.upsert(
            TENANT, "Photos/keep", "newer.jpg", **_values(sha256=sha, last_published_at=at + timedelta(days=2))
        )
        await store.upsert(TENANT, "Photos", "other.jpg", **_values(sha256="b" * 64))

        changed = await store.mark_published(TENANT, sha, at)

        assert changed == 2, "the null and the older row are updated; the newer one is not counted"
        by_name = {r.filename: r for r in await catalog_rows(factory)}
        assert _utc(by_name["never.jpg"].last_published_at) == at
        assert _utc(by_name["older.jpg"].last_published_at) == at
        assert _utc(by_name["newer.jpg"].last_published_at) == at + timedelta(days=2)
        assert by_name["other.jpg"].last_published_at is None, "another sha is untouched"

        assert await store.mark_published(TENANT, sha, at) == 0, "a second call changes nothing"
        assert await store.mark_published(TENANT, "c" * 64, at) == 0


async def test_mark_published_ignores_other_tenants() -> None:
    """AC2: records of another tenant with the same sha256 are untouched."""
    from datetime import UTC, datetime

    from publisher_v2.db.image_catalog_store import ImageCatalogStore

    sha = "a" * 64
    async with memory_db() as factory:
        store = ImageCatalogStore(factory)
        await store.upsert(TENANT, "Photos", "a.jpg", **_values(sha256=sha))
        await store.upsert("tenant-b", "Photos", "a.jpg", **_values(sha256=sha))

        changed = await store.mark_published(TENANT, sha, datetime(2026, 12, 10, tzinfo=UTC))

        assert changed == 1
        mine = await catalog_rows(factory, TENANT)
        theirs = await catalog_rows(factory, "tenant-b")
        assert mine[0].last_published_at is not None
        assert theirs[0].last_published_at is None


async def test_flow_snapshot_projects_columns_without_analysis() -> None:
    """Scope 2: ``flow_snapshot`` returns frozen ``FlowRow`` records of the tenant's rows, without the analysis JSON."""
    import dataclasses
    from datetime import UTC, datetime

    from publisher_v2.db.image_catalog_store import FlowRow, ImageCatalogStore

    published = datetime(2026, 12, 9, 8, 30, tzinfo=UTC)
    shot = datetime(2026, 11, 20, 14, 0)
    async with memory_db() as factory:
        store = ImageCatalogStore(factory)
        await store.upsert(
            TENANT,
            "Photos",
            "a.jpg",
            **_values(
                sha256="a" * 64, etag="etag-a", dhash="00ff00ff00ff00ff", captured_at=shot, last_published_at=published
            ),
        )
        await store.upsert(
            TENANT, "Photos/archive", "b.jpg", **_values(sha256="b" * 64, status="failed", location=None)
        )
        await store.upsert("tenant-b", "Photos", "c.jpg", **_values())

        snapshot = await store.flow_snapshot(TENANT)

        assert all(isinstance(r, FlowRow) for r in snapshot)
        assert {f.name for f in dataclasses.fields(FlowRow)} == {
            "folder",
            "filename",
            "etag",
            "sha256",
            "status",
            "location",
            "intensity",
            "framing",
            "dhash",
            "captured_at",
            "last_published_at",
        }
        assert not hasattr(snapshot[0], "analysis")
        by_name = {r.filename: r for r in snapshot}
        assert sorted(by_name) == ["a.jpg", "b.jpg"], "only this tenant's rows"
        a = by_name["a.jpg"]
        assert (a.folder, a.etag, a.sha256, a.status) == ("Photos", "etag-a", "a" * 64, "ok")
        assert (a.location, a.intensity, a.framing, a.dhash) == (
            LABELS["location"],
            LABELS["intensity"],
            LABELS["framing"],
            "00ff00ff00ff00ff",
        )
        assert a.captured_at == shot
        assert _utc(a.last_published_at) == published
        b = by_name["b.jpg"]
        assert (b.status, b.location, b.last_published_at) == ("failed", None, None)
        with pytest.raises(dataclasses.FrozenInstanceError):
            a.location = "studio"  # type: ignore[misc]
