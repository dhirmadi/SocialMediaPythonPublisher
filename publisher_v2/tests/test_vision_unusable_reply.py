"""PUB-132 (#388): an unusable vision reply is a categorised failure, not an empty analysis.

A refused, filtered, truncated, blank or description-less vision reply used to parse as ``{}``
and come back as an ``ImageAnalysis`` with an empty description; no error was raised, so the
fallback pass never ran. These tests pin the reply guard in ``VisionAnalyzerOpenAI``, the
fallback pass that follows it, and the token usage carried on the error.

Mock boundary: the OpenAI client only (``FakeOpenAI`` via the ``fake_openai`` fixture).
``VisionAnalyzerOpenAI`` is the real code. Both image sizes are 0, so the image URL is sent as
is and nothing is downloaded.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from caption_pipeline_fakes import FakeCompletion, FakeOpenAI, fake_usage, openai_config

from publisher_v2.core.exceptions import AIServiceError
from publisher_v2.services.ai import VisionAnalyzerOpenAI

IMAGE_URL = "https://example.com/img.jpg"

# Model output that must never reach an exception message or a log record (AC8).
SENTINEL = "REPLY-SENTINEL-9c2e"

VALID = {
    "description": "test scene",
    "mood": "calm",
    "tags": ["t1"],
    "nsfw": False,
    "safety_labels": [],
}

FALLBACK_VALID = {**VALID, "description": "fallback scene"}

InstallFake = Callable[..., FakeOpenAI]


def _reply(
    content: str | None = None,
    *,
    refusal: str | None = None,
    finish_reason: str | None = "stop",
    tokens: int = 100,
) -> FakeCompletion:
    """One vision completion with ``tokens`` of usage (40 of them completion tokens)."""
    return FakeCompletion(
        content,
        refusal=refusal,
        finish_reason=finish_reason,
        usage=fake_usage(tokens, tokens - 40, 40),
        id=f"resp-{tokens}",
    )


def _refused(tokens: int = 100) -> FakeCompletion:
    return _reply(None, refusal=f"I'm sorry, I can't help with that. {SENTINEL}", tokens=tokens)


# Every unusable reply of AC1-AC6, each carrying the sentinel wherever the shape has room for model text.
UNUSABLE: list[Any] = [
    pytest.param("refusal", _refused(), id="refusal"),
    pytest.param("content_filter", _reply(SENTINEL, finish_reason="content_filter"), id="content_filter"),
    pytest.param("length", _reply(f'{{"description": "{SENTINEL}', finish_reason="length"), id="length"),
    pytest.param("empty_reply", _reply("   "), id="empty_reply"),
    pytest.param("empty_description", _reply(json.dumps(SENTINEL)), id="empty_description"),
    pytest.param("json_decode_error", _reply(f"Here is the analysis: {SENTINEL}"), id="json_decode_error"),
]


@pytest.fixture(autouse=True)
def _no_retry_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tenacity waits return 0 so a retried call never sleeps."""
    import tenacity.wait

    monkeypatch.setattr(tenacity.wait.wait_exponential, "__call__", lambda self, retry_state: 0.0)


def _analyzer(
    fake_openai: InstallFake, script: list[Any], *, fallback: bool
) -> tuple[VisionAnalyzerOpenAI, FakeOpenAI]:
    """A real analyzer over a scripted OpenAI fake; ``fallback`` turns the PUB-041 fallback pass on or off."""
    fake = fake_openai(script=script)
    cfg = openai_config(vision_max_dimension=0, vision_fallback_enabled=fallback, vision_fallback_max_dimension=0)
    return VisionAnalyzerOpenAI(cfg), fake


async def _vision_reply_error(call: Awaitable[Any]) -> AIServiceError:
    """Await ``call``; it must raise ``VisionReplyError`` (an ``AIServiceError`` with a ``category``)."""
    with pytest.raises(AIServiceError) as info:
        await call
    from publisher_v2.core.exceptions import VisionReplyError

    assert isinstance(info.value, VisionReplyError), f"expected VisionReplyError, got {type(info.value).__name__}"
    return info.value


async def _assert_unusable(fake_openai: InstallFake, reply: FakeCompletion, category: str) -> None:
    """With the fallback off, ``reply`` fails the analysis with ``category`` after exactly one call."""
    analyzer, fake = _analyzer(fake_openai, [reply], fallback=False)
    exc = await _vision_reply_error(analyzer.analyze(IMAGE_URL))
    assert exc.category == category
    assert len(fake.calls) == 1, "an unusable reply goes straight to the fallback pass; no same-size re-ask"


def _rendered(record: logging.LogRecord) -> str:
    """Everything a log record carries: message, args, extras and any traceback."""
    text = record.getMessage() + repr(record.__dict__)
    if record.exc_info:
        text += logging.Formatter().formatException(record.exc_info)
    return text


# --- reply guard: AC1-AC7, AC10 ------------------------------------------------------------------


async def test_refusal_raises_refusal_category_after_one_call(fake_openai: InstallFake) -> None:
    """AC1: a non-blank ``message.refusal`` raises ``refusal`` after one call."""
    await _assert_unusable(fake_openai, _reply(None, refusal="I'm sorry, I can't help with that."), "refusal")


async def test_content_filter_raises_after_one_call(fake_openai: InstallFake) -> None:
    """AC2: ``finish_reason == "content_filter"`` raises ``content_filter`` after one call."""
    await _assert_unusable(fake_openai, _reply(None, finish_reason="content_filter"), "content_filter")


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("", id="empty"),
        pytest.param('{"description": "A woman kneels on a bare wooden fl', id="truncated_json"),
        pytest.param(json.dumps(VALID), id="complete_json"),
    ],
)
async def test_length_finish_raises_length_whatever_the_content(fake_openai: InstallFake, content: str) -> None:
    """AC3: ``finish_reason == "length"`` raises ``length`` after one call, even over complete JSON."""
    await _assert_unusable(fake_openai, _reply(content, finish_reason="length"), "length")


async def test_no_choices_raises_empty_reply(fake_openai: InstallFake) -> None:
    reply = _reply(None)
    reply.choices.clear()
    await _assert_unusable(fake_openai, reply, "empty_reply")


@pytest.mark.parametrize("blank", [None, "", "  "], ids=["none", "empty", "whitespace"])
async def test_blank_content_raises_empty_reply(fake_openai: InstallFake, blank: str | None) -> None:
    """AC4: no content, no refusal and ``finish_reason`` ``stop`` raises ``empty_reply`` after one call."""
    await _assert_unusable(fake_openai, _reply(blank), "empty_reply")


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param([], id="array"),
        pytest.param(None, id="null"),
        pytest.param("x", id="string"),
        pytest.param({}, id="empty_object"),
        pytest.param({"mood": "calm", "tags": ["t1"]}, id="missing_description"),
        pytest.param({"description": None, "mood": None}, id="null_description"),
        pytest.param({"description": "", "mood": "calm"}, id="empty_description"),
        pytest.param({"description": "   ", "mood": "calm"}, id="blank_description"),
    ],
)
async def test_reply_without_description_raises_empty_description(fake_openai: InstallFake, payload: Any) -> None:
    """AC5: JSON that is not an object, or an object without a non-blank description, raises ``empty_description``."""
    await _assert_unusable(fake_openai, _reply(json.dumps(payload)), "empty_description")


async def test_non_json_twice_raises_json_decode_error_after_two_calls(fake_openai: InstallFake) -> None:
    """AC6: non-JSON on the first call and on the PUB-051 AC8 re-ask raises ``json_decode_error`` after two calls."""
    analyzer, fake = _analyzer(fake_openai, [_reply("not json at all"), _reply("still not json")], fallback=False)

    exc = await _vision_reply_error(analyzer.analyze(IMAGE_URL))

    assert exc.category == "json_decode_error"
    assert str(exc) == "Vision returned non-JSON response"
    assert len(fake.calls) == 2


async def test_null_mood_becomes_empty_string_not_none_text(fake_openai: InstallFake) -> None:
    """AC7: a null mood is ``""``, not the text ``"None"``; the description is stripped."""
    analyzer, _fake = _analyzer(
        fake_openai, [_reply(json.dumps({**VALID, "description": "  d  ", "mood": None}))], fallback=False
    )

    analysis, _usage = await analyzer.analyze(IMAGE_URL)

    assert analysis.mood == ""
    assert analysis.description == "d"


async def test_reply_without_refusal_or_finish_reason_attributes_still_parses(fake_openai: InstallFake) -> None:
    """AC10: a reply shaped like the older test doubles (no ``refusal``, no ``finish_reason``) still parses."""
    reply = _reply(json.dumps(VALID))
    delattr(reply.choices[0].message, "refusal")
    delattr(reply.choices[0], "finish_reason")
    analyzer, fake = _analyzer(fake_openai, [reply], fallback=False)

    analysis, usage = await analyzer.analyze(IMAGE_URL)

    assert analysis.description == "test scene"
    assert analysis.mood == "calm"
    assert usage is not None and usage.total_tokens == 100
    assert len(fake.calls) == 1


# --- no model output in errors or logs: AC8 --------------------------------------------------------


@pytest.mark.parametrize(("category", "reply"), UNUSABLE)
async def test_refusal_text_never_reaches_error_or_logs(
    fake_openai: InstallFake, caplog: pytest.LogCaptureFixture, category: str, reply: FakeCompletion
) -> None:
    """AC8: the reply's text (refusal or content) is in neither the error nor any log record, on both passes.

    No message from the guard says "not found", which the web layer would turn into a 404.
    """
    caplog.set_level(logging.DEBUG)
    analyzer, fake = _analyzer(fake_openai, [reply], fallback=True)

    exc = await _vision_reply_error(analyzer.analyze(IMAGE_URL))

    assert exc.category == category
    assert len(fake.calls) >= 2, "the fallback pass must have run"
    assert SENTINEL not in str(exc)
    assert "not found" not in str(exc).lower()
    leaks = [r.name for r in caplog.records if SENTINEL in _rendered(r)]
    assert not leaks, f"reply text logged by {leaks}"


# --- telemetry: AC9 ---------------------------------------------------------------------------------


@pytest.mark.parametrize(("category", "reply"), UNUSABLE)
async def test_vision_analysis_event_logs_category_as_error_type(
    fake_openai: InstallFake, caplog: pytest.LogCaptureFixture, category: str, reply: FakeCompletion
) -> None:
    """AC9: the ``vision_analysis`` event of a failed attempt has ``ok=False`` and ``error_type`` = the category."""
    caplog.set_level(logging.INFO, logger="publisher_v2.ai.vision")
    analyzer, _fake = _analyzer(fake_openai, [reply], fallback=False)

    with pytest.raises(AIServiceError):
        await analyzer.analyze(IMAGE_URL)

    events = [json.loads(r.getMessage()) for r in caplog.records if r.name == "publisher_v2.ai.vision"]
    vision = [e for e in events if e.get("event") == "vision_analysis"]
    assert len(vision) == 1, vision
    assert vision[0]["ok"] is False
    assert vision[0]["error_type"] == category


# --- fallback pass and usage: AC11-AC14 ------------------------------------------------------------


async def test_no_choices_runs_the_fallback_pass(fake_openai: InstallFake) -> None:
    """A primary reply without choices still gets the fallback pass, and its tokens are counted."""
    empty = _reply(None, tokens=100)
    empty.choices.clear()
    analyzer, fake = _analyzer(fake_openai, [empty, _reply(json.dumps(FALLBACK_VALID), tokens=30)], fallback=True)

    analysis, usage = await analyzer.analyze(IMAGE_URL)

    assert analysis.description == FALLBACK_VALID["description"]
    assert len(fake.calls) == 2
    assert usage is not None and usage.total_tokens == 130


async def test_fallback_success_adds_refused_primary_usage(fake_openai: InstallFake) -> None:
    """AC11: a refused primary (300) then a valid fallback (200) returns the fallback analysis and 500 tokens."""
    analyzer, fake = _analyzer(
        fake_openai, [_refused(300), _reply(json.dumps(FALLBACK_VALID), tokens=200)], fallback=True
    )

    analysis, usage = await analyzer.analyze(IMAGE_URL)

    assert analysis.description == "fallback scene"
    assert usage is not None
    assert usage.total_tokens == 500
    assert len(fake.calls) == 2


@pytest.mark.parametrize(
    ("fallback_reply", "fallback_category"),
    [
        pytest.param(_refused(200), "refusal", id="both_refused"),
        pytest.param(
            _reply(None, finish_reason="content_filter", tokens=200), "content_filter", id="fallback_filtered"
        ),
    ],
)
async def test_both_passes_refused_error_carries_combined_usage(
    fake_openai: InstallFake, fallback_reply: FakeCompletion, fallback_category: str
) -> None:
    """AC12: both passes fail (300 + 200): the error carries 500 tokens and the fallback's category."""
    analyzer, fake = _analyzer(fake_openai, [_refused(300), fallback_reply], fallback=True)

    exc = await _vision_reply_error(analyzer.analyze(IMAGE_URL))

    assert exc.category == fallback_category
    assert exc.usage is not None
    assert exc.usage.total_tokens == 500
    assert len(fake.calls) == 2


async def test_fallback_disabled_error_carries_primary_usage(fake_openai: InstallFake) -> None:
    """AC13: with the fallback off, a refused primary (300) raises with 300 tokens of usage."""
    analyzer, fake = _analyzer(fake_openai, [_refused(300)], fallback=False)

    exc = await _vision_reply_error(analyzer.analyze(IMAGE_URL))

    assert exc.category == "refusal"
    assert exc.usage is not None
    assert exc.usage.total_tokens == 300
    assert len(fake.calls) == 1


async def test_fallback_plain_error_keeps_primary_usage(fake_openai: InstallFake) -> None:
    """AC14: a refused primary (300) then a fallback failing with a non-retryable error: 300 tokens on the error."""
    analyzer, fake = _analyzer(
        fake_openai, [_refused(300), RuntimeError("upstream rejected the request")], fallback=True
    )

    with pytest.raises(AIServiceError) as info:
        await analyzer.analyze(IMAGE_URL)

    assert info.value.usage is not None
    assert info.value.usage.total_tokens == 300
    assert len(fake.calls) == 2, "a non-retryable fallback error is not retried"


async def test_analysis_build_error_still_carries_usage(fake_openai: InstallFake) -> None:
    """AC24: a described reply whose other fields cannot be built (``"tags": 5``) raises with that call's usage."""
    analyzer, fake = _analyzer(
        fake_openai, [_reply(json.dumps({"description": "x", "tags": 5}), tokens=250)], fallback=False
    )

    with pytest.raises(AIServiceError) as info:
        await analyzer.analyze(IMAGE_URL)

    assert info.value.usage is not None, "the failed call's tokens must travel on the error"
    assert info.value.usage.total_tokens == 250
    assert len(fake.calls) == 1
