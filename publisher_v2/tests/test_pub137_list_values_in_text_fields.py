"""PUB-137: an array returned for a text field is stored, and read back, as plain text."""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest

from publisher_v2.core.models import ImageAnalysis
from publisher_v2.services.ai import parse_vision_payload
from publisher_v2.services.sidecar_parser import parse_sidecar_text
from publisher_v2.utils.captions import _PHASE2_TEXT_FIELDS, build_caption_sidecar, build_metadata_phase2

PARSER_LOGGER = "publisher_v2.services.sidecar_parser"
TEXT_KEYS = [key for _field, key in _PHASE2_TEXT_FIELDS]


def _analysis(**fields: Any) -> ImageAnalysis:
    """The analysis parsed from a vision reply holding ``fields``."""
    analysis, _labels, _substitutions = parse_vision_payload(
        json.dumps({"description": "a figure", "mood": "calm", **fields})
    )
    return analysis


def _read(caplog: pytest.LogCaptureFixture, text: str) -> tuple[dict[str, Any], list[str]]:
    """The metadata read from sidecar ``text`` and every message the parser logged."""
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger=PARSER_LOGGER):
        _sd_caption, metadata = parse_sidecar_text(text, source="IMG_137.jpg.txt")
    assert metadata is not None
    return metadata, [r.getMessage() for r in caplog.records if r.name == PARSER_LOGGER]


def _sidecar(key: str, raw_value: str) -> str:
    return f"sd prompt\n\n# ---\n# {key}: {raw_value}\n"


@pytest.mark.parametrize(
    ("field", "missing"),
    [("color_palette", None), ("subject", None), ("description", ""), ("mood", "")],
    ids=["color_palette", "subject", "description", "mood"],
)
@pytest.mark.parametrize(
    ("reply", "joined"),
    [
        pytest.param(["#1a1a1a", "#c8a27a"], "#1a1a1a, #c8a27a", id="ac1-plain"),
        pytest.param(["black"], "black", id="ac1-single"),
        pytest.param(["  black ", None, "", "   ", "white\n"], "black, white", id="ac1-strips-and-drops-blank"),
        pytest.param([["a"], 7], "['a'], 7", id="ac1-non-string-items"),
        pytest.param([], None, id="ac2-empty"),
        pytest.param([None], None, id="ac2-null"),
        pytest.param(["", "  "], None, id="ac2-blank"),
        pytest.param([None, " "], None, id="ac2-null-and-blank"),
    ],
)
def test_pub137_array_reply_becomes_joined_text(
    field: str, missing: str | None, reply: list[Any], joined: str | None
) -> None:
    """AC1 and AC2: an array reply becomes its items joined with ', '.

    AC1: items are stripped, null and blank ones dropped, others converted via str().
    AC2 (``joined`` is None): nothing is left, so an optional field is None and
    description and mood are empty text (``missing``).
    """
    expected = missing if joined is None else joined
    assert getattr(_analysis(**{field: reply}), field) == expected


@pytest.mark.parametrize(
    ("reply", "optional", "required"),
    [
        ("  black, white ", "black, white", "black, white"),
        ("['a', 'b']", "['a', 'b']", "['a', 'b']"),
        ("   ", None, ""),
        (7, "7", "7"),
        (0, "0", "0"),
        (1.5, "1.5", "1.5"),
        (None, None, ""),
    ],
)
def test_pub137_scalar_reply_is_unchanged(reply: object, optional: str | None, required: str) -> None:
    """AC3 (pins current behaviour): a string, a number or null converts as before."""
    analysis = _analysis(color_palette=reply, subject=reply, description=reply, mood=reply)
    assert (analysis.color_palette, analysis.subject) == (optional, optional)
    assert (analysis.description, analysis.mood) == (required, required)


def test_pub137_palette_round_trips_without_warning(caplog: pytest.LogCaptureFixture) -> None:
    """AC4: an array palette is written as plain text and read back silently."""
    analysis = _analysis(color_palette=["#1a1a1a", "#c8a27a"])
    text = build_caption_sidecar("sd prompt", build_metadata_phase2(analysis))

    metadata, messages = _read(caplog, text)

    assert "# color_palette: #1a1a1a, #c8a27a" in text.splitlines()
    assert metadata["color_palette"] == analysis.color_palette == "#1a1a1a, #c8a27a"
    assert messages == []


@pytest.mark.parametrize("key", TEXT_KEYS)
@pytest.mark.parametrize(
    ("raw_value", "expected"),
    [
        ("['#1a1a1a', '#c8a27a']", "#1a1a1a, #c8a27a"),
        ("['black']", "black"),
        # Python switches to double quotes for the item with an apostrophe only.
        (str(["sculptor's clay", "grey"]), "sculptor's clay, grey"),
        ("['#1a1a1a', '  ', ' black ']", "#1a1a1a, black"),
    ],
    ids=["issue-example", "single", "mixed-quotes", "blank-item"],
)
def test_pub137_old_list_text_is_read_without_warning(
    caplog: pytest.LogCaptureFixture, key: str, raw_value: str, expected: str
) -> None:
    """AC5: a Python list left by the old writer reads as joined text, with no log at any level."""
    metadata, messages = _read(caplog, _sidecar(key, raw_value))
    assert metadata[key] == expected
    assert messages == []


@pytest.mark.parametrize("key", ["color_palette", "materials"])
@pytest.mark.parametrize(
    "raw_value",
    [
        "['#1a1a1a', '#c8a2",
        "['#1a1a1a', '#c8a2]",
        "[['#1a1a1a'], ['#c8a27a']]",
        "['#1a1a1a', 7]",
        "['#1a1a1a'.upper()]",
        "['#1a1a1a'] + ['#c8a27a']",
        "[grey] on black",
        "[{{}}]",  # literal_eval raises TypeError, not a parse error
        "['', '  ']",
    ],
    ids=[
        "cut-off",
        "cut-off-in-item",
        "nested",
        "non-string-item",
        "call",
        "expression",
        "prose",
        "unhashable",
        "only-blank",
    ],
)
def test_pub137_damaged_list_text_is_kept_and_reported(
    caplog: pytest.LogCaptureFixture, key: str, raw_value: str
) -> None:
    """AC6: anything but a plain list of strings with some text in it stays raw and is reported once."""
    metadata, messages = _read(caplog, _sidecar(key, raw_value))
    assert metadata[key] == raw_value
    assert len(messages) == 1
    assert "sidecar_metadata_json_invalid" in messages[0]
    assert key in messages[0]


@pytest.mark.parametrize("key", ["caption", "tags"])
def test_pub137_other_keys_keep_todays_behaviour(caplog: pytest.LogCaptureFixture, key: str) -> None:
    """AC7 (pins current behaviour): the same text under a key that is not a phase-2 text key is not recovered."""
    raw_value = "['#1a1a1a', '#c8a27a']"
    metadata, messages = _read(caplog, _sidecar(key, raw_value))
    assert metadata[key] == raw_value
    assert len(messages) == 1
    assert "sidecar_metadata_json_invalid" in messages[0]
