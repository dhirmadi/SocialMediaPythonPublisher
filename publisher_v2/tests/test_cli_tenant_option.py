"""The CLI's ``--tenant`` option and its check of a database shared with other tenants.

- With a database and ``--tenant X``, the run's caption history and publish records are keyed by
  ``X``.
- With a database and no ``--tenant``, when any ``pv2_*`` table with a tenant column holds a row
  for a tenant other than ``default``, the CLI exits with code 2 and a message naming
  ``--tenant``, before any publish, AI call or write.
- With a database holding only ``default`` rows, the run is unchanged (tenant ``default``).

The run's wiring is replaced the same way ``test_app_cli.py`` does it (config loader, storage,
AI clients, publishers, the workflow's ``execute``). The database is a real file SQLite database
(aiosqlite) handed to the CLI through ``init_db``, as ``tools/test_catalog_history.py`` does.
"""

from __future__ import annotations

import inspect
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from publisher_v2.app import main
from publisher_v2.core.workflow import WorkflowOrchestrator
from publisher_v2.db.models import Base, CaptionDraft, CaptionHistory, ImageCatalog, PublishRecord

NAMED_TENANT = "tenant-a"
TABLES = (CaptionHistory, CaptionDraft, ImageCatalog, PublishRecord)


class _Cli:
    """Runs ``main()`` over a file SQLite database with the run's external wiring replaced."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.db_file = tmp_path / "cli.sqlite"
        engine = create_engine(f"sqlite:///{self.db_file}")
        Base.metadata.create_all(engine)
        engine.dispose()
        db_file = self.db_file

        def _init_db(settings: Any, **kwargs: Any) -> async_sessionmaker[AsyncSession]:
            return async_sessionmaker(
                # NullPool: each session closes its connection; a pooled one would be left open (PUB-126).
                bind=create_async_engine(f"sqlite+aiosqlite:///{db_file}", poolclass=NullPool),
                expire_on_commit=False,
                class_=AsyncSession,
            )

        monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{self.db_file}")
        monkeypatch.setattr("publisher_v2.db.init_db", _init_db)

        self.config = SimpleNamespace(
            openai=SimpleNamespace(vision_model="gpt-4o", caption_model="gpt-4o"),
            features=SimpleNamespace(analyze_caption_enabled=True, publish_enabled=True),
            content=SimpleNamespace(debug=False),
        )
        self.analyzer = MagicMock()
        self.generator = MagicMock()
        self.ai_service = MagicMock()
        self.ai_service.aclose = AsyncMock()
        self.publisher = MagicMock()
        self.publisher.platform_name = "telegram"
        self.publisher.is_enabled.return_value = True
        self.result = SimpleNamespace(
            success=True,
            image_name="img.jpg",
            archived=False,
            correlation_id="corr-1",
            publish_results={},
            outcome=None,
        )
        self.execute = AsyncMock(return_value=self.result)
        self.workflows: list[dict[str, Any]] = []

        def _workflow(*args: Any, **kwargs: Any) -> Any:
            bound = inspect.signature(WorkflowOrchestrator).bind(*args, **kwargs)
            self.workflows.append(dict(bound.arguments))
            return SimpleNamespace(execute=self.execute)

        monkeypatch.setattr("publisher_v2.app.load_application_config", lambda *_a: self.config)
        monkeypatch.setattr("publisher_v2.app.create_storage", lambda _cfg, **_kw: MagicMock())
        monkeypatch.setattr("publisher_v2.app.VisionAnalyzerOpenAI", lambda _cfg: self.analyzer)
        monkeypatch.setattr("publisher_v2.app.CaptionGeneratorOpenAI", lambda _cfg: self.generator)
        monkeypatch.setattr("publisher_v2.app.AIService", lambda _a, _g, **_kw: self.ai_service)
        monkeypatch.setattr("publisher_v2.app.build_publishers", lambda _cfg: [self.publisher])
        monkeypatch.setattr("publisher_v2.app.WorkflowOrchestrator", _workflow)
        self._monkeypatch = monkeypatch

    def seed(self, *rows: Any) -> None:
        engine = create_engine(f"sqlite:///{self.db_file}")
        try:
            with Session(engine) as session:
                session.add_all(rows)
                session.commit()
        finally:
            engine.dispose()

    def counts(self) -> dict[str, int]:
        engine = create_engine(f"sqlite:///{self.db_file}")
        try:
            with Session(engine) as session:
                return {
                    model.__tablename__: int(session.execute(select(func.count()).select_from(model)).scalar_one())
                    for model in TABLES
                }
        finally:
            engine.dispose()

    def run(self, *argv: str) -> int | str | None:
        self._monkeypatch.setattr(sys, "argv", ["app.py", *argv])
        with pytest.raises(SystemExit) as excinfo:
            main()
        return excinfo.value.code

    def workflow_tenant(self) -> str:
        assert len(self.workflows) == 1, f"expected one workflow, got {len(self.workflows)}"
        arguments = self.workflows[0]
        return str(arguments.get("tenant", "default"))


@pytest.fixture
def cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Cli:
    return _Cli(monkeypatch, tmp_path)


def _default_rows() -> list[Any]:
    return [
        CaptionHistory(tenant="default", platform="telegram", caption_text="default caption"),
        PublishRecord(tenant="default", content_hash="hash-default", platform="telegram", status="published"),
    ]


def test_named_tenant_used_for_history_and_records(cli: _Cli) -> None:
    """``--tenant X`` keys the run's caption history and publish records by X, even on a shared database."""
    cli.seed(
        *_default_rows(),
        CaptionHistory(tenant=NAMED_TENANT, platform="telegram", caption_text="tenant caption"),
    )

    code = cli.run("--tenant", NAMED_TENANT)

    assert code == 0
    assert cli.workflow_tenant() == NAMED_TENANT
    arguments = cli.workflows[0]
    assert arguments.get("caption_store") is not None, "caption history store must be wired with a database"
    assert arguments.get("publish_store") is not None, "publish record store must be wired with a database"
    cli.execute.assert_awaited_once()


def test_shared_database_without_tenant_refused(
    cli: _Cli, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """No ``--tenant`` and another tenant's row in the database: exit 2 naming ``--tenant``, nothing done."""
    caplog.set_level(logging.DEBUG)
    cli.seed(
        *_default_rows(),
        PublishRecord(tenant=NAMED_TENANT, content_hash="hash-a", platform="telegram", status="published"),
    )
    before = cli.counts()

    code = cli.run()

    assert code == 2
    captured = capsys.readouterr()
    output = captured.out + captured.err + caplog.text
    assert "--tenant" in output, f"refusal must name --tenant; got: {output[-2000:]!r}"
    assert "unrecognized arguments" not in output
    cli.execute.assert_not_awaited()
    assert cli.analyzer.method_calls == []
    assert cli.generator.method_calls == []
    assert not any(name.startswith("publish") for name, _a, _k in cli.publisher.method_calls)
    assert cli.counts() == before


def test_default_only_database_unchanged(cli: _Cli) -> None:
    """A database holding only ``default`` rows runs as before, under tenant ``default``."""
    cli.seed(*_default_rows())

    code = cli.run()

    assert code == 0
    assert cli.workflow_tenant() == "default"
    assert cli.workflows[0].get("caption_store") is not None, "the database must be in use for this run"
    cli.execute.assert_awaited_once()


@pytest.mark.parametrize("blank", ["", "  "], ids=["empty", "spaces"])
def test_empty_tenant_counts_as_missing(
    cli: _Cli,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    blank: str,
) -> None:
    """A blank ``--tenant`` is refused on a shared database exactly as a missing one is."""
    caplog.set_level(logging.DEBUG)
    storage_built: list[Any] = []
    monkeypatch.setattr("publisher_v2.app.create_storage", lambda _cfg, **_kw: storage_built.append(_cfg))
    cli.seed(
        *_default_rows(),
        PublishRecord(tenant=NAMED_TENANT, content_hash="hash-a", platform="telegram", status="published"),
    )
    before = cli.counts()

    code = cli.run("--tenant", blank)

    assert code == 2
    captured = capsys.readouterr()
    output = captured.out + captured.err + caplog.text
    assert "--tenant" in output, f"refusal must name --tenant; got: {output[-2000:]!r}"
    assert storage_built == []
    assert cli.workflows == []
    cli.execute.assert_not_awaited()
    assert cli.analyzer.method_calls == []
    assert cli.generator.method_calls == []
    assert cli.counts() == before


def test_database_check_failure_exits_cleanly(
    cli: _Cli,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A database the tenant check cannot query ends the run with exit 2 and one classed error log."""
    unreachable = tmp_path / "no-such-dir" / "cli.sqlite"

    def _unreachable_db(settings: Any, **kwargs: Any) -> async_sessionmaker[AsyncSession]:
        return async_sessionmaker(
            bind=create_async_engine(f"sqlite+aiosqlite:///{unreachable}"), expire_on_commit=False, class_=AsyncSession
        )

    monkeypatch.setattr("publisher_v2.db.init_db", _unreachable_db)
    storage_built: list[Any] = []
    monkeypatch.setattr("publisher_v2.app.create_storage", lambda _cfg, **_kw: storage_built.append(_cfg))

    code = cli.run()

    assert code == 2
    captured = capsys.readouterr()
    assert "Traceback" not in captured.err
    assert "Traceback" not in captured.out
    # main_async() calls setup_logging(), which replaces the root handlers (pytest's caplog handler
    # included), so the log line is read from the stderr handler setup_logging installs.
    # Lines that are not JSON are the CLI's own ``print`` to stderr.
    entries = [json.loads(line) for line in captured.err.splitlines() if line.startswith("{")]
    events = [entry for entry in entries if entry.get("level") == "ERROR"]
    assert any(
        event.get("message") == "cli_tenant_check_failed" and "OperationalError" in str(event.get("error"))
        for event in events
    ), f"no error log naming the class: {captured.err[-2000:]!r}"
    assert "unable to open database file" not in captured.err, "stderr carries the error message"
    assert storage_built == []
    assert cli.workflows == []
    cli.execute.assert_not_awaited()
    assert cli.analyzer.method_calls == []
    assert cli.generator.method_calls == []
