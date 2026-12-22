"""PUB-100: every caption draft the model writes is kept, with what the operator did with it.

Drafts are written by web Analyze (``analyze`` / ``regenerate``) and by ``WorkflowOrchestrator.execute``
(``workflow``); publish, remove and delete fill in the outcome. ``CaptionDraftStore.outcome_summary``
reports the unedited-publish rate.

Mock boundary (as in ``test_caption_edited_flag.py``): the OpenAI client (``FakeOpenAI``), storage
(``SidecarStorage``), scripted publishers, the Dropbox SDK client, and an in-memory SQLite database.
Everything in between, including ``CaptionDraftStore``, is the real code.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import pytest
from caption_pipeline_fakes import (
    FakeOpenAI,
    ScriptedPublisher,
    SidecarStorage,
    fake_image_bytes,
    install_fake_openai,
    make_app_config,
    openai_config,
    real_ai_service,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from publisher_v2.config.runtime_settings import RuntimeSettings
from publisher_v2.core.workflow import WorkflowOrchestrator
from publisher_v2.db.caption_draft_store import CaptionDraftStore
from publisher_v2.db.models import Base, CaptionDraft
from publisher_v2.services.sidecar_parser import parse_sidecar_text
from publisher_v2.utils.captions import build_caption_sidecar

GENERATED = {
    "telegram": "Cold floorboards and warm hands, the harness finally sat right.",
    "email": "One frayed end, left alone on purpose.",
}
EDITED_EMAIL = "The operator rewrote this one."
FAST_SETTINGS = RuntimeSettings(ai_rate_per_minute=6000)


# --- database -------------------------------------------------------------------


@asynccontextmanager
async def _database() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(bind=engine, expire_on_commit=False, class_=AsyncSession)
    finally:
        await engine.dispose()


async def _drafts(factory: async_sessionmaker[AsyncSession], **where: Any) -> list[CaptionDraft]:
    """Every draft row matching ``where`` (column=value), oldest first."""
    stmt = select(CaptionDraft).order_by(CaptionDraft.id)
    for column, value in where.items():
        stmt = stmt.where(getattr(CaptionDraft, column) == value)
    async with factory() as session:
        return list((await session.execute(stmt)).scalars().all())


def _app_log_text(caplog: pytest.LogCaptureFixture) -> str:
    """Everything ``publisher_v2`` logged, tracebacks included.

    Third-party DEBUG output (aiosqlite echoes SQL parameters) is not the application's logging.
    """
    handler = caplog.handler
    return "\n".join(handler.format(r) for r in caplog.records if r.name.startswith("publisher_v2"))


def _broken_factory() -> Any:
    """A session factory whose every session fails: the database is down."""

    def _open(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("database unavailable")

    return _open


# --- workflow rig ---------------------------------------------------------------


def _orchestrator(
    storage: SidecarStorage,
    draft_store: CaptionDraftStore | None,
    publishers: list[ScriptedPublisher] | None = None,
    content: dict[str, Any] | None = None,
) -> WorkflowOrchestrator:
    extra: dict[str, Any] = {"content": content} if content else {}
    config = make_app_config(
        openai=openai_config(),
        platforms={"telegram_enabled": True, "email_enabled": True},
        captionfile={"extended_metadata_enabled": True},
        features={"delete_enabled": True},
        **extra,
    )
    return WorkflowOrchestrator(
        config,
        storage,
        real_ai_service(),
        publishers or [ScriptedPublisher("telegram", [True]), ScriptedPublisher("email", [True])],
        tenant="t1",
        caption_draft_store=draft_store,
        settings=FAST_SETTINGS,
    )


def _generated_sidecar() -> str:
    return build_caption_sidecar(
        "sd prompt, fine art",
        {"caption_generated": dict(GENERATED), "caption_angles": {"telegram": "craft", "email": "moment"}},
    )


# --- web rig --------------------------------------------------------------------


def _web_service(monkeypatch: pytest.MonkeyPatch, session_factory: Any, storage: SidecarStorage) -> Any:
    """A real standalone ``WebImageService`` (telegram only) on ``storage`` and ``session_factory``.

    The service builds its own stores from ``get_session_factory()``, so the database it sees is the
    one handed in here. The Dropbox SDK is patched only so construction does not reach Dropbox; the
    storage the service then uses is ``storage``.
    """
    env = {
        "STORAGE_PATHS": '{"root": "/Photos", "archive": "archive"}',
        "PUBLISHERS": json.dumps([{"type": "telegram", "channel_id": "@chan"}]),
        "TELEGRAM_BOT_TOKEN": "tg",
        "OPENAI_SETTINGS": json.dumps({"vision_max_dimension": 0, "vision_fallback_enabled": False}),
        "DROPBOX_APP_KEY": "test_key",
        "DROPBOX_APP_SECRET": "test_secret",  # pragma: allowlist secret
        "DROPBOX_REFRESH_TOKEN": "test_refresh",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.delenv("ORCHESTRATOR_BASE_URL", raising=False)
    monkeypatch.setattr("publisher_v2.web.service.get_session_factory", lambda: session_factory)

    from publisher_v2.web.service import WebImageService

    with patch("publisher_v2.services.storage.dropbox.Dropbox"):
        service = WebImageService(settings=FAST_SETTINGS)
    service.storage = storage
    if service.orchestrator is not None:
        service.orchestrator.storage = storage
    return service


# --- AC2 / AC3: web Analyze -----------------------------------------------------


async def test_analyze_stores_drafts_and_supersedes_open_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC2/AC3: Analyze stores ``analyze`` drafts; a regenerate stores ``regenerate`` and supersedes them."""
    install_fake_openai(monkeypatch, FakeOpenAI(["telegram"]))
    async with _database() as factory:
        # An open draft of a different image must not be touched by this image's regenerate.
        await CaptionDraftStore(factory, settings=FAST_SETTINGS).save_drafts(
            "default", "other.jpg", {"telegram": "Another image's draft."}, source="analyze"
        )
        service = _web_service(monkeypatch, factory, SidecarStorage(["img.jpg", "other.jpg"]))

        first = await service.analyze_and_caption("img.jpg")
        assert first.cached is False
        assert first.platform_captions and first.platform_captions.get("telegram"), first

        rows = await _drafts(factory, image_filename="img.jpg")
        assert len(rows) == 1, [(r.platform, r.source, r.outcome) for r in rows]
        assert rows[0].tenant == "default"
        assert rows[0].platform == "telegram"
        assert rows[0].source == "analyze"
        assert rows[0].draft_text == first.platform_captions["telegram"]
        assert rows[0].outcome is None
        assert rows[0].outcome_at is None

        second = await service.analyze_and_caption("img.jpg", force_refresh=True)
        assert second.cached is False
        assert second.platform_captions and second.platform_captions.get("telegram"), second

        old, new = await _drafts(factory, image_filename="img.jpg")
        assert old.outcome == "superseded"
        assert old.outcome_at is not None
        assert old.published_text is None
        assert new.source == "regenerate"
        assert new.draft_text == second.platform_captions["telegram"]
        assert new.outcome is None

        (other,) = await _drafts(factory, image_filename="other.jpg")
        assert other.outcome is None, "another image's open draft was closed"


async def test_analyze_cache_hit_stores_no_draft(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC2: an Analyze served from the sidecar cache stores nothing."""
    fake = install_fake_openai(monkeypatch, FakeOpenAI(["telegram"]))
    storage = SidecarStorage(["img.jpg"])
    storage.sidecars["img.jpg"] = _generated_sidecar()
    async with _database() as factory:
        service = _web_service(monkeypatch, factory, storage)

        result = await service.analyze_and_caption("img.jpg")

        assert result.cached is True, result
        assert fake.calls == [], "a cache hit must not call the model"
        assert await _drafts(factory) == []


# --- AC4: workflow generation ---------------------------------------------------


async def test_workflow_generation_stores_drafts_not_in_preview(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC4: ``execute`` stores ``workflow`` drafts with the image sha256; preview and dry publish store none."""
    install_fake_openai(monkeypatch, FakeOpenAI(["telegram", "email"]))
    storage = SidecarStorage(["a.jpg"])
    async with _database() as factory:
        orchestrator = _orchestrator(storage, CaptionDraftStore(factory, settings=FAST_SETTINGS))

        preview = await orchestrator.execute(select_filename="a.jpg", preview_mode=True)
        assert preview.success, preview.error
        assert await _drafts(factory) == [], "preview mode stored drafts"

        dry = await orchestrator.execute(select_filename="a.jpg", dry_publish=True)
        assert dry.success, dry.error
        assert await _drafts(factory) == [], "dry publish stored drafts"

        result = await orchestrator.execute(select_filename="a.jpg")
        assert result.success, result.error

        rows = await _drafts(factory)
        assert sorted(r.platform for r in rows) == ["email", "telegram"]
        _, meta = parse_sidecar_text(storage.sidecars["a.jpg"])
        assert meta is not None
        generated = meta["caption_generated"]
        expected_sha = hashlib.sha256(fake_image_bytes("a.jpg")).hexdigest()
        for row in rows:
            assert row.tenant == "t1"
            assert row.image_filename == "a.jpg"
            assert row.source == "workflow"
            assert row.image_sha256 == expected_sha
            assert row.draft_text == generated[row.platform]


# --- AC5: publish outcomes ------------------------------------------------------


async def test_publish_closes_drafts_as_unedited_or_edited(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC5: the newest open draft per published platform is closed unedited/edited with the published text."""
    install_fake_openai(monkeypatch, FakeOpenAI(["telegram", "email"]))
    storage = SidecarStorage(["a.jpg"])
    storage.sidecars["a.jpg"] = _generated_sidecar()
    async with _database() as factory:
        store = CaptionDraftStore(factory, settings=FAST_SETTINGS)
        await store.save_drafts("t1", "a.jpg", {"telegram": "An earlier telegram draft."}, source="analyze")
        await store.save_drafts("t1", "a.jpg", dict(GENERATED), source="regenerate")
        orchestrator = _orchestrator(storage, store)

        result = await orchestrator.execute(
            select_filename="a.jpg",
            caption_overrides={"telegram": f"  {GENERATED['telegram']}\n", "email": EDITED_EMAIL},
        )
        assert result.success, result.error

        earlier, telegram = await _drafts(factory, platform="telegram")
        assert earlier.outcome == "superseded", "only the newest open draft is closed by a publish"
        assert telegram.outcome == "published_unedited"
        assert telegram.published_text is not None
        assert telegram.published_text.strip() == GENERATED["telegram"]
        assert telegram.outcome_at is not None

        (email,) = await _drafts(factory, platform="email")
        assert email.outcome == "published_edited"
        assert email.published_text == EDITED_EMAIL
        assert email.outcome_at is not None


async def test_unedited_email_with_formatting_closes_unedited(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC5: the edit check compares the submitted text, not the formatted text the email path sends."""
    install_fake_openai(monkeypatch, FakeOpenAI(["telegram", "email"]))
    styled = "One frayed end \u2014 left \u201calone\u201d on purpose. #rope"
    storage = SidecarStorage(["a.jpg"])
    storage.sidecars["a.jpg"] = _generated_sidecar()
    async with _database() as factory:
        store = CaptionDraftStore(factory, settings=FAST_SETTINGS)
        await store.save_drafts("t1", "a.jpg", {"telegram": GENERATED["telegram"], "email": styled}, source="analyze")

        result = await _orchestrator(storage, store).execute(
            select_filename="a.jpg", caption_overrides={"telegram": GENERATED["telegram"], "email": styled}
        )
        assert result.success, result.error

        (email,) = await _drafts(factory, platform="email")
        assert email.outcome == "published_unedited", email.outcome
        assert email.published_text is not None and email.published_text != email.draft_text


async def test_ai_caption_publish_closes_unedited(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC4/AC5: an AI-caption publish stores workflow drafts and closes them as published_unedited."""
    install_fake_openai(monkeypatch, FakeOpenAI(["telegram", "email"]))
    async with _database() as factory:
        store = CaptionDraftStore(factory, settings=FAST_SETTINGS)

        result = await _orchestrator(SidecarStorage(["a.jpg"]), store).execute(select_filename="a.jpg")
        assert result.success, result.error

        drafts = await _drafts(factory)
        assert {d.platform for d in drafts} == {"telegram", "email"}
        assert {(d.source, d.outcome) for d in drafts} == {("workflow", "published_unedited")}


async def test_debug_mode_stores_no_drafts(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC4: debug mode, like preview and dry publish, stores and closes no drafts."""
    install_fake_openai(monkeypatch, FakeOpenAI(["telegram", "email"]))
    async with _database() as factory:
        store = CaptionDraftStore(factory, settings=FAST_SETTINGS)

        result = await _orchestrator(SidecarStorage(["a.jpg"]), store, content={"debug": True}).execute(
            select_filename="a.jpg"
        )
        assert result.success, result.error

        assert await _drafts(factory) == []


async def test_failed_platform_keeps_draft_open(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC5: a platform that failed keeps its draft open; a platform with no open draft writes nothing."""
    install_fake_openai(monkeypatch, FakeOpenAI(["telegram", "email"]))
    storage = SidecarStorage(["a.jpg"])
    storage.sidecars["a.jpg"] = _generated_sidecar()
    async with _database() as factory:
        store = CaptionDraftStore(factory, settings=FAST_SETTINGS)
        await store.save_drafts("t1", "a.jpg", dict(GENERATED), source="analyze")
        # Another tenant's open email draft for the same filename must not be closed by t1's publish.
        await store.save_drafts("t2", "a.jpg", {"email": GENERATED["email"]}, source="analyze")
        orchestrator = _orchestrator(
            storage,
            store,
            publishers=[ScriptedPublisher("telegram", [False]), ScriptedPublisher("email", [True])],
        )

        result = await orchestrator.execute(select_filename="a.jpg", caption_overrides=dict(GENERATED))
        assert result.partial is True, result

        (telegram,) = await _drafts(factory, tenant="t1", platform="telegram")
        assert telegram.outcome is None, "a platform that failed to publish must keep its draft open"
        assert telegram.published_text is None
        (email,) = await _drafts(factory, tenant="t1", platform="email")
        assert email.outcome == "published_unedited"
        (other_tenant,) = await _drafts(factory, tenant="t2")
        assert other_tenant.outcome is None

        # A publish with no open draft for a platform writes nothing for it.
        await store.close_published("t1", "a.jpg", {"email": "Published again."})
        assert len(await _drafts(factory, tenant="t1", platform="email")) == 1


# --- AC6: remove / delete -------------------------------------------------------


async def test_remove_and_delete_close_open_drafts(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC6: remove marks the image's open drafts ``removed``, delete ``deleted``; keep and preview leave them open."""
    install_fake_openai(monkeypatch, FakeOpenAI(["telegram", "email"]))
    async with _database() as factory:
        store = CaptionDraftStore(factory, settings=FAST_SETTINGS)
        await store.save_drafts("t1", "a.jpg", {"telegram": "Earlier a.jpg draft."}, source="analyze")
        await store.save_drafts("t1", "a.jpg", dict(GENERATED), source="regenerate")
        await store.save_drafts("t1", "b.jpg", dict(GENERATED), source="analyze")
        await store.save_drafts("t1", "k.jpg", dict(GENERATED), source="analyze")
        orchestrator = _orchestrator(SidecarStorage(["a.jpg", "b.jpg", "k.jpg"]), store)

        await orchestrator.remove_image("a.jpg", preview_mode=True)
        await orchestrator.delete_image("b.jpg", dry_run=True)
        await orchestrator.keep_image("k.jpg")
        assert all(r.outcome is None for r in await _drafts(factory, image_filename="b.jpg"))
        assert all(r.outcome is None for r in await _drafts(factory, image_filename="k.jpg")), "keep closed drafts"
        assert [r.outcome for r in await _drafts(factory, image_filename="a.jpg")] == ["superseded", None, None]

        await orchestrator.remove_image("a.jpg")
        a_rows = await _drafts(factory, image_filename="a.jpg")
        assert [r.outcome for r in a_rows] == ["superseded", "removed", "removed"]
        assert all(r.outcome_at is not None for r in a_rows)
        assert all(r.outcome is None for r in await _drafts(factory, image_filename="b.jpg"))

        await orchestrator.delete_image("b.jpg")
        b_rows = await _drafts(factory, image_filename="b.jpg")
        assert [r.outcome for r in b_rows] == ["deleted", "deleted"]
        assert all(r.outcome_at is not None for r in b_rows)


# --- AC7: outcome summary -------------------------------------------------------


async def test_outcome_summary_reports_unedited_rate() -> None:
    """AC7: counts per outcome and ``unedited_rate`` = unedited / (unedited + edited), None with no publishes."""
    async with _database() as factory:
        store = CaptionDraftStore(factory, settings=FAST_SETTINGS)
        since = datetime.now(UTC) - timedelta(days=1)

        empty = await store.outcome_summary("t1", since)
        assert empty["unedited_rate"] is None

        await store.save_drafts("t1", "u1.jpg", {"telegram": "Draft u1."}, source="analyze")
        await store.save_drafts("t1", "u2.jpg", {"telegram": "Draft u2."}, source="workflow")
        await store.save_drafts("t1", "e1.jpg", {"telegram": "Draft e1."}, source="analyze")
        await store.save_drafts("t1", "s1.jpg", {"telegram": "Draft s1 first."}, source="analyze")
        await store.save_drafts("t1", "s1.jpg", {"telegram": "Draft s1 second."}, source="regenerate")
        await store.save_drafts("t1", "r1.jpg", {"telegram": "Draft r1."}, source="analyze")
        await store.save_drafts("t1", "d1.jpg", {"telegram": "Draft d1."}, source="analyze")
        await store.save_drafts("t2", "x.jpg", {"telegram": "Other tenant."}, source="analyze")

        await store.close_image("t1", "r1.jpg", "removed")
        await store.close_image("t1", "d1.jpg", "deleted")
        no_rate_yet = await store.outcome_summary("t1", since)
        assert no_rate_yet["unedited_rate"] is None, "removed/deleted drafts are not publishes"

        await store.close_published("t1", "u1.jpg", {"telegram": "Draft u1."})
        await store.close_published("t1", "u2.jpg", {"telegram": "  Draft u2.\n"})
        await store.close_published("t1", "e1.jpg", {"telegram": "Rewritten by the operator."})
        await store.close_published("t2", "x.jpg", {"telegram": "Other tenant."})

        summary = await store.outcome_summary("t1", since)
        assert summary["published_unedited"] == 2
        assert summary["published_edited"] == 1
        assert summary["superseded"] == 1
        assert summary["removed"] == 1
        assert summary["deleted"] == 1
        assert summary["unedited_rate"] == pytest.approx(2 / 3)


# --- AC8: retention -------------------------------------------------------------


async def test_old_drafts_are_pruned() -> None:
    """AC8: saving drafts prunes rows older than ``caption_history_retention_days``."""
    async with _database() as factory:
        now = datetime.now(UTC)
        async with factory() as session:
            session.add_all(
                [
                    CaptionDraft(
                        tenant="t1",
                        image_filename="old.jpg",
                        platform="telegram",
                        draft_text="An old draft.",
                        source="analyze",
                        created_at=now - timedelta(days=45),
                        outcome="superseded",
                        outcome_at=now - timedelta(days=44),
                    ),
                    CaptionDraft(
                        tenant="t1",
                        image_filename="recent.jpg",
                        platform="telegram",
                        draft_text="A recent draft.",
                        source="analyze",
                        created_at=now - timedelta(days=10),
                    ),
                ]
            )
            await session.commit()
        store = CaptionDraftStore(factory, settings=RuntimeSettings(caption_history_retention_days=30))

        await store.save_drafts("t1", "new.jpg", {"telegram": "A new draft."}, source="analyze")

        remaining = sorted(r.image_filename for r in await _drafts(factory))
        assert remaining == ["new.jpg", "recent.jpg"]


# --- AC9: no caption text in logs; failures never fail the action ----------------


async def test_draft_store_failure_never_fails_the_action(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """AC9: no caption text is logged; a failing draft store is logged and never fails an action."""
    caplog.set_level(logging.DEBUG, logger="publisher_v2")
    install_fake_openai(monkeypatch, FakeOpenAI(["telegram", "email"]))

    # With a working store: drafts are saved and closed, and no caption text reaches the logs.
    async with _database() as factory:
        storage = SidecarStorage(["a.jpg"])
        ok = await _orchestrator(storage, CaptionDraftStore(factory, settings=FAST_SETTINGS)).execute(
            select_filename="a.jpg"
        )
        assert ok.success, ok.error
        saved = await _drafts(factory)
        assert saved, "the working store saved no drafts"
        for row in saved:
            assert row.draft_text not in _app_log_text(caplog), "a draft's text was logged"
            if row.published_text:
                assert row.published_text not in _app_log_text(caplog), "a published text was logged"

    # With a store whose database is down: every action still succeeds.
    caplog.clear()
    broken = CaptionDraftStore(_broken_factory(), settings=FAST_SETTINGS)
    # Fresh filenames: phase one already recorded a.jpg as posted.
    storage = SidecarStorage(["g.jpg", "b.jpg", "c.jpg"])
    orchestrator = _orchestrator(storage, broken)

    generated = await orchestrator.execute(select_filename="g.jpg")
    assert generated.success, generated.error
    overridden = await orchestrator.execute(
        select_filename="b.jpg", caption_overrides={"telegram": "T.", "email": "E."}
    )
    assert overridden.success, overridden.error
    await orchestrator.remove_image("b.jpg")
    await orchestrator.delete_image("c.jpg")

    service = _web_service(monkeypatch, _broken_factory(), SidecarStorage(["img.jpg"]))
    analyzed = await service.analyze_and_caption("img.jpg", force_refresh=True)
    assert analyzed.platform_captions and analyzed.platform_captions.get("telegram"), analyzed

    assert "draft" in _app_log_text(caplog).lower(), "a draft-store failure must be logged"
    _, meta = parse_sidecar_text(storage.sidecars["g.jpg"])
    assert meta is not None
    leaked = [text for text in [*meta["caption_generated"].values(), "T.", "E."] if len(text) > 2]
    for text in [*leaked, analyzed.platform_captions["telegram"]]:
        assert text not in _app_log_text(caplog), "caption text was logged on the failure path"
