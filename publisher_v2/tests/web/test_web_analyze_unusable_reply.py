"""PUB-132 (#388): web Analyze answers an unusable vision reply with an error and writes nothing.

Before PUB-132 a refused vision reply became an empty analysis: Analyze returned 200 and, with
``force_refresh``, wrote captions built from nothing over a good sidecar.

Everything runs through the real ``publisher_v2.web.app.app`` (``real_app_env``) with the real
``WebImageService``, ``AIService``, ``CaptionDraftStore`` (on in-memory SQLite) and ``UsageMeter``.
Fakes sit at the external boundaries only: the S3 client, the OpenAI client, and the
orchestrator client the usage meter posts to. The fallback pass is on.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from caption_pipeline_fakes import FakeCompletion, fake_usage, is_vision_call
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from publisher_v2.db.models import Base, CaptionDraft
from publisher_v2.services.usage_meter import UsageMeter

from .conftest import IMAGE_FOLDER, TELEGRAM_PUBLISHER, RealAppEnv

GOOD_CAPTION = "Rope marks on warm skin, a slow evening in knots."
SENTINEL = "REFUSAL-SENTINEL-e07b"
SIDECAR = f"{IMAGE_FOLDER}/img.txt"


@pytest.fixture
async def drafts_db(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """An in-memory SQLite database the web service builds its stores (caption drafts included) on."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False, class_=AsyncSession)
    monkeypatch.setattr("publisher_v2.web.service.get_session_factory", lambda: factory)
    try:
        yield factory
    finally:
        await engine.dispose()


@pytest.fixture
def real_app(real_app_env: Callable[..., RealAppEnv], drafts_db: async_sessionmaker[AsyncSession]) -> RealAppEnv:
    return real_app_env(
        publishers=[TELEGRAM_PUBLISHER],
        captions={"telegram": GOOD_CAPTION},
        env={"OPENAI_SETTINGS": json.dumps({"vision_fallback_enabled": True})},
    )


@pytest.fixture
def client(real_app: RealAppEnv, admin_asgi_client: Callable[..., httpx.AsyncClient]) -> httpx.AsyncClient:
    return admin_asgi_client()


def _refused(tokens: int) -> FakeCompletion:
    return FakeCompletion(
        None,
        refusal=f"I'm sorry, I can't help with that. {SENTINEL}",
        usage=fake_usage(tokens, tokens - 40, 40),
        id=f"resp-refused-{tokens}",
    )


def _refuse_vision(real_app: RealAppEnv) -> None:
    """From now on: primary vision pass refused (300 tokens), fallback refused (200); captions still answer."""
    queue = [_refused(300), _refused(200)]

    def _reply(kwargs: dict[str, Any]) -> Any:
        if is_vision_call(kwargs):
            return queue.pop(0) if len(queue) > 1 else queue[0]
        return {"telegram": "A caption generated from an empty analysis."}

    real_app.openai.script = [_reply]


async def _drafts(factory: async_sessionmaker[AsyncSession]) -> list[tuple[str, str, str | None]]:
    async with factory() as session:
        rows = (await session.execute(select(CaptionDraft).order_by(CaptionDraft.id))).scalars().all()
    return [(r.source, r.draft_text, r.outcome) for r in rows]


async def test_analyze_refused_returns_500_and_writes_nothing(
    client: httpx.AsyncClient, real_app: RealAppEnv, drafts_db: async_sessionmaker[AsyncSession]
) -> None:
    """AC15: a forced re-analyze refused on both passes is an error; the good sidecar and drafts stay as they were.

    PUB-110 AC5 made the answer 502 instead of 500; the name stays, PUB-132's summary refers to it.
    """
    first = await client.post("/api/images/img.jpg/analyze")
    assert first.status_code == 200, first.text
    good_sidecar = real_app.files[SIDECAR]
    drafts_before = await _drafts(drafts_db)
    assert drafts_before, "the good analyze stores a draft"
    calls_before = len(real_app.openai.calls)
    _refuse_vision(real_app)

    res = await client.post("/api/images/img.jpg/analyze", params={"force_refresh": "true"})

    assert res.status_code == 502, res.text  # PUB-110 AC5: an AI error, was 500
    assert SENTINEL not in res.text
    new_calls = real_app.openai.calls[calls_before:]
    assert len(new_calls) == 2 and all(is_vision_call(c) for c in new_calls), "two vision passes, no caption call"
    assert real_app.files[SIDECAR] == good_sidecar, "the good sidecar was overwritten"
    assert await _drafts(drafts_db) == drafts_before, "a caption draft was saved or superseded"


async def test_analyze_refused_meters_failed_vision_usage(client: httpx.AsyncClient, real_app: RealAppEnv) -> None:
    """AC16: the tokens of both refused vision passes (300 + 200) reach the usage meter."""
    from publisher_v2.web.app import get_service

    orchestrator_client = AsyncMock()  # the orchestrator's usage-ingest API behind UsageMeter
    meter = UsageMeter(client=orchestrator_client, tenant_id="default")
    get_service()._usage_meter = meter
    _refuse_vision(real_app)

    res = await client.post("/api/images/img.jpg/analyze", params={"force_refresh": "true"})
    await meter.aclose()

    metered = [c.kwargs["quantity"] for c in orchestrator_client.post_usage.call_args_list]
    assert sum(metered) == 500, metered
    assert res.status_code == 502, res.text  # PUB-110 AC5: an AI error, was 500


async def test_analyze_meters_a_caption_reply_that_does_not_parse(
    client: httpx.AsyncClient, real_app: RealAppEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tokens of an unusable multi-platform reply and of the fallback call both reach the meter."""
    from caption_pipeline_fakes import FakeCompletion, default_vision_payload, fake_usage

    from publisher_v2.config.static_loader import get_static_config
    from publisher_v2.web.app import get_service

    monkeypatch.setattr(get_static_config().service_limits.ai, "caption_candidates", 1)
    meter = UsageMeter(client=AsyncMock(), tenant_id="default")
    get_service()._usage_meter = meter
    caption_totals = iter([70, 30])

    def _answer(kwargs: dict[str, Any]) -> FakeCompletion:
        if is_vision_call(kwargs):
            return FakeCompletion(default_vision_payload(1, kwargs))
        return FakeCompletion("Plain words, not JSON.", usage=fake_usage(total=next(caption_totals)))

    real_app.openai.script = [_answer]
    res = await client.post("/api/images/img.jpg/analyze", params={"force_refresh": "true"})
    await meter.aclose()

    assert res.status_code == 200, res.text
    assert sum(c.kwargs["quantity"] for c in meter._client.post_usage.call_args_list) == 100
