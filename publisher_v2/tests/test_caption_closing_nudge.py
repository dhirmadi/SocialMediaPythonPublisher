"""PUB-094 AC3-AC7: the history-driven closing line in ``build_platform_block``.

When a platform has a free closing (``spec.closing == "any"``) and the three most
recent captions in its history (most-recent-first) all end with a question, the
platform block asks for a plain statement instead. ``AIService.create_multi_caption_
pair_from_analysis`` logs one ``caption_closing_nudge`` event per call naming the
platforms that got the line.

Only the OpenAI boundary is faked (a stand-in caption generator); ``build_platform_block``
and ``AIService`` are the real code.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest
from caption_pipeline_fakes import stub_ai_service

from publisher_v2.core.models import CaptionSpec, ImageAnalysis
from publisher_v2.services.ai import build_platform_block

CLOSING_LINE = "   Recent captions all ended with a question. End this one with a plain statement."
EVENT = "caption_closing_nudge"

QUESTIONS = [
    "Rope across the shoulders, breath held. Would you stay this long?",
    "The lamp burned low by the window. Can you feel the quiet? \U0001f525",
    "Knots first, then nothing at all. Where would you start? #shibari",
]
STATEMENTS = [
    "Cold floorboards and a warm wrist under the jute.",
    "The last wrap settled and the room went still.",
    "Morning light found the frayed rope end first.",
]


def _spec(closing: str = "any", platform: str = "telegram") -> CaptionSpec:
    return CaptionSpec(platform=platform, style="warm, first person", hashtags="", max_length=4096, closing=closing)


def _lines(block: str) -> list[str]:
    return block.split("\n")


def _index_starting(lines: list[str], prefix: str) -> int:
    matches = [i for i, line in enumerate(lines) if line.startswith(prefix)]
    assert len(matches) == 1, lines
    return matches[0]


# --- AC3 ----------------------------------------------------------------------------


def test_platform_block_asks_for_statement_after_three_questions() -> None:
    """Three question endings in a row: the line appears exactly once, after ``Angle:`` when a
    directive is given, otherwise immediately before ``Recent openings to avoid:``."""
    with_directive = _lines(
        build_platform_block(1, "telegram", _spec(), platform_history=list(QUESTIONS), directive="Write about light.")
    )
    assert with_directive.count(CLOSING_LINE) == 1, with_directive
    angle = _index_starting(with_directive, "   Angle: ")
    assert with_directive[angle + 1] == CLOSING_LINE, with_directive

    without_directive = _lines(build_platform_block(1, "telegram", _spec(), platform_history=list(QUESTIONS)))
    assert without_directive.count(CLOSING_LINE) == 1, without_directive
    openings = _index_starting(without_directive, "   Recent openings to avoid: ")
    assert without_directive[openings - 1] == CLOSING_LINE, without_directive


# --- AC4 ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("closing", "history"),
    [
        pytest.param("any", [], id="no-history"),
        pytest.param("any", None, id="history-none"),
        pytest.param("any", QUESTIONS[:2], id="two-questions-only"),
        pytest.param("any", [QUESTIONS[0], QUESTIONS[1], STATEMENTS[0]], id="third-is-statement"),
        pytest.param("any", [STATEMENTS[0], QUESTIONS[0], QUESTIONS[1]], id="newest-is-statement"),
        pytest.param("question", list(QUESTIONS), id="closing-question"),
        pytest.param("statement", list(QUESTIONS), id="closing-statement"),
    ],
)
def test_platform_block_omits_closing_line_otherwise(closing: str, history: list[str] | None) -> None:
    """Fewer than 3 captions, a non-question among the 3, or a mandated closing: no line."""
    for directive in (None, "Write about light."):
        block = build_platform_block(1, "telegram", _spec(closing), platform_history=history, directive=directive)
        assert CLOSING_LINE not in _lines(block), block
        assert "Recent captions all ended with a question" not in block, block


# --- AC5 ----------------------------------------------------------------------------


def test_closing_line_uses_three_most_recent_captions() -> None:
    """History is most-recent-first; only ``platform_history[:3]`` decides."""
    newest_questions = list(QUESTIONS) + list(STATEMENTS)
    block = build_platform_block(1, "telegram", _spec(), platform_history=newest_questions)
    assert _lines(block).count(CLOSING_LINE) == 1, block

    newest_include_statement = [QUESTIONS[0], STATEMENTS[0], QUESTIONS[1], QUESTIONS[2], QUESTIONS[0], QUESTIONS[1]]
    block = build_platform_block(1, "telegram", _spec(), platform_history=newest_include_statement)
    assert CLOSING_LINE not in _lines(block), block

    # Older questions don't count once the newest three are mixed.
    older_questions = list(STATEMENTS) + list(QUESTIONS)
    block = build_platform_block(1, "telegram", _spec(), platform_history=older_questions)
    assert CLOSING_LINE not in _lines(block), block


# --- AC6 ----------------------------------------------------------------------------


class _RecordingGenerator:
    """Stands in for the OpenAI caption generator (the mock boundary).

    ``first`` is the caption set returned on the first call; later calls return
    fresh, history-disjoint captions. Returning a history caption verbatim on
    the first call forces the #82 similarity-gate retry.
    """

    sd_caption_enabled = False
    sd_caption_single_call_enabled = False

    def __init__(self, first: dict[str, str] | None = None) -> None:
        self.calls = 0
        self._first = first

    async def generate_multi(self, analysis: ImageAnalysis, specs: dict[str, CaptionSpec], **kwargs: Any):
        self.calls += 1
        if self.calls == 1 and self._first is not None:
            return {p: self._first.get(p, f"Fresh {p} draft one.") for p in specs}, None
        return {p: f"Saffron kettle {p} draft number {self.calls}, nothing borrowed." for p in specs}, None


def _analysis() -> ImageAnalysis:
    return ImageAnalysis(description="A kneeling figure in rope by a window", mood="calm", tags=["rope", "light"])


def _nudge_events(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for record in caplog.records:
        try:
            payload = json.loads(record.getMessage())
        except (ValueError, TypeError):
            continue
        if isinstance(payload, dict) and payload.get("message") == EVENT:
            assert record.levelno == logging.INFO
            events.append(payload)
    return events


async def test_caption_log_reports_closing_nudge_platforms(caplog: pytest.LogCaptureFixture) -> None:
    """One INFO ``caption_closing_nudge`` per call, ``platforms`` sorted, no caption text."""
    caplog.set_level(logging.INFO)
    specs = {"telegram": _spec(platform="telegram"), "email": _spec(platform="email")}

    # Only telegram's 3 newest all end with a question.
    history = {"telegram": list(QUESTIONS), "email": [STATEMENTS[0], QUESTIONS[0], QUESTIONS[1]]}
    service = stub_ai_service(generator=_RecordingGenerator())
    await service.create_multi_caption_pair_from_analysis(_analysis(), specs, history=history)

    events = _nudge_events(caplog)
    assert len(events) == 1, caplog.text
    assert events[0]["platforms"] == ["telegram"]
    raw = json.dumps(events[0])
    for caption in [*QUESTIONS, *STATEMENTS]:
        assert caption not in raw
        assert caption.split(".")[0] not in raw

    # None qualify: the event is still logged, with an empty list.
    caplog.clear()
    history = {"telegram": list(STATEMENTS), "email": [QUESTIONS[0], STATEMENTS[1], QUESTIONS[1]]}
    service = stub_ai_service(generator=_RecordingGenerator())
    await service.create_multi_caption_pair_from_analysis(_analysis(), specs, history=history)

    events = _nudge_events(caplog)
    assert len(events) == 1, caplog.text
    assert events[0]["platforms"] == []

    # Both qualify, and a similarity-gate retry happens: still one event, platforms sorted.
    caplog.clear()
    history = {"telegram": list(QUESTIONS), "email": list(QUESTIONS)}
    generator = _RecordingGenerator(first={"telegram": QUESTIONS[0], "email": QUESTIONS[1]})
    service = stub_ai_service(generator=generator)
    await service.create_multi_caption_pair_from_analysis(_analysis(), specs, history=history)

    assert generator.calls == 2, "the first draft copies history, so the similarity gate must retry once"
    events = _nudge_events(caplog)
    assert len(events) == 1, caplog.text
    assert events[0]["platforms"] == ["email", "telegram"]


# --- AC7 ----------------------------------------------------------------------------


def test_prompt_unchanged_when_endings_already_vary() -> None:
    """Mixed endings: the block is byte-for-byte what it was before PUB-094.

    The literal was captured from the pre-PUB-094 ``build_platform_block`` on 2026-11-29;
    this test passes before and after the change and pins that nothing else moved.
    """
    spec = CaptionSpec(platform="telegram", style="warm, first person", hashtags="", max_length=4096, closing="any")
    history = [
        "Rope first, then the quiet settles in.",
        "Would you hold still this long?",
        "The lamp stayed on all night.",
    ]

    block = build_platform_block(1, "telegram", spec, platform_history=history, directive="Write about the light.")

    expected = (
        "1. telegram: warm, first person. No hashtags.\n"
        "   Angle: Write about the light.\n"
        '   Recent openings to avoid: "Rope first, then the quiet settles"; "Would you hold still this long?"\n'
        # PUB-099 AC1: the endings line is the only addition since this literal was captured.
        '   Recent endings to avoid: "first, then the quiet settles in."; "Would you hold still this long?"'
    )
    assert block == expected
