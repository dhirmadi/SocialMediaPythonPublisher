"""PUB-131 AC5a, AC6, AC14: closed-choice labels, empty-reply classification, label isolation.

``publisher_v2.services.catalog_labels`` holds the closed-choice tables, ``normalise_labels``
and ``classify_reply``; ``publisher_v2.services.ai`` gains ``parse_vision_payload`` and
``VisionAnalyzerOpenAI.analyze_detailed``. OpenAI is the suite's ``FakeOpenAI``; the analyzer,
caption generator and caption judge are the real code. New symbols are imported inside each test.
"""

from __future__ import annotations

import dataclasses
import json
from typing import Any

import pytest
from caption_pipeline_fakes import FakeOpenAI, install_fake_openai, jpeg_bytes, system_text, user_text
from catalog_fakes import LABEL_FIELDS, LABELS, catalog_openai_config, vision_payload, vision_reply

from publisher_v2.core.models import CaptionSpec, ImageAnalysis

# --- AC5a --------------------------------------------------------------------------------

VALID_CONTENT = json.dumps(vision_payload())


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        pytest.param(
            {"content": "", "finish_reason": "stop", "refusal": None}, ("empty_reply", "empty_content"), id="empty"
        ),
        pytest.param(
            {"content": None, "finish_reason": "stop", "refusal": None}, ("empty_reply", "empty_content"), id="none"
        ),
        pytest.param(
            {"content": None, "finish_reason": "stop", "refusal": "I can't help with that."},
            ("refused", "refusal"),
            id="message-refusal",
        ),
        pytest.param(
            {"content": "", "finish_reason": "length", "refusal": None}, ("empty_reply", "length"), id="length"
        ),
        pytest.param(
            {"content": "", "finish_reason": "content_filter", "refusal": None},
            ("refused", "content_filter"),
            id="content-filter",
        ),
        pytest.param(
            {"content": json.dumps(vision_payload(description="")), "finish_reason": "stop", "refusal": None},
            ("empty_reply", "empty_description"),
            id="empty-description",
        ),
    ],
)
async def test_empty_or_refused_reply_gets_status_and_category(
    reply: dict[str, Any], expected: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC5a: an empty, refused, truncated or filtered reply, or an empty description, is classified.

    The reply runs through the real analyzer (``analyze_detailed``), whose ``VisionResult`` carries
    ``finish_reason`` and ``refusal`` from the response; ``classify_reply`` turns it into a status
    and category. A normal reply classifies as ``ok`` with no category.
    """
    from publisher_v2.services.ai import VisionAnalyzerOpenAI
    from publisher_v2.services.catalog_labels import classify_reply

    fake = install_fake_openai(
        monkeypatch,
        FakeOpenAI(
            script=[
                vision_reply(content=reply["content"], finish_reason=reply["finish_reason"], refusal=reply["refusal"])
            ]
        ),
    )
    analyzer = VisionAnalyzerOpenAI(catalog_openai_config(vision_fallback_enabled=False))

    result = await analyzer.analyze_detailed(jpeg_bytes(32, 24, (200, 10, 10)))

    assert len(fake.calls) == 1
    assert result.finish_reason == reply["finish_reason"]
    assert result.refusal == reply["refusal"]
    status, category = classify_reply(
        content=result.raw_json,
        refusal=result.refusal,
        finish_reason=result.finish_reason,
        description=result.analysis.description,
    )
    assert (status, category) == expected

    # Pure classification, without the analyzer, agrees.
    assert (
        classify_reply(
            content=reply["content"],
            refusal=reply["refusal"],
            finish_reason=reply["finish_reason"],
            description=result.analysis.description,
        )
        == expected
    )
    # And a normal reply is ok.
    assert classify_reply(
        content=VALID_CONTENT, refusal=None, finish_reason="stop", description="A kneeling figure"
    ) == ("ok", None)


# --- AC6 ---------------------------------------------------------------------------------


def test_out_of_list_label_stored_as_other_and_counted() -> None:
    """AC6: an out-of-list value becomes ``other``, is counted, and never rejects the analysis."""
    from publisher_v2.services.ai import parse_vision_payload
    from publisher_v2.services.catalog_labels import LOCATION, CatalogLabels, normalise_labels

    raw = dict(LABELS, location="kitchen", framing="extreme_close_up")
    labels, substituted = normalise_labels(raw)

    assert isinstance(labels, CatalogLabels)
    assert "kitchen" not in LOCATION
    assert labels.location == "other"
    assert labels.framing == "other"
    assert sorted(substituted) == ["framing", "location"]
    # The in-list values are kept as they are.
    assert labels.restraint == "rope"
    assert labels.tie_type == "chest_harness"
    assert labels.rope_material == "natural_jute_hemp"
    assert labels.pose_family == "kneeling"
    assert labels.colour_mode == "colour"
    assert labels.light_key == "low_key"
    assert labels.intensity == 3
    assert labels.face_visible == "partly"
    assert {f.name for f in dataclasses.fields(CatalogLabels)} == set(LABEL_FIELDS)

    # Through the shared parser: the analysis is kept, the labels are normalised and counted.
    analysis, parsed_labels, parsed_substituted = parse_vision_payload(
        json.dumps(vision_payload(dict(LABELS, location="kitchen", framing="extreme_close_up")))
    )
    assert isinstance(analysis, ImageAnalysis)
    assert analysis.description == vision_payload()["description"]
    assert analysis.mood == vision_payload()["mood"]
    assert parsed_labels == labels
    assert sorted(parsed_substituted) == ["framing", "location"]

    # The known names for a chest harness map to chest_harness; that is not a substitution.
    for synonym in ("takate kote", "gote", "tengu"):
        mapped, subs = normalise_labels(dict(LABELS, tie_type=synonym))
        assert mapped.tie_type == "chest_harness", synonym
        assert "tie_type" not in subs, synonym

    # A fully valid set is not substituted at all.
    assert normalise_labels(dict(LABELS)) == (normalise_labels(dict(LABELS))[0], [])


@pytest.mark.parametrize(
    ("value", "expected", "substituted"),
    [
        *[pytest.param(n, n, False, id=f"int-{n}") for n in range(1, 6)],
        *[pytest.param(str(n), n, False, id=f"str-{n}") for n in range(1, 6)],
        pytest.param(0, None, True, id="zero"),
        pytest.param(6, None, True, id="six"),
        pytest.param(3.5, None, True, id="float"),
        pytest.param(True, None, True, id="bool"),
        pytest.param("high", None, True, id="text"),
        pytest.param(None, None, False, id="absent"),
    ],
)
def test_intensity_normalisation(value: object, expected: int | None, substituted: bool) -> None:
    """AC6: intensity accepts the integers 1–5 and the strings "1"–"5"; anything else is null.

    A value that was present but invalid is counted as a substitution; a missing one is not.
    """
    from publisher_v2.services.catalog_labels import normalise_labels

    raw = dict(LABELS, intensity=value)
    labels, subs = normalise_labels(raw)

    assert labels.intensity == expected
    assert type(labels.intensity) is (int if expected is not None else type(None))
    assert ("intensity" in subs) is substituted


@pytest.mark.parametrize("restraint", ["leather_or_strap", "other", "none", "chains"])
def test_rope_fields_forced_to_none_without_rope(restraint: str) -> None:
    """AC6: tie_type and rope_material are ``none`` unless restraint is ``rope``."""
    from publisher_v2.services.catalog_labels import normalise_labels

    labels, _ = normalise_labels(dict(LABELS, restraint=restraint, tie_type="futomomo", rope_material="white_cotton"))

    assert labels.restraint == (restraint if restraint != "chains" else "other")
    assert labels.tie_type == "none"
    assert labels.rope_material == "none"

    # With rope, both are kept.
    roped, _ = normalise_labels(dict(LABELS, restraint="rope", tie_type="futomomo", rope_material="white_cotton"))
    assert (roped.tie_type, roped.rope_material) == ("futomomo", "white_cotton")


# --- AC14 --------------------------------------------------------------------------------

# Label vocabulary that only the label fields carry: none of it may reach a caption prompt.
# "restraint" and "framing" are ordinary words in today's caption rules, so those two field
# names are checked as a rendered "name: value" pair instead.
_LABEL_ONLY_TOKENS = (
    *(name for name in LABEL_FIELDS if name not in ("restraint", "framing")),
    "restraint: rope",
    "framing: full_body",
    "chest_harness",
    "natural_jute_hemp",
    "studio_dark",
    "full_body",
    "low_key",
    "partly",
)
_LEAKY_LABELS = {
    "location": "studio_dark",
    "restraint": "rope",
    "tie_type": "chest_harness",
    "rope_material": "natural_jute_hemp",
    "pose_family": "kneeling",
    "framing": "full_body",
    "colour_mode": "bw",
    "light_key": "low_key",
    "intensity": 4,
    "face_visible": "partly",
}


async def test_label_values_never_reach_caption_or_judge_prompts(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC14: labels are parsed beside ``ImageAnalysis``, never into it, so no caption or judge prompt sees them."""
    from publisher_v2.services.ai import CaptionGeneratorOpenAI, VisionAnalyzerOpenAI
    from publisher_v2.services.caption_judge import CaptionJudge
    from publisher_v2.services.catalog_labels import CatalogLabels

    # No label field exists on ImageAnalysis (the judge iterates its fields).
    analysis_fields = {f.name for f in dataclasses.fields(ImageAnalysis)}
    assert not analysis_fields & {f.name for f in dataclasses.fields(CatalogLabels)}

    fake = install_fake_openai(
        monkeypatch,
        FakeOpenAI(
            ["telegram"],
            vision_payload=lambda _n, _kw: json.dumps(vision_payload(_LEAKY_LABELS)),
        ),
    )
    cfg = catalog_openai_config()
    result = await VisionAnalyzerOpenAI(cfg).analyze_detailed(jpeg_bytes(32, 24, (10, 10, 200)))

    # The labels were parsed (so they really were in the reply)...
    assert result.labels.tie_type == "chest_harness"
    assert result.labels.location == "studio_dark"
    # ...and none of them is on the analysis.
    for name in LABEL_FIELDS:
        assert not hasattr(result.analysis, name), name

    vision_call_count = len(fake.calls)
    generator = CaptionGeneratorOpenAI(cfg)
    spec = CaptionSpec(platform="telegram", style="conversational", hashtags="", max_length=4096)
    await generator.generate(result.analysis, spec)
    await generator.generate_multi(result.analysis, {"telegram": spec})

    fake.script = [json.dumps({"score": 4, "reason": "fine"})]
    judge = CaptionJudge(fake, "gpt-4o-mini")
    await judge.score(result.analysis, "A caption about the photograph.", persona="the owner")

    later_calls = fake.calls[vision_call_count:]
    assert len(later_calls) >= 3, "caption and judge calls must have been made"
    for call in later_calls:
        text = f"{system_text(call)}\n{user_text(call)}"
        for token in _LABEL_ONLY_TOKENS:
            assert token not in text, f"label {token!r} reached a caption/judge prompt"
