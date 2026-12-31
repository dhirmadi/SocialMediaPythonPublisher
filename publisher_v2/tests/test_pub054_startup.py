"""PUB-054 AC1: orchestrated mode does not start without a database.

The refusal is tested through the two entry points, the web lifespan and the CLI's ``main_async``.
The configuration loader, the settings and the workflow are the real ones; storage, OpenAI and the
publishers are fakes, and each notes whether the run got that far.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import test_pub109_publish_outcomes as pub109
from caption_pipeline_fakes import FakeOpenAI
from web.conftest import FakeS3

from publisher_v2.app import main_async
from publisher_v2.core.exceptions import ConfigurationError
from publisher_v2.db.publish_store import PublishStore

ORCHESTRATOR = "https://orchestrator.invalid"
#: Never connected to: ``init_db`` is replaced wherever a run gets to the database.
DATABASE = "sqlite+aiosqlite:///unused.db"

store = pub109.store

NO_DATABASE = pytest.mark.parametrize("database", [None, "", "  "], ids=["unset", "empty", "spaces"])


def set_env(monkeypatch: pytest.MonkeyPatch, **values: str | None) -> None:
    """Set each variable, or remove it for None.

    ``setenv`` first, so that a value an environment file adds later is undone after the test too.
    """
    for name, value in values.items():
        monkeypatch.setenv(name, value or "")
        if value is None:
            monkeypatch.delenv(name)


class Cli:
    """Runs ``main_async`` for tenant ``t1`` with the external services replaced."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, openai: FakeOpenAI) -> None:
        self._monkeypatch = monkeypatch
        self.openai = openai
        self.storage = pub109._Library()
        self.telegram = pub109._Platform("telegram")
        self.built: list[str] = []
        set_env(
            monkeypatch,
            DATABASE_URL=None,
            ORCHESTRATOR_BASE_URL=None,
            CONFIG_SOURCE=None,
            CONTENT_SETTINGS=json.dumps({"archive": False}),
            FEATURE_ANALYZE_CAPTION="false",
        )
        monkeypatch.setattr("publisher_v2.app.create_storage", self._note("storage", lambda: self.storage))
        monkeypatch.setattr("publisher_v2.app.build_publishers", self._note("publishers", lambda: [self.telegram]))

    def _note(self, what: str, build: Callable[[], Any]) -> Callable[..., Any]:
        def _build(*_args: Any, **_kwargs: Any) -> Any:
            self.built.append(what)
            return build()

        return _build

    def answer_with(self, store: PublishStore) -> None:
        """The database behind the variable; the CLI only opens it when the variable is set."""
        self._monkeypatch.setattr("publisher_v2.db.init_db", lambda *_args, **_kwargs: store._session_factory)

    def use_database(self, store: PublishStore) -> None:
        set_env(self._monkeypatch, DATABASE_URL=DATABASE)
        self.answer_with(store)

    async def run(self, *argv: str) -> int:
        self._monkeypatch.setattr("sys.argv", ["app.py", "--tenant", pub109.TENANT, *argv])
        return await main_async()


@pytest.fixture
def cli(monkeypatch: pytest.MonkeyPatch, env_first_config: None, fake_openai: Callable[..., FakeOpenAI]) -> Cli:
    return Cli(monkeypatch, fake_openai(["telegram"]))


@pytest.fixture
def s3_clients(monkeypatch: pytest.MonkeyPatch) -> list[FakeS3]:
    """Every storage client the web app builds."""
    clients: list[FakeS3] = []

    def _client(*_args: Any, **_kwargs: Any) -> FakeS3:
        clients.append(FakeS3())
        return clients[-1]

    monkeypatch.setattr("publisher_v2.services.managed_storage.boto3.client", _client)
    return clients


@NO_DATABASE
async def test_pub054_web_refuses_to_start_without_a_database(
    monkeypatch: pytest.MonkeyPatch,
    env_first_config: None,
    fake_openai: Callable[..., FakeOpenAI],
    s3_clients: list[FakeS3],
    database: str | None,
) -> None:
    """AC1: the start fails, names the variable, and leaves no settings behind."""
    from publisher_v2.web.app import app

    openai = fake_openai(["telegram"])
    set_env(monkeypatch, DATABASE_URL=database, ORCHESTRATOR_BASE_URL=ORCHESTRATOR, CONFIG_SOURCE="orchestrator")
    monkeypatch.setattr(app.state, "runtime_settings", None, raising=False)

    with pytest.raises(ConfigurationError, match="DATABASE_URL") as refusal:
        async with app.router.lifespan_context(app):
            pass

    assert ORCHESTRATOR not in str(refusal.value)
    assert app.state.runtime_settings is None
    assert (s3_clients, openai.client_kwargs) == ([], [])


@pytest.mark.parametrize("flag", [None, "--preview", "--dry-publish"], ids=["publish", "preview", "dry-run"])
@NO_DATABASE
async def test_pub054_cli_refuses_to_start_without_a_database(
    monkeypatch: pytest.MonkeyPatch, cli: Cli, database: str | None, flag: str | None
) -> None:
    """AC1: every kind of run is refused before storage, AI or a publisher exists."""
    set_env(monkeypatch, DATABASE_URL=database, ORCHESTRATOR_BASE_URL=ORCHESTRATOR)

    with pytest.raises(ConfigurationError, match="DATABASE_URL") as refusal:
        await cli.run(*([flag] if flag else []))

    assert ORCHESTRATOR not in str(refusal.value)
    assert (cli.built, cli.openai.client_kwargs) == ([], [])
    assert (cli.storage.downloads, cli.telegram.sent) == ([], [])


async def test_pub054_cli_accepts_a_database_from_the_env_file(
    monkeypatch: pytest.MonkeyPatch, cli: Cli, store: pub109._SpyStore, tmp_path: Path
) -> None:
    """AC1: the check comes after the environment file is read, and the run uses that database."""
    set_env(monkeypatch, ORCHESTRATOR_BASE_URL=ORCHESTRATOR)
    cli.answer_with(store)
    env_file = tmp_path / "settings.txt"
    env_file.write_text(f"DATABASE_URL={DATABASE}\n", encoding="utf-8")

    assert await cli.run("--env", str(env_file)) == 0

    assert cli.telegram.sent == ["a.jpg"]
    assert await pub109._statuses(store) == {"telegram": "published"}


@pytest.mark.parametrize(
    ("entry", "mode"),
    [
        ("web", "no-orchestrator"),
        ("web", "forced-by-config-source"),
        ("cli", "no-orchestrator"),
        ("cli", "forced-by-config-source"),
        ("cli", "address-only-in-env-file"),
    ],
)
async def test_pub054_standalone_starts_without_a_database(
    monkeypatch: pytest.MonkeyPatch, cli: Cli, s3_clients: list[FakeS3], tmp_path: Path, entry: str, mode: str
) -> None:
    """AC1: standalone starts as before; an address that is only in the environment file changes no mode."""
    argv: list[str] = []
    if mode == "forced-by-config-source":
        set_env(monkeypatch, ORCHESTRATOR_BASE_URL=ORCHESTRATOR, CONFIG_SOURCE="env")
    elif mode == "address-only-in-env-file":
        env_file = tmp_path / "settings.txt"
        env_file.write_text(f"ORCHESTRATOR_BASE_URL={ORCHESTRATOR}\n", encoding="utf-8")
        argv = ["--env", str(env_file)]

    if entry == "cli":
        assert await cli.run(*argv) == 0
        assert cli.telegram.sent == ["a.jpg"]
        return

    from publisher_v2.web.app import app

    async with app.router.lifespan_context(app):
        assert app.state.runtime_settings.is_standalone is True
