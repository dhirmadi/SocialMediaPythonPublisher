"""A stand-in for the ``gh`` program that serves recorded GitHub API answers.

Run as ``python gh_stub.py <state_dir> api ...`` through a small wrapper named ``gh`` on PATH.
``state.json`` in the state directory holds the recorded runs, jobs and issues. Every call is
appended to ``calls.jsonl``. It follows real ``gh api`` where a script can trip over it:

- fields without an explicit method turn the request into a POST; with ``-X GET`` they are query parameters;
- lists are paged (30 per page unless ``per_page`` says otherwise, 100 at most) unless ``--paginate`` is given;
- list filters (``event``, ``status``, ``state``, ``creator``) are applied by the server;
- on an HTTP error the JSON error body goes to stdout and the exit code is 1.

Standard library only: it runs outside the test environment's site-packages.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit


class StubError(Exception):
    """The call fails; ``body`` is what GitHub would have answered."""

    def __init__(self, status: int, message: str, body: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.body = json.dumps({"message": message, "status": str(status)}) if body is None else body


_VALUE_OPTIONS = {
    "-X": "method",
    "--method": "method",
    "-H": "header",
    "--header": "header",
    "-f": "raw",
    "--raw-field": "raw",
    "-F": "typed",
    "--field": "typed",
    "--input": "input",
    "--hostname": "hostname",
    "--cache": "cache",
}
_FLAGS = {"--paginate", "--slurp", "--silent", "--include", "-i", "--verbose"}


def _read_source(name: str) -> str:
    return sys.stdin.read() if name == "-" else Path(name).read_text(encoding="utf-8")


def _parse(argv: list[str]) -> dict[str, Any]:
    if not argv or argv[0] != "api":
        raise StubError(0, f"only `gh api` is recorded, got: gh {' '.join(argv[:2])}", body="")
    call: dict[str, Any] = {"method": None, "endpoint": None, "fields": {}, "paginate": False, "slurp": False}
    fields: dict[str, Any] = call["fields"]
    rest = argv[1:]
    while rest:
        arg = rest.pop(0)
        if arg in _FLAGS:
            call[arg.lstrip("-")] = True
            continue
        name, value = arg, None
        if arg.startswith("--") and "=" in arg:
            name, value = arg.split("=", 1)
        elif re.match(r"^-[XHfF].", arg):
            name, value = arg[:2], arg[2:]
        kind = _VALUE_OPTIONS.get(name)
        if kind is None:
            if arg.startswith("-"):
                raise StubError(0, f"option {arg} is not supported here; filter with the jq program", body="")
            if call["endpoint"] is not None:
                raise StubError(0, f"unexpected argument {arg!r}", body="")
            call["endpoint"] = arg
            continue
        if value is None:
            value = rest.pop(0)
        if kind == "method":
            call["method"] = value.upper()
        elif kind == "input":
            fields.update(json.loads(_read_source(value)))
            call["method"] = call["method"] or "POST"
        elif kind in ("raw", "typed"):
            key, _, text = value.partition("=")
            if kind == "typed" and text.startswith("@"):
                text = _read_source(text[1:])
            if key.endswith("[]"):
                fields.setdefault(key[:-2], []).append(text)
            else:
                fields[key] = text
    call["method"] = call["method"] or ("POST" if fields else "GET")
    if not call["endpoint"]:
        raise StubError(0, "no endpoint given", body="")
    return call


def _page(items: list[Any], query: dict[str, str], paginate: bool) -> list[list[Any]]:
    size = min(int(query.get("per_page", 30)), 100)
    pages = [items[start : start + size] for start in range(0, len(items), size)] or [[]]
    if paginate:
        return pages
    number = int(query.get("page", 1))
    return [pages[number - 1] if number <= len(pages) else []]


def _runs(state: dict[str, Any], query: dict[str, str]) -> list[Any]:
    runs = state["runs"]
    if "event" in query:
        runs = [run for run in runs if run["event"] == query["event"]]
    if "status" in query:
        runs = [run for run in runs if query["status"] in (run["status"], run["conclusion"])]
    return runs


def _answer(state: dict[str, Any], call: dict[str, Any]) -> list[Any]:
    """The response pages for one call."""
    parts = urlsplit(call["endpoint"])
    path = parts.path.strip("/")
    query = dict(parse_qsl(parts.query))
    prefix = f"repos/{state['repo']}/"
    route = path.removeprefix(prefix) if path.startswith(prefix) else ""
    method = call["method"]
    failing = state.get("fail") or {}

    def _check(name: str) -> None:
        if name in failing:
            if failing[name] == "network":
                raise StubError(0, "error connecting to api.github.com", body="")
            raise StubError(502, "Server Error")

    if method == "POST" and route == "issues":
        _check("create")
        return [{"number": 1, "html_url": f"https://github.example/{state['repo']}/issues/1"}]
    if method != "GET":
        raise StubError(404, "Not Found")
    query.update({key: str(value) for key, value in call["fields"].items()})

    if match := re.fullmatch(r"actions/runs/(\d+)/jobs", route):
        _check(f"jobs:{match[1]}")
        jobs = state["jobs"].get(match[1])
        if jobs is None:
            raise StubError(404, "Not Found")
        return [{"total_count": len(jobs), "jobs": page} for page in _page(jobs, query, call["paginate"])]
    if match := re.fullmatch(r"actions/runs/(\d+)", route):
        for run in state["runs"]:
            if str(run["id"]) == match[1]:
                return [run]
        raise StubError(404, "Not Found")
    if match := re.fullmatch(r"actions/workflows/([^/]+)/runs", route):
        _check("runs")
        if match[1] not in (state["workflow_file"], str(state["workflow_id"])):
            raise StubError(404, "Not Found")
        runs = _runs(state, query)
        return [{"total_count": len(runs), "workflow_runs": page} for page in _page(runs, query, call["paginate"])]
    if route == "issues":
        _check("issues")
        wanted = query.get("state", "open")
        issues = [issue for issue in state["issues"] if wanted in ("all", issue["state"])]
        if "creator" in query:
            issues = [issue for issue in issues if issue["user"]["login"] == query["creator"]]
        return list(_page(issues, query, call["paginate"]))
    raise StubError(404, "Not Found")


def main(argv: list[str]) -> int:
    """Answer one ``gh`` call from the recorded state."""
    directory = Path(argv[0])
    state = json.loads((directory / "state.json").read_text(encoding="utf-8"))
    record: dict[str, Any] = {"argv": argv[1:]}
    try:
        if not os.environ.get("GH_TOKEN"):
            raise StubError(0, "To use GitHub CLI in a GitHub Actions workflow, set GH_TOKEN", body="")
        call = _parse(argv[1:])
        record.update(call)
        pages = _answer(state, call)
        record["ok"] = True
    except StubError as error:
        record["ok"] = False
        record["error"] = str(error)
        sys.stdout.write(error.body)
        sys.stderr.write(f"gh: {error}\n")
        return 1
    finally:
        with (directory / "calls.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps(record) + "\n")
    if call["slurp"]:
        sys.stdout.write(json.dumps(pages))
    elif all(isinstance(page, list) for page in pages):
        sys.stdout.write(json.dumps([item for page in pages for item in page]))
    else:
        sys.stdout.write("".join(json.dumps(page) for page in pages))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
