"""PUB-103 AC1-AC3: ``publisher_v2.services.caption_judge.CaptionJudge``.

The OpenAI client is injected (``CaptionJudge(client, model)``), so the shared
``FakeOpenAI`` from ``caption_pipeline_fakes`` is passed straight in: it records
every ``chat.completions.create`` call and replays a script of replies. No
``AsyncOpenAI`` is patched and nothing reaches the network.

Every caption, persona, voice-example and reason string below carries a marker
that occurs nowhere else in the repository, so a leak is a plain substring search.
"""

from __future__ import annotations

import dataclasses
import json
import logging

import pytest
from caption_pipeline_fakes import FakeCompletion, FakeOpenAI, fake_usage, system_text, user_text

from publisher_v2.core.exceptions import AIServiceError
from publisher_v2.core.models import AIUsage, ImageAnalysis

JUDGE_MODEL = "judge-model-zqx"

CAPTION = "QJCAPTIONMARK The rope end lies untrimmed on the boards while she waits."
PERSONA = "QJPERSONAMARK synthetic persona: a lighthouse keeper who photographs rope work"
VOICE = ["QJVOICEMARK1 the lamp did the work tonight.", "QJVOICEMARK2 one frame kept out of forty."]
REASON = "QJREASONMARK names the rope end and stays with the model"

DESCRIPTION = "QJDESCMARK a woman kneels on bare floorboards with hemp rope across her shoulders"
MOOD = "QJMOODMARK patient"
LIGHTING = "QJLIGHTMARK hard window light from the left"
DETAIL = "QJDETAILMARK a frayed rope end left deliberately untrimmed"


def _analysis() -> ImageAnalysis:
    """Set: description, mood, lighting, distinctive_detail. Unset: pose, background, composition, alt_text."""
    return ImageAnalysis(
        description=DESCRIPTION,
        mood=MOOD,
        lighting=LIGHTING,
        distinctive_detail=DETAIL,
    )


def _judge(fake: FakeOpenAI):  # noqa: ANN202 — the type lives in the module under test
    from publisher_v2.services.caption_judge import CaptionJudge

    return CaptionJudge(fake, JUDGE_MODEL)


# --- AC1: one call, rubric + persona in system, analysis + caption in user ------


async def test_judge_sends_rubric_persona_analysis_and_caption() -> None:
    from publisher_v2.services.caption_judge import JudgeVerdict

    fake = FakeOpenAI(script=[{"score": 4, "reason": REASON}])
    verdict = await _judge(fake).score(_analysis(), CAPTION, PERSONA, voice_examples=VOICE)

    assert dataclasses.is_dataclass(JudgeVerdict), "JudgeVerdict must be a dataclass"
    assert [f.name for f in dataclasses.fields(JudgeVerdict)] == ["score", "reason", "rule"]
    assert verdict == JudgeVerdict(score=4, reason=REASON)
    with pytest.raises(dataclasses.FrozenInstanceError):
        verdict.score = 5  # type: ignore[misc]

    assert len(fake.calls) == 1, f"expected exactly one chat completion, got {len(fake.calls)}"
    call = fake.calls[0]
    assert call.get("model") == JUDGE_MODEL
    assert call.get("response_format") == {"type": "json_object"}
    assert call.get("temperature") == 0
    roles = [dict(m).get("role") for m in call.get("messages", [])]
    assert roles.count("system") == 1 and roles.count("user") == 1, f"one system and one user message: {roles}"

    system = system_text(call)
    user = user_text(call)
    # The persona lives with the rubric, never with the caption.
    assert PERSONA in system, "the persona must be in the system message"
    assert CAPTION not in system, "the caption belongs in the user message"
    # The rubric: 1-5, and the five criteria.
    lowered = system.lower()
    assert "1" in system and "5" in system, "the rubric must state the 1-5 scale"
    for word in ("visible", "photographer", "viewer", "repeat", "persona"):
        assert word in lowered, f"the rubric must cover the {word!r} criterion"
    assert "publish" in lowered, "the rubric must anchor 5 as 'publish as is'"
    assert "unusable" in lowered, "the rubric must anchor 1 as 'unusable'"
    # Voice examples are what the persona criterion compares against.
    everything = system + "\n" + user
    for line in VOICE:
        assert line in everything, f"voice example {line[:12]!r} never reached the judge"

    # The user message: the set analysis fields and the caption; no unset field.
    assert CAPTION in user
    for value in (DESCRIPTION, MOOD, LIGHTING, DETAIL):
        assert value in user, f"set analysis field {value[:12]!r} missing from the user message"
    assert PERSONA not in user, "the persona belongs in the system message"
    user_lowered = user.lower()
    for unset in ("pose", "background", "composition", "alt_text"):
        assert unset not in user_lowered, f"unset analysis field {unset!r} must not be sent"


async def test_judge_sends_photo_when_given(caplog: pytest.LogCaptureFixture) -> None:
    """With ``image_url`` the user message carries the photo; the rubric hard-fails persona-rule breaks."""
    url = "https://example.invalid/QJURLMARK/photo.jpg"
    fake = FakeOpenAI(script=[{"score": 3, "reason": REASON}])
    with caplog.at_level(logging.DEBUG):
        await _judge(fake).score(_analysis(), CAPTION, PERSONA, voice_examples=VOICE, image_url=url)

    call = fake.calls[0]
    users = [dict(m) for m in call.get("messages", []) if dict(m).get("role") == "user"]
    assert len(users) == 1
    content = users[0]["content"]
    assert isinstance(content, list), "with a photo the user content is a list of parts"
    images = [dict(part) for part in content if dict(part).get("type") == "image_url"]
    assert len(images) == 1 and dict(images[0]["image_url"]).get("url") == url
    assert CAPTION in user_text(call) and DESCRIPTION in user_text(call)
    assert "QJURLMARK" not in caplog.text, "the photo URL must never be logged"

    # Persona rules are hard fails (owner decision 2026-12-03); a contradiction caps the score;
    # a quiet or hushed room is an invented sound; plain description is not marked down.
    rubric = system_text(call).lower()
    for phrase in (
        "fantas",
        "not visible",
        "photographer",
        "frame",
        "contradict",
        "hushed",
        "restrained",
        "her expression",
        "generic label",
    ):
        assert phrase in rubric, f"the rubric must cover {phrase!r}"

    # Without a photo the request is unchanged: plain string content.
    fake2 = FakeOpenAI(script=[{"score": 3, "reason": REASON}])
    await _judge(fake2).score(_analysis(), CAPTION, PERSONA)
    plain = [dict(m) for m in fake2.calls[0]["messages"] if dict(m).get("role") == "user"][0]
    assert isinstance(plain["content"], str)


async def test_judge_adapts_request_for_reasoning_model() -> None:
    """A reasoning judge model rejects ``temperature`` (measured live on gpt-6-luna, 2026-12-03).

    The request goes through the production adapter at effort "low": no temperature, JSON mode kept.
    """
    from publisher_v2.services.caption_judge import CaptionJudge

    fake = FakeOpenAI(script=[{"score": 4, "reason": REASON}])
    await CaptionJudge(fake, "gpt-6-luna").score(_analysis(), CAPTION, PERSONA, voice_examples=VOICE)

    call = fake.calls[0]
    assert "temperature" not in call, "reasoning models reject temperature at effort low"
    assert call.get("reasoning_effort") == "low"
    assert call.get("response_format") == {"type": "json_object"}
    assert call.get("model") == "gpt-6-luna"


# --- AC2: parsing ----------------------------------------------------------------


async def test_judge_parses_score_and_trims_reason() -> None:
    long_reason = "QJLONGREASON " + "x" * 600
    fake = FakeOpenAI(
        script=[
            {"score": 5.0, "reason": "whole-number float"},
            {"score": 1, "reason": long_reason},
            {"score": 3, "reason": "short"},
        ]
    )
    judge = _judge(fake)

    first = await judge.score(_analysis(), CAPTION, PERSONA)
    assert first.score == 5 and type(first.score) is int, f"5.0 must become the int 5, got {first.score!r}"
    assert first.reason == "whole-number float"

    second = await judge.score(_analysis(), CAPTION, PERSONA)
    assert second.score == 1
    assert len(second.reason) == 300, f"reason must be cut to 300 characters, got {len(second.reason)}"
    assert second.reason == long_reason[:300]

    third = await judge.score(_analysis(), CAPTION, PERSONA)
    assert (third.score, third.reason) == (3, "short")
    assert len(fake.calls) == 3


@pytest.mark.parametrize(
    "reply",
    [
        "QJLEAKREPLY this is not json at all",
        {"reason": "QJLEAKREPLY no score key"},
        {"score": 0, "reason": "QJLEAKREPLY below the scale"},
        {"score": 6, "reason": "QJLEAKREPLY above the scale"},
        {"score": 4.5, "reason": "QJLEAKREPLY not a whole number"},
        # An SDK error (bad key, rate limit, timeout) must surface as AIServiceError too,
        # without its message: the harness withholds only AIServiceError text.
        ConnectionError("QJLEAKREPLY Incorrect API key provided: sk-pro****MASK"),
    ],
    ids=["not-json", "no-score", "score-0", "score-6", "score-4.5", "sdk-error"],
)
async def test_judge_rejects_malformed_reply_without_echo(reply: object) -> None:
    fake = FakeOpenAI(script=[reply])
    with pytest.raises(AIServiceError) as excinfo:
        await _judge(fake).score(_analysis(), CAPTION, PERSONA)
    rendered = str(excinfo.value) + repr(excinfo.value) + repr(excinfo.value.args)
    err = excinfo.value
    assert err.__cause__ is None and (err.__context__ is None or err.__suppress_context__), "no chained error"
    assert "QJLEAKREPLY" not in rendered, "the error must not quote the reply text"
    assert len(fake.calls) == 1


async def test_judge_empty_caption_scores_one_without_call() -> None:
    from publisher_v2.services.caption_judge import JudgeVerdict

    fake = FakeOpenAI(script=[AssertionError("an empty caption must not reach OpenAI")])
    verdict = await _judge(fake).score(_analysis(), "", PERSONA, voice_examples=VOICE)
    assert isinstance(verdict, JudgeVerdict)
    assert (verdict.score, verdict.rule) == (1, "unusable")
    assert isinstance(verdict.reason, str)
    assert not fake.calls, "an empty caption must be scored without a call"


# --- AC3: logging ----------------------------------------------------------------


async def test_judge_logs_score_only(caplog: pytest.LogCaptureFixture) -> None:
    fake = FakeOpenAI(script=[{"score": 4, "reason": REASON}])
    with caplog.at_level(logging.DEBUG):
        verdict = await _judge(fake).score(_analysis(), CAPTION, PERSONA, voice_examples=VOICE)
    assert verdict.score == 4

    for marker in ("QJCAPTIONMARK", "QJPERSONAMARK", "QJVOICEMARK", "QJREASONMARK"):
        assert marker not in caplog.text, f"the log carries {marker}"

    scored = []
    for record in caplog.records:
        try:
            entry = json.loads(record.getMessage())
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("message") == "caption_judge_scored":
            scored.append(entry)
    assert len(scored) == 1, f"expected one caption_judge_scored line, got {len(scored)}"
    fields = set(scored[0]) - {"message", "timestamp"}
    assert fields == {"score", "rule", "model"}, f"caption_judge_scored must carry no text, got {fields}"
    assert scored[0]["score"] == 4
    assert scored[0]["model"] == JUDGE_MODEL


@pytest.mark.parametrize(
    ("reply", "rule"),
    [
        ({"score": 1, "rule": "invented_sound"}, "invented_sound"),
        ({"score": 1, "rule": "QJRULEMARK she waits"}, "unknown"),
        ({"score": 1, "rule": ["invented_sound"]}, "unknown"),
        ({"score": 1, "rule": "none"}, "unknown"),
        ({"score": 1}, "unknown"),
        ({"score": 2, "rule": "frame_word"}, None),
        ({"score": 4, "rule": "none"}, None),
    ],
)
async def test_verdict_names_the_broken_rule(
    reply: dict[str, object], rule: str | None, caplog: pytest.LogCaptureFixture
) -> None:
    """PUB-139 AC1/AC2: a name from the list, never other text from the reply."""
    fake = FakeOpenAI(script=[{"reason": REASON, **reply}])
    with caplog.at_level(logging.DEBUG):
        verdict = await _judge(fake).score(_analysis(), CAPTION, PERSONA)

    assert verdict.rule == rule
    assert "QJRULEMARK" not in caplog.text
    assert f'"rule": {json.dumps(rule)}' in caplog.text


def test_rubric_lists_every_rule_name() -> None:
    from publisher_v2.services.caption_judge import RUBRIC, RULES

    assert set(RULES) == {
        "invites_viewer", "invented_sound", "invented_detail", "photographer_acts", "frame_word", "unusable",
    }  # fmt: skip
    assert all(f'"{name}"' in RUBRIC for name in RULES)


# --- PUB-105 AC9: score_with_usage ---------------------------------------------


async def test_judge_score_with_usage_returns_verdict_and_usage() -> None:
    from publisher_v2.services.caption_judge import JudgeVerdict

    reply = json.dumps({"score": 4, "reason": REASON})

    def _metered() -> FakeCompletion:
        return FakeCompletion(reply, usage=fake_usage(total=77, prompt=50, completion=27), id="resp-judge-qzusage")

    expected = await _judge(FakeOpenAI(script=[_metered()])).score(_analysis(), CAPTION, PERSONA, voice_examples=VOICE)

    fake = FakeOpenAI(script=[_metered()])
    verdict, usage = await _judge(fake).score_with_usage(_analysis(), CAPTION, PERSONA, voice_examples=VOICE)
    assert verdict == expected == JudgeVerdict(score=4, reason=REASON), "same verdict as score()"
    assert usage == AIUsage(response_id="resp-judge-qzusage", total_tokens=77, prompt_tokens=50, completion_tokens=27)
    assert len(fake.calls) == 1, "one call, as score() makes"

    # A response without usage gives None.
    bare = FakeOpenAI(script=[{"score": 3, "reason": REASON}])
    verdict2, usage2 = await _judge(bare).score_with_usage(_analysis(), CAPTION, PERSONA)
    assert verdict2.score == 3
    assert usage2 is None

    # An empty caption scores 1 without a call and has no usage.
    silent = FakeOpenAI(script=[AssertionError("an empty caption must not reach OpenAI")])
    verdict3, usage3 = await _judge(silent).score_with_usage(_analysis(), "   ", PERSONA)
    assert verdict3.score == 1
    assert usage3 is None
    assert not silent.calls
