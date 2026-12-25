#!/usr/bin/env python3
r"""Caption evaluation harness (PUB-049).

Seven modes, one script:

``--offline`` (the CI mode)
    Reads the committed fixtures only. It re-renders every fixture analysis
    through the real ``CaptionGeneratorOpenAI._build_multi_prompt`` as a
    rendering-regression smoke check, scores the committed ``snapshot.json``
    with ``publisher_v2.utils.caption_metrics``, prints the score table, and
    checks every metric against its bar in ``caption_eval_thresholds.json``.
    Exit codes: 0 when every metric is within its bar; 3 when a bar was missed,
    even if another metric has no bar; 1 when no bar was missed but a metric has
    none, and for any crash; 2 when a prompt does not render. It makes zero
    network calls, needs no API key, and touches no storage, publisher, state or
    cache — it only reads files.

``--nightly`` (the budgeted mode)
    Regenerates ``snapshot.json`` for the twenty fixture analyses with the real
    caption generator (``OPENAI_API_KEY`` from the environment, as every other
    script here reads it), scores it, and writes ``snapshot.json`` plus a
    ``report.md`` holding the score table and the diff against the committed
    snapshot into ``--out``. It writes files and nothing else; the scheduled
    workflow uploads them as an artifact. This script holds no forge credentials
    and calls no forge API.

    It captions only the history platforms that have their own entry in the
    static ``platform_captions`` registry (``generic`` does not count), so a
    retired platform's history file is not captioned in the generic style; with
    none, it captions ``telegram`` (PUB-134). It passes no model: the run uses
    the publisher's built-in default models, and each snapshot records them as
    ``caption_model`` and ``vision_model`` (the vision model also judges the
    best-of-n drafts), echoed in the report's ``Models:`` line.

``--generate-thresholds`` (the deliberate, human-invoked mode)
    Scores one or more snapshots and writes the derived bars to ``--out``.
    Given ``--snapshot`` several times (PUB-080), the bars derive from the
    worst score per metric across all of them, so every run passes. Never run as
    part of a nightly regeneration: a snapshot and the bars derived from it must
    move in separate, reviewed steps, or ordinary run-to-run model variance
    silently re-baselines CI.

``--rolling`` (the production-shaped mode, PUB-102)
    Runs ``--runs`` independent passes (default 5), one after another. Each
    pass captions the fixture analyses in name order through
    ``AIService.create_multi_caption_pair_from_analysis`` and feeds every
    caption back as that pass's own history (capped at the caption-history
    ``window_size``) and every angle into its angle history, the way successive
    production publishes do; the fixture history is not used. The tenant file
    (``--tenant``, JSON with ``system_prompt``, ``role_prompt``,
    ``voice_profile`` and optional ``voice_profile_tags``) supplies the prompts
    and the voice examples; without it the committed synthetic
    ``tenant_example.json`` is used. Pass ``i`` writes ``run_<i>.json``, and
    ``report.md`` holds the per-run and mean metric table. Report only: there
    are no bars. Needs ``OPENAI_API_KEY``.

    WARNING: this repository is public. A real tenant file must live under
    ``build/`` (gitignored) or outside the checkout, never anywhere it could be
    committed. The script never writes or prints the tenant's prompt or
    voice-profile text.

``--score`` (offline, PUB-102)
    Reads the ``run_*.json`` files of one or more ``--rolling`` output
    directories and prints one mean row per directory, so two arms (say, main
    and a branch) compare side by side. No network calls, no API key.

``--calibrate`` (the judge check, PUB-103)
    Reads an owner-scored judged set (``{"items": [{"id", "analysis",
    "caption", "owner_score", "arm"?}]}``), scores every caption with
    ``CaptionJudge`` against the tenant file's ``system_prompt`` and sampled
    voice profile, and prints the item count, the Spearman rank correlation
    with the owner's scores, the share within one point, the per-arm means and
    whether the judge is accepted (Spearman >= 0.6). Writes ``calibration.json``
    beside the file. Needs ``OPENAI_API_KEY``. The judged set holds the owner's
    scores and real captions: like a tenant file, never commit it.

``--judge`` (judge scores per arm, PUB-103)
    Scores every non-empty caption in the ``run_*.json`` files of one or more
    ``--rolling`` directories with ``CaptionJudge`` and prints one row per
    directory: mean score, share scoring 4-5, share scoring 1-2, caption count.
    Writes ``judge.json`` into each directory. Needs ``OPENAI_API_KEY``.

    Both judge modes default to the configured ``vision_model``
    (``--judge-model`` overrides it) and never print caption, persona or
    reason text.

Usage::

    PYTHONPATH=publisher_v2/src uv run python scripts/caption_eval.py --offline
    PYTHONPATH=publisher_v2/src uv run python scripts/caption_eval.py --nightly --out build/caption-eval
    PYTHONPATH=publisher_v2/src uv run python scripts/caption_eval.py --generate-thresholds \\
        --snapshot publisher_v2/tests/fixtures/captions/baseline_runs/run1.json \\
        --snapshot publisher_v2/tests/fixtures/captions/baseline_runs/run2.json \\
        --out publisher_v2/tests/fixtures/captions/caption_eval_thresholds.json
    PYTHONPATH=publisher_v2/src uv run python scripts/caption_eval.py --rolling --out build/rolling/main \\
        --runs 5 --tenant build/tenant.json
    PYTHONPATH=publisher_v2/src uv run python scripts/caption_eval.py --score build/rolling/main build/rolling/branch
    PYTHONPATH=publisher_v2/src uv run python scripts/caption_eval.py --calibrate build/judged/judged.json \\
        --tenant build/tenant.json
    PYTHONPATH=publisher_v2/src uv run python scripts/caption_eval.py --judge build/rolling/main build/rolling/branch \\
        --tenant build/tenant.json
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import difflib
import json
import math
import os
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FIXTURES = REPO_ROOT / "publisher_v2" / "tests" / "fixtures" / "captions"
DEFAULT_SNAPSHOT = DEFAULT_FIXTURES / "snapshot.json"
DEFAULT_THRESHOLDS = DEFAULT_FIXTURES / "caption_eval_thresholds.json"

if str(REPO_ROOT / "publisher_v2" / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "publisher_v2" / "src"))

from publisher_v2.config.static_loader import get_static_config  # noqa: E402
from publisher_v2.core.exceptions import AIServiceError, ConfigurationError  # noqa: E402
from publisher_v2.core.models import CaptionSpec, ImageAnalysis  # noqa: E402
from publisher_v2.utils import caption_metrics as metrics  # noqa: E402
from publisher_v2.utils.captions import angle_history_depth  # noqa: E402

# Metrics whose bar is crossed by rising, and those crossed by falling (AC4).
MAX_METRICS: tuple[str, ...] = (
    "opener_closer_trigram_share",
    "two_sentence_emoji_rhythm_share",
    "tells_lexicon_hit_rate",
    "tfidf_bigram_cosine",
    "vision_field_overlap",
    "closing_question_share",  # PUB-094
)
MIN_METRICS: tuple[str, ...] = (
    "sentence_count_variance",
    "word_count_variance",
    "distinct_1",
    "distinct_2",
)

# The multiplicative margin ``--generate-thresholds`` applies (spec AC6).
MARGIN = 0.10
# NON-DEGENERACY FLOOR for a "max" bar derived from a score of exactly 0.0.
# 0.0 * 1.1 is still 0.0, and the gate compares with strict ``score > value``,
# so such a bar fails on ANY nonzero score at all. The floor stops that.
#
# It is NOT a tolerance and buys no meaningful headroom: the snapshot pools 40
# captions (20 fixtures x the two nightly platforms, PUB-134), so the smallest
# nonzero rate a "max" metric can report is 1/40 = 0.025, already above this
# floor. Do not read it as "a same-quality re-run cannot go red" — for the
# zero-scoring metrics, a re-run that trips the metric even once IS red, which
# is the intended strictness.
#
# A "min" bar of 0.0 needs no floor: ``0.0 < 0.0`` is false, so it is not
# degenerate.
ZERO_BAR_EPSILON = 0.01

# Stands in for the tenant's ``content.hashtag_string`` for the platforms whose
# static style has the hashtag flag on. There is no tenant in this harness, so
# the snapshot is generated against this fixed string; changing it changes the
# prompt and means regenerating the snapshot.
FIXTURE_HASHTAG_STRING = "#rope #shibari"

# Config the loader hard-requires but this harness never uses: it touches no
# storage and no publisher, only fixture files and the caption API. Without
# these, ``load_application_config`` raises before the nightly reaches OpenAI,
# and the scheduled workflow supplies only OPENAI_API_KEY. The endpoint uses the
# reserved ``.invalid`` domain, so a mistaken call reaches no real host. Mirrors what
# ``scripts/caption_sample.py`` already does for the same reason.
_UNUSED_ENV_PLACEHOLDERS: dict[str, str] = {
    "STORAGE_PATHS": '{"root": "/unused"}',
    "PUBLISHERS": '[{"type": "telegram", "channel_id": "@unused"}]',
    "STORAGE_PROVIDER": "managed",
    "R2_ACCESS_KEY_ID": "unused",
    "R2_SECRET_ACCESS_KEY": "unused",  # pragma: allowlist secret
    "R2_ENDPOINT_URL": "https://unused.invalid",
    "R2_BUCKET_NAME": "unused",
    "TELEGRAM_BOT_TOKEN": "unused",
    "EMAIL_PASSWORD": "unused",  # pragma: allowlist secret
    "OPENAI_SETTINGS": "{}",
}


# --- fixtures ---------------------------------------------------------------


def load_analyses(fixtures: Path) -> dict[str, ImageAnalysis]:
    """Load every ``analyses/*.json`` field dump, keyed by its stem (``a01``...)."""
    known = {f.name for f in dataclasses.fields(ImageAnalysis)}
    analyses: dict[str, ImageAnalysis] = {}
    for path in sorted((fixtures / "analyses").glob("*.json")):
        raw = json.loads(path.read_text(encoding="utf-8"))
        analyses[path.stem] = ImageAnalysis(**{k: v for k, v in raw.items() if k in known})
    return analyses


def load_history(fixtures: Path) -> dict[str, list[str]]:
    """Load the per-platform published-caption history fixtures."""
    history: dict[str, list[str]] = {}
    for path in sorted((fixtures / "history").glob("*.json")):
        raw = json.loads(path.read_text(encoding="utf-8"))
        history[raw.get("platform", path.stem)] = list(raw.get("captions", []))
    return history


def build_specs(platforms: list[str]) -> dict[str, CaptionSpec]:
    """Build a :class:`CaptionSpec` per platform, resolved the way production resolves it.

    ``PlatformCaptionStyle.hashtags`` is a **bool flag**, not a hashtag string:
    ``CaptionSpec.for_platforms`` turns it into ``config.content.hashtag_string
    if style_cfg.hashtags else ""``. Reading the flag as text renders the
    literal ``Include hashtags: True.`` into the prompt, which would make this
    harness score captions produced by a prompt production never emits.

    There is no tenant here, so the tenant-supplied halves are fixture
    constants standing in for a specific tenant shape, documented rather than
    guessed:

    * ``hashtags`` — :data:`FIXTURE_HASHTAG_STRING` when the flag is on.
    * ``examples`` — empty: a tenant with no voice profile (#138 ships no
      static examples, so the tenant profile is the only source).
    * ``smart_hashtags`` — ``False``: a tenant with PUB-028 smart hashtags off.

    Change any of these and the snapshot must be regenerated, because the
    prompt changes.
    """
    from publisher_v2.config.static_loader import get_static_config

    registry = get_static_config().ai_prompts.platform_captions
    specs: dict[str, CaptionSpec] = {}
    for platform in platforms:
        entry = registry.get(platform) or registry["generic"]
        specs[platform] = CaptionSpec(
            platform=platform,
            style=entry.style,
            hashtags=FIXTURE_HASHTAG_STRING if entry.hashtags else "",
            max_length=entry.max_length,
            examples=(),
            guidance=entry.guidance,
            smart_hashtags=False,
            closing=entry.closing,
        )
    return specs


def nightly_platforms(history: dict[str, list[str]]) -> list[str]:
    """The platforms the nightly captions (PUB-134): history platforms with their own registry entry.

    A platform has its own entry when its name is a key of the static
    ``platform_captions`` registry other than ``generic``; a retired platform
    (``instagram``) would otherwise be captioned in the ``generic`` style, a
    prompt no tenant receives. Sorted; ``["telegram"]`` when none qualifies.
    """
    registry = get_static_config().ai_prompts.platform_captions
    own = sorted(platform for platform in history if platform != "generic" and platform in registry)
    return own or ["telegram"]


def role_prompt() -> str:
    """The real caption role prompt from the static config."""
    from publisher_v2.config.static_loader import get_static_config

    return get_static_config().ai_prompts.caption.role or ""


# --- scoring ----------------------------------------------------------------


def score_snapshot(snapshot: dict[str, Any], fixtures: Path) -> dict[str, float]:
    """Score a snapshot into the ten-metric table the thresholds file mirrors.

    Set-level metrics run over every caption in the snapshot; the two
    per-caption metrics (TF-IDF cosine to that platform's history, overlap with
    the caption's own vision analysis) are averaged over the snapshot.
    """
    analyses = load_analyses(fixtures)
    history = load_history(fixtures)

    captions: list[str] = []
    cosines: list[float] = []
    overlaps: list[float] = []
    for entry in snapshot.get("entries", []):
        analysis = analyses.get(str(entry.get("analysis", "")))
        for platform, caption in (entry.get("captions") or {}).items():
            if not caption:
                continue
            captions.append(caption)
            if history.get(platform):
                cosines.append(metrics.tfidf_bigram_cosine(caption, history[platform]))
            if analysis is not None:
                overlaps.append(metrics.vision_field_overlap(caption, analysis))

    variance = metrics.sentence_word_count_variance(captions)
    return {
        "opener_closer_trigram_share": metrics.opener_closer_trigram_share(captions),
        "two_sentence_emoji_rhythm_share": metrics.two_sentence_emoji_rhythm_share(captions),
        "tells_lexicon_hit_rate": metrics.tells_lexicon_hit_rate(captions),
        "tfidf_bigram_cosine": (sum(cosines) / len(cosines)) if cosines else 0.0,
        "vision_field_overlap": (sum(overlaps) / len(overlaps)) if overlaps else 0.0,
        "closing_question_share": metrics.closing_question_share(captions),
        "sentence_count_variance": variance["sentence_count_variance"],
        "word_count_variance": variance["word_count_variance"],
        "distinct_1": metrics.distinct_n(captions, 1),
        "distinct_2": metrics.distinct_n(captions, 2),
    }


def direction_for(metric: str) -> str:
    """``"min"`` when falling is the regression, ``"max"`` when rising is."""
    return "min" if metric in MIN_METRICS else "max"


def worst_scores(tables: list[dict[str, float]]) -> dict[str, float]:
    """Collapse several score tables into the worst value per metric (PUB-080).

    Worst means the value a bar must admit: the highest for a "max" metric and
    the lowest for a "min" metric. Live runs of an unchanged prompt vary far more
    than the 10% margin, so bars derived from one run, or from the mean, fail
    runs of the very baseline they came from.
    """
    worst: dict[str, float] = {}
    for table in tables:
        for metric, score in table.items():
            if metric not in worst:
                worst[metric] = score
            elif direction_for(metric) == "max":
                worst[metric] = max(worst[metric], score)
            else:
                worst[metric] = min(worst[metric], score)
    return worst


def generate_thresholds(scores: dict[str, float]) -> dict[str, dict[str, Any]]:
    """Derive the thresholds file from a snapshot's score table, or the ``worst_scores`` of several (AC6).

    The margin always points the way that lets every snapshot which produced
    ``scores`` pass, so the bootstrap run is not immediately red:
    ``direction "max"`` gets ``value * 1.1``, ``direction "min"`` gets
    ``value * 0.9`` (never below zero).

    Deliberate deviation from the spec's literal "±10%", in one degenerate case
    only: a "max" bar derived from a score of exactly 0.0 would be 0.0, which
    fails on any nonzero score at all, so it is raised to
    :data:`ZERO_BAR_EPSILON`. That is a non-degeneracy floor, not a tolerance —
    see the constant. Ordinary nonzero arithmetic stays exactly ±10%, and a
    "min" bar of 0.0 is left alone because it is not degenerate.
    """
    thresholds: dict[str, dict[str, Any]] = {}
    for metric, score in scores.items():
        if direction_for(metric) == "max":
            value = score * (1.0 + MARGIN)
            if score == 0.0:
                value = ZERO_BAR_EPSILON
        else:
            value = max(0.0, score * (1.0 - MARGIN))
        thresholds[metric] = {"direction": direction_for(metric), "value": round(float(value), 6)}
    return thresholds


def _bar_value(metric: str, bar: Any) -> float | None:
    """Return the usable bar value for ``metric``, or ``None`` if the bar cannot gate it.

    ``direction_for(metric)`` — backed by ``MIN_METRICS``/``MAX_METRICS`` — is
    the code-side authority on a metric's direction, so the thresholds file is a
    source of *values*, not of *directions*: the direction of a metric is a
    property of the metric, not a tunable. A bar that declares a direction
    contradicting the code, omits it, or carries a non-numeric value is
    therefore not a bar at all, and the caller treats it exactly like a missing
    one. Deliberately not a distinct failure category — the operator needs the
    metric's name either way, and "this metric is not being gated" is the same
    fact.
    """
    if not isinstance(bar, dict) or bar.get("direction") != direction_for(metric):
        return None
    value = bar.get("value")
    # bool is an int subclass; a JSON ``true`` is not a threshold.
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    value = float(value)
    return None if math.isnan(value) or math.isinf(value) else value


def check_thresholds(scores: dict[str, float], thresholds: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Return ``(metrics over their bar, metrics no usable bar gates)``.

    AC4 says the thresholds file carries one entry per metric. A metric whose
    entry is missing — or present but unusable, see :func:`_bar_value` — is
    gated by nothing, so it is collected as a failure in its own right rather
    than skipped: otherwise a one-line edit to the thresholds file silently
    un-gates a metric while the run keeps printing a score table and exiting 0,
    a harness reporting success while measuring nothing. Malformed input is
    reported, never raised: a traceback is fail-closed but does not tell the
    operator which metric broke.
    """
    crossed: list[str] = []
    ungated: list[str] = []
    for metric, score in scores.items():
        value = _bar_value(metric, thresholds.get(metric))
        if value is None:
            ungated.append(metric)
            continue
        if (direction_for(metric) == "max" and score > value) or (direction_for(metric) == "min" and score < value):
            crossed.append(metric)
    return crossed, ungated


def format_table(scores: dict[str, float], thresholds: dict[str, Any] | None = None) -> str:
    """Render the score table an operator (or a CI log) reads."""
    lines = ["| Metric | Direction | Score | Bar |", "|---|---|---|---|"]
    for metric in (*MAX_METRICS, *MIN_METRICS):
        if metric not in scores:
            continue
        value = _bar_value(metric, (thresholds or {}).get(metric))
        bar_cell = f"{value:.4f}" if value is not None else "—"
        lines.append(f"| {metric} | {direction_for(metric)} | {scores[metric]:.4f} | {bar_cell} |")
    return "\n".join(lines)


# --- the render smoke check -------------------------------------------------


def render_prompts(fixtures: Path) -> None:
    """Re-render every fixture analysis through the real prompt builder.

    A smoke check, never a metric: it is not scored against the thresholds file,
    it only has to fail the run when the builder raises.
    """
    from publisher_v2.services.ai import CaptionGeneratorOpenAI

    history = load_history(fixtures)
    specs = build_specs(nightly_platforms(history))
    role = role_prompt()
    for name, analysis in load_analyses(fixtures).items():
        try:
            # Resolved through the class at call time, so a broken builder is
            # seen here rather than through an alias captured at import.
            CaptionGeneratorOpenAI._build_multi_prompt(role, analysis, specs, history)
        except Exception as exc:
            raise RuntimeError(f"prompt render failed for {name}: {exc}") from exc


# --- caption generation (nightly only) --------------------------------------


def _fill_unused_env() -> None:
    """Fill the config the loader demands but this harness never uses, and report it.

    Only fills what is absent, and never invents ``OPENAI_API_KEY``: the key is
    the one value that must genuinely come from the environment.
    """
    filled = [name for name, value in _UNUSED_ENV_PLACEHOLDERS.items() if not os.environ.get(name)]
    for name in filled:
        os.environ[name] = _UNUSED_ENV_PLACEHOLDERS[name]
    if filled:
        print(  # noqa: T201 — operator-facing
            "using placeholders for unused config: " + ", ".join(sorted(filled)),
            file=sys.stderr,
        )
    if not os.environ.get("OPENAI_API_KEY"):
        raise SystemExit(
            "set OPENAI_API_KEY — --nightly, --rolling, --calibrate and --judge make real OpenAI calls, "
            "and the loader reads the key there"
        )


def _load_config() -> Any:
    """Fill the unused config, then load the application config with its errors made safe to print."""
    from publisher_v2.config.loader import load_application_config

    _fill_unused_env()
    try:
        return load_application_config()
    except ConfigurationError as exc:
        # This one names the environment VARIABLE at fault. It quotes a value only
        # for non-secret settings (STORAGE_PROVIDER, a feature flag, a publisher
        # type), never a credential, so withholding it would cost the operator
        # the only thing that identifies the problem. Surface it.
        raise SystemExit(f"could not load configuration: {exc}") from None
    except Exception as exc:  # noqa: BLE001 — see below; the type does not matter, the payload does
        # A malformed key makes pydantic render the offending value in its
        # ValidationError (``input_value='...'``). That is raw key material on
        # an error path, which is exactly where a leak survives unnoticed.
        # Name the variable, never the value, and never chain the original.
        raise SystemExit(
            f"could not load configuration ({type(exc).__name__}). Check OPENAI_API_KEY and the other "
            "environment variables; the underlying error is withheld because it can quote the value."
        ) from None


def build_generator(
    system_prompt: str | None = None, role_prompt: str | None = None, caption_model: str | None = None
) -> Any:
    """Build the real caption generator. The single seam the nightly and rolling modes use.

    Nothing else in this script constructs an API client except
    :func:`build_judge`, so the offline mode cannot reach the network even by
    accident, and tests replace exactly these seams.

    PUB-102: ``system_prompt``, ``role_prompt`` and ``caption_model``, when
    given, override ``config.openai`` before ``CaptionGeneratorOpenAI`` is
    constructed, so the generator derives its prompt set from them exactly as
    it does from a tenant's runtime config. With no arguments (``--nightly``)
    the configured values stand.
    """
    from publisher_v2.services.ai import CaptionGeneratorOpenAI

    config = _load_config()
    overrides = {
        key: value
        for key, value in (
            ("system_prompt", system_prompt),
            ("role_prompt", role_prompt),
            ("caption_model", caption_model),
        )
        if value is not None
    }
    return CaptionGeneratorOpenAI(config.openai.model_copy(update=overrides))


def build_service(
    system_prompt: str | None = None, role_prompt: str | None = None, caption_model: str | None = None
) -> Any:
    """Build the real :class:`AIService`. The single seam the nightly mode uses.

    The snapshot has to measure what production publishes, not the draft before
    the machinery runs: ``create_multi_caption_pair_from_analysis`` is where the
    #82 similarity gate, the PUB-051 content-angle rotation and the one bounded
    regeneration live. Calling the generator directly would skip all of it and
    systematically under-report exactly the mechanism the prompt PRs added —
    ``scripts/caption_sample.py`` makes the same argument in its own docstring.

    The analyzer never analyzes (this harness captions stored analyses and never
    looks at an image), but it is not idle: with ``caption_candidates > 1`` in the
    shipped ``service_limits.yaml`` (PUB-105), ``AIService`` builds its default
    judge on the analyzer's client and model, so judge calls go through it and
    the captions measured are the best-of-n selection production writes.

    The optional overrides are passed straight to :func:`build_generator`
    (PUB-102 ``--rolling``).
    """
    from publisher_v2.config.loader import load_application_config
    from publisher_v2.services.ai import AIService, VisionAnalyzerOpenAI

    generator = build_generator(system_prompt=system_prompt, role_prompt=role_prompt, caption_model=caption_model)
    config = load_application_config()
    return AIService(analyzer=VisionAnalyzerOpenAI(config.openai), generator=generator)


def build_judge(model: str | None = None) -> Any:
    """Build the real :class:`CaptionJudge`. The single seam ``--calibrate`` and ``--judge`` use (PUB-103).

    ``model`` ``None`` resolves to the configured ``vision_model``: the stronger
    configured model, and not the caption model, so the judge is less likely to
    favour the writer's own style.
    """
    import httpx
    from openai import AsyncOpenAI

    from publisher_v2.services.caption_judge import CaptionJudge

    config = _load_config()
    # SDK default retries kept on purpose: production clients set max_retries=0 because
    # tenacity retries for them (#84); the judge has no tenacity layer, so this is its only retry.
    client = AsyncOpenAI(
        api_key=config.openai.api_key,
        timeout=httpx.Timeout(config.openai.request_timeout_seconds, connect=5.0),
    )
    return CaptionJudge(client, model or config.openai.vision_model)


async def _generate_snapshot(service: Any, fixtures: Path) -> dict[str, Any]:
    """Caption every fixture analysis once, returning the snapshot payload.

    Goes through the production entry point, so the captions that land in the
    snapshot are post-gate: the ones a publish would actually emit. A tripped
    gate costs a second caption call for that image, which is the nightly's
    budget to bear — an under-reported metric would be worse.

    PUB-051: each fixture is captioned as if the previous fixtures had just been
    published. The angles each one gets are prepended per platform to a running
    ``history_angles`` (most-recent-first, capped at ``angle_history_depth`` of the caption-history window),
    so the content-angle rotation is exercised the way sequential publishes
    exercise it. The caption-text history stays the fixed fixture history, which
    keeps the scores comparable with the PUB-049 baseline.
    """
    history = await asyncio.to_thread(load_history, fixtures)
    platforms = await asyncio.to_thread(nightly_platforms, history)
    specs = await asyncio.to_thread(build_specs, platforms)
    analyses = await asyncio.to_thread(load_analyses, fixtures)
    static = await asyncio.to_thread(get_static_config)
    depth = angle_history_depth(static.ai_prompts.caption_history.window_size)
    history_angles: dict[str, list[str | None]] = {platform: [] for platform in specs}
    entries: list[dict[str, Any]] = []
    for name, analysis in analyses.items():
        # Returns (captions, sd_caption, usages, angles) since PUB-051.
        captions, _sd_caption, _usages, angles = await service.create_multi_caption_pair_from_analysis(
            analysis, specs, history=history, history_angles={p: list(a) for p, a in history_angles.items()}
        )
        for platform, angle in angles.items():
            history_angles[platform] = [angle, *history_angles.get(platform, [])][:depth]
        entries.append({"analysis": name, "captions": dict(captions), "angles": dict(angles)})
    return {"entries": entries}


def format_angle_distribution(snapshot: dict[str, Any]) -> str:
    """Per-platform counts of the content angle each kept caption was written under.

    Entries without ``angles`` (snapshots from before PUB-051) contribute nothing.
    """
    counts: dict[str, dict[str, int]] = {}
    for entry in snapshot.get("entries", []):
        for platform, angle in (entry.get("angles") or {}).items():
            per_platform = counts.setdefault(platform, {})
            per_platform[angle] = per_platform.get(angle, 0) + 1
    if not counts:
        return "(no angles recorded)"
    platforms = sorted(counts)
    angle_names = sorted({angle for per_platform in counts.values() for angle in per_platform})
    lines = ["| Angle | " + " | ".join(platforms) + " |", "|---|" + "---|" * len(platforms)]
    for angle in angle_names:
        row = [str(counts[platform].get(angle, 0)) for platform in platforms]
        lines.append(f"| {angle} | " + " | ".join(row) + " |")
    return "\n".join(lines)


# --- modes ------------------------------------------------------------------


def run_offline(fixtures: Path, snapshot_path: Path, thresholds_path: Path) -> int:
    """Render check plus threshold check over a committed snapshot. Zero network calls.

    Returns 3 for a missed bar and for nothing else, so the nightly can tell it
    from a crash, which exits 1; the module docstring lists every code.
    """
    try:
        render_prompts(fixtures)
    except Exception as exc:
        print(f"prompt render regression: {exc}")  # noqa: T201 — operator/CI facing
        return 2
    print("prompt render: ok")  # noqa: T201

    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    thresholds = json.loads(thresholds_path.read_text(encoding="utf-8"))
    scores = score_snapshot(snapshot, fixtures)
    print(format_table(scores, thresholds))  # noqa: T201

    crossed, ungated = check_thresholds(scores, thresholds)
    if ungated:
        print("NO BAR (metric ungated by the thresholds file): " + ", ".join(sorted(ungated)))  # noqa: T201
    if crossed:
        print("REGRESSION: " + ", ".join(sorted(crossed)))  # noqa: T201
        return 3
    if ungated:
        return 1
    print("all metrics within their bars")  # noqa: T201
    return 0


def _read_thresholds(path: Path) -> dict[str, Any] | None:
    """Read a thresholds file for display, or ``None`` when it cannot be read.

    Display-only, and deliberately forgiving: the nightly report is better with
    bars than without, but a missing or corrupt thresholds file must not cost
    the operator the regenerated snapshot and the diff. The gating read in
    :func:`run_offline` is the strict one.
    """
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return loaded if isinstance(loaded, dict) else None


# Allow-lists for the failure detail clause (PUB-134). Each is matched with
# ``re.fullmatch`` against a value whose exact type was checked first.
_CAUSE_CLASS_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_CAUSE_CODE = re.compile(r"[a-z_]{1,40}")
_FAILURE_DETAIL_FALLBACK = "cause=unknown status=none code=none"


def _failure_detail(exc: BaseException) -> str:
    """``cause=<C> status=<S> code=<K>`` for the direct ``__cause__`` of ``exc``; never raises.

    The line goes to a public Actions log, so it prints only allow-listed
    values: the cause's class name when it is a plain identifier, its
    ``status_code`` when it is a plain ``int`` in 100-599, and its ``code``
    when it is a plain ``str`` of lowercase letters and underscores. It reads
    ``__cause__``, ``status_code`` and ``code`` and nothing else, and never
    renders an exception or an unchecked value as text. It deliberately does
    not use ``publisher_v2.utils.logging.describe_error``, whose ``code`` rule
    is looser. Anything raised while reading falls back to a literal clause.
    """
    try:
        cause = exc.__cause__
        if cause is None:
            return "cause=none status=none code=none"
        name = type(cause).__name__
        cause_text = name if type(name) is str and _CAUSE_CLASS_NAME.fullmatch(name) else "unrecognised"
        status = getattr(cause, "status_code", None)
        status_text = str(status) if type(status) is int and 100 <= status <= 599 else "none"
        code = getattr(cause, "code", None)
        if code is None:
            code_text = "none"
        elif type(code) is str and _CAUSE_CODE.fullmatch(code):
            code_text = code
        else:
            code_text = "unrecognised"
        return f"cause={cause_text} status={status_text} code={code_text}"
    except Exception:
        return _FAILURE_DETAIL_FALLBACK


def _generation_failed(exc: AIServiceError) -> SystemExit:
    """The withheld-error exit for a failed caption call (``--nightly``, ``--rolling`` and ``--judge``).

    Every caption failure reaches the caller as AIServiceError, and its message
    interpolates the upstream error — which for a rejected key carries OpenAI's
    own partial mask of that key. Not usable material, but the script's failure
    output should be uniformly clean, so it gets the same message-only treatment
    as a config failure. Only AIServiceError is caught by the callers: anything
    else is a real bug and must keep its traceback.
    """
    return SystemExit(
        f"caption generation failed ({type(exc).__name__}; {_failure_detail(exc)}). Check OPENAI_API_KEY, "
        "the model name and the account's budget; the underlying error is withheld because it can quote key "
        "material."
    )


def run_nightly(fixtures: Path, out_dir: Path, thresholds_path: Path) -> int:
    """Regenerate the snapshot with the real generator and write the report to disk.

    ``thresholds_path`` is read for the report's Bar column only. The nightly
    never writes it: re-baselining stays a separate, human-invoked
    ``--generate-thresholds`` run.
    """
    service = build_service()
    try:
        generated = asyncio.run(_generate_snapshot(service, fixtures))
    except AIServiceError as exc:
        raise _generation_failed(exc) from None
    # PUB-134 provenance: the models the service was built with (the publisher's
    # built-in defaults on the scheduled run). The seam is typed Any and test
    # fakes may lack these attributes, so a missing one records null.
    caption_model = getattr(getattr(service, "generator", None), "model", None)
    vision_model = getattr(getattr(service, "analyzer", None), "model", None)
    snapshot = {"caption_model": caption_model, "vision_model": vision_model, **generated}
    out_dir.mkdir(parents=True, exist_ok=True)
    new_text = json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n"
    (out_dir / "snapshot.json").write_text(new_text, encoding="utf-8")

    scores = score_snapshot(snapshot, fixtures)
    thresholds = _read_thresholds(thresholds_path)
    committed_path = fixtures / "snapshot.json"
    committed_text = committed_path.read_text(encoding="utf-8") if committed_path.is_file() else ""
    diff = "\n".join(
        difflib.unified_diff(
            committed_text.splitlines(),
            new_text.splitlines(),
            fromfile="committed snapshot.json",
            tofile="regenerated snapshot.json",
            lineterm="",
        )
    )
    report = "\n".join(
        [
            "# Caption evaluation: nightly regeneration (PUB-049)",
            "",
            f"Models: caption={caption_model or 'unknown'}, vision/judge={vision_model or 'unknown'}",
            "",
            "## Scores",
            "",
            format_table(scores, thresholds),
            "",
            "Thresholds are deliberately NOT regenerated here: re-baselining the bars",
            "is a separate, human-invoked `--generate-thresholds` run.",
            "",
            "## Angle distribution",
            "",
            format_angle_distribution(snapshot),
            "",
            "## Snapshot diff",
            "",
            "```diff",
            diff or "(no change)",
            "```",
            "",
        ]
    )
    (out_dir / "report.md").write_text(report, encoding="utf-8")
    print(format_table(scores, thresholds))  # noqa: T201
    print(f"wrote {out_dir / 'snapshot.json'} and {out_dir / 'report.md'}")  # noqa: T201
    return 0


def run_generate_thresholds(fixtures: Path, snapshot_paths: list[Path], out_path: Path) -> int:
    """Score each snapshot and write the bars derived from the worst scores to ``out_path``."""
    tables = [score_snapshot(json.loads(path.read_text(encoding="utf-8")), fixtures) for path in snapshot_paths]
    scores = worst_scores(tables)
    thresholds = generate_thresholds(scores)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(thresholds, indent=2) + "\n", encoding="utf-8")
    print(format_table(scores, thresholds))  # noqa: T201
    print(f"wrote {out_path}")  # noqa: T201
    return 0


# --- rolling evaluation (PUB-102) -------------------------------------------

DEFAULT_TENANT = DEFAULT_FIXTURES / "tenant_example.json"
DEFAULT_ROLLING_RUNS = 5
DEFAULT_ROLLING_PLATFORMS = "telegram,email"

# The rolling report's metric columns, in order. ``top_content_word`` holds the
# share of the run's own top word; ``word_share`` the share of the top word
# across all runs of the arm.
ROLLING_COLUMNS: tuple[str, ...] = (
    "top_content_word",
    "word_share",
    "repeated_ending_share",
    "shared_ending_share",
    "photographer_handling_share",
    "viewer_fantasy_share",
    "opener_closer_trigram_share",
    "tells_lexicon_hit_rate",
    "closing_question_share",
    "distinct_1",
)


def load_tenant(path: Path) -> dict[str, Any]:
    """Read a tenant file. Error messages name the file, never its content."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SystemExit(f"could not read tenant file {path} as JSON") from None
    if not isinstance(raw, dict):
        raise SystemExit(f"tenant file {path} must hold a JSON object")
    for key in ("system_prompt", "role_prompt"):
        value = raw.get(key)
        if not isinstance(value, str) or not value.strip():
            raise SystemExit(f"tenant file {path}: {key} must be a non-empty string")
    if not _is_str_list(raw.get("voice_profile")):
        raise SystemExit(f"tenant file {path}: voice_profile must be a list of strings")
    tags = raw.get("voice_profile_tags")
    if tags is not None and not (
        isinstance(tags, dict) and all(isinstance(k, str) and _is_str_list(v) for k, v in tags.items())
    ):
        raise SystemExit(f"tenant file {path}: voice_profile_tags must be an object of string lists")
    return raw


def _is_str_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


async def _rolling_pass(
    service: Any,
    analyses: dict[str, ImageAnalysis],
    platforms: list[str],
    tenant: dict[str, Any],
    specs: dict[str, CaptionSpec],
    window: int,
) -> dict[str, Any]:
    """Caption every analysis in name order, feeding each caption and angle back as history.

    The pass starts from empty histories, as an independent run must. History
    is most-recent-first per platform, holds ``format_caption`` output (the text
    production stores), and is capped at the caption-history ``window_size``;
    angle history likewise, capped at ``angle_history_depth``. An empty caption
    adds neither a history entry nor an angle.
    """
    from publisher_v2.services.ai import sample_voice_examples
    from publisher_v2.utils.captions import format_caption

    depth = angle_history_depth(window)
    history: dict[str, list[str]] = {platform: [] for platform in specs}
    history_angles: dict[str, list[str | None]] = {platform: [] for platform in specs}
    entries: list[dict[str, Any]] = []
    for name in sorted(analyses):
        voice_examples = sample_voice_examples(
            tenant["voice_profile"], name, tenant.get("voice_profile_tags"), platforms
        )
        captions, _sd_caption, _usages, angles = await service.create_multi_caption_pair_from_analysis(
            analyses[name],
            specs,
            history={p: list(h) for p, h in history.items()},
            voice_examples=voice_examples,
            history_angles={p: list(a) for p, a in history_angles.items()},
        )
        for platform, caption in captions.items():
            if not caption:
                continue
            spec = specs.get(platform)
            stored = format_caption(platform, caption, smart_hashtags=spec.smart_hashtags if spec else False)
            history[platform] = [stored, *history.get(platform, [])][:window]
            if platform in angles:
                history_angles[platform] = [angles[platform], *history_angles.get(platform, [])][:depth]
        entries.append({"analysis": name, "captions": dict(captions), "angles": dict(angles)})
    return {"entries": entries}


async def _rolling_passes(
    service: Any,
    analyses: dict[str, ImageAnalysis],
    platforms: list[str],
    tenant: dict[str, Any],
    runs: int,
    out_dir: Path,
) -> list[dict[str, Any]]:
    """Run the passes one after another in this event loop; pass ``i`` writes ``run_<i>.json`` as it finishes."""
    specs = await asyncio.to_thread(build_specs, platforms)
    static = await asyncio.to_thread(get_static_config)
    window = static.ai_prompts.caption_history.window_size
    payloads: list[dict[str, Any]] = []
    for index in range(1, runs + 1):
        payload = await _rolling_pass(service, analyses, platforms, tenant, specs, window)
        text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        await asyncio.to_thread((out_dir / f"run_{index}.json").write_text, text, encoding="utf-8")
        payloads.append(payload)
    return payloads


def _run_captions(run: dict[str, Any]) -> tuple[list[str], list[list[str]]]:
    """``(every caption, one group of captions per photo)`` of a run payload."""
    groups = [
        [caption for caption in (entry.get("captions") or {}).values() if caption] for entry in run.get("entries", [])
    ]
    return [caption for group in groups for caption in group], groups


def score_runs(runs: list[dict[str, Any]]) -> tuple[list[tuple[str, dict[str, float]]], dict[str, float], str]:
    """Score each run, and their mean. Returns ``(per-run (top word, scores), mean scores, arm top word)``."""
    arm_top, _ = metrics.top_content_word([caption for run in runs for caption in _run_captions(run)[0]])
    per_run: list[tuple[str, dict[str, float]]] = []
    for run in runs:
        captions, groups = _run_captions(run)
        top, top_share = metrics.top_content_word(captions)
        per_run.append(
            (
                top,
                {
                    "top_content_word": top_share,
                    "word_share": metrics.word_share(captions, arm_top),
                    "repeated_ending_share": metrics.repeated_ending_share(captions, n=3),
                    "shared_ending_share": metrics.shared_ending_share(groups, n=3),
                    "photographer_handling_share": metrics.photographer_handling_share(captions),
                    "viewer_fantasy_share": metrics.viewer_fantasy_share(captions),
                    "opener_closer_trigram_share": metrics.opener_closer_trigram_share(captions),
                    "tells_lexicon_hit_rate": metrics.tells_lexicon_hit_rate(captions),
                    "closing_question_share": metrics.closing_question_share(captions),
                    "distinct_1": metrics.distinct_n(captions, 1),
                },
            )
        )
    mean = {
        column: (sum(scores[column] for _, scores in per_run) / len(per_run)) if per_run else 0.0
        for column in ROLLING_COLUMNS
    }
    return per_run, mean, arm_top


def _top_words(per_run: list[tuple[str, dict[str, float]]]) -> list[tuple[str, int]]:
    """The three most frequent per-run top words, most frequent first, ties alphabetical."""
    counts = Counter(top for top, _ in per_run if top)
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:3]


def format_rolling_table(rows: list[tuple[str, str, dict[str, float]]]) -> str:
    """Render ``(label, top word, scores)`` rows as the rolling markdown table."""
    lines = [
        "| Run | top word | " + " | ".join(ROLLING_COLUMNS) + " |",
        "|---|---|" + "---|" * len(ROLLING_COLUMNS),
    ]
    for label, top, scores in rows:
        cells = " | ".join(f"{scores[column]:.4f}" for column in ROLLING_COLUMNS)
        lines.append(f"| {label} | {top or '—'} | {cells} |")
    return "\n".join(lines)


def _format_top_words(top_words: list[tuple[str, int]]) -> str:
    return ", ".join(f"{word} ({count})" for word, count in top_words) or "(none)"


def run_rolling(
    fixtures: Path, out_dir: Path, runs: int, tenant_path: Path, platforms: list[str], model: str | None
) -> int:
    """Run ``runs`` production-shaped passes, writing ``run_<i>.json`` per pass and ``report.md``."""
    if runs < 1:
        raise SystemExit("--runs must be at least 1")
    if not platforms:
        raise SystemExit("--platforms names no platform")
    tenant = load_tenant(tenant_path)
    analyses = load_analyses(fixtures)
    service = build_service(
        system_prompt=tenant["system_prompt"], role_prompt=tenant["role_prompt"], caption_model=model
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        # One event loop for every pass: the OpenAI client's connection pool is
        # bound to the loop that opened it.
        payloads = asyncio.run(_rolling_passes(service, analyses, platforms, tenant, runs, out_dir))
    except AIServiceError as exc:
        raise _generation_failed(exc) from None

    per_run, mean, arm_top = score_runs(payloads)
    top_words = _top_words(per_run)
    rows = [(f"run_{i}", top, scores) for i, (top, scores) in enumerate(per_run, start=1)]
    rows.append(("mean", arm_top, mean))
    table = format_rolling_table(rows)
    summary = [
        f"word_share is the share of `{arm_top or '—'}`, the top content word across all runs.",
        f"Most frequent top words across runs: {_format_top_words(top_words)}",
    ]
    report = "\n".join(
        [
            "# Caption evaluation: rolling passes (PUB-102)",
            "",
            f"{runs} pass(es) over {len(analyses)} fixture analyses, platforms {', '.join(platforms)}.",
            "Report only: lexicon metrics are trend signals between arms, not verdicts.",
            "",
            table,
            "",
            *summary,
            "",
        ]
    )
    (out_dir / "report.md").write_text(report, encoding="utf-8")
    print(table)  # noqa: T201 — operator-facing
    for line in summary:
        print(line)  # noqa: T201
    print(f"wrote {runs} run file(s) and {out_dir / 'report.md'}")  # noqa: T201
    return 0


def _run_files(directory: Path) -> list[Path]:
    """``run_*.json`` in ``directory``, ordered by run number."""

    def _index(path: Path) -> tuple[int, str]:
        suffix = path.stem.split("_", 1)[1]
        return (int(suffix), "") if suffix.isdigit() else (sys.maxsize, suffix)

    return sorted(directory.glob("run_*.json"), key=_index)


def run_score(directories: list[Path]) -> int:
    """Print one mean row per ``--rolling`` output directory. No network, no API key."""
    files = {directory: _run_files(directory) for directory in directories}
    empty = [str(directory) for directory, paths in files.items() if not paths]
    if empty:
        raise SystemExit("no run_*.json files in: " + ", ".join(empty))
    rows: list[tuple[str, str, dict[str, float]]] = []
    summary: list[str] = []
    for directory, paths in files.items():
        runs = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
        per_run, mean, arm_top = score_runs(runs)
        top_words = _top_words(per_run)
        rows.append((str(directory), arm_top, mean))
        summary.append(
            f"{directory}: {len(runs)} run(s); word_share of `{arm_top or '—'}`; "
            f"top words {_format_top_words(top_words)}"
        )
    print(format_rolling_table(rows))  # noqa: T201 — operator-facing
    for line in summary:
        print(line)  # noqa: T201
    return 0


# --- the caption judge (PUB-103) --------------------------------------------

# The Spearman correlation with the owner's scores the judge must reach before
# it ranks drafts (AC4). A floor for a small sample, not proof of agreement.
JUDGE_ACCEPT_SPEARMAN = 0.6


def _average_ranks(values: list[float]) -> list[float]:
    """1-based ranks of ``values``; tied values share the mean of the ranks they span."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    start = 0
    while start < len(order):
        end = start
        while end + 1 < len(order) and values[order[end + 1]] == values[order[start]]:
            end += 1
        rank = (start + end) / 2 + 1
        for position in range(start, end + 1):
            ranks[order[position]] = rank
        start = end + 1
    return ranks


def spearman(xs: list[float], ys: list[float]) -> float | None:
    """Spearman rank correlation: Pearson on average ranks. ``None`` when either side is constant."""
    if len(xs) != len(ys) or len(xs) < 2:
        return None
    rx, ry = _average_ranks(xs), _average_ranks(ys)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry, strict=True))
    vx = sum((a - mx) ** 2 for a in rx)
    vy = sum((b - my) ** 2 for b in ry)
    if vx == 0 or vy == 0:
        return None
    return cov / math.sqrt(vx * vy)


def load_judged_set(path: Path) -> list[dict[str, Any]]:
    """Read and validate a ``--calibrate`` file. Errors name the file and the item id, never caption text.

    Returns one ``{id, analysis (ImageAnalysis), caption, owner_score, arm}`` per item.
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SystemExit(f"could not read judged set {path} as JSON") from None
    items = raw.get("items") if isinstance(raw, dict) else None
    if not isinstance(items, list) or not items:
        raise SystemExit(f"judged set {path}: items must be a non-empty list")
    known = {f.name for f in dataclasses.fields(ImageAnalysis)}
    loaded: list[dict[str, Any]] = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise SystemExit(f"judged set {path}: item #{index} must be an object")
        item_id = item.get("id")
        if not isinstance(item_id, str) or not item_id.strip():
            raise SystemExit(f"judged set {path}: item #{index} has no string id")
        where = f"judged set {path}: item {item_id}"
        analysis_raw = item.get("analysis")
        if not isinstance(analysis_raw, dict) or not all(
            isinstance(analysis_raw.get(key), str) for key in ("description", "mood")
        ):
            raise SystemExit(f"{where}: analysis must be an object with string description and mood")
        try:
            analysis = ImageAnalysis(**{k: v for k, v in analysis_raw.items() if k in known})
        except TypeError:
            raise SystemExit(f"{where}: analysis is not an ImageAnalysis field dump") from None
        if not isinstance(item.get("caption"), str):
            raise SystemExit(f"{where}: caption must be a string")
        owner = item.get("owner_score")
        if isinstance(owner, bool) or not isinstance(owner, int) or not 1 <= owner <= 5:
            raise SystemExit(f"{where}: owner_score must be an integer 1-5")
        arm = item.get("arm")
        if arm is not None and not isinstance(arm, str):
            raise SystemExit(f"{where}: arm must be a string")
        image_url = item.get("image_url")
        if image_url is not None and not isinstance(image_url, str):
            raise SystemExit(f"{where}: image_url must be a string")
        loaded.append(
            {
                "id": item_id,
                "analysis": analysis,
                "caption": item["caption"],
                "owner_score": owner,
                "arm": arm,
                "image_url": image_url,
            }
        )
    return loaded


async def _judge_all(judge: Any, jobs: list[tuple[Any, ...]]) -> list[Any]:
    """Judge ``(analysis, caption, persona, voice examples[, image_url])`` jobs one by one in this event loop."""
    try:
        return [
            await judge.score(analysis, caption, persona, voice_examples=voice, image_url=rest[0] if rest else None)
            for analysis, caption, persona, voice, *rest in jobs
        ]
    finally:
        close = getattr(getattr(judge, "client", None), "close", None)
        if close is not None:
            await close()


def _run_judge(judge: Any, jobs: list[tuple[Any, ...]]) -> list[Any]:
    """Run every judge call in one event loop (the client's pool is bound to it); withhold failures."""
    try:
        return asyncio.run(_judge_all(judge, jobs))
    except AIServiceError as exc:
        raise _generation_failed(exc) from None


def run_calibrate(path: Path, tenant_path: Path, judge_model: str | None) -> int:
    """Judge the owner-scored set at ``path`` and report the agreement; writes ``calibration.json`` beside it."""
    from publisher_v2.services.ai import sample_voice_examples

    items = load_judged_set(path)
    tenant = load_tenant(tenant_path)
    persona = tenant["system_prompt"]
    jobs = [
        (
            item["analysis"],
            item["caption"],
            persona,
            sample_voice_examples(tenant["voice_profile"], item["id"], tenant.get("voice_profile_tags")),
            item["image_url"],
        )
        for item in items
    ]
    judge = build_judge(judge_model)
    verdicts = _run_judge(judge, jobs)

    owner = [float(item["owner_score"]) for item in items]
    judged = [float(verdict.score) for verdict in verdicts]
    rho = spearman(owner, judged)
    within = sum(1 for a, b in zip(owner, judged, strict=True) if abs(a - b) <= 1) / len(items)
    arms: dict[str, list[tuple[float, float]]] = {}
    for item, a, b in zip(items, owner, judged, strict=True):
        arms.setdefault(item["arm"] or "(no arm)", []).append((a, b))

    rows = [
        {"id": item["id"], "owner_score": item["owner_score"], "judge_score": verdict.score, "reason": verdict.reason}
        for item, verdict in zip(items, verdicts, strict=True)
    ]
    out_path = path.parent / "calibration.json"
    out_path.write_text(json.dumps({"items": rows}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    accepted = rho is not None and rho >= JUDGE_ACCEPT_SPEARMAN
    print(f"items: {len(items)}")  # noqa: T201 — operator-facing; numbers only, never caption text
    print(f"spearman: {'n/a' if rho is None else f'{rho:.4f}'}")  # noqa: T201
    print(f"within one point: {within:.4f}")  # noqa: T201
    for arm, pairs in sorted(arms.items()):
        owner_mean = sum(a for a, _ in pairs) / len(pairs)
        judge_mean = sum(b for _, b in pairs) / len(pairs)
        print(f"arm {arm}: owner mean {owner_mean:.4f}, judge mean {judge_mean:.4f}, n={len(pairs)}")  # noqa: T201
    print(f"{'judge accepted' if accepted else 'judge not accepted'} (threshold {JUDGE_ACCEPT_SPEARMAN})")  # noqa: T201
    print(f"wrote {out_path}")  # noqa: T201
    return 0


def run_judge(directories: list[Path], tenant_path: Path, fixtures: Path, judge_model: str | None) -> int:
    """Judge every non-empty caption in each ``--rolling`` directory; one row per directory, ``judge.json`` each."""
    from publisher_v2.services.ai import sample_voice_examples

    files = {directory: _run_files(directory) for directory in directories}
    empty = [str(directory) for directory, paths in files.items() if not paths]
    if empty:
        raise SystemExit("no run_*.json files in: " + ", ".join(empty))
    tenant = load_tenant(tenant_path)
    persona = tenant["system_prompt"]
    analyses = load_analyses(fixtures)

    # (directory, run, analysis name, platform) per job, in job order.
    keys: list[tuple[Path, str, str, str]] = []
    jobs: list[tuple[ImageAnalysis, str, str, list[str]]] = []
    for directory, paths in files.items():
        for path in paths:
            try:
                run = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raise SystemExit(f"could not read run file {path} as JSON") from None
            for entry in run.get("entries", []) if isinstance(run, dict) else []:
                name = str(entry.get("analysis", ""))
                for platform, caption in (entry.get("captions") or {}).items():
                    if not isinstance(caption, str) or not caption.strip():
                        continue
                    if name not in analyses:
                        raise SystemExit(f"{path}: analysis {name!r} is not in the fixtures at {fixtures}")
                    voice = sample_voice_examples(tenant["voice_profile"], name, tenant.get("voice_profile_tags"))
                    keys.append((directory, path.stem, name, platform))
                    jobs.append((analyses[name], caption, persona, voice))

    judge = build_judge(judge_model)
    verdicts = _run_judge(judge, jobs)

    per_dir: dict[Path, list[dict[str, Any]]] = {directory: [] for directory in directories}
    for (directory, run_label, name, platform), verdict in zip(keys, verdicts, strict=True):
        per_dir[directory].append(
            {"run": run_label, "analysis": name, "platform": platform, "score": verdict.score, "reason": verdict.reason}
        )

    lines = ["| Directory | mean score | share 4-5 | share 1-2 | captions |", "|---|---|---|---|---|"]
    for directory, rows in per_dir.items():
        scores = [row["score"] for row in rows]
        if scores:
            mean = f"{sum(scores) / len(scores):.4f}"
            high = f"{sum(1 for s in scores if s >= 4) / len(scores):.4f}"
            low = f"{sum(1 for s in scores if s <= 2) / len(scores):.4f}"
        else:
            mean = high = low = "—"
        lines.append(f"| {directory} | {mean} | {high} | {low} | {len(scores)} |")
    print("\n".join(lines))  # noqa: T201 — operator-facing; numbers only, never caption text
    for directory, rows in per_dir.items():
        out_path = directory / "judge.json"
        out_path.write_text(json.dumps({"captions": rows}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {out_path}")  # noqa: T201
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse the CLI arguments; see the module docstring for the seven modes."""
    parser = argparse.ArgumentParser(description="Caption evaluation harness (PUB-049).")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--offline", action="store_true", help="Score the committed snapshot; no network calls")
    mode.add_argument("--nightly", action="store_true", help="Regenerate the snapshot with the real generator")
    mode.add_argument("--generate-thresholds", action="store_true", help="Derive the bars from one or more snapshots")
    mode.add_argument("--rolling", action="store_true", help="Run production-shaped passes with a tenant file")
    mode.add_argument("--score", nargs="+", metavar="DIR", default=None, help="Compare --rolling output directories")
    mode.add_argument("--calibrate", metavar="FILE", default=None, help="Measure the judge against an owner-scored set")
    mode.add_argument("--judge", nargs="+", metavar="DIR", default=None, help="Judge --rolling output directories")
    parser.add_argument("--fixtures", default=str(DEFAULT_FIXTURES), help="Fixture directory")
    parser.add_argument(
        "--snapshot",
        action="append",
        default=None,
        help="Snapshot to score; repeat with --generate-thresholds to derive bars from several runs",
    )
    parser.add_argument("--thresholds", default=str(DEFAULT_THRESHOLDS), help="Thresholds file to score against")
    parser.add_argument(
        "--out", default=None, help="Output directory (--nightly, --rolling) or file (--generate-thresholds)"
    )
    parser.add_argument("--runs", type=int, default=DEFAULT_ROLLING_RUNS, help="Passes for --rolling")
    parser.add_argument(
        "--tenant",
        default=str(DEFAULT_TENANT),
        help="Tenant JSON for --rolling, --calibrate and --judge; keep a real one under build/ or outside the checkout",
    )
    parser.add_argument(
        "--platforms", default=DEFAULT_ROLLING_PLATFORMS, help="Comma-separated platforms for --rolling"
    )
    parser.add_argument("--model", default=None, help="Caption model for --rolling (default: the configured one)")
    parser.add_argument(
        "--judge-model", default=None, help="Judge model for --calibrate and --judge (default: the vision_model)"
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the requested mode and return the process exit code."""
    args = parse_args(argv)
    fixtures = Path(args.fixtures)
    snapshots = [Path(path) for path in args.snapshot or [DEFAULT_SNAPSHOT]]
    if args.offline:
        if len(snapshots) > 1:
            raise SystemExit("--offline scores exactly one --snapshot")
        return run_offline(fixtures, snapshots[0], Path(args.thresholds))
    if args.nightly:
        if not args.out:
            raise SystemExit("--nightly needs --out DIR")
        return run_nightly(fixtures, Path(args.out), Path(args.thresholds))
    if args.rolling:
        if not args.out:
            raise SystemExit("--rolling needs --out DIR")
        platforms = [platform.strip() for platform in args.platforms.split(",") if platform.strip()]
        return run_rolling(fixtures, Path(args.out), args.runs, Path(args.tenant), platforms, args.model)
    if args.score:
        return run_score([Path(directory) for directory in args.score])
    if args.calibrate:
        return run_calibrate(Path(args.calibrate), Path(args.tenant), args.judge_model)
    if args.judge:
        return run_judge([Path(directory) for directory in args.judge], Path(args.tenant), fixtures, args.judge_model)
    if not args.out:
        raise SystemExit("--generate-thresholds needs --out FILE")
    return run_generate_thresholds(fixtures, snapshots, Path(args.out))


if __name__ == "__main__":
    raise SystemExit(main())
