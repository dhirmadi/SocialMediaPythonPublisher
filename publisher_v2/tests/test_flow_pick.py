"""PUB-133: the pure flow-aware ranker, ``services/flow_pick.py``.

Interface the tests target (the developer implements exactly this):

- ``rank(candidates, rows, image_folder, rng) -> FlowRanking``. ``candidates`` are
  ``(filename, etag)`` pairs, ``rows`` are ``FlowRow`` (``db.image_catalog_store``), ``rng`` is a
  ``random.Random``. No I/O.
- ``FlowRanking.order: list[str]`` (every candidate once) and ``FlowRanking.reason: FlowReason``.
- ``FlowReason`` attributes read here: ``mode`` ("flow"), ``target_location`` (str | None),
  ``run_length`` (r), ``target_length`` (T), ``action`` ("start" on a cold start, else "continue" or
  "switch"), ``previous_intensity`` (newest history entry's), ``chosen_intensity`` (of the top pick),
  ``chosen_tier`` (1-5) and ``tier_counts`` (dict tier -> candidate count; a missing tier means 0).
- Named module constants read here: ``HISTORY_LIMIT`` (30), ``DHASH_MAX_DISTANCE`` (6).

History rows are catalog records (in an archive folder) with ``last_published_at``. ``sha_for(t, n)``
builds a SHA-256 hex whose ``int(sha, 16) % 3 + 3`` is ``t``, so a test fixes the target length T
without depending on which entry of the run is the oldest.
"""

from __future__ import annotations

import hashlib
import random
from datetime import UTC, datetime, timedelta

import pytest

from publisher_v2.db.image_catalog_store import FlowRow
from publisher_v2.services.flow_pick import DHASH_MAX_DISTANCE, HISTORY_LIMIT, FlowRanking, rank

FOLDER = "root"
ARCHIVE = "root/archive"
BASE = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
ZERO = "0000000000000000"
ONES = "ffffffffffffffff"
SHOOT = datetime(2026, 11, 30, 10, 0)  # captured_at columns are naive in the catalog


def sha_for(t: int, n: int = 0) -> str:
    """A 64-char hex SHA-256 whose target length is ``t``; ``n`` makes it unique."""
    assert t in (3, 4, 5)
    return f"{(t - 3) + 3 * n:064x}"


def row(
    filename: str,
    location: str | None = "bedroom",
    *,
    folder: str = FOLDER,
    etag: str | None = None,
    status: str = "ok",
    sha: str | None = None,
    intensity: int | None = None,
    framing: str | None = None,
    dhash: str | None = None,
    captured_at: datetime | None = None,
    published: datetime | None = None,
) -> FlowRow:
    return FlowRow(
        folder=folder,
        filename=filename,
        etag=etag if etag is not None else f"e-{filename}",
        sha256=sha if sha is not None else hashlib.sha256(filename.encode()).hexdigest(),
        status=status,
        location=location,
        intensity=intensity,
        framing=framing,
        dhash=dhash,
        captured_at=captured_at,
        last_published_at=published,
    )


def hist(
    locations: list[str | None],
    *,
    t: int = 4,
    shas: list[str] | None = None,
    intensities: list[int | None] | None = None,
    framings: list[str | None] | None = None,
    dhashes: list[str | None] | None = None,
    captured: list[datetime | None] | None = None,
) -> list[FlowRow]:
    """History records newest-first: entry i was published ``i + 1`` days before BASE."""
    out: list[FlowRow] = []
    for i, location in enumerate(locations):
        out.append(
            row(
                f"h{i}.jpg",
                location,
                folder=ARCHIVE,
                sha=shas[i] if shas else sha_for(t, i),
                intensity=intensities[i] if intensities else None,
                framing=framings[i] if framings else None,
                dhash=dhashes[i] if dhashes else None,
                captured_at=captured[i] if captured else None,
                published=BASE - timedelta(days=i + 1),
            )
        )
    return out


def pool(prefix: str, location: str | None, n: int, **kw: object) -> tuple[list[tuple[str, str]], list[FlowRow]]:
    """``n`` catalogued candidates named ``<prefix><i>.jpg`` with matching rows."""
    names = [f"{prefix}{i}.jpg" for i in range(n)]
    return [(name, f"e-{name}") for name in names], [row(name, location, **kw) for name in names]  # type: ignore[arg-type]


def join(*parts: tuple[list[tuple[str, str]], list[FlowRow]]) -> tuple[list[tuple[str, str]], list[FlowRow]]:
    return [c for cs, _ in parts for c in cs], [r for _, rs in parts for r in rs]


def run(cands: list[tuple[str, str]], rows: list[FlowRow], seed: int = 0, folder: str = FOLDER) -> FlowRanking:
    return rank(cands, rows, folder, random.Random(seed))


def counts(ranking: FlowRanking) -> list[int]:
    return [ranking.reason.tier_counts.get(tier, 0) for tier in (1, 2, 3, 4, 5)]


def test_constants_are_named_and_match_the_spec() -> None:
    assert HISTORY_LIMIT == 30
    assert DHASH_MAX_DISTANCE == 6


def test_history_counts_duplicate_sha_once() -> None:
    """AC7: two records of one sha256 (different folders, both published) are one history entry."""
    a = sha_for(3, 0)
    b = sha_for(3, 1)
    history = [
        row("a1.jpg", "window", folder=ARCHIVE, sha=a, intensity=2, published=BASE - timedelta(days=1)),
        row("a2.jpg", "window", folder="root/keep", sha=a, intensity=2, published=BASE - timedelta(days=5)),
        row("b.jpg", "window", folder=ARCHIVE, sha=b, intensity=2, published=BASE - timedelta(days=3)),
    ]
    cands, rows = join(pool("w", "window", 3), pool("s", "studio", 3))

    ranking = run(cands, rows + history)

    # Counted once: run of 2 (a, b) < T 3, so the run continues. Counted per record it would be 3 and switch.
    assert ranking.reason.run_length == 2
    assert ranking.reason.target_length == 3
    assert ranking.reason.action == "continue"
    assert ranking.reason.target_location == "window"
    assert ranking.reason.previous_intensity == 2


def test_run_continues_in_current_location_below_target() -> None:
    """AC8: history window, window, bed with T = 4 gives r = 2 and the top pick is in window."""
    cands, rows = join(pool("w", "window", 4), pool("b", "bedroom", 4), pool("s", "studio", 4))
    history = hist(["window", "window", "bedroom"], t=4)
    for seed in range(10):
        ranking = run(cands, rows + history, seed)
        assert ranking.order[0].startswith("w")
        assert ranking.reason.mode == "flow"
        assert ranking.reason.target_location == "window"
        assert (ranking.reason.run_length, ranking.reason.target_length) == (2, 4)
        assert ranking.reason.action == "continue"
        assert ranking.reason.chosen_tier == 1


def test_run_length_skips_other_and_null_locations() -> None:
    """AC8: entries with location ``other`` or null are skipped, in the middle and at the head."""
    cands, rows = join(pool("w", "window", 4), pool("b", "bedroom", 4))
    for locations in (
        ["window", "other", "window", None, "bedroom"],
        [None, "other", "window", "window", "bedroom"],
    ):
        ranking = run(cands, rows + hist(locations, t=4))
        assert ranking.reason.target_location == "window", locations
        assert ranking.reason.run_length == 2, locations
        assert ranking.reason.action == "continue", locations
        assert ranking.order[0].startswith("w"), locations


def test_run_switches_to_least_recently_used_location_at_target() -> None:
    """AC9: r >= T switches to the LRU other real location that has at least 3 eligible candidates."""
    cands, rows = join(
        pool("w", "window", 3),
        pool("s", "studio", 3),
        pool("bed", "bedroom", 3),
        pool("a", "attic", 2),  # never used, but only 2 candidates while others have 3
    )
    history = hist(["window", "window", "window", "studio", "bedroom"], t=3)
    for seed in range(10):
        ranking = run(cands, rows + history, seed)
        assert ranking.reason.run_length == 3
        assert ranking.reason.action == "switch"
        assert ranking.reason.target_location == "bedroom", "bedroom was used longest ago"
        assert ranking.order[0].startswith("bed")


def test_switch_prefers_never_used_location_and_breaks_ties_by_name() -> None:
    """AC9: never used counts as oldest; equal ages go by location name ascending."""
    history = hist(["window", "window", "window", "studio"], t=3)
    cands, rows = join(
        pool("w", "window", 3),
        pool("s", "studio", 3),
        pool("a", "attic", 3),
        pool("c", "balcony", 3),
    )
    ranking = run(cands, rows + history)
    assert ranking.reason.action == "switch"
    assert ranking.reason.target_location == "attic", "attic and balcony are never used; attic sorts first"
    assert ranking.order[0].startswith("a")

    cands, rows = join(pool("w", "window", 3), pool("s", "studio", 3), pool("c", "balcony", 3))
    ranking = run(cands, rows + history)
    assert ranking.reason.target_location == "balcony", "a never-used location beats a used one"


def test_run_switches_early_when_location_exhausted() -> None:
    """AC10: below T, a run whose location has no eligible candidate switches by AC9's rule."""
    history = hist(["window", "window", "bedroom"], t=4, dhashes=[ZERO, ZERO, ZERO])

    # No window candidate at all.
    cands, rows = join(pool("s", "studio", 3), pool("b", "bedroom", 3))
    ranking = run(cands, rows + history)
    assert ranking.reason.run_length == 2 and ranking.reason.target_length == 4
    assert ranking.reason.action == "switch"
    assert ranking.reason.target_location == "studio", "studio was never used, bedroom was"

    # Window candidates exist but are all near-duplicates of the history, so none is eligible.
    cands, rows = join(
        pool("w", "window", 3, dhash="0000000000000001"),
        pool("s", "studio", 3),
        pool("b", "bedroom", 3),
    )
    ranking = run(cands, rows + history)
    assert ranking.reason.action == "switch"
    assert ranking.reason.target_location == "studio"
    assert ranking.order[0].startswith("s")


def test_switch_accepts_small_location_when_none_has_three() -> None:
    """AC11: with no other location at 3 eligible candidates, one with 1 or 2 is chosen (LRU among them)."""
    history = hist(["window", "window", "window", "studio"], t=3)
    cands, rows = join(pool("w", "window", 2), pool("s", "studio", 2), pool("b", "bedroom", 1))

    ranking = run(cands, rows + history)

    assert ranking.reason.action == "switch"
    assert ranking.reason.target_location == "bedroom", "never used beats studio"
    assert ranking.order[0] == "b0.jpg"


def test_target_length_from_first_sha_is_stable() -> None:
    """AC12: T = int(first_sha, 16) % 3 + 3, with first_sha the oldest entry of the current run."""
    oldest3 = "0" * 63 + "3"
    oldest4 = "0" * 63 + "4"
    cands, rows = join(pool("w", "window", 3), pool("s", "studio", 3))
    newer = [sha_for(5, 0), sha_for(5, 1)]

    for seed in range(5):
        # T = 3, r = 3: the run is over.
        ranking = run(cands, rows + hist(["window"] * 3, shas=[*newer, oldest3]), seed)
        assert ranking.reason.target_length == 3
        assert ranking.reason.action == "switch"
        assert ranking.reason.target_location == "studio"
        # T = 4, r = 3: it continues.
        ranking = run(cands, rows + hist(["window"] * 3, shas=[*newer, oldest4]), seed)
        assert ranking.reason.target_length == 4
        assert ranking.reason.action == "continue"
        assert ranking.reason.target_location == "window"


def _tier_fixture() -> tuple[list[tuple[str, str]], list[FlowRow], dict[str, int]]:
    cands, rows = join(
        pool("w", "window", 2),  # tier 1
        pool("s", "studio", 2),  # tier 2
        pool("o", "other", 1),  # tier 3
        pool("n", None, 1),  # tier 3
        pool("d", "window", 1, dhash="000000000000003f"),  # tier 4: distance 6 from the newest entry
    )
    uncatalogued = [("u0.jpg", "e-u0.jpg"), ("u1.jpg", "e-u1.jpg"), ("u2.jpg", "e-u2.jpg"), ("u3.jpg", "e-u3.jpg")]
    rows += [
        row("u1.jpg", "window", status="failed"),  # status not ok
        row("u2.jpg", "window", etag="stale-etag"),  # ETag mismatch
        row("u3.jpg", "window", folder=ARCHIVE),  # same name, not in the image folder
    ]  # u0 has no record at all
    tiers = {"w0.jpg": 1, "w1.jpg": 1, "s0.jpg": 2, "s1.jpg": 2, "o0.jpg": 3, "n0.jpg": 3, "d0.jpg": 4}
    tiers.update({"u0.jpg": 5, "u1.jpg": 5, "u2.jpg": 5, "u3.jpg": 5})
    return cands + uncatalogued, rows, tiers


def test_candidates_ordered_by_tier() -> None:
    """AC13: target location, other real location, other/null, near-duplicate, uncatalogued."""
    cands, rows, tiers = _tier_fixture()
    history = hist(["window", "window"], t=4, dhashes=[ZERO, None])
    for seed in range(10):
        ranking = run(cands, rows + history, seed)
        assert [tiers[name] for name in ranking.order] == sorted(tiers[name] for name in ranking.order), seed
        assert counts(ranking) == [2, 2, 2, 1, 4]
        assert ranking.reason.chosen_tier == 1
        assert ranking.order[0] in {"w0.jpg", "w1.jpg"}


def test_near_duplicate_goes_to_tier_four_and_null_dhash_never_matches() -> None:
    """AC14: within Hamming distance 6 of any history entry is tier 4; a null on either side never matches."""
    assert DHASH_MAX_DISTANCE == 6
    history = hist(["window", "window"], t=4, dhashes=[ZERO, ONES])
    c_near, r_near = pool("near", "window", 1, dhash="000000000000003f")  # 6 bits from the newest
    c_far, r_far = pool("far", "window", 1, dhash="000000000000007f")  # 7 bits
    c_null, r_null = pool("nul", "window", 1)  # null dhash
    c_second, r_second = pool("sec", "window", 1, dhash="ffffffffffffffc0")  # 6 bits from the older entry
    c_far2, r_far2 = pool("far2", "window", 1, dhash="ffffffffffffff00")  # 8 bits from the older entry
    cands, rows = join((c_near, r_near), (c_far, r_far), (c_null, r_null), (c_second, r_second), (c_far2, r_far2))

    ranking = run(cands, rows + history)

    assert counts(ranking) == [3, 0, 0, 2, 0]
    assert set(ranking.order[-2:]) == {"near0.jpg", "sec0.jpg"}

    # A history entry with no dhash matches nothing either.
    blind = hist(["window", "window"], t=4)
    c_zero, r_zero = pool("z", "window", 1, dhash=ZERO)
    ranking = run(c_zero + c_null, r_zero + r_null + blind)
    assert counts(ranking) == [2, 0, 0, 0, 0]


def test_soft_score_intensity_framing_and_shoot() -> None:
    """AC15: newest intensity 2: |d| = 3 scores 4, |d| = 1 or null scores 0; framing and shoot add 1 each.

    Each scenario has three zero-score candidates (the top-pick pool) followed in order by the others,
    so everything after the pool slots is the ascending-score tail.
    """
    history = hist(
        ["window", "window", "window"],
        t=5,
        intensities=[2, 3, 3],
        framings=["full_body", "full_body", "close_up"],
        captured=[SHOOT, None, None],
    )

    def zero_pool() -> tuple[list[tuple[str, str]], list[FlowRow]]:
        # intensity 2 / 3 / null all score 0; framing differs from the history; no capture time.
        parts = [
            pool("p0", "window", 1, intensity=2, framing="close_up"),
            pool("p1", "window", 1, intensity=3, framing="close_up"),
            pool("p2", "window", 1, intensity=None, framing=None),
        ]
        return join(*parts)

    def tail(extra: tuple[list[tuple[str, str]], list[FlowRow]], seed: int = 0) -> list[str]:
        cands, rows = join(zero_pool(), extra)
        order = run(cands, rows + history, seed).order
        assert set(order[:3]) == {"p00.jpg", "p10.jpg", "p20.jpg"}
        return order[3:]

    for seed in range(5):
        # Intensity: 4 -> |d| 2 -> score 2; 5 -> |d| 3 -> score 4.
        scores = join(
            pool("q5", "window", 1, intensity=5, framing="close_up"),
            pool("q4", "window", 1, intensity=4, framing="close_up"),
        )
        assert tail(scores, seed) == ["q40.jpg", "q50.jpg"]

        # Framing: the two newest entries and the candidate share "full_body": +1.
        framed = join(pool("f", "window", 1, intensity=2, framing="full_body"))
        assert tail(framed, seed) == ["f0.jpg"]

        # Shoot: captured within 3 hours of the newest entry's capture (either side): +1.
        before = join(pool("sb", "window", 1, intensity=2, framing="close_up", captured_at=SHOOT - timedelta(hours=2)))
        assert tail(before, seed) == ["sb0.jpg"]
        # Outside the window, or without a capture time, nothing is added: these join the pool's score.
        cands, rows = join(
            pool("p0", "window", 1, intensity=2, framing="close_up", captured_at=SHOOT + timedelta(hours=4)),
            pool("p1", "window", 1, intensity=3, framing="close_up"),
            pool("p2", "window", 1, intensity=None, framing=None),
            join(pool("sn", "window", 1, intensity=2, framing="close_up", captured_at=SHOOT + timedelta(hours=2))),
        )
        order = run(cands, rows + history, seed).order
        assert order[-1] == "sn0.jpg"

        # The three add up: intensity 4 + framing 1 + shoot 1 sorts after intensity 4 alone.
        stacked = join(
            pool("q5", "window", 1, intensity=5, framing="close_up"),
            pool("q5fs", "window", 1, intensity=5, framing="full_body", captured_at=SHOOT + timedelta(hours=1)),
        )
        assert tail(stacked, seed) == ["q50.jpg", "q5fs0.jpg"]


def test_seeded_rng_is_deterministic_and_top_pick_from_first_three() -> None:
    """AC16: same seed, same order; the top pick is one of the first min(3, size) of the first non-empty tier."""
    history = hist(["window", "window"], t=5, intensities=[1, 1], captured=[SHOOT, None])
    # Scores 0, 2, 3, 4, 6: distinct, so the sorted order is fixed whatever the shuffle was.
    cands, rows = join(
        pool("c0", "window", 1, intensity=1),
        pool("c1", "window", 1, intensity=3),
        pool("c2", "window", 1, intensity=3, captured_at=SHOOT + timedelta(hours=1)),
        pool("c3", "window", 1, intensity=4),
        pool("c4", "window", 1, intensity=5),
    )
    expected = ["c00.jpg", "c10.jpg", "c20.jpg", "c30.jpg", "c40.jpg"]
    tops: set[str] = set()
    for seed in range(40):
        first = run(cands, rows + history, seed)
        again = run(cands, rows + history, seed)
        assert first.order == again.order
        assert first.reason == again.reason
        top = first.order[0]
        assert top in expected[:3]
        assert first.order[1:] == [name for name in expected if name != top]
        tops.add(top)
    assert len(tops) > 1, "the top pick is drawn with the rng, not always the best"

    # A tier smaller than 3: the pick comes from the tier's own members.
    small_cands, small_rows = join(pool("t", "window", 2), pool("s", "studio", 4))
    for seed in range(20):
        order = run(small_cands, small_rows + history, seed).order
        assert order[0] in {"t0.jpg", "t1.jpg"}


def test_order_contains_every_candidate_once() -> None:
    """AC16: ``order`` is a permutation of the candidates, whatever mix of tiers and rows."""
    cands, rows, _tiers = _tier_fixture()
    extra_rows = hist(["window", "window"], t=4, dhashes=[ZERO, None]) + [row("gone.jpg", "window")]
    for seed in range(15):
        order = run(cands, rows + extra_rows, seed).order
        assert sorted(order) == sorted(name for name, _ in cands)
        assert len(order) == len(set(order))

    # Nothing is catalogued and there is no history at all: still every candidate, once.
    bare = [(f"x{i}.jpg", f"e{i}") for i in range(6)]
    assert sorted(run(bare, []).order) == sorted(name for name, _ in bare)


def test_cold_start_targets_location_with_most_candidates() -> None:
    """AC17: no real location in history: the real location with most eligible candidates, ties by name."""
    cands, rows = join(
        pool("s", "studio", 3),
        pool("b", "bedroom", 4),
        pool("a", "attic", 4),
        pool("o", "other", 6),  # not a real location, however many there are
    )
    for history in (
        [],
        # Records without last_published_at are not history; entries without a real location do not start a run.
        [row("old.jpg", "window", folder=ARCHIVE), row("old2.jpg", "bedroom", folder=ARCHIVE)],
        hist(["other", None], t=4),
    ):
        for seed in range(5):
            ranking = run(cands, rows + history, seed)
            assert ranking.reason.action == "start"
            assert ranking.reason.run_length == 0
            assert ranking.reason.target_location == "attic", "attic and bedroom tie on 4; attic sorts first"
            assert ranking.order[0].startswith("a")
            assert ranking.reason.chosen_tier == 1


@pytest.mark.parametrize(
    ("image_folder", "row_folder"),
    [("/root/", "root"), ("root", "root"), ("/root", "root"), ("root/", "/root/")],
)
def test_folder_slashes_are_normalised(image_folder: str, row_folder: str) -> None:
    """AC22: leading and trailing slashes are stripped on both sides before folders are compared."""
    cands, rows = pool("w", "window", 3, folder=row_folder)
    ranking = run(cands, rows, folder=image_folder)
    assert counts(ranking) == [3, 0, 0, 0, 0]
    assert ranking.reason.target_location == "window"


def test_malformed_catalog_value_falls_back_to_random_instead_of_raising() -> None:
    """A non-hex dhash in the catalog must never block a pick (security review)."""
    from publisher_v2.services.flow_pick import pick_order

    history = hist(["window", "window"], t=4, dhashes=["not-hex", None])
    cands, rows = pool("c", "window", 3, dhash="000000000000003f")
    outcome = pick_order(cands, history + rows, FOLDER, random.Random(1))
    assert outcome.log_fields["mode"] == "random_fallback"
    assert outcome.log_fields["reason"] == "catalog_read_error"
    assert outcome.log_fields["error"] == "ValueError"
    assert sorted(outcome.order) == sorted(n for n, _ in cands)
