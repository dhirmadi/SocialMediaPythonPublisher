"""Migration-chain tests against a real SQLite file (PUB-089 AC6).

Alembic runs only in a subprocess: ``alembic.ini``'s ``script_location`` is relative to the cwd,
and ``env.py``'s ``fileConfig()`` disables existing loggers, which would break later ``caplog``
tests in the same process.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI = REPO_ROOT / "publisher_v2" / "alembic.ini"
SRC_DIR = REPO_ROOT / "publisher_v2" / "src"

TABLE = "pv2_instagram_session"
VERSION_TABLE = "pv2_alembic_version"


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "db.sqlite"


def _alembic(db_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite+aiosqlite:///{db_path}"
    env.pop("PGSSLMODE", None)
    env.pop("PGSSLROOTCERT", None)
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(SRC_DIR) if not existing else os.pathsep.join([str(SRC_DIR), existing])
    proc = subprocess.run(  # noqa: S603 - fixed argv, sys.executable
        [sys.executable, "-m", "alembic", "-c", str(ALEMBIC_INI), *args],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert proc.returncode == 0, f"alembic {' '.join(args)} failed:\n{proc.stdout}\n{proc.stderr}"
    return proc


def _version(db_path: Path) -> str | None:
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(f"SELECT version_num FROM {VERSION_TABLE}").fetchone()  # noqa: S608 - constant
    return row[0] if row else None


def _table_exists(db_path: Path, table: str) -> bool:
    with sqlite3.connect(db_path) as conn:
        row = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()
    return row is not None


def test_pub089_upgrade_head_drops_instagram_session_table(db_path: Path) -> None:
    """AC6 (a): upgrading to 005 lands on 005 and pv2_instagram_session is gone.

    PUB-100 moved head to 006, so this pins 005 explicitly.
    """
    _alembic(db_path, "upgrade", "005")

    assert _version(db_path) == "005"
    assert not _table_exists(db_path, TABLE)


def test_pub089_downgrade_004_recreates_instagram_session_table(db_path: Path) -> None:
    """AC6 (b): downgrading 005 -> 004 recreates the table exactly as 003 defines it."""
    _alembic(db_path, "upgrade", "005")
    assert _version(db_path) == "005", "must sit at 005 so the downgrade exercises migration 005"

    _alembic(db_path, "downgrade", "004")

    assert _version(db_path) == "004"
    assert _table_exists(db_path, TABLE)
    with sqlite3.connect(db_path) as conn:
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({TABLE})")}
        unique_index_columns: list[list[str]] = []
        for index_row in conn.execute(f"PRAGMA index_list({TABLE})"):
            index_name, is_unique = index_row[1], index_row[2]
            if not is_unique:
                continue
            cols = [info[2] for info in conn.execute(f"PRAGMA index_info('{index_name}')")]
            unique_index_columns.append(cols)

    assert columns == {"id", "tenant", "session_blob", "blocked_until", "updated_at"}
    assert ["tenant"] in unique_index_columns, f"no unique index on tenant: {unique_index_columns}"


def test_pub089_upgrade_tolerates_already_missing_table(db_path: Path) -> None:
    """AC6 (c): at 004 with the table dropped by hand, upgrade head still succeeds (IF EXISTS guard)."""
    _alembic(db_path, "upgrade", "004")
    assert _table_exists(db_path, TABLE)
    with sqlite3.connect(db_path) as conn:
        conn.execute(f"DROP TABLE {TABLE}")
        conn.commit()

    _alembic(db_path, "upgrade", "005")

    assert _version(db_path) == "005"
    assert not _table_exists(db_path, TABLE)


DRAFT_TABLE = "pv2_caption_draft"


def test_migration_006_creates_caption_draft_table(db_path: Path) -> None:
    """PUB-100 AC1: 006 creates pv2_caption_draft with its lookup index; downgrade 005 drops it.

    PUB-131 moved head to 007, so this pins 006 explicitly.
    """
    _alembic(db_path, "upgrade", "006")

    assert _version(db_path) == "006"
    assert _table_exists(db_path, DRAFT_TABLE)
    with sqlite3.connect(db_path) as conn:
        info = {row[1]: row for row in conn.execute(f"PRAGMA table_info({DRAFT_TABLE})")}
        indexes: list[list[tuple[str, int]]] = []
        for index_row in conn.execute(f"PRAGMA index_list({DRAFT_TABLE})"):
            index_name = index_row[1]
            cols = [
                (xinfo[2], xinfo[3])
                for xinfo in conn.execute(f"PRAGMA index_xinfo('{index_name}')")
                if xinfo[5]  # key columns only
            ]
            indexes.append(cols)

    assert set(info) == {
        "id",
        "tenant",
        "image_filename",
        "image_sha256",
        "platform",
        "draft_text",
        "model_version",
        "angle",
        "source",
        "created_at",
        "outcome",
        "published_text",
        "outcome_at",
    }
    assert info["id"][5] == 1, "id must be the primary key"
    nullable = {name for name, row in info.items() if row[3] == 0 and row[5] == 0}
    assert nullable == {"image_sha256", "model_version", "angle", "outcome", "published_text", "outcome_at"}
    expected_index = [("tenant", 0), ("image_filename", 0), ("platform", 0), ("created_at", 1)]
    assert expected_index in indexes, f"no (tenant, image_filename, platform, created_at desc) index: {indexes}"

    _alembic(db_path, "downgrade", "005")

    assert _version(db_path) == "005"
    assert not _table_exists(db_path, DRAFT_TABLE)


CATALOG_TABLE = "pv2_image_catalog"


def test_migration_007_creates_and_drops_image_catalog_table(db_path: Path) -> None:
    """PUB-131 AC16: 007 creates pv2_image_catalog (unique path key, SHA-256 index); downgrade 006 drops it."""
    _alembic(db_path, "upgrade", "007")

    assert _version(db_path) == "007"
    assert _table_exists(db_path, CATALOG_TABLE)
    assert _table_exists(db_path, DRAFT_TABLE), "007 leaves the earlier tables alone"
    with sqlite3.connect(db_path) as conn:
        info = {row[1]: row for row in conn.execute(f"PRAGMA table_info({CATALOG_TABLE})")}
        unique_indexes: list[list[str]] = []
        all_indexes: list[list[str]] = []
        for index_row in conn.execute(f"PRAGMA index_list({CATALOG_TABLE})"):
            index_name, is_unique = index_row[1], index_row[2]
            cols = [xinfo[2] for xinfo in conn.execute(f"PRAGMA index_info('{index_name}')")]
            all_indexes.append(cols)
            if is_unique:
                unique_indexes.append(cols)

    expected_columns = {
        "id",
        "tenant",
        "folder",
        "filename",
        "sha256",
        "size",
        "etag",
        "analysis",
        "location",
        "restraint",
        "tie_type",
        "rope_material",
        "pose_family",
        "framing",
        "colour_mode",
        "light_key",
        "intensity",
        "face_visible",
        "width",
        "height",
        "orientation",
        "dhash",
        "captured_at",
        "model_version",
        "prompt_version",
        "schema_version",
        "status",
        "error_category",
        "attempts",
        "sidecar_written",
        "created_at",
        "updated_at",
    }
    assert expected_columns <= set(info), f"missing columns: {sorted(expected_columns - set(info))}"
    assert info["id"][5] == 1, "id must be the primary key"
    not_null = {name for name, row in info.items() if row[3] == 1}
    assert {"tenant", "folder", "filename", "status", "attempts", "sidecar_written"} <= not_null
    assert ["tenant", "folder", "filename"] in unique_indexes, f"no unique (tenant, folder, filename): {unique_indexes}"
    assert any("sha256" in cols for cols in all_indexes), f"sha256 is not indexed: {all_indexes}"

    _alembic(db_path, "downgrade", "006")

    assert _version(db_path) == "006"
    assert not _table_exists(db_path, CATALOG_TABLE)
    assert _table_exists(db_path, DRAFT_TABLE)


def test_migration_008_adds_and_drops_last_published_at(db_path: Path) -> None:
    """PUB-133 AC1: 008 adds a nullable ``last_published_at`` to the catalog; its downgrade removes it."""
    import re

    def _columns() -> dict[str, tuple[object, ...]]:
        with sqlite3.connect(db_path) as conn:
            return {row[1]: row for row in conn.execute(f"PRAGMA table_info({CATALOG_TABLE})")}

    _alembic(db_path, "upgrade", "007")
    assert _version(db_path) == "007"
    assert "last_published_at" not in _columns()

    _alembic(db_path, "upgrade", "008")

    assert _version(db_path) == "008"
    columns = _columns()
    assert "last_published_at" in columns
    assert columns["last_published_at"][3] == 0, "nullable"
    assert (
        "datetime" in str(columns["last_published_at"][2]).lower()
        or "timestamp" in str(columns["last_published_at"][2]).lower()
    )
    assert {"tenant", "folder", "filename", "sha256", "etag", "analysis"} <= set(columns), "008 keeps the table"

    history = _alembic(db_path, "history").stdout
    assert re.search(r"006\s*->\s*007", history) and re.search(r"007\s*->\s*008", history), history

    _alembic(db_path, "downgrade", "007")

    assert _version(db_path) == "007"
    assert "last_published_at" not in _columns()
    assert _table_exists(db_path, CATALOG_TABLE), "the downgrade drops only the column"
