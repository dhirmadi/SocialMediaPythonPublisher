"""Folder resolution shared by the library router and the image catalog (PUB-131).

One rule: a folder is a storage key prefix with no leading or trailing slash. A configured
name that is a short segment (``archive``, from INI-era configs) goes under the image root; a
full key prefix (the orchestrator's form) stays as it is. Lives outside ``web/`` so the CLI
tools can import it without loading the web layer.
"""

from __future__ import annotations

from publisher_v2.config.schema import StoragePathConfig

LOGICAL_FOLDERS = ("root", "keep", "archive", "remove")


def under_root(root: str, configured: str) -> str:
    """A configured folder as a key prefix: a short segment goes under ``root``, a full prefix stays."""
    root = root.strip("/")
    cfg = configured.strip("/")
    if not cfg:
        return root
    if not root or cfg == root or cfg.startswith(root + "/"):
        return cfg
    return f"{root}/{cfg}"


def resolve_folder(paths: StoragePathConfig, logical: str) -> str:
    """Resolve ``root``, ``keep``, ``archive`` or ``remove`` to a slash-free key prefix.

    Raises:
        ValueError: ``logical`` is not one of the four names.
    """
    root = paths.image_folder.strip("/")
    if logical == "root":
        return root
    if logical == "archive":
        return under_root(root, paths.archive_folder)
    if logical == "keep":
        return under_root(root, paths.folder_keep or "keep")
    if logical == "remove":
        return under_root(root, paths.folder_remove or "reject")
    raise ValueError(f"Invalid folder: {logical}")


def catalog_folders(paths: StoragePathConfig) -> dict[str, str]:
    """The folders the catalog covers: root, keep and archive. Never the remove folder (AC2)."""
    return {name: resolve_folder(paths, name) for name in ("root", "keep", "archive")}
