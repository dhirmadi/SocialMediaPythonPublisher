"""Closed-choice image labels for the image catalog (PUB-131).

The vision reply carries ten label keys beside the free-text analysis. They are parsed into
``CatalogLabels``, never into ``ImageAnalysis``: ``services/caption_judge.py`` iterates the
``ImageAnalysis`` fields, so a label there would reach the judge prompt (AC14).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

# Hand-bumped versions (D5): raise PROMPT_VERSION when the vision prompt changes, SCHEMA_VERSION
# when a label field or its allowed values change. Either marks the whole catalog out of date.
PROMPT_VERSION = "vision-2026-12-16"
SCHEMA_VERSION = "labels-1"

LOCATION = (
    "bed",
    "bedroom",
    "window",
    "studio_light",
    "studio_dark",
    "couch",
    "dojo",
    "bathroom",
    "terrace",
    "other",
)
RESTRAINT = ("rope", "leather_or_strap", "other", "none")
TIE_TYPE = (
    "chest_harness",
    "karada",
    "hishi",
    "futomomo",
    "hip_harness",
    "ebi",
    "suspension",
    "column_tie",
    "other",
    "unsure",
    "none",
)
ROPE_MATERIAL = ("natural_jute_hemp", "white_cotton", "coloured", "other", "none")
POSE_FAMILY = ("standing", "seated", "kneeling", "reclining", "floor", "suspended")
FRAMING = ("close_up", "half_body", "full_body")
COLOUR_MODE = ("bw", "colour")
LIGHT_KEY = ("high_key", "low_key", "mixed")
FACE_VISIBLE = ("yes", "partly", "no")

CLOSED_FIELDS: dict[str, tuple[str, ...]] = {
    "location": LOCATION,
    "restraint": RESTRAINT,
    "tie_type": TIE_TYPE,
    "rope_material": ROPE_MATERIAL,
    "pose_family": POSE_FAMILY,
    "framing": FRAMING,
    "colour_mode": COLOUR_MODE,
    "light_key": LIGHT_KEY,
    "face_visible": FACE_VISIBLE,
}
# Every field a substitution can be counted for (the closed fields plus intensity).
LABEL_FIELDS: tuple[str, ...] = (*CLOSED_FIELDS, "intensity")

# Known names that map onto a listed value; not counted as a substitution.
_SYNONYMS: dict[str, dict[str, str]] = {
    "tie_type": {"takate_kote": "chest_harness", "gote": "chest_harness", "tengu": "chest_harness"},
}
_ROPE_ONLY = ("tie_type", "rope_material")
_INTENSITY_STRINGS = {str(n): n for n in range(1, 6)}


@dataclass(frozen=True)
class CatalogLabels:
    """The normalised closed-choice labels of one image; ``intensity`` is 1-5 or None."""

    location: str
    restraint: str
    tie_type: str
    rope_material: str
    pose_family: str
    framing: str
    colour_mode: str
    light_key: str
    intensity: int | None
    face_visible: str


def _fold(value: str) -> str:
    """Case-fold and strip; spaces and hyphens become underscores."""
    return value.strip().casefold().replace(" ", "_").replace("-", "_")


def _closed(field: str, value: Any) -> tuple[str, bool]:
    """``(normalised value, substituted)`` for one closed field; out-of-list or missing → ``other``."""
    if not isinstance(value, str):
        return "other", True
    folded = _fold(value)
    folded = _SYNONYMS.get(field, {}).get(folded, folded)
    if folded in CLOSED_FIELDS[field]:
        return folded, False
    return "other", True


def _intensity(value: Any) -> tuple[int | None, bool]:
    """``(intensity, substituted)``: the integers 1-5 and the strings "1"-"5"; anything else is None."""
    if value is None:
        return None, False
    if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 5:
        return value, False
    if isinstance(value, str) and value.strip() in _INTENSITY_STRINGS:
        return _INTENSITY_STRINGS[value.strip()], False
    return None, True


def normalise_labels(raw: Mapping[str, Any]) -> tuple[CatalogLabels, list[str]]:
    """Normalise the label keys of a vision reply (AC6).

    An out-of-list or missing closed value becomes ``other`` and its field is listed as
    substituted. ``tie_type`` and ``rope_material`` are ``none`` (not counted) unless
    ``restraint`` is ``rope``. A present but invalid ``intensity`` is None and counted.
    """
    values: dict[str, Any] = {}
    substituted: list[str] = []
    restraint = _closed("restraint", raw.get("restraint"))[0]
    for field in CLOSED_FIELDS:
        if field in _ROPE_ONLY and restraint != "rope":
            values[field] = "none"
            continue
        value, sub = _closed(field, raw.get(field))
        values[field] = value
        if sub:
            substituted.append(field)
    intensity, sub = _intensity(raw.get("intensity"))
    values["intensity"] = intensity
    if sub:
        substituted.append("intensity")
    return CatalogLabels(**values), substituted


def classify_reply(
    *, content: str | None, refusal: str | None, finish_reason: str | None, description: str | None
) -> tuple[str, str | None]:
    """``(status, error category)`` of one vision reply (AC5a).

    Precedence: refusal, content filter, length, empty content, empty description. A usable
    reply is ``("ok", None)``. A truncated partial-JSON reply never gets here: it fails the
    analyzer's JSON re-ask and is stored as ``failed``/``openai``.
    """
    if refusal:
        return "refused", "refusal"
    if finish_reason == "content_filter":
        return "refused", "content_filter"
    if finish_reason == "length":
        return "empty_reply", "length"
    if content is None or not content.strip():
        return "empty_reply", "empty_content"
    if not (description or "").strip():
        return "empty_reply", "empty_description"
    return "ok", None
