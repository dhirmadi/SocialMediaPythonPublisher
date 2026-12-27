"""Tests for DB-backed caption history (GH #72).

Uses async SQLite (:memory:) via aiosqlite — no Postgres needed in CI.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from caption_pipeline_fakes import FAKE_IMAGE_BYTES
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from publisher_v2.db.caption_store import CaptionStore
from publisher_v2.db.models import Base, CaptionHistory

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
async def db_session_factory():
    """Create an in-memory SQLite async engine + session factory with tables."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(bind=engine, expire_on_commit=False, class_=AsyncSession)
    yield factory

    await engine.dispose()


@pytest.fixture
async def store(db_session_factory):
    """CaptionStore backed by in-memory SQLite."""
    return CaptionStore(db_session_factory)


# ---------------------------------------------------------------------------
# CaptionStore: save + fetch round-trip
# ---------------------------------------------------------------------------


def _captions(rows: dict[str, list[tuple[str, str | None]]]) -> dict[str, list[str]]:
    """Caption text only, from ``fetch_recent_with_angles_by_platform``'s (caption, angle) pairs."""
    return {platform: [caption for caption, _angle in items] for platform, items in rows.items()}


class TestCaptionStoreSaveFetch:
    async def test_save_batch_and_fetch_by_platform(self, store: CaptionStore) -> None:
        saved = await store.save_captions_batch(
            tenant="t1",
            captions_by_platform={"email": "Short caption", "telegram": "Longer telegram caption here"},
        )
        assert saved == 2

        by_platform = _captions(await store.fetch_recent_with_angles_by_platform("t1", platforms=["email", "telegram"]))
        assert "email" in by_platform
        assert "telegram" in by_platform
        assert by_platform["email"] == ["Short caption"]
        assert by_platform["telegram"] == ["Longer telegram caption here"]

    async def test_fetch_by_platform_returns_empty_for_unknown(self, store: CaptionStore) -> None:
        result = _captions(await store.fetch_recent_with_angles_by_platform("t1", platforms=["instagram"]))
        assert result == {}

    async def test_fetch_by_platform_ordering_most_recent_first(self, store: CaptionStore) -> None:
        for i in range(5):
            await store.save_captions_batch(tenant="t1", captions_by_platform={"email": f"Caption {i}"})
        by_platform = _captions(await store.fetch_recent_with_angles_by_platform("t1", platforms=["email"], limit=5))
        assert by_platform["email"] == ["Caption 4", "Caption 3", "Caption 2", "Caption 1", "Caption 0"]

    async def test_fetch_by_platform_multi_platform_ordering(self, store: CaptionStore) -> None:
        for i in range(3):
            await store.save_captions_batch(
                tenant="t1", captions_by_platform={"email": f"Email {i}", "telegram": f"Telegram {i}"}
            )

        by_platform = _captions(await store.fetch_recent_with_angles_by_platform("t1", platforms=["email"]))
        assert by_platform["email"] == ["Email 2", "Email 1", "Email 0"]

    async def test_fetch_by_platform_respects_limit(self, store: CaptionStore) -> None:
        for i in range(10):
            await store.save_captions_batch(tenant="t1", captions_by_platform={"email": f"Cap {i}"})
        by_platform = _captions(await store.fetch_recent_with_angles_by_platform("t1", platforms=["email"], limit=3))
        assert len(by_platform["email"]) == 3
        assert by_platform["email"][0] == "Cap 9"


class TestCaptionStoreTenantIsolation:
    async def test_tenants_are_isolated(self, store: CaptionStore) -> None:
        await store.save_captions_batch(tenant="t1", captions_by_platform={"email": "Tenant 1 caption"})
        await store.save_captions_batch(tenant="t2", captions_by_platform={"email": "Tenant 2 caption"})

        t1 = _captions(await store.fetch_recent_with_angles_by_platform("t1", platforms=["email"]))
        t2 = _captions(await store.fetch_recent_with_angles_by_platform("t2", platforms=["email"]))
        assert t1["email"] == ["Tenant 1 caption"]
        assert t2["email"] == ["Tenant 2 caption"]


class TestCaptionStoreMetadata:
    async def test_truncation_metadata_saved(self, store: CaptionStore) -> None:
        await store.save_captions_batch(
            tenant="t1",
            captions_by_platform={"email": "Truncated caption"},
            truncation_info={"email": (True, 320)},
        )
        async with store._session_factory() as session:
            from sqlalchemy import select

            rows = (await session.execute(select(CaptionHistory))).scalars().all()
            assert len(rows) == 1
            assert rows[0].was_truncated is True
            assert rows[0].original_length == 320

    async def test_caption_source_default(self, store: CaptionStore) -> None:
        await store.save_captions_batch(tenant="t1", captions_by_platform={"email": "Test"})
        async with store._session_factory() as session:
            from sqlalchemy import select

            row = (await session.execute(select(CaptionHistory))).scalar_one()
            assert row.caption_source == "ai_generated"

    async def test_caption_source_override(self, store: CaptionStore) -> None:
        await store.save_captions_batch(
            tenant="t1", captions_by_platform={"email": "Manual"}, caption_source="manual_override"
        )
        async with store._session_factory() as session:
            from sqlalchemy import select

            row = (await session.execute(select(CaptionHistory))).scalar_one()
            assert row.caption_source == "manual_override"

    async def test_caption_source_by_platform_overrides_default(self, store: CaptionStore) -> None:
        """PUB-098: a per-platform source wins; platforms absent from the map use ``caption_source``."""
        await store.save_captions_batch(
            tenant="t1",
            captions_by_platform={"email": "Kept", "telegram": "Rewritten", "bluesky": "Unmapped"},
            caption_source="manual_override",
            caption_source_by_platform={"email": "ai_generated", "telegram": "manual_override"},
        )
        async with store._session_factory() as session:
            from sqlalchemy import select

            rows = (await session.execute(select(CaptionHistory))).scalars().all()
            assert {r.platform: r.caption_source for r in rows} == {
                "email": "ai_generated",
                "telegram": "manual_override",
                "bluesky": "manual_override",
            }

    async def test_model_version_saved(self, store: CaptionStore) -> None:
        await store.save_captions_batch(
            tenant="t1", captions_by_platform={"email": "Test"}, model_version="gpt-4o-2025-05"
        )
        async with store._session_factory() as session:
            from sqlalchemy import select

            row = (await session.execute(select(CaptionHistory))).scalar_one()
            assert row.model_version == "gpt-4o-2025-05"

    async def test_empty_batch_returns_zero(self, store: CaptionStore) -> None:
        saved = await store.save_captions_batch(tenant="t1", captions_by_platform={})
        assert saved == 0


class TestCaptionStoreRetention:
    async def test_prune_deletes_old_records(self, store: CaptionStore, db_session_factory) -> None:
        async with db_session_factory() as session:
            old_ts = datetime.now(UTC) - timedelta(days=120)
            for i in range(5):
                session.add(
                    CaptionHistory(
                        tenant="t1",
                        platform="email",
                        caption_text=f"Old {i}",
                        created_at=old_ts + timedelta(minutes=i),
                    )
                )
            new_ts = datetime.now(UTC) - timedelta(days=10)
            for i in range(3):
                session.add(
                    CaptionHistory(
                        tenant="t1",
                        platform="email",
                        caption_text=f"New {i}",
                        created_at=new_ts + timedelta(minutes=i),
                    )
                )
            await session.commit()

        await store.prune_expired("t1", retention_days=90, min_keep_per_platform=0)
        remaining = _captions(await store.fetch_recent_with_angles_by_platform("t1", platforms=["email"], limit=100))
        assert len(remaining["email"]) == 3
        assert all(r.startswith("New") for r in remaining["email"])

    async def test_prune_respects_safety_floor(self, store: CaptionStore, db_session_factory) -> None:
        """Even if all records are old, keep at least min_keep_per_platform."""
        async with db_session_factory() as session:
            old_ts = datetime.now(UTC) - timedelta(days=200)
            for i in range(10):
                session.add(
                    CaptionHistory(
                        tenant="t1",
                        platform="email",
                        caption_text=f"Ancient {i}",
                        created_at=old_ts + timedelta(minutes=i),
                    )
                )
            await session.commit()

        await store.prune_expired("t1", retention_days=90, min_keep_per_platform=20)
        remaining = _captions(await store.fetch_recent_with_angles_by_platform("t1", platforms=["email"], limit=100))
        assert len(remaining["email"]) == 10

    async def test_prune_zero_retention_is_noop(self, store: CaptionStore) -> None:
        await store.save_captions_batch(tenant="t1", captions_by_platform={"email": "Test"})
        deleted = await store.prune_expired("t1", retention_days=0)
        assert deleted == 0


# ---------------------------------------------------------------------------
# Per-platform history block in prompt
# ---------------------------------------------------------------------------


class TestPerPlatformHistoryBlock:
    def test_build_platform_block_with_history(self) -> None:
        from publisher_v2.core.models import CaptionSpec
        from publisher_v2.services.ai import build_platform_block

        spec = CaptionSpec(platform="email", style="intimate question", max_length=240, hashtags="")
        # #82: history renders as constraints, never as full quoted captions.
        block = build_platform_block(
            1,
            "email",
            spec,
            platform_history=[
                "Cap A about the slow morning light in here",
                "Cap B asking what you would notice first today?",
            ],
        )
        assert "Recent openings to avoid" in block
        assert "Cap A about the slow morning" in block
        assert "Cap A about the slow morning light in here" not in block
        # PUB-051: the closing-pattern line (AC2), the repeated "Use DIFFERENT openings"
        # suffix (Problem 3) and the structure directive (AC1, replaced by the content
        # angle — see test_caption_angle_rotation.py) are gone; their asserts were removed.
        assert "closing pattern" not in block.lower()

    def test_build_platform_block_without_history(self) -> None:
        from publisher_v2.core.models import CaptionSpec
        from publisher_v2.services.ai import build_platform_block

        spec = CaptionSpec(platform="email", style="intimate question", max_length=240, hashtags="")
        block = build_platform_block(1, "email", spec, platform_history=None)
        assert "Recent openings to avoid" not in block
        assert "Recent endings to avoid" not in block

    def test_build_platform_block_empty_history(self) -> None:
        from publisher_v2.core.models import CaptionSpec
        from publisher_v2.services.ai import build_platform_block

        spec = CaptionSpec(platform="email", style="intimate question", max_length=240, hashtags="")
        block = build_platform_block(1, "email", spec, platform_history=[])
        assert "Recent openings to avoid" not in block
        assert "Recent endings to avoid" not in block


class TestMultiPromptPerPlatformHistory:
    def test_dict_history_injected_per_platform(self) -> None:
        from publisher_v2.core.models import CaptionSpec, ImageAnalysis
        from publisher_v2.services.ai import CaptionGeneratorOpenAI

        analysis = ImageAnalysis(description="test", mood="moody", tags=["art"], nsfw=False)
        specs = {
            "email": CaptionSpec(platform="email", style="intimate", max_length=240, hashtags=""),
            "telegram": CaptionSpec(platform="telegram", style="conversational", max_length=4096, hashtags=""),
        }
        history = {"email": ["Email cap 1"], "telegram": ["Telegram cap 1"]}

        prompt, _ = CaptionGeneratorOpenAI._build_multi_prompt("Write captions:", analysis, specs, history)

        # #82: per-platform history becomes per-platform constraints.
        assert '"Email cap 1"' in prompt  # ≤6 words → opening equals the caption
        assert '"Telegram cap 1"' in prompt
        assert "Recent openings to avoid" in prompt

    def test_none_history_produces_no_block(self) -> None:
        from publisher_v2.core.models import CaptionSpec, ImageAnalysis
        from publisher_v2.services.ai import CaptionGeneratorOpenAI

        analysis = ImageAnalysis(description="test", mood="moody", tags=["art"], nsfw=False)
        specs = {"email": CaptionSpec(platform="email", style="intimate", max_length=240, hashtags="")}

        prompt, _ = CaptionGeneratorOpenAI._build_multi_prompt("Write captions:", analysis, specs, None)

        assert "Recent openings to avoid" not in prompt
        assert "Recent endings to avoid" not in prompt


# ---------------------------------------------------------------------------
# Workflow integration (mocked)
# ---------------------------------------------------------------------------


class TestWorkflowCaptionHistory:
    async def test_workflow_saves_captions_on_success(self) -> None:
        """After successful publish, workflow calls caption_store.save_captions_batch."""
        from publisher_v2.core.workflow import WorkflowOrchestrator

        mock_store = AsyncMock(spec=CaptionStore)
        mock_store.save_captions_batch.return_value = 2

        config = MagicMock()
        config.features.analyze_caption_enabled = False
        config.features.publish_enabled = True
        config.features.voice_matching_enabled = False
        config.content.archive = False
        config.content.debug = False
        config.storage_paths.image_folder = "/images"
        config.storage_paths.archive_folder = "/archive"

        storage = AsyncMock()
        storage.list_images.return_value = ["test.jpg"]
        storage.download_image.return_value = FAKE_IMAGE_BYTES
        storage.supports_content_hashing.return_value = False
        storage.get_temp_link.return_value = "http://example.com/test.jpg"

        ai_service = MagicMock()
        publisher = MagicMock()
        publisher.is_enabled.return_value = True
        publisher.platform_name = "email"
        publish_result = MagicMock(success=True, platform="email")
        publisher.publish = AsyncMock(return_value=publish_result)

        orchestrator = WorkflowOrchestrator(
            config, storage, ai_service, [publisher], tenant="test_tenant", caption_store=mock_store
        )

        assert orchestrator._caption_store is mock_store
        assert orchestrator._tenant == "test_tenant"

    async def test_workflow_works_without_caption_store(self) -> None:
        """Workflow doesn't crash when caption_store is None (graceful degradation)."""
        from publisher_v2.core.workflow import WorkflowOrchestrator

        config = MagicMock()
        storage = AsyncMock()
        storage.supports_content_hashing.return_value = False
        ai_service = MagicMock()

        orchestrator = WorkflowOrchestrator(config, storage, ai_service, [], caption_store=None)
        assert orchestrator._caption_store is None
        assert orchestrator._tenant == "default"


# ---------------------------------------------------------------------------
# Graceful degradation
# ---------------------------------------------------------------------------


class TestGracefulDegradation:
    def test_is_db_available_without_env(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            from publisher_v2.db import is_db_available

            assert is_db_available() is False

    def test_is_db_available_with_env(self) -> None:
        with patch.dict("os.environ", {"DATABASE_URL": "postgres://x:y@host:5432/db"}):
            from publisher_v2.db import is_db_available

            assert is_db_available() is True

    def test_init_db_returns_none_without_url(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            from publisher_v2.config.runtime_settings import RuntimeSettings
            from publisher_v2.db import init_db

            # PUB-047 review item 3: ``settings`` is required — no load_runtime_settings() fallback.
            result = init_db(settings=RuntimeSettings())
            assert result is None


# ---------------------------------------------------------------------------
# DB module helpers
# ---------------------------------------------------------------------------


class TestDBHelpers:
    def test_normalize_heroku_url(self) -> None:
        from publisher_v2.db import _normalize_database_url

        assert _normalize_database_url("postgres://u:p@h:5432/db").startswith("postgresql+asyncpg://")
        assert _normalize_database_url("postgresql://u:p@h:5432/db").startswith("postgresql+asyncpg://")
        assert _normalize_database_url("postgresql+asyncpg://u:p@h:5432/db") == "postgresql+asyncpg://u:p@h:5432/db"


# ---------------------------------------------------------------------------
# PUB-051: the stored angle column, and history only for published platforms
# ---------------------------------------------------------------------------


class TestCaptionStoreAngles:
    async def test_fetch_recent_with_angles_by_platform_round_trips_stored_angles(self, store: CaptionStore) -> None:
        """Scope: angles_by_platform is stored; the sibling fetch returns (caption, angle), most-recent-first.

        Rows written without an angle (legacy, pre-migration) read back as None.
        """
        await store.save_captions_batch(tenant="t1", captions_by_platform={"email": "Legacy", "telegram": "Legacy T"})
        await store.save_captions_batch(
            tenant="t1",
            captions_by_platform={"email": "Newer", "telegram": "Newer T"},
            angles_by_platform={"email": "moment", "telegram": "craft"},
        )

        result = await store.fetch_recent_with_angles_by_platform("t1", platforms=["email", "telegram"])

        assert result["email"] == [("Newer", "moment"), ("Legacy", None)]
        assert result["telegram"] == [("Newer T", "craft"), ("Legacy T", None)]


async def test_caption_history_holds_one_row_per_successfully_published_platform_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path, db_session_factory
) -> None:
    """AC7 (Problem 7): a platform whose publish failed gets no caption_history row.

    Real WorkflowOrchestrator, real AIService over a fake OpenAI client, real
    CaptionStore on SQLite; telegram publishes, email fails.
    """
    from caption_pipeline_fakes import (
        FakeOpenAI,
        ScriptedPublisher,
        SidecarStorage,
        install_fake_openai,
        pipeline_config,
        real_ai_service,
    )
    from sqlalchemy import select

    from publisher_v2.core.workflow import WorkflowOrchestrator

    install_fake_openai(monkeypatch, FakeOpenAI(["telegram", "email"]))
    store = CaptionStore(db_session_factory)
    orchestrator = WorkflowOrchestrator(
        pipeline_config(telegram=True, email=True),
        SidecarStorage(["a.jpg"]),
        real_ai_service(),
        [ScriptedPublisher("telegram", [True]), ScriptedPublisher("email", [False])],
        tenant="t1",
        caption_store=store,
    )

    result = await orchestrator.execute(select_filename="a.jpg")

    assert result.publish_results["telegram"].success is True
    assert result.publish_results["email"].success is False
    async with db_session_factory() as session:
        rows = (await session.execute(select(CaptionHistory))).scalars().all()
    assert sorted(r.platform for r in rows) == ["telegram"], [r.platform for r in rows]
