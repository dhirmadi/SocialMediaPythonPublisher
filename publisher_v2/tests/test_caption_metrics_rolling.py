"""PUB-102 AC3: the rolling-evaluation metrics in ``utils/caption_metrics.py``.

Every expected value below is computed by hand in the test that uses it, never
by running the implementation. Tokenization is the shared ``words`` helper
(lowercased, punctuation-insensitive), so ``"light."`` and ``"light!"`` are the
same last word.

Conventions this file pins for the implementer:

- ``top_content_word`` and ``word_share`` count captions that contain the word
  as a whole token, not as a substring (``"quietly"`` does not contain
  ``"quiet"``).
- Every share is ``0.0`` for an empty input, like the existing metrics.
- ``PHOTOGRAPHER_HANDLING_RE`` and ``VIEWER_FANTASY_RE`` are module-level
  compiled patterns; a caption counts when the pattern finds a match in it.
"""

from __future__ import annotations

import re
from typing import Any

from publisher_v2.utils import caption_metrics


def _fn(name: str) -> Any:
    """The named AC3 member of ``caption_metrics``, failing as an assertion when it is missing."""
    member = getattr(caption_metrics, name, None)
    assert member is not None, f"caption_metrics has no {name} (PUB-102 AC3)"
    return member


# --- top_content_word / word_share --------------------------------------------


def test_top_content_word_and_word_share() -> None:
    top_content_word = _fn("top_content_word")
    word_share = _fn("word_share")

    assert top_content_word([]) == ("", 0.0)

    # quiet: captions 1, 2, 3 (caption 3 has the token "quiet"; "quietly" is a
    # different token) -> 3/4. frame: captions 1 and 4 -> 2/4. Everything else 1/4.
    captions = ["The quiet frame holds.", "A quiet room.", "Quiet again, quietly.", "Frame by frame."]
    assert top_content_word(captions) == ("quiet", 0.75)
    assert word_share(captions, "quiet") == 0.75
    assert word_share(captions, "frame") == 0.5, "a word counts once per caption, however often it occurs"

    # Ties break alphabetically: light and rope are both in 2/2.
    assert top_content_word(["Rope and light.", "Light and rope."]) == ("light", 1.0)

    # At least four letters: "red" (3/3) is too short; cord/rope/silk tie at 1/3.
    word, share = top_content_word(["Red rope.", "Red cord.", "Red silk."])
    assert word == "cord"
    assert abs(share - 1 / 3) < 1e-9

    # STOPWORDS are excluded even when long: "their" (3/3) is a stopword.
    word, share = top_content_word(["Their rope.", "Their knot.", "Their silk."])
    assert word == "knot"
    assert abs(share - 1 / 3) < 1e-9

    # Alphabetic only: "2024" and "1999" are in 2/2 but are not words.
    assert top_content_word(["Frame 2024 1999.", "1999 again 2024."]) == ("again", 0.5)

    # word_share is whole-token, case-insensitive, and 0.0 on no captions.
    assert word_share(["Quietly."], "quiet") == 0.0
    assert word_share(["Quiet."], "quiet") == 1.0
    assert word_share([], "quiet") == 0.0


# --- repeated_ending_share / shared_ending_share ------------------------------


def test_repeated_and_shared_ending_shares() -> None:
    repeated_ending_share = _fn("repeated_ending_share")
    shared_ending_share = _fn("shared_ending_share")

    # One group per photo, two platforms each. Last three words:
    #   A1 for the light   A2 for the light     -> shared within group A
    #   B1 at her hip      B2 floor warm lamp   -> not shared
    #   C1 at her hip      C2 for the light     -> not shared WITHIN group C,
    #                                              although each recurs elsewhere
    groups = [
        ["We wait for the light.", "Then she waits for the light!"],
        ["A knot at her hip.", "Cold floor, warm lamp."],
        ["The rope at her hip.", "We wait for the light."],
    ]
    assert abs(shared_ending_share(groups) - 1 / 3) < 1e-9
    assert shared_ending_share([]) == 0.0
    assert shared_ending_share([["We wait for the light."]]) == 0.0, "a single caption shares nothing"

    # Flattened, every caption but B2 ends like another one: 5/6.
    flat = [caption for group in groups for caption in group]
    assert abs(repeated_ending_share(flat) - 5 / 6) < 1e-9
    assert repeated_ending_share([]) == 0.0
    assert repeated_ending_share(["We wait for the light.", "A knot at her hip."]) == 0.0

    # n selects the ending length: "her hip" repeats at n=2, but
    # "at her hip" / "touch her hip" differ at n=3.
    hips = ["Look at her hip.", "Touch her hip.", "Cold lamp tonight."]
    assert abs(repeated_ending_share(hips, n=2) - 2 / 3) < 1e-9
    assert repeated_ending_share(hips, n=3) == 0.0
    assert repeated_ending_share(hips) == 0.0, "the default ending length is three words"


# --- lexicon shares -----------------------------------------------------------

HANDLING_POSITIVES = [
    "I tied her wrists before the light changed.",  # tying
    "I touched her shoulder before the shot.",  # touching
    "I turned her toward the window.",  # positioning
    "I told her to lift her chin.",  # directing
]
FANTASY_POSITIVES = [
    "Imagine your hands on the rope.",  # placing the viewer
    "What would you do next?",  # asking the viewer
    "Picture yourself kneeling beside her.",  # placing the viewer
]
NEUTRAL = [
    "She holds the pose; I wait for the light.",
    "Look at the knot at her hip.",
]


def test_photographer_handling_share_flags_first_person_handling() -> None:
    share = _fn("photographer_handling_share")
    pattern = _fn("PHOTOGRAPHER_HANDLING_RE")
    assert isinstance(pattern, re.Pattern)

    for caption in HANDLING_POSITIVES:
        assert share([caption]) == 1.0, f"first-person handling not flagged: {caption!r}"
    for caption in NEUTRAL + FANTASY_POSITIVES:
        assert share([caption]) == 0.0, f"flagged as handling but is not: {caption!r}"

    # 2 handling out of 4 captions.
    assert share(HANDLING_POSITIVES[:2] + NEUTRAL) == 0.5
    assert share([]) == 0.0


def test_viewer_fantasy_share_flags_viewer_invitations() -> None:
    share = _fn("viewer_fantasy_share")
    pattern = _fn("VIEWER_FANTASY_RE")
    assert isinstance(pattern, re.Pattern)

    for caption in FANTASY_POSITIVES:
        assert share([caption]) == 1.0, f"viewer invitation not flagged: {caption!r}"
    for caption in NEUTRAL + HANDLING_POSITIVES:
        assert share([caption]) == 0.0, f"flagged as a viewer invitation but is not: {caption!r}"

    # 2 invitations out of 4 captions.
    assert share(FANTASY_POSITIVES[:2] + NEUTRAL) == 0.5
    assert share([]) == 0.0


def test_handling_lexicon_ignores_lights_and_props() -> None:
    """AC3: verbs shared with lights and props count only with "her" as the object; contracted forms count."""
    handling = _fn("photographer_handling_share")
    fantasy = _fn("viewer_fantasy_share")

    not_handling = [
        "I adjusted the lamp twice.",
        "I pulled the curtain back.",
        "I lay on the floor for this angle.",
        "I position the light low.",
        "I guided the light with a flag.",
        "My hands were cold.",
    ]
    for caption in not_handling:
        assert handling([caption]) == 0.0, f"flagged a light/prop/self action as handling: {caption!r}"

    is_handling = [
        "I posed her by the window.",
        "I placed her hands on the beam.",
        "I had her kneel.",
        "I'd tied her wrists.",
        "I was tying the last knot on her.",
    ]
    for caption in is_handling:
        assert handling([caption]) == 1.0, f"first-person handling not flagged: {caption!r}"

    # Curly and straight apostrophes alike place the viewer in the scene.
    assert fantasy(["You\u2019d feel it"]) == 1.0, "curly apostrophe viewer invitation not flagged"
    assert fantasy(["You'd feel it"]) == 1.0, "straight apostrophe viewer invitation not flagged"
