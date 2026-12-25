"""PUB-056: the Dropbox backend is gone, and what it left in stored files is still understood.

AC4 checks the manifests and the source tree. AC6 guards the names kept for existing sidecars and
the posted-state file; those tests hold before and after the removal. AC7 covers user-facing text.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from caption_pipeline_fakes import BaseDummyPublisher, make_app_config, stub_ai_service
from fastapi import HTTPException

from publisher_v2.core.workflow import WorkflowOrchestrator
from publisher_v2.services.managed_storage import ManagedStorage
from publisher_v2.services.sidecar_parser import parse_sidecar_text, rehydrate_sidecar_view
from publisher_v2.utils.preview import print_image_details, print_preview_footer
from publisher_v2.utils.state import _cache_path
from publisher_v2.web.routers.library import _check_library_available

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_PKG = REPO_ROOT / "publisher_v2" / "src" / "publisher_v2"

# Names kept on purpose, per file: sidecar fields, the posted-state key, the token redaction, the
# timing fields and the URL field of the workflow result and the preview.
_KEPT_NAMES: dict[str, set[str]] = {
    "app.py": {"dropbox_url", "dropbox_file_id", "dropbox_rev"},
    "core/models.py": {"dropbox_url"},
    "core/workflow.py": {"dropbox_list_ms", "dropbox_list_images_ms"},
    "services/sidecar.py": {"dropbox_file_id", "dropbox_rev"},
    "utils/captions.py": {"dropbox_file_id", "dropbox_rev"},
    "utils/logging.py": {"DROPBOX_TOKEN_REDACTED"},
    "utils/preview.py": {"dropbox_url"},
    "utils/state.py": {"dropbox_content_hashes"},
}
# Comments that explain a kept name; allowed, not required.
_KEPT_COMMENT_WORDS: dict[str, set[str]] = {
    "utils/captions.py": {"dropbox_"},  # "the legacy dropbox_* keys"
    "utils/logging.py": {"Dropbox"},  # labels the token pattern
}
_DROPBOX_WORD = re.compile(r"\w*dropbox\w*", re.IGNORECASE)


def _imported_modules(path: Path) -> set[str]:
    """Top-level package of every import in ``path``, function-level imports included."""
    modules: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            modules.add(node.module.split(".")[0])
    return modules


def test_pub056_dropbox_dependency_and_modules_are_gone() -> None:
    """AC4: no manifest names the SDK or its stub package, nothing imports it, both modules are deleted."""
    named = [
        f"{manifest}: {package}"
        for manifest in ("pyproject.toml", "uv.lock")
        for package in ("dropbox", "types-requests")
        if package in (REPO_ROOT / manifest).read_text(encoding="utf-8").lower()
    ]
    importers = [
        path.relative_to(REPO_ROOT).as_posix()
        for root in (SRC_PKG, REPO_ROOT / "scripts", REPO_ROOT / "publisher_v2" / "tests")
        for path in sorted(root.rglob("*.py"))
        if "dropbox" in _imported_modules(path)
    ]
    present = [rel for rel in ("services/storage.py", "tools/migrate_storage.py") if (SRC_PKG / rel).exists()]

    assert (named, importers, present) == ([], [], [])


def test_pub056_source_mentions_dropbox_only_in_kept_names() -> None:
    """AC4: every remaining mention in the package is a kept name in the file it is kept for."""
    found: dict[str, set[str]] = {}
    for path in sorted(SRC_PKG.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        words = set(_DROPBOX_WORD.findall(path.read_bytes().decode("utf-8", errors="replace")))
        if words:
            found[path.relative_to(SRC_PKG).as_posix()] = words

    unexpected = {
        rel: sorted(extra)
        for rel, words in found.items()
        if (extra := words - _KEPT_NAMES.get(rel, set()) - _KEPT_COMMENT_WORDS.get(rel, set()))
    }
    lost = {rel: sorted(gone) for rel, names in _KEPT_NAMES.items() if (gone := names - found.get(rel, set()))}

    assert unexpected == {}
    assert lost == {}, "names kept for existing files and log readers were renamed or dropped"


def test_pub056_old_sidecar_fields_are_still_read() -> None:
    """AC6: a sidecar written on the old backend parses, its identity fields included."""
    text = (
        "a kneeling figure, window light\n"
        "\n"
        "# ---\n"
        "# image_file: a.jpg\n"
        "# dropbox_file_id: id:abc123\n"
        "# dropbox_rev: 015f9a\n"
        "# caption: Rope marks on warm skin\n"
    )

    sd_caption, metadata = parse_sidecar_text(text)

    assert sd_caption == "a kneeling figure, window light"
    assert metadata is not None
    assert (metadata["dropbox_file_id"], metadata["dropbox_rev"]) == ("id:abc123", "015f9a")
    assert rehydrate_sidecar_view(text)["caption"] == "Rope marks on warm skin"


async def test_pub056_recorded_content_hash_is_not_selected_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC6: a hash stored under ``dropbox_content_hashes`` keeps its image out of selection.

    Real managed storage over the shared S3 fake, and a real posted-state file in today's format.
    """
    from web.conftest import FakeS3

    s3 = FakeS3()
    monkeypatch.setattr("publisher_v2.services.managed_storage.boto3.client", lambda *args, **kwargs: s3)
    s3.add("Photos/posted.jpg", b"already posted")
    state_file = _cache_path()
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps({"hashes": [], "dropbox_content_hashes": [s3.etag("Photos/posted.jpg")]}))
    config = make_app_config()
    assert config.managed is not None
    workflow = WorkflowOrchestrator(
        config, ManagedStorage(config.managed), stub_ai_service(), [BaseDummyPublisher(enabled=False)]
    )

    only_posted = await workflow.execute(dry_publish=True)

    assert only_posted.success is False
    assert "No new images" in (only_posted.error or "")
    assert s3.calls["get_object"] == 0, "a recorded image was downloaded"

    s3.add("Photos/new.jpg", b"not posted yet")
    assert (await workflow.execute(dry_publish=True)).image_name == "new.jpg"


def test_pub056_user_facing_text_is_provider_neutral(capsys: pytest.CaptureFixture[str]) -> None:
    """AC7: the library's 404 detail and the preview's URL label and closing line name no provider."""
    config = make_app_config(features={"library_enabled": False})
    with pytest.raises(HTTPException) as info:
        _check_library_available(SimpleNamespace(config=config))  # type: ignore[arg-type]
    print_image_details("a.jpg", "/Photos", "0" * 64, "https://storage.invalid/a.jpg", is_new=True)
    print_preview_footer()
    printed = capsys.readouterr().out

    assert info.value.status_code == 404
    assert "not available" in info.value.detail
    assert "https://storage.invalid/a.jpg" in printed
    assert "No images moved or archived" in printed
    named = [line for line in [info.value.detail, *printed.splitlines()] if "dropbox" in line.lower()]
    assert named == []
