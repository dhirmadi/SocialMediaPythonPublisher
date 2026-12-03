"""Repository for caption drafts and their outcomes (PUB-100).

Every caption the model writes is kept, one row per platform, until the operator
acts on it: a publish closes it ``published_unedited`` / ``published_edited``, a
regenerate ``superseded``, remove ``removed`` and delete ``deleted``.

The write methods never raise: drafts are bookkeeping, so a failing database is
logged (without caption text or exception messages, which may echo SQL parameters)
and the caller's action carries on.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from publisher_v2.config.runtime_settings import RuntimeSettings, load_runtime_settings
from publisher_v2.db.models import CaptionDraft
from publisher_v2.utils.captions import normalize_voice_text
from publisher_v2.utils.logging import log_json

logger = logging.getLogger("publisher_v2.db.caption_draft_store")

OUTCOMES = ("published_unedited", "published_edited", "superseded", "removed", "deleted")

# PUB-101: rows read per learned-examples fetch, as a multiple of ``limit``, so hashtag-only
# texts and duplicates dropped after normalisation still leave ``limit`` entries.
_LEARNED_FETCH_FACTOR = 5


class CaptionDraftStore:
    """Async repository for per-tenant caption drafts."""

    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], settings: RuntimeSettings | None = None
    ) -> None:
        """Bind the store to a session factory and the settings holding retention policy.

        Args:
            session_factory: Async session factory for the tenant database.
            settings: Runtime settings; loaded once here when omitted (#143).
        """
        self._session_factory = session_factory
        self._settings = settings if settings is not None else load_runtime_settings()

    async def save_drafts(
        self,
        tenant: str,
        image_filename: str,
        drafts: Mapping[str, str],
        *,
        source: str,
        image_sha256: str | None = None,
        model_version: str | None = None,
        angles: Mapping[str, str] | None = None,
    ) -> None:
        """Store one draft per platform, superseding that platform's open drafts, then prune.

        ``source`` is ``analyze``, ``regenerate`` or ``workflow``. Never raises.
        """
        if not drafts:
            return
        now = datetime.now(UTC)
        try:
            async with self._session_factory() as session:
                await session.execute(
                    update(CaptionDraft)
                    .where(CaptionDraft.tenant == tenant)
                    .where(CaptionDraft.image_filename == image_filename)
                    .where(CaptionDraft.platform.in_(list(drafts)))
                    .where(CaptionDraft.outcome.is_(None))
                    .values(outcome="superseded", outcome_at=now)
                )
                session.add_all(
                    CaptionDraft(
                        tenant=tenant,
                        image_filename=image_filename,
                        image_sha256=image_sha256,
                        platform=platform,
                        draft_text=text,
                        model_version=model_version,
                        angle=(angles or {}).get(platform),
                        source=source,
                        created_at=now,
                    )
                    for platform, text in drafts.items()
                )
                await session.commit()
        except Exception as exc:
            self._log_failure("caption_draft_save_failed", tenant, exc)
            return
        try:
            await self._prune_expired(tenant)
        except Exception as exc:
            self._log_failure("caption_draft_prune_failed", tenant, exc)

    async def close_published(
        self,
        tenant: str,
        image_filename: str,
        published: Mapping[str, str],
        *,
        submitted: Mapping[str, str] | None = None,
    ) -> None:
        """Close the newest open draft of each published platform.

        ``published`` maps platform -> the text that went out. The outcome is
        ``published_unedited`` when the operator's text (``submitted[platform]``, else the
        published text) equals the draft after ``strip()``, otherwise ``published_edited``.
        A platform with no open draft writes nothing. Never raises.
        """
        if not published:
            return
        now = datetime.now(UTC)
        try:
            async with self._session_factory() as session:
                for platform, text in published.items():
                    draft = (
                        await session.execute(
                            select(CaptionDraft)
                            .where(CaptionDraft.tenant == tenant)
                            .where(CaptionDraft.image_filename == image_filename)
                            .where(CaptionDraft.platform == platform)
                            .where(CaptionDraft.outcome.is_(None))
                            .order_by(CaptionDraft.created_at.desc(), CaptionDraft.id.desc())
                            .limit(1)
                        )
                    ).scalar_one_or_none()
                    if draft is None:
                        continue
                    compared = (submitted or {}).get(platform, text)
                    unedited = compared.strip() == draft.draft_text.strip()
                    draft.outcome = "published_unedited" if unedited else "published_edited"
                    draft.published_text = text
                    draft.outcome_at = now
                await session.commit()
        except Exception as exc:
            self._log_failure("caption_draft_close_failed", tenant, exc)

    async def close_image(self, tenant: str, image_filename: str, outcome: str) -> None:
        """Mark every open draft of the image with ``outcome`` (``removed`` / ``deleted``). Never raises."""
        try:
            async with self._session_factory() as session:
                await session.execute(
                    update(CaptionDraft)
                    .where(CaptionDraft.tenant == tenant)
                    .where(CaptionDraft.image_filename == image_filename)
                    .where(CaptionDraft.outcome.is_(None))
                    .values(outcome=outcome, outcome_at=datetime.now(UTC))
                )
                await session.commit()
        except Exception as exc:
            self._log_failure("caption_draft_close_failed", tenant, exc)

    async def outcome_summary(self, tenant: str, since: datetime) -> dict[str, Any]:
        """Count the tenant's drafts created since ``since`` per outcome, plus ``unedited_rate``.

        ``unedited_rate`` is unedited / (unedited + edited), or None with no published drafts.
        """
        async with self._session_factory() as session:
            rows = await session.execute(
                select(CaptionDraft.outcome, func.count())
                .where(CaptionDraft.tenant == tenant)
                .where(CaptionDraft.created_at >= since)
                .where(CaptionDraft.outcome.is_not(None))
                .group_by(CaptionDraft.outcome)
            )
            counts: dict[str, int] = dict.fromkeys(OUTCOMES, 0)
            for outcome, count in rows:
                counts[outcome] = count
        published = counts["published_unedited"] + counts["published_edited"]
        summary: dict[str, Any] = dict(counts)
        summary["unedited_rate"] = counts["published_unedited"] / published if published else None
        return summary

    async def learned_voice_examples(self, tenant: str, platforms: list[str], limit: int = 10) -> list[str]:
        """Return the owner's rewritten captions on ``platforms``, newest first, as voice examples (PUB-101).

        Only ``published_edited`` drafts count: unedited ones are the model's own text. Hashtags
        are removed and whitespace collapsed; empty and duplicate texts are dropped. At most
        ``limit`` entries. Never raises: a database error is logged and returns ``[]``.
        """
        if limit <= 0 or not platforms:
            return []
        try:
            async with self._session_factory() as session:
                rows = await session.execute(
                    select(CaptionDraft.published_text)
                    .where(CaptionDraft.tenant == tenant)
                    .where(CaptionDraft.outcome == "published_edited")
                    .where(CaptionDraft.platform.in_(list(platforms)))
                    .where(CaptionDraft.published_text.is_not(None))
                    .order_by(CaptionDraft.outcome_at.desc(), CaptionDraft.id.desc())
                    .limit(limit * _LEARNED_FETCH_FACTOR)
                )
                texts = [text for (text,) in rows]
        except Exception as exc:
            self._log_failure("caption_draft_learned_fetch_failed", tenant, exc)
            return []
        learned: list[str] = []
        for text in texts:
            cleaned = normalize_voice_text(text or "")
            if cleaned and cleaned not in learned:
                learned.append(cleaned)
                if len(learned) >= limit:
                    break
        return learned

    async def _prune_expired(self, tenant: str) -> None:
        """Delete the tenant's drafts older than the caption-history retention window (no minimum kept)."""
        days = self._settings.caption_history_retention_days
        if days <= 0:
            return
        cutoff = datetime.now(UTC) - timedelta(days=days)
        async with self._session_factory() as session:
            await session.execute(
                delete(CaptionDraft).where(CaptionDraft.tenant == tenant).where(CaptionDraft.created_at < cutoff)
            )
            await session.commit()

    @staticmethod
    def _log_failure(event: str, tenant: str, exc: Exception) -> None:
        # Content-free: the exception message may echo SQL parameters, i.e. caption text.
        log_json(logger, logging.WARNING, event, tenant=tenant, error_type=type(exc).__name__)
