"""PUB-098: a caption is recorded as edited only when the operator changed it.

The web UI sends the caption it shows back as an override on every publish, so an override is not
evidence of an edit. Each platform is compared (after ``strip()``) with the sidecar's
``caption_generated[platform]``; the history row's ``caption_source`` and the sidecar's
``caption_edited`` follow that comparison.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from caption_pipeline_fakes import (
    FakeOpenAI,
    ScriptedPublisher,
    SidecarStorage,
    install_fake_openai,
    pipeline_config,
    real_ai_service,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from publisher_v2.core.workflow import WorkflowOrchestrator
from publisher_v2.db.caption_store import CaptionStore
from publisher_v2.db.models import Base, CaptionHistory
from publisher_v2.services.sidecar_parser import parse_sidecar_text
from publisher_v2.utils.captions import build_caption_sidecar

GENERATED = {
    "telegram": "Cold floorboards and warm hands, the harness finally sat right.",
    "email": "One frayed end, left alone on purpose.",
}


@dataclass
class _Rig:
    orchestrator: WorkflowOrchestrator
    storage: SidecarStorage
    factory: async_sessionmaker[AsyncSession]

    async def sources(self) -> dict[str, str]:
        async with self.factory() as session:
            rows = (await session.execute(select(CaptionHistory))).scalars().all()
        return {r.platform: r.caption_source for r in rows}

    def sidecar_meta(self) -> dict[str, Any]:
        _, meta = parse_sidecar_text(self.storage.sidecars["a.jpg"])
        assert meta is not None, "no sidecar metadata written"
        return dict(meta)


@asynccontextmanager
async def _rig(monkeypatch, sidecar_meta: dict[str, Any] | None = None) -> AsyncIterator[_Rig]:
    storage = SidecarStorage(["a.jpg"])
    if sidecar_meta is not None:
        storage.sidecars["a.jpg"] = build_caption_sidecar("sd prompt, fine art", sidecar_meta)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False, class_=AsyncSession)
    try:
        install_fake_openai(monkeypatch, FakeOpenAI(["telegram", "email"]))
        orchestrator = WorkflowOrchestrator(
            pipeline_config(telegram=True, email=True),
            storage,
            real_ai_service(),
            [ScriptedPublisher("telegram", [True]), ScriptedPublisher("email", [True])],
            tenant="t1",
            caption_store=CaptionStore(factory),
        )
        yield _Rig(orchestrator, storage, factory)
    finally:
        await engine.dispose()


def _generated_sidecar() -> dict[str, Any]:
    return {"caption_generated": dict(GENERATED), "caption_angles": {"telegram": "craft", "email": "moment"}}


async def test_override_history_source_is_per_platform_edit(monkeypatch) -> None:
    """AC1/AC2: an unedited override stores ``ai_generated``; an edited one stores ``manual_override``."""
    async with _rig(monkeypatch, _generated_sidecar()) as rig:
        result = await rig.orchestrator.execute(
            select_filename="a.jpg",
            caption_overrides={"telegram": GENERATED["telegram"], "email": "The operator rewrote this one."},
        )

        assert result.success, result.error
        assert await rig.sources() == {"telegram": "ai_generated", "email": "manual_override"}


async def test_override_without_generated_caption_records_manual_override(monkeypatch) -> None:
    """AC3: a platform with no ``caption_generated`` entry cannot be proven unedited."""
    async with _rig(monkeypatch, {"caption_generated": {"telegram": GENERATED["telegram"]}}) as rig:
        result = await rig.orchestrator.execute(select_filename="a.jpg", caption_overrides=dict(GENERATED))

        assert result.success, result.error
        assert await rig.sources() == {"telegram": "ai_generated", "email": "manual_override"}


async def test_override_sidecar_read_failure_records_manual_override(monkeypatch) -> None:
    """AC3: when the sidecar read fails, every platform is recorded as ``manual_override``."""
    async with _rig(monkeypatch, _generated_sidecar()) as rig:

        async def _boom(folder: str, filename: str) -> bytes | None:
            raise RuntimeError("sidecar download failed")

        monkeypatch.setattr(rig.storage, "download_sidecar_if_exists", _boom)

        result = await rig.orchestrator.execute(select_filename="a.jpg", caption_overrides=dict(GENERATED))

        assert result.success, result.error
        assert await rig.sources() == {"telegram": "manual_override", "email": "manual_override"}


async def test_unedited_override_writes_caption_edited_false(monkeypatch) -> None:
    """AC4: every platform equal to its generated caption (whitespace aside) -> ``caption_edited: False``."""
    async with _rig(monkeypatch, _generated_sidecar()) as rig:
        overrides = {"telegram": f"  {GENERATED['telegram']}\n", "email": GENERATED["email"]}

        result = await rig.orchestrator.execute(select_filename="a.jpg", caption_overrides=overrides)

        assert result.success, result.error
        meta = rig.sidecar_meta()
        assert str(meta["caption_edited"]) == "False", meta
        assert meta["caption_submitted"] == overrides
        assert meta["caption_generated"] == GENERATED
        assert "caption_updated_at" in meta


async def test_edited_override_writes_caption_edited_true(monkeypatch) -> None:
    """AC4: one edited platform makes the sidecar ``caption_edited: True``."""
    async with _rig(monkeypatch, _generated_sidecar()) as rig:
        overrides = {"telegram": GENERATED["telegram"], "email": "The operator rewrote this one."}

        result = await rig.orchestrator.execute(select_filename="a.jpg", caption_overrides=overrides)

        assert result.success, result.error
        meta = rig.sidecar_meta()
        assert str(meta["caption_edited"]) == "True", meta
        assert meta["caption_submitted"] == overrides


async def test_legacy_single_override_unedited_records_ai_generated(monkeypatch) -> None:
    """AC5: the single ``caption_override`` is compared with each platform's generated caption."""
    same = "One caption the model wrote for both platforms."
    async with _rig(monkeypatch, {"caption_generated": {"telegram": same, "email": same}}) as rig:
        result = await rig.orchestrator.execute(select_filename="a.jpg", caption_override=same)

        assert result.success, result.error
        assert await rig.sources() == {"telegram": "ai_generated", "email": "ai_generated"}
        assert str(rig.sidecar_meta()["caption_edited"]) == "False"


async def test_ai_caption_publish_records_ai_generated_and_no_edit_flag(monkeypatch) -> None:
    """AC6: a publish without overrides keeps ``ai_generated`` and writes no ``caption_edited``."""
    async with _rig(monkeypatch) as rig:
        result = await rig.orchestrator.execute(select_filename="a.jpg")

        assert result.success, result.error
        assert set((await rig.sources()).values()) == {"ai_generated"}
        assert "caption_edited" not in rig.sidecar_meta()


async def test_override_publish_reads_sidecar_once(monkeypatch) -> None:
    """AC7: the edit check reuses the sidecar view the override update already read."""
    async with _rig(monkeypatch, _generated_sidecar()) as rig:
        reads: list[str] = []
        original = rig.storage.download_sidecar_if_exists

        async def _counting(folder: str, filename: str) -> bytes | None:
            reads.append(filename)
            return await original(folder, filename)

        monkeypatch.setattr(rig.storage, "download_sidecar_if_exists", _counting)

        result = await rig.orchestrator.execute(select_filename="a.jpg", caption_overrides=dict(GENERATED))

        assert result.success, result.error
        assert reads == ["a.jpg"], f"expected one sidecar read, got {reads}"


async def test_partial_override_publish_history_and_flag_cover_their_platforms(monkeypatch) -> None:
    """AC2/AC4: history keeps only the platform that published; the sidecar flag counts every submitted one."""
    async with _rig(monkeypatch, _generated_sidecar()) as rig:
        rig.orchestrator.publishers = [ScriptedPublisher("telegram", [True]), ScriptedPublisher("email", [False])]
        overrides = {"telegram": GENERATED["telegram"], "email": "The operator rewrote this one."}

        result = await rig.orchestrator.execute(select_filename="a.jpg", caption_overrides=overrides)

        assert result.partial is True, result
        assert await rig.sources() == {"telegram": "ai_generated"}
        assert str(rig.sidecar_meta()["caption_edited"]) == "True"
