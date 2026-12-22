"""PUB-134: the nightly caption eval measures what production writes.

``scripts/caption_eval.py`` is loaded by path, as ``test_caption_eval_script.py``
does: ``scripts/`` is not an importable package.

What this file pins:

- Platforms (AC4-AC6): the nightly captions only history platforms that have
  their own entry in the static caption registry (``generic`` does not count),
  sorted, with ``telegram`` as the fallback. ``_generate_snapshot`` and
  ``render_prompts`` agree. These tests build their own fixtures directory
  under ``tmp_path`` (copied analyses, synthetic history) and never read the
  committed history, which Phase B changes.
- Provenance (AC7, AC8): ``snapshot.json`` records ``caption_model`` and
  ``vision_model`` beside ``entries`` and ``report.md`` holds a
  ``Models: caption=X, vision/judge=Y`` line. The models in these tests are
  made up; the only real model id in this file is the one the committed
  baseline runs must record (Phase B, below).
- Failure detail (AC9-AC16): the withheld failure line gains
  ``(AIServiceError; cause=<C> status=<S> code=<K>)`` describing the direct
  ``__cause__`` under strict allow-list rules, and never prints upstream text.
  Every fake cause carries the marker ``ZQXLEAKYKEY`` in its ``args`` and its
  ``__str__`` / ``__repr__`` raise.
- Workflow (AC17, AC18): the report is uploaded on every uncancelled run, and
  the regenerate step still gets exactly one secret and no model.
- The committed baseline (Phase B, AC19-AC21): every ``baseline_runs/run*.json``
  is a 20-entry live run that records the baseline models and captions only
  ``email`` and ``telegram``; the history fixtures cover only those two; and
  the committed bars are exactly the bars derived from those runs, except
  ``closing_question_share``, which PUB-094 fixes by hand at 0.5. These tests
  read the committed fixtures on purpose: they are the check that a
  re-baseline was done from the right runs.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import re
import shutil
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml

from publisher_v2.core.exceptions import AIServiceError

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).parent / "fixtures" / "captions"
NIGHTLY_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "caption-eval-nightly.yml"

MARKER = "ZQXLEAKYKEY"

_SHA_PINNED_UPLOAD = re.compile(r"^actions/upload-artifact@[0-9a-f]{40}$")


def _module() -> Any:
    spec = importlib.util.spec_from_file_location("caption_eval", REPO_ROOT / "scripts" / "caption_eval.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["caption_eval"] = module
    spec.loader.exec_module(module)
    return module


# --- fixtures directory (AC4-AC6): never the committed history ----------------


def _fixtures_with_history(tmp_path: Path, platforms: list[str]) -> Path:
    """A disposable fixtures directory: the real analyses, synthetic history for ``platforms``."""
    fixtures = tmp_path / "fixtures"
    shutil.copytree(FIXTURES / "analyses", fixtures / "analyses")
    (fixtures / "history").mkdir()
    for platform in platforms:
        payload = {
            "platform": platform,
            "captions": [
                f"Synthetic {platform} history line one about rope and a quiet room.",
                f"Synthetic {platform} history line two about a lamp and a cold floor.",
            ],
        }
        (fixtures / "history" / f"{platform}.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return fixtures


# --- fake services (the OpenAI mock boundary) ---------------------------------


class _Modelled:
    """A generator or analyzer stand-in; carries ``model`` only when given one."""

    def __init__(self, model: str | None = None) -> None:
        if model is not None:
            self.model = model


class _SpecRecordingService:
    """Stands in for ``AIService``: records the specs and history every caption call receives."""

    def __init__(self, caption_model: str | None = None, vision_model: str | None = None) -> None:
        self.generator = _Modelled(caption_model)
        self.analyzer = _Modelled(vision_model)
        self.spec_keys: list[list[str]] = []
        self.histories: list[Any] = []

    async def create_multi_caption_pair_from_analysis(
        self,
        analysis: Any,
        specs: dict[str, Any],
        history: dict[str, list[str]] | None = None,
        voice_examples: Any = None,
        history_angles: Any = None,
    ) -> tuple[dict[str, str], str | None, list[Any], dict[str, str]]:
        self.spec_keys.append(sorted(specs))
        self.histories.append(json.loads(json.dumps(history)))
        n = len(self.spec_keys)
        captions = {platform: f"Fake caption {n} for {platform}, about a lamp and a knot." for platform in specs}
        return captions, None, [], {}


class _FailingService:
    """Stands in for ``AIService``: every caption call raises ``AIServiceError``, chained or not."""

    def __init__(self, cause: BaseException | None) -> None:
        self.cause = cause
        self.generator = _Modelled()
        self.analyzer = _Modelled()

    async def create_multi_caption_pair_from_analysis(self, *args: Any, **kwargs: Any) -> Any:
        if self.cause is None:
            raise AIServiceError(f"OpenAI multi-caption failed: {MARKER}")
        raise AIServiceError(f"OpenAI multi-caption failed: {MARKER}") from self.cause


# --- fake upstream errors (AC9-AC16): never openai.APIStatusError -------------


def _explode_on_text(self: BaseException) -> str:
    raise RuntimeError("the harness turned the upstream cause into text")


class _LeakyCause(Exception):
    """An upstream error whose text must never be rendered: ``str`` and ``repr`` raise."""

    __str__ = _explode_on_text
    __repr__ = _explode_on_text


class UpstreamAuthError(_LeakyCause):
    """Stands in for an SDK status error: ``status_code`` and ``code`` are set per test."""


class UpstreamConnectionError(_LeakyCause):
    """Stands in for an SDK connection error: no ``status_code``, no ``code``."""


class _RaisingStatusCause(_LeakyCause):
    """A cause whose ``status_code`` cannot even be read (AC16)."""

    code = "invalid_api_key"

    @property
    def status_code(self) -> int:
        raise RuntimeError(f"status_code exploded {MARKER}")


class _StrSubclass(str):
    pass


class _IntSubclass(int):
    pass


def _auth_cause(status_code: Any = 401, code: Any = "invalid_api_key") -> UpstreamAuthError:
    cause = UpstreamAuthError(f"Incorrect API key provided: sk-{MARKER}")
    cause.status_code = status_code  # type: ignore[attr-defined]
    cause.code = code  # type: ignore[attr-defined]
    return cause


def _assert_withheld(message: Any, exit_exc: SystemExit, captured: Any, caplog: pytest.LogCaptureFixture) -> str:
    """Every failure test's leak checks; returns the exit message."""
    assert isinstance(message, str), f"the failure must exit with a message, got {message!r}"
    for where, text in (
        ("stdout", captured.out),
        ("stderr", captured.err),
        ("log", caplog.text),
        ("exit message", message),
    ):
        assert MARKER not in text, f"the upstream text reached {where}: {text!r}"
    assert exit_exc.__cause__ is None, "the exit must not chain the upstream error"
    assert exit_exc.__suppress_context__ is True, "the exit must be raised `from None`"
    return message


def _nightly_failure(
    tmp_path: Path,
    cause: BaseException | None,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> str:
    """Run ``--nightly`` against a service that fails with ``cause``; return the checked exit message."""
    caplog.set_level(logging.DEBUG)
    mod = _module()
    service = _FailingService(cause)
    with patch.object(mod, "build_service", lambda: service), pytest.raises(SystemExit) as excinfo:
        mod.main(["--nightly", "--fixtures", str(FIXTURES), "--out", str(tmp_path / "out")])
    return _assert_withheld(excinfo.value.code, excinfo.value, capsys.readouterr(), caplog)


# --- AC4-AC6: platforms ---------------------------------------------------------


def test_nightly_captions_only_platforms_with_their_own_registry_entry(tmp_path: Path) -> None:
    """AC4: email and telegram have their own registry entry; instagram falls to generic and is dropped."""
    fixtures = _fixtures_with_history(tmp_path, ["email", "instagram", "telegram"])
    mod = _module()
    service = _SpecRecordingService()

    snapshot = asyncio.run(mod._generate_snapshot(service, fixtures))

    analyses = mod.load_analyses(fixtures)
    assert len(service.spec_keys) == len(analyses), "one caption call per fixture analysis"
    for index, keys in enumerate(service.spec_keys):
        assert keys == ["email", "telegram"], f"call {index} captioned {keys}, expected only email and telegram"
    assert len(snapshot["entries"]) == len(analyses)
    for entry in snapshot["entries"]:
        assert sorted(entry["captions"]) == ["email", "telegram"], f"{entry['analysis']}: {sorted(entry['captions'])}"

    full_history = mod.load_history(fixtures)
    assert sorted(full_history) == ["email", "instagram", "telegram"]
    for index, history in enumerate(service.histories):
        assert history == full_history, f"call {index}: the history argument must stay the full, unfiltered history"


def test_nightly_platforms_never_include_generic() -> None:
    """``generic`` is a registry key but not a platform of its own: a history file for it is not captioned."""
    mod = _module()

    assert mod.nightly_platforms({"email": [], "generic": [], "telegram": []}) == ["email", "telegram"]
    assert mod.nightly_platforms({"generic": []}) == ["telegram"]


def test_nightly_falls_back_to_telegram_when_no_history_platform_is_registered(tmp_path: Path) -> None:
    """AC5: with only an instagram history file, the nightly captions telegram alone."""
    fixtures = _fixtures_with_history(tmp_path, ["instagram"])
    mod = _module()
    service = _SpecRecordingService()

    snapshot = asyncio.run(mod._generate_snapshot(service, fixtures))

    assert service.spec_keys, "no caption call was made"
    for index, keys in enumerate(service.spec_keys):
        assert keys == ["telegram"], f"call {index} captioned {keys}, expected the telegram fallback alone"
    for entry in snapshot["entries"]:
        assert sorted(entry["captions"]) == ["telegram"], f"{entry['analysis']}: {sorted(entry['captions'])}"


def test_offline_prompt_render_uses_the_nightly_platforms(tmp_path: Path) -> None:
    """AC6: the offline render check builds prompts for the same platforms the nightly captions."""
    from publisher_v2.services.ai import CaptionGeneratorOpenAI

    fixtures = _fixtures_with_history(tmp_path, ["email", "instagram", "telegram"])
    mod = _module()
    original = CaptionGeneratorOpenAI._build_multi_prompt
    seen: list[list[str]] = []

    def _spy(role: Any, analysis: Any, specs: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        seen.append(sorted(specs))
        return original(role, analysis, specs, *args, **kwargs)

    with patch.object(CaptionGeneratorOpenAI, "_build_multi_prompt", staticmethod(_spy)):
        mod.render_prompts(fixtures)

    assert len(seen) == len(mod.load_analyses(fixtures)), "one prompt render per fixture analysis"
    for index, keys in enumerate(seen):
        assert keys == ["email", "telegram"], f"render {index} built specs for {keys}, expected email and telegram"


# --- AC7, AC8: provenance -------------------------------------------------------


def test_nightly_snapshot_and_report_record_the_models_that_ran(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC7: the generator's and the analyzer's model land in snapshot.json and report.md."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    out_dir = tmp_path / "out"
    mod = _module()
    service = _SpecRecordingService(caption_model="caption-x", vision_model="vision-y")

    with patch.object(mod, "build_service", lambda: service):
        code = mod.main(["--nightly", "--fixtures", str(FIXTURES), "--out", str(out_dir)])

    assert code == 0
    snapshot = json.loads((out_dir / "snapshot.json").read_text(encoding="utf-8"))
    assert "entries" in snapshot
    assert snapshot.get("caption_model") == "caption-x", f"snapshot keys: {sorted(snapshot)}"
    assert snapshot.get("vision_model") == "vision-y", f"snapshot keys: {sorted(snapshot)}"

    report = (out_dir / "report.md").read_text(encoding="utf-8")
    lines = [line.strip() for line in report.splitlines()]
    assert "Models: caption=caption-x, vision/judge=vision-y" in lines, f"no Models line in report.md:\n{report}"


def test_nightly_records_unknown_models_for_a_service_without_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC7: a generator or analyzer without ``model`` still runs; null in the snapshot, unknown in the report."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    mod = _module()

    cases = [
        (_SpecRecordingService(), None, None, "Models: caption=unknown, vision/judge=unknown"),
        (
            _SpecRecordingService(caption_model="caption-x"),
            "caption-x",
            None,
            "Models: caption=caption-x, vision/judge=unknown",
        ),
        (
            _SpecRecordingService(vision_model="vision-y"),
            None,
            "vision-y",
            "Models: caption=unknown, vision/judge=vision-y",
        ),
    ]
    for index, (service, caption_model, vision_model, line) in enumerate(cases):
        out_dir = tmp_path / f"out{index}"
        with patch.object(mod, "build_service", lambda service=service: service):
            code = mod.main(["--nightly", "--fixtures", str(FIXTURES), "--out", str(out_dir)])

        assert code == 0, f"case {index}: a service without models must not fail the run"
        snapshot = json.loads((out_dir / "snapshot.json").read_text(encoding="utf-8"))
        assert snapshot.get("caption_model", "<absent>") == caption_model, (
            f"case {index}: caption_model should be {caption_model!r}; snapshot keys {sorted(snapshot)}"
        )
        assert snapshot.get("vision_model", "<absent>") == vision_model, (
            f"case {index}: vision_model should be {vision_model!r}; snapshot keys {sorted(snapshot)}"
        )
        report = (out_dir / "report.md").read_text(encoding="utf-8")
        assert line in [row.strip() for row in report.splitlines()], f"case {index}: no {line!r} in report.md"


def test_score_snapshot_ignores_the_provenance_keys() -> None:
    """AC8 (pin): the provenance keys do not change the score table."""
    mod = _module()
    snapshot = json.loads((FIXTURES / "snapshot.json").read_text(encoding="utf-8"))
    bare = {"entries": snapshot["entries"]}
    with_provenance = {"caption_model": "caption-x", "vision_model": "vision-y", "entries": snapshot["entries"]}

    assert mod.score_snapshot(with_provenance, FIXTURES) == mod.score_snapshot(bare, FIXTURES)


# --- AC9-AC16: failure detail ---------------------------------------------------


def test_nightly_failure_names_cause_status_and_code_without_the_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """AC9: class, HTTP status and OpenAI error code, and nothing the upstream said."""
    message = _nightly_failure(tmp_path, _auth_cause(), capsys, caplog)

    assert "caption generation failed (AIServiceError; cause=UpstreamAuthError status=401 code=invalid_api_key)" in (
        message
    ), message
    assert "caption generation failed" in message and "withheld" in message, message


@pytest.mark.parametrize(
    "code",
    [
        "sk-ZQXLEAKYKEY",
        "invalid_api_key\n",
        "",
        "a" * 41,
        _StrSubclass("invalid_api_key"),
        401,
        {"code": "invalid_api_key"},
    ],
    ids=["key-shaped", "trailing-newline", "empty", "41-chars", "str-subclass", "int", "dict"],
)
def test_nightly_failure_reports_an_unsafe_code_as_unrecognised(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture, code: Any
) -> None:
    """AC10: a code that is not a plain ``str`` fully matching ``[a-z_]{1,40}`` prints as unrecognised."""
    message = _nightly_failure(tmp_path, _auth_cause(code=code), capsys, caplog)

    assert "code=unrecognised" in message, message
    assert "cause=UpstreamAuthError status=401" in message, message


@pytest.mark.parametrize(
    "status_code",
    [True, 99999, "401", _IntSubclass(401)],
    ids=["bool", "out-of-range", "str", "int-subclass"],
)
def test_nightly_failure_reports_an_unsafe_status_as_none(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture, status_code: Any
) -> None:
    """AC11: a status that is not a plain ``int`` in 100-599 prints as none."""
    message = _nightly_failure(tmp_path, _auth_cause(status_code=status_code), capsys, caplog)

    assert "status=none" in message, message
    assert "cause=UpstreamAuthError status=none code=invalid_api_key" in message, message


def test_nightly_failure_reports_an_unsafe_class_name_as_unrecognised(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """AC12: a class name that is not a plain identifier prints as unrecognised, and no newline escapes."""
    bad_class = type("Bad\nName", (Exception,), {"__str__": _explode_on_text, "__repr__": _explode_on_text})
    cause = bad_class(f"Incorrect API key provided: sk-{MARKER}")

    message = _nightly_failure(tmp_path, cause, capsys, caplog)

    assert "cause=unrecognised" in message, message
    assert "\n" not in message, f"a newline reached the failure line: {message!r}"


def test_nightly_failure_without_status_or_code_names_the_cause_class(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """AC13: a connection-style cause names its class; status and code are none."""
    cause = UpstreamConnectionError(f"Connection to sk-{MARKER} failed")

    message = _nightly_failure(tmp_path, cause, capsys, caplog)

    assert "cause=UpstreamConnectionError status=none code=none" in message, message


def test_failure_detail_describes_the_direct_cause_and_nothing_deeper(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """The detail is the direct ``__cause__`` only: a status and code one link further down are not reported."""
    cause = UpstreamConnectionError(f"Connection to sk-{MARKER} failed")
    cause.__cause__ = _auth_cause()

    message = _nightly_failure(tmp_path, cause, capsys, caplog)

    assert "cause=UpstreamConnectionError status=none code=none" in message, message
    assert "401" not in message and "invalid_api_key" not in message, message


def test_nightly_failure_without_a_cause_reports_none(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """AC14: an AIServiceError with no ``__cause__`` prints all three fields as none."""
    message = _nightly_failure(tmp_path, None, capsys, caplog)

    assert "cause=none status=none code=none" in message, message


class _CauselessFailingJudge:
    """Stands in for ``CaptionJudge``: ``score`` raises AIServiceError with no cause, as the real one does."""

    def __init__(self) -> None:
        self.calls = 0

    async def score(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        raise AIServiceError(f"Caption judge call failed: {MARKER}")


def test_judge_failure_reports_no_cause(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """AC14: ``--judge`` shares the failure line; a judge error has no cause, so cause=none."""
    caplog.set_level(logging.DEBUG)
    arm = tmp_path / "arm"
    arm.mkdir()
    run = {"entries": [{"analysis": "a01", "captions": {"telegram": "A lamp, a knot, a quiet room."}, "angles": {}}]}
    (arm / "run_1.json").write_text(json.dumps(run), encoding="utf-8")
    mod = _module()
    judge = _CauselessFailingJudge()

    def _explode(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("--judge must reach OpenAI only through build_judge()")

    with (
        patch.object(mod, "build_judge", lambda *args, **kwargs: judge),
        patch.object(mod, "build_service", _explode),
        patch.object(mod, "build_generator", _explode),
        pytest.raises(SystemExit) as excinfo,
    ):
        mod.main(["--judge", str(arm), "--fixtures", str(FIXTURES)])

    assert judge.calls == 1, "the judge was never called"
    message = _assert_withheld(excinfo.value.code, excinfo.value, capsys.readouterr(), caplog)
    assert "caption generation failed" in message and "withheld" in message, message
    assert "cause=none status=none code=none" in message, message


def test_rolling_failure_carries_the_same_detail_fields(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """AC15: ``--rolling`` shares the failure line and its detail clause."""
    caplog.set_level(logging.DEBUG)
    mod = _module()
    service = _FailingService(_auth_cause())

    with (
        patch.object(mod, "build_service", lambda *args, **kwargs: service),
        pytest.raises(SystemExit) as excinfo,
    ):
        mod.main(["--rolling", "--out", str(tmp_path / "rolling"), "--runs", "1", "--fixtures", str(FIXTURES)])

    message = _assert_withheld(excinfo.value.code, excinfo.value, capsys.readouterr(), caplog)
    assert "caption generation failed" in message and "withheld" in message, message
    assert "cause=UpstreamAuthError status=401 code=invalid_api_key" in message, message


def test_failure_detail_never_raises(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """AC16: when reading the cause raises, the run still exits cleanly with the literal fallback clause."""
    cause = _RaisingStatusCause(f"Incorrect API key provided: sk-{MARKER}")

    caplog.set_level(logging.DEBUG)
    mod = _module()
    service = _FailingService(cause)
    with patch.object(mod, "build_service", lambda: service), pytest.raises(SystemExit) as excinfo:
        mod.main(["--nightly", "--fixtures", str(FIXTURES), "--out", str(tmp_path / "out")])
    captured = capsys.readouterr()

    message = _assert_withheld(excinfo.value.code, excinfo.value, captured, caplog)
    assert "cause=unknown status=none code=none" in message, message
    assert "caption generation failed" in message and "withheld" in message, message
    # No traceback of THIS failure: neither the raising property's error nor its frame, nor the text the
    # cause refuses to render, reached the output. Deliberately not a bare "Traceback" check, nor a check for
    # function names: an unrelated earlier test can leave a log handler on a closed stream, and logging then
    # prints its own "--- Logging error ---" traceback, whose stack names this test and the harness frames.
    printed = captured.out + captured.err + caplog.text
    for needle in (
        "status_code exploded",
        "in status_code",
        "the harness turned the upstream cause into text",
    ):
        assert needle not in printed, f"a traceback of the failure was printed ({needle!r} in the output)"


# --- AC17, AC18: the workflow ---------------------------------------------------


def _nightly_workflow() -> dict[str, Any]:
    document = yaml.safe_load(NIGHTLY_WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(document, dict), "caption-eval-nightly.yml did not parse to a mapping"
    return document


def _regenerate_job(document: dict[str, Any]) -> dict[str, Any]:
    jobs = document.get("jobs") or {}
    assert "regenerate" in jobs, f"no regenerate job in {sorted(jobs)}"
    job: dict[str, Any] = jobs["regenerate"]
    return job


def test_nightly_workflow_uploads_the_report_on_every_uncancelled_run() -> None:
    """AC17: the report upload runs unless the run was cancelled, SHA-pinned, from build/caption-eval/."""
    steps = _regenerate_job(_nightly_workflow()).get("steps") or []
    uploads = [step for step in steps if str(step.get("uses", "")).startswith("actions/upload-artifact@")]
    assert len(uploads) == 1, f"expected exactly one upload-artifact step, found {len(uploads)}"
    upload = uploads[0]

    assert upload.get("if") == "${{ !cancelled() }}", f"upload condition is {upload.get('if')!r}"
    assert _SHA_PINNED_UPLOAD.match(upload["uses"]), f"upload-artifact is not SHA-pinned: {upload['uses']}"
    assert (upload.get("with") or {}).get("path") == "build/caption-eval/", upload.get("with")


def test_nightly_workflow_passes_only_the_api_key_and_no_model() -> None:
    """AC18 (pin): one secret, no model, and read access only, because the nightly just reports."""
    document = _nightly_workflow()
    job = _regenerate_job(document)

    regenerate = [step for step in job.get("steps") or [] if "--nightly" in str(step.get("run", ""))]
    assert len(regenerate) == 1, f"expected one step running --nightly, found {len(regenerate)}"
    step = regenerate[0]

    assert set((step.get("env") or {}).keys()) == {"OPENAI_API_KEY"}, f"regenerate env: {step.get('env')}"
    run = str(step["run"]).lower()
    for needle in ("gpt", "--model", "openai_settings", "caption_model", "vision_model"):
        assert needle not in run, f"the regenerate command names a model ({needle!r}): {step['run']!r}"

    for scope, env in (("workflow", document.get("env") or {}), ("job", job.get("env") or {})):
        assert "OPENAI_SETTINGS" not in env, f"the {scope} env sets OPENAI_SETTINGS"

    permissions = job.get("permissions", document.get("permissions"))
    assert permissions == {"contents": "read"}, permissions


# --- Phase B: the committed baseline (AC19-AC21) ------------------------------

# The model every committed baseline run must have been written and judged by.
# A re-baseline on another model changes this line in the same change as the runs.
BASELINE_MODEL = "gpt-6-luna"
LIVE_PLATFORMS = {"email", "telegram"}
BASELINE_ENTRIES = 20
# PUB-094: fixed by hand, not derived from the baseline runs.
FIXED_CLOSING_BAR = {"direction": "max", "value": 0.5}


def _baseline_runs() -> list[Path]:
    runs = sorted((FIXTURES / "baseline_runs").glob("run*.json"))
    assert runs, "no baseline runs are committed"
    return runs


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def test_every_baseline_run_records_the_baseline_models_and_live_platforms() -> None:
    """AC19: each committed run is a full live run on the baseline models, for the live platforms only."""
    for run in _baseline_runs():
        snapshot = _read_json(run)
        entries = snapshot.get("entries")

        assert isinstance(entries, list) and len(entries) == BASELINE_ENTRIES, f"{run.name}: not 20 entries"
        assert snapshot.get("caption_model") == BASELINE_MODEL, f"{run.name}: {snapshot.get('caption_model')!r}"
        assert snapshot.get("vision_model") == BASELINE_MODEL, f"{run.name}: {snapshot.get('vision_model')!r}"
        for entry in entries:
            platforms = set(entry.get("captions") or {})
            assert platforms == LIVE_PLATFORMS, f"{run.name}: an entry captions {sorted(platforms)}"


def test_history_fixtures_cover_only_live_platforms() -> None:
    """AC20: no history file is left for a platform production no longer has."""
    assert set(_module().load_history(FIXTURES)) == LIVE_PLATFORMS


def test_committed_bars_equal_the_derived_bars_except_the_fixed_closing_bar() -> None:
    """AC21: the committed bars are what the committed runs derive, apart from the bar PUB-094 fixes."""
    mod = _module()
    tables = [mod.score_snapshot(_read_json(run), FIXTURES) for run in _baseline_runs()]
    derived = mod.generate_thresholds(mod.worst_scores(tables))
    committed = _read_json(FIXTURES / "caption_eval_thresholds.json")

    assert committed["closing_question_share"] == FIXED_CLOSING_BAR
    assert set(committed) == set(derived)
    for metric, bar in derived.items():
        if metric != "closing_question_share":
            assert committed[metric] == bar, f"{metric}: committed {committed[metric]}, derived {bar}"
