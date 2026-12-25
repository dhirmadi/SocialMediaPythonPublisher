#!/usr/bin/env python3
r"""Produce the #146 before/after caption sample for a folder of images.

For each image the script runs the real vision + caption stage twice — once
against a baseline commit's prompt configuration, once against the working
tree's — and writes a Markdown table with both captions per platform, the
PUB-049 harness numbers for each side (tells-lexicon hit rate and TF-IDF bigram
cosine to that side's own earlier captions), and the observed cost.

It is read-only with respect to storage and state: it never publishes, never
writes a sidecar, never archives and never touches the posted-state cache. It
reads local image files, so it does not need R2 either. The only
outbound calls are to OpenAI (vision + caption), which is the point — the
sample is evidence about real model output.

Usage:

    # Only the API key needs a real value: this script touches no storage and no
    # publisher. The loader nevertheless demands storage and publisher
    # credentials, so the script fills the unused ones with placeholders when
    # they are absent (it says which, on stderr). PUBLISHERS decides which
    # platforms appear in the table — enable every platform you want evidence
    # for, or the column will simply be missing.
    #
    # The key is read from OPENAI_API_KEY, NOT from OPENAI_SETTINGS.api_key.
    export OPENAI_API_KEY='sk-...'

    # Optional; these are what the script would otherwise fill in for you:
    #   STORAGE_PATHS='{"root": "/unused"}'
    #   PUBLISHERS='[{"type": "telegram", "channel_id": "@unused"},
    #                {"type": "fetlife", "recipient": "x@example.com"}]'
    #   STORAGE_PROVIDER=managed, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY,
    #   R2_ENDPOINT_URL (a .invalid host), R2_BUCKET_NAME
    #   TELEGRAM_BOT_TOKEN, EMAIL_PASSWORD, OPENAI_SETTINGS (models and budgets)

    PYTHONPATH=publisher_v2/src uv run python scripts/caption_sample.py \
        --images ~/caption-sample \
        --baseline 5c086e6 \
        --out docs_v2/09_Reviews/caption_sample.md

Start with ``--limit 2`` to confirm the wiring before paying for the full run:
20 images cost roughly 80 calls (one vision + one caption per image per side),
and the vision half dominates.

The baseline is checked out into a temporary git worktree and the baseline half
runs in a subprocess against **that commit's own** ``publisher_v2`` — prompts
and code together. #82 is code (the similarity gate, the history constraints,
the structure-directive rotation), so swapping only the YAML would run both
halves through today's machinery and the table would answer a different
question: "did the prompt text change the wording", not "did #82 reduce
repetition".

Each side is fed its own previous captions as history, so the machinery under
test actually runs.

The baseline worktree is removed on the way out. A run killed outright (SIGKILL)
leaves it registered: ``git worktree prune`` clears that.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import json
import os
import shutil
import subprocess  # nosec B404 — used only for git/interpreter calls with fixed argv
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
STATIC_REL = Path("publisher_v2/src/publisher_v2/config/static")
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png")
# How many of a side's own previous captions to feed back as history, per platform.
HISTORY_DEPTH = 5


@dataclass
class Cost:
    """Observed API cost for one image on one configuration."""

    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        """Return prompt plus completion tokens; a floor, since some usages are missing."""
        return self.prompt_tokens + self.completion_tokens

    def add(self, usages: list[Any]) -> None:
        """Record one call per entry; OpenAI omits usage on some responses.

        This under-counts, and the report says so: ``AIService`` drops ``None``
        usages before returning, so a caption call whose response carried no
        usage payload never reaches here. Only the vision
        call, which this script makes itself, is counted whether or not it
        reports usage. The numbers are a floor, not a bill.
        """
        for usage in usages or []:
            self.calls += 1
            if usage is None:
                continue
            self.prompt_tokens += getattr(usage, "prompt_tokens", 0) or 0
            self.completion_tokens += getattr(usage, "completion_tokens", 0) or 0


@dataclass
class Row:
    """One image's results: both sides' captions per platform, their cost, any error.

    ``captions`` and ``costs`` are keyed by variant ("baseline"/"current");
    ``captions`` is then keyed by platform. ``error`` records the first side
    that failed — the other side's results are still kept.
    """

    image: str
    captions: dict[str, dict[str, str]] = field(default_factory=dict)  # variant -> platform -> caption
    costs: dict[str, Cost] = field(default_factory=dict)
    error: str | None = None


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse the CLI arguments; see the module docstring for the full invocation.

    Defaults to 20 images and baseline ``5c086e6``. Use a small ``--limit``
    first: every image costs two vision and two caption calls.
    """
    parser = argparse.ArgumentParser(description="Before/after caption sample (#146).")
    parser.add_argument("--images", required=True, help="Folder of images to sample (20 for the #146 artifact)")
    parser.add_argument("--baseline", default="5c086e6", help="Commit whose prompt config is the 'before' side")
    parser.add_argument("--out", required=True, help="Markdown file to write")
    parser.add_argument("--limit", type=int, default=20, help="Maximum images to process")
    return parser.parse_args(argv)


# Credentials the config loader demands but this script never uses. Filled in
# only when absent, and reported, so the documented invocation actually loads
# instead of failing on storage and publisher secrets. The endpoint uses the
# reserved ``.invalid`` domain, so a mistaken call reaches no real host.
_UNUSED_ENV_PLACEHOLDERS = {
    "STORAGE_PATHS": '{"root": "/unused"}',
    "PUBLISHERS": '[{"type": "telegram", "channel_id": "@unused"}, '
    '{"type": "fetlife", "recipient": "unused@example.com"}]',
    "STORAGE_PROVIDER": "managed",
    "R2_ACCESS_KEY_ID": "unused",
    "R2_SECRET_ACCESS_KEY": "unused",  # pragma: allowlist secret
    "R2_ENDPOINT_URL": "https://unused.invalid",
    "R2_BUCKET_NAME": "unused",
    "TELEGRAM_BOT_TOKEN": "unused",
    "EMAIL_PASSWORD": "unused",
    # Required by the env-first loader even when every model default is fine.
    "OPENAI_SETTINGS": "{}",
}


def _fill_unused_env() -> None:
    filled = [name for name, value in _UNUSED_ENV_PLACEHOLDERS.items() if not os.environ.get(name)]
    for name in filled:
        os.environ[name] = _UNUSED_ENV_PLACEHOLDERS[name]
    if filled:
        print(  # noqa: T201 — operator-facing
            "using placeholders for unused config: " + ", ".join(sorted(filled)),
            file=sys.stderr,
        )
    if not os.environ.get("OPENAI_API_KEY"):
        raise SystemExit("set OPENAI_API_KEY — this script makes real API calls, and the loader reads the key there")


def _image_paths(folder: Path, limit: int) -> list[Path]:
    paths = sorted(p for p in folder.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES)
    return paths[:limit]


def _git() -> str:
    git = shutil.which("git")
    if git is None:
        raise SystemExit("git not found on PATH")
    return git


def _checkout_baseline_static(commit: str, into: Path) -> Path:
    """Materialise the baseline commit's static config in a temp worktree."""
    try:
        subprocess.run(  # nosec B603  # noqa: S603 — fixed argv, commit comes from the operator's own CLI flag
            [_git(), "worktree", "add", "--detach", str(into), commit],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        raise SystemExit(f"could not check out {commit}: {exc.stderr.strip()}") from exc
    static = into / STATIC_REL
    if not static.is_dir():
        raise SystemExit(f"{commit} has no {STATIC_REL}")
    return static


async def _caption_once(
    image: Path, static_dir: Path, history: dict[str, list[str]] | None = None
) -> tuple[dict[str, str], Cost]:
    """Run vision + caption for one image with the given static prompt config.

    The prompt configuration is selected with PV2_STATIC_CONFIG_DIR, the override
    the static loader already supports — nothing in the working tree is moved or
    rewritten.

    ``history`` is that side's own previous captions, per platform. Without it
    the #82 machinery this artefact is meant to measure — the similarity gate,
    the openings/closings constraints, the structure-directive rotation — never
    runs, and the table measures prompt drift only.
    """
    from publisher_v2.config.loader import load_application_config
    from publisher_v2.config.static_loader import get_static_config
    from publisher_v2.core.models import CaptionSpec
    from publisher_v2.services.ai import AIService, CaptionGeneratorOpenAI, VisionAnalyzerOpenAI

    os.environ["PV2_STATIC_CONFIG_DIR"] = str(static_dir)
    get_static_config.cache_clear()  # type: ignore[attr-defined]
    config = load_application_config()
    ai = AIService(VisionAnalyzerOpenAI(config.openai), CaptionGeneratorOpenAI(config.openai))
    cost = Cost()
    try:
        image_bytes = await asyncio.to_thread(image.read_bytes)
        analysis, vision_usage = await ai.analyzer.analyze(image_bytes)
        cost.add([vision_usage])
        specs = CaptionSpec.for_platforms(config)
        captions, _sd, usages, *_ = await ai.create_multi_caption_pair_from_analysis(
            analysis, specs, history=history or None
        )
        cost.add(usages)
        return captions, cost
    finally:
        await ai.aclose()


def _baseline_takes_history(worktree: Path) -> bool:
    """Whether that commit's caption call accepts a ``history`` argument.

    Read before the first paid call: a baseline that ignores history writes a
    more repetitive "before" and flatters the current side, and the runtime
    refusal cannot fire on image 1 (which has no history yet) — so without this
    the run bills both halves of every image before anyone notices.
    """
    source = worktree / "publisher_v2" / "src" / "publisher_v2" / "services" / "ai.py"
    try:
        tree = ast.parse(source.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        # Unreadable: fail open. The worker then dies on image 1 and the run's
        # own abort stops it there, so at most one baseline image is paid for.
        return True
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef):
            if node.name != "create_multi_caption_pair_from_analysis":
                continue
            args = node.args
            names = [a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)]
            return "history" in names
    return True


def _baseline_analyze_wants_url(worktree: Path) -> bool:
    """True when that commit's VisionAnalyzerOpenAI refuses bytes."""
    source = worktree / "publisher_v2" / "src" / "publisher_v2" / "services" / "ai.py"
    try:
        return "Byte input not supported" in source.read_text(encoding="utf-8")
    except OSError:
        return False


def _caption_once_at_baseline(
    image: Path, worktree: Path, static_dir: Path, history: dict[str, list[str]] | None
) -> tuple[dict[str, str], Cost]:
    """Run one image through the BASELINE commit's code, not the working tree's.

    The point of the artefact is "did #82 reduce repetition", and #82 is code:
    the similarity gate, the history constraints, the structure directives. Only
    swapping the YAML runs both halves through today's machinery, so the table
    would answer "did the prompt text change the wording" instead. The baseline
    worktree is already checked out, so its ``publisher_v2/src`` goes on
    PYTHONPATH in a subprocess with its own interpreter state.
    """
    worker = worktree / "publisher_v2" / "src"
    payload = {
        "image": str(image),
        "static_dir": str(static_dir),
        "history": history or {},
        # Byte input for vision arrived in 6c0641d; before that, analyze() raises
        # for bytes and wants a URL. Read off the baseline's own source rather
        # than assumed from today's signature.
        "analyze_wants_url": _baseline_analyze_wants_url(worktree),
    }
    env = dict(os.environ)
    env["PYTHONPATH"] = str(worker)
    env["PV2_STATIC_CONFIG_DIR"] = str(static_dir)
    if payload["analyze_wants_url"]:
        # A pre-#93 baseline downloads the URL unless vision_max_dimension is 0,
        # and a data: URL cannot be downloaded, so 0 is the only way in. That is
        # an asymmetry, not a match: today's byte path defaults to 1024 and
        # resizes, so the baseline sees the full-size original while the current
        # side sees a 1024px re-encode, and only the baseline has the quality
        # fallback disabled. Disclosed in the report header rather than hidden.
        settings = json.loads(env.get("OPENAI_SETTINGS") or "{}")
        settings["vision_max_dimension"] = 0
        # The quality-escalation fallback retries with a dimension above 0, which
        # means downloading — and httpx cannot download a data: URL. Without this
        # a transient vision error turns into an UnsupportedProtocol traceback
        # instead of the retry the baseline intended.
        settings["vision_fallback_enabled"] = False
        env["OPENAI_SETTINGS"] = json.dumps(settings)
    proc = subprocess.run(  # nosec B603  # noqa: S603 — fixed argv; the payload goes in on stdin
        [sys.executable, "-c", _BASELINE_WORKER, json.dumps(payload)],
        cwd=str(worktree),
        env=env,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        tail = proc.stderr.strip()
        print(tail, file=sys.stderr)  # noqa: T201 — the full text, for the operator only
        # Only the last line reaches the caller: row.error is written into a
        # Markdown file meant for docs_v2, and a traceback from a process whose
        # environment holds the API key is not a redaction boundary.
        last = tail.splitlines()[-1] if tail else "no output"
        raise RuntimeError(f"baseline worker failed: {last[:200]}")
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    if history and not result.get("history_used"):
        # A baseline that ran without history produces a MORE repetitive "before",
        # which biases the artefact in #82's favour. Refuse rather than report it.
        raise RuntimeError(
            "baseline ran without history: its create_multi_caption_pair_from_analysis "
            "takes no history parameter, so the comparison would flatter the current side"
        )
    cost = Cost(
        calls=result["cost"]["calls"],
        prompt_tokens=result["cost"]["prompt_tokens"],
        completion_tokens=result["cost"]["completion_tokens"],
    )
    return result["captions"], cost


# Runs inside the baseline worktree, against the baseline's own publisher_v2.
_BASELINE_WORKER = """
import asyncio, base64, inspect, json, mimetypes, sys

payload = json.loads(sys.argv[1])

async def _main():
    from publisher_v2.config.loader import load_application_config
    from publisher_v2.config.static_loader import get_static_config
    from publisher_v2.core.models import CaptionSpec
    from publisher_v2.services.ai import AIService, CaptionGeneratorOpenAI, VisionAnalyzerOpenAI

    get_static_config.cache_clear()
    config = load_application_config()
    ai = AIService(VisionAnalyzerOpenAI(config.openai), CaptionGeneratorOpenAI(config.openai))
    calls = prompt_tokens = completion_tokens = 0
    def _add(usages):
        nonlocal calls, prompt_tokens, completion_tokens
        for usage in usages:
            calls += 1
            if usage is not None:
                prompt_tokens += getattr(usage, "prompt_tokens", 0) or 0
                completion_tokens += getattr(usage, "completion_tokens", 0) or 0
    try:
        with open(payload["image"], "rb") as handle:
            image_bytes = handle.read()
        # The baseline predates byte input (it arrived in 6c0641d): its analyze
        # raises for bytes and wants a URL. A data: URL is the only one that
        # works for a local file, and the baseline passes it through unchanged.
        # Feature-detected rather than assumed, so a newer baseline uses bytes.
        subject = image_bytes
        if payload["analyze_wants_url"]:
            # Such a baseline only passes a URL through untouched when
            # vision_max_dimension == 0; above that it tries to DOWNLOAD the URL,
            # and httpx rejects a data: one. The caller forces 0 for this run,
            # which means this side is NOT resized the way the current side is.
            mime = mimetypes.guess_type(payload["image"])[0] or "image/jpeg"
            subject = "data:" + mime + ";base64," + base64.b64encode(image_bytes).decode("ascii")
        analysis, vision_usage = await ai.analyzer.analyze(subject)
        _add([vision_usage])
        specs = CaptionSpec.for_platforms(config)
        caption_call = ai.create_multi_caption_pair_from_analysis
        # Older baselines have no history parameter. Checked, not caught: an
        # except TypeError here would also swallow one raised inside generation
        # and silently re-run it without history — a second paid call reported
        # as a success.
        takes_history = "history" in inspect.signature(caption_call).parameters
        if takes_history and payload["history"]:
            captions, _sd, usages, *_ = await caption_call(analysis, specs, history=payload["history"])
        else:
            captions, _sd, usages, *_ = await caption_call(analysis, specs)
        _add(usages)
    finally:
        # aclose() arrived in 989f9e1, after this baseline.
        closer = getattr(ai, "aclose", None)
        if closer is not None:
            await closer()
    print(json.dumps({
        "captions": captions,
        "cost": {
            "calls": calls,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
        },
        "history_used": bool(takes_history and payload["history"]),
    }))

asyncio.run(_main())
"""


def _refuse_if_prompts_are_overridden() -> None:
    """A tenant prompt override silently defeats the comparison (#146).

    CaptionGeneratorOpenAI only applies the static YAML caption prompts when the
    tenant config still holds the schema defaults. With a custom system_prompt or
    role_prompt in OPENAI_SETTINGS, both halves would use the same prompt and every
    similarity would come back ~1.00 — after paying for the whole run.
    """
    from publisher_v2.config.loader import load_application_config
    from publisher_v2.config.schema import OpenAIConfig

    config = load_application_config()
    defaults = OpenAIConfig(api_key="sk-placeholder")  # pragma: allowlist secret
    overridden = [
        name
        for name in ("system_prompt", "role_prompt")
        if getattr(config.openai, name, None) != getattr(defaults, name, None)
    ]
    if overridden:
        raise SystemExit(
            "OPENAI_SETTINGS overrides " + ", ".join(overridden) + ": the static caption prompts would be "
            "ignored and both halves of the comparison would use the same prompt. Remove the override "
            "for this run."
        )


def _cell(text: str) -> str:
    """Make a caption safe for one Markdown table cell."""
    return text.replace("|", "\\|").replace("\r\n", "\n").replace("\n", "<br>")


def _score_cells(caption: str, history: list[str]) -> tuple[str, str]:
    """The two harness numbers for one caption: tells rate, then cosine to its own history.

    PUB-049 AC7: these replace the trigram-only Delta column. ``history`` is the
    captions already emitted on that same side for earlier images, so the cosine
    answers "is this side repeating itself", which is what #146 asked. An empty
    caption, or a caption with no history yet, renders as an em dash rather than
    a fabricated 0.00.
    """
    from publisher_v2.utils.caption_metrics import tells_lexicon_hit_rate, tfidf_bigram_cosine

    if not caption:
        return "—", "—"
    tells = f"{tells_lexicon_hit_rate([caption]):.2f}"
    cosine = f"{tfidf_bigram_cosine(caption, history):.2f}" if history else "—"
    return tells, cosine


def _render(rows: list[Row], baseline: str, platforms: list[str]) -> str:
    lines = [
        "# Caption sample: baseline vs current (#146)",
        "",
        f"Baseline: `{baseline}` — that commit's own code and prompts, run in a subprocess.",
        "Current: the working tree.",
        "",
        "**One asymmetry, deliberate and unavoidable:** a pre-#93 baseline cannot take",
        "image bytes, so its half is given a `data:` URL, which that code only accepts",
        "with `vision_max_dimension = 0` (above 0 it downloads the URL) and with the",
        "quality-escalation fallback off (it retries by downloading). So the baseline",
        "sees the full-size original where the current side sees a 1024px re-encode.",
        'With the default `vision_detail="low"` the practical difference is small, but',
        "it is not nothing.",
        "",
        "- **Tells (baseline)** / **Tells (current)** are the PUB-049 tells-lexicon hit rate for that",
        "  one caption: 1.00 means it uses at least one stock AI-caption phrase, 0.00 means none.",
        "- **Cosine (baseline)** / **Cosine (current)** are the PUB-049 TF-IDF bigram cosine between",
        "  that caption and the captions already produced on the SAME side for earlier images. These",
        "  are the #82 evidence: if the current column is consistently lower, the captions repeat",
        "  themselves less across images. The first image has no history yet, so both read as —.",
        "",
        "| Image | Platform | Baseline caption | Current caption | Tells (baseline) | Tells (current) | "
        "Cosine (baseline) | Cosine (current) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    previous: dict[str, dict[str, list[str]]] = {"baseline": {}, "current": {}}
    for row in rows:
        if row.error and not row.captions:
            lines.append(f"| `{row.image}` | — | _{_cell(row.error)}_ | | | | | |")
            continue
        for platform in platforms:
            before = row.captions.get("baseline", {}).get(platform, "")
            after = row.captions.get("current", {}).get(platform, "")
            tells_b, cosine_b = _score_cells(before, previous["baseline"].get(platform, []))
            tells_c, cosine_c = _score_cells(after, previous["current"].get(platform, []))
            note = f" _({_cell(row.error)})_" if row.error else ""
            lines.append(
                f"| `{row.image}` | {platform} | {_cell(before)}{note} | {_cell(after)} | "
                f"{tells_b} | {tells_c} | {cosine_b} | {cosine_c} |"
            )
            if before:
                previous["baseline"].setdefault(platform, []).append(before)
            if after:
                previous["current"].setdefault(platform, []).append(after)

    deltas = _harness_deltas(rows, platforms)
    if deltas:
        lines += [
            "",
            "## Harness deltas (baseline vs current, lower = less repetitive)",
            "",
            "| Platform | Tells rate (baseline) | Tells rate (current) | Tells Δ | "
            "Mean cosine (baseline) | Mean cosine (current) | Cosine Δ |",
            "|---|---|---|---|---|---|---|",
        ]
        for platform, (tells_b, tells_c, cos_b, cos_c) in deltas.items():
            lines.append(
                f"| {platform} | {tells_b:.2f} | {tells_c:.2f} | {tells_c - tells_b:.2f} | "
                f"{cos_b:.2f} | {cos_c:.2f} | {cos_c - cos_b:.2f} |"
            )

    lines += [
        "",
        "## Observed cost per image",
        "",
        "A floor, not a bill: `AIService` drops usage-less caption responses before",
        "they reach the counter, and a silent fallback from the single-call SD path to",
        "`generate_multi` is a second paid call that is not counted. The vision call is",
        "counted either way.",
        "",
        "| Image | Variant | Calls | Prompt tokens | Completion tokens |",
        "|---|---|---|---|---|",
    ]
    for row in rows:
        for variant, cost in row.costs.items():
            lines.append(
                f"| `{row.image}` | {variant} | {cost.calls} | {cost.prompt_tokens} | {cost.completion_tokens} |"
            )
    return "\n".join(lines) + "\n"


def _harness_deltas(rows: list[Row], platforms: list[str]) -> dict[str, tuple[float, float, float, float]]:
    """Per platform: the tells rate and the mean self-similarity, for each side.

    PUB-049 AC7 replaces the trigram mean with the two harness numbers. The mean
    cosine is taken over every caption from the second image onwards, each scored
    against that side's own earlier captions — the first image has no history, so
    it contributes nothing rather than a zero.
    """
    from publisher_v2.utils.caption_metrics import tells_lexicon_hit_rate, tfidf_bigram_cosine

    deltas: dict[str, tuple[float, float, float, float]] = {}
    for platform in platforms:
        scored: dict[str, tuple[float, float]] = {}
        for variant in ("baseline", "current"):
            captions = [r.captions.get(variant, {}).get(platform, "") for r in rows]
            captions = [c for c in captions if c]
            cosines = [tfidf_bigram_cosine(c, captions[:i]) for i, c in enumerate(captions) if i]
            scored[variant] = (
                tells_lexicon_hit_rate(captions),
                sum(cosines) / len(cosines) if cosines else 0.0,
            )
        if any(r.captions.get(v, {}).get(platform) for r in rows for v in ("baseline", "current")):
            tells_b, cos_b = scored["baseline"]
            tells_c, cos_c = scored["current"]
            deltas[platform] = (tells_b, tells_c, cos_b, cos_c)
    return deltas


def run(args: argparse.Namespace) -> int:
    """Caption every sampled image on both sides and write the Markdown report.

    Checks out the baseline commit into a temporary git worktree, runs that
    half in a subprocess and the current half in-process, feeding each side its
    own captions back as history. Publishes nothing and writes no sidecar or
    state; the only output is the file at ``--out``. The worktree is removed in
    a finally block. Returns 0.

    Raises:
        SystemExit: On a bad image folder, no images, overridden prompt config,
            a baseline that cannot take history, or a baseline half that fails
            on the very first image (which would leave nothing to compare).
    """
    folder = Path(args.images).expanduser()
    if not folder.is_dir():
        raise SystemExit(f"not a folder: {folder}")
    _fill_unused_env()
    images = _image_paths(folder, args.limit)
    if not images:
        raise SystemExit(f"no images ({', '.join(IMAGE_SUFFIXES)}) in {folder}")

    live_static = REPO_ROOT / STATIC_REL
    worktree = Path(tempfile.mkdtemp(prefix="caption-sample-baseline-")) / "tree"

    rows: list[Row] = []
    platforms: set[str] = set()
    history: dict[str, dict[str, list[str]]] = {"baseline": {}, "current": {}}
    try:
        baseline_static = _checkout_baseline_static(args.baseline, worktree)
        _refuse_if_prompts_are_overridden()
        if not _baseline_takes_history(worktree):
            raise SystemExit(
                f"{args.baseline} has no history parameter on create_multi_caption_pair_from_analysis: "
                "its half would be written without the history the current half gets, which makes the "
                "'before' look more repetitive than it was. Pick a baseline that takes history."
            )
        for image in images:
            row = Row(image=image.name)
            for variant, static_dir in (("baseline", baseline_static), ("current", live_static)):
                try:
                    if variant == "baseline":
                        captions, cost = _caption_once_at_baseline(image, worktree, static_dir, history[variant])
                    else:
                        captions, cost = asyncio.run(_caption_once(image, static_dir, history[variant]))
                    row.captions[variant] = captions
                    row.costs[variant] = cost
                    platforms |= set(captions)
                    # Each side accumulates its OWN history, so the #82 machinery
                    # sees what that side actually produced.
                    for platform, text in captions.items():
                        if text:
                            history[variant].setdefault(platform, []).insert(0, text)
                            del history[variant][platform][HISTORY_DEPTH:]
                except Exception as exc:  # one bad variant must not discard the other
                    row.error = f"{variant}: {type(exc).__name__}: {exc}"
                    if variant == "baseline" and not any(r.captions.get("baseline") for r in rows):
                        # The baseline half has never worked in this run, so it
                        # will not start working on image 2. Stopping here costs
                        # one current-side call instead of twenty.
                        raise SystemExit(
                            f"baseline half failed on the first image and produced nothing: {row.error}\n"
                            "Nothing to compare against — fix the baseline before paying for the rest."
                        ) from exc
            rows.append(row)
            print(f"done: {image.name}", file=sys.stderr)  # noqa: T201 — operator-facing progress
    finally:
        os.environ.pop("PV2_STATIC_CONFIG_DIR", None)
        subprocess.run(  # nosec B603  # noqa: S603 — fixed argv
            [_git(), "worktree", "remove", "--force", str(worktree)],
            cwd=REPO_ROOT,
            check=False,
            capture_output=True,
        )
        shutil.rmtree(worktree.parent, ignore_errors=True)

    out = Path(args.out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(_render(rows, args.baseline, sorted(platforms) or ["telegram", "email"]))
    print(json.dumps({"images": len(rows), "out": str(out)}), file=sys.stderr)  # noqa: T201
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parse ``argv`` and run the sample; return the process exit code."""
    return run(parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
