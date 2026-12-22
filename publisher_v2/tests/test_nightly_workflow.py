"""The nightly caption evaluation reports; it changes nothing in the repository.

These tests read ``caption-eval-nightly.yml`` and run its step scripts, taken from the parsed
workflow and never copied here, with stand-ins for ``uv`` and ``gh`` on PATH. ``jq`` is the real
program. Nothing touches the network.

- The job that generates captions can only read the repository.
- A missed quality bar and a broken run are told apart by the name of the step that failed.
- The ``notify`` job opens an issue when two scheduled runs in a row fail the same way.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shlex
import subprocess  # nosec B404 - runs the workflow's own step scripts
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_FILE = "caption-eval-nightly.yml"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / WORKFLOW_FILE
FIXTURES_README = Path(__file__).parent / "fixtures" / "captions" / "README.md"
FIXTURE_SNAPSHOT = "publisher_v2/tests/fixtures/captions/snapshot.json"
GH_STUB = Path(__file__).parent / "gh_stub.py"

SCORE_STEP = "Score the snapshot"
QUALITY_STEP = "Quality bars"
GENERATE_STEP = "Regenerate the snapshot"
SETUP_STEP = "Set up uv and the project"
UPLOAD_STEP = "Upload the report unless the run was cancelled"

QUALITY_TITLE = "Nightly caption eval: quality bar missed twice in a row"
INFRASTRUCTURE_TITLE = "Nightly caption eval: run failed twice in a row"
TITLES = {"quality": QUALITY_TITLE, "infrastructure": INFRASTRUCTURE_TITLE}

OWNER = "octo-org"
REPO = f"{OWNER}/captions"
SERVER = "https://github.example"
BOT = "github-actions[bot]"

CURRENT_ID, CURRENT_NUMBER = 90100, 100
PREVIOUS_ID, PREVIOUS_NUMBER = 90057, 57
CANARY = "ZQXLEAKYTEXT"


# --- reading the workflow ---------------------------------------------------


def _workflow() -> dict[str, Any]:
    document = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(document, dict), f"{WORKFLOW_FILE} did not parse to a mapping"
    return document


def _job(name: str) -> dict[str, Any]:
    jobs = _workflow().get("jobs") or {}
    assert name in jobs, f"{WORKFLOW_FILE} has no `{name}` job, only {sorted(jobs)}"
    job: dict[str, Any] = jobs[name]
    return job


def _regenerate_step(name: str) -> dict[str, Any]:
    steps = _job("regenerate").get("steps") or []
    found = [step for step in steps if step.get("name") == name]
    assert len(found) == 1, f"expected one step named {name!r}, the job has {[step.get('name') for step in steps]}"
    step: dict[str, Any] = found[0]
    return step


def _permissions(job: dict[str, Any]) -> Any:
    """The permissions a job runs with: its own block, or else the workflow's."""
    return job["permissions"] if "permissions" in job else _workflow().get("permissions")


def _writes(permissions: Any) -> set[str]:
    """The scopes that can be written; without any block the repository default applies, so all of them."""
    if permissions is None or permissions == "write-all":
        return {"contents", "issues", "pull-requests"}
    if isinstance(permissions, str):
        return set()
    return {scope for scope, level in permissions.items() if level == "write"}


def _bash(step: dict[str, Any], job: dict[str, Any]) -> list[str]:
    """The command line the runner uses for a `run:` step."""
    shell = step.get("shell")
    for scope in (job, _workflow()):
        shell = shell or ((scope.get("defaults") or {}).get("run") or {}).get("shell")
    if shell is None:
        return ["/bin/bash", "-e"]
    assert shell == "bash", f"these scripts are meant for bash, not {shell!r}"
    return ["/bin/bash", "--noprofile", "--norc", "-eo", "pipefail"]


def _stub_program(directory: Path, name: str, script: str) -> None:
    directory.mkdir(exist_ok=True)
    program = directory / name
    program.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
    program.chmod(0o755)


def _run_step(
    step: dict[str, Any], job: dict[str, Any], script: str, tmp_path: Path, bin_dir: Path, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    path = tmp_path / "step.sh"
    path.write_text(script, encoding="utf-8")
    return subprocess.run(  # noqa: S603  # nosec B603 - the repository's own step script
        [*_bash(step, job), str(path)],
        cwd=tmp_path,
        env={"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "HOME": str(tmp_path), **env},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


# --- what the workflow may do -----------------------------------------------

_CHANGES_THE_REPOSITORY = re.compile(
    r"\bgit\s+(?:push|commit|branch|switch|checkout)\b|\bgh\s+pr\b|/pulls\b|/git/refs\b|/contents/|create-pull-request"
)


def test_nightly_opens_no_pull_request_and_cannot_write_contents() -> None:
    document = _workflow()
    problems: list[str] = []

    if document.get("permissions") != {"contents": "read"}:
        problems.append(f"workflow permissions are {document.get('permissions')!r}, not contents: read")
    for name, job in document["jobs"].items():
        for scope in sorted(_writes(_permissions(job)) & {"contents", "pull-requests"}):
            problems.append(f"job `{name}` can write {scope}")
        for step in job.get("steps") or []:
            text = f"{step.get('uses', '')}\n{step.get('run', '')}"
            if match := _CHANGES_THE_REPOSITORY.search(text):
                problems.append(f"job `{name}`, step {step.get('name')!r} runs `{match.group(0)}`")
            if str(step.get("uses", "")).startswith("actions/checkout@"):
                persists = (step.get("with") or {}).get("persist-credentials")
                if persists is not False:
                    problems.append(f"job `{name}`: the checkout leaves the token in .git/config")

    assert not problems, "\n".join(problems)


def test_only_the_notify_job_can_write_issues() -> None:
    notify = _job("notify")
    assert notify.get("permissions") == {"issues": "write", "actions": "read"}, notify.get("permissions")

    for name, job in _workflow()["jobs"].items():
        if name != "notify":
            assert "issues" not in _writes(_permissions(job)), f"job `{name}` can write issues"

    # The job that can write never sees the model key or a checkout, and runs no third-party code.
    steps = notify.get("steps") or []
    assert len(steps) == 1, f"notify has {len(steps)} steps, expected one script"
    assert not [step["uses"] for step in steps if "uses" in step], "notify runs an action"
    assert "OPENAI_API_KEY" not in yaml.safe_dump(notify)
    assert "secrets." not in yaml.safe_dump(notify), "notify reads a secret"
    assert "OPENAI_API_KEY" not in (_workflow().get("env") or {}), "the key is set for every job"
    assert "git clone" not in steps[0]["run"]
    assert "${{" not in steps[0]["run"], "the script holds an expression; pass the value through env"


# --- telling a missed bar from a broken run ---------------------------------


def _resolve_exit_code(text: str, step_id: str, code: int, quote: str = "") -> str:
    """Fill in the scoring step's `exit_code` output; any other expression stays."""
    reference = re.escape(f"steps.{step_id}.outputs.exit_code")
    return re.sub(rf"\$\{{\{{\s*{reference}\s*\}}\}}", f"{quote}{code}{quote}", text)


def _condition_holds(condition: str, step_id: str, code: int) -> bool:
    expression = condition.strip().removeprefix("${{").removesuffix("}}").strip()
    match = re.fullmatch(
        rf"steps\.{re.escape(step_id)}\.outputs\.exit_code\s*(==|!=)\s*'?(\d+)'?",
        expression,
    )
    assert match, f"cannot evaluate the condition {condition!r}; compare the exit_code output with a number"
    return (str(code) == match[2]) == (match[1] == "==")


def test_score_and_quality_steps_split_the_exit_codes(tmp_path: Path) -> None:
    """Scoring passes for 0 and 3 only; the last step then fails for 3, so its name marks a missed bar."""
    job = _job("regenerate")
    score = _regenerate_step(SCORE_STEP)
    quality = _regenerate_step(QUALITY_STEP)
    step_id = score.get("id")
    assert step_id, f"{SCORE_STEP!r} has no id, so no later step can read its exit code"

    names = [step.get("name") for step in job["steps"]]
    assert names[-1] == QUALITY_STEP, f"{QUALITY_STEP!r} is not the last step: {names}"
    assert names.index(GENERATE_STEP) < names.index(SCORE_STEP), names
    for step in job["steps"]:
        assert "continue-on-error" not in step, f"step {step.get('name')!r} hides its failure"
        if step.get("name") != GENERATE_STEP:
            assert "OPENAI_API_KEY" not in yaml.safe_dump(step), f"step {step.get('name')!r} gets the model key"

    for code, score_passes in ((0, True), (1, False), (2, False), (3, True)):
        work = tmp_path / f"code{code}"
        (work / "build/caption-eval").mkdir(parents=True)
        (work / "build/caption-eval/snapshot.json").write_text('{"entries": ["new"]}')
        committed = work / FIXTURE_SNAPSHOT
        committed.parent.mkdir(parents=True)
        committed.write_text('{"entries": ["old"]}')
        output = work / "output"
        output.touch()
        _stub_program(work / "bin", "uv", f'echo "$*" >> {shlex.quote(str(work / "uv.log"))}\nexit {code}')

        done = _run_step(score, job, score["run"], work, work / "bin", {"GITHUB_OUTPUT": str(output)})

        assert (done.returncode == 0) is score_passes, f"exit code {code} gave {done.returncode}: {done.stderr}"
        if not score_passes:
            assert done.returncode == code, f"exit code {code} was turned into {done.returncode}"
        assert f"exit_code={code}" in output.read_text().splitlines(), output.read_text()
        calls = (work / "uv.log").read_text().splitlines()
        assert len(calls) == 1 and "scripts/caption_eval.py --offline" in calls[0], calls
        assert "new" in committed.read_text(), "the committed snapshot was scored, not the regenerated one"

        if score_passes:
            env = {key: _resolve_exit_code(str(value), step_id, code) for key, value in quality.get("env", {}).items()}
            script = _resolve_exit_code(quality["run"], step_id, code)
            assert "${{" not in script + "".join(env.values()), "the quality step reads something else as well"
            runs = "if" not in quality or _condition_holds(str(quality["if"]), step_id, code)
            failed = runs and _run_step(quality, job, script, work, work / "bin", env).returncode != 0
            assert failed is (code == 3), f"{QUALITY_STEP!r} failed={failed} for exit code {code}"

    # Without a regenerated snapshot nothing may be scored in its place.
    empty = tmp_path / "empty"
    (empty / FIXTURE_SNAPSHOT).parent.mkdir(parents=True)
    (empty / FIXTURE_SNAPSHOT).write_text("{}")
    _stub_program(empty / "bin", "uv", "exit 3")
    done = _run_step(score, job, score["run"], empty, empty / "bin", {"GITHUB_OUTPUT": str(empty / "output")})
    assert done.returncode not in (0, 3), "a missing snapshot counts as a scored run"


# --- the notify script ------------------------------------------------------

_CONTEXT = {
    "github.token": "stub-token",
    "github.repository": REPO,
    "github.repository_owner": OWNER,
    "github.run_id": str(CURRENT_ID),
    "github.run_number": str(CURRENT_NUMBER),
    "github.server_url": SERVER,
    "github.api_url": "https://api.github.example",
    "github.event_name": "schedule",
    "github.workflow": "Caption Eval Nightly",
    "github.workflow_ref": f"{REPO}/.github/workflows/{WORKFLOW_FILE}@refs/heads/main",
}


def _expand(value: Any) -> str:
    def _lookup(match: re.Match[str]) -> str:
        name = match[1].strip()
        assert name in _CONTEXT, f"notify's env reads `{name}`, which this test does not know"
        return _CONTEXT[name]

    return re.sub(r"\$\{\{(.*?)\}\}", _lookup, str(value))


def _shown_name(key: str) -> str:
    """The name the API gives a job: its display name if the workflow sets one, or else its key."""
    return str(_job(key).get("name", key))


def _recorded_jobs(outcome: str) -> list[dict[str, Any]]:
    """What the jobs endpoint answers for a run whose `regenerate` job ended as `outcome`."""
    # outcome: (job conclusion, conclusions that differ from success)
    outcomes: dict[str, tuple[str | None, dict[str, str]]] = {
        "success": ("success", {}),
        "quality": ("failure", {QUALITY_STEP: "failure"}),
        "scoring crash": ("failure", {SCORE_STEP: "failure", QUALITY_STEP: "skipped"}),
        "generation": ("failure", {GENERATE_STEP: "failure", SCORE_STEP: "skipped", QUALITY_STEP: "skipped"}),
        "setup": (
            "failure",
            {SETUP_STEP: "failure", GENERATE_STEP: "skipped", SCORE_STEP: "skipped", QUALITY_STEP: "skipped"},
        ),
        "upload": ("failure", {UPLOAD_STEP: "failure", QUALITY_STEP: "skipped"}),
        "upload and quality": ("failure", {UPLOAD_STEP: "failure", QUALITY_STEP: "failure"}),
        # A job that hits timeout-minutes is reported as cancelled.
        "timeout": (
            "cancelled",
            {GENERATE_STEP: "cancelled", SCORE_STEP: "skipped", UPLOAD_STEP: "skipped", QUALITY_STEP: "skipped"},
        ),
        "timed out": ("timed_out", {GENERATE_STEP: "cancelled", SCORE_STEP: "skipped", QUALITY_STEP: "skipped"}),
        "cancelled after quality": ("cancelled", {QUALITY_STEP: "failure"}),
        "no conclusion": (None, {GENERATE_STEP: "failure", SCORE_STEP: "skipped", QUALITY_STEP: "skipped"}),
    }
    # The notify job is in the list too, and its own result must not matter.
    jobs = [_recorded_job(_shown_name("notify"), "failure", {"Open an issue": "failure"}, ["Open an issue"])]
    if outcome != "job missing":
        conclusion, different = outcomes[outcome]
        names = ["Checkout code", SETUP_STEP, GENERATE_STEP, SCORE_STEP, UPLOAD_STEP, QUALITY_STEP]
        jobs.append(_recorded_job(_shown_name("regenerate"), conclusion, different, names))
    return jobs


def _recorded_job(name: str, conclusion: str | None, different: dict[str, str], names: list[str]) -> dict[str, Any]:
    steps = [
        {"number": index, "name": step, "status": "completed", "conclusion": different.get(step, "success")}
        for index, step in enumerate(["Set up job", *names, "Complete job"], start=1)
    ]
    return {
        "name": name,
        "status": "completed",
        "conclusion": conclusion,
        "runner_name": CANARY,
        "head_branch": CANARY,
        "steps": steps,
    }


def _recorded_run(number: int, event: str = "schedule", status: str = "completed") -> dict[str, Any]:
    return {
        "id": 90000 + number,
        "run_number": number,
        "run_attempt": 1,
        "name": "Caption Eval Nightly",
        "path": f".github/workflows/{WORKFLOW_FILE}",
        "workflow_id": 777,
        "event": event,
        "status": status,
        "conclusion": "failure" if status == "completed" else None,
        "html_url": f"{SERVER}/{REPO}/actions/runs/{90000 + number}",
        "display_title": CANARY,
        "head_sha": CANARY,
        "head_commit": {"message": CANARY, "author": {"name": CANARY}},
        "actor": {"login": CANARY},
    }


def _issue(title: str, login: str = BOT, state: str = "open") -> dict[str, Any]:
    return {"number": 5, "title": title, "state": state, "user": {"login": login}, "body": CANARY}


@dataclass
class _Notified:
    returncode: int
    stdout: str
    stderr: str
    calls: list[dict[str, Any]]

    @property
    def created(self) -> list[dict[str, Any]]:
        """The fields of every issue the script opened."""
        return [
            call["fields"]
            for call in self.calls
            if call["ok"] and call["method"] == "POST" and call["endpoint"].split("?")[0].endswith("/issues")
        ]


def _notify(
    tmp_path: Path,
    current: str,
    previous: str | None,
    other_runs: str = "success",
    issues: list[dict[str, Any]] | None = None,
    fail: dict[str, str] | None = None,
) -> _Notified:
    """Run the notify script for run 100, whose previous scheduled run is 57.

    ``other_runs`` is the outcome of every run that must not be taken for the previous one: forty manual
    runs since then, an unfinished one, a later scheduled one and an older one.
    """
    job = _job("notify")
    steps = job.get("steps") or []
    assert len(steps) == 1 and "run" in steps[0], "notify is not a single script"
    step = steps[0]

    runs = [_recorded_run(101), _recorded_run(CURRENT_NUMBER, status="in_progress")]
    runs += [_recorded_run(99, status="in_progress")]
    runs += [_recorded_run(number, event="workflow_dispatch") for number in range(98, PREVIOUS_NUMBER, -1)]
    if previous is not None:
        # The older run comes first: the order of the list says nothing.
        runs += [_recorded_run(56), _recorded_run(PREVIOUS_NUMBER), _recorded_run(55)]
    jobs = {str(run["id"]): _recorded_jobs(other_runs) for run in runs}
    jobs[str(CURRENT_ID)] = _recorded_jobs(current)
    if previous is not None:
        jobs[str(PREVIOUS_ID)] = _recorded_jobs(previous)

    stub_dir = tmp_path / "gh-state"
    stub_dir.mkdir()
    state = {
        "repo": REPO,
        "workflow_file": WORKFLOW_FILE,
        "workflow_id": 777,
        "runs": runs,
        "jobs": jobs,
        "issues": issues or [],
        "fail": fail or {},
    }
    (stub_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
    command = " ".join(shlex.quote(part) for part in (sys.executable, "-I", "-S", str(GH_STUB), str(stub_dir)))
    _stub_program(tmp_path / "bin", "gh", f'exec {command} "$@"')

    # The runner sets these for every step, whatever the workflow's env says.
    env = {
        "CI": "true",
        "GITHUB_ACTIONS": "true",
        "GITHUB_REPOSITORY": REPO,
        "GITHUB_REPOSITORY_OWNER": OWNER,
        "GITHUB_RUN_ID": str(CURRENT_ID),
        "GITHUB_RUN_NUMBER": str(CURRENT_NUMBER),
        "GITHUB_SERVER_URL": SERVER,
        "GITHUB_EVENT_NAME": "schedule",
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "RUNNER_TEMP": str(tmp_path),
    }
    for scope in (_workflow(), job, step):
        env |= {key: _expand(value) for key, value in (scope.get("env") or {}).items()}

    done = _run_step(step, job, step["run"], tmp_path, tmp_path / "bin", env)
    log = stub_dir / "calls.jsonl"
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return _Notified(done.returncode, done.stdout, done.stderr, calls)


@pytest.mark.parametrize(
    ("current", "previous", "kind"),
    [
        ("quality", "quality", "quality"),
        ("generation", "generation", "infrastructure"),
        ("scoring crash", "setup", "infrastructure"),
        ("timeout", "timeout", "infrastructure"),
        ("timed out", "generation", "infrastructure"),
        ("upload", "job missing", "infrastructure"),
        ("generation", "no conclusion", "infrastructure"),
        ("upload and quality", "cancelled after quality", "infrastructure"),
    ],
)
def test_second_failure_of_the_same_class_opens_one_issue(
    tmp_path: Path, current: str, previous: str, kind: str
) -> None:
    result = _notify(tmp_path, current, previous)

    assert result.returncode == 0, result.stderr
    assert len(result.created) == 1, f"{len(result.created)} issues opened; calls: {result.calls}"
    issue = result.created[0]
    assert issue["title"] == TITLES[kind]
    assert issue["assignees"] == [OWNER]


@pytest.mark.parametrize(
    ("current", "previous"),
    [
        pytest.param("success", "quality", id="this-run-passed"),
        pytest.param("quality", "success", id="first-missed-bar"),
        pytest.param("generation", "success", id="first-broken-run"),
        pytest.param("quality", "generation", id="broken-then-missed-bar"),
        pytest.param("timeout", "quality", id="missed-bar-then-timeout"),
        pytest.param("quality", "upload and quality", id="missed-bar-with-a-second-failure"),
        pytest.param("quality", None, id="no-previous-quality"),
        pytest.param("generation", None, id="no-previous-broken"),
    ],
)
def test_no_issue_without_two_failures_of_the_same_class(tmp_path: Path, current: str, previous: str | None) -> None:
    """Every other run, manual ones included, failed the way this one did; none of them counts."""
    result = _notify(tmp_path, current, previous, other_runs=current)

    assert result.returncode == 0, result.stderr
    assert result.created == []


@pytest.mark.parametrize("kind", ["quality", "infrastructure"])
def test_an_open_issue_by_the_bot_prevents_a_second_one(tmp_path: Path, kind: str) -> None:
    outcome = {"quality": "quality", "infrastructure": "generation"}[kind]
    title = TITLES[kind]
    other_title = next(other for name, other in TITLES.items() if name != kind)
    # Enough other issues that the bot's is not on the first page of an unfiltered list.
    others = [_issue(f"Something else {number}", login="someone") for number in range(120)]

    def _created(name: str, issues: list[dict[str, Any]]) -> int:
        directory = tmp_path / name
        directory.mkdir()
        result = _notify(directory, outcome, outcome, issues=issues)
        assert result.returncode == 0, f"{name}: {result.stderr}"
        return len(result.created)

    assert _created("open-by-the-bot", [*others, _issue(title)]) == 0
    assert _created("same-title-by-a-user", [_issue(title, login="someone")]) == 1
    assert _created("closed-by-the-bot", [_issue(title, state="closed")]) == 1
    assert _created("other-titles-by-the-bot", [_issue(other_title), _issue(f"{title} (old)")]) == 1


@pytest.mark.parametrize("current", ["job missing", "no conclusion"])
def test_an_unrecorded_result_fails_instead_of_counting(tmp_path: Path, current: str) -> None:
    """`notify` starts after the job has ended, so no result for this run means the script looked wrongly.

    Counting that as a broken run would report good nights as failures, for example after a rename.
    """
    result = _notify(tmp_path, current, "generation")

    assert result.calls and all(call["ok"] for call in result.calls), f"a request failed: {result.calls}"
    assert result.created == [], "an issue was opened for a run without a result"
    assert result.returncode != 0, "a run without a result left the job green"
    assert re.search(r"^::error::\S", result.stdout + result.stderr, re.MULTILINE), "no ::error:: line says why"


def test_the_nightly_job_has_a_timeout() -> None:
    """Without one, a hanging run holds the job for GitHub's default of six hours."""
    minutes = _job("regenerate").get("timeout-minutes")
    assert isinstance(minutes, int) and 0 < minutes < 360, f"timeout-minutes is {minutes!r}"


def test_notify_runs_only_for_scheduled_runs() -> None:
    job = _job("notify")

    condition = str(job.get("if", "")).strip().removeprefix("${{").removesuffix("}}")
    assert re.sub(r"\s+", " ", condition).strip().replace('"', "'") == (
        "always() && github.event_name == 'schedule'"
    ), f"notify runs if {job.get('if')!r}"
    assert job.get("needs") in ("regenerate", ["regenerate"]), job.get("needs")


def test_issue_holds_only_class_steps_and_run_links(tmp_path: Path) -> None:
    for name, current, previous, kind, failed, passed in (
        ("quality", "quality", "quality", "quality", {QUALITY_STEP}, {GENERATE_STEP, SCORE_STEP, SETUP_STEP}),
        (
            "infrastructure",
            "generation",
            "setup",
            "infrastructure",
            {GENERATE_STEP, SETUP_STEP},
            {SCORE_STEP, QUALITY_STEP, UPLOAD_STEP},
        ),
    ):
        directory = tmp_path / name
        directory.mkdir()
        result = _notify(directory, current, previous)
        assert result.returncode == 0, result.stderr
        assert len(result.created) == 1, result.calls
        issue = result.created[0]
        body = issue["body"]

        assert set(issue) <= {"title", "body", "assignees"}, sorted(issue)
        assert kind in body.lower(), f"the class is missing: {body!r}"
        for step in failed:
            assert step in body, f"failed step {step!r} is missing: {body!r}"
        for step in passed:
            assert step not in body, f"step {step!r} did not fail: {body!r}"
        links = set(re.findall(r"https?://[^\s)>\]]+", body))
        assert links == {f"{SERVER}/{REPO}/actions/runs/{run}" for run in (CURRENT_ID, PREVIOUS_ID)}, links
        assert CANARY not in body, f"the issue repeats other text from the API: {body!r}"
        # Nothing that could hold captions or log output is even requested.
        for call in result.calls:
            assert not re.search(r"/(?:logs|artifacts|annotations|check-runs)\b", call["endpoint"]), call["endpoint"]


@pytest.mark.parametrize("mode", ["http", "network"])
@pytest.mark.parametrize("route", [f"jobs:{CURRENT_ID}", "runs", f"jobs:{PREVIOUS_ID}", "issues", "create"])
def test_an_api_failure_fails_the_notify_step(tmp_path: Path, route: str, mode: str) -> None:
    result = _notify(tmp_path, "quality", "quality", fail={route: mode})

    assert any(not call["ok"] for call in result.calls), f"the {route} request was never made: {result.calls}"
    assert result.returncode != 0, "the failed request left the job green"
    assert result.created == []


# --- the texts ---------------------------------------------------------------

_PULL_REQUEST = re.compile(r"\bpull requests?\b|\bPRs?\b|\bchange requests?\b", re.IGNORECASE)
# A sentence may still say that no pull request is opened, or that a person opens one.
_BY_A_PERSON_OR_NOT_AT_ALL = re.compile(r"\b(?:no|not|never|without|manual(?:ly)?|by hand|ordinary)\b", re.IGNORECASE)
_BY_HAND = re.compile(r"\bmanual(?:ly)?\b|\bby hand\b", re.IGNORECASE)


def _claims_a_nightly_pull_request(text: str) -> list[str]:
    sentences = re.split(r"(?<=[.!?:])\s+", " ".join(text.split()))
    return [
        sentence
        for sentence in sentences
        if _PULL_REQUEST.search(sentence)
        and re.search(r"nightly|workflow|open|branch", sentence, re.IGNORECASE)
        and not _BY_A_PERSON_OR_NOT_AT_ALL.search(sentence)
    ]


def test_nightly_texts_describe_the_artifact_not_a_pull_request() -> None:
    header = WORKFLOW.read_text(encoding="utf-8").split("\non:", 1)[0]
    header = " ".join(line.lstrip("# ") for line in header.splitlines() if line.startswith("#"))

    readme = FIXTURES_README.read_text(encoding="utf-8")
    bullet = re.search(r"^- `snapshot\.json`:.*?(?=^- |^#|\Z)", readme, re.MULTILINE | re.DOTALL)
    assert bullet, "the fixtures README no longer has its `snapshot.json` entry"

    spec = importlib.util.spec_from_file_location("caption_eval_texts", REPO_ROOT / "scripts" / "caption_eval.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    nightly = re.search(r"^``--nightly``.*?(?=^``--)", module.__doc__ or "", re.MULTILINE | re.DOTALL)
    assert nightly, "the script's docstring no longer describes --nightly"

    problems: list[str] = []
    for name, text in (
        ("workflow header", header),
        ("fixtures README", bullet.group(0)),
        ("script docstring", nightly.group(0)),
    ):
        problems += [f"{name}: {sentence!r}" for sentence in _claims_a_nightly_pull_request(text)]
        if not re.search(r"\bartifact\b", text, re.IGNORECASE):
            problems.append(f"{name} does not mention the artifact")
        if name != "script docstring" and not _BY_HAND.search(text):
            problems.append(f"{name} does not say that the committed snapshot is refreshed by hand")

    assert not problems, "\n".join(problems)
