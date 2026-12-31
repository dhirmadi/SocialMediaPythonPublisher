"""Publisher V2 database layer.

Provides Postgres-backed persistence for caption history, publish records and more.
Orchestrated mode requires it (:func:`require_database`). In standalone mode without
DATABASE_URL, all DB features gracefully degrade to no-ops.
"""

from __future__ import annotations

import logging
import os
import time

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from publisher_v2.config.runtime_settings import RuntimeSettings
from publisher_v2.core.exceptions import ConfigurationError

logger = logging.getLogger("publisher_v2.db")

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None

_HEALTH_CHECK_TTL_SECONDS = 30.0
_health_cache: tuple[bool, float] | None = None


def _normalize_database_url(raw: str) -> str:
    """Normalise a database URL to the ``postgresql+asyncpg://`` scheme.

    Supports Heroku-style ``postgres://`` and plain ``postgresql://`` URLs.
    """
    if raw.startswith("postgres://"):
        return raw.replace("postgres://", "postgresql+asyncpg://", 1)
    if raw.startswith("postgresql://"):
        return raw.replace("postgresql://", "postgresql+asyncpg://", 1)
    return raw


def is_db_available() -> bool:
    """Return True when a DATABASE_URL is configured."""
    return bool(os.environ.get("DATABASE_URL", "").strip())


def require_database(settings: RuntimeSettings) -> None:
    """Refuse to start in orchestrated mode without a database (PUB-054).

    The publish records are what keeps tenants apart and stops a second post there.
    """
    if not settings.is_standalone and not is_db_available():
        raise ConfigurationError("DATABASE_URL must be set in orchestrated mode")


def init_db(
    settings: RuntimeSettings, *, pool_size: int = 3, max_overflow: int = 5
) -> async_sessionmaker[AsyncSession] | None:
    """Create the async engine and session factory.

    Call once at process startup. Returns None when no DATABASE_URL is set.

    ``settings`` supplies the asyncpg connect/command budgets (PUB-047 #186)
    and is required: every call site already holds the process-wide snapshot
    (#143), and a :func:`load_runtime_settings` fallback here would re-parse
    the environment behind their backs. ``pool_size``/``max_overflow`` default to the web
    app's 3 + 5; the catalog commands ask for fewer (PUB-131).
    """
    global _engine, _session_factory  # noqa: PLW0603

    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        logger.warning("DATABASE_URL not set — caption history DB disabled")
        return None

    url = _normalize_database_url(url)
    _engine = create_async_engine(
        url,
        echo=False,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_pre_ping=True,
        # PUB-047 #186: asyncpg-level bounds so no DB call can hang forever.
        connect_args={
            "timeout": settings.db_connect_timeout_seconds,
            "command_timeout": settings.db_command_timeout_seconds,
        },
    )
    _session_factory = async_sessionmaker(bind=_engine, expire_on_commit=False, class_=AsyncSession)
    logger.info("Caption history DB initialised (pool_size=%d, max_overflow=%d)", pool_size, max_overflow)
    return _session_factory


def get_session_factory() -> async_sessionmaker[AsyncSession] | None:
    """Return the session factory, or None if DB was never initialised."""
    return _session_factory


def get_engine() -> AsyncEngine | None:
    """Return the engine, or None if DB was never initialised."""
    return _engine


async def dispose_engine() -> None:
    """Dispose the engine on shutdown. Safe to call even if engine is None."""
    global _engine, _session_factory  # noqa: PLW0603
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _session_factory = None


async def check_connectivity() -> bool:
    """Lightweight connectivity check (``SELECT 1``).

    Results are cached for 30 seconds to avoid hitting the DB on every
    readiness probe.
    """
    global _health_cache  # noqa: PLW0603

    if _engine is None:
        return False

    now = time.monotonic()
    if _health_cache is not None:
        cached_ok, cached_at = _health_cache
        if now - cached_at < _HEALTH_CHECK_TTL_SECONDS:
            return cached_ok

    try:
        async with _engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        _health_cache = (True, now)
        return True
    except Exception:
        _health_cache = (False, now)
        return False


async def has_other_tenant_rows(session_factory: async_sessionmaker[AsyncSession], tenant: str) -> bool:
    """Return True when any ``pv2_*`` table with a tenant column holds a row for a tenant other than ``tenant``.

    Read-only: one ``SELECT ... LIMIT 1`` per table, no writes.
    """
    from sqlalchemy import select

    from publisher_v2.db.models import Base

    tables = [t for t in Base.metadata.sorted_tables if t.name.startswith("pv2_") and "tenant" in t.c]
    async with session_factory() as session:
        for table in tables:
            row = await session.execute(select(table.c.tenant).where(table.c.tenant != tenant).limit(1))
            if row.first() is not None:
                return True
    return False
