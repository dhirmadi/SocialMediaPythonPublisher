"""PUB-058 part A: the similarity gate, the single-platform SD path and the no-hash selection are gone.

A caption close to an earlier one costs one generation call, not two, and ``caption_similarity``
describes the captions that are returned. The source checks keep the removed names from returning.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

import pytest
from caption_pipeline_fakes import UNTHROTTLED, BaseDummyAnalyzer

from publisher_v2.config.static_loader import get_static_config
from publisher_v2.core.models import CaptionSpec, ImageAnalysis
from publisher_v2.services.ai import AIService
from publisher_v2.services.caption_judge import JudgeVerdict
from publisher_v2.utils.captions import trigram_jaccard

SRC = Path(__file__).resolve().parents[1] / "src" / "publisher_v2"
SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"

PAST = "soft rope steady hands and a gaze that does not flinch tonight"
NEAR_COPY = "soft rope steady hands and a gaze that does not flinch again"
FRESH = "morning light settles on the studio floor"
ANALYSIS = ImageAnalysis(description="d", mood="m", tags=["t"])
SPECS = {
    "email": CaptionSpec(platform="email", style="s", hashtags="", max_length=240),
    "telegram": CaptionSpec(platform="telegram", style="s", hashtags="", max_length=4096),
}


class _Generator:
    """Answers each call with the next scripted text, for every platform."""

    model = "gpt-test"
    system_prompt = "persona"

    def __init__(self, *texts: str) -> None:
        self._texts = list(texts)
        self.calls = 0

    async def generate_multi(self, analysis: Any, specs: Any, **_kwargs: Any) -> tuple[dict[str, str], None]:
        text = self._texts[min(self.calls, len(self._texts) - 1)]
        self.calls += 1
        return dict.fromkeys(specs, text), None


class _PassingJudge:
    async def score(self, *_args: Any, **_kwargs: Any) -> JudgeVerdict:
        return JudgeVerdict(score=3, reason="ok")


def _service(generator: _Generator) -> AIService:
    return AIService(BaseDummyAnalyzer(), generator, settings=UNTHROTTLED, judge=_PassingJudge())  # type: ignore[arg-type]


def _similarity_events(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    payloads = [json.loads(r.getMessage()) for r in caplog.records if r.getMessage().startswith("{")]
    return [p for p in payloads if p["message"] == "caption_similarity"]


async def test_a_caption_close_to_history_costs_one_generation(caplog: pytest.LogCaptureFixture) -> None:
    """AC1: the near copy is returned as written; its score is logged and nothing is generated again."""
    caplog.set_level(logging.INFO, logger="publisher_v2.services.ai")
    generator = _Generator(NEAR_COPY, FRESH)

    captions, _sd, _usages, angles = await _service(generator).create_multi_caption_pair_from_analysis(
        ANALYSIS, SPECS, history={"email": [PAST]}
    )

    assert generator.calls == 1
    assert captions == dict.fromkeys(SPECS, NEAR_COPY)
    assert set(angles) == set(SPECS)
    events = {e["platform"]: e for e in _similarity_events(caplog)}
    assert events["email"]["max_similarity"] == round(trigram_jaccard(NEAR_COPY, PAST), 3) > 0.45
    assert events["email"]["history_size"] == 1
    assert (events["telegram"]["max_similarity"], events["telegram"]["history_size"]) == (0.0, 0)


@pytest.mark.parametrize("history", [None, {}])
async def test_similarity_is_logged_without_any_history(
    caplog: pytest.LogCaptureFixture, history: dict[str, list[str]] | None
) -> None:
    """AC1, #144: dashboards get a value on every run, also for a tenant without history."""
    caplog.set_level(logging.INFO, logger="publisher_v2.services.ai")
    await _service(_Generator(FRESH)).create_multi_caption_pair_from_analysis(ANALYSIS, SPECS, history=history)
    events = _similarity_events(caplog)
    assert [(e["platform"], e["max_similarity"], e["history_size"]) for e in events] == [(p, 0.0, 0) for p in SPECS]


async def test_similarity_is_logged_once_per_platform_for_the_returned_captions(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """AC1: with three drafts there is one line per platform, about the chosen draft."""
    monkeypatch.setattr(get_static_config().service_limits.ai, "caption_candidates", 3)
    caplog.set_level(logging.INFO, logger="publisher_v2.services.ai")
    generator = _Generator(NEAR_COPY, FRESH, NEAR_COPY)

    captions, *_ = await _service(generator).create_multi_caption_pair_from_analysis(
        ANALYSIS, SPECS, history={"email": [PAST], "telegram": [PAST]}
    )

    assert generator.calls == 3
    assert captions == dict.fromkeys(SPECS, FRESH), "the draft furthest from history is chosen"
    events = _similarity_events(caplog)
    assert sorted(e["platform"] for e in events) == sorted(SPECS)
    assert {e["max_similarity"] for e in events} == {0.0}
    assert not any("regenerated" in e for e in events)


_REMOVED_NAMES = (
    "CAPTION_SIMILARITY_THRESHOLD",
    "_apply_similarity_gate",
    "diversity_clause",
    "caption_similarity_regen_failed",
    "excluded_directives",
    "supports_content_hashing",
    "generate_with_sd",
    "create_caption_pair_from_analysis",
    "SD_LONG_TEMPERATURE",
    "SHORT_LIMIT_MAX_TOKENS_SINGLE_SD",
)


@pytest.mark.parametrize("name", _REMOVED_NAMES)
def test_removed_names_are_absent_from_source(name: str) -> None:
    """AC2: nothing in ``src`` or ``scripts`` names the removed code."""
    files = [p for root in (SRC, SCRIPTS) for suffix in ("*.py", "*.yaml") for p in root.rglob(suffix)]
    assert files
    assert [str(p) for p in files if re.search(rf"\b{name}\b", p.read_text(encoding="utf-8"))] == []


def test_no_capability_probe_on_the_ai_service_or_generator() -> None:
    """AC2: both always have the multi-platform method, so nothing asks."""
    probe = re.compile(r"hasattr\((?:\w+\.)*(?:ai|ai_service|generator),")
    files = [p for root in (SRC, SCRIPTS) for p in root.rglob("*.py")]
    assert [str(p) for p in files if probe.search(p.read_text(encoding="utf-8"))] == []


def test_the_live_run_condition_is_written_once() -> None:
    """AC3: ``not debug and not dry_publish and not preview_mode`` has one definition in the workflow."""
    text = (SRC / "core" / "workflow.py").read_text(encoding="utf-8")
    assert len(re.findall(r"not self\.config\.content\.debug", text)) == 1
