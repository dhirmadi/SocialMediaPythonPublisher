"""CAP-5 (#82): word-trigram similarity between two captions."""

from __future__ import annotations

import pytest

from publisher_v2.utils.captions import trigram_jaccard


class TestTrigramJaccard:
    def test_identical_texts_score_one(self) -> None:
        text = "soft rope steady hands and a gaze that does not flinch"
        assert trigram_jaccard(text, text) == 1.0

    def test_disjoint_texts_score_zero(self) -> None:
        a = "one two three four five six"
        b = "seven eight nine ten eleven twelve"
        assert trigram_jaccard(a, b) == 0.0

    def test_partial_overlap_known_value(self) -> None:
        # a: trigrams {(a b c), (b c d)}; b: {(a b c), (b c e)} → jaccard 1/3
        a = "a b c d"
        b = "a b c e"
        assert trigram_jaccard(a, b) == pytest.approx(1 / 3)

    def test_short_texts_fall_back_to_word_overlap(self) -> None:
        assert trigram_jaccard("rope art", "rope art") == 1.0
        assert trigram_jaccard("rope art", "steel wire") == 0.0

    def test_case_and_punctuation_insensitive(self) -> None:
        assert trigram_jaccard("Soft Rope, steady HANDS here", "soft rope steady hands here") == 1.0
