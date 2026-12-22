"""Caption history retention keeps a floor of rows per tenant and platform.

``prune_expired`` deletes rows older than the retention window but keeps the
``min_keep_per_platform`` newest rows of each platform, so traffic on one platform never prunes
another platform's history away. Other tenants are never touched.

Real async SQLite (aiosqlite, in memory); nothing is mocked.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from publisher_v2.db.caption_store import CaptionStore
from publisher_v2.db.models import Base, CaptionHistory

TENANT = "tenant-a"
OTHER_TENANT = "tenant-b"
QUIET = "email"
BUSY = "telegram"
FLOOR = 20
RETENTION_DAYS = 90


@pytest.fixture
async def session_factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(bind=engine, expire_on_commit=False, class_=AsyncSession)
    await engine.dispose()


async def _seed_old(
    factory: async_sessionmaker[AsyncSession], *, tenant: str, platform: str, count: int, start: datetime
) -> None:
    """``count`` rows, all older than the retention window, one minute apart (oldest first)."""
    async with factory() as session:
        for i in range(count):
            session.add(
                CaptionHistory(
                    tenant=tenant,
                    platform=platform,
                    caption_text=f"{tenant}/{platform}/{i}",
                    created_at=start + timedelta(minutes=i),
                )
            )
        await session.commit()


async def _captions(factory: async_sessionmaker[AsyncSession], *, tenant: str, platform: str) -> set[str]:
    async with factory() as session:
        rows = await session.execute(
            select(CaptionHistory.caption_text).where(
                CaptionHistory.tenant == tenant, CaptionHistory.platform == platform
            )
        )
        return {text for (text,) in rows}


async def _count(factory: async_sessionmaker[AsyncSession], *, tenant: str) -> int:
    async with factory() as session:
        return int((await session.execute(select(func.count()).where(CaptionHistory.tenant == tenant))).scalar_one())


def _newest(tenant: str, platform: str, count: int, keep: int) -> set[str]:
    return {f"{tenant}/{platform}/{i}" for i in range(count - keep, count)}


async def test_each_platform_keeps_its_floor(session_factory: async_sessionmaker[AsyncSession]) -> None:
    """30 old quiet-platform rows and 200 newer old busy-platform rows: each platform keeps its 20 newest."""
    old = datetime.now(UTC) - timedelta(days=RETENTION_DAYS + 100)
    await _seed_old(session_factory, tenant=TENANT, platform=QUIET, count=30, start=old)
    # The busy platform's rows are all newer than every quiet-platform row.
    await _seed_old(session_factory, tenant=TENANT, platform=BUSY, count=200, start=old + timedelta(days=10))

    store = CaptionStore(session_factory)
    deleted = await store.prune_expired(TENANT, retention_days=RETENTION_DAYS, min_keep_per_platform=FLOOR)

    quiet = await _captions(session_factory, tenant=TENANT, platform=QUIET)
    busy = await _captions(session_factory, tenant=TENANT, platform=BUSY)
    assert quiet == _newest(TENANT, QUIET, 30, FLOOR), f"quiet platform kept {len(quiet)} rows"
    assert busy == _newest(TENANT, BUSY, 200, FLOOR), f"busy platform kept {len(busy)} rows"
    assert deleted == (30 - FLOOR) + (200 - FLOOR)


async def test_other_tenants_untouched_by_prune(session_factory: async_sessionmaker[AsyncSession]) -> None:
    """Pruning one tenant applies the per-platform floor to it and leaves every other tenant's rows."""
    old = datetime.now(UTC) - timedelta(days=RETENTION_DAYS + 100)
    await _seed_old(session_factory, tenant=TENANT, platform=QUIET, count=30, start=old)
    await _seed_old(session_factory, tenant=TENANT, platform=BUSY, count=200, start=old + timedelta(days=10))
    await _seed_old(session_factory, tenant=OTHER_TENANT, platform=QUIET, count=30, start=old)
    await _seed_old(session_factory, tenant=OTHER_TENANT, platform=BUSY, count=200, start=old + timedelta(days=10))

    store = CaptionStore(session_factory)
    await store.prune_expired(TENANT, retention_days=RETENTION_DAYS, min_keep_per_platform=FLOOR)

    assert await _count(session_factory, tenant=TENANT) == 2 * FLOOR
    assert await _count(session_factory, tenant=OTHER_TENANT) == 230
    assert await _captions(session_factory, tenant=OTHER_TENANT, platform=QUIET) == _newest(OTHER_TENANT, QUIET, 30, 30)
