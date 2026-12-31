"""Repository for the image catalog (PUB-131).

Rows are keyed by path: (tenant, folder, filename). The same bytes at a second path get
their own row with the analysis copied from the first (``copy_analysis``), so no second
OpenAI call is needed.

Unlike the caption stores, the write methods raise: the catalog command counts consecutive
database failures and stops (AC19). Only the phase-2 hooks swallow store errors.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import ColumnElement, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from publisher_v2.db.models import ImageCatalog, PublishRecord

# The columns a duplicate copies from the row that holds the same bytes.
_COPIED_FIELDS = (
    "analysis",
    "location",
    "restraint",
    "tie_type",
    "rope_material",
    "pose_family",
    "framing",
    "colour_mode",
    "light_key",
    "intensity",
    "face_visible",
    "width",
    "height",
    "orientation",
    "dhash",
    "captured_at",
    "model_version",
    "prompt_version",
    "schema_version",
    "status",
    "error_category",
)


@dataclasses.dataclass(frozen=True)
class FlowRow:
    """The columns the flow-aware pick reads (PUB-133): no analysis JSON."""

    folder: str
    filename: str
    etag: str | None
    sha256: str | None
    status: str
    location: str | None
    intensity: int | None
    framing: str | None
    dhash: str | None
    captured_at: datetime | None
    last_published_at: datetime | None


def _aware(value: datetime) -> datetime:
    """UTC-aware form of ``value`` (SQLite hands timezone-aware columns back naive)."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class ImageCatalogStore:
    """Async repository for ``pv2_image_catalog`` rows; every method raises on a database error."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        """Bind the store to a session factory."""
        self._session_factory = session_factory

    async def upsert(self, tenant: str, folder: str, filename: str, **values: Any) -> None:
        """Create or update the row at (tenant, folder, filename) with ``values``, and commit."""
        async with self._session_factory() as session:
            row = await self._get(session, tenant, folder, filename)
            if row is None:
                session.add(ImageCatalog(tenant=tenant, folder=folder, filename=filename, **values))
            else:
                for key, value in values.items():
                    setattr(row, key, value)
            await session.commit()

    async def get(self, tenant: str, folder: str, filename: str) -> ImageCatalog | None:
        """Return the row at (tenant, folder, filename), or None."""
        async with self._session_factory() as session:
            return await self._get(session, tenant, folder, filename)

    async def find_by_sha(self, tenant: str, sha256: str) -> list[ImageCatalog]:
        """Return this tenant's rows for ``sha256``, ordered by folder and filename."""
        async with self._session_factory() as session:
            stmt = (
                select(ImageCatalog)
                .where(ImageCatalog.tenant == tenant, ImageCatalog.sha256 == sha256)
                .order_by(ImageCatalog.folder, ImageCatalog.filename)
            )
            return list((await session.execute(stmt)).scalars().all())

    async def list_rows(self, tenant: str) -> list[ImageCatalog]:
        """Return every row of ``tenant``, ordered by folder and filename."""
        async with self._session_factory() as session:
            stmt = (
                select(ImageCatalog)
                .where(ImageCatalog.tenant == tenant)
                .order_by(ImageCatalog.folder, ImageCatalog.filename)
            )
            return list((await session.execute(stmt)).scalars().all())

    async def copy_analysis(
        self,
        tenant: str,
        sha256: str,
        *,
        folder: str,
        filename: str,
        size: int | None,
        etag: str | None,
        source: ImageCatalog | None = None,
    ) -> bool:
        """Give (tenant, folder, filename) the analysis of another row with the same bytes.

        ``source`` is the row the caller chose (e.g. ``ok`` at the current versions); without it an
        ``ok`` row is preferred. The copy writes no sidecar, so ``sidecar_written`` is false.
        Returns False when this tenant has no other row for ``sha256``.
        """
        if source is None:
            sources = [
                r for r in await self.find_by_sha(tenant, sha256) if (r.folder, r.filename) != (folder, filename)
            ]
            if not sources:
                return False
            source = next((r for r in sources if r.status == "ok"), sources[0])
        values = {name: getattr(source, name) for name in _COPIED_FIELDS}
        await self.upsert(
            tenant,
            folder,
            filename,
            sha256=sha256,
            size=size,
            etag=etag,
            attempts=0,
            sidecar_written=False,
            **values,
        )
        return True

    async def move(
        self,
        tenant: str,
        folder: str,
        filename: str,
        *,
        to_folder: str,
        to_filename: str,
        size: int | None,
        etag: str | None,
    ) -> None:
        """Move the row at (tenant, folder, filename) to a new path, keeping its analysis."""
        async with self._session_factory() as session:
            row = await self._get(session, tenant, folder, filename)
            if row is None:
                return
            row.folder, row.filename, row.size, row.etag = to_folder, to_filename, size, etag
            await session.commit()

    async def mark_changed(self, tenant: str, folder: str, filename: str) -> None:
        """Clear size and ETag of an existing row so the next ``plan`` sees the image as changed. Never creates a row."""
        async with self._session_factory() as session:
            row = await self._get(session, tenant, folder, filename)
            if row is None:
                return
            row.size, row.etag = None, None
            await session.commit()

    async def delete(self, tenant: str, folder: str, filename: str) -> None:
        """Delete the row at (tenant, folder, filename), if any."""
        async with self._session_factory() as session:
            await session.execute(
                delete(ImageCatalog).where(
                    ImageCatalog.tenant == tenant, ImageCatalog.folder == folder, ImageCatalog.filename == filename
                )
            )
            await session.commit()

    async def mark_published(self, tenant: str, sha256: str, at: datetime, *, only_missing: bool = False) -> int:
        """Stamp ``last_published_at = at`` on this tenant's rows with ``sha256`` where it is null or older.

        With ``only_missing`` an existing date stays, also when it is older. Returns the number of rows changed.
        """
        at = _aware(at)
        replaceable: ColumnElement[bool] = ImageCatalog.last_published_at.is_(None)
        if not only_missing:
            replaceable = or_(replaceable, ImageCatalog.last_published_at < at)
        async with self._session_factory() as session:
            stmt = (
                update(ImageCatalog)
                .where(
                    ImageCatalog.tenant == tenant,
                    ImageCatalog.sha256 == sha256,
                    replaceable,
                )
                .values(last_published_at=at)
            )
            result = await session.execute(stmt)
            await session.commit()
            return int(getattr(result, "rowcount", 0) or 0)

    async def flow_snapshot(self, tenant: str) -> list[FlowRow]:
        """Return the flow columns of every row of ``tenant``, without the analysis JSON."""
        async with self._session_factory() as session:
            stmt = select(
                ImageCatalog.folder,
                ImageCatalog.filename,
                ImageCatalog.etag,
                ImageCatalog.sha256,
                ImageCatalog.status,
                ImageCatalog.location,
                ImageCatalog.intensity,
                ImageCatalog.framing,
                ImageCatalog.dhash,
                ImageCatalog.captured_at,
                ImageCatalog.last_published_at,
            ).where(ImageCatalog.tenant == tenant)
            return [FlowRow(*row) for row in (await session.execute(stmt)).all()]

    async def backfill_history(self, tenant: str, *, dry_run: bool = False) -> dict[str, int]:
        """Stamp history from ``published`` publish records (PUB-133 scope 4).

        Takes the latest ``finished_at`` per ``content_hash`` and stamps every catalog row whose
        ``etag`` or ``sha256`` equals it, never moving a timestamp backwards. Uses one connection.
        Returns ``hashes_matched``, ``hashes_unmatched`` and ``records_updated`` (what a dry run would update).
        """
        async with self._session_factory() as session:
            published = (
                await session.execute(
                    select(PublishRecord.content_hash, PublishRecord.finished_at).where(
                        PublishRecord.tenant == tenant,
                        PublishRecord.status == "published",
                        PublishRecord.finished_at.is_not(None),
                    )
                )
            ).all()
            latest: dict[str, datetime] = {}
            for content_hash, finished in published:
                moment = _aware(finished)
                if content_hash not in latest or moment > latest[content_hash]:
                    latest[content_hash] = moment
            rows = (await session.execute(select(ImageCatalog).where(ImageCatalog.tenant == tenant))).scalars().all()
            matched: set[str] = set()
            updated = 0
            for row in rows:
                candidates = [(h, latest[h]) for h in {row.etag, row.sha256} if h and h in latest]
                if not candidates:
                    continue
                matched.update(h for h, _ in candidates)
                best = max(moment for _, moment in candidates)
                if row.last_published_at is not None and _aware(row.last_published_at) >= best:
                    continue
                updated += 1
                if not dry_run:
                    row.last_published_at = best
            if not dry_run:
                await session.commit()
            return {
                "hashes_matched": len(matched),
                "hashes_unmatched": len(latest) - len(matched),
                "records_updated": updated,
            }

    @staticmethod
    async def _get(session: AsyncSession, tenant: str, folder: str, filename: str) -> ImageCatalog | None:
        stmt = select(ImageCatalog).where(
            ImageCatalog.tenant == tenant, ImageCatalog.folder == folder, ImageCatalog.filename == filename
        )
        return (await session.execute(stmt)).scalar_one_or_none()
