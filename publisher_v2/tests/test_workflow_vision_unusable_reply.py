"""PUB-132 (#388): a publish whose vision reply is unusable posts nothing built from it.

Before PUB-132 a refused vision reply became an empty analysis and the daily publish generated
captions from it and posted them. Now the failure stops the publish, its tokens are still metered,
and only a publish where the operator supplied a caption for every target goes ahead (without
alt text or tags).

Mock boundary: the OpenAI client (``FakeOpenAI``), storage (``SidecarStorage``), publishers
(recording ``BaseDummyPublisher``) and the orchestrator client behind the real ``UsageMeter``.
``WorkflowOrchestrator``, ``AIService`` and ``VisionAnalyzerOpenAI`` are the real code. The
fallback pass is on; both image sizes are 0, so the temporary link is sent as is.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Callable
from typing import Any
from unittest.mock import AsyncMock

import pytest
from caption_pipeline_fakes import (
    BaseDummyPublisher,
    FakeCompletion,
    FakeOpenAI,
    SidecarStorage,
    fake_usage,
    is_vision_call,
    openai_config,
    pipeline_config,
    real_ai_service,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from publisher_v2.config.runtime_settings import RuntimeSettings
from publisher_v2.core.exceptions import AIServiceError
from publisher_v2.core.models import PublishResult
from publisher_v2.core.workflow import WorkflowOrchestrator
from publisher_v2.db.caption_draft_store import CaptionDraftStore
from publisher_v2.db.caption_store import CaptionStore
from publisher_v2.db.models import Base, CaptionDraft, CaptionHistory
from publisher_v2.services.usage_meter import UsageMeter
from publisher_v2.utils.captions import format_caption
from publisher_v2.utils.state import load_posted_content_hashes, load_posted_hashes

FILENAME = "a.jpg"
PLATFORMS = ["telegram", "email"]
SENTINEL = "REFUSAL-SENTINEL-41d7"
TELEGRAM_OVERRIDE = "Operator's Telegram caption, written by hand."
EMAIL_OVERRIDE = "Operator's FetLife line."
SINGLE_OVERRIDE = "One operator caption for every platform."

InstallFake = Callable[..., FakeOpenAI]
FAST = RuntimeSettings(ai_rate_per_minute=6000)


@pytest.fixture
async def session_factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """An in-memory SQLite database for the caption history and caption draft stores."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(bind=engine, expire_on_commit=False, class_=AsyncSession)
    finally:
        await engine.dispose()


class _ContextRecordingPublisher(BaseDummyPublisher):
    """A publisher that also records the ``context`` (alt text, tags) each call was handed."""

    def __init__(self, platform: str) -> None:
        super().__init__(platform=platform)
        self.contexts: list[dict[str, Any] | None] = []

    async def publish(self, image_path: str, caption: str, context: dict[str, Any] | None = None) -> PublishResult:
        self.contexts.append(context)
        return await super().publish(image_path, caption, context)


class _Rig:
    """One real ``WorkflowOrchestrator`` over the fakes, plus what each fake recorded."""

    def __init__(
        self,
        fake_openai: InstallFake,
        vision_replies: list[Any],
        session_factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> None:
        self.openai = fake_openai(script=[_router(vision_replies)])
        cfg = openai_config(vision_max_dimension=0, vision_fallback_enabled=True, vision_fallback_max_dimension=0)
        self.config = pipeline_config(telegram=True, email=True, openai=cfg)
        self.storage = SidecarStorage([FILENAME])
        self.publishers = [_ContextRecordingPublisher(p) for p in PLATFORMS]
        self.orchestrator_client = AsyncMock()  # the orchestrator's usage-ingest API behind UsageMeter
        self.meter = UsageMeter(client=self.orchestrator_client, tenant_id="t1")
        self.workflow = WorkflowOrchestrator(
            self.config,
            self.storage,
            real_ai_service(cfg),
            list(self.publishers),
            usage_meter=self.meter,
            tenant="t1",
            caption_store=CaptionStore(session_factory, settings=FAST) if session_factory else None,
            caption_draft_store=CaptionDraftStore(session_factory, settings=FAST) if session_factory else None,
        )

    @property
    def published(self) -> list[tuple[str, str]]:
        return [call for p in self.publishers for call in p.publish_calls]

    async def metered_tokens(self) -> int:
        await self.meter.aclose()
        return sum(c.kwargs["quantity"] for c in self.orchestrator_client.post_usage.call_args_list)


def _router(vision_replies: list[Any]) -> Callable[[dict[str, Any]], Any]:
    """Vision calls take ``vision_replies`` in order (the last one repeats); caption calls get valid captions."""
    queue = list(vision_replies)

    def _reply(kwargs: dict[str, Any]) -> Any:
        if is_vision_call(kwargs):
            return queue.pop(0) if len(queue) > 1 else queue[0]
        return {p: f"Generated {p} caption from the analysis." for p in PLATFORMS}

    return _reply


def _refused(tokens: int) -> FakeCompletion:
    return FakeCompletion(
        None,
        refusal=f"I'm sorry, I can't help with that. {SENTINEL}",
        usage=fake_usage(tokens, tokens - 40, 40),
        id=f"resp-refused-{tokens}",
    )


# Primary pass refused (300 tokens), fallback pass refused (200 tokens).
BOTH_REFUSED = [_refused(300), _refused(200)]


async def test_publish_without_overrides_fails_and_meters_usage(fake_openai: InstallFake) -> None:
    """AC17: no caption override and both vision passes refused: raise, write and post nothing, meter 500 tokens."""
    rig = _Rig(fake_openai, BOTH_REFUSED)

    with pytest.raises(AIServiceError):
        await rig.workflow.execute(select_filename=FILENAME)

    assert len(rig.openai.vision_calls) == 2, "primary and fallback pass"
    assert rig.openai.caption_calls == [], "no caption may be generated from an unusable analysis"
    assert rig.published == []
    assert rig.storage.sidecars_written == 0
    assert await rig.metered_tokens() == 500


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        pytest.param(
            {"caption_overrides": {"telegram": TELEGRAM_OVERRIDE, "email": EMAIL_OVERRIDE}},
            {"telegram": TELEGRAM_OVERRIDE, "email": EMAIL_OVERRIDE},
            id="per_platform_overrides",
        ),
        pytest.param(
            {"caption_override": SINGLE_OVERRIDE},
            {"telegram": SINGLE_OVERRIDE, "email": SINGLE_OVERRIDE},
            id="single_override",
        ),
    ],
)
async def test_publish_with_every_caption_supplied_continues_without_analysis(
    fake_openai: InstallFake,
    caplog: pytest.LogCaptureFixture,
    overrides: dict[str, Any],
    expected: dict[str, str],
) -> None:
    """AC18: every target has an operator caption: publish those with no context, log the category, meter both passes."""
    caplog.set_level(logging.DEBUG)
    rig = _Rig(fake_openai, BOTH_REFUSED)

    result = await rig.workflow.execute(select_filename=FILENAME, **overrides)

    assert result.success, result.error
    smart = rig.config.features.smart_hashtags_enabled
    for publisher in rig.publishers:
        name = publisher.platform_name
        assert [caption for _path, caption in publisher.publish_calls] == [
            format_caption(name, expected[name], smart_hashtags=smart)
        ], name
        assert publisher.contexts == [{"image_filename": FILENAME}], (
            f"{name} got alt text or tags from an unusable analysis"
        )
    assert rig.openai.caption_calls == []

    warnings = [
        json.loads(r.getMessage())
        for r in caplog.records
        if r.levelno == logging.WARNING and "vision_unusable_reply_publish_continues" in r.getMessage()
    ]
    assert len(warnings) == 1, "expected one vision_unusable_reply_publish_continues warning"
    assert warnings[0].get("category") == "refusal", warnings[0]
    leaks = [r.name for r in caplog.records if SENTINEL in r.getMessage() + repr(r.__dict__)]
    assert not leaks, f"refusal text logged by {leaks}"
    assert await rig.metered_tokens() == 500, "both refused vision passes must be metered"


async def test_publish_with_partial_overrides_fails(fake_openai: InstallFake) -> None:
    """AC19: operator captions for only some targets and both passes refused: raise, publish nothing."""
    rig = _Rig(fake_openai, BOTH_REFUSED)

    with pytest.raises(AIServiceError) as info:
        await rig.workflow.execute(select_filename=FILENAME, caption_overrides={"telegram": TELEGRAM_OVERRIDE})

    from publisher_v2.core.exceptions import VisionReplyError

    assert isinstance(info.value, VisionReplyError), type(info.value).__name__
    assert rig.published == []


async def test_transient_vision_failure_with_every_caption_still_fails(fake_openai: InstallFake) -> None:
    """AC20: every caption supplied but vision fails with a plain AIServiceError: raise, publish nothing (unchanged)."""
    rig = _Rig(fake_openai, [RuntimeError("upstream rejected the request")])

    with pytest.raises(AIServiceError):
        await rig.workflow.execute(
            select_filename=FILENAME,
            caption_overrides={"telegram": TELEGRAM_OVERRIDE, "email": EMAIL_OVERRIDE},
        )

    assert len(rig.openai.vision_calls) == 1, "a failed request gets no fallback pass"
    assert rig.published == []


async def test_preview_with_refused_vision_raises_without_side_effects(fake_openai: InstallFake) -> None:
    """AC21: preview with both passes refused raises; no publisher, sidecar or state write happens."""
    rig = _Rig(fake_openai, BOTH_REFUSED)

    with pytest.raises(AIServiceError):
        await rig.workflow.execute(select_filename=FILENAME, preview_mode=True)

    assert rig.published == []
    assert rig.storage.sidecars_written == 0
    assert rig.storage.archives == 0
    assert rig.storage.moves == []
    assert load_posted_hashes() == set()
    assert load_posted_content_hashes() == set()


@pytest.mark.parametrize("mode", ["preview_mode", "dry_publish"])
async def test_preview_and_dry_publish_with_every_caption_have_no_side_effects(
    fake_openai: InstallFake, session_factory: async_sessionmaker[AsyncSession], mode: str
) -> None:
    """AC23: an operator caption and both passes refused, in preview or dry publish: continue, write nothing."""
    rig = _Rig(fake_openai, BOTH_REFUSED, session_factory)

    await rig.workflow.execute(select_filename=FILENAME, caption_override=SINGLE_OVERRIDE, **{mode: True})

    assert len(rig.openai.vision_calls) == 2, "primary and fallback pass"
    assert rig.openai.caption_calls == []
    assert rig.published == []
    assert rig.storage.sidecars_written == 0
    assert rig.storage.archives == 0
    assert rig.storage.moves == []
    async with session_factory() as session:
        for model in (CaptionDraft, CaptionHistory):
            rows = (await session.execute(select(func.count()).select_from(model))).scalar_one()
            assert rows == 0, f"{model.__name__} rows were saved"
    assert load_posted_hashes() == set()
    assert load_posted_content_hashes() == set()
