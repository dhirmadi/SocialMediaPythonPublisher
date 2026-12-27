"""Repository for per-platform publish records and the publish lease (#85).

Keys: (tenant, content_hash, platform), unique. Status lifecycle:
leased → unknown (just before the send) → published | failed | unknown. A run
marks a row ``unknown`` before it calls the publisher and overwrites that with
the outcome, so a run that dies while sending leaves ``unknown`` and not a lease
that expires (PUB-109). A row whose platform is not sent goes from ``leased`` to
``failed``. ``failed`` (certainly not delivered) is re-leasable, so a partial
publish retries only the failed platform; ``unknown`` (possibly delivered) never
is: automatic selection passes over the image until an operator says what happened
(``resolve_unknown``; CONFIGURATION.md, "Posts awaiting a delivery check").
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import case, func, or_, select
from sqlalchemy import update as sa_update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from publisher_v2.config.runtime_settings import load_runtime_settings
from publisher_v2.db.models import PublishRecord
from publisher_v2.utils.logging import log_json

logger = logging.getLogger("publisher_v2.db.publish_store")

#: Row error between the mark before a send and its outcome (PUB-109).
SEND_STARTED = "send started; outcome not recorded"

#: A mail connection that ran into the time limit can live on for a while and still deliver.
RESEND_WAIT_SECONDS = 300.0


@dataclass(frozen=True, slots=True)
class PlatformState:
    """What one publish record means now; ``busy`` is held or being sent by a run."""

    status: Literal["published", "failed", "unconfirmed", "busy"]
    leased_at: datetime


def _platform_state(row: PublishRecord, ttl_seconds: float) -> PlatformState:
    status: Literal["published", "failed", "unconfirmed", "busy"]
    if row.status == "published":
        status = "published"
    elif row.status == "leased":
        # Nothing was sent yet, so a lease that has run out is a failure.
        status = "failed" if _is_stale(row.leased_at, ttl_seconds) else "busy"
    elif row.status == "unknown":
        # ``finished_at`` is when the send began; ``leased_at`` can be much older.
        sending = row.error == SEND_STARTED and not _is_stale(row.finished_at, ttl_seconds)
        status = "busy" if sending else "unconfirmed"
    else:
        status = "failed"
    return PlatformState(status=status, leased_at=row.leased_at)


def _is_stale(leased_at: datetime | None, ttl_seconds: float) -> bool:
    """True when a timestamp, usually of a ``leased`` row, is older than the lease TTL (#139).

    Naive timestamps (SQLite) are read as UTC, matching how they are written.
    """
    if leased_at is None:
        # A missing ``finished_at`` counts as a send that is still running.
        # A missing ``leased_at`` cannot happen while the column is non-nullable,
        # and is deliberately NOT a reclaim signal: the SQL guard below tests
        # ``leased_at < cutoff``, which is NULL — never true — for a NULL
        # timestamp, so answering True here would report an ownership the
        # UPDATE could not take.
        return False
    if leased_at.tzinfo is None:
        leased_at = leased_at.replace(tzinfo=UTC)
    return (datetime.now(UTC) - leased_at).total_seconds() > ttl_seconds


class PublishStore:
    """Async repository for the publish lease and per-platform publish state."""

    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], lease_ttl_seconds: float | None = None
    ) -> None:
        """Bind the store to a session factory and fix its lease TTL.

        Args:
            session_factory: Async SQLAlchemy session factory for the caption history DB.
            lease_ttl_seconds: How long a ``leased`` row stays owned before another run may
                reclaim it. ``None`` defers to the runtime settings, read at acquire time;
                pass it explicitly so the DB layer does not re-read the environment on every
                ``acquire_lease`` (#139/#162).
        """
        self._session_factory = session_factory
        # #139/#162: the TTL is a caller-supplied setting, not something the DB
        # layer reads from the environment on every acquire_lease.
        self._lease_ttl_seconds = lease_ttl_seconds

    def _ttl_seconds(self) -> float:
        if self._lease_ttl_seconds is not None:
            return self._lease_ttl_seconds
        return load_runtime_settings().publish_lease_ttl_seconds

    async def acquire_lease(
        self,
        tenant: str,
        content_hash: str,
        platforms: list[str],
        owned: dict[str, datetime] | None = None,
    ) -> dict[str, datetime]:
        """Claim platforms for this run. Returns ``{platform: lease token}`` for the ones it owns.

        PUB-086 (#315): pass ``owned`` to have each token recorded into the caller's
        mapping as the lease is taken, so a claim cut short (timeout, cancellation)
        still tells the caller which rows it may hold. A token is recorded just
        before its commit and withdrawn if the commit shows the lease was lost; a
        token whose commit was interrupted may name a row that never landed, which
        is harmless because every release is fenced on that exact token.

        The token is the exact ``leased_at`` this run stamped. Passing it back to
        ``mark`` fences the write: a run whose lease was reclaimed after its TTL
        lapsed can no longer overwrite the status of the run that took it over.

        - No row → insert a ``leased`` row and own the platform.
        - ``failed`` row → re-lease (retry allowed) and own it.
        - ``leased`` / ``published`` / ``unknown`` row → skip.

        Both branches are race-safe against concurrent callers racing on the
        *same* (tenant, content_hash, platform):

        - The insert branch relies on the unique constraint — a concurrent
          insert that loses the race gets an ``IntegrityError`` and simply
          does not own that platform.
        - The re-lease branch uses a single conditional
          ``UPDATE ... WHERE status = 'failed'`` rather than a read-then-write
          of the ORM object, so only the run whose UPDATE actually flips the
          row (``rowcount == 1``) owns it. A second concurrent re-lease
          attempt re-evaluates the WHERE clause against the now-committed row
          and affects zero rows, instead of a stale in-memory read letting
          both callers believe they won the lease.
        """
        ttl_seconds = self._ttl_seconds()
        if owned is None:
            owned = {}
        for platform in platforms:
            async with self._session_factory() as session:
                existing = (
                    await session.execute(
                        select(PublishRecord).where(
                            PublishRecord.tenant == tenant,
                            PublishRecord.content_hash == content_hash,
                            PublishRecord.platform == platform,
                        )
                    )
                ).scalar_one_or_none()
                if existing is None:
                    # Stamped here rather than by the column's server default, so
                    # the value handed back as the token is exactly the one in
                    # the row (the default has second precision).
                    token = datetime.now(UTC)
                    session.add(
                        PublishRecord(
                            tenant=tenant,
                            content_hash=content_hash,
                            platform=platform,
                            status="leased",
                            leased_at=token,
                        )
                    )
                    owned[platform] = token
                    try:
                        await session.commit()
                    except IntegrityError:
                        # Lost the race to a concurrent run — it owns the lease.
                        del owned[platform]
                        await session.rollback()
                elif existing.status == "failed":
                    token = datetime.now(UTC)
                    result = await session.execute(
                        sa_update(PublishRecord)
                        .where(
                            PublishRecord.tenant == tenant,
                            PublishRecord.content_hash == content_hash,
                            PublishRecord.platform == platform,
                            PublishRecord.status == "failed",
                        )
                        .values(
                            status="leased",
                            leased_at=token,
                            error=None,
                            finished_at=None,
                        )
                        .execution_options(synchronize_session=False)
                    )
                    if getattr(result, "rowcount", 0) == 1:
                        # Lost the race to a concurrent re-lease attempt otherwise.
                        owned[platform] = token
                    await session.commit()
                elif existing.status == "leased" and _is_stale(existing.leased_at, ttl_seconds):
                    # #139: the run holding this lease crashed between the lease
                    # and the mark. Reclaim with a single conditional UPDATE that
                    # re-tests staleness in SQL (``leased_at < cutoff``): the
                    # winner stamps a fresh ``leased_at``, so a concurrent
                    # reclaim re-evaluates the WHERE against the committed row,
                    # matches nothing and does not also believe it won. The
                    # cutoff is compared, never the exact ``leased_at`` we read —
                    # rows stamped by the column's server default have
                    # second-precision timestamps that an equality test misses.
                    cutoff = datetime.now(UTC) - timedelta(seconds=ttl_seconds)
                    token = datetime.now(UTC)
                    result = await session.execute(
                        sa_update(PublishRecord)
                        .where(
                            PublishRecord.tenant == tenant,
                            PublishRecord.content_hash == content_hash,
                            PublishRecord.platform == platform,
                            PublishRecord.status == "leased",
                            PublishRecord.leased_at < cutoff,
                        )
                        .values(status="leased", leased_at=token, error=None, finished_at=None)
                        .execution_options(synchronize_session=False)
                    )
                    reclaimed = getattr(result, "rowcount", 0) == 1
                    if reclaimed:
                        owned[platform] = token
                    await session.commit()
                    if reclaimed:
                        log_json(
                            logger,
                            logging.WARNING,
                            "publish_lease_reclaimed",
                            tenant=tenant,
                            platform=platform,
                            ttl_seconds=ttl_seconds,
                        )
        return owned

    async def mark(
        self,
        tenant: str,
        content_hash: str,
        platform: str,
        status: str,
        post_id: str | None = None,
        error: str | None = None,
        lease_token: datetime | None = None,
    ) -> bool:
        """Record the outcome for one platform. Returns whether the write landed.

        With ``lease_token`` the write is fenced: it only lands while the row
        still carries the ``leased_at`` this run stamped. Without the fence, a
        run whose lease had already been reclaimed past the TTL could mark the
        row ``failed`` — making it re-leasable — while the run that took it over
        was still publishing, so a third run could post the same image again.
        """
        async with self._session_factory() as session:
            if lease_token is not None:
                result = await session.execute(
                    sa_update(PublishRecord)
                    .where(
                        PublishRecord.tenant == tenant,
                        PublishRecord.content_hash == content_hash,
                        PublishRecord.platform == platform,
                        PublishRecord.leased_at == lease_token,
                    )
                    .values(status=status, post_id=post_id, error=error, finished_at=datetime.now(UTC))
                    .execution_options(synchronize_session=False)
                )
                await session.commit()
                if getattr(result, "rowcount", 0) == 1:
                    return True
                log_json(
                    logger,
                    logging.WARNING,
                    "publish_mark_lease_lost",
                    tenant=tenant,
                    platform=platform,
                    status=status,
                )
                return False
            row = (
                await session.execute(
                    select(PublishRecord).where(
                        PublishRecord.tenant == tenant,
                        PublishRecord.content_hash == content_hash,
                        PublishRecord.platform == platform,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                row = PublishRecord(tenant=tenant, content_hash=content_hash, platform=platform)
                session.add(row)
            row.status = status
            row.post_id = post_id
            row.error = error
            row.finished_at = datetime.now(UTC)
            await session.commit()
            return True

    async def posted_platforms(self, tenant: str, content_hash: str) -> set[str]:
        """Platforms already ``published`` for this tenant + content hash."""
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(PublishRecord.platform).where(
                        PublishRecord.tenant == tenant,
                        PublishRecord.content_hash == content_hash,
                        PublishRecord.status == "published",
                    )
                )
            ).all()
        return {platform for (platform,) in rows}

    async def platform_states(self, tenant: str, content_hash: str) -> dict[str, PlatformState]:
        """The state of every platform that has a record for this image. Read-only."""
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(PublishRecord).where(
                        PublishRecord.tenant == tenant, PublishRecord.content_hash == content_hash
                    )
                )
            ).scalars()
            ttl_seconds = self._ttl_seconds()
            return {row.platform: _platform_state(row, ttl_seconds) for row in rows}

    async def resolve_unknown(
        self,
        tenant: str,
        content_hash: str,
        platform: str,
        status: Literal["published", "failed"],
        leased_at: datetime,
    ) -> bool:
        """Settle one unconfirmed delivery the way an operator says; returns whether the row was changed.

        The single UPDATE repeats every condition, so a row that changed after the caller read it is
        left alone. ``failed`` lets the next publish send again and needs ``RESEND_WAIT_SECONDS`` more.
        ``leased_at`` stays, so that a run that is still alive can record the true outcome.
        """
        now = datetime.now(UTC)
        conditions = [
            PublishRecord.tenant == tenant,
            PublishRecord.content_hash == content_hash,
            PublishRecord.platform == platform,
            PublishRecord.status == "unknown",
            PublishRecord.leased_at == leased_at,
            # Not being sent, as in ``_platform_state``; a missing ``finished_at`` matches neither comparison.
            or_(
                PublishRecord.error.is_(None),
                PublishRecord.error != SEND_STARTED,
                PublishRecord.finished_at < now - timedelta(seconds=self._ttl_seconds()),
            ),
        ]
        if status == "failed":
            conditions.append(PublishRecord.finished_at < now - timedelta(seconds=RESEND_WAIT_SECONDS))
        async with self._session_factory() as session:
            result = await session.execute(
                sa_update(PublishRecord)
                .where(*conditions)
                .values(status=status, error=None)
                .execution_options(synchronize_session=False)
            )
            await session.commit()
        return getattr(result, "rowcount", 0) == 1

    async def blocked_hashes(self, tenant: str, platforms: list[str]) -> set[str]:
        """Hashes held back until an operator confirms a delivery (PUB-109). Read-only.

        A hash is in the set when every one of ``platforms`` is ``published`` or ``unknown`` and at
        least one is ``unknown``: a run could send nothing for it. No platforms gives an empty set.
        """
        wanted = set(platforms)
        if not wanted:
            return set()
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(PublishRecord.content_hash)
                    .where(
                        PublishRecord.tenant == tenant,
                        PublishRecord.platform.in_(wanted),
                        PublishRecord.status.in_(("published", "unknown")),
                    )
                    .group_by(PublishRecord.content_hash)
                    # One row per platform (unique key), so the count covers every platform.
                    .having(
                        func.count() == len(wanted),
                        func.sum(case((PublishRecord.status == "unknown", 1), else_=0)) > 0,
                    )
                )
            ).all()
        return {content_hash for (content_hash,) in rows}
