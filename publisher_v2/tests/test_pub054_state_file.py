"""PUB-054: the posted-state file belongs to standalone runs.

Orchestrated runs never open it and need the publish store instead. File access is counted where the
operating system is called (open, replace, flock), so the tests do not depend on helper names.
"""

from __future__ import annotations

import builtins
import fcntl
import io
import json
import os
from pathlib import Path
from typing import Any

import pytest
import test_pub109_publish_outcomes as pub109
from test_pub054_selection import CountingAnalyzer, workflow, write_state_file
from test_pub109_publish_outcomes import _Library, _Platform, _SpyStore, content_hash_of, sha_of

from publisher_v2.config.runtime_settings import RuntimeSettings
from publisher_v2.core.models import PublishResult
from publisher_v2.utils.state import _cache_path

ORCHESTRATED = RuntimeSettings(config_source="orchestrator", orchestrator_base_url="https://orchestrator.invalid")

store = pub109.store


def _files() -> list[str]:
    """Every file under the cache directory: the state file, its lock, a temporary copy."""
    return sorted(path.name for path in Path(os.environ["XDG_CACHE_HOME"]).rglob("*") if path.is_file())


def _state() -> dict[str, list[str]]:
    return json.loads(_cache_path().read_text(encoding="utf-8"))


@pytest.fixture
def access(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Notes ``lock``, ``unlock``, ``read`` and ``write`` of the state file, in order."""
    events: list[str] = []
    real_open, real_replace, real_flock = builtins.open, os.replace, fcntl.flock

    def _is_state_file(path: Any) -> bool:
        return isinstance(path, str | os.PathLike) and os.path.basename(os.fspath(path)) == "posted.json"

    def _open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if _is_state_file(file):
            events.append("write" if set(mode) & set("wax+") else "read")
        return real_open(file, mode, *args, **kwargs)

    def _replace(src: Any, dst: Any, **kwargs: Any) -> None:
        if _is_state_file(dst):
            events.append("write")
        real_replace(src, dst, **kwargs)

    def _flock(fd: Any, operation: int) -> None:
        events.append("unlock" if operation & fcntl.LOCK_UN else "lock")
        real_flock(fd, operation)

    monkeypatch.setattr(builtins, "open", _open)
    monkeypatch.setattr(io, "open", _open)  # what ``pathlib`` calls
    monkeypatch.setattr(os, "replace", _replace)
    monkeypatch.setattr(fcntl, "flock", _flock)
    return events


# --- AC2 --------------------------------------------------------------------------------------


@pytest.mark.parametrize("hashing", [True, False], ids=["hashing", "legacy"])
@pytest.mark.parametrize("name", [None, "a.jpg"], ids=["automatic", "named"])
@pytest.mark.parametrize("listed", [False, True], ids=["no-file", "image-in-file"])
async def test_pub054_orchestrated_run_never_touches_the_state_file(
    store: _SpyStore, access: list[str], listed: bool, name: str | None, hashing: bool
) -> None:
    """AC2: no file appears; one that is there is not opened and holds nothing back."""
    if listed:
        write_state_file(hashes=[sha_of("a.jpg")], content_hashes=[content_hash_of("a.jpg")])
    before = (_files(), _state() if listed else None)
    access.clear()
    telegram = _Platform("telegram")
    storage = _Library("a.jpg", "b.jpg", hashing=hashing)

    result = await workflow([telegram], storage, store, settings=ORCHESTRATED).execute(select_filename=name)

    assert access == []
    assert (_files(), _state() if listed else None) == before
    assert (result.success, result.image_name, telegram.sent) == (True, "a.jpg", ["a.jpg"])


@pytest.mark.parametrize(
    ("setup", "options", "refused"),
    [
        pytest.param({}, {}, True, id="automatic"),
        pytest.param({}, {"select_filename": "a.jpg"}, True, id="named"),
        pytest.param({}, {"preview_mode": True}, False, id="preview"),
        pytest.param({}, {"dry_publish": True}, False, id="dry-run"),
        pytest.param({"debug": True}, {}, False, id="debug"),
        pytest.param({"publish_enabled": False}, {}, False, id="publish-disabled"),
    ],
)
async def test_pub054_orchestrated_run_without_a_store_sends_nothing(
    access: list[str], setup: dict[str, bool], options: dict[str, Any], refused: bool
) -> None:
    """AC2: without the store a real run stops before the AI stage; runs that send nothing still work."""
    telegram, analyzer = _Platform("telegram"), CountingAnalyzer()
    storage = _Library("a.jpg")
    orchestrator = workflow([telegram], storage, None, analyzer=analyzer, settings=ORCHESTRATED, **setup)

    result = await orchestrator.execute(**options)

    assert telegram.sent == []
    if refused:
        assert (result.success, result.error) == (False, "publish_store_unavailable")
        assert analyzer.calls == 0
        assert result.outcome is None
    else:
        assert (result.image_name, result.error, analyzer.calls) == ("a.jpg", None, 1)
    assert (access, _files()) == ([], [])


@pytest.mark.parametrize("with_store", [True, False], ids=["store", "no-store"])
async def test_pub054_standalone_state_file_unchanged(store: _SpyStore, with_store: bool) -> None:
    """AC2: standalone, the file keeps its images out of selection and gains the image that was posted."""
    write_state_file(hashes=[sha_of("a.jpg")], content_hashes=[content_hash_of("a.jpg")])
    telegram = _Platform("telegram")
    orchestrator = workflow([telegram], _Library("a.jpg", "b.jpg"), store if with_store else None)

    automatic = await orchestrator.execute()

    assert (automatic.success, automatic.image_name) == (True, "b.jpg")
    assert _state() == {
        "hashes": sorted([sha_of("a.jpg"), sha_of("b.jpg")]),
        "dropbox_content_hashes": sorted([content_hash_of("a.jpg"), content_hash_of("b.jpg")]),
    }

    by_name = await orchestrator.execute(select_filename="a.jpg")

    # With a store the publish records decide about a named image, not the file.
    assert by_name.error == (None if with_store else "Already published: a.jpg")
    assert telegram.sent == (["b.jpg", "a.jpg"] if with_store else ["b.jpg"])


# --- AC9 --------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", [None, "a.jpg"], ids=["automatic", "named"])
@pytest.mark.parametrize("recorded", [False, True], ids=["new", "already-in-file"])
async def test_pub054_state_file_read_once_and_written_once(
    store: _SpyStore, access: list[str], recorded: bool, name: str | None
) -> None:
    """AC9: one read to select; one lock to save, and what another run added meanwhile is kept."""
    # The file has to exist: a missing one is never opened, and would hide a second read.
    write_state_file(hashes=[sha_of("other.jpg")], content_hashes=[content_hash_of("other.jpg")])
    access.clear()
    selecting: list[str] = []

    async def _another_run_saves(_image: str) -> PublishResult:
        selecting.extend(access)
        names = ["other.jpg", "meanwhile.jpg", *(["a.jpg"] if recorded else [])]
        write_state_file(hashes=[sha_of(n) for n in names], content_hashes=[content_hash_of(n) for n in names])
        access.clear()
        return telegram.result("ok")

    telegram = _Platform("telegram", _another_run_saves)

    result = await workflow([telegram], _Library("a.jpg"), store).execute(select_filename=name)

    assert (result.success, result.image_name) == (True, "a.jpg")
    assert selecting.count("read") <= 1
    assert access == ["lock", "read", *([] if recorded else ["write"]), "unlock"]
    kept = ["a.jpg", "other.jpg", "meanwhile.jpg"]
    assert _state() == {
        "hashes": sorted(sha_of(image) for image in kept),
        "dropbox_content_hashes": sorted(content_hash_of(image) for image in kept),
    }
