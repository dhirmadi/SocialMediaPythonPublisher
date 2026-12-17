"""PUB-131 phase 2 (N4): one folder-resolution rule shared by the library router and the catalog."""

from __future__ import annotations

import pytest

from publisher_v2.config.library_folders import catalog_folders, resolve_folder, under_root
from publisher_v2.config.schema import StoragePathConfig


def _paths(**kw: str | None) -> StoragePathConfig:
    base: dict[str, str | None] = {"image_folder": "Photos/Shoot"}
    base.update(kw)
    return StoragePathConfig(**base)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("root", "configured", "expected"),
    [
        ("Photos/Shoot", "archive", "Photos/Shoot/archive"),  # short segment goes under the root
        ("Photos/Shoot", "Photos/Shoot/archive", "Photos/Shoot/archive"),  # full prefix stays
        ("Photos/Shoot", "/Photos/Shoot/archive/", "Photos/Shoot/archive"),  # slashes stripped
        ("Photos/Shoot", "Photos/Shoot", "Photos/Shoot"),  # equals the root
        ("Photos/Shoot", "", "Photos/Shoot"),  # empty: the root
        ("", "archive", "archive"),  # empty root: the segment alone, never "/archive"
        ("Photos", "Photos2/x", "Photos/Photos2/x"),  # a prefix match needs the slash
    ],
)
def test_under_root_rule(root: str, configured: str, expected: str) -> None:
    assert under_root(root, configured) == expected


def test_resolve_folder_strips_slashes_for_every_logical_name() -> None:
    paths = _paths(image_folder="/Photos/Shoot/", archive_folder="archive", folder_keep="keep", folder_remove="reject")
    assert resolve_folder(paths, "root") == "Photos/Shoot"
    assert resolve_folder(paths, "keep") == "Photos/Shoot/keep"
    assert resolve_folder(paths, "archive") == "Photos/Shoot/archive"
    assert resolve_folder(paths, "remove") == "Photos/Shoot/reject"


def test_resolve_folder_defaults_when_keep_or_remove_unset() -> None:
    paths = _paths(folder_keep=None, folder_remove=None)
    assert resolve_folder(paths, "keep") == "Photos/Shoot/keep"
    assert resolve_folder(paths, "remove") == "Photos/Shoot/reject"


def test_resolve_folder_rejects_unknown_logical_name() -> None:
    with pytest.raises(ValueError, match="Invalid folder"):
        resolve_folder(_paths(), "elsewhere")


def test_catalog_folders_are_root_keep_archive_and_never_remove() -> None:
    folders = catalog_folders(_paths())
    assert folders == {
        "root": "Photos/Shoot",
        "keep": "Photos/Shoot/keep",
        "archive": "Photos/Shoot/archive",
    }
