"""PUB-102 AC1, AC2, AC4-AC6: ``scripts/caption_eval.py --rolling`` and ``--score``.

The script is loaded by path, as ``test_caption_eval_script.py`` does:
``scripts/`` is not an importable package.

Interface this file pins (the implementer must match it):

- ``--rolling --out DIR [--runs N] [--tenant PATH] [--platforms a,b] [--model NAME]``
  and ``--score DIR [DIR ...]`` join the existing mutually exclusive modes;
  ``parse_args`` exposes them as ``args.rolling``, ``args.score`` and ``args.runs``.
- The rolling mode reaches OpenAI only through ``build_service()`` (AC6). Tests
  replace it with a fake that accepts any arguments, so the implementation may
  pass the tenant prompts and model to it, or set them on the returned
  service's ``generator`` (``system_prompt`` / ``role_prompt``) before the
  first caption call. Either is observable here; nothing else is.
- Passes run one after another; each pass captions the fixture analyses in
  name order, one ``create_multi_caption_pair_from_analysis`` call per analysis.
- Run files are ``DIR/run_<i>.json``, numbered from 1 or from 0.
- ``report.md`` and the console carry a markdown table (``| ... |`` rows) with
  one row per run whose first cell names it (``run 1``, ``run_1``...), one row
  whose first cell says ``mean``, metric columns headed by the metric function
  names, and shares printed as plain decimals in [0, 1]. ``--score`` prints the
  same columns with one mean row per directory, the first cell naming it.
"""

from __future__ import annotations

import asyncio
import copy
import importlib.util
import json
import os
import re
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from caption_pipeline_fakes import FakeOpenAI, install_fake_openai

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).parent / "fixtures" / "captions"
DEFAULT_TENANT = FIXTURES / "tenant_example.json"

# Text the fake generator holds before the run touches it: "the configured prompts".
CONFIGURED_SYSTEM = "configured system prompt placeholder"
CONFIGURED_ROLE = "configured role prompt placeholder"

# Synthetic tenant text. Every string carries a marker that occurs nowhere else
# in the repository, so a leak is a plain substring search.
TENANT_SYSTEM = "ZQXSYSMARK synthetic persona: speak as the lighthouse keeper"
TENANT_ROLE = "ZQXROLEMARK synthetic role: write one line per platform"
TENANT_VOICE = [f"ZQXVOICEMARK{i} synthetic voice line number {i} about a lighthouse." for i in range(1, 9)]
TENANT_TAGS = {"telegram": [TENANT_VOICE[0], TENANT_VOICE[1]], "email": [TENANT_VOICE[2]]}
TENANT_MARKERS = ["ZQXSYSMARK", "ZQXROLEMARK", "ZQXVOICEMARK", TENANT_SYSTEM, TENANT_ROLE, *TENANT_VOICE]

DEFAULT_PLATFORMS = ["telegram", "email"]
METRIC_COLUMNS = [
    "repeated_ending_share",
    "shared_ending_share",
    "photographer_handling_share",
    "viewer_fantasy_share",
    "opener_closer_trigram_share",
    "tells_lexicon_hit_rate",
    "closing_question_share",
]


def _module() -> Any:
    spec = importlib.util.spec_from_file_location("caption_eval", REPO_ROOT / "scripts" / "caption_eval.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["caption_eval"] = module
    spec.loader.exec_module(module)
    return module


def _write_tenant(path: Path) -> Path:
    path.write_text(
        json.dumps(
            {
                "system_prompt": TENANT_SYSTEM,
                "role_prompt": TENANT_ROLE,
                "voice_profile": TENANT_VOICE,
                "voice_profile_tags": TENANT_TAGS,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return path


# --- the mock boundary: a fake AIService from a fake build_service() ----------


class _FakeGenerator:
    """Holds the prompts the way ``CaptionGeneratorOpenAI`` does."""

    def __init__(self) -> None:
        self.system_prompt = CONFIGURED_SYSTEM
        self.role_prompt = CONFIGURED_ROLE
        self.model = "configured-caption-model"


class _RecordingService:
    """Stands in for ``AIService``: records what each caption call receives.

    Captions are unique per call (the call number), all contain "lantern",
    "waits" and "light", and all end on "for the light", so a run's top content
    word is "lantern" (alphabetical tie-break) and both ending shares are 1.0.
    """

    def __init__(self, fail: bool = False, caption_for: Any = None) -> None:
        self.generator = _FakeGenerator()
        self.calls: list[dict[str, Any]] = []
        self.fail = fail
        # Optional ``caption_for(call_number, platform) -> str | None``; None keeps the default caption.
        self.caption_for = caption_for
        # The running event loop per call, held by reference so a closed loop's id cannot be reused.
        self.loops: list[Any] = []

    async def create_multi_caption_pair_from_analysis(
        self,
        analysis: Any,
        specs: dict[str, Any],
        history: dict[str, list[str]] | None = None,
        voice_examples: list[str] | tuple[str, ...] | None = None,
        history_angles: dict[str, list[str | None]] | None = None,
    ) -> tuple[dict[str, str], str | None, list[Any], dict[str, str]]:
        from publisher_v2.core.exceptions import AIServiceError
        from publisher_v2.utils.captions import CONTENT_ANGLES

        if self.fail:
            raise AIServiceError("upstream rejected key sk-ZQXLEAKYKEY-0000")
        n = len(self.calls) + 1
        angle_names = list(CONTENT_ANGLES)
        self.loops.append(asyncio.get_running_loop())
        captions = {platform: f"The lantern {n} {platform} waits for the light." for platform in specs}
        if self.caption_for is not None:
            for platform in specs:
                custom = self.caption_for(n, platform)
                if custom is not None:
                    captions[platform] = custom
        angles = {platform: angle_names[(n + i) % len(angle_names)] for i, platform in enumerate(specs)}
        self.calls.append(
            {
                "analysis": copy.deepcopy(analysis),
                "platforms": list(specs),
                "history": copy.deepcopy(history),
                "voice_examples": None if voice_examples is None else list(voice_examples),
                "history_angles": copy.deepcopy(history_angles),
                "system_prompt": self.generator.system_prompt,
                "role_prompt": self.generator.role_prompt,
                "captions": dict(captions),
                "angles": dict(angles),
            }
        )
        return dict(captions), None, [], dict(angles)


class _Harness:
    """Runs ``main`` with ``build_service`` faked and every other OpenAI route blocked."""

    def __init__(self, service: _RecordingService | None = None) -> None:
        self.mod = _module()
        self.service = service or _RecordingService()
        self.build_calls: list[str] = []

    def _build_service(self, *args: Any, **kwargs: Any) -> _RecordingService:
        self.build_calls.append(repr(args) + repr(kwargs) + os.environ.get("OPENAI_SETTINGS", ""))
        return self.service

    def run(self, argv: list[str]) -> tuple[int, str]:
        """Return ``(exit code, SystemExit message)``; a SystemExit is an exit code, not a crash."""

        def _explode(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("the rolling/score modes must reach OpenAI only through build_service()")

        # Tripwire on the real client construction site: the shared fake replaces the
        # ``AsyncOpenAI`` that ``publisher_v2.services.ai`` builds, and must never be built.
        tripwire = FakeOpenAI(script=[AssertionError("an OpenAI caption call was made outside build_service()")])
        with (
            pytest.MonkeyPatch.context() as mp,
            patch.object(self.mod, "build_service", self._build_service),
            patch.object(self.mod, "build_generator", _explode),
            patch("openai.OpenAI", _explode),
        ):
            install_fake_openai(mp, tripwire)
            try:
                result = self.mod.main(argv), ""
            except SystemExit as exc:
                plain = exc.code is None or isinstance(exc.code, int)
                result = (exc.code or 0, "") if plain else (1, str(exc.code))
        assert not tripwire.client_kwargs, "an OpenAI client was constructed outside build_service()"
        assert not tripwire.calls, "an OpenAI call was made outside build_service()"
        return result

    def prompt_reached(self, marker: str, attribute: str) -> bool:
        """Whether the tenant text reached generation by either documented seam."""
        if any(marker in (call[attribute] or "") for call in self.service.calls):
            return True
        return any(marker in record for record in self.build_calls)


def _run_files(out_dir: Path) -> list[Path]:
    def _index(path: Path) -> int:
        return int(path.stem.split("_", 1)[1])

    return sorted(out_dir.glob("run_*.json"), key=_index)


def _passes(service: _RecordingService, runs: int, per_pass: int) -> list[list[dict[str, Any]]]:
    assert len(service.calls) == runs * per_pass, (
        f"expected {runs} passes of {per_pass} caption calls, got {len(service.calls)} calls"
    )
    return [service.calls[i * per_pass : (i + 1) * per_pass] for i in range(runs)]


def _tables(text: str) -> list[list[list[str]]]:
    """Every markdown table in ``text`` as rows of cells, separator rows dropped."""
    tables: list[list[list[str]]] = []
    current: list[list[str]] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("|") and stripped.endswith("|") and len(stripped) > 1:
            cells = [cell.strip() for cell in stripped[1:-1].split("|")]
            if cells and all(re.fullmatch(r":?-{2,}:?", cell) for cell in cells):
                continue
            current.append(cells)
        elif current:
            tables.append(current)
            current = []
    if current:
        tables.append(current)
    return tables


def _metric_table(text: str) -> list[list[str]]:
    for table in _tables(text):
        if any("photographer_handling_share" in cell for cell in table[0]):
            return table
    raise AssertionError(f"no markdown table with a photographer_handling_share column in:\n{text}")


def _column(header: list[str], name: str) -> int:
    matches = [i for i, cell in enumerate(header) if name in cell]
    assert matches, f"no {name} column in {header}"
    return matches[0]


def _cell(row: list[str], index: int) -> float:
    return float(row[index])


# --- AC1: production-shaped passes --------------------------------------------


def test_rolling_feeds_each_caption_back_as_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each caption joins its own pass's history; the fixture history is never used.

    History per platform is most-recent-first, capped at the caption-history
    ``window_size``; angles likewise, capped at ``angle_history_depth``. Each
    pass starts empty: passes are independent.
    """
    from publisher_v2.config.static_loader import get_static_config
    from publisher_v2.utils.captions import angle_history_depth

    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    window = get_static_config().ai_prompts.caption_history.window_size
    depth = angle_history_depth(window)
    harness = _Harness()
    tenant = _write_tenant(tmp_path / "persona.json")

    code, message = harness.run(["--rolling", "--out", str(tmp_path / "out"), "--runs", "2", "--tenant", str(tenant)])
    assert code == 0, f"--rolling failed: {message}"

    analyses = harness.mod.load_analyses(FIXTURES)
    names = sorted(analyses)
    fixture_captions = {caption for captions in harness.mod.load_history(FIXTURES).values() for caption in captions}

    for run_index, calls in enumerate(_passes(harness.service, runs=2, per_pass=len(names))):
        for k, call in enumerate(calls):
            where = f"run {run_index} call {k} ({names[k]})"
            assert call["analysis"] == analyses[names[k]], f"{where}: fixtures must be captioned in name order"
            assert sorted(call["platforms"]) == sorted(DEFAULT_PLATFORMS), f"{where}: default platforms"
            history = call["history"] or {}
            angles = call["history_angles"] or {}
            leaked = fixture_captions & {caption for captions in history.values() for caption in captions or []}
            assert not leaked, f"{where}: the fixture history must not be used"
            for platform in DEFAULT_PLATFORMS:
                expected = [calls[i]["captions"][platform] for i in range(k - 1, -1, -1)][:window]
                assert (history.get(platform) or []) == expected, (
                    f"{where} {platform}: history must be this pass's earlier captions, most-recent-first, "
                    f"capped at {window}; got {history.get(platform)}"
                )
                expected_angles = [calls[i]["angles"][platform] for i in range(k - 1, -1, -1)][:depth]
                assert (angles.get(platform) or []) == expected_angles, (
                    f"{where} {platform}: angle history must be this pass's earlier angles, capped at {depth}; "
                    f"got {angles.get(platform)}"
                )


def test_rolling_writes_one_file_per_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Pass ``i`` writes ``run_<i>.json`` holding ``{"entries": [{"analysis", "captions", "angles"}]}``."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    out_dir = tmp_path / "out"
    harness = _Harness()
    tenant = _write_tenant(tmp_path / "persona.json")

    code, message = harness.run(
        ["--rolling", "--out", str(out_dir), "--runs", "3", "--tenant", str(tenant), "--platforms", "telegram"]
    )
    assert code == 0, f"--rolling failed: {message}"

    files = _run_files(out_dir)
    assert [f.name for f in files] in (
        ["run_1.json", "run_2.json", "run_3.json"],
        ["run_0.json", "run_1.json", "run_2.json"],
    ), f"expected one run file per pass, got {sorted(p.name for p in out_dir.iterdir())}"

    names = sorted(harness.mod.load_analyses(FIXTURES))
    passes = _passes(harness.service, runs=3, per_pass=len(names))
    for path, calls in zip(files, passes, strict=True):
        entries = json.loads(path.read_text(encoding="utf-8"))["entries"]
        assert [entry["analysis"] for entry in entries] == names, f"{path.name}: one entry per analysis, in order"
        for entry, call in zip(entries, calls, strict=True):
            assert call["platforms"] == ["telegram"], "--platforms telegram must caption telegram only"
            assert entry["captions"] == call["captions"], f"{path.name} {entry['analysis']}: captions differ"
            assert entry["angles"] == call["angles"], f"{path.name} {entry['analysis']}: angles differ"


# --- AC2: the tenant file ------------------------------------------------------


def test_rolling_uses_tenant_prompts_and_voice_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The tenant prompts replace the configured ones; voice examples are sampled per analysis name.

    Without ``--tenant`` the committed synthetic ``tenant_example.json`` is used.
    """
    from publisher_v2.services.ai import sample_voice_examples

    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    harness = _Harness()
    tenant = _write_tenant(tmp_path / "persona.json")

    code, message = harness.run(["--rolling", "--out", str(tmp_path / "out"), "--runs", "1", "--tenant", str(tenant)])
    assert code == 0, f"--rolling failed: {message}"

    names = sorted(harness.mod.load_analyses(FIXTURES))
    (calls,) = _passes(harness.service, runs=1, per_pass=len(names))
    for name, call in zip(names, calls, strict=True):
        expected = sample_voice_examples(TENANT_VOICE, name, TENANT_TAGS, DEFAULT_PLATFORMS)
        assert expected, "sanity: the synthetic profile yields examples"
        assert list(call["voice_examples"] or []) == expected, f"{name}: voice examples must be sampled per name"

    assert harness.prompt_reached(TENANT_SYSTEM, "system_prompt"), "the tenant system prompt never reached generation"
    assert harness.prompt_reached(TENANT_ROLE, "role_prompt"), "the tenant role prompt never reached generation"
    for call in calls:
        if TENANT_SYSTEM in (call["system_prompt"] or ""):
            assert CONFIGURED_SYSTEM not in call["system_prompt"], "the tenant system prompt must replace, not append"
        if TENANT_ROLE in (call["role_prompt"] or ""):
            assert CONFIGURED_ROLE not in call["role_prompt"], "the tenant role prompt must replace, not append"

    # Default: the committed synthetic tenant.
    assert DEFAULT_TENANT.is_file(), f"missing committed synthetic tenant {DEFAULT_TENANT}"
    default = json.loads(DEFAULT_TENANT.read_text(encoding="utf-8"))
    assert default["voice_profile"], "the synthetic tenant needs a voice profile to exercise sampling"
    default_harness = _Harness()
    code, message = default_harness.run(["--rolling", "--out", str(tmp_path / "default"), "--runs", "1"])
    assert code == 0, f"--rolling without --tenant failed: {message}"
    (default_calls,) = _passes(default_harness.service, runs=1, per_pass=len(names))
    for name, call in zip(names, default_calls, strict=True):
        expected = sample_voice_examples(
            default["voice_profile"], name, default.get("voice_profile_tags"), DEFAULT_PLATFORMS
        )
        assert list(call["voice_examples"] or []) == expected, f"{name}: default tenant voice examples"
    assert default_harness.prompt_reached(default["system_prompt"], "system_prompt")
    assert default_harness.prompt_reached(default["role_prompt"], "role_prompt")


def test_rolling_output_never_contains_tenant_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """No output file and no console line carries the tenant's prompts or voice-profile text."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    out_dir = tmp_path / "out"
    harness = _Harness()
    tenant = _write_tenant(tmp_path / "persona.json")

    with caplog.at_level("DEBUG"):
        code, message = harness.run(["--rolling", "--out", str(out_dir), "--runs", "2", "--tenant", str(tenant)])
    captured = capsys.readouterr()
    assert code == 0, f"--rolling failed: {message}"
    assert _run_files(out_dir) and (out_dir / "report.md").is_file(), "the rolling run wrote no output to check"

    texts = {"stdout": captured.out, "stderr": captured.err, "log": caplog.text, "exit message": message}
    for path in sorted(p for p in out_dir.rglob("*") if p.is_file()):
        texts[str(path.relative_to(out_dir))] = path.read_text(encoding="utf-8", errors="replace")
    for where, text in texts.items():
        for marker in TENANT_MARKERS:
            assert marker not in text, f"{where} contains tenant text {marker!r}"


# --- AC4: the report -----------------------------------------------------------


def test_rolling_report_has_per_run_and_mean_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``report.md`` and the console carry one row per run plus a mean row, and the top words.

    A failed generation exits non-zero with the existing withheld-error message.
    """
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    out_dir = tmp_path / "out"
    harness = _Harness()
    tenant = _write_tenant(tmp_path / "persona.json")

    code, message = harness.run(["--rolling", "--out", str(out_dir), "--runs", "2", "--tenant", str(tenant)])
    out = capsys.readouterr().out
    assert code == 0, f"--rolling failed: {message}"
    report = (out_dir / "report.md").read_text(encoding="utf-8")

    table = _metric_table(report)
    header, rows = table[0], table[1:]
    for name in METRIC_COLUMNS:
        _column(header, name)
    _column(header, "top_content_word")
    _column(header, "word_share")
    _column(header, "distinct")

    run_rows = [row for row in rows if re.fullmatch(r"(?i)run[ _#-]?\d+", row[0])]
    mean_rows = [row for row in rows if "mean" in row[0].lower()]
    assert len(run_rows) == 2, f"expected one row per run, got {[row[0] for row in rows]}"
    assert len(mean_rows) == 1, f"expected one mean row, got {[row[0] for row in rows]}"

    # Every fake caption ends "... waits for the light." and none handles the model or invites the viewer.
    for row in [*run_rows, *mean_rows]:
        assert _cell(row, _column(header, "repeated_ending_share")) == pytest.approx(1.0), row
        assert _cell(row, _column(header, "shared_ending_share")) == pytest.approx(1.0), row
        assert _cell(row, _column(header, "photographer_handling_share")) == pytest.approx(0.0), row
        assert _cell(row, _column(header, "viewer_fantasy_share")) == pytest.approx(0.0), row
        assert _cell(row, _column(header, "closing_question_share")) == pytest.approx(0.0), row

    assert "lantern" in report, "the most frequent top words across runs must be listed"
    assert _metric_table(out) == table, "the console must print the same table as report.md"

    failing = _Harness(_RecordingService(fail=True))
    code, message = failing.run(
        ["--rolling", "--out", str(tmp_path / "failed"), "--runs", "1", "--tenant", str(tenant)]
    )
    captured = capsys.readouterr()
    combined = captured.out + captured.err + message
    assert code != 0, "a failed generation must exit non-zero"
    assert "caption generation failed" in combined and "withheld" in combined, combined
    assert "ZQXLEAKYKEY" not in combined, "the upstream error must be withheld"


# --- AC5: --score ---------------------------------------------------------------


def _write_run(path: Path, pairs: list[tuple[str, str]]) -> None:
    entries = [
        {"analysis": f"a{i + 1:02d}", "captions": {"telegram": telegram, "email": email}, "angles": {}}
        for i, (telegram, email) in enumerate(pairs)
    ]
    path.write_text(json.dumps({"entries": entries}, indent=2), encoding="utf-8")


HANDLING = [
    "I tied her wrists before the light changed.",
    "I touched her shoulder before the shot.",
    "I turned her toward the window.",
    "I told her to lift her chin.",
]
FANTASY = [
    "Imagine your hands on the rope.",
    "Picture yourself kneeling beside her.",
]
NEUTRAL = ["She holds the pose; I wait for the light.", "Look at the knot at her hip."]


def test_score_compares_directories_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """One mean row per directory, the AC4 columns, no network and no API key.

    arm_a: run 1 is all handling (1.0), run 2 half handling (0.5) -> mean 0.75; no fantasy.
    arm_b: every caption invites the viewer (1.0); no handling.
    """
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    arm_a = tmp_path / "arm_a"
    arm_b = tmp_path / "arm_b"
    arm_a.mkdir()
    arm_b.mkdir()
    _write_run(arm_a / "run_1.json", [(HANDLING[0], HANDLING[1]), (HANDLING[2], HANDLING[3])])
    _write_run(arm_a / "run_2.json", [(HANDLING[0], NEUTRAL[0]), (HANDLING[2], NEUTRAL[1])])
    _write_run(arm_b / "run_1.json", [(FANTASY[0], FANTASY[1]), (FANTASY[1], FANTASY[0])])
    _write_run(arm_b / "run_2.json", [(FANTASY[1], FANTASY[0]), (FANTASY[0], FANTASY[1])])
    harness = _Harness()

    code, message = harness.run(["--score", str(arm_a), str(arm_b)])
    out = capsys.readouterr().out
    assert code == 0, f"--score failed: {message}"
    assert not harness.build_calls, "--score must not build an AI service"

    table = _metric_table(out)
    header, rows = table[0], table[1:]
    for name in METRIC_COLUMNS:
        _column(header, name)
    assert len(rows) == 2, f"expected one mean row per directory, got {rows}"
    row_a = next(row for row in rows if "arm_a" in row[0])
    row_b = next(row for row in rows if "arm_b" in row[0])

    handling = _column(header, "photographer_handling_share")
    fantasy = _column(header, "viewer_fantasy_share")
    assert _cell(row_a, handling) == pytest.approx(0.75)
    assert _cell(row_a, fantasy) == pytest.approx(0.0)
    assert _cell(row_b, handling) == pytest.approx(0.0)
    assert _cell(row_b, fantasy) == pytest.approx(1.0)


def test_score_rejects_directory_without_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A directory with no ``run_*.json`` exits non-zero and names the directory."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    good = tmp_path / "arm_good"
    empty = tmp_path / "arm_empty_zqx"
    good.mkdir()
    empty.mkdir()
    (empty / "report.md").write_text("not a run file\n", encoding="utf-8")
    _write_run(good / "run_1.json", [(NEUTRAL[0], NEUTRAL[1])])

    code, message = _Harness().run(["--score", str(good), str(empty)])
    captured = capsys.readouterr()
    assert code != 0, "a directory without run files must fail the score"
    assert "usage:" not in captured.err, (
        f"--score must parse; the failure must come from the empty directory: {captured.err}"
    )
    assert "arm_empty_zqx" in captured.out + captured.err + message, "the failure must name the empty directory"


# --- AC6: the existing modes ----------------------------------------------------


def test_existing_modes_unchanged_by_rolling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--rolling``/``--score`` join the mode group; ``--offline``, ``--nightly`` and ``--generate-thresholds`` hold."""
    harness = _Harness()
    mod = harness.mod

    def _parse(argv: list[str]) -> Any:
        try:
            return mod.parse_args(argv)
        except SystemExit as exc:
            raise AssertionError(f"parse_args rejected {argv}") from exc

    args = _parse(["--rolling", "--out", str(tmp_path / "r")])
    assert args.rolling is True and not args.offline and not args.nightly and not args.generate_thresholds
    assert args.runs == 5, "AC1: five runs by default"
    args = _parse(["--score", "dir_one", "dir_two"])
    assert args.score == ["dir_one", "dir_two"] and not args.rolling
    for combo in (["--offline", "--rolling"], ["--nightly", "--score", "x"], ["--rolling", "--score", "x"]):
        with pytest.raises(SystemExit):
            mod.parse_args(combo)

    # --offline: still green on the committed snapshot, no key needed.
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    code, message = harness.run(["--offline"])
    assert code == 0, f"--offline regressed: {message}"

    # --nightly: still the fixture history, no voice examples, snapshot.json + report.md.
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    out_dir = tmp_path / "nightly"
    code, message = harness.run(["--nightly", "--fixtures", str(FIXTURES), "--out", str(out_dir)])
    assert code == 0, f"--nightly regressed: {message}"
    fixture_history = mod.load_history(FIXTURES)
    assert len(harness.service.calls) == 20
    for call in harness.service.calls:
        assert call["history"] == fixture_history, "--nightly must keep the fixed fixture history"
        assert not call["voice_examples"], "--nightly passes no voice examples"
    assert (out_dir / "snapshot.json").is_file() and (out_dir / "report.md").is_file()

    # --generate-thresholds: still derives bars from a snapshot.
    bars = tmp_path / "bars.json"
    code, message = harness.run(
        ["--generate-thresholds", "--snapshot", str(out_dir / "snapshot.json"), "--out", str(bars)]
    )
    assert code == 0, f"--generate-thresholds regressed: {message}"
    assert "tells_lexicon_hit_rate" in json.loads(bars.read_text(encoding="utf-8"))
    capsys.readouterr()


# --- PUB-102 review follow-up -----------------------------------------------------

# Raw email caption with a hashtag and curly quotes: the history must hold what
# ``format_caption`` makes of it (hashtags stripped, ASCII punctuation), not this.
RAW_EMAIL_CAPTION = "Her \u201cquiet\u201d hour by the window \u2014 rope at rest. #tag #rope"


def test_rolling_history_is_formatted_and_one_event_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC1: history holds ``format_caption`` output, empty captions add nothing, one event loop for all passes.

    Per pass of 20 calls: call 1 returns ``RAW_EMAIL_CAPTION`` for email, call 2
    an empty email caption; every other caption is the fake's default.
    """
    from publisher_v2.config.static_loader import get_static_config
    from publisher_v2.utils.captions import angle_history_depth, format_caption

    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    window = get_static_config().ai_prompts.caption_history.window_size
    depth = angle_history_depth(window)
    per_pass = 20

    def _caption_for(n: int, platform: str) -> str | None:
        k = (n - 1) % per_pass
        if platform == "email" and k == 0:
            return RAW_EMAIL_CAPTION
        if platform == "email" and k == 1:
            return ""
        return None

    harness = _Harness(_RecordingService(caption_for=_caption_for))
    tenant = _write_tenant(tmp_path / "persona.json")
    code, message = harness.run(["--rolling", "--out", str(tmp_path / "out"), "--runs", "3", "--tenant", str(tenant)])
    assert code == 0, f"--rolling failed: {message}"

    specs = harness.mod.build_specs(DEFAULT_PLATFORMS)
    formatted_email = format_caption("email", RAW_EMAIL_CAPTION, smart_hashtags=specs["email"].smart_hashtags)
    assert formatted_email != RAW_EMAIL_CAPTION and "#tag" not in formatted_email, "sanity: formatting must matter"
    assert formatted_email.isascii(), "sanity: the email path sanitizes to ASCII"

    for run_index, calls in enumerate(_passes(harness.service, runs=3, per_pass=per_pass)):
        # (a) call 2 sees the formatted caption, not the raw one.
        email_history = (calls[1]["history"] or {}).get("email") or []
        assert email_history == [formatted_email], (
            f"run {run_index}: the history must hold format_caption output; got {email_history}"
        )
        # (b) call 3: the empty caption of call 2 added neither a history entry nor an angle.
        third_history = (calls[2]["history"] or {}).get("email") or []
        third_angles = (calls[2]["history_angles"] or {}).get("email") or []
        assert third_history == [formatted_email], f"run {run_index}: an empty caption joined the history"
        assert third_angles == [calls[0]["angles"]["email"]], f"run {run_index}: an empty caption added its angle"
        # The whole pass follows the same rule.
        for k, call in enumerate(calls):
            for platform in DEFAULT_PLATFORMS:
                kept = [calls[i] for i in range(k - 1, -1, -1) if calls[i]["captions"][platform]]
                expected = [
                    format_caption(platform, c["captions"][platform], smart_hashtags=specs[platform].smart_hashtags)
                    for c in kept
                ][:window]
                expected_angles = [c["angles"][platform] for c in kept][:depth]
                assert ((call["history"] or {}).get(platform) or []) == expected, f"run {run_index} call {k} {platform}"
                assert ((call["history_angles"] or {}).get(platform) or []) == expected_angles, (
                    f"run {run_index} call {k} {platform} angles"
                )

    # (c) one event loop (one asyncio.run) for every pass.
    loops = harness.service.loops
    assert len(loops) == 3 * per_pass
    assert all(loop is loops[0] for loop in loops), (
        f"passes ran in {len({id(loop) for loop in loops})} event loops; all must share one asyncio.run"
    )


def test_build_generator_applies_tenant_overrides(
    monkeypatch: pytest.MonkeyPatch, env_first_config: None, fake_openai: Any
) -> None:
    """AC2: ``build_generator`` overrides reach the real generator; without them the configured values stand."""
    from publisher_v2.config.loader import load_application_config
    from publisher_v2.services.ai import CaptionGeneratorOpenAI

    monkeypatch.setenv("OPENAI_API_KEY", "sk-testkeynotreal1234567890abcdef")
    fake_openai(DEFAULT_PLATFORMS)
    mod = _module()

    system = "ZQXSYSMARK override system prompt for the generator"
    role = "ZQXROLEMARK override role prompt for the generator"
    model = "zqx-override-caption-model"
    generator = mod.build_generator(system_prompt=system, role_prompt=role, caption_model=model)
    assert isinstance(generator, CaptionGeneratorOpenAI)
    assert generator.system_prompt.startswith(system), "the tenant system prompt must lead the generator's"
    assert generator.role_prompt == role
    assert generator.model == model

    configured = CaptionGeneratorOpenAI(load_application_config().openai)
    plain = mod.build_generator()
    assert plain.system_prompt == configured.system_prompt
    assert plain.role_prompt == configured.role_prompt
    assert plain.model == configured.model
    assert system not in plain.system_prompt and plain.role_prompt != role and plain.model != model


_BAD_VALUE = "ZQXBADVALUE secret persona text that must never be echoed"
_MALFORMED_TENANTS: list[tuple[str, dict[str, Any], str]] = [
    ("null_system", {"system_prompt": None}, "system_prompt"),
    ("empty_system", {"system_prompt": ""}, "system_prompt"),
    ("list_role", {"role_prompt": [_BAD_VALUE]}, "role_prompt"),
    ("string_voice", {"voice_profile": _BAD_VALUE}, "voice_profile"),
    ("mixed_voice", {"voice_profile": [_BAD_VALUE, 7]}, "voice_profile"),
    ("list_tags", {"voice_profile_tags": [_BAD_VALUE]}, "voice_profile_tags"),
    ("string_tag_entry", {"voice_profile_tags": {"telegram": _BAD_VALUE}}, "voice_profile_tags"),
]


def test_rolling_rejects_malformed_tenant_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC2: a malformed tenant file exits non-zero naming the path and the key, never the value."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    base = {
        "system_prompt": TENANT_SYSTEM,
        "role_prompt": TENANT_ROLE,
        "voice_profile": TENANT_VOICE,
        "voice_profile_tags": TENANT_TAGS,
    }
    for label, override, key in _MALFORMED_TENANTS:
        path = tmp_path / f"tenant_{label}.json"
        path.write_text(json.dumps(base | override), encoding="utf-8")
        harness = _Harness()
        code, message = harness.run(
            ["--rolling", "--out", str(tmp_path / f"out_{label}"), "--runs", "1", "--tenant", str(path)]
        )
        captured = capsys.readouterr()
        combined = captured.out + captured.err + message
        assert code != 0, f"{label}: a malformed tenant file must fail the run"
        assert "usage:" not in captured.err, f"{label}: the failure must come from the tenant file: {captured.err}"
        assert path.name in combined, f"{label}: the failure must name the file: {combined!r}"
        assert key in combined, f"{label}: the failure must name the key {key!r}: {combined!r}"
        for marker in ["ZQXBADVALUE", *TENANT_MARKERS]:
            assert marker not in combined, f"{label}: the failure echoed tenant text {marker!r}"
        assert not harness.service.calls, f"{label}: no caption call may run on a malformed tenant file"
