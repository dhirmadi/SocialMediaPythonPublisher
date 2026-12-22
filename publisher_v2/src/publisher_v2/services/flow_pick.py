"""Flow-aware image pick (PUB-133): a pure ranker over the catalog's publish history.

``rank`` orders a listing so the image that best continues the flow (a few days in one
location, intensity changing gradually) comes first. There is no I/O and no stored queue: the
flow follows from ``last_published_at`` on the catalog rows. ``pick_order`` wraps it with the
random fallback and the log and preview descriptions.
"""

from __future__ import annotations

import dataclasses
import random
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from publisher_v2.db.image_catalog_store import FlowRow

HISTORY_LIMIT = 30  # distinct SHA-256 values remembered
DHASH_MAX_DISTANCE = 6  # Hamming distance at or below which two images are near-duplicates
MIN_RUN_LENGTH = 3  # target run length is int(first_sha, 16) % RUN_LENGTH_SPAN + MIN_RUN_LENGTH
RUN_LENGTH_SPAN = 3
MIN_SWITCH_CANDIDATES = 3  # a location this size is preferred when switching
INTENSITY_FREE_STEP = 1  # an intensity change up to this scores 0
INTENSITY_WEIGHT = 2
FRAMING_PENALTY = 1
SHOOT_PENALTY = 1
SHOOT_WINDOW = timedelta(hours=3)
TOP_POOL = 3  # the top pick is drawn from this many of the first non-empty tier
OTHER_LOCATION = "other"

TIER_TARGET, TIER_REAL, TIER_OTHER, TIER_DUPLICATE, TIER_UNCATALOGUED = 1, 2, 3, 4, 5

FALLBACK_REASONS = (
    "disabled",
    "no_database",
    "storage_not_managed",
    "catalog_read_error",
    "catalog_empty",
    "no_catalogued_candidates",
)


@dataclasses.dataclass(frozen=True)
class FlowReason:
    """Why the ranking looks the way it does."""

    mode: str
    target_location: str | None
    run_length: int
    target_length: int | None
    action: str  # "start", "continue" or "switch"
    previous_intensity: int | None
    chosen_intensity: int | None
    chosen_tier: int
    tier_counts: dict[int, int]


@dataclasses.dataclass(frozen=True)
class FlowRanking:
    """``order`` holds every candidate exactly once, best first."""

    order: list[str]
    reason: FlowReason


@dataclasses.dataclass(frozen=True)
class PickOutcome:
    """An automatic pick: the order, the ``flow_pick`` log fields and the preview summary."""

    order: list[str]
    log_fields: dict[str, Any]
    summary: str


@dataclasses.dataclass(frozen=True)
class _Entry:
    sha: str
    at: datetime
    location: str | None
    intensity: int | None
    framing: str | None
    dhash: str | None
    captured_at: datetime | None


def _norm(folder: str) -> str:
    return folder.strip("/")


def _etag(value: str | None) -> str:
    return (value or "").strip('"')


def _is_real(location: str | None) -> bool:
    return location is not None and location != OTHER_LOCATION


def _distance(a: str, b: str) -> int:
    return (int(a, 16) ^ int(b, 16)).bit_count()


def _history(rows: Sequence[FlowRow]) -> list[_Entry]:
    """The last ``HISTORY_LIMIT`` distinct SHA-256 values by their latest publish, newest first."""
    latest: dict[str, datetime] = {}
    for r in rows:
        if r.sha256 and r.last_published_at is not None:
            seen = latest.get(r.sha256)
            if seen is None or _key(r.last_published_at) > _key(seen):
                latest[r.sha256] = r.last_published_at
    newest = sorted(latest.items(), key=lambda item: (_key(item[1]), item[0]), reverse=True)[:HISTORY_LIMIT]
    labelled: dict[str, FlowRow] = {}
    wanted = {sha for sha, _ in newest}
    for r in sorted(rows, key=lambda x: (x.folder, x.filename)):
        if r.sha256 in wanted and r.status == "ok" and r.sha256 not in labelled:
            labelled[r.sha256] = r
    out: list[_Entry] = []
    for sha, at in newest:
        src = labelled.get(sha)
        out.append(
            _Entry(
                sha,
                at,
                src.location if src else None,
                src.intensity if src else None,
                src.framing if src else None,
                src.dhash if src else None,
                src.captured_at if src else None,
            )
        )
    return out


def _key(moment: datetime) -> float:
    """Sortable value for naive (UTC) and aware datetimes alike."""
    return (moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment).timestamp()


def _current_run(history: list[_Entry]) -> tuple[str | None, int, str | None]:
    """The run's location, its length and the SHA-256 of its oldest entry."""
    location: str | None = None
    length = 0
    first_sha: str | None = None
    for entry in history:
        if not _is_real(entry.location):
            continue
        if location is None:
            location = entry.location
        elif entry.location != location:
            break
        length += 1
        first_sha = entry.sha
    return location, length, first_sha


def _soft_score(row: FlowRow, history: list[_Entry]) -> int:
    if not history:
        return 0
    newest = history[0]
    score = 0
    if row.intensity is not None and newest.intensity is not None:
        score += INTENSITY_WEIGHT * max(0, abs(row.intensity - newest.intensity) - INTENSITY_FREE_STEP)
    if len(history) >= 2 and row.framing is not None and row.framing == newest.framing == history[1].framing:
        score += FRAMING_PENALTY
    if (
        row.captured_at is not None
        and newest.captured_at is not None
        and abs(row.captured_at - newest.captured_at) <= SHOOT_WINDOW
    ):
        score += SHOOT_PENALTY
    return score


def _choose_target(
    history: list[_Entry], eligible_by_location: dict[str, int], run_location: str | None, run: int, target_length: int
) -> tuple[str | None, str]:
    """The target location and the action (``start``, ``continue`` or ``switch``)."""
    if run_location is None:
        if not eligible_by_location:
            return None, "start"
        best = min(eligible_by_location, key=lambda loc: (-eligible_by_location[loc], loc))
        return best, "start"
    if run < target_length and eligible_by_location.get(run_location, 0) > 0:
        return run_location, "continue"
    others = {loc: n for loc, n in eligible_by_location.items() if loc != run_location}
    if not others:
        if eligible_by_location.get(run_location, 0) > 0:
            return run_location, "continue"
        return None, "switch"
    roomy = {loc for loc, n in others.items() if n >= MIN_SWITCH_CANDIDATES} or set(others)
    last_used: dict[str, int] = {}
    for index, entry in enumerate(history):
        if entry.location is not None:
            last_used.setdefault(entry.location, index)
    # A larger index is a longer-ago use; never used is the oldest of all.
    best = min(roomy, key=lambda loc: (-last_used.get(loc, len(history) + 1), loc))
    return best, "switch"


def rank(
    candidates: Sequence[tuple[str, str]], rows: Sequence[FlowRow], image_folder: str, rng: random.Random
) -> FlowRanking:
    """Rank ``(filename, etag)`` candidates for the flow; every candidate appears once in ``order``."""
    folder = _norm(image_folder)
    by_name = {r.filename: r for r in rows if _norm(r.folder) == folder}
    history = _history(rows)
    history_dhashes = [e.dhash for e in history if e.dhash]

    catalogued: dict[str, FlowRow] = {}
    for name, etag in candidates:
        row = by_name.get(name)
        if row is not None and row.status == "ok" and _etag(row.etag) == _etag(etag):
            catalogued[name] = row

    def duplicate(row: FlowRow) -> bool:
        return bool(row.dhash) and any(_distance(row.dhash, h) <= DHASH_MAX_DISTANCE for h in history_dhashes)  # type: ignore[arg-type]

    eligible = {name: row for name, row in catalogued.items() if not duplicate(row)}
    per_location: dict[str, int] = {}
    for row in eligible.values():
        if row.location is not None and _is_real(row.location):
            per_location[row.location] = per_location.get(row.location, 0) + 1

    run_location, run, first_sha = _current_run(history)
    target_length = int(first_sha, 16) % RUN_LENGTH_SPAN + MIN_RUN_LENGTH if first_sha else None
    target, action = _choose_target(history, per_location, run_location, run, target_length or 0)

    def tier(name: str) -> int:
        if name not in catalogued:
            return TIER_UNCATALOGUED
        if name not in eligible:
            return TIER_DUPLICATE
        location = catalogued[name].location
        if not _is_real(location):
            return TIER_OTHER
        return TIER_TARGET if location == target else TIER_REAL

    names = [name for name, _ in candidates]
    rng.shuffle(names)
    keyed = {name: (tier(name), _soft_score(catalogued[name], history) if name in catalogued else 0) for name in names}
    names.sort(key=lambda name: keyed[name])
    counts: dict[int, int] = {}
    for name in names:
        counts[keyed[name][0]] = counts.get(keyed[name][0], 0) + 1
    chosen_tier = 0
    if names:
        chosen_tier = keyed[names[0]][0]
        pool = min(TOP_POOL, counts[chosen_tier])
        names.insert(0, names.pop(rng.randrange(pool)))
    top = catalogued.get(names[0]) if names else None
    reason = FlowReason(
        mode="flow",
        target_location=target,
        run_length=run,
        target_length=target_length,
        action=action,
        previous_intensity=history[0].intensity if history else None,
        chosen_intensity=top.intensity if top else None,
        chosen_tier=chosen_tier,
        tier_counts=counts,
    )
    return FlowRanking(names, reason)


def _fmt(value: object) -> str:
    return "?" if value is None else str(value)


def describe(reason: FlowReason) -> str:
    """One-line summary for preview, e.g. ``flow: window, run 3/4 (continue), intensity 2→3, tier 1``."""
    return (
        f"flow: {reason.target_location or 'none'}, run {reason.run_length}/{_fmt(reason.target_length)} "
        f"({reason.action}), intensity {_fmt(reason.previous_intensity)}→{_fmt(reason.chosen_intensity)}, "
        f"tier {reason.chosen_tier}"
    )


def pick_order(
    candidates: Sequence[tuple[str, str]],
    rows: Sequence[FlowRow] | None,
    image_folder: str,
    rng: random.Random,
    *,
    fallback: str | None = None,
    error: str | None = None,
) -> PickOutcome:
    """Ranked order, or today's random order with the fallback reason.

    ``fallback`` is a reason decided by the caller (disabled, no database, storage not managed,
    catalog read error); ``rows`` is None when the snapshot was not read. ``error`` is an
    exception class name only. Log fields carry no filename, URL or secret.
    """
    count = len(candidates)
    if fallback is None and not rows:
        fallback = "catalog_empty"
    ranking: FlowRanking | None = None
    if fallback is None:
        try:
            ranking = rank(candidates, rows or [], image_folder, rng)
        except (ValueError, TypeError) as exc:  # a malformed catalog value must never block a pick
            fallback, error = "catalog_read_error", type(exc).__name__
        if ranking is not None and fallback is None and ranking.reason.chosen_tier in (TIER_UNCATALOGUED, 0):
            fallback = "no_catalogued_candidates"
    if ranking is None or fallback is not None:
        names = [name for name, _ in candidates]
        rng.shuffle(names)
        fields: dict[str, Any] = {"mode": "random_fallback", "reason": fallback, "candidates": count}
        if error:
            fields["error"] = error
        return PickOutcome(names, fields, f"random: {fallback}")
    reason = ranking.reason
    fields = {
        "mode": "flow",
        "target_location": reason.target_location,
        "run_length": reason.run_length,
        "target_length": reason.target_length,
        "action": reason.action,
        "previous_intensity": reason.previous_intensity,
        "chosen_intensity": reason.chosen_intensity,
        "chosen_tier": reason.chosen_tier,
        "tier_counts": {str(t): n for t, n in sorted(reason.tier_counts.items())},
        "candidates": count,
    }
    return PickOutcome(ranking.order, fields, describe(reason))
