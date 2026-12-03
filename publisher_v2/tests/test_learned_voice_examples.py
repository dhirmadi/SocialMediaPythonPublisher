"""PUB-101: captions the owner rewrote before publishing become voice examples for the next captions.

``CaptionDraftStore.learned_voice_examples`` reads the tenant's ``published_edited`` drafts;
``blend_voice_examples`` mixes up to two of them into each image's sampled voice examples; the
workflow (``execute``) and web Analyze do so whenever voice matching runs and a draft store exists.

Mock boundary (as in ``test_caption_drafts.py``): the OpenAI client (``FakeOpenAI``, which records
every prompt), storage (``SidecarStorage``), scripted publishers, the Dropbox SDK client, and an
in-memory SQLite database. Everything in between, including both stores, is the real code.
"""

from __future__ import annotations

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
    install_fake_openai,
    make_app_config,
    openai_config,
    real_ai_service,
    system_text,
    user_text,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from publisher_v2.config.runtime_settings import RuntimeSettings
from publisher_v2.core.workflow import WorkflowOrchestrator
from publisher_v2.db.caption_draft_store import CaptionDraftStore
from publisher_v2.db.caption_store import CaptionStore
from publisher_v2.db.models import Base, CaptionDraft

FAST_SETTINGS = RuntimeSettings(ai_rate_per_minute=6000)

# A small owner voice profile: every line fits the token budget, so sampling keeps all of them.
PROFILE = ["Jute and patience.", "The knot holds.", "Hands remember the pattern."]
LEARNED_LINE = "Owner wrote this line about the hemp knot."
HISTORY_LINE = "Owner rewrote this one and it went out last week."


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


async def _seed(
    factory: async_sessionmaker[AsyncSession],
    *,
    published_text: str | None,
    outcome: str | None = "published_edited",
    tenant: str = "t1",
    platform: str = "telegram",
    age_minutes: int = 0,
    image_filename: str = "old.jpg",
) -> None:
    """Insert one closed draft row directly, ``age_minutes`` before now."""
    at = datetime.now(UTC) - timedelta(minutes=age_minutes)
    async with factory() as session:
        session.add(
            CaptionDraft(
                tenant=tenant,
                image_filename=image_filename,
                platform=platform,
                draft_text="What the model wrote first.",
                source="analyze",
                created_at=at - timedelta(minutes=1),
                outcome=outcome,
                published_text=published_text,
                outcome_at=at if outcome is not None else None,
            )
        )
        await session.commit()


def _broken_factory(message: str = "database unavailable") -> Any:
    """A session factory whose every session fails: the database is down."""

    def _open(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError(message)

    return _open


def _app_log_text(caplog: pytest.LogCaptureFixture) -> str:
    """Everything ``publisher_v2`` logged, tracebacks included."""
    handler = caplog.handler
    return "\n".join(handler.format(r) for r in caplog.records if r.name.startswith("publisher_v2"))


def _events(caplog: pytest.LogCaptureFixture, event: str) -> list[dict[str, Any]]:
    """The JSON payloads of every ``publisher_v2`` log line whose message is ``event``."""
    found: list[dict[str, Any]] = []
    for record in caplog.records:
        if not record.name.startswith("publisher_v2"):
            continue
        try:
            payload = json.loads(record.getMessage())
        except (TypeError, ValueError):
            continue
        if isinstance(payload, dict) and payload.get("message") == event:
            found.append(payload)
    return found


# --- prompt capture -------------------------------------------------------------


def _voice_block(fake: FakeOpenAI) -> str:
    """The voice-examples block of the last caption prompt, or "" when it carries none."""
    assert fake.caption_calls, "no caption call reached the model"
    call = fake.caption_calls[-1]
    text = system_text(call) + "\n" + user_text(call)
    start = text.find("BEGIN VOICE EXAMPLES")
    if start < 0:
        return ""
    end = text.find("END VOICE EXAMPLES", start)
    return text[start : end if end >= 0 else len(text)]


# --- rigs -----------------------------------------------------------------------


def _orchestrator(
    storage: SidecarStorage,
    draft_store: CaptionDraftStore | None,
    *,
    voice_matching: bool = True,
    caption_store: CaptionStore | None = None,
) -> WorkflowOrchestrator:
    config = make_app_config(
        openai=openai_config(),
        platforms={"telegram_enabled": True, "email_enabled": True},
        captionfile={"extended_metadata_enabled": True},
        features={"voice_matching_enabled": voice_matching},
        content={"voice_profile": list(PROFILE)},
    )
    return WorkflowOrchestrator(
        config,
        storage,
        real_ai_service(),
        [ScriptedPublisher("telegram", [True]), ScriptedPublisher("email", [True])],
        tenant="t1",
        caption_store=caption_store,
        caption_draft_store=draft_store,
        settings=FAST_SETTINGS,
    )


def _web_service(monkeypatch: pytest.MonkeyPatch, session_factory: Any, storage: SidecarStorage) -> Any:
    """A real standalone ``WebImageService`` (telegram only, voice profile set) on ``session_factory``."""
    env = {
        "STORAGE_PATHS": '{"root": "/Photos", "archive": "archive"}',
        "PUBLISHERS": json.dumps([{"type": "telegram", "channel_id": "@chan"}]),
        "TELEGRAM_BOT_TOKEN": "tg",
        "OPENAI_SETTINGS": json.dumps({"vision_max_dimension": 0, "vision_fallback_enabled": False}),
        "CONTENT_SETTINGS": json.dumps({"voice_profile": list(PROFILE)}),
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


# --- AC1: the store -------------------------------------------------------------


async def test_learned_voice_examples_returns_edited_text_only() -> None:
    """AC1: only ``published_edited`` texts, newest ``outcome_at`` first, de-duplicated, at most ``limit``."""
    async with _database() as factory:
        await _seed(factory, published_text="Edited three days ago.", age_minutes=3 * 24 * 60)
        await _seed(factory, published_text="Edited an hour ago.", age_minutes=60)
        await _seed(factory, published_text="Edited just now.", age_minutes=0)
        await _seed(factory, published_text="Edited an hour ago.", age_minutes=120)  # duplicate text
        await _seed(factory, published_text="The model's own text.", outcome="published_unedited")
        await _seed(factory, published_text=None, outcome="superseded")
        await _seed(factory, published_text=None, outcome="removed")
        await _seed(factory, published_text=None, outcome="deleted")
        await _seed(factory, published_text=None, outcome=None)
        store = CaptionDraftStore(factory, settings=FAST_SETTINGS)

        learned = await store.learned_voice_examples("t1", ["telegram"])
        assert learned == ["Edited just now.", "Edited an hour ago.", "Edited three days ago."]

        limited = await store.learned_voice_examples("t1", ["telegram"], limit=2)
        assert limited == ["Edited just now.", "Edited an hour ago."]


async def test_learned_voice_examples_strips_hashtags_and_scopes() -> None:
    """AC1: hashtags removed, whitespace collapsed, empties dropped; other tenants/platforms never appear."""
    async with _database() as factory:
        await _seed(factory, published_text="  Hemp at dusk. #rope  #shibari\n", age_minutes=10)
        await _seed(factory, published_text="Knots\n\n  and   light #jute", platform="email", age_minutes=20)
        await _seed(factory, published_text="#rope #shibari", age_minutes=5)  # only hashtags: dropped
        await _seed(factory, published_text="Hemp at dusk.", age_minutes=30)  # same text once normalised
        await _seed(factory, published_text="Another tenant's edit.", tenant="t2", age_minutes=1)
        await _seed(factory, published_text="An Instagram edit.", platform="instagram", age_minutes=1)
        store = CaptionDraftStore(factory, settings=FAST_SETTINGS)

        learned = await store.learned_voice_examples("t1", ["telegram", "email"])

        assert learned == ["Hemp at dusk.", "Knots and light"]
        telegram_only = await store.learned_voice_examples("t1", ["telegram"])
        assert telegram_only == ["Hemp at dusk."]
        assert await store.learned_voice_examples("t3", ["telegram", "email"]) == []


async def test_learned_voice_examples_failure_returns_empty(caplog: pytest.LogCaptureFixture) -> None:
    """AC1/AC4: a database error returns ``[]`` and logs ``caption_draft_learned_fetch_failed`` without text."""
    caplog.set_level(logging.DEBUG, logger="publisher_v2")
    echoed = "Secret owner caption echoed in the SQL error."
    store = CaptionDraftStore(_broken_factory(f"database unavailable: {echoed}"), settings=FAST_SETTINGS)

    learned = await store.learned_voice_examples("t1", ["telegram"])

    assert learned == []
    failures = _events(caplog, "caption_draft_learned_fetch_failed")
    assert len(failures) == 1, _app_log_text(caplog)
    assert echoed not in _app_log_text(caplog), "the exception message (which may echo caption text) was logged"


# --- AC2: the blend -------------------------------------------------------------


def test_blend_voice_examples_picks_up_to_two_deterministically() -> None:
    """AC2: up to ``max_learned`` seeded picks first, then ``sampled`` shortened from its end."""
    from publisher_v2.services.ai import blend_voice_examples

    sampled = ["Sample one.", "Sample two.", "Sample three.", "Sample four.", "Sample five."]
    learned = ["Learned A.", "Learned B.", "Learned C.", "Learned D."]

    result = blend_voice_examples(sampled, learned, seed_source="image-hash-1")
    assert len(result) == len(sampled)
    picks = result[:2]
    assert all(p in learned for p in picks) and picks[0] != picks[1], result
    assert result[2:] == sampled[:3]
    assert blend_voice_examples(sampled, learned, seed_source="image-hash-1") == result, "same inputs, same output"

    # The picks depend on the seed: across many images they are not always the same two.
    pick_sets = {tuple(blend_voice_examples(sampled, learned, seed_source=f"img-{i}")[:2]) for i in range(30)}
    assert len(pick_sets) > 1, "the learned picks ignore the seed"

    one = blend_voice_examples(sampled, learned, seed_source="image-hash-1", max_learned=1)
    assert len(one) == len(sampled) and one[0] in learned and one[1:] == sampled[:4]

    # Fewer sampled entries than picks: the length is max(len(sampled), picks).
    short = blend_voice_examples(["Only sample."], learned, seed_source="image-hash-1")
    assert len(short) == 2 and all(p in learned for p in short), short

    # One usable learned entry gives one pick.
    single = blend_voice_examples(sampled, ["Learned A."], seed_source="image-hash-1")
    assert single == ["Learned A.", *sampled[:4]]


def test_blend_voice_examples_skips_excluded_and_duplicates() -> None:
    """AC2: learned entries equal (after strip) to an ``exclude`` or ``sampled`` entry are never picked."""
    from publisher_v2.services.ai import blend_voice_examples

    sampled = ["Sample one.", "Sample two.", "Sample three."]
    learned = ["  Sample two.\n", "A caption from history.", "Fresh owner line."]
    exclude = ["\nA caption from history.  "]

    for seed in (f"seed-{i}" for i in range(20)):
        result = blend_voice_examples(sampled, learned, seed_source=seed, exclude=exclude)
        assert result == ["Fresh owner line.", "Sample one.", "Sample two."], (seed, result)


def test_blend_voice_examples_without_learned_returns_sample() -> None:
    """AC2: with no usable learned entry the sample comes back unchanged."""
    from publisher_v2.services.ai import blend_voice_examples

    sampled = ["Sample one.", "Sample two.", "Sample three."]

    assert blend_voice_examples(sampled, [], seed_source="s") == sampled
    assert blend_voice_examples(sampled, ["Sample one. ", "From history."], "s", exclude=["From history."]) == sampled
    assert blend_voice_examples(sampled, ["Fresh line."], "s", max_learned=0) == sampled


# --- AC3 / AC4: the prompt builders ---------------------------------------------


async def test_workflow_prompt_carries_learned_voice_example(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """AC3/AC4: ``execute`` blends the owner's rewritten caption into the voice examples, never a history text.

    The count is logged as ``voice_examples_learned``; no caption text is logged.
    """
    caplog.set_level(logging.DEBUG, logger="publisher_v2")
    fake = install_fake_openai(monkeypatch, FakeOpenAI(["telegram", "email"]))
    async with _database() as factory:
        await _seed(factory, published_text=LEARNED_LINE, age_minutes=5)
        # Rewritten by the owner AND in the caption history the prompt tells the model to move away from.
        await _seed(factory, published_text=HISTORY_LINE, age_minutes=1, platform="email")
        caption_store = CaptionStore(factory, settings=FAST_SETTINGS)
        await caption_store.save_captions_batch(tenant="t1", captions_by_platform={"email": HISTORY_LINE})
        orchestrator = _orchestrator(
            SidecarStorage(["a.jpg"]), CaptionDraftStore(factory, settings=FAST_SETTINGS), caption_store=caption_store
        )

        result = await orchestrator.execute(select_filename="a.jpg")
        assert result.success, result.error

    block = _voice_block(fake)
    assert LEARNED_LINE in block, block
    assert HISTORY_LINE not in block, "a caption-history text was used as a voice example"
    assert any(line in block for line in PROFILE), "the profile's examples must still be there"

    learned_events = _events(caplog, "voice_examples_learned")
    assert len(learned_events) == 1, _app_log_text(caplog)
    counts = [v for k, v in learned_events[0].items() if k not in ("timestamp", "message") and isinstance(v, int)]
    assert 1 in counts, f"voice_examples_learned must carry the count of learned examples used: {learned_events[0]}"
    assert LEARNED_LINE not in _app_log_text(caplog), "a learned caption's text was logged"


async def test_web_analyze_prompt_carries_learned_voice_example(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC3: web Analyze blends the owner's rewritten caption into the voice examples."""
    fake = install_fake_openai(monkeypatch, FakeOpenAI(["telegram"]))
    async with _database() as factory:
        await _seed(factory, published_text=LEARNED_LINE, tenant="default", age_minutes=5)
        service = _web_service(monkeypatch, factory, SidecarStorage(["img.jpg"]))
        assert service.config.features.voice_matching_enabled is True

        analyzed = await service.analyze_and_caption("img.jpg")
        assert analyzed.platform_captions and analyzed.platform_captions.get("telegram"), analyzed

    block = _voice_block(fake)
    assert LEARNED_LINE in block, block
    assert any(line in block for line in PROFILE), "the profile's examples must still be there"


async def test_voice_matching_off_uses_no_learned_examples(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC3: voice matching off fetches no learned examples; without a draft store the examples are as before."""
    fake = install_fake_openai(monkeypatch, FakeOpenAI(["telegram", "email"]))
    async with _database() as factory:
        await _seed(factory, published_text=LEARNED_LINE, age_minutes=5)
        store = CaptionDraftStore(factory, settings=FAST_SETTINGS)
        fetches: list[tuple[Any, ...]] = []

        async def _counting(*args: Any, **kwargs: Any) -> list[str]:
            # A pass-through spy: the real store method still answers.
            fetches.append(args)
            return await CaptionDraftStore.learned_voice_examples(store, *args, **kwargs)

        monkeypatch.setattr(store, "learned_voice_examples", _counting, raising=False)

        # Positive control: with voice matching on, the same store feeds the prompt.
        on = await _orchestrator(SidecarStorage(["on.jpg"]), store).execute(select_filename="on.jpg")
        assert on.success, on.error
        assert LEARNED_LINE in _voice_block(fake), "control: voice matching on must use the learned example"
        assert fetches, "control: voice matching on must fetch learned examples"

        fetches.clear()
        off = await _orchestrator(SidecarStorage(["off.jpg"]), store, voice_matching=False).execute(
            select_filename="off.jpg"
        )
        assert off.success, off.error
        assert fetches == [], "voice matching is off; no learned examples may be fetched"
        assert _voice_block(fake) == "", "voice matching is off; the prompt carries no voice examples"

        no_store = await _orchestrator(SidecarStorage(["plain.jpg"]), None).execute(select_filename="plain.jpg")
        assert no_store.success, no_store.error
        block = _voice_block(fake)
        assert LEARNED_LINE not in block
        assert any(line in block for line in PROFILE), "without a draft store the profile sample is used as before"


# --- AC2 / AC3 follow-up: normalized exclusion and over-long examples -------------

TAGGED_HISTORY = "Hemp at dusk.\nThe knot holds. #rope #shibari"
CLEANED_TAGGED = "Hemp at dusk. The knot holds."  # what the store returns for TAGGED_HISTORY


def test_history_caption_with_hashtags_and_newlines_is_excluded() -> None:
    """AC2/AC3: exclusion compares normalized text, so a history row's hashtags and line breaks don't hide it."""
    from publisher_v2.services.ai import blend_voice_examples

    sampled = ["Sample one.", "Sample two.", "Sample three."]
    for seed in (f"seed-{i}" for i in range(20)):
        result = blend_voice_examples(sampled, [CLEANED_TAGGED], seed_source=seed, exclude=[TAGGED_HISTORY])
        assert result == sampled, (seed, result)

    # A sampled entry differing only by hashtags and whitespace is the same example: never picked again.
    tagged_sampled = ["Sample one.", "  Jute\n and   patience. #jute", "Sample three."]
    for seed in (f"seed-{i}" for i in range(20)):
        result = blend_voice_examples(tagged_sampled, ["Jute and patience."], seed_source=seed)
        assert result == tagged_sampled, (seed, result)


def test_long_learned_example_is_skipped() -> None:
    """AC2: a learned entry over a quarter of the voice token budget is never picked; a short one still is."""
    from publisher_v2.services.ai import DEFAULT_VOICE_PROFILE_TOKEN_BUDGET, blend_voice_examples

    # truncate_voice_profile_to_budget estimates a text at len(text) // 4 + 1 tokens.
    quarter = DEFAULT_VOICE_PROFILE_TOKEN_BUDGET // 4
    long_line = ("Rope over the shoulder, slow and even, " * 40)[: (quarter + 50) * 4].strip()
    assert len(long_line) // 4 + 1 > quarter
    short_line = "Short owner line."
    sampled = list(PROFILE)

    for seed in (f"seed-{i}" for i in range(20)):
        result = blend_voice_examples(sampled, [long_line, short_line], seed_source=seed)
        assert long_line not in result, seed
        assert result == [short_line, *sampled[:-1]], (seed, result)

    only_long = blend_voice_examples(sampled, [long_line], seed_source="s")
    assert only_long == sampled, "an over-long learned example must not displace the profile lines"


async def test_web_analyze_excludes_history_caption(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC3: web Analyze never uses as an example an edited caption that is also in the caption history."""
    fake = install_fake_openai(monkeypatch, FakeOpenAI(["telegram"]))
    async with _database() as factory:
        await _seed(factory, published_text=TAGGED_HISTORY, tenant="default", age_minutes=1)
        await _seed(factory, published_text=LEARNED_LINE, tenant="default", age_minutes=5)
        await CaptionStore(factory, settings=FAST_SETTINGS).save_captions_batch(
            tenant="default", captions_by_platform={"telegram": TAGGED_HISTORY}
        )
        service = _web_service(monkeypatch, factory, SidecarStorage(["img.jpg"]))

        analyzed = await service.analyze_and_caption("img.jpg")
        assert analyzed.platform_captions and analyzed.platform_captions.get("telegram"), analyzed

    block = _voice_block(fake)
    assert LEARNED_LINE in block, block
    assert CLEANED_TAGGED not in block, "a caption-history text (hashtags stripped) was used as a voice example"
    assert "Hemp at dusk." not in block, block
