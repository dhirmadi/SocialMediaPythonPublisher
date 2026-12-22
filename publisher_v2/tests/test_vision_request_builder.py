"""PUB-131 AC14: the vision request is built by pure functions and is unchanged apart from the labels.

``build_vision_messages`` (extracted from ``_analyze_core``) and ``build_vision_request``
(extracted from ``_create_vision_completion``, applying ``_reasoning_request``) are shared by sync
and, in phase 3, batch. ``analyze()`` becomes a thin wrapper over ``analyze_detailed()``.

The request as it was before PUB-131 is pinned below from the prompts in ``ai_prompts.yaml`` on
2026-12-16, so a later prompt edit has to show up here as a deliberate change.
OpenAI is the suite's ``FakeOpenAI``; the analyzer is the real code.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from caption_pipeline_fakes import FakeCompletion, FakeOpenAI, install_fake_openai, jpeg_bytes
from catalog_fakes import vision_payload, vision_reply

from publisher_v2.config.schema import OpenAIConfig
from publisher_v2.core.exceptions import AIServiceError
from publisher_v2.core.models import ImageAnalysis
from publisher_v2.services.ai import (
    REASONING_TOKEN_HEADROOM,
    VISION_TEMPERATURE,
    build_owner_voice_section,
    senses_seed,
)

# ``vision.system``, ``vision.user`` and ``vision.sd_caption`` as loaded on 2026-12-16 (before PUB-131).
PRE_PUB131_VISION_SYSTEM = (
    "You are a fine-art photographic analyst. You recognize classical figure study and rope-art traditions\n"
    "as artistic forms. Produce tasteful, neutral, technically detailed metadata suitable for high-end\n"
    "fine-art training datasets.\n"
)
PRE_PUB131_VISION_USER = (
    "Analyze this image and return strict JSON with keys:\n"
    "description, mood, tags (array), nsfw (boolean), safety_labels (array),\n"
    "subject, style, lighting, camera, clothing_or_accessories,\n"
    "aesthetic_terms (array), pose, composition, background, color_palette (array), alt_text,\n"
    "distinctive_detail, sensory_detail (array), mood_note.\n"
    "\n"
    "GUIDELINES (metadata fields — neutral, for the dataset sidecar):\n"
    "- description: ≤ 30 words, neutral fine-art tone, no explicit anatomy/acts.\n"
    "- tags: 10–25 concise items, lowercase_snake_case, most-salient first (mix art, photo, composition, "
    "lighting, rope-art terms).\n"
    "- nsfw: true if nudity, erotic context, or rope bondage.\n"
    "- safety_labels: choose only from:\n"
    '  ["adult_nudity_non_explicit","bondage_or_restraints","suggestive_context",\n'
    '   "sexual_activity_none","minors_none","violence_none","self_harm_none",\n'
    '   "public_display_none","consent_unverified","copyright_uncertain"]\n'
    "- camera: null if uncertain; otherwise perspective + focal bucket (wide/normal/short-tele/tele) + DoF.\n"
    "- lighting: type + quality + direction (e.g., soft sidelight, high-key studio).\n"
    "- color_palette: 3–6 dominant colors (hex preferred).\n"
    "- alt_text: ≤125 characters, plain descriptive sentence for screen readers; describe what is visually "
    "depicted\n"
    "  (no hashtags, no promotional language, no mood/interpretation).\n"
    "- distinctive_detail: one concrete, unusual, specific visual detail (≤ 20 words); null if nothing stands "
    "out.\n"
    "- Unknown values → null or [].\n"
    "\n"
    "SUBJECT FOCUS (PUB-104: describe the person first, props and restraints second):\n"
    "- pose: what the person is doing and where they are relative to the camera and the photographer,\n"
    "  for example kneeling at the photographer's feet looking up into the lens.\n"
    "- subject: include their expression and where their eyes go, for example a cheeky sideways look,\n"
    "  eyes closed, a steady stare into the lens.\n"
    "- camera: say where the camera stands relative to them (above, level, below).\n"
    "- distinctive_detail: prefer a detail of the person (expression, gesture, gaze, tension in the body)\n"
    "  over props or restraints, unless the tie itself is the most striking thing.\n"
    "- When rope forms a recognisable rope-art tie or pattern (for example takate kote, gote, futomomo,\n"
    '  hishi, tengu, ebi, a suspension), name it in description and tags instead of "decorative rope".\n'
    "- Name accessories and props plainly and accurately (for example nipple clamps, a tangram shape),\n"
    "  without describing explicit anatomy or acts.\n"
    "- A mirror reflection that shows the person from another side is part of the subject: say what it shows.\n"
    "\n"
    "sensory_detail and mood_note are not metadata: write them as the OWNER-VOICE SECTION of the system\n"
    "message says.\n"
    "\n"
    "Return ONE JSON object ONLY — no extra text.\n"
)
PRE_PUB131_VISION_SD_CAPTION = (
    "Also include the key sd_caption (metadata, neutral): one Stable Diffusion prompt in PG-13 fine-art\n"
    "phrasing; include pose, styling/material, lighting and mood; comma-separated phrases, no sentences.\n"
)

IMAGE_URL = "data:image/jpeg;base64,QUJD"
OWNER_SECTION = build_owner_voice_section(12345)


def _pre_pub131_request(model: str, detail: str, user_text: str) -> dict[str, Any]:
    """The request ``_create_vision_completion`` sent before PUB-131, for ``model`` (user text given)."""
    from publisher_v2.services.ai import _reasoning_request

    request = {
        "model": model,
        "messages": [
            {"role": "system", "content": f"{PRE_PUB131_VISION_SYSTEM.strip()}\n\n{OWNER_SECTION}"},
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": IMAGE_URL, "detail": detail}},
                    {"type": "text", "text": user_text},
                ],
            },
        ],
        "response_format": {"type": "json_object"},
        "temperature": VISION_TEMPERATURE,
        "max_tokens": 1024,
    }
    return _reasoning_request(request, stage="vision")


def _plain(value: Any) -> Any:
    """TypedDicts and lists of them as plain JSON values, so requests compare structurally."""
    return json.loads(json.dumps(value))


@pytest.mark.parametrize("model", ["gpt-6-luna", "gpt-4o"])
@pytest.mark.parametrize("sd_caption_enabled", [True, False])
def test_sync_request_payload_unchanged_apart_from_label_instructions(model: str, sd_caption_enabled: bool) -> None:
    """AC14: every key and value of the vision request is as before, except the user text gains the labels."""
    from publisher_v2.services.ai import build_vision_messages, build_vision_request
    from publisher_v2.services.catalog_labels import (
        COLOUR_MODE,
        FACE_VISIBLE,
        FRAMING,
        LIGHT_KEY,
        LOCATION,
        POSE_FAMILY,
        RESTRAINT,
        ROPE_MATERIAL,
        TIE_TYPE,
    )

    messages = build_vision_messages(
        image_url=IMAGE_URL, detail="high", owner_section=OWNER_SECTION, sd_caption_enabled=sd_caption_enabled
    )
    request = _plain(build_vision_request(model, messages, 1024))

    old_user = PRE_PUB131_VISION_USER.rstrip()
    if sd_caption_enabled:
        old_user = f"{old_user}\n{PRE_PUB131_VISION_SD_CAPTION.strip()}"
    expected = _plain(_pre_pub131_request(model, "high", old_user))

    new_user = request["messages"][1]["content"][1]["text"]
    # Everything but the user text is identical: model, effort, cap, format, system prompt, image part.
    request["messages"][1]["content"][1]["text"] = old_user
    assert request == expected
    if model == "gpt-6-luna":
        assert request["reasoning_effort"] == "low"
        assert request["max_completion_tokens"] == 1024 + REASONING_TOKEN_HEADROOM
        assert "temperature" not in request

    # The user text keeps every line it had (a key list may gain the label keys before its full stop)...
    for line in old_user.splitlines():
        if line.strip():
            assert line.strip().rstrip(".") in new_user, f"vision prompt lost the line: {line!r}"
    assert ("sd_caption" in new_user) is sd_caption_enabled
    # ...and adds the label keys with their allowed values.
    assert new_user != old_user
    for field, allowed in {
        "location": LOCATION,
        "restraint": RESTRAINT,
        "tie_type": TIE_TYPE,
        "rope_material": ROPE_MATERIAL,
        "pose_family": POSE_FAMILY,
        "framing": FRAMING,
        "colour_mode": COLOUR_MODE,
        "light_key": LIGHT_KEY,
        "face_visible": FACE_VISIBLE,
    }.items():
        assert field in new_user, field
        for value in allowed:
            assert value in new_user, f"{field}: {value}"
    assert "intensity" in new_user
    for name in ("takate kote", "gote", "tengu"):
        assert name in new_user
    assert "chest_harness" in new_user


async def test_analyze_wrapper_returns_same_result_as_before_extraction(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC14: ``analyze()`` returns ``(analysis, usage)`` as before; it wraps ``analyze_detailed``.

    Both send the request the pure builders produce, and ``analyze()`` keeps its own one-step
    fallback on an unusable reply.
    """
    from publisher_v2.services.ai import VisionAnalyzerOpenAI, build_vision_messages, build_vision_request

    cfg = OpenAIConfig(
        api_key="sk-test",  # pragma: allowlist secret
        vision_model="gpt-6-luna",
        vision_max_dimension=0,
        vision_detail="high",
        vision_fallback_enabled=True,
        vision_fallback_max_dimension=0,
        vision_fallback_detail="low",
    )
    data = jpeg_bytes(40, 30, (90, 120, 60))
    payload = vision_payload()

    fake = install_fake_openai(monkeypatch, FakeOpenAI(script=[vision_reply(usage=(300, 200))]))
    analysis, usage = await VisionAnalyzerOpenAI(cfg).analyze(data)
    detailed = await VisionAnalyzerOpenAI(cfg).analyze_detailed(data)

    assert len(fake.calls) == 2
    assert fake.calls[0] == fake.calls[1], "analyze() and analyze_detailed() must send the same request"
    assert detailed.analysis == analysis
    assert detailed.usage == usage
    assert usage is not None and (usage.prompt_tokens, usage.completion_tokens, usage.total_tokens) == (300, 200, 500)
    # The analysis is built field by field from the reply, exactly as before.
    assert analysis == ImageAnalysis(
        description=payload["description"],
        mood=payload["mood"],
        tags=list(payload["tags"]),
        nsfw=True,
        safety_labels=list(payload["safety_labels"]),
        subject=payload["subject"],
        style=payload["style"],
        lighting=payload["lighting"],
        camera=payload["camera"],
        clothing_or_accessories=payload["clothing_or_accessories"],
        aesthetic_terms=list(payload["aesthetic_terms"]),
        pose=payload["pose"],
        composition=payload["composition"],
        background=payload["background"],
        color_palette=payload["color_palette"],
        alt_text=payload["alt_text"],
        distinctive_detail=payload["distinctive_detail"],
        sd_caption=payload["sd_caption"],
    )
    # The labels ride on the detailed result only.
    assert detailed.labels.tie_type == "chest_harness"
    assert detailed.substitutions == []
    assert detailed.finish_reason == "stop"
    assert detailed.refusal is None
    assert json.loads(detailed.raw_json) == payload

    # The request is the pure builders' request for this image.
    sent = fake.calls[0]
    image_url = sent["messages"][1]["content"][0]["image_url"]["url"]
    expected = build_vision_request(
        "gpt-6-luna",
        build_vision_messages(
            image_url=image_url,
            detail="high",
            owner_section=build_owner_voice_section(senses_seed(data), None),
            sd_caption_enabled=True,
        ),
        1024,
    )
    assert _plain(sent) == _plain(expected)

    # analyze() still falls back once, at the fallback detail, on an unusable reply.
    from catalog_fakes import openai_error
    from openai import BadRequestError

    fake2 = install_fake_openai(
        monkeypatch,
        FakeOpenAI(script=[FakeCompletion(""), vision_reply()]),
    )
    fb_analysis, _ = await VisionAnalyzerOpenAI(cfg).analyze(data)
    assert fb_analysis == analysis
    assert [c["messages"][1]["content"][0]["image_url"]["detail"] for c in fake2.calls] == ["high", "low"]

    # A failed request raises without a second pass.
    fake3 = install_fake_openai(
        monkeypatch, FakeOpenAI(script=[openai_error(BadRequestError, 400, "invalid_image", "bad image")])
    )
    with pytest.raises(AIServiceError):
        await VisionAnalyzerOpenAI(cfg).analyze(data)
    assert len(fake3.calls) == 1
