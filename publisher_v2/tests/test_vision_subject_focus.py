"""PUB-104: the vision analysis describes the person first; captions open on the person.

Everything is asserted on what reaches the (fake) OpenAI client, not on config
attributes: the assembled prompt and the sent prompt have diverged before (#135).
"""

from __future__ import annotations

import json

import pytest
from caption_pipeline_fakes import FakeOpenAI, install_fake_openai, system_text, user_text

from publisher_v2.config.schema import OpenAIConfig
from publisher_v2.core.models import CaptionSpec, ImageAnalysis
from publisher_v2.services.ai import AIService, CaptionGeneratorOpenAI, VisionAnalyzerOpenAI

# A fake client answers every call; no request leaves the process.
_FAKE_KEY = "sk-test"  # pragma: allowlist secret
_VISION_REPLY = json.dumps({"description": "d", "mood": "m", "tags": ["t"]})
_CAPTION_REPLY = json.dumps({"telegram": "t", "email": "e"})


def _vision_config() -> OpenAIConfig:
    return OpenAIConfig(
        api_key=_FAKE_KEY,
        vision_model="gpt-4.1-mini",
        caption_model="gpt-4.1-mini",
        vision_max_dimension=0,
        vision_fallback_enabled=False,
    )


async def _sent_caption_system(monkeypatch: pytest.MonkeyPatch, cfg: OpenAIConfig) -> str:
    completions = install_fake_openai(monkeypatch, FakeOpenAI(script=[_CAPTION_REPLY]))
    generator = CaptionGeneratorOpenAI(cfg)
    service = AIService(VisionAnalyzerOpenAI(cfg), generator)
    specs = {
        "telegram": CaptionSpec(platform="telegram", style="conversational", hashtags="", max_length=4096),
        "email": CaptionSpec(platform="email", style="short", hashtags="", max_length=240),
    }
    await service.create_multi_caption_pair_from_analysis(ImageAnalysis(description="d", mood="m", tags=["t"]), specs)
    return system_text(completions.calls[-1])


async def test_vision_prompt_asks_for_the_person_first(monkeypatch: pytest.MonkeyPatch) -> None:
    completions = install_fake_openai(monkeypatch, FakeOpenAI(script=[_VISION_REPLY]))
    await VisionAnalyzerOpenAI(_vision_config()).analyze("https://example.com/a.jpg")

    sent = user_text(completions.calls[-1]).lower()
    # The person first: what they do and where they are, their expression and eyes.
    assert "what the person is doing" in sent
    assert "relative to the camera and the photographer" in sent
    assert "expression" in sent and "where their eyes go" in sent
    assert "above, level, below" in sent
    # distinctive_detail prefers the person over props or restraints.
    assert "prefer a detail of the person" in sent
    # Named ties and plainly named props, a mirror described for what it shows.
    for tie in ("takate kote", "futomomo", "hishi", "tengu", "suspension"):
        assert tie in sent, f"the tie {tie!r} must be offered as an example"
    assert "decorative rope" in sent, "the prompt must say to name the tie instead of 'decorative rope'"
    assert "plainly and accurately" in sent
    assert "mirror" in sent
    # The metadata guidelines stay.
    assert "no explicit anatomy/acts" in sent
    assert "return one json object only" in sent


async def test_caption_rules_open_on_the_person(monkeypatch: pytest.MonkeyPatch) -> None:
    system = (await _sent_caption_system(monkeypatch, OpenAIConfig(api_key=_FAKE_KEY))).lower()

    assert "open on the person" in system
    assert "where their eyes go" in system
    assert "never on a prop" in system
    assert "one specific clause" in system
    assert "never a generic label" in system
    assert "open by naming a physical object" not in system, "the object-first opening rule must be gone"


async def test_caption_rules_stay_tenant_neutral_and_never_say_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    system = (await _sent_caption_system(monkeypatch, OpenAIConfig(api_key=_FAKE_KEY))).lower()

    assert "banned" in system, "the default system message must still carry the rules"
    for word in ("frame", "rope", "kink"):
        assert word not in system, f"{word!r} must not appear in the tenant-neutral rules"


async def test_subject_rules_reach_tenant_persona_system_message(monkeypatch: pytest.MonkeyPatch) -> None:
    persona = "ZQPERSONA a tenant persona that says nothing about openings"
    system = await _sent_caption_system(monkeypatch, OpenAIConfig(api_key=_FAKE_KEY, system_prompt=persona))

    assert system.startswith(persona)
    assert "open on the person" in system.lower()
