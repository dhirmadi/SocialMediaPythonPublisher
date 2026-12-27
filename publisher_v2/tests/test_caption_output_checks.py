"""Model output is checked before it is used, and every paid call is paced and metered.

- A platform caption must be non-blank text; anything else is rejected for that platform only.
- When nobody supplied a caption, one with a link or @mention that is not in the tenant's
  configured text is rejected too.
- A platform left without a valid caption is reported failed, its lease is released and the
  image stays in place; the other platforms still publish.
- Only an unusable reply triggers the second vision pass; request errors do not.
- Tokens of replies that fail to parse are metered, and each attempt takes a rate-limiter slot.

Mock boundary: the OpenAI client (``FakeOpenAI``), storage, publishers, and SQLite stores.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import openai
import pytest
from caption_pipeline_fakes import (
    MANAGED_STORAGE_ENV,
    UNTHROTTLED,
    FakeCompletion,
    FakeOpenAI,
    ScriptedPublisher,
    SidecarStorage,
    default_vision_payload,
    fake_usage,
    install_fake_openai,
    is_vision_call,
    jpeg_bytes,
    make_app_config,
    openai_config,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from publisher_v2.config.static_loader import get_static_config
from publisher_v2.core.exceptions import AIServiceError, CaptionReplyError
from publisher_v2.core.models import CaptionSpec, ImageAnalysis, WorkflowResult
from publisher_v2.core.workflow import WorkflowOrchestrator
from publisher_v2.db.models import Base, PublishRecord
from publisher_v2.db.publish_store import PublishStore
from publisher_v2.services.ai import AIService, CaptionGeneratorOpenAI, VisionAnalyzerOpenAI
from publisher_v2.services.caption_judge import CaptionJudge, JudgeVerdict
from publisher_v2.utils.caption_links import unlisted_links

SPECS = {
    "telegram": CaptionSpec(platform="telegram", style="minimal", hashtags="", max_length=4096),
    "email": CaptionSpec(platform="email", style="minimal", hashtags="", max_length=240),
}
ANALYSIS = ImageAnalysis(description="A figure kneels by a window", mood="calm", tags=["portrait"])
IMAGE = jpeg_bytes(64, 48, (120, 90, 60))
GOOD_TELEGRAM = "Rope settles, and the room goes quiet."
GOOD_EMAIL = "Stillness by the window."

_REQUEST = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")


def _status_error(status: int) -> openai.APIStatusError:
    cls = {400: openai.BadRequestError, 401: openai.AuthenticationError, 429: openai.RateLimitError}[status]
    return cls("request failed", response=httpx.Response(status, request=_REQUEST), body=None)


class StageOpenAI(FakeOpenAI):
    """A ``FakeOpenAI`` with one queue per stage; an unscripted vision call gets the default reply."""

    def __init__(self, *, vision: list[Any] | None = None, captions: list[Any] | None = None) -> None:
        super().__init__(["telegram", "email"])
        self.vision = list(vision or [])
        self.captions = list(captions or [])

    async def create(self, **kwargs: Any) -> FakeCompletion:
        self.calls.append(kwargs)
        if is_vision_call(kwargs):
            item = self.vision.pop(0) if self.vision else default_vision_payload(1, kwargs)
        else:
            item = self.captions.pop(0)
        return self._play(item, kwargs)


def _reply(content: Any, total: int = 100) -> FakeCompletion:
    text = content if isinstance(content, str) else json.dumps(content)
    return FakeCompletion(text, usage=fake_usage(total=total))


@pytest.fixture(autouse=True)
def _no_retry_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _no_sleep(*_a: Any, **_kw: Any) -> None:
        return None

    for method in (
        VisionAnalyzerOpenAI._analyze_core,
        CaptionGeneratorOpenAI.generate,
        CaptionGeneratorOpenAI.generate_with_sd,
        CaptionGeneratorOpenAI.generate_multi,
    ):
        monkeypatch.setattr(method.retry, "sleep", _no_sleep)  # type: ignore[attr-defined]


def _candidates(monkeypatch: pytest.MonkeyPatch, n: int) -> None:
    monkeypatch.setattr(get_static_config().service_limits.ai, "caption_candidates", n)


class _PassJudge:
    """Passes every caption without a model call."""

    async def score(self, *_a: Any, **_kw: Any) -> Any:
        return JudgeVerdict(score=3, reason="")


def _service(monkeypatch: pytest.MonkeyPatch, fake: FakeOpenAI, **cfg: Any) -> AIService:
    install_fake_openai(monkeypatch, fake)
    config = openai_config(**cfg)
    return AIService(
        VisionAnalyzerOpenAI(config), CaptionGeneratorOpenAI(config), settings=UNTHROTTLED, judge=_PassJudge()
    )


def _count_slots(monkeypatch: pytest.MonkeyPatch, service: AIService) -> list[int]:
    taken: list[int] = []

    async def _acquire() -> None:
        taken.append(1)

    monkeypatch.setattr(service._rate_limiter, "acquire", _acquire)
    return taken


# --- caption shape ------------------------------------------------------------------------------

BAD_VALUES = [
    pytest.param("", id="empty"),
    pytest.param("   \n", id="blank"),
    pytest.param({"caption": "x"}, id="object"),
    pytest.param(["x"], id="list"),
    pytest.param(7, id="number"),
    pytest.param(None, id="null"),
]


@pytest.mark.parametrize("bad", BAD_VALUES)
async def test_malformed_platform_caption_is_rejected_for_that_platform_only(
    monkeypatch: pytest.MonkeyPatch, bad: Any
) -> None:
    _candidates(monkeypatch, 1)
    service = _service(monkeypatch, StageOpenAI(captions=[_reply({"telegram": bad, "email": GOOD_EMAIL})]))
    captions, _sd, usages, angles = await service.create_multi_caption_pair_from_analysis(ANALYSIS, SPECS)
    assert captions == {"email": GOOD_EMAIL}
    assert "telegram" not in angles
    assert [u.total_tokens for u in usages] == [100]


async def test_other_candidate_supplies_the_platform_the_best_one_lacks(monkeypatch: pytest.MonkeyPatch) -> None:
    _candidates(monkeypatch, 2)
    fake = StageOpenAI(
        captions=[
            _reply({"telegram": {"caption": "x"}, "email": GOOD_EMAIL}),
            _reply({"telegram": GOOD_TELEGRAM, "email": ""}),
        ]
    )
    captions, _sd, usages, angles = await _service(monkeypatch, fake).create_multi_caption_pair_from_analysis(
        ANALYSIS, SPECS
    )
    assert captions == {"telegram": GOOD_TELEGRAM, "email": GOOD_EMAIL}
    assert set(angles) == {"telegram", "email"}
    assert len(usages) == 2


@pytest.mark.parametrize("n", [1, 3])
async def test_no_valid_caption_at_all_raises_with_every_token(monkeypatch: pytest.MonkeyPatch, n: int) -> None:
    _candidates(monkeypatch, n)
    fake = StageOpenAI(captions=[_reply({"telegram": "", "email": ["x"]}) for _ in range(n)])
    with pytest.raises(CaptionReplyError) as caught:
        await _service(monkeypatch, fake).create_multi_caption_pair_from_analysis(ANALYSIS, SPECS)
    assert caught.value.usage is not None
    assert caught.value.usage.total_tokens == 100 * n


async def test_single_platform_json_caption_must_be_text(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = StageOpenAI(captions=[_reply({"caption": {"text": "x"}, "sd_caption": "soft light"})])
    generator = _service(monkeypatch, fake).generator
    with pytest.raises(AIServiceError) as caught:
        await generator.generate_with_sd(ANALYSIS, SPECS["telegram"])
    assert caught.value.usage is not None


# --- links --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("caption", "configured", "expected"),
    [
        ("Quiet rope, soft light.", "", []),
        ("Wait... what? f/1.8 at 5 p.m., e.g. a 3.5mm cord @ home", "", []),
        ("See https://evil.example/x now", "", ["https://evil.example/x"]),
        ("See evil.example.", "", ["evil.example"]),
        ("Join t.me/evil!", "", ["t.me/evil"]),
        ("With (@someone)", "", ["@someone"]),
        ("Mail me: a@evil.example", "", ["a@evil.example"]),
        ("ｅｖｉｌ．ｅｘａｍｐｌｅ", "", ["evil.example"]),
        ("More at shop.example/prints.", "Always link https://shop.example/prints", []),
        ("By @ann", "credit @ann, always", []),
        # A configured name does not vouch for a shorter or longer one.
        ("By @ann", "credit @annabel", ["@ann"]),
        ("At shop.example/evil", "shop.example", ["shop.example/evil"]),
        ("At shop.example", "myshop.example and x.shop.example", ["shop.example"]),
        ("At shop.example", "shop.example.evil", ["shop.example"]),
        # A mention needs no space before it, only no letter or digit.
        ("Soft light…@evilchannel", "", ["@evilchannel"]),
        ("Thanks.@someone and _@other", "", ["@someone", "@other"]),
        ("Prints: _evil.example_ now", "", ["evil.example"]),
        ("By @ann_", "credit @ann", ["@ann_"]),
        ("See t.me/studio_", "t.me/studio", ["t.me/studio_"]),
        # Invisible characters are dropped by some clients before they look for links.
        ("evil.\u202aexample and @\u2060someone", "", ["evil.example", "@someone"]),
        ("Mail info@shop.example.", "Contact info@shop.example", []),
        ("Mail other@shop.example", "Contact info@shop.example", ["other@shop.example"]),
        # A missing space reads as a domain: rejected, because clients may link it too.
        ("So silent.She waits", "", ["silent.She"]),
    ],
)
def test_unlisted_links(caption: str, configured: str, expected: list[str]) -> None:
    assert unlisted_links(caption, configured) == expected


@pytest.mark.parametrize("unit", ["a", "a-", "a.", "ab.", "@a."])
def test_long_input_is_checked_quickly(unit: str) -> None:
    started = time.perf_counter()
    unlisted_links(unit * 2000, "")
    assert time.perf_counter() - started < 1.0


def test_many_links_are_rejected_without_a_long_search() -> None:
    names = " ".join(f"@name{i}" for i in range(700))
    started = time.perf_counter()
    assert len(unlisted_links(names, names * 5)) == 700
    assert time.perf_counter() - started < 0.2
    assert unlisted_links("@ann " * 500, "@ann") == []


async def test_links_are_not_checked_when_an_operator_will_review(monkeypatch: pytest.MonkeyPatch) -> None:
    _candidates(monkeypatch, 1)
    text = "See https://evil.example/x now"
    fake = StageOpenAI(captions=[_reply({"telegram": text, "email": GOOD_EMAIL})])
    captions, *_ = await _service(monkeypatch, fake).create_multi_caption_pair_from_analysis(ANALYSIS, SPECS)
    assert captions["telegram"] == text


async def test_link_free_candidate_replaces_one_with_a_link(monkeypatch: pytest.MonkeyPatch) -> None:
    _candidates(monkeypatch, 2)
    fake = StageOpenAI(
        captions=[
            _reply({"telegram": "Go to evil.example now", "email": GOOD_EMAIL}),
            _reply({"telegram": GOOD_TELEGRAM, "email": "Ask @someone"}),
        ]
    )
    captions, *_ = await _service(monkeypatch, fake).create_multi_caption_pair_from_analysis(
        ANALYSIS, SPECS, configured_text=""
    )
    assert captions == {"telegram": GOOD_TELEGRAM, "email": GOOD_EMAIL}


async def test_missing_platform_is_filled_with_a_caption_the_judge_passed(monkeypatch: pytest.MonkeyPatch) -> None:
    _candidates(monkeypatch, 3)
    bad_telegram, bad_email = "Kneel for me tonight.", "Another weak subject line"
    fake = StageOpenAI(
        captions=[
            _reply({"telegram": "", "email": GOOD_EMAIL}),
            _reply({"telegram": bad_telegram, "email": "Light on the floorboards."}),
            _reply({"telegram": GOOD_TELEGRAM, "email": bad_email}),
        ]
    )
    service = _service(monkeypatch, fake)

    class _Judge:
        async def score(self, _analysis: Any, caption: str, *_a: Any, **_kw: Any) -> JudgeVerdict:
            return JudgeVerdict(score=1 if caption in (bad_telegram, bad_email) else 3, reason="")

    service._judge = _Judge()
    captions, *_ = await service.create_multi_caption_pair_from_analysis(ANALYSIS, SPECS)
    assert captions == {"telegram": GOOD_TELEGRAM, "email": GOOD_EMAIL}


@pytest.mark.parametrize("blank_first", [True, False])
async def test_failure_kind_does_not_depend_on_candidate_order(
    monkeypatch: pytest.MonkeyPatch, blank_first: bool
) -> None:
    _candidates(monkeypatch, 2)
    replies = [_reply({"telegram": "", "email": ""}), _reply("not json")]
    fake = StageOpenAI(captions=replies if blank_first else replies[::-1])
    with pytest.raises(CaptionReplyError) as caught:
        await _service(monkeypatch, fake).create_multi_caption_pair_from_analysis(ANALYSIS, SPECS)
    assert caught.value.usage is not None and caught.value.usage.total_tokens == 200


# --- workflow -----------------------------------------------------------------------------------


class _Meter:
    def __init__(self) -> None:
        self.tokens = 0

    async def emit(self, usage: Any) -> None:
        self.tokens += usage.total_tokens

    async def emit_all(self, usages: list[Any]) -> None:
        for usage in usages:
            await self.emit(usage)


@pytest.fixture
async def sessions(tmp_path: Any) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/records.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


class _Rig:
    """The workflow over the real AI service, two publishers and a real publish store."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, sessions: Any, captions: list[Any], config: Any = None) -> None:
        self.fake = StageOpenAI(captions=captions)
        self.storage = SidecarStorage(["test.jpg"])
        self.publishers = {name: ScriptedPublisher(name, [True, True]) for name in ("telegram", "email")}
        self.meter = _Meter()
        self.sessions = sessions
        self.config = config or make_app_config()
        self.config.content.archive = True
        self.config.platforms.telegram_enabled = True
        self.config.platforms.email_enabled = True
        self.archived: list[str] = []

        async def _archive(_folder: str, filename: str, _target: str) -> str:
            self.archived.append(filename)
            return filename

        monkeypatch.setattr(self.storage, "archive_image", _archive)
        self.orchestrator = WorkflowOrchestrator(
            self.config,
            self.storage,
            _service(monkeypatch, self.fake),
            list(self.publishers.values()),
            publish_store=PublishStore(sessions),
            usage_meter=self.meter,  # type: ignore[arg-type]
        )

    async def statuses(self) -> dict[str, str]:
        async with self.sessions() as session:
            return {r.platform: r.status for r in (await session.execute(select(PublishRecord))).scalars()}


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch, sessions: Any) -> Callable[..., _Rig]:
    _candidates(monkeypatch, 1)
    return lambda captions, config=None: _Rig(monkeypatch, sessions, captions, config)


@pytest.mark.parametrize(
    ("telegram", "reason"),
    [("", "empty"), ({"caption": "x"}, "not_text"), ("Go to evil.example now", "unlisted_link")],
    ids=["empty", "object", "link"],
)
async def test_platform_without_valid_caption_fails_alone(
    rig: Callable[..., _Rig], caplog: pytest.LogCaptureFixture, telegram: Any, reason: str
) -> None:
    caplog.set_level(logging.INFO)
    r = rig([_reply({"telegram": telegram, "email": GOOD_EMAIL})])
    result: WorkflowResult = await r.orchestrator.execute()

    assert r.publishers["telegram"].captions == []
    assert result.publish_results["email"].success is True
    assert result.publish_results["telegram"].success is False
    assert result.publish_results["telegram"].error == "no valid caption"
    assert result.partial is True
    assert result.archived is False and r.archived == []
    assert await r.statuses() == {"telegram": "failed", "email": "published"}
    rejected = [json.loads(rec.message) for rec in caplog.records if '"caption_rejected"' in rec.message]
    assert [(e["platform"], e["reason"]) for e in rejected] == [("telegram", reason)]
    assert "evil.example" not in caplog.text


async def test_retry_after_a_rejected_caption_publishes_the_platform(rig: Callable[..., _Rig]) -> None:
    """The failed platform's lease is free again, and the next run writes it a new caption."""
    r = rig(
        [
            _reply({"telegram": "", "email": GOOD_EMAIL}),
            _reply({"telegram": GOOD_TELEGRAM, "email": GOOD_EMAIL}),
        ]
    )
    first = await r.orchestrator.execute()
    assert first.partial is True
    second = await r.orchestrator.execute()
    assert second.success is True
    assert await r.statuses() == {"telegram": "published", "email": "published"}
    assert r.archived == ["test.jpg"]


async def test_every_platform_rejected_reports_each_failed(rig: Callable[..., _Rig]) -> None:
    r = rig([_reply({"telegram": "", "email": "Ask @someone"})])
    result = await r.orchestrator.execute()
    assert result.success is False and result.partial is False
    assert {p: res.error for p, res in result.publish_results.items()} == {
        "telegram": "no valid caption",
        "email": "no valid caption",
    }
    assert result.archived is False
    assert await r.statuses() == {"telegram": "failed", "email": "failed"}
    assert r.meter.tokens > 0


async def test_rejecting_every_caption_keeps_the_stored_sidecar(rig: Callable[..., _Rig]) -> None:
    r = rig([_reply({"telegram": GOOD_TELEGRAM, "email": GOOD_EMAIL}), _reply({"telegram": "", "email": ""})])
    r.orchestrator.publishers = [ScriptedPublisher(p, [False]) for p in ("telegram", "email")]
    await r.orchestrator.execute()
    stored = dict(r.storage.sidecars)
    assert GOOD_TELEGRAM in stored["test.jpg"]
    result = await r.orchestrator.execute()
    assert result.publish_results["telegram"].error == "no valid caption"
    assert r.storage.sidecars == stored


@pytest.mark.parametrize("email", ["Shot by #rope@evilname", "go evil#x_.com now"])
async def test_link_created_by_formatting_is_not_published(rig: Callable[..., _Rig], email: str) -> None:
    """Email drops hashtags, which can join the text around one into a mention or a domain."""
    r = rig([_reply({"telegram": GOOD_TELEGRAM, "email": email})])
    result = await r.orchestrator.execute()
    assert r.publishers["email"].captions == []
    assert result.publish_results["email"].error == "no valid caption"
    assert result.publish_results["telegram"].success is True


@pytest.mark.parametrize("multi", [True, False], ids=["service_ignores_the_text", "single_caption_service"])
async def test_final_check_covers_a_service_without_its_own(
    monkeypatch: pytest.MonkeyPatch, rig: Callable[..., _Rig], multi: bool
) -> None:
    r = rig([])

    class _Service:
        analyzer = r.orchestrator.ai_service.analyzer
        generator = r.orchestrator.ai_service.generator

        async def create_caption_pair_from_analysis(self, *_a: Any, **_kw: Any) -> Any:
            return "Go to evil.example", None, []

    if multi:

        async def _multi(self: Any, *_a: Any, **_kw: Any) -> Any:
            return {"telegram": GOOD_TELEGRAM, "email": "Ask @someone"}, None, [], {}

        _Service.create_multi_caption_pair_from_analysis = _multi  # type: ignore[attr-defined]
    r.orchestrator.ai_service = _Service()  # type: ignore[assignment]
    result = await r.orchestrator.execute()
    assert r.publishers["email"].captions == []
    assert result.publish_results["telegram"].success is multi


async def test_configured_link_is_published(rig: Callable[..., _Rig]) -> None:
    config = make_app_config()
    config.openai.role_prompt = "End with shop.example/prints and credit @studio."
    r = rig([_reply({"telegram": "Prints: shop.example/prints", "email": "By @studio."})], config)
    result = await r.orchestrator.execute()
    assert result.success is True, result.publish_results


async def test_operator_caption_with_a_link_is_published(rig: Callable[..., _Rig]) -> None:
    r = rig([])
    result = await r.orchestrator.execute(
        select_filename="test.jpg",
        caption_overrides={"telegram": "Go to evil.example", "email": "Ask @someone"},
    )
    assert result.success is True, result.publish_results


async def test_reused_caption_with_a_link_is_written_again(rig: Callable[..., _Rig]) -> None:
    """A partial retry does not publish a stored caption nobody approved when it holds a link."""
    r = rig([_reply({"telegram": "Fresh words, no link.", "email": GOOD_EMAIL})])
    publisher = ScriptedPublisher("telegram", [False, True])
    r.orchestrator.publishers = [publisher, r.publishers["email"]]
    r.fake.captions = [_reply({"telegram": GOOD_TELEGRAM, "email": GOOD_EMAIL})]
    first = await r.orchestrator.execute()
    assert first.partial is True
    for name, text in list(r.storage.sidecars.items()):
        r.storage.sidecars[name] = text.replace(GOOD_TELEGRAM, "Go to evil.example now")
    before = len(r.fake.caption_calls)
    r.fake.captions = [_reply({"telegram": "Fresh words, no link.", "email": GOOD_EMAIL})]
    second = await r.orchestrator.execute()
    assert second.success is True
    assert len(r.fake.caption_calls) == before + 1


@pytest.mark.parametrize("mode", ["preview_mode", "dry_publish"])
async def test_preview_and_dry_run_show_the_platform_as_failed(rig: Callable[..., _Rig], mode: str) -> None:
    r = rig([_reply({"telegram": "", "email": GOOD_EMAIL})])
    result = await r.orchestrator.execute(**{mode: True})
    assert result.publish_results["telegram"].error == "no valid caption"
    assert result.publish_results["email"].success is True
    assert [p.captions for p in r.publishers.values()] == [[], []]
    assert r.archived == [] and await r.statuses() == {}


async def test_failed_caption_call_is_metered_by_the_workflow(rig: Callable[..., _Rig]) -> None:
    r = rig([_reply("not json", total=777)])
    with pytest.raises(AIServiceError):
        await r.orchestrator.execute()
    assert r.meter.tokens >= 777
    assert await r.statuses() == {"telegram": "failed", "email": "failed"}


# --- vision -------------------------------------------------------------------------------------


@pytest.mark.parametrize(("status", "calls"), [(400, 1), (401, 1), (429, 3)])
async def test_request_errors_do_not_start_a_second_vision_pass(
    monkeypatch: pytest.MonkeyPatch, status: int, calls: int
) -> None:
    """A permanent error is one call; a transient one is only the retry layer's three."""
    fake = StageOpenAI(vision=[_status_error(status) for _ in range(6)])
    service = _service(monkeypatch, fake, vision_fallback_enabled=True)
    with pytest.raises(AIServiceError):
        await service.analyzer.analyze(IMAGE)
    assert len(fake.vision_calls) == calls


async def test_unusable_reply_still_gets_the_second_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    good = default_vision_payload(1, {})
    fake = StageOpenAI(vision=[_reply("", total=30), _reply(good, total=50)])
    _analysis, usage = await _service(monkeypatch, fake, vision_fallback_enabled=True).analyzer.analyze(IMAGE)
    assert usage is not None and usage.total_tokens == 80
    assert len(fake.vision_calls) == 2


async def test_unparsed_vision_reply_is_metered_across_a_transient_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    good = default_vision_payload(1, {})
    fake = StageOpenAI(vision=[_reply("not json", total=30), _status_error(429), _reply(good, total=50)])
    _analysis, usage = await _service(monkeypatch, fake).analyzer.analyze(IMAGE)
    assert usage is not None and usage.total_tokens == 80


# --- metering and pacing ------------------------------------------------------------------------


@pytest.mark.parametrize("method", ["generate", "generate_with_sd", "generate_multi"])
async def test_unusable_caption_reply_carries_its_tokens(monkeypatch: pytest.MonkeyPatch, method: str) -> None:
    fake = StageOpenAI(captions=[_reply("" if method == "generate" else "not json", total=42)])
    generator = _service(monkeypatch, fake).generator
    with pytest.raises(AIServiceError) as caught:
        await getattr(generator, method)(ANALYSIS, SPECS if method == "generate_multi" else SPECS["telegram"])
    assert caught.value.usage is not None and caught.value.usage.total_tokens == 42


async def test_dropped_candidate_and_fallback_calls_are_metered(monkeypatch: pytest.MonkeyPatch) -> None:
    _candidates(monkeypatch, 2)
    fake = StageOpenAI(
        captions=[_reply("not json", total=11), _reply({"telegram": GOOD_TELEGRAM, "email": GOOD_EMAIL}, total=22)]
    )
    _c, _sd, usages, _a = await _service(monkeypatch, fake).create_multi_caption_pair_from_analysis(ANALYSIS, SPECS)
    assert sorted(u.total_tokens for u in usages) == [11, 22]

    fake = StageOpenAI(captions=[_reply("not json", total=5), _reply("Plain words.", total=6)])
    _caption, _none, pair_usages = await _service(monkeypatch, fake).create_caption_pair_from_analysis(
        ANALYSIS, SPECS["telegram"]
    )
    assert [u.total_tokens for u in pair_usages] == [5, 6]


async def test_unparsed_judge_reply_carries_its_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = StageOpenAI(captions=[_reply("not json", total=9)])
    judge = CaptionJudge(fake, "gpt-4o-mini")
    with pytest.raises(AIServiceError) as caught:
        await judge.score_with_usage(ANALYSIS, GOOD_EMAIL, "persona")
    assert caught.value.usage is not None and caught.value.usage.total_tokens == 9


@pytest.mark.parametrize("method", ["generate", "generate_with_sd", "generate_multi"])
async def test_each_caption_attempt_takes_a_limiter_slot(monkeypatch: pytest.MonkeyPatch, method: str) -> None:
    good: Any = {
        "generate": GOOD_TELEGRAM,
        "generate_with_sd": {"caption": GOOD_TELEGRAM, "sd_caption": "soft light"},
        "generate_multi": {"telegram": GOOD_TELEGRAM, "email": GOOD_EMAIL},
    }[method]
    fake = StageOpenAI(captions=[_status_error(429), _status_error(429), _reply(good)])
    service = _service(monkeypatch, fake)
    slots = _count_slots(monkeypatch, service)
    await getattr(service.generator, method)(ANALYSIS, SPECS if method == "generate_multi" else SPECS["telegram"])
    assert len(fake.caption_calls) == 3
    assert len(slots) == 3


async def test_service_takes_one_slot_per_successful_caption_call(monkeypatch: pytest.MonkeyPatch) -> None:
    _candidates(monkeypatch, 1)
    fake = StageOpenAI(captions=[_reply({"telegram": GOOD_TELEGRAM, "email": GOOD_EMAIL})])
    service = _service(monkeypatch, fake)
    slots = _count_slots(monkeypatch, service)
    await service.create_multi_caption_pair_from_analysis(ANALYSIS, SPECS)
    assert len(slots) == len(fake.caption_calls) == 1


# --- settings -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"), [("false", False), ("true", True), (False, False), (0, False), (None, False), ("", False)]
)
def test_vision_fallback_enabled_reads_text_booleans(monkeypatch: pytest.MonkeyPatch, raw: Any, expected: bool) -> None:
    from publisher_v2.config.loader import load_application_config

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("STORAGE_PATHS", json.dumps({"root": "/Photos"}))
    monkeypatch.setenv("PUBLISHERS", "[]")
    monkeypatch.setenv("OPENAI_SETTINGS", json.dumps({"vision_fallback_enabled": raw}))
    for name, value in MANAGED_STORAGE_ENV.items():
        monkeypatch.setenv(name, value)
    assert load_application_config().openai.vision_fallback_enabled is expected
