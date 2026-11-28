"""PUB-089: the descoped Instagram publisher and instagrapi are gone; Pillow is on 13.

These are static checks over the dependency manifests and the source tree (AC1-AC3).
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_PKG = REPO_ROOT / "publisher_v2" / "src" / "publisher_v2"

# The log redaction kept as defence in depth (out of scope for PUB-089).
_ALLOWED_INSTAGRAM_MATCHES = {"utils/logging.py", "services/publishers/_sanitize.py"}
_INSTAGRAM_RE = re.compile(r"instagram|instagrapi", re.IGNORECASE)


def _version_tuple(version: str) -> tuple[int, ...]:
    parts: list[int] = []
    for piece in version.split("."):
        digits = re.match(r"\d+", piece)
        if digits is None:
            break
        parts.append(int(digits.group(0)))
    return tuple(parts)


def test_pub089_instagrapi_absent_from_pyproject_and_lock() -> None:
    """AC1: neither pyproject.toml nor uv.lock mentions instagrapi."""
    pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    lock = (REPO_ROOT / "uv.lock").read_text(encoding="utf-8")
    assert "instagrapi" not in pyproject.lower(), "pyproject.toml still references instagrapi"
    assert "instagrapi" not in lock.lower(), "uv.lock still references instagrapi"


def test_pub089_pillow_locked_at_or_above_13() -> None:
    """AC2: uv.lock pins pillow >= 13.0.0 and pyproject.toml requires pillow>=13.0.0."""
    lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text(encoding="utf-8"))
    pillow_versions = [pkg["version"] for pkg in lock.get("package", []) if pkg.get("name") == "pillow"]
    assert pillow_versions, "pillow is not in uv.lock"
    for version in pillow_versions:
        assert _version_tuple(version) >= (13, 0, 0), f"uv.lock pins pillow {version}, need >= 13.0.0"

    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    deps = [re.sub(r"\s+", "", dep).lower() for dep in pyproject["project"]["dependencies"]]
    pillow_deps = [dep for dep in deps if re.match(r"pillow\b", dep)]
    assert pillow_deps, "pyproject.toml does not declare pillow"
    assert any(dep.startswith("pillow>=13.0.0") for dep in pillow_deps), (
        f"pyproject.toml must require pillow>=13.0.0, found {pillow_deps}"
    )


def test_pub089_source_tree_has_no_instagram_outside_redaction() -> None:
    """AC3: Instagram survives under publisher_v2/src only in the kept redaction modules."""
    assert not (SRC_PKG / "services" / "publishers" / "instagram.py").exists()
    assert not (SRC_PKG / "services" / "instagram_session.py").exists()

    matching: set[str] = set()
    instagrapi_importers: set[str] = set()
    for path in SRC_PKG.rglob("*"):
        if not path.is_file() or "__pycache__" in path.relative_to(SRC_PKG).parts:
            continue
        text = path.read_bytes().decode("utf-8", errors="replace")
        rel = path.relative_to(SRC_PKG).as_posix()
        if _INSTAGRAM_RE.search(text):
            matching.add(rel)
        if re.search(r"^\s*(?:import|from)\s+instagrapi\b", text, re.MULTILINE):
            instagrapi_importers.add(rel)

    assert instagrapi_importers == set(), f"files still import instagrapi: {sorted(instagrapi_importers)}"
    unexpected = matching - _ALLOWED_INSTAGRAM_MATCHES
    assert matching <= _ALLOWED_INSTAGRAM_MATCHES, f"instagram still referenced in: {sorted(unexpected)}"
