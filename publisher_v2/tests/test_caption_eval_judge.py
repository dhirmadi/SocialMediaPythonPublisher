"""PUB-103 AC4-AC6: ``scripts/caption_eval.py --calibrate`` and ``--judge``.

The script is loaded by path, as ``test_caption_eval_rolling.py`` does:
``scripts/`` is not an importable package.

Interface this file pins (the implementer must match it):

- ``--calibrate FILE`` and ``--judge DIR [DIR ...]`` join the existing mutually
  exclusive modes; ``parse_args`` exposes them as ``args.calibrate`` and
  ``args.judge``, and ``--judge-model NAME`` as ``args.judge_model``.
- Both modes reach OpenAI only through ``build_judge(model)`` (AC6). Tests
  replace it with a fake judge whose ``async score(analysis, caption, persona,
  voice_examples=())`` returns a ``JudgeVerdict``. ``build_service`` and
  ``build_generator`` must not be called by either mode.
- Console numbers are checked by value on the line that names them: the
  Spearman line contains "spearman", the within-one line "within", the item
  count line "item", an arm's line its label, a ``--judge`` row its directory.
  Shares may print as decimals in [0, 1] or as percentages.
"""

from __future__ import annotations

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
from caption_pipeline_fakes import FakeOpenAI, install_fake_openai

from publisher_v2.core.models import ImageAnalysis

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).parent / "fixtures" / "captions"
JUDGED_EXAMPLE = FIXTURES / "judged_example.json"

# Synthetic tenant and caption text. Every string carries a marker that occurs
# nowhere else in the repository, so a leak is a plain substring search.
TENANT_SYSTEM = "ZQJSYSMARK synthetic persona: speak as the lighthouse keeper"
TENANT_ROLE = "ZQJROLEMARK synthetic role: write one line per platform"
TENANT_VOICE = [f"ZQJVOICEMARK{i} synthetic voice line number {i} about a lighthouse." for i in range(1, 9)]
TENANT_TAGS = {"telegram": [TENANT_VOICE[0], TENANT_VOICE[1]], "email": [TENANT_VOICE[2]]}
LEAK_MARKERS = ["ZQJSYSMARK", "ZQJROLEMARK", "ZQJVOICEMARK", "ZQJCAPMARK", "ZQJREASONMARK"]


def _module() -> Any:
    spec = importlib.util.spec_from_file_location("caption_eval", REPO_ROOT / "scripts" / "caption_eval.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["caption_eval"] = module
    spec.loader.exec_module(module)
    return module


def _write_tenant(path: Path) -> Path:
    payload = {
        "system_prompt": TENANT_SYSTEM,
        "role_prompt": TENANT_ROLE,
        "voice_profile": TENANT_VOICE,
        "voice_profile_tags": TENANT_TAGS,
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def _analysis_dump(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / "analyses" / f"{name}.json").read_text(encoding="utf-8"))


def _caption(score: int, tag: str) -> str:
    """A caption the fake judge scores ``score``: the score is spelled into the text as ``s<score>``."""
    return f"ZQJCAPMARK s{score} the rope at her hip, {tag}."


# --- the mock boundary: a fake judge from a fake build_judge() ----------------


class _FakeJudge:
    """Stands in for ``CaptionJudge``: scores a caption by the ``s<n>`` it carries."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[dict[str, Any]] = []

    async def score(
        self, analysis: Any, caption: str, persona: str, voice_examples: Any = (), image_url: str | None = None
    ) -> Any:  # returns JudgeVerdict
        from publisher_v2.core.exceptions import AIServiceError
        from publisher_v2.services.caption_judge import JudgeVerdict

        if self.fail:
            raise AIServiceError("upstream rejected key sk-ZQJLEAKYKEY-0000")
        self.calls.append(
            {
                "analysis": analysis,
                "caption": caption,
                "persona": persona,
                "voice_examples": list(voice_examples),
                "image_url": image_url,
            }
        )
        match = re.search(r"\bs(\d)\b", caption)
        assert match, "the harness passed a caption the test did not write"
        score = int(match.group(1))
        return JudgeVerdict(score=score, reason=f"ZQJREASONMARK verdict {score}")


class _TinyService:
    """Stands in for ``AIService`` in the existing modes: one fixed caption per platform."""

    def __init__(self) -> None:
        self.generator = type("_Gen", (), {"system_prompt": "s", "role_prompt": "r", "model": "m"})()
        self.calls = 0

    async def create_multi_caption_pair_from_analysis(
        self, analysis: Any, specs: dict[str, Any], history: Any = None, voice_examples: Any = None, **_: Any
    ) -> tuple[dict[str, str], str | None, list[Any], dict[str, str]]:
        self.calls += 1
        return {p: f"The lantern {self.calls} {p} waits for the light." for p in specs}, None, [], {}


class _Harness:
    """Runs ``main`` with ``build_judge`` (and ``build_service``) faked and every other OpenAI route blocked."""

    def __init__(self, judge: _FakeJudge | None = None) -> None:
        self.mod = _module()
        self.judge = judge or _FakeJudge()
        self.service = _TinyService()
        self.judge_models: list[Any] = []
        self.service_builds = 0

    def _build_judge(self, *args: Any, **kwargs: Any) -> _FakeJudge:
        self.judge_models.append(args[0] if args else kwargs.get("model"))
        return self.judge

    def _build_service(self, *args: Any, **kwargs: Any) -> _TinyService:
        self.service_builds += 1
        return self.service

    def run(self, argv: list[str], allow_service: bool = False) -> tuple[int, str]:
        """Return ``(exit code, SystemExit message)``; a SystemExit is an exit code, not a crash."""

        def _explode(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("the judge modes must reach OpenAI only through build_judge()")

        tripwire = FakeOpenAI(script=[AssertionError("an OpenAI call was made outside build_judge()")])
        with (
            pytest.MonkeyPatch.context() as mp,
            patch.object(self.mod, "build_service", self._build_service if allow_service else _explode),
            patch.object(self.mod, "build_generator", _explode),
            patch("openai.OpenAI", _explode),
        ):
            # raising=False: before the implementation lands there is no build_judge to replace,
            # and the test must then fail on the missing mode, not on the patch.
            mp.setattr(self.mod, "build_judge", self._build_judge, raising=False)
            install_fake_openai(mp, tripwire)
            try:
                result = self.mod.main(argv), ""
            except SystemExit as exc:
                plain = exc.code is None or isinstance(exc.code, int)
                result = (exc.code or 0, "") if plain else (1, str(exc.code))
        assert not tripwire.client_kwargs, "an OpenAI client was constructed outside build_judge()"
        assert not tripwire.calls, "an OpenAI call was made outside build_judge()"
        return result


# --- output helpers -------------------------------------------------------------


def _numbers(line: str) -> list[float]:
    return [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", line)]


def _has(line: str, value: float, tol: float = 0.01) -> bool:
    return any(abs(n - value) <= tol for n in _numbers(line))


def _has_share(line: str, value: float) -> bool:
    return _has(line, value) or _has(line, value * 100, tol=0.6)


def _lines_with(out: str, needle: str) -> list[str]:
    return [line for line in out.splitlines() if needle.lower() in line.lower()]


def _line_with(out: str, needle: str) -> str:
    lines = _lines_with(out, needle)
    assert lines, f"no output line mentions {needle!r}:\n{out}"
    return lines[0]


def _entries(payload: Any) -> list[dict[str, Any]]:
    """A per-item list, written bare or wrapped in an object with one list value."""
    if isinstance(payload, list):
        return payload
    assert isinstance(payload, dict), f"unexpected payload shape: {type(payload).__name__}"
    lists = [value for value in payload.values() if isinstance(value, list)]
    assert len(lists) == 1, f"expected one per-item list in {sorted(payload)}"
    return lists[0]


def _write_judged(path: Path, items: list[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"items": items}, indent=2), encoding="utf-8")
    return path


def _item(item_id: str, analysis: str, owner: int, judge: int, arm: str | None = None) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": item_id,
        "analysis": _analysis_dump(analysis),
        "caption": _caption(judge, item_id),
        "owner_score": owner,
    }
    if arm is not None:
        item["arm"] = arm
    return item


def _write_run(path: Path, entries: list[tuple[str, dict[str, str]]]) -> None:
    payload = {"entries": [{"analysis": name, "captions": captions, "angles": {}} for name, captions in entries]}
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


# --- AC4: --calibrate -------------------------------------------------------------


def test_calibrate_reports_spearman_and_arm_means(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Five items, no ties.

    owner 1,2,3,4,5 vs judge 1,2,5,3,4: d = 0,0,-2,1,1, sum d^2 = 6, rho = 1 - 36/120 = 0.7 (accepted).
    Within one point: 4 of 5 = 0.8.
    oldarmzqj (i1-i3): owner mean 2.0, judge mean 8/3. newarmzqj (i4, i5): owner 4.5, judge 3.5.
    A generation failure exits non-zero with the withheld-error message.
    """
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    tenant = _write_tenant(tmp_path / "persona.json")
    judged = _write_judged(
        tmp_path / "set" / "judged.json",
        [
            _item("i1", "a01", 1, 1, "oldarmzqj"),
            _item("i2", "a02", 2, 2, "oldarmzqj"),
            _item("i3", "a03", 3, 5, "oldarmzqj"),
            _item("i4", "a04", 4, 3, "newarmzqj"),
            _item("i5", "a05", 5, 4, "newarmzqj"),
        ],
    )
    harness = _Harness()

    code, message = harness.run(
        ["--calibrate", str(judged), "--tenant", str(tenant), "--judge-model", "judge-model-zqj"]
    )
    out = capsys.readouterr().out
    assert code == 0, f"--calibrate failed: {message}"
    assert harness.judge_models == ["judge-model-zqj"], "--judge-model must reach build_judge(model)"
    assert harness.service_builds == 0, "--calibrate must not build a caption service"

    # Every item judged once, with the tenant persona and its sampled voice examples.
    from publisher_v2.services.ai import sample_voice_examples

    assert len(harness.judge.calls) == 5
    by_caption = {call["caption"]: call for call in harness.judge.calls}
    raw = json.loads(judged.read_text(encoding="utf-8"))["items"]
    for item in raw:
        call = by_caption.get(item["caption"])
        assert call is not None, f"item {item['id']} was not judged"
        assert call["persona"] == TENANT_SYSTEM, "the persona is the tenant's system prompt"
        assert call["analysis"] == ImageAnalysis(**item["analysis"]), f"item {item['id']}: analysis"
        expected = sample_voice_examples(TENANT_VOICE, item["id"], TENANT_TAGS)
        assert call["voice_examples"] == expected, f"item {item['id']}: voice examples"

    # The report.
    assert any(_has(line, 5, tol=0) for line in _lines_with(out, "item")), f"no item count of 5 in:\n{out}"
    assert _has(_line_with(out, "spearman"), 0.7, tol=0.005), f"Spearman should be 0.7:\n{out}"
    assert _has_share(_line_with(out, "within"), 0.8), f"within-one share should be 0.8:\n{out}"
    old = _line_with(out, "oldarmzqj")
    assert _has(old, 2.0) and _has(old, 8 / 3), f"oldarmzqj means should be owner 2.0, judge 2.67: {old}"
    new = _line_with(out, "newarmzqj")
    assert _has(new, 4.5) and _has(new, 3.5), f"newarmzqj means should be owner 4.5, judge 3.5: {new}"
    assert "judge accepted" in out.lower() and "judge not accepted" not in out.lower()

    # calibration.json beside FILE.
    calibration = judged.parent / "calibration.json"
    assert calibration.is_file(), "calibration.json must be written beside FILE"
    rows = {row["id"]: row for row in _entries(json.loads(calibration.read_text(encoding="utf-8")))}
    assert set(rows) == {"i1", "i2", "i3", "i4", "i5"}
    expected_scores = {"i1": (1, 1), "i2": (2, 2), "i3": (3, 5), "i4": (4, 3), "i5": (5, 4)}
    for item_id, (owner, judge) in expected_scores.items():
        assert rows[item_id]["owner_score"] == owner
        assert rows[item_id]["judge_score"] == judge
        assert rows[item_id]["reason"] == f"ZQJREASONMARK verdict {judge}"

    # A generation failure: non-zero, the existing withheld-error message, no key material.
    failing = _Harness(judge=_FakeJudge(fail=True))
    code, message = failing.run(["--calibrate", str(judged), "--tenant", str(tenant)])
    captured = capsys.readouterr()
    assert code != 0, "a failed judge call must fail the run"
    assert "withheld" in message, f"expected the withheld-error message, got {message!r}"
    for text in (captured.out, captured.err, message):
        assert "ZQJLEAKYKEY" not in text


def test_calibrate_spearman_handles_ties_and_constant_scores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Ties take average ranks; a constant side has no correlation.

    Ties: owner 1,2,2,3 -> ranks 1,2.5,2.5,4; judge 1,3,2,3 -> ranks 1,3.5,2,3.5. Pearson on the
    ranks = 3.75 / 4.5 = 0.8333 (the no-ties shortcut 1 - 6*sum(d^2)/(n(n^2-1)) would give 0.85).
    Constant judge (all 3) vs owner 1,2,3,4: n/a, judge not accepted, within one = 3/4.
    Constant owner (all 4) vs judge 1,2,3,5: n/a, judge not accepted.
    """
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    tenant = _write_tenant(tmp_path / "persona.json")
    names = ["a01", "a02", "a03", "a04"]

    def _calibrate(label: str, owner: list[int], judge: list[int]) -> str:
        items = [_item(f"{label}{i}", names[i], owner[i], judge[i]) for i in range(4)]
        judged = _write_judged(tmp_path / label / "judged.json", items)
        code, message = _Harness().run(["--calibrate", str(judged), "--tenant", str(tenant)])
        out = capsys.readouterr().out
        assert code == 0, f"--calibrate ({label}) must exit 0 whatever the verdict: {message}"
        return out

    ties = _calibrate("ties", [1, 2, 2, 3], [1, 3, 2, 3])
    assert _has(_line_with(ties, "spearman"), 0.8333, tol=0.005), f"tied Spearman should be 0.8333:\n{ties}"
    assert "judge accepted" in ties.lower() and "judge not accepted" not in ties.lower()

    flat_judge = _calibrate("flatjudge", [1, 2, 3, 4], [3, 3, 3, 3])
    assert "n/a" in _line_with(flat_judge, "spearman").lower(), f"constant judge scores: n/a\n{flat_judge}"
    assert "judge not accepted" in flat_judge.lower()
    assert _has_share(_line_with(flat_judge, "within"), 0.75), f"within-one share should be 0.75:\n{flat_judge}"

    flat_owner = _calibrate("flatowner", [4, 4, 4, 4], [1, 2, 3, 5])
    assert "n/a" in _line_with(flat_owner, "spearman").lower(), f"constant owner scores: n/a\n{flat_owner}"
    assert "judge not accepted" in flat_owner.lower()


def test_calibrate_rejects_malformed_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A malformed judged set exits non-zero naming the file and the item id, never the caption."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    tenant = _write_tenant(tmp_path / "persona.json")
    good = _item("item_zqj_good", "a01", 3, 3)
    leak = "ZQJCAPMARK leak sentinel caption"

    def _bad_item(item_id: str, **changes: Any) -> dict[str, Any]:
        item = {"id": item_id, "analysis": _analysis_dump("a02"), "caption": leak, "owner_score": 3}
        item.update(changes)
        return {k: v for k, v in item.items() if v is not None}

    cases: list[tuple[str, str, str | None]] = []
    not_json = tmp_path / "judged_zqj_notjson.json"
    not_json.write_text("{not json " + leak, encoding="utf-8")
    cases.append(("not JSON", str(not_json), None))
    no_items = tmp_path / "judged_zqj_noitems.json"
    no_items.write_text(json.dumps({"rows": [good]}), encoding="utf-8")
    cases.append(("no items list", str(no_items), None))
    for label, item_id, changes in (
        ("owner_score out of range", "item_zqj_range", {"owner_score": 7}),
        ("owner_score not an integer", "item_zqj_type", {"owner_score": "high"}),
        ("analysis without description", "item_zqj_analysis", {"analysis": {"mood": "patient"}}),
        ("caption missing", "item_zqj_nocaption", {"caption": None}),
    ):
        path = _write_judged(tmp_path / f"judged_{item_id}.json", [good, _bad_item(item_id, **changes)])
        cases.append((label, str(path), item_id))

    for label, path, item_id in cases:
        code, message = _Harness().run(["--calibrate", path, "--tenant", str(tenant)])
        captured = capsys.readouterr()
        everything = captured.out + captured.err + message
        assert code != 0, f"{label}: a malformed judged set must fail"
        assert "usage:" not in captured.err, f"{label}: --calibrate must parse; the file must fail: {captured.err}"
        assert Path(path).name in everything, f"{label}: the failure must name the file"
        if item_id is not None:
            assert item_id in everything, f"{label}: the failure must name the item id"
        assert "ZQJCAPMARK" not in everything, f"{label}: the failure must never quote caption text"


def test_calibrate_passes_image_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An item's optional ``image_url`` reaches ``score``; an item without one sends None; never printed."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    tenant = _write_tenant(tmp_path / "persona.json")
    with_photo = _item("item_zqj_photo", "a01", 4, 4)
    with_photo["image_url"] = "https://example.invalid/ZQJURLMARK/a.jpg"
    without = _item("item_zqj_nophoto", "a02", 3, 3)
    path = _write_judged(tmp_path / "judged.json", [with_photo, without])

    harness = _Harness()
    code, message = harness.run(["--calibrate", str(path), "--tenant", str(tenant)])
    captured = capsys.readouterr()
    assert code == 0, message
    urls = {call["caption"]: call["image_url"] for call in harness.judge.calls}
    assert urls[with_photo["caption"]] == with_photo["image_url"]
    assert urls[without["caption"]] is None
    assert "ZQJURLMARK" not in captured.out + captured.err

    bad = _item("item_zqj_badurl", "a01", 4, 4)
    bad["image_url"] = 42
    code, message = _Harness().run(
        ["--calibrate", str(_write_judged(tmp_path / "bad.json", [bad])), "--tenant", str(tenant)]
    )
    assert code != 0 and "item_zqj_badurl" in message + capsys.readouterr().err


# --- AC5: --judge -------------------------------------------------------------------


def test_judge_mode_scores_run_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """One row per directory; empty captions are skipped.

    armA_zqj: scores 5,4,2 (run 1) and 4,1 (run 2): mean 3.2, 4-5 share 0.6, 1-2 share 0.4, 5 captions.
    armB_zqj: scores 1,1,3: mean 5/3, 4-5 share 0.0, 1-2 share 2/3, 3 captions.
    """
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    tenant = _write_tenant(tmp_path / "persona.json")
    arm_a = tmp_path / "armA_zqj"
    arm_b = tmp_path / "armB_zqj"
    arm_a.mkdir()
    arm_b.mkdir()
    _write_run(
        arm_a / "run_1.json",
        [
            ("a01", {"telegram": _caption(5, "a1t"), "email": _caption(4, "a1e")}),
            ("a02", {"telegram": _caption(2, "a2t"), "email": ""}),
        ],
    )
    _write_run(arm_a / "run_2.json", [("a01", {"telegram": _caption(4, "b1t"), "email": _caption(1, "b1e")})])
    _write_run(
        arm_b / "run_1.json",
        [
            ("a03", {"telegram": _caption(1, "c3t"), "email": _caption(1, "c3e")}),
            ("a04", {"telegram": _caption(3, "c4t")}),
        ],
    )
    harness = _Harness()

    code, message = harness.run(
        [
            "--judge",
            str(arm_a),
            str(arm_b),
            "--tenant",
            str(tenant),
            "--fixtures",
            str(FIXTURES),
            "--judge-model",
            "judge-model-zqj",
        ]
    )
    out = capsys.readouterr().out
    assert code == 0, f"--judge failed: {message}"
    assert harness.judge_models == ["judge-model-zqj"], "--judge-model must reach build_judge(model)"
    assert harness.service_builds == 0, "--judge must not build a caption service"

    analyses = harness.mod.load_analyses(FIXTURES)
    assert len(harness.judge.calls) == 8, "every non-empty caption is judged once, empty ones never"
    for call in harness.judge.calls:
        assert call["caption"], "an empty caption must not be judged"
        assert call["persona"] == TENANT_SYSTEM, "the persona is the tenant's system prompt"
    expected_analysis = {
        _caption(5, "a1t"): "a01",
        _caption(2, "a2t"): "a02",
        _caption(1, "c3t"): "a03",
        _caption(3, "c4t"): "a04",
    }
    for call in harness.judge.calls:
        if call["caption"] in expected_analysis:
            assert call["analysis"] == analyses[expected_analysis[call["caption"]]], "the entry's fixture analysis"

    def _row(directory: Path) -> str:
        line = _line_with(out, directory.name)
        return line.replace(str(directory), " ").replace(directory.name, " ")

    row_a = _row(arm_a)
    assert _has(row_a, 3.2), f"armA mean should be 3.2: {row_a}"
    assert _has_share(row_a, 0.6) and _has_share(row_a, 0.4), f"armA shares should be 0.6 / 0.4: {row_a}"
    assert _has(row_a, 5, tol=0), f"armA count should be 5: {row_a}"
    row_b = _row(arm_b)
    assert _has(row_b, 5 / 3), f"armB mean should be 1.67: {row_b}"
    assert _has_share(row_b, 0.0) and _has_share(row_b, 2 / 3), f"armB shares should be 0.0 / 0.67: {row_b}"
    assert _has(row_b, 3, tol=0), f"armB count should be 3: {row_b}"

    def _judged(directory: Path) -> set[tuple[str, str, str, int, str]]:
        path = directory / "judge.json"
        assert path.is_file(), f"{directory.name}/judge.json not written"
        rows = _entries(json.loads(path.read_text(encoding="utf-8")))
        out_rows = set()
        for row in rows:
            run = re.search(r"\d+", str(row["run"]))
            assert run, f"run {row['run']!r} names no run number"
            out_rows.add((run.group(), row["analysis"], row["platform"], row["score"], row["reason"]))
        return out_rows

    def _r(score: int) -> str:
        return f"ZQJREASONMARK verdict {score}"

    assert _judged(arm_a) == {
        ("1", "a01", "telegram", 5, _r(5)),
        ("1", "a01", "email", 4, _r(4)),
        ("1", "a02", "telegram", 2, _r(2)),
        ("2", "a01", "telegram", 4, _r(4)),
        ("2", "a01", "email", 1, _r(1)),
    }
    assert _judged(arm_b) == {
        ("1", "a03", "telegram", 1, _r(1)),
        ("1", "a03", "email", 1, _r(1)),
        ("1", "a04", "telegram", 3, _r(3)),
    }


def test_judge_mode_rejects_directory_without_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A directory with no ``run_*.json`` exits non-zero and names the directory."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    tenant = _write_tenant(tmp_path / "persona.json")
    good = tmp_path / "arm_good"
    empty = tmp_path / "arm_empty_zqj"
    good.mkdir()
    empty.mkdir()
    (empty / "report.md").write_text("not a run file\n", encoding="utf-8")
    _write_run(good / "run_1.json", [("a01", {"telegram": _caption(3, "g")})])

    code, message = _Harness().run(["--judge", str(good), str(empty), "--tenant", str(tenant)])
    captured = capsys.readouterr()
    assert code != 0, "a directory without run files must fail --judge"
    assert "usage:" not in captured.err, f"--judge must parse; the empty directory must fail: {captured.err}"
    assert "arm_empty_zqj" in captured.out + captured.err + message, "the failure must name the empty directory"


# --- AC6: no text on the console, one seam, existing modes ---------------------------


def test_judge_modes_never_print_caption_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """No console or log line from --calibrate or --judge carries caption, persona or reason text."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-used")
    tenant = _write_tenant(tmp_path / "persona.json")
    judged = _write_judged(
        tmp_path / "set" / "judged.json",
        [_item("p1", "a01", 2, 3, "old"), _item("p2", "a02", 4, 4, "new"), _item("p3", "a03", 5, 5, "new")],
    )
    run_dir = tmp_path / "arm_quiet"
    run_dir.mkdir()
    _write_run(run_dir / "run_1.json", [("a01", {"telegram": _caption(4, "q1"), "email": _caption(2, "q2")})])

    # The committed synthetic fixture is a valid --calibrate file (copied so calibration.json lands in tmp).
    example = tmp_path / "example" / JUDGED_EXAMPLE.name
    example.parent.mkdir()
    shutil.copy(JUDGED_EXAMPLE, example)
    example_items = json.loads(example.read_text(encoding="utf-8"))["items"]
    for item in example_items:
        item["caption"] = _caption(item["owner_score"], item["id"])  # the fake judge reads s<n>
    example.write_text(json.dumps({"items": example_items}), encoding="utf-8")

    texts: dict[str, str] = {}
    for label, argv in (
        ("calibrate", ["--calibrate", str(judged), "--tenant", str(tenant)]),
        ("judge", ["--judge", str(run_dir), "--tenant", str(tenant)]),
        ("example", ["--calibrate", str(example), "--tenant", str(tenant)]),
    ):
        caplog.clear()
        with caplog.at_level(logging.DEBUG):
            code, message = _Harness().run(argv)
        captured = capsys.readouterr()
        assert code == 0, f"--{label} failed: {message}"
        texts.update(
            {
                f"{label} stdout": captured.out,
                f"{label} stderr": captured.err,
                f"{label} log": caplog.text,
                f"{label} exit message": message,
            }
        )
    assert any(_has(line, len(example_items), tol=0) for line in _lines_with(texts["example stdout"], "item"))
    for where, text in texts.items():
        for marker in LEAK_MARKERS:
            assert marker not in text, f"{where} contains {marker}"


def test_existing_modes_unchanged_by_judge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--calibrate``/``--judge`` join the mode group; the five existing modes hold; the default judge model."""
    harness = _Harness()
    mod = harness.mod

    def _parse(argv: list[str]) -> Any:
        try:
            return mod.parse_args(argv)
        except SystemExit as exc:
            raise AssertionError(f"parse_args rejected {argv}") from exc

    args = _parse(["--calibrate", "set.json", "--judge-model", "m-zqj"])
    assert args.calibrate == "set.json" and args.judge_model == "m-zqj"
    assert not args.offline and not args.nightly and not args.rolling and not args.score and not args.judge
    args = _parse(["--judge", "dir_one", "dir_two"])
    assert args.judge == ["dir_one", "dir_two"] and not args.calibrate and not args.score
    for combo in (
        ["--calibrate", "x", "--judge", "y"],
        ["--calibrate", "x", "--rolling"],
        ["--judge", "y", "--score", "z"],
        ["--offline", "--judge", "y"],
    ):
        with pytest.raises(SystemExit):
            mod.parse_args(combo)
    capsys.readouterr()

    # Keep the loader's placeholders inside this test (build_generator fills absent ones into os.environ).
    for name, value in mod._UNUSED_ENV_PLACEHOLDERS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")  # pragma: allowlist secret

    # --offline: green on the committed snapshot.
    code, message = harness.run(["--offline"])
    assert code == 0, f"--offline regressed: {message}"

    # --nightly: snapshot.json + report.md through build_service.
    nightly = tmp_path / "nightly"
    code, message = harness.run(["--nightly", "--fixtures", str(FIXTURES), "--out", str(nightly)], allow_service=True)
    assert code == 0, f"--nightly regressed: {message}"
    assert (nightly / "snapshot.json").is_file() and (nightly / "report.md").is_file()

    # --generate-thresholds: bars from that snapshot.
    bars = tmp_path / "bars.json"
    code, message = harness.run(
        ["--generate-thresholds", "--snapshot", str(nightly / "snapshot.json"), "--out", str(bars)]
    )
    assert code == 0, f"--generate-thresholds regressed: {message}"
    assert "tells_lexicon_hit_rate" in json.loads(bars.read_text(encoding="utf-8"))

    # --rolling and --score.
    rolling = tmp_path / "rolling"
    tenant = _write_tenant(tmp_path / "persona.json")
    code, message = harness.run(
        ["--rolling", "--out", str(rolling), "--runs", "1", "--tenant", str(tenant)], allow_service=True
    )
    assert code == 0, f"--rolling regressed: {message}"
    assert (rolling / "report.md").is_file()
    code, message = harness.run(["--score", str(rolling)])
    assert code == 0, f"--score regressed: {message}"
    assert not harness.judge_models, "no existing mode may build a judge"
    capsys.readouterr()

    # The default judge model is the configured vision_model (resolved by the harness or by build_judge
    # itself), never the caption model; --judge-model overrides it.
    monkeypatch.setenv(
        "OPENAI_SETTINGS", json.dumps({"vision_model": "gpt-zqj-vision", "caption_model": "gpt-zqj-cap"})
    )
    run_dir = tmp_path / "arm_default"
    run_dir.mkdir()
    _write_run(run_dir / "run_1.json", [("a01", {"telegram": _caption(4, "d")})])
    default = _Harness()
    code, message = default.run(["--judge", str(run_dir), "--tenant", str(tenant)])
    assert code == 0, f"--judge without --judge-model failed: {message}"
    assert len(default.judge_models) == 1, "build_judge must be called once per run"
    assert default.judge_models[0] in (None, "gpt-zqj-vision"), (
        f"the default judge model must be the configured vision_model, got {default.judge_models[0]!r}"
    )
    capsys.readouterr()
