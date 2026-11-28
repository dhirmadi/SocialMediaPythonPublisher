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
    """AC6 (a): upgrade head lands on 005 and pv2_instagram_session is gone."""
    _alembic(db_path, "upgrade", "head")

    assert _version(db_path) == "005"
    assert not _table_exists(db_path, TABLE)


def test_pub089_downgrade_004_recreates_instagram_session_table(db_path: Path) -> None:
    """AC6 (b): downgrading 005 -> 004 recreates the table exactly as 003 defines it."""
    _alembic(db_path, "upgrade", "head")
    assert _version(db_path) == "005", "head must be 005 so the downgrade exercises migration 005"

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

    _alembic(db_path, "upgrade", "head")

    assert _version(db_path) == "005"
    assert not _table_exists(db_path, TABLE)
