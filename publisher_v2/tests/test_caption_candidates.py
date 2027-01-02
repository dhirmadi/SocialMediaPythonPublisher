"""PUB-105: best-of-n caption candidates behind a rule gate.

With ``service_limits.ai.caption_candidates`` above 1, ``AIService.create_multi_caption_pair_from_analysis``
writes that many drafts concurrently, rejects drafts that break a persona rule (empty caption,
``VIEWER_FANTASY_RE``, or a judge score of 1) and keeps the surviving draft least similar to the
recent history. With 1, behaviour is exactly as before.

Mock boundary: the OpenAI client (``FakeOpenAI`` via ``install_fake_openai``, scripted per call), a
fake judge passed as ``judge=`` (it has ``CaptionJudge.score``'s signature), and for the workflow
test storage, publishers and an in-memory SQLite draft store. ``AIService``, the generator, the
analyzer and ``CaptionJudge`` are the real code.

The static setting is set by patching the field on the cached ``get_static_config()`` instance;
``monkeypatch`` undoes it and the autouse conftest fixture clears the cache around every test.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

import pytest
from caption_pipeline_fakes import (
    UNTHROTTLED,
    FakeCompletion,
    FakeOpenAI,
    ScriptedPublisher,
    SidecarStorage,
    fake_usage,
    install_fake_openai,
    make_app_config,
    openai_config,
    system_text,
)
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from publisher_v2.config.runtime_settings import RuntimeSettings
from publisher_v2.config.static_loader import AIServiceLimits, get_static_config, load_static_config
from publisher_v2.core.exceptions import AIServiceError
from publisher_v2.core.models import AIUsage, CaptionSpec, ImageAnalysis
from publisher_v2.core.workflow import WorkflowOrchestrator
from publisher_v2.db.caption_draft_store import CaptionDraftStore
from publisher_v2.db.models import Base, CaptionDraft
from publisher_v2.services.ai import (
    AIService,
    CaptionGeneratorOpenAI,
    VisionAnalyzerOpenAI,
)
from publisher_v2.services.caption_judge import RUBRIC, JudgeVerdict
from publisher_v2.services.sidecar_parser import parse_sidecar_text
from publisher_v2.utils.caption_metrics import VIEWER_FANTASY_RE
from publisher_v2.utils.captions import trigram_jaccard

API_KEY = "sk-test"  # pragma: allowlist secret

SPECS: dict[str, CaptionSpec] = {
    "telegram": CaptionSpec(platform="telegram", style="minimal", hashtags="", max_length=4096),
    "email": CaptionSpec(platform="email", style="minimal", hashtags="", max_length=240),
}
ANALYSIS = ImageAnalysis(description="A figure kneels by a window", mood="calm", tags=["portrait"])
VOICE = ["Voicexample qzlumen one.", "Voicexample qzlumen two."]

# Never logged: the fake judge's reason text, a tenant persona marker.
REASON_MARKER = "Reasonmarker qzvex"
PERSONA_MARKER = "Personamarker qzoryx"

# History for AC4: each candidate's per-platform similarity is computed with the real
# trigram_jaccard in the tests.
HISTORY = {
    "telegram": ["one two three four five six seven eight nine ten"],
    "email": ["red green blue cyan magenta yellow black white grey pink"],
}


# --- helpers ------------------------------------------------------------------------


def _set_candidates(monkeypatch: pytest.MonkeyPatch, n: int) -> None:
    """Set ``service_limits.ai.caption_candidates`` on the cached static config for this test."""
    monkeypatch.setattr(get_static_config().service_limits.ai, "caption_candidates", n)


def _reply(telegram: str, email: str) -> FakeCompletion:
    return FakeCompletion(json.dumps({"telegram": telegram, "email": email}), usage=fake_usage())


def _service(monkeypatch: pytest.MonkeyPatch, fake: FakeOpenAI, judge: Any = None, **cfg: Any) -> AIService:
    install_fake_openai(monkeypatch, fake)
    config = openai_config(api_key=API_KEY, **cfg)
    kwargs: dict[str, Any] = {} if judge is None else {"judge": judge}
    return AIService(VisionAnalyzerOpenAI(config), CaptionGeneratorOpenAI(config), settings=UNTHROTTLED, **kwargs)


def _count_acquisitions(monkeypatch: pytest.MonkeyPatch, service: AIService) -> list[int]:
    """Record every acquisition of the service's shared rate limiter."""
    limiter = service._rate_limiter
    original = limiter.acquire
    acquired: list[int] = []

    async def _spy() -> None:
        acquired.append(1)
        await original()

    monkeypatch.setattr(limiter, "acquire", _spy)
    return acquired


class FakeJudge:
    """Has ``CaptionJudge.score``'s signature; scores by a marker in the caption and records calls.

    ``outcomes`` maps a marker substring to a score or an exception to raise; unmatched captions
    score ``default``.
    """

    def __init__(
        self,
        outcomes: dict[str, int | BaseException] | None = None,
        default: int = 3,
        rules: dict[str, str] | None = None,
    ) -> None:
        self.outcomes = dict(outcomes or {})
        self.rules = rules or {}
        self.default = default
        self.calls: list[dict[str, Any]] = []

    async def score(
        self,
        analysis: ImageAnalysis,
        caption: str,
        persona: str,
        voice_examples: Sequence[str] = (),
        image_url: str | None = None,
    ) -> JudgeVerdict:
        self.calls.append(
            {
                "analysis": analysis,
                "caption": caption,
                "persona": persona,
                "voice_examples": tuple(voice_examples),
                "image_url": image_url,
            }
        )
        for marker, outcome in self.outcomes.items():
            if marker in caption:
                if isinstance(outcome, BaseException):
                    raise outcome
                rule = next((name for mark, name in self.rules.items() if mark in caption), None)
                return JudgeVerdict(score=outcome, reason=REASON_MARKER, rule=rule)
        return JudgeVerdict(score=self.default, reason=REASON_MARKER)


def _events(caplog: pytest.LogCaptureFixture, name: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for record in caplog.records:
        message = record.getMessage()
        if not message.startswith("{"):
            continue
        payload = json.loads(message)
        if payload.get("message") == name:
            out.append(payload)
    return out


def _app_log_text(caplog: pytest.LogCaptureFixture) -> str:
    return "\n".join(caplog.handler.format(r) for r in caplog.records if r.name.startswith("publisher_v2"))


def _mean_similarity(captions: dict[str, str]) -> float:
    sims = [max((trigram_jaccard(text, past) for past in HISTORY[p]), default=0.0) for p, text in captions.items()]
    return sum(sims) / len(sims)


# --- AC1 ------------------------------------------------------------------------------


async def test_single_candidate_is_unchanged_and_never_judges(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC1: with caption_candidates == 1 there is one generation, no judge call, same return."""
    _set_candidates(monkeypatch, 1)
    history = {"telegram": ["the same caption as an earlier one here"], "email": []}
    fake = FakeOpenAI(script=[_reply("the same caption as an earlier one here", "Singlepath qzfirst email.")])
    judge = FakeJudge()
    service = _service(monkeypatch, fake, judge=judge)
    acquired = _count_acquisitions(monkeypatch, service)

    result = await service.create_multi_caption_pair_from_analysis(
        ANALYSIS, SPECS, history=history, voice_examples=VOICE
    )

    assert len(result) == 4
    captions, sd, usages, angles = result
    # PUB-058: a caption equal to an earlier one is not generated again.
    assert len(fake.calls) == 1
    assert captions == {"telegram": "the same caption as an earlier one here", "email": "Singlepath qzfirst email."}
    assert sd is None
    assert len(usages) == 1
    assert set(angles) == {"telegram", "email"}
    assert judge.calls == [], "caption_candidates == 1 must never judge"
    assert len(acquired) == 1

    # Without an injected judge nothing builds one either: every client call is a caption call.
    plain = FakeOpenAI(script=[_reply("Singlepath qzplain telegram.", "Singlepath qzplain email.")])
    service2 = _service(monkeypatch, plain)
    captions2, _, _, _ = await service2.create_multi_caption_pair_from_analysis(ANALYSIS, SPECS)
    assert captions2 == {"telegram": "Singlepath qzplain telegram.", "email": "Singlepath qzplain email."}
    assert len(plain.calls) == 1
    assert system_text(plain.calls[0]) == service2.generator.system_prompt
    assert RUBRIC not in system_text(plain.calls[0])


def test_caption_candidates_setting_bounds_and_yaml_default() -> None:
    """AC1: default 1, at least 1, at most 5; the shipped service_limits.yaml sets 3."""
    assert AIServiceLimits().caption_candidates == 1
    assert AIServiceLimits(caption_candidates=1).caption_candidates == 1
    assert AIServiceLimits(caption_candidates=5).caption_candidates == 5
    with pytest.raises(ValidationError):
        AIServiceLimits(caption_candidates=0)
    with pytest.raises(ValidationError):
        AIServiceLimits(caption_candidates=6)
    assert load_static_config().service_limits.ai.caption_candidates == 3


async def test_default_judge_reuses_the_analyzer_client_and_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC1: with no judge injected and n > 1, AIService builds CaptionJudge(analyzer.client, analyzer.model)."""
    _set_candidates(monkeypatch, 2)
    vision_client = FakeOpenAI(script=[{"score": 4, "reason": "fine"}])
    caption_client = FakeOpenAI(["telegram", "email"])
    config = openai_config(api_key=API_KEY, vision_model="gpt-4o", caption_model="gpt-4o-mini")
    install_fake_openai(monkeypatch, vision_client)
    analyzer = VisionAnalyzerOpenAI(config)
    install_fake_openai(monkeypatch, caption_client)
    generator = CaptionGeneratorOpenAI(config)
    assert analyzer.client is vision_client and generator.client is caption_client
    service = AIService(analyzer, generator, settings=UNTHROTTLED)

    captions, _, usages, _ = await service.create_multi_caption_pair_from_analysis(ANALYSIS, SPECS)

    # Two generations on the caption client; the judge's calls on the analyzer's client and model.
    assert len(caption_client.calls) == 2
    assert all(RUBRIC not in system_text(c) for c in caption_client.calls)
    assert len(vision_client.calls) == 4, "one judge call per platform caption per candidate"
    for call in vision_client.calls:
        assert call["model"] == analyzer.model
        assert system_text(call).startswith(RUBRIC)
    assert set(captions) == {"telegram", "email"}


# --- AC2 ------------------------------------------------------------------------------


class BarrierOpenAI(FakeOpenAI):
    """A pipeline fake whose caption calls all wait until ``n`` have arrived.

    A sequential implementation never gets a second call in while the first waits, so the
    test's timeout fails it deterministically. Each arrival records how many limiter
    acquisitions had happened by then.
    """

    def __init__(self, n: int, platforms: list[str], acquired: list[int]) -> None:
        super().__init__(platforms)
        self._n = n
        self._acquired = acquired
        self.arrivals: list[int] = []
        self._all_in = asyncio.Event()

    async def create(self, **kwargs: Any) -> FakeCompletion:
        self.arrivals.append(len(self._acquired))
        if len(self.arrivals) >= self._n:
            self._all_in.set()
        await self._all_in.wait()
        completion = await super().create(**kwargs)
        completion.usage = fake_usage()
        return completion


async def test_generates_n_candidates_concurrently_through_the_limiter(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC2: n candidates run concurrently, each OpenAI call inside the shared limiter; usages of all kept."""
    _set_candidates(monkeypatch, 3)
    acquired: list[int] = []
    fake = BarrierOpenAI(3, ["telegram", "email"], acquired)
    judge = FakeJudge()
    service = _service(monkeypatch, fake, judge=judge)
    acquired_spy = _count_acquisitions(monkeypatch, service)
    fake._acquired = acquired_spy

    captions, sd, usages, angles = await asyncio.wait_for(
        service.create_multi_caption_pair_from_analysis(ANALYSIS, SPECS, voice_examples=VOICE), timeout=5
    )

    assert len(fake.calls) == 3, "n candidates means n generations"
    # The k-th generation arrived only after at least k limiter acquisitions.
    for k, seen in enumerate(fake.arrivals, start=1):
        assert seen >= k, fake.arrivals
    # Every OpenAI-backed call (generations and judge calls) took a limiter slot.
    assert len(acquired_spy) == len(fake.calls) + len(judge.calls)
    assert len(usages) == 3, "every candidate's usages are returned"
    assert sd is None
    assert set(angles) == {"telegram", "email"}
    assert set(captions) == {"telegram", "email"}


async def test_failed_candidate_is_dropped_and_all_failing_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC2: a raising candidate is dropped; when all n raise, the first exception propagates."""
    _set_candidates(monkeypatch, 3)
    second = {"telegram": "Survivor qzsecond telegram.", "email": "Survivor qzsecond email."}
    third = {"telegram": "Survivor qzthird telegram.", "email": "Survivor qzthird email."}
    fake = FakeOpenAI(script=[RuntimeError("candfail qzone"), _reply(**second), _reply(**third)])
    service = _service(monkeypatch, fake, judge=FakeJudge())

    captions, _, usages, _ = await service.create_multi_caption_pair_from_analysis(ANALYSIS, SPECS)

    assert len(fake.calls) == 3
    assert captions == second, "the failed candidate is dropped; the earliest surviving one is kept"
    assert len(usages) == 2

    all_fail = FakeOpenAI(
        script=[RuntimeError("firstfail qzalpha"), RuntimeError("laterfail qzbeta"), RuntimeError("laterfail qzgamma")]
    )
    failing = _service(monkeypatch, all_fail, judge=FakeJudge())
    with pytest.raises(AIServiceError, match="firstfail qzalpha"):
        await failing.create_multi_caption_pair_from_analysis(ANALYSIS, SPECS)
    assert len(all_fail.calls) == 3


# --- AC3 ------------------------------------------------------------------------------


async def test_regex_and_judge_reject_rule_breaking_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC3: empty, VIEWER_FANTASY_RE or a judge score of 1 rejects; the judge sees only regex-clean captions."""
    _set_candidates(monkeypatch, 4)
    regex_break = {"telegram": "Imagine the rope qzregex on your wrist.", "email": "Clean qzregexmail email."}
    empty_break = {"telegram": "Clean qzempty telegram line.", "email": ""}
    judge_break = {"telegram": "Judgeone qzjudge telegram line.", "email": "Clean qzjudgemail email."}
    clean = {"telegram": "Clean qzkeeper telegram line.", "email": "Clean qzkeeper email."}
    assert VIEWER_FANTASY_RE.search(regex_break["telegram"])
    fake = FakeOpenAI(script=[_reply(**c) for c in (regex_break, empty_break, judge_break, clean)])
    judge = FakeJudge({"Judgeone": 1})
    service = _service(monkeypatch, fake, judge=judge, system_prompt=f"{PERSONA_MARKER}: write plainly.")
    acquired = _count_acquisitions(monkeypatch, service)

    captions, _, usages, _ = await service.create_multi_caption_pair_from_analysis(
        ANALYSIS, SPECS, voice_examples=VOICE
    )

    assert captions == clean, "only the rule-clean candidate survives"
    assert len(usages) == 4
    judged = sorted(c["caption"] for c in judge.calls)
    expected = sorted(
        [
            regex_break["email"],
            empty_break["telegram"],
            judge_break["telegram"],
            judge_break["email"],
            clean["telegram"],
            clean["email"],
        ]
    )
    assert judged == expected, "one judge call per non-empty, regex-clean platform caption"
    for call in judge.calls:
        assert call["persona"] == service.generator.system_prompt
        assert call["voice_examples"] == tuple(VOICE)
        assert call["image_url"] is None, "the gate never sends the photo"
        assert call["analysis"] is ANALYSIS
    assert len(acquired) == len(fake.calls) + len(judge.calls), "judge calls go through the rate limiter"


async def test_judge_failure_counts_as_pass(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """AC3: a raising judge call passes that caption and logs caption_candidate_judge_failed (type only)."""
    _set_candidates(monkeypatch, 2)
    flaky = {"telegram": "Judgeboom qzflaky telegram line.", "email": "Clean qzflaky email."}
    clean = {"telegram": "Clean qzsteady telegram line.", "email": "Clean qzsteady email."}
    fake = FakeOpenAI(script=[_reply(**flaky), _reply(**clean)])
    judge = FakeJudge({"Judgeboom": RuntimeError("judgeerr qzleak detail")})
    service = _service(monkeypatch, fake, judge=judge)

    with caplog.at_level(logging.DEBUG):
        captions, _, _, _ = await service.create_multi_caption_pair_from_analysis(ANALYSIS, SPECS)

    # Both pass with no history (similarity 0): a failed judge call did not reject the earliest one.
    assert captions == flaky
    failures = _events(caplog, "caption_candidate_judge_failed")
    assert len(failures) == 1, failures
    assert failures[0].get("error_type") == "RuntimeError"
    assert "judgeerr qzleak" not in _app_log_text(caplog), "the judge error text must never be logged"


# --- AC4 ------------------------------------------------------------------------------


async def test_least_similar_passing_candidate_is_chosen(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC4: the passing candidate with the lowest mean (over platforms) max-similarity wins; ties keep the earliest."""
    _set_candidates(monkeypatch, 3)
    # c0: telegram 0, email 0.4 (mean 0.2; lowest single platform). c1: 0.167 on both (mean 0.167). c2: 0.4.
    c0 = {
        "telegram": "zulu quartz fjord vixen plumb waltz nymph glyph",
        "email": "red green blue cyan magenta yellow zebra okapi",
    }
    c1 = {
        "telegram": "one two three four quartz fjord vixen plumb",
        "email": "red green blue cyan quartz fjord vixen plumb",
    }
    c2 = {
        "telegram": "one two three four five six quartz fjord",
        "email": "red green blue cyan magenta yellow quartz fjord",
    }
    assert _mean_similarity(c1) < _mean_similarity(c0) < _mean_similarity(c2)
    fake = FakeOpenAI(script=[_reply(**c) for c in (c0, c1, c2)])
    service = _service(monkeypatch, fake, judge=FakeJudge(default=3))

    captions, _, _, _ = await service.create_multi_caption_pair_from_analysis(
        ANALYSIS, SPECS, history={k: list(v) for k, v in HISTORY.items()}
    )
    assert captions == c1

    # Ties (no history: every similarity is 0) keep the earliest candidate.
    t0 = {"telegram": "Tiebreak qzearly telegram.", "email": "Tiebreak qzearly email."}
    t1 = {"telegram": "Tiebreak qzlate telegram.", "email": "Tiebreak qzlate email."}
    fake2 = FakeOpenAI(script=[_reply(**t0), _reply(**t1), _reply(**t1)])
    service2 = _service(monkeypatch, fake2, judge=FakeJudge(default=3))
    captions2, _, _, _ = await service2.create_multi_caption_pair_from_analysis(ANALYSIS, SPECS)
    assert captions2 == t0


async def test_judge_score_never_orders_passing_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC4: a lower judge score does not lose to a higher one when it is less similar."""
    _set_candidates(monkeypatch, 3)
    high_similar = {
        "telegram": "one two three four five six Scorefive quartz",
        "email": "red green blue cyan magenta yellow Scorefive quartz",
    }
    low_unique = {
        "telegram": "Scoretwo zulu quartz fjord vixen plumb waltz nymph",
        "email": "Scoretwo okapi zebra gnu lynx ibex wombat koala",
    }
    mid = {
        "telegram": "one two three four Scorefour fjord vixen plumb",
        "email": "red green blue cyan Scorefour fjord vixen plumb",
    }
    assert _mean_similarity(low_unique) < _mean_similarity(mid) < _mean_similarity(high_similar)
    fake = FakeOpenAI(script=[_reply(**c) for c in (high_similar, low_unique, mid)])
    judge = FakeJudge({"Scorefive": 5, "Scoretwo": 2, "Scorefour": 4})
    service = _service(monkeypatch, fake, judge=judge)

    captions, _, _, _ = await service.create_multi_caption_pair_from_analysis(
        ANALYSIS, SPECS, history={k: list(v) for k, v in HISTORY.items()}
    )

    assert captions == low_unique, "the judge's 1-5 score must not rank passing candidates"


async def test_no_passing_candidate_keeps_fewest_rejections(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC4: with no passing candidate keep the fewest rejected platforms, then lowest similarity, then earliest."""
    _set_candidates(monkeypatch, 3)
    # Two rejected platforms, but the least similar of all.
    both_bad = {
        "telegram": "Would you zulu quartz fjord vixen plumb waltz",
        "email": "Would you okapi zebra gnu lynx ibex wombat",
    }
    # One rejected platform each; one_bad_similar is more similar than one_bad_unique.
    one_bad_similar = {
        "telegram": "one two three four five six Judgeone fjord",
        "email": "red green blue cyan magenta yellow quartz fjord",
    }
    one_bad_unique = {
        "telegram": "one two three four Judgeone fjord vixen plumb",
        "email": "red green blue cyan quartz fjord vixen plumb",
    }
    assert VIEWER_FANTASY_RE.search(both_bad["telegram"]) and VIEWER_FANTASY_RE.search(both_bad["email"])
    assert _mean_similarity(both_bad) < _mean_similarity(one_bad_unique) < _mean_similarity(one_bad_similar)
    fake = FakeOpenAI(script=[_reply(**c) for c in (both_bad, one_bad_similar, one_bad_unique)])
    service = _service(monkeypatch, fake, judge=FakeJudge({"Judgeone": 1}))

    captions, _, _, _ = await service.create_multi_caption_pair_from_analysis(
        ANALYSIS, SPECS, history={k: list(v) for k, v in HISTORY.items()}
    )
    assert captions == one_bad_unique

    # Equal rejections and equal similarity (no history): the earliest is kept.
    e0 = {"telegram": "Judgeone qzfirstfail telegram.", "email": "Clean qzfirstfail email."}
    e1 = {"telegram": "Judgeone qzsecondfail telegram.", "email": "Clean qzsecondfail email."}
    fake2 = FakeOpenAI(script=[_reply(**e0), _reply(**e1), _reply(**e1)])
    service2 = _service(monkeypatch, fake2, judge=FakeJudge({"Judgeone": 1}))
    captions2, _, _, _ = await service2.create_multi_caption_pair_from_analysis(ANALYSIS, SPECS)
    assert captions2 == e0


# --- AC5 ------------------------------------------------------------------------------


async def test_selection_log_has_counts_only(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """AC5: one caption_candidates_selected line with counts and an index; no caption/persona/reason text."""
    _set_candidates(monkeypatch, 3)
    regex_break = {"telegram": "Imagine qzlogregex telegram line.", "email": "Clean qzlogregexmail email."}
    judge_failed = {"telegram": "Clean qzlogkeep telegram line.", "email": "Judgeboom qzlogkeep email."}
    judge_break = {"telegram": "Judgeone qzlogjudge telegram line.", "email": "Clean qzlogjudgemail email."}
    candidates = (regex_break, judge_failed, judge_break)
    fake = FakeOpenAI(script=[_reply(**c) for c in candidates])
    judge = FakeJudge({"Judgeone": 1, "Judgeboom": RuntimeError("judgeerr qzlogleak")})
    service = _service(monkeypatch, fake, judge=judge, system_prompt=f"{PERSONA_MARKER}: write plainly.")

    with caplog.at_level(logging.DEBUG):
        captions, _, _, _ = await service.create_multi_caption_pair_from_analysis(ANALYSIS, SPECS, voice_examples=VOICE)

    assert captions == judge_failed
    lines = _events(caplog, "caption_candidates_selected")
    assert len(lines) == 1, lines
    line = lines[0]
    # Each count below is the same whether it counts candidates or platform captions:
    # one regex rejection, one judge rejection, one judge failure.
    assert line["candidates"] == 3
    assert line["generated"] == 3
    assert line["passed"] == 1
    assert line["chosen"] == 1
    assert line["rejected_regex"] == 1
    assert line["rejected_judge"] == 1
    assert line["judge_failed"] == 1
    for key in ("candidates", "generated", "passed", "chosen", "rejected_regex", "rejected_judge", "judge_failed"):
        assert isinstance(line[key], int) and not isinstance(line[key], bool), key

    text = _app_log_text(caplog)
    for caps in candidates:
        for caption in caps.values():
            assert caption not in text, "caption text was logged"
    for marker in ("qzlogregex", "qzlogkeep", "qzlogjudge", PERSONA_MARKER, REASON_MARKER, "judgeerr qzlogleak"):
        assert marker not in text, marker
    for example in VOICE:
        assert example not in text


async def test_kept_caption_that_breaks_a_rule_is_reported(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """PUB-139 AC2/AC3: the kept captions' own rules are reported, and all rejections are counted by name."""
    _set_candidates(monkeypatch, 3)
    kept = {"telegram": "Judgeone Soundrule kept telegram.", "email": "Clean kept email."}
    worse = {"telegram": "Judgeone Framerule worse telegram.", "email": "Imagine qzworse email."}
    unnamed = {"telegram": "Judgeone unnamed telegram.", "email": "Judgeone Framerule email."}
    fake = FakeOpenAI(script=[_reply(**c) for c in (worse, kept, unnamed)])
    judge = FakeJudge({"Judgeone": 1}, rules={"Soundrule": "invented_sound", "Framerule": "frame_word"})
    reported: list[dict[str, str]] = []

    with caplog.at_level(logging.INFO):
        captions, *_ = await _service(monkeypatch, fake, judge=judge).create_multi_caption_pair_from_analysis(
            ANALYSIS, SPECS, on_broken_rules=reported.append
        )

    assert captions == kept
    assert reported == [{"telegram": "invented_sound"}]
    line = _events(caplog, "caption_candidates_selected")[0]
    assert line["rejected_rules"] == {"frame_word": 2, "invented_sound": 1, "invites_viewer": 1, "unknown": 1}


async def test_kept_caption_that_the_text_check_rejected_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_candidates(monkeypatch, 2)
    drafts = [{"telegram": f"Imagine draft {n}.", "email": f"Clean email {n}."} for n in (1, 2)]
    fake = FakeOpenAI(script=[_reply(**d) for d in drafts])
    reported: list[dict[str, str]] = []

    await _service(monkeypatch, fake, judge=FakeJudge()).create_multi_caption_pair_from_analysis(
        ANALYSIS, SPECS, on_broken_rules=reported.append
    )

    assert reported == [{"telegram": "invites_viewer"}]


async def test_nothing_is_reported_when_a_draft_passes(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _set_candidates(monkeypatch, 2)
    bad = {"telegram": "Judgeone telegram.", "email": "Judgeone email."}
    good = {"telegram": "Clean telegram.", "email": "Clean email."}
    fake = FakeOpenAI(script=[_reply(**bad), _reply(**good)])
    reported: list[dict[str, str]] = []

    with caplog.at_level(logging.INFO):
        await _service(monkeypatch, fake, judge=FakeJudge({"Judgeone": 1})).create_multi_caption_pair_from_analysis(
            ANALYSIS, SPECS, on_broken_rules=reported.append
        )

    assert reported == []


async def test_caption_filled_from_another_draft_reports_its_own_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    """The kept draft has no email; the one that fills it broke a rule."""
    _set_candidates(monkeypatch, 2)
    first = {"telegram": "Clean first telegram.", "email": ""}
    second = {"telegram": "Judgeone telegram.", "email": "Judgeone Framerule email."}
    fake = FakeOpenAI(script=[_reply(**first), _reply(**second)])
    judge = FakeJudge({"Judgeone": 1}, rules={"Framerule": "frame_word"})
    reported: list[dict[str, str]] = []

    captions, *_ = await _service(monkeypatch, fake, judge=judge).create_multi_caption_pair_from_analysis(
        ANALYSIS, SPECS, on_broken_rules=reported.append
    )

    assert captions == {"telegram": first["telegram"], "email": second["email"]}
    assert reported == [{"email": "frame_word"}]


# --- AC6 ------------------------------------------------------------------------------


@asynccontextmanager
async def _database() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(bind=engine, expire_on_commit=False, class_=AsyncSession)
    finally:
        await engine.dispose()


def _workflow_caption(call_number: int, platform: str) -> str:
    """Caption call 1 breaks a rule (viewer address on telegram); calls 2 and 3 are clean."""
    if call_number == 1 and platform == "telegram":
        return "Imagine qzwfcand1 telegram line."
    return f"Workflowdraft qzwfcand{call_number} {platform} line."


async def test_workflow_stores_only_the_chosen_drafts(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC6: the workflow stores only the chosen candidate's captions as drafts and in the sidecar."""
    _set_candidates(monkeypatch, 3)
    fake = FakeOpenAI(["telegram", "email"], caption_text=_workflow_caption)
    install_fake_openai(monkeypatch, fake)
    cfg = openai_config(api_key=API_KEY)
    ai = AIService(VisionAnalyzerOpenAI(cfg), CaptionGeneratorOpenAI(cfg), settings=UNTHROTTLED, judge=FakeJudge())
    storage = SidecarStorage(["a.jpg"])
    telegram = ScriptedPublisher("telegram", [True])
    email = ScriptedPublisher("email", [True])
    config = make_app_config(
        openai=cfg,
        platforms={"telegram_enabled": True, "email_enabled": True},
        captionfile={"extended_metadata_enabled": True},
    )
    async with _database() as factory:
        orchestrator = WorkflowOrchestrator(
            config,
            storage,
            ai,
            [telegram, email],
            tenant="t1",
            caption_draft_store=CaptionDraftStore(factory, settings=UNTHROTTLED),
            settings=UNTHROTTLED,
        )

        result = await orchestrator.execute(select_filename="a.jpg")
        assert result.success, result.error

        assert len(fake.caption_calls) == 3, "three candidates were generated"
        async with factory() as session:
            rows = list((await session.execute(select(CaptionDraft).order_by(CaptionDraft.id))).scalars().all())
        assert sorted(r.platform for r in rows) == ["email", "telegram"], "only the chosen candidate is stored"
        for row in rows:
            assert row.draft_text == _workflow_caption(2, row.platform)
            assert "qzwfcand1" not in row.draft_text and "qzwfcand3" not in row.draft_text

        _, meta = parse_sidecar_text(storage.sidecars["a.jpg"])
        assert meta is not None
        assert meta["caption_generated"] == {p: _workflow_caption(2, p) for p in ("telegram", "email")}
        assert "qzwfcand2" in telegram.captions[0]
        assert "qzwfcand2" in email.captions[0]


# --- AC7 ------------------------------------------------------------------------------


class _BareAnalyzer:
    """An analyzer placeholder for tests that never analyze or judge."""

    model = "bare-model"


def test_rate_default_lets_best_of_three_fit_the_request_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC7: the static AI rate default is 120/min, so best-of-3 spends ~5 s in the limiter; an override wins."""
    # A fresh read of the shipped YAML, not the cached instance, and the model's own default.
    assert load_static_config().service_limits.ai.rate_per_minute == 120
    assert AIServiceLimits().rate_per_minute == 120

    fake = FakeOpenAI(["telegram", "email"])
    install_fake_openai(monkeypatch, fake)
    generator = CaptionGeneratorOpenAI(openai_config(api_key=API_KEY))

    default = AIService(_BareAnalyzer(), generator, settings=RuntimeSettings(ai_rate_per_minute=None))  # type: ignore[arg-type]
    assert default._rate_limiter._min_interval == pytest.approx(60.0 / 120)
    # 3 generations + 3 candidates x 2 platforms judge calls, each spaced by the limiter.
    calls = 3 + 3 * len(SPECS)
    assert calls * default._rate_limiter._min_interval <= 5.0

    # AI_RATE_PER_MINUTE (RuntimeSettings.ai_rate_per_minute) still overrides the static default.
    override = AIService(_BareAnalyzer(), generator, settings=RuntimeSettings(ai_rate_per_minute=30))  # type: ignore[arg-type]
    assert override._rate_limiter._min_interval == pytest.approx(60.0 / 30)


# --- AC8 ------------------------------------------------------------------------------


class _ClientlessAnalyzer:
    """An analyzer whose ``client`` cannot be read, so building the default judge raises.

    ``client_reads`` counts the attempts, which tells whether a judge build was tried.
    """

    model = "clientless-model"

    def __init__(self) -> None:
        self.client_reads = 0

    @property
    def client(self) -> Any:
        self.client_reads += 1
        raise AttributeError("clientless qzbuildleak")


async def test_failed_candidate_and_judge_build_failure_are_logged_and_never_lose_captions(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """AC8: candidate_failed logs index + error_type only; a judge build failure keeps the captions."""
    _set_candidates(monkeypatch, 3)

    # 1) A raising candidate logs caption_candidate_failed with its index and error type, no text.
    ok1 = {"telegram": "Survivor qzac8one telegram.", "email": "Survivor qzac8one email."}
    ok2 = {"telegram": "Survivor qzac8two telegram.", "email": "Survivor qzac8two email."}
    fake = FakeOpenAI(script=[RuntimeError("candfail qzac8leak"), _reply(**ok1), _reply(**ok2)])
    service = _service(monkeypatch, fake, judge=FakeJudge())
    with caplog.at_level(logging.DEBUG):
        captions, _, _, _ = await service.create_multi_caption_pair_from_analysis(ANALYSIS, SPECS)
    assert captions == ok1
    failed = _events(caplog, "caption_candidate_failed")
    assert len(failed) == 1, failed
    assert failed[0].get("index") == 0
    # The generator wraps the SDK error (AC2's all-failing case raises AIServiceError).
    assert failed[0].get("error_type") == "AIServiceError"
    assert set(failed[0]) <= {"timestamp", "message", "index", "error_type"}, failed[0]
    assert "candfail qzac8leak" not in _app_log_text(caplog), "the candidate error text must never be logged"
    caplog.clear()

    # 2) Building the default judge raises: regex-passing captions all pass and count as judge_failed.
    regex_break = {"telegram": "Imagine qzac8regex telegram line.", "email": "Clean qzac8regex email."}
    clean_a = {"telegram": "Clean qzac8a telegram line.", "email": "Clean qzac8a email."}
    clean_b = {"telegram": "Clean qzac8b telegram line.", "email": "Clean qzac8b email."}
    assert VIEWER_FANTASY_RE.search(regex_break["telegram"])
    gen_fake = FakeOpenAI(script=[_reply(**c) for c in (regex_break, clean_a, clean_b)])
    install_fake_openai(monkeypatch, gen_fake)
    analyzer = _ClientlessAnalyzer()
    built = AIService(analyzer, CaptionGeneratorOpenAI(openai_config(api_key=API_KEY)), settings=UNTHROTTLED)  # type: ignore[arg-type]
    with caplog.at_level(logging.DEBUG):
        captions2, _, usages2, _ = await built.create_multi_caption_pair_from_analysis(ANALYSIS, SPECS)
    assert captions2 == clean_a, "captions are never lost; the earliest fully passing candidate is kept"
    assert len(usages2) == 3
    assert analyzer.client_reads >= 1, "the default judge build was attempted"
    build_failed = _events(caplog, "caption_candidate_judge_failed")
    assert len(build_failed) == 1, build_failed
    assert build_failed[0].get("error_type") == "AttributeError"
    assert "clientless qzbuildleak" not in _app_log_text(caplog)
    selected = _events(caplog, "caption_candidates_selected")
    assert len(selected) == 1, selected
    assert selected[0]["rejected_regex"] == 1
    assert selected[0]["rejected_judge"] == 0
    assert selected[0]["judge_failed"] == 5, "every regex-passing platform caption counts as a judge failure"
    assert selected[0]["passed"] == 2
    caplog.clear()

    # 3) No caption passes the regex: the judge is never built.
    all_bad = [
        {"telegram": f"Imagine qzac8bad{i} telegram line.", "email": f"Would you qzac8bad{i} email."} for i in range(3)
    ]
    for caps in all_bad:
        assert all(VIEWER_FANTASY_RE.search(text) for text in caps.values())
    bad_fake = FakeOpenAI(script=[_reply(**c) for c in all_bad])
    install_fake_openai(monkeypatch, bad_fake)
    analyzer3 = _ClientlessAnalyzer()
    unbuilt = AIService(analyzer3, CaptionGeneratorOpenAI(openai_config(api_key=API_KEY)), settings=UNTHROTTLED)  # type: ignore[arg-type]
    with caplog.at_level(logging.DEBUG):
        captions3, _, _, _ = await unbuilt.create_multi_caption_pair_from_analysis(ANALYSIS, SPECS)
    assert captions3 == all_bad[0]
    assert analyzer3.client_reads == 0, "the judge must not be built when no caption passed the regex"
    assert _events(caplog, "caption_candidate_judge_failed") == []
    selected3 = _events(caplog, "caption_candidates_selected")
    assert len(selected3) == 1 and selected3[0]["judge_failed"] == 0


# --- AC9 ------------------------------------------------------------------------------


class UsageJudge(FakeJudge):
    """A FakeJudge that also has ``score_with_usage``; ``usage_for`` maps a marker to its usage (None allowed)."""

    def __init__(self, usage_for: dict[str, AIUsage | None], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.usage_for = usage_for
        self.score_only_calls = 0
        self.with_usage_calls = 0

    async def score(self, *args: Any, **kwargs: Any) -> JudgeVerdict:
        self.score_only_calls += 1
        return await super().score(*args, **kwargs)

    async def score_with_usage(
        self,
        analysis: ImageAnalysis,
        caption: str,
        persona: str,
        voice_examples: Sequence[str] = (),
        image_url: str | None = None,
    ) -> tuple[JudgeVerdict, AIUsage | None]:
        self.with_usage_calls += 1
        verdict = await FakeJudge.score(self, analysis, caption, persona, voice_examples, image_url)
        usage = next((u for marker, u in self.usage_for.items() if marker in caption), None)
        return verdict, usage


async def test_judge_usage_is_returned_with_caption_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC9: judge usages from score_with_usage join the generation usages; a score-only judge still works."""
    _set_candidates(monkeypatch, 2)
    c0 = {"telegram": "Judgeone qzac9first telegram.", "email": "Usagetwo qzac9first email."}
    c1 = {"telegram": "Usagethree qzac9second telegram.", "email": "Nousage qzac9second email."}
    u1 = AIUsage(response_id="judge-usage-qzone", total_tokens=11, prompt_tokens=7, completion_tokens=4)
    u2 = AIUsage(response_id="judge-usage-qztwo", total_tokens=12, prompt_tokens=8, completion_tokens=4)
    u3 = AIUsage(response_id="judge-usage-qzthree", total_tokens=13, prompt_tokens=9, completion_tokens=4)
    judge = UsageJudge({"Judgeone": u1, "Usagetwo": u2, "Usagethree": u3, "Nousage": None}, outcomes={"Judgeone": 1})
    fake = FakeOpenAI(script=[_reply(**c0), _reply(**c1)])
    service = _service(monkeypatch, fake, judge=judge)

    captions, _, usages, _ = await service.create_multi_caption_pair_from_analysis(ANALYSIS, SPECS)

    assert captions == c1, "score_with_usage's verdict still gates (Judgeone scored 1)"
    assert judge.with_usage_calls == 4, "score_with_usage is used when the judge has it"
    assert judge.score_only_calls == 0
    generation = [u for u in usages if u.response_id == "resp-test"]
    assert len(generation) == 2, "both candidates' generation usages are kept"
    judged = sorted((u for u in usages if u.response_id.startswith("judge-usage-")), key=lambda u: u.response_id)
    assert judged == sorted([u1, u2, u3], key=lambda u: u.response_id), "every non-None judge usage is appended"
    assert len(usages) == 5
    assert None not in usages

    # A judge with only ``score`` still works and adds no usages.
    plain_fake = FakeOpenAI(script=[_reply(**c0), _reply(**c1)])
    plain = _service(monkeypatch, plain_fake, judge=FakeJudge({"Judgeone": 1}))
    captions2, _, usages2, _ = await plain.create_multi_caption_pair_from_analysis(ANALYSIS, SPECS)
    assert captions2 == c1
    assert len(usages2) == 2
