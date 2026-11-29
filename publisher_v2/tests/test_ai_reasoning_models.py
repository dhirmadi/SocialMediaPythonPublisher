"""PUB-095: request shape for reasoning models (gpt-6-luna replaces gpt-4o-mini on 2027-01-14).

Measured live on 2026-11-29: luna rejects ``max_tokens``; at effort ``low`` it rejects
``temperature`` and both penalties; at effort ``none`` the penalties return a 500.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from caption_pipeline_fakes import default_vision_payload, openai_config

from publisher_v2.core.models import CaptionSpec, ImageAnalysis
from publisher_v2.services.ai import (
    CONDENSE_TEMPERATURE,
    DEFAULT_CAPTION_TEMPERATURE,
    REASONING_TOKEN_HEADROOM,
    SHORT_LIMIT_MAX_TOKENS_SINGLE,
    SHORT_LIMIT_MAX_TOKENS_SINGLE_SD,
    SHORT_LIMIT_TEMPERATURE,
    CaptionGeneratorOpenAI,
    VisionAnalyzerOpenAI,
    _is_reasoning_model,
    _multi_call_max_tokens,
)

LUNA = "gpt-6-luna"
PENALTIES = ("frequency_penalty", "presence_penalty")


def _analysis() -> ImageAnalysis:
    return ImageAnalysis(description="Rope across her shoulder by a window", mood="calm", tags=["rope"])


def _email() -> CaptionSpec:
    return CaptionSpec(platform="email", style="intimate", hashtags="", max_length=240)


def _telegram() -> CaptionSpec:
    return CaptionSpec(platform="telegram", style="conversational", hashtags="", max_length=4096)


def _no_penalties(call: dict[str, Any]) -> None:
    for key in PENALTIES:
        assert key not in call, key


# ---------- AC8: prefix detection ----------


@pytest.mark.parametrize("model", ["gpt-5", "gpt-5-mini", LUNA, "gpt-6.1-sol", "o1-mini", "o3", "o4-mini"])
def test_reasoning_models_detected(model: str) -> None:
    assert _is_reasoning_model(model)


@pytest.mark.parametrize("model", ["gpt-4o-mini", "gpt-4.1", "gpt-4o", "gpt-4.1-mini", "gpt-5-chat-latest", ""])
def test_non_reasoning_models_not_detected(model: str) -> None:
    assert not _is_reasoning_model(model)


# ---------- AC1: vision ----------


async def test_vision_on_luna_uses_low_effort_and_completion_cap(fake_openai) -> None:
    fake = fake_openai(script=[default_vision_payload(1, {})])
    analyzer = VisionAnalyzerOpenAI(openai_config(vision_model=LUNA))
    await analyzer.analyze("http://tmp-url")
    call = fake.calls[0]
    assert call["reasoning_effort"] == "low"
    assert REASONING_TOKEN_HEADROOM == 2048
    assert call["max_completion_tokens"] == analyzer.max_completion_tokens + 2048
    assert call["response_format"] == {"type": "json_object"}
    assert "max_tokens" not in call
    assert "temperature" not in call


# ---------- AC2: generate_multi ----------


async def test_generate_multi_on_luna_uses_none_effort_keeps_temperature(fake_openai) -> None:
    specs = {"telegram": _telegram(), "email": _email()}
    fake = fake_openai(script=[json.dumps({"telegram": "Rope by the window.", "email": "Rope by the window."})])
    gen = CaptionGeneratorOpenAI(openai_config(caption_model=LUNA))
    await gen.generate_multi(_analysis(), specs)
    call = fake.calls[0]
    assert call["reasoning_effort"] == "none"
    assert call["temperature"] == DEFAULT_CAPTION_TEMPERATURE
    assert call["max_completion_tokens"] == _multi_call_max_tokens(specs)
    assert call["response_format"] == {"type": "json_object"}
    assert "max_tokens" not in call
    _no_penalties(call)


# ---------- AC3: generate (single platform) ----------


@pytest.mark.parametrize("model", [LUNA, "gpt-6-sol", "gpt-6.1-terra"])
async def test_generate_email_on_effort_none_models(fake_openai, model: str) -> None:
    fake = fake_openai(script=["Rope by the window."])
    gen = CaptionGeneratorOpenAI(openai_config(caption_model=model))
    await gen.generate(_analysis(), _email())
    call = fake.calls[0]
    assert call["reasoning_effort"] == "none"
    assert call["max_completion_tokens"] == SHORT_LIMIT_MAX_TOKENS_SINGLE
    assert call["temperature"] == SHORT_LIMIT_TEMPERATURE
    assert "max_tokens" not in call
    _no_penalties(call)


# ---------- AC4: generate_with_sd follows sd_caption_model ----------


async def test_generate_with_sd_on_luna(fake_openai) -> None:
    fake = fake_openai(script=[json.dumps({"caption": "Rope by the window.", "sd_caption": "rope, window light"})])
    gen = CaptionGeneratorOpenAI(openai_config(caption_model="gpt-4o-mini", sd_caption_model=LUNA))
    await gen.generate_with_sd(_analysis(), _email())
    call = fake.calls[0]
    assert call["model"] == LUNA
    assert call["reasoning_effort"] == "none"
    assert call["max_completion_tokens"] == SHORT_LIMIT_MAX_TOKENS_SINGLE_SD
    assert "max_tokens" not in call
    _no_penalties(call)


# ---------- AC5: condense pass ----------


async def test_condense_on_luna(fake_openai) -> None:
    fake = fake_openai(script=["word " * 70, "Rope by the window."])
    gen = CaptionGeneratorOpenAI(openai_config(caption_model=LUNA))
    caption, _ = await gen.generate(_analysis(), _email())
    assert caption == "Rope by the window."
    condense = fake.calls[1]
    assert condense["reasoning_effort"] == "none"
    assert condense["max_completion_tokens"] == SHORT_LIMIT_MAX_TOKENS_SINGLE
    assert condense["temperature"] == CONDENSE_TEMPERATURE
    assert "max_tokens" not in condense


# ---------- AC6: reasoning model without "none" support ----------


@pytest.mark.parametrize("model", ["gpt-6.1-sol", "o3"])
async def test_caption_on_model_without_none_effort_uses_low(fake_openai, model: str) -> None:
    fake = fake_openai(script=["Rope by the window."])
    gen = CaptionGeneratorOpenAI(openai_config(caption_model=model))
    await gen.generate(_analysis(), _email())
    call = fake.calls[0]
    assert call["reasoning_effort"] == "low"
    assert call["max_completion_tokens"] == SHORT_LIMIT_MAX_TOKENS_SINGLE + 2048
    assert "temperature" not in call
    assert "max_tokens" not in call
    _no_penalties(call)


async def test_uncapped_call_stays_uncapped_on_reasoning_model(fake_openai) -> None:
    fake = fake_openai(script=["Rope by the window."])
    gen = CaptionGeneratorOpenAI(openai_config(caption_model="gpt-6.1-sol"))
    await gen.generate(_analysis(), _telegram())
    call = fake.calls[0]
    assert "max_completion_tokens" not in call
    assert "max_tokens" not in call


# ---------- AC7: non-reasoning models unchanged ----------


async def test_gpt_4o_mini_requests_unchanged(fake_openai) -> None:
    specs = {"telegram": _telegram(), "email": _email()}
    fake = fake_openai(script=[json.dumps({"telegram": "Rope by the window.", "email": "Rope by the window."})])
    gen = CaptionGeneratorOpenAI(openai_config(caption_model="gpt-4o-mini"))
    await gen.generate_multi(_analysis(), specs)
    call = fake.calls[0]
    assert call["temperature"] == DEFAULT_CAPTION_TEMPERATURE
    assert call["max_tokens"] == _multi_call_max_tokens(specs)
    assert "frequency_penalty" in call and "presence_penalty" in call
    assert "reasoning_effort" not in call
    assert "max_completion_tokens" not in call


async def test_gpt_4o_mini_single_platform_request_keys_unchanged(fake_openai) -> None:
    """generate, generate_with_sd and the condense pass send exactly the pre-PUB-095 keys."""
    fake = fake_openai(
        script=[
            "word " * 70,  # generate: overshoots 240, so the condense pass runs
            "Rope by the window.",  # condense
            json.dumps({"caption": "Rope by the window.", "sd_caption": "rope"}),  # generate_with_sd
        ]
    )
    gen = CaptionGeneratorOpenAI(openai_config(caption_model="gpt-4o-mini"))
    await gen.generate(_analysis(), _email())
    await gen.generate_with_sd(_analysis(), _email())
    generate, condense, with_sd = fake.calls
    assert set(generate) == {"model", "messages", "temperature", "presence_penalty", "max_tokens"}
    assert set(condense) == {"model", "messages", "temperature", "max_tokens"}
    assert set(with_sd) == {"model", "messages", "response_format", "temperature", "presence_penalty", "max_tokens"}


async def test_gpt_4o_mini_vision_unchanged(fake_openai) -> None:
    fake = fake_openai(script=[default_vision_payload(1, {})])
    analyzer = VisionAnalyzerOpenAI(openai_config(vision_model="gpt-4o-mini"))
    await analyzer.analyze("http://tmp-url")
    call = fake.calls[0]
    assert call["max_tokens"] == analyzer.max_completion_tokens
    assert "temperature" in call
    assert "reasoning_effort" not in call
    assert "max_completion_tokens" not in call
