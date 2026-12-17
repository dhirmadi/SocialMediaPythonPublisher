"""PUB-133 AC5/AC6: ``python -m publisher_v2.tools.catalog backfill-history --host H [--dry-run]``.

Driven through ``main(argv)`` with the named seams patched (as in ``test_catalog.py``): the config
source, ``init_db`` (a file SQLite database) and boto3 (``CatalogS3`` under the real
``ManagedStorage``). The backfill reads ``pv2_publish_record`` rows with status ``published``, takes
the latest ``finished_at`` per ``content_hash`` and calls ``mark_published`` on every catalog record
whose ``etag`` or ``sha256`` equals it.

Output contract the tests rely on: one JSON line on stdout with ``status`` and the counts
``hashes_matched``, ``hashes_unmatched`` and ``records_updated``; ``dry_run`` is true on a dry run.
The command needs no OpenAI key. Exit code 0.
"""

from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from caption_pipeline_fakes import FakeOpenAI, install_fake_openai
from catalog_fakes import (
    OPENAI_KEY,
    TENANT,
    CatalogS3,
    catalog_app_config,
    catalog_openai_config,
    image,
    sha256,
    summary_from,
    vision_reply,
)
from sqlalchemy import create_engine, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from publisher_v2.config.source import RuntimeConfig

HOST = "tenant-a.example.test"
T0 = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)


def _md5(body: bytes) -> str:
    return hashlib.md5(body, usedforsecurity=False).hexdigest()


def _naive_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value


class _StubSource:
    """``ConfigSource`` stub (the orchestrator is an external system)."""

    def is_orchestrated(self) -> bool:
        return True

    async def get_config(self, host: str) -> RuntimeConfig:
        return RuntimeConfig(
            host=host,
            tenant=TENANT,
            config=catalog_app_config(openai_cfg=catalog_openai_config(api_key=None)),
            credentials_refs={"openai": "ref-openai"},
        )

    async def get_credentials(self, host: str, ref: str, *, tenant: str | None = None) -> dict[str, Any]:
        return {"provider": "openai", "version": "1", "api_key": OPENAI_KEY}


class _Harness:
    """Runs ``main(argv)`` off the test loop over a file SQLite database."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, s3: CatalogS3 | None = None) -> None:
        from publisher_v2.db.models import Base
        from publisher_v2.tools import catalog

        self.monkeypatch = monkeypatch
        self.s3 = s3 or CatalogS3()
        self.db_file = tmp_path / "catalog.sqlite"
        engine = create_engine(f"sqlite:///{self.db_file}")
        Base.metadata.create_all(engine)
        engine.dispose()
        db_file = self.db_file

        def _init_db(settings: Any, **kwargs: Any) -> async_sessionmaker[AsyncSession]:
            return async_sessionmaker(
                bind=create_async_engine(f"sqlite+aiosqlite:///{db_file}"), expire_on_commit=False, class_=AsyncSession
            )

        monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{self.db_file}")
        monkeypatch.setattr(catalog, "get_config_source", lambda: _StubSource())
        monkeypatch.setattr(catalog, "init_db", _init_db)

    async def main(self, argv: list[str]) -> int:
        from publisher_v2.tools.catalog import main

        with patch("publisher_v2.services.managed_storage.boto3") as boto:
            boto.client = MagicMock(return_value=self.s3)
            return await asyncio.to_thread(main, argv)

    def _with_session(self, fn: Any) -> Any:
        engine = create_engine(f"sqlite:///{self.db_file}")
        try:
            with Session(engine) as session:
                result = fn(session)
                session.commit()
                return result
        finally:
            engine.dispose()

    def seed_catalog(self, folder: str, filename: str, body: bytes, *, tenant: str = TENANT, **fields: Any) -> None:
        from catalog_fakes import LABELS, current_versions

        from publisher_v2.db.models import ImageCatalog

        values: dict[str, Any] = {
            "tenant": tenant,
            "folder": folder,
            "filename": filename,
            "sha256": sha256(body),
            "size": len(body),
            "etag": _md5(body),
            "analysis": {"description": "d"},
            "status": "ok",
            "attempts": 0,
            "sidecar_written": False,
            **LABELS,
            **current_versions(),
        }
        values.update(fields)
        self._with_session(lambda s: s.add(ImageCatalog(**values)))

    def publish(
        self,
        content_hash: str,
        platform: str,
        finished_at: datetime | None,
        *,
        status: str = "published",
        tenant: str = TENANT,
    ) -> None:
        from publisher_v2.db.models import PublishRecord

        self._with_session(
            lambda s: s.add(
                PublishRecord(
                    tenant=tenant,
                    content_hash=content_hash,
                    platform=platform,
                    status=status,
                    leased_at=T0 - timedelta(hours=1),
                    finished_at=finished_at,
                )
            )
        )

    def catalog(self) -> dict[tuple[str, str], Any]:
        from publisher_v2.db.models import ImageCatalog

        def _read(session: Session) -> dict[tuple[str, str], Any]:
            rows = session.execute(select(ImageCatalog).where(ImageCatalog.tenant == TENANT)).scalars().all()
            return {(r.folder, r.filename): _naive_utc(r.last_published_at) for r in rows}

        return self._with_session(_read)


def _summary(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    return summary_from(capsys.readouterr().out)


def _seed_matching(h: _Harness) -> dict[str, bytes]:
    a, b, c, d = image("red"), image("green"), image("blue"), image("yellow")
    # a matches by ETag only: its content_hash is the row's etag, not its sha256.
    h.seed_catalog("Photos", "a.jpg", a)
    # b matches by sha256 and has two rows (root and archive).
    h.seed_catalog("Photos", "b.jpg", b)
    h.seed_catalog("Photos/archive", "b-archived.jpg", b)
    h.seed_catalog("Photos", "c.jpg", c)  # never published
    h.seed_catalog("Photos", "d.jpg", d)  # only a failed publish and another tenant's publish

    h.publish(_md5(a), "telegram", T0)
    h.publish(_md5(a), "email", T0 + timedelta(hours=2))  # the latest finished_at per hash wins
    h.publish(sha256(b), "telegram", T0 - timedelta(days=3))
    h.publish("f" * 64, "telegram", T0)  # matches no catalog record
    h.publish(sha256(c), "telegram", None, status="failed")
    h.publish(sha256(d), "telegram", T0, status="failed")
    h.publish(sha256(d), "telegram", T0, tenant="tenant-b")
    return {"a": a, "b": b, "c": c, "d": d}


async def test_backfill_history_matches_by_etag_or_sha_and_reports_counts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC5: matched records get the latest ``finished_at``; the summary prints matched, unmatched, updated."""
    h = _Harness(monkeypatch, tmp_path)
    _seed_matching(h)

    code = await h.main(["backfill-history", "--host", HOST])

    assert code == 0
    summary = _summary(capsys)
    assert summary["hashes_matched"] == 2
    assert summary["hashes_unmatched"] == 1
    assert summary["records_updated"] == 3
    state = h.catalog()
    assert state[("Photos", "a.jpg")] == _naive_utc(T0 + timedelta(hours=2))
    assert state[("Photos", "b.jpg")] == _naive_utc(T0 - timedelta(days=3))
    assert state[("Photos/archive", "b-archived.jpg")] == _naive_utc(T0 - timedelta(days=3))
    assert state[("Photos", "c.jpg")] is None, "a failed publish is not history"
    assert state[("Photos", "d.jpg")] is None, "neither a failed record nor another tenant's counts"


async def test_backfill_history_is_idempotent_and_keeps_newer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC5: a second run changes nothing, and an existing newer timestamp is never moved backwards."""
    h = _Harness(monkeypatch, tmp_path)
    _seed_matching(h)
    newer = T0 + timedelta(days=30)
    h.seed_catalog("Photos", "e.jpg", image("magenta"), last_published_at=newer)
    h.publish(sha256(image("magenta")), "telegram", T0)

    assert await h.main(["backfill-history", "--host", HOST]) == 0
    first = h.catalog()
    capsys.readouterr()

    assert await h.main(["backfill-history", "--host", HOST]) == 0

    second_summary = _summary(capsys)
    assert second_summary["records_updated"] == 0
    assert h.catalog() == first
    assert first[("Photos", "e.jpg")] == _naive_utc(newer), "the newer timestamp survives"
    assert first[("Photos", "b.jpg")] is not None


async def test_backfill_history_dry_run_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC5: ``--dry-run`` reports what matched and writes no timestamp."""
    h = _Harness(monkeypatch, tmp_path)
    _seed_matching(h)

    code = await h.main(["backfill-history", "--host", HOST, "--dry-run"])

    assert code == 0
    summary = _summary(capsys)
    assert summary["dry_run"] is True
    assert summary["hashes_matched"] == 2
    assert summary["hashes_unmatched"] == 1
    assert set(h.catalog().values()) == {None}, "nothing is written"
    assert h.s3.writes() == []


async def test_sync_run_ends_with_history_backfill(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """AC6: ``--mode sync`` backfills history last, so an image published before it was catalogued gains it."""
    body = image("red")
    s3 = CatalogS3()
    s3.add("Photos/a.jpg", body)
    h = _Harness(monkeypatch, tmp_path, s3)
    h.publish(sha256(body), "telegram", T0)  # published earlier, never catalogued
    install_fake_openai(monkeypatch, FakeOpenAI(script=[vision_reply()]))

    code = await h.main(["--mode", "sync", "--host", HOST])

    assert code == 0
    state = h.catalog()
    assert set(state) == {("Photos", "a.jpg")}, "the sync catalogued the image"
    assert state[("Photos", "a.jpg")] == _naive_utc(T0), "and the backfill that ends the run stamped its history"
