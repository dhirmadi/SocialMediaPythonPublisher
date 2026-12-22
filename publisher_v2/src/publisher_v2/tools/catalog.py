"""Operator CLI: catalog a tenant's images with vision analysis and fixed labels (PUB-131 phase 1).

Usage:
    uv run python -m publisher_v2.tools.catalog plan --host <host> [--folder root|keep|archive] [--limit N]
    uv run python -m publisher_v2.tools.catalog --mode sync --host <host> [--folder ...] [--limit N] [--dry-run]
    uv run python -m publisher_v2.tools.catalog backfill-history --host <host> [--dry-run]

``backfill-history`` (PUB-133) stamps ``last_published_at`` on catalog rows from ``published``
publish records, matching by ETag or SHA-256, and never moves a timestamp backwards. A writing
sync run ends with the same backfill.

``plan`` is read-only: it lists the root, keep and archive folders (never the remove folder),
reconciles moved and missing rows on paper, and prints what a sync run would analyse with a cost
estimate. ``--mode sync`` analyses the planned images one at a time, committing each row before
the next image starts, and writes a sidecar only where none exists (AC4). ``--dry-run`` reads and
hashes only. Config comes from ``get_config_source()`` for ``--host``; the OpenAI key from
``resolve_openai_config``. One run per tenant at a time (a Postgres advisory lock).

Every run prints one JSON summary line on stdout. Errors are reported as class, HTTP status and
API error code only (AC9): never keys, the R2 endpoint, signed URLs or image bytes.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import dataclasses
import functools
import hashlib
import json
import logging
import sys
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import openai
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from publisher_v2.config.library_folders import catalog_folders
from publisher_v2.config.openai_resolver import resolve_openai_config
from publisher_v2.config.runtime_settings import load_runtime_settings
from publisher_v2.config.schema import ApplicationConfig
from publisher_v2.config.source import get_config_source
from publisher_v2.core.exceptions import AIServiceError, VisionReplyError
from publisher_v2.core.models import AIUsage, ImageAnalysis
from publisher_v2.db import init_db
from publisher_v2.db.image_catalog_store import ImageCatalogStore
from publisher_v2.db.models import ImageCatalog
from publisher_v2.services.ai import VisionAnalyzerOpenAI, VisionResult
from publisher_v2.services.catalog_labels import LABEL_FIELDS, PROMPT_VERSION, SCHEMA_VERSION
from publisher_v2.services.managed_storage import ManagedStorage
from publisher_v2.services.sidecar import generate_and_upload_sidecar
from publisher_v2.utils.images import image_features
from publisher_v2.utils.logging import describe_error, log_json, root_cause, setup_logging

logger = logging.getLogger("publisher_v2.tools.catalog")

# Standard (not Batch) prices in USD per 1M tokens: (input, output). Check them when they change.
# The gpt-6-luna prices were back-derived from the spec's $1.87 projection for 2,424 images, not read
# from OpenAI's pricing page: check them there before relying on the estimate.
PRICES_AS_OF = "2026-12-16"
PRICES_PER_MILLION: dict[str, tuple[float, float]] = {
    "gpt-6-luna": (0.10, 0.50),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
}
# Per-image token estimate for ``plan``: the 2026-12-16 measurement (3,705 in, 803 out) plus the labels.
EST_PROMPT_TOKENS_PER_IMAGE = 3_900
EST_COMPLETION_TOKENS_PER_IMAGE = 950

# PUB-132 VisionReplyError categories → row status; the category is stored as is.
# json_decode_error is not here (a truncated partial-JSON reply fails the analyzer's JSON re-ask
# with it): it is stored as failed/openai like any other OpenAI failure.
_REPLY_STATUS = {
    "refusal": "refused",
    "content_filter": "refused",
    "length": "empty_reply",
    "empty_reply": "empty_reply",
    "empty_description": "empty_reply",
}
MAX_ATTEMPTS = 3  # a non-ok row is retried while attempts is below this (AC3)
STOP_AFTER = 3  # consecutive fatal OpenAI errors, or database write failures, that stop a run (AC19)
FOLDER_CHOICES = ("root", "keep", "archive")
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png")
_LOCK_NAMESPACE = "pv2_image_catalog"


def estimate_cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    """Estimated OpenAI cost from the dated price constants; 0.0 for a model without a price."""
    for name in sorted(PRICES_PER_MILLION, key=len, reverse=True):
        if model.startswith(name):
            price_in, price_out = PRICES_PER_MILLION[name]
            return (prompt_tokens * price_in + completion_tokens * price_out) / 1_000_000
    return 0.0


@dataclasses.dataclass(frozen=True)
class _Listed:
    """One image in storage: folder (key prefix, no slashes), filename, size and ETag."""

    folder: str
    filename: str
    size: int | None
    etag: str


@dataclasses.dataclass
class CatalogRun:
    """The outcome of one run: exit code, the planned ``(folder, filename)`` pairs and the summary."""

    exit_code: int
    selected: list[tuple[str, str]]
    summary: dict[str, Any]
    lock_held: bool = False


@dataclasses.dataclass
class _Tally:
    """Counters behind the summary line (AC15)."""

    command: str
    model: str
    status: Counter[str] = dataclasses.field(default_factory=Counter)
    categories: Counter[str] = dataclasses.field(default_factory=Counter)
    substitutions: Counter[str] = dataclasses.field(default_factory=Counter)
    reasons: Counter[str] = dataclasses.field(default_factory=Counter)
    duplicates: int = 0
    moved: int = 0
    removed: int = 0
    hashed: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    selected: int = 0

    def outcome(self, status: str, category: str | None) -> None:
        self.status[status] += 1
        if category:
            self.categories[category] += 1

    def add_tokens(self, usage: AIUsage | None) -> None:
        if usage is not None:
            self.prompt_tokens += usage.prompt_tokens
            self.completion_tokens += usage.completion_tokens

    def summary(self) -> dict[str, Any]:
        if self.command == "plan":
            cost = estimate_cost_usd(
                self.model, self.selected * EST_PROMPT_TOKENS_PER_IMAGE, self.selected * EST_COMPLETION_TOKENS_PER_IMAGE
            )
        else:
            cost = estimate_cost_usd(self.model, self.prompt_tokens, self.completion_tokens)
        return {
            "command": self.command,
            "selected": self.selected,
            "reasons": dict(self.reasons),
            "status": dict(self.status),
            "categories": dict(self.categories),
            "duplicates": self.duplicates,
            "moved": self.moved,
            "removed": self.removed,
            "hashed": self.hashed,
            "tokens": {
                "prompt": self.prompt_tokens,
                "completion": self.completion_tokens,
                "total": self.prompt_tokens + self.completion_tokens,
            },
            "estimated_cost_usd": cost,
            "prices_as_of": PRICES_AS_OF,
            "substitutions": {name: self.substitutions[name] for name in LABEL_FIELDS},
        }


def _err(message: str) -> None:
    sys.stderr.write(message + "\n")


def _notify(message: str, report: bool) -> None:
    """Operator line on stderr for the CLI; a log warning when ``report`` is off (the web sync)."""
    if report:
        _err(message)
    else:
        logger.warning(message)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_fatal(exc: BaseException) -> bool:
    """A non-retryable OpenAI error that stops the run when repeated (AC19): 401/403, or 429 out of quota."""
    root = root_cause(exc)
    if isinstance(root, openai.AuthenticationError | openai.PermissionDeniedError):
        return True
    return getattr(root, "status_code", None) == 429 and getattr(root, "code", None) == "insufficient_quota"


def _stale_reason(row: ImageCatalog, model: str) -> str | None:
    """Why a row at unchanged bytes needs analysis (AC3), or None when it is current.

    Versions come before the attempts cap: a new version re-includes an exhausted row.
    """
    if (row.model_version, row.prompt_version, row.schema_version) != (model, PROMPT_VERSION, SCHEMA_VERSION):
        return "outdated"
    if row.status != "ok":
        return "retry" if row.attempts < MAX_ATTEMPTS else None
    analysis = row.analysis if isinstance(row.analysis, dict) else {}
    if not str(analysis.get("description") or "").strip():
        return "empty"
    return None


def _plan_reason(row: ImageCatalog | None, item: _Listed, model: str) -> str | None:
    """Why ``item`` is planned for analysis (AC3), or None when it is skipped."""
    if row is None:
        return "new"
    if row.size != item.size or row.etag != item.etag:
        return "changed"
    return _stale_reason(row, model)


async def _list_images(storage: ManagedStorage, folders: list[str]) -> list[_Listed]:
    """The images directly in each folder, with size and ETag from the listing."""
    out: list[_Listed] = []
    for folder in folders:
        prefix = f"{folder}/" if folder else ""
        cursor: str | None = None
        while True:
            page = await storage.list_objects(prefix, cursor)
            for obj in page["items"]:
                name = str(obj["key"])[len(prefix) :]
                if not name or "/" in name or not name.lower().endswith(IMAGE_EXTENSIONS):
                    continue
                out.append(_Listed(folder, name, obj.get("size"), str(obj.get("etag") or "")))
            cursor = page.get("cursor")
            if not cursor:
                break
    return out


@asynccontextmanager
async def tenant_lock(session_factory: async_sessionmaker[AsyncSession] | None, tenant: str) -> AsyncIterator[bool]:
    """Hold the tenant's catalog lock for the run; yields whether it was acquired (AC20).

    On Postgres a session-level ``pg_try_advisory_lock`` on one pooled connection, held until the
    run ends. Without a database, or on SQLite, there is nothing to share and it yields True.
    """
    bind = session_factory.kw.get("bind") if session_factory is not None else None
    if bind is None or bind.dialect.name != "postgresql":
        yield True
        return
    key = int.from_bytes(hashlib.sha256(f"{_LOCK_NAMESPACE}:{tenant}".encode()).digest()[:8], "big", signed=True)
    async with bind.connect() as conn:
        acquired = bool((await conn.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": key})).scalar())
        await conn.commit()
        try:
            yield acquired
        finally:
            if acquired:
                await conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
                await conn.commit()


class _SyncRun:
    """State for one sync run: the store, counters and the consecutive-failure streaks."""

    def __init__(
        self,
        *,
        storage: ManagedStorage,
        config: ApplicationConfig,
        tenant: str,
        store: ImageCatalogStore,
        analyzer: VisionAnalyzerOpenAI,
        tally: _Tally,
        model: str,
    ) -> None:
        self.storage = storage
        self.config = config
        self.tenant = tenant
        self.store = store
        self.analyzer = analyzer
        self.tally = tally
        self.model = model
        self.db_streak = 0
        self.fatal_streak = 0

    async def write(self, op: Callable[[], Awaitable[Any]], *, folder: str, filename: str) -> bool:
        """Run one store write; a failure is logged and counted toward the stop rule (AC19)."""
        try:
            await op()
        except Exception as exc:
            self.db_streak += 1
            log_json(
                logger,
                logging.ERROR,
                "catalog_db_write_failed",
                folder=folder,
                filename=filename,
                error=describe_error(exc),
            )
            return False
        self.db_streak = 0
        return True

    async def sidecar_if_missing(self, item: _Listed, analysis: ImageAnalysis, sha: str) -> bool:
        """Write the sidecar beside the image unless one exists (AC4: never overwrite). True when written."""
        try:
            if await self.storage.sidecar_exists(item.folder, item.filename):
                return False
            await generate_and_upload_sidecar(
                self.storage,
                self.config,
                item.filename,
                analysis,
                analysis.sd_caption or "",
                self.model,
                sha256=sha,
                log_prefix="catalog_sidecar",
                folder=item.folder,
                # AC4: a sidecar written between the check and this PUT is not overwritten (412).
                if_absent=True,
            )
        except Exception as exc:
            log_json(
                logger,
                logging.WARNING,
                "catalog_sidecar_failed",
                folder=item.folder,
                filename=item.filename,
                error=describe_error(exc),
            )
            return False
        return True

    async def record(self, item: _Listed, status: str, category: str | None, **values: Any) -> None:
        """Count the outcome and write the row (versions always; analysis and labels as given)."""
        self.tally.outcome(status, category)
        log_json(logger, logging.INFO, "catalog_image", folder=item.folder, filename=item.filename, status=status)
        await self.write(
            lambda: self.store.upsert(
                self.tenant,
                item.folder,
                item.filename,
                size=item.size,
                etag=item.etag,
                status=status,
                error_category=category,
                model_version=self.model,
                prompt_version=PROMPT_VERSION,
                schema_version=SCHEMA_VERSION,
                **values,
            ),
            folder=item.folder,
            filename=item.filename,
        )

    async def image(self, item: _Listed, row: ImageCatalog | None) -> None:
        """Catalog one image: download, features, moved/duplicate check, analysis, sidecar, row."""
        same_bytes = row is not None and row.size == item.size and row.etag == item.etag
        failed_attempts = (row.attempts if row is not None and same_bytes else 0) + 1
        kept_sidecar = bool(row is not None and row.sidecar_written)
        cleared: dict[str, Any] = {"analysis": None, **dict.fromkeys(LABEL_FIELDS)}
        try:
            data = await self.storage.download_image(item.folder, item.filename)
        except Exception as exc:
            self._log_failure(item, "storage", exc)
            # N2: the bytes were never read, so the earlier analysis and labels stay on the row.
            await self.record(item, "failed", "storage", attempts=failed_attempts)
            return
        sha = await asyncio.to_thread(_sha256, data)
        try:
            features = await asyncio.to_thread(image_features, data)
        except Exception as exc:
            self._log_failure(item, "decode", exc)
            await self.record(item, "failed", "decode", sha256=sha, attempts=failed_attempts, **cleared)
            return

        if await self._copy_duplicate(item, sha):
            return

        status: str = "ok"
        category: str | None = None
        result: VisionResult | None = None
        try:
            result = await self._analyze(data)
        except VisionReplyError as exc:
            # PUB-132: the analyzer raises on an unusable reply; map its category to a row status.
            self.fatal_streak = 0
            self._log_failure(item, exc.category, exc)
            reply_status = _REPLY_STATUS.get(exc.category)
            if reply_status is None:  # json_decode_error: as any other OpenAI failure
                await self.record(item, "failed", "openai", sha256=sha, attempts=failed_attempts, **cleared)
                return
            status, category = reply_status, exc.category
        except Exception as exc:
            self.fatal_streak = self.fatal_streak + 1 if _is_fatal(exc) else 0
            self._log_failure(item, "openai", exc)
            await self.record(item, "failed", "openai", sha256=sha, attempts=failed_attempts, **cleared)
            return
        else:
            self.fatal_streak = 0

        feature_values = {
            "sha256": sha,
            "width": features.width,
            "height": features.height,
            "orientation": features.orientation,
            "dhash": f"{features.dhash:016x}",
            "captured_at": features.captured_at,
        }
        if result is None:
            await self.record(
                item,
                status,
                category,
                attempts=failed_attempts,
                sidecar_written=kept_sidecar,
                **feature_values,
                **cleared,
            )
            return
        self.tally.substitutions.update(result.substitutions)
        written = await self.sidecar_if_missing(item, result.analysis, sha)
        await self.record(
            item,
            status,
            None,
            attempts=0,
            sidecar_written=written or kept_sidecar,
            analysis=dataclasses.asdict(result.analysis),
            **dataclasses.asdict(result.labels),
            **feature_values,
        )

    async def _copy_duplicate(self, item: _Listed, sha: str) -> bool:
        """D3: the same bytes at another path with a current ``ok`` row: copy its analysis, no OpenAI call."""
        try:
            rows = await self.store.find_by_sha(self.tenant, sha)
        except Exception as exc:
            log_json(logger, logging.ERROR, "catalog_db_read_failed", filename=item.filename, error=describe_error(exc))
            return False
        source = next(
            (
                r
                for r in rows
                if (r.folder, r.filename) != (item.folder, item.filename) and _stale_reason(r, self.model) is None
            ),
            None,
        )
        if source is None:
            return False
        copied = await self.write(
            lambda: self.store.copy_analysis(
                self.tenant,
                sha,
                folder=item.folder,
                filename=item.filename,
                size=item.size,
                etag=item.etag,
                source=source,
            ),
            folder=item.folder,
            filename=item.filename,
        )
        self.tally.duplicates += 1
        self.tally.outcome(source.status, source.error_category)
        if copied and isinstance(source.analysis, dict):
            names = {f.name for f in dataclasses.fields(ImageAnalysis)}
            with contextlib.suppress(TypeError):
                analysis = ImageAnalysis(**{k: v for k, v in source.analysis.items() if k in names})
                if await self.sidecar_if_missing(item, analysis, sha):
                    await self.write(
                        lambda: self.store.upsert(self.tenant, item.folder, item.filename, sidecar_written=True),
                        folder=item.folder,
                        filename=item.filename,
                    )
        return True

    async def _analyze(self, data: bytes) -> VisionResult:
        """At most 2 vision passes per image (AC5b); every pass's tokens are counted, failed ones too.

        With the analyzer's own fallback enabled, ``analyze_detailed`` already ran primary and
        fallback, so no further call. Without it, an unusable reply gets one more pass at the
        fallback settings.
        """
        try:
            result = await self.analyzer.analyze_detailed(data)
        except VisionReplyError as exc:
            self.tally.add_tokens(exc.usage)
            if self.config.openai.vision_fallback_enabled:
                raise
            try:
                result = await self.analyzer.analyze_detailed(data, fallback=True)
            except AIServiceError as retry_exc:
                self.tally.add_tokens(retry_exc.usage)
                raise
        except AIServiceError as exc:
            self.tally.add_tokens(exc.usage)
            raise
        self.tally.add_tokens(result.usage)
        return result

    @staticmethod
    def _log_failure(item: _Listed, category: str, exc: BaseException) -> None:
        log_json(
            logger,
            logging.WARNING,
            "catalog_image_failed",
            folder=item.folder,
            filename=item.filename,
            category=category,
            error=describe_error(exc),
        )


async def _hash_object(storage: ManagedStorage, item: _Listed) -> str | None:
    """SHA-256 of a listed object's bytes, or None when it cannot be read (a read; no write)."""
    try:
        data = await storage.download_image(item.folder, item.filename)
    except Exception as exc:
        _SyncRun._log_failure(item, "storage", exc)
        return None
    return await asyncio.to_thread(_sha256, data)


async def _reconcile(
    storage: ManagedStorage,
    rows: list[ImageCatalog],
    listed_by_path: dict[tuple[str, str], _Listed],
    folders: set[str],
) -> tuple[list[tuple[ImageCatalog, _Listed]], list[ImageCatalog]]:
    """AC18: pair each row whose path is gone with the listed path now holding its bytes.

    First by listing size and ETag; failing that, by the SHA-256 of the unrowed listed objects of
    the same size (an ETag changes on a multipart copy). Independent of ``--folder``/``--limit``,
    and read-only. Returns ``(moves, orphans)``: orphans are rows whose bytes are nowhere.
    """
    rowed = {(r.folder, r.filename) for r in rows}
    unrowed = {p: i for p, i in listed_by_path.items() if p not in rowed}
    gone = [r for r in rows if r.folder in folders and (r.folder, r.filename) not in listed_by_path]
    moves: list[tuple[ImageCatalog, _Listed]] = []
    unmatched: list[ImageCatalog] = []
    for row in gone:
        target = next((i for i in unrowed.values() if (i.size, i.etag) == (row.size, row.etag)), None)
        if target is None:
            unmatched.append(row)
            continue
        del unrowed[(target.folder, target.filename)]
        moves.append((row, target))
    hashes: dict[tuple[str, str], str | None] = {}
    orphans: list[ImageCatalog] = []
    for row in unmatched:
        target = None
        for path, item in list(unrowed.items()):
            if not row.sha256 or item.size != row.size:
                continue
            if path not in hashes:
                hashes[path] = await _hash_object(storage, item)
            if hashes[path] == row.sha256:
                target = item
                break
        if target is None:
            orphans.append(row)
            continue
        del unrowed[(target.folder, target.filename)]
        moves.append((row, target))
    return moves, orphans


async def run_catalog(
    *,
    command: str,
    storage: ManagedStorage,
    config: ApplicationConfig,
    tenant: str,
    session_factory: async_sessionmaker[AsyncSession] | None,
    analyzer: VisionAnalyzerOpenAI | None,
    dry_run: bool = False,
    limit: int | None = None,
    folder: str | None = None,
    report: bool = True,
) -> CatalogRun:
    """Run ``plan`` or ``sync`` for one tenant and print the summary as one JSON line on stdout.

    ``report=False`` (the web sync) prints nothing on stdout or stderr; problems are logged instead.

    ``plan`` and ``dry_run`` write nothing and call no OpenAI endpoint (AC11). A sync run
    without a database, or while another run holds the tenant's lock, stops before listing.
    """
    model = config.openai.vision_model
    tally = _Tally(command="sync" if command == "sync" else "plan", model=model)
    writes = command == "sync" and not dry_run
    if writes and (session_factory is None or analyzer is None):
        _notify(
            "catalog: no database configured (DATABASE_URL) or no OpenAI key; only plan and --dry-run run without them",
            report,
        )
        return CatalogRun(1, [], tally.summary())
    async with tenant_lock(session_factory, tenant) as acquired:
        if not acquired:
            _notify("catalog: a catalog run is already active for this tenant", report)
            return CatalogRun(1, [], tally.summary(), lock_held=True)
        run = await _run_locked(
            command=command,
            storage=storage,
            config=config,
            tenant=tenant,
            store=ImageCatalogStore(session_factory) if session_factory is not None else None,
            analyzer=analyzer if writes else None,
            tally=tally,
            dry_run=dry_run,
            limit=limit,
            folder=folder,
            report=report,
        )
        if writes and session_factory is not None:
            # PUB-133: an image published before it was catalogued gains its history now. The lock
            # holds one connection and this uses the other.
            await _backfill_history(ImageCatalogStore(session_factory), tenant, dry_run=False)
    if report:
        sys.stdout.write(json.dumps(run.summary) + "\n")
    return run


async def _backfill_history(store: ImageCatalogStore, tenant: str, *, dry_run: bool) -> dict[str, Any] | None:
    """Run the publish-history backfill; a database failure is logged (class only) and returns None."""
    try:
        counts = await store.backfill_history(tenant, dry_run=dry_run)
    except Exception as exc:
        log_json(logger, logging.ERROR, "catalog_history_backfill_failed", error=describe_error(exc))
        return None
    log_json(logger, logging.INFO, "catalog_history_backfill", dry_run=dry_run, **counts)
    return {"status": "ok", "dry_run": dry_run, **counts}


async def _run_locked(
    *,
    command: str,
    storage: ManagedStorage,
    config: ApplicationConfig,
    tenant: str,
    store: ImageCatalogStore | None,
    analyzer: VisionAnalyzerOpenAI | None,
    tally: _Tally,
    dry_run: bool,
    limit: int | None,
    folder: str | None,
    report: bool = True,
) -> CatalogRun:
    model = tally.model
    folders = catalog_folders(config.storage_paths)
    try:
        # B1: reconciliation always sees root, keep and archive; --folder only narrows the analysis.
        listed = await _list_images(storage, list(dict.fromkeys(folders.values())))
        rows = await store.list_rows(tenant) if store is not None else []
    except Exception as exc:
        log_json(logger, logging.ERROR, "catalog_listing_failed", error=describe_error(exc))
        return CatalogRun(1, [], tally.summary())

    listed_by_path = {(i.folder, i.filename): i for i in listed}
    by_path: dict[tuple[str, str], ImageCatalog] = {(r.folder, r.filename): r for r in rows}
    moves, orphans = await _reconcile(storage, rows, listed_by_path, set(folders.values()))
    for row, target in moves:
        # The row now describes the listed object (in memory only; sync writes the move below).
        del by_path[(row.folder, row.filename)]
        by_path[(target.folder, target.filename)] = row
        row.size, row.etag = target.size, target.etag

    if folder is not None:
        listed_by_path = {p: i for p, i in listed_by_path.items() if i.folder == folders[folder]}
    candidates = [(listed_by_path[p], by_path.get(p)) for p in sorted(listed_by_path)]
    reasons = [(item, row, _plan_reason(row, item, model)) for item, row in candidates]
    planned = [(item, row) for item, row, reason in reasons if reason is not None][:limit]
    tally.reasons.update(_plan_reason(row, item, model) or "" for item, row in planned)
    selected = [(item.folder, item.filename) for item, _row in planned]
    tally.selected = len(selected)

    if store is None or analyzer is None:
        tally.moved, tally.removed = len(moves), len(orphans)
        if command == "sync":
            await _hash_only(storage, planned, tally)
        return CatalogRun(0, selected, tally.summary())

    sync = _SyncRun(
        storage=storage, config=config, tenant=tenant, store=store, analyzer=analyzer, tally=tally, model=model
    )
    for row, target in moves:
        if await sync.write(
            functools.partial(
                store.move,
                tenant,
                row.folder,
                row.filename,
                to_folder=target.folder,
                to_filename=target.filename,
                size=target.size,
                etag=target.etag,
            ),
            folder=target.folder,
            filename=target.filename,
        ):
            tally.moved += 1
    exit_code = 0
    for item, current in planned:
        if sync.db_streak >= STOP_AFTER or sync.fatal_streak >= STOP_AFTER:
            break
        await sync.image(item, current)
    if sync.db_streak >= STOP_AFTER:
        _notify(f"catalog: stopped after {STOP_AFTER} database write failures in a row", report)
        exit_code = 1
    elif sync.fatal_streak >= STOP_AFTER:
        _notify(f"catalog: stopped after {STOP_AFTER} fatal OpenAI errors in a row", report)
        exit_code = 1
    else:
        for row in orphans:
            if await sync.write(
                functools.partial(store.delete, tenant, row.folder, row.filename),
                folder=row.folder,
                filename=row.filename,
            ):
                tally.removed += 1
    return CatalogRun(exit_code, selected, tally.summary())


async def _hash_only(
    storage: ManagedStorage, planned: list[tuple[_Listed, ImageCatalog | None]], tally: _Tally
) -> None:
    """``--dry-run``: download, hash and decode each planned image; nothing is written."""
    for item, _row in planned:
        try:
            data = await storage.download_image(item.folder, item.filename)
        except Exception as exc:
            _SyncRun._log_failure(item, "storage", exc)
            tally.categories["storage"] += 1
            continue
        await asyncio.to_thread(_sha256, data)
        try:
            await asyncio.to_thread(image_features, data)
        except Exception as exc:
            _SyncRun._log_failure(item, "decode", exc)
            tally.categories["decode"] += 1
            continue
        tally.hashed += 1


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments: ``plan`` or ``--mode sync``, plus ``--host``, ``--folder``, ``--limit``, ``--dry-run``."""
    parser = argparse.ArgumentParser(description="Catalog a tenant's images (PUB-131).")
    parser.add_argument(
        "command",
        nargs="?",
        choices=["plan", "backfill-history"],
        help="plan: read-only, print what a run would do; backfill-history: stamp publish history (PUB-133)",
    )
    parser.add_argument("--mode", choices=["sync"], help="sync: analyse the planned images one at a time")
    parser.add_argument("--host", required=True, help="The tenant's host, as the web app sees it")
    parser.add_argument("--folder", choices=FOLDER_CHOICES, help="Only this folder (default: all three)")
    parser.add_argument("--limit", type=_positive_int, help="At most N planned images")
    parser.add_argument("--dry-run", action="store_true", help="Read and hash only; no writes, no OpenAI calls")
    args = parser.parse_args(argv)
    if (args.command is None) == (args.mode is None):
        parser.error("give exactly one of: plan, --mode sync")
    return args


async def _main(args: argparse.Namespace) -> int:
    settings = load_runtime_settings()
    source = get_config_source()
    runtime = await source.get_config(args.host)
    if args.command == "backfill-history":
        return await _main_backfill(args, settings, runtime.tenant)
    # Security #4: only a writing sync run fetches the OpenAI key; plan and --dry-run never need it.
    writes = args.mode == "sync" and not args.dry_run
    if writes:
        openai_cfg = await resolve_openai_config(source, runtime)
    else:
        openai_cfg = runtime.config.openai.model_copy(deep=True)
    config = runtime.config.model_copy(update={"openai": openai_cfg})
    if config.managed is None:
        _err("catalog: the tenant has no managed (R2) storage")
        return 1
    # The advisory lock holds one connection and the store uses one more (pool 1 + overflow 1).
    session_factory = init_db(settings, pool_size=1, max_overflow=1)
    storage = ManagedStorage(config.managed, settings=settings)
    analyzer = VisionAnalyzerOpenAI(openai_cfg) if writes and openai_cfg.api_key else None
    try:
        run = await run_catalog(
            command=args.command or args.mode,
            storage=storage,
            config=config,
            tenant=runtime.tenant,
            session_factory=session_factory,
            analyzer=analyzer,
            dry_run=args.dry_run,
            limit=args.limit,
            folder=args.folder,
        )
        return run.exit_code
    finally:
        await storage.aclose()
        if analyzer is not None:
            with contextlib.suppress(Exception):
                await analyzer.client.close()
        bind = session_factory.kw.get("bind") if session_factory is not None else None
        if bind is not None:
            await bind.dispose()


async def _main_backfill(args: argparse.Namespace, settings: Any, tenant: str) -> int:
    """``backfill-history``: needs a database only (no storage, no OpenAI key)."""
    session_factory = init_db(settings, pool_size=1, max_overflow=1)
    if session_factory is None:
        _err("catalog: no database configured (DATABASE_URL)")
        return 1
    try:
        summary = await _backfill_history(ImageCatalogStore(session_factory), tenant, dry_run=args.dry_run)
        if summary is None:
            _err("catalog: the history backfill failed")
            return 1
        sys.stdout.write(json.dumps(summary) + "\n")
        return 0
    finally:
        bind = session_factory.kw.get("bind")
        if bind is not None:
            await bind.dispose()


def main(argv: list[str] | None = None) -> int:
    """Entry point for ``python -m publisher_v2.tools.catalog``; returns the exit code.

    Any error (config, database, lock, storage) ends the run with exit code 1 and one stderr line
    naming only its class, HTTP status and API code: no message, no traceback (AC9).
    """
    args = parse_args(argv)
    if not logging.getLogger().handlers:
        setup_logging(logging.INFO)
    try:
        return asyncio.run(_main(args))
    except Exception as exc:
        _err(f"catalog: {describe_error(exc)}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
