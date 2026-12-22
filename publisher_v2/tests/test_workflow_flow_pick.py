"""PUB-133: the workflow records publish history on the catalog and picks in ranked order.

Seams chosen for the developer (follow these names):

- The RNG: ``WorkflowOrchestrator._flow_rng`` (and ``WebImageService._flow_rng``), a
  ``random.Random`` or None. Tests set it after construction; None means "use a fresh
  ``random.Random()``". No constructor parameter.
- The kill switch: ``RuntimeSettings.flow_pick_disabled`` passed as ``settings=``.
- The store: the existing ``image_catalog_store`` constructor argument / ``_image_catalog_store``.
  The workflow calls ``await store.mark_published(tenant, selected_hash, now)`` and
  ``await store.flow_snapshot(tenant)``.
- ``flow_pick`` log line: ``log_json`` INFO message ``"flow_pick"`` on any ``publisher_v2`` logger,
  with fields ``mode`` ("flow" or "random_fallback"), ``reason`` (the fallback reason; absent in flow
  mode) and ``candidates`` (the listing size). A catalog read error adds the exception class name only.
- ``flow_pick_history_write_failed``: WARNING ``log_json`` message when ``mark_published`` raises.
- ``WorkflowResult.pick_reason``: a one-line string set only in preview, starting ``"flow:"`` for a
  ranked pick and ``"random:"`` (then the fallback reason) otherwise.
- ``utils.preview.print_pick_reason(reason: str)`` prints that line to stdout.

Storage is the real ``ManagedStorage`` over ``CatalogS3`` (real MD5 ETags), the catalog an in-memory
SQLite with ``seed_row``. The legacy listing path uses ``BaseDummyStorage``. Publishers and the AI
service are the shared dummies.
"""

from __future__ import annotations

import json
import logging
import random
from datetime import UTC, datetime
from typing import Any

import pytest
from caption_pipeline_fakes import BaseDummyPublisher, BaseDummyStorage, make_app_config, stub_ai_service
from catalog_fakes import (
    OPENAI_KEY,
    R2_ACCESS_KEY,
    R2_ENDPOINT_HOST,
    R2_SECRET_KEY,
    TENANT,
    CatalogS3,
    catalog_rows,
    image,
    managed_config,
    managed_storage,
    memory_db,
    seed_row,
    sha256,
)
from sqlalchemy.exc import OperationalError

from publisher_v2.config.runtime_settings import RuntimeSettings
from publisher_v2.core.workflow import WorkflowOrchestrator
from publisher_v2.db.image_catalog_store import ImageCatalogStore

FOLDER = "Photos"
BODIES = {
    "a.jpg": image("red"),
    "b.jpg": image("green"),
    "c.jpg": image("blue"),
    "d.jpg": image("yellow"),
}


# --- harness ---------------------------------------------------------------------------------


class _Store(ImageCatalogStore):
    """The real store plus spies: records ``mark_published`` calls and ``flow_snapshot`` reads, can fail."""

    def __init__(self, factory: Any, s3: CatalogS3 | None = None, *, fail_mark: bool = False) -> None:
        super().__init__(factory)
        self.marks: list[tuple[str, str, datetime, int]] = []
        self.snapshots = 0
        self._s3 = s3
        self._fail_mark = fail_mark

    async def mark_published(self, tenant: str, sha256: str, at: datetime) -> int:
        self.marks.append((tenant, sha256, at, len(self._s3.calls) if self._s3 else 0))
        if self._fail_mark:
            raise _db_error()
        return await super().mark_published(tenant, sha256, at)

    async def flow_snapshot(self, tenant: str) -> Any:
        self.snapshots += 1
        return await super().flow_snapshot(tenant)


class _ReadFailsStore(ImageCatalogStore):
    async def flow_snapshot(self, tenant: str) -> Any:
        raise _db_error()


def _db_error() -> OperationalError:
    return OperationalError("SELECT secret-statement", {"p": "secret-param"}, Exception("password=hunter2"))


def _cfg(*, archive: bool = True, debug: bool = False) -> Any:
    return make_app_config(
        managed=managed_config(),
        storage_paths={
            "image_folder": "/Photos",
            "archive_folder": "archive",
            "folder_keep": "keep",
            "folder_remove": "reject",
        },
        content={"archive": archive, "debug": debug},
    )


def _s3(names: tuple[str, ...] = ("a.jpg", "b.jpg", "c.jpg", "d.jpg")) -> CatalogS3:
    s3 = CatalogS3()
    for name in names:
        s3.add(f"{FOLDER}/{name}", BODIES[name])
    return s3


def _orchestrator(
    s3: CatalogS3,
    store: Any,
    *,
    cfg: Any = None,
    settings: RuntimeSettings | None = None,
    publisher: Any = None,
    seed: int = 1,
) -> WorkflowOrchestrator:
    orchestrator = WorkflowOrchestrator(
        cfg or _cfg(),
        managed_storage(s3),  # type: ignore[arg-type]
        stub_ai_service(),
        [publisher or BaseDummyPublisher()],
        tenant=TENANT,
        image_catalog_store=store,
        settings=settings or RuntimeSettings(),
    )
    orchestrator._flow_rng = random.Random(seed)  # type: ignore[attr-defined]
    return orchestrator


async def _seed_cold_start(factory: Any) -> None:
    """a: bedroom, b: studio, c: other, d: no row. With no history the ranked order is a, b, c, d."""
    await seed_row(factory, folder=FOLDER, filename="a.jpg", body=BODIES["a.jpg"], location="bedroom")
    await seed_row(factory, folder=FOLDER, filename="b.jpg", body=BODIES["b.jpg"], location="studio")
    await seed_row(factory, folder=FOLDER, filename="c.jpg", body=BODIES["c.jpg"], location="other")


def _flow_lines(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = []
    for record in caplog.records:
        try:
            data = json.loads(record.getMessage())
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("message") == "flow_pick":
            lines.append(data)
    return lines


def _downloads(s3: CatalogS3) -> list[str]:
    return [key for op, key in s3.calls if op == "get_object" and not key.endswith(".txt")]


@pytest.fixture(autouse=True)
def _info_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)


# --- AC3 / AC4: recording history -------------------------------------------------------------


async def test_successful_publish_marks_catalog_history_before_archive() -> None:
    """AC3: ``mark_published(tenant, sha256, now)`` runs after a publish and before the archive step."""
    s3 = _s3(("a.jpg",))
    async with memory_db() as factory:
        await seed_row(factory, folder=FOLDER, filename="a.jpg", body=BODIES["a.jpg"])
        store = _Store(factory, s3)
        before = datetime.now(UTC)

        result = await _orchestrator(s3, store).execute()

        assert result.success is True and result.archived is True
        ((tenant, sha, at, calls_before),) = store.marks
        assert (tenant, sha) == (TENANT, sha256(BODIES["a.jpg"]))
        assert before <= at <= datetime.now(UTC)
        assert not [c for c in s3.calls[:calls_before] if c[0] in ("copy_object", "delete_object")], "marked first"
        assert s3.count("copy_object") == 2, "and then archived (image + sidecar)"
        (row,) = await catalog_rows(factory)
        assert row.last_published_at is not None
        assert result.pick_reason is None, "pick_reason is set only in preview"


async def test_select_filename_publish_marks_catalog_history() -> None:
    """AC3: a publish through ``select_filename`` (every web publish) is recorded the same way."""
    s3 = _s3(("a.jpg", "b.jpg"))
    async with memory_db() as factory:
        await seed_row(factory, folder=FOLDER, filename="a.jpg", body=BODIES["a.jpg"])
        await seed_row(factory, folder=FOLDER, filename="b.jpg", body=BODIES["b.jpg"])
        store = _Store(factory, s3)

        result = await _orchestrator(s3, store).execute(select_filename="b.jpg")

        assert result.success is True
        assert [(t, s) for t, s, _at, _n in store.marks] == [(TENANT, sha256(BODIES["b.jpg"]))]


@pytest.mark.parametrize("case", ["all_failed", "preview", "debug", "dry_publish"])
async def test_failed_preview_debug_and_dry_publish_do_not_mark_history(
    case: str, caplog: pytest.LogCaptureFixture
) -> None:
    """AC3/AC23: no ``mark_published`` when every platform failed, or in preview, debug and dry-publish."""
    s3 = _s3(("a.jpg",))
    async with memory_db() as factory:
        await seed_row(factory, folder=FOLDER, filename="a.jpg", body=BODIES["a.jpg"])
        store = _Store(factory, s3)
        publisher = BaseDummyPublisher(success=case != "all_failed", error="scripted failure")
        orchestrator = _orchestrator(s3, store, cfg=_cfg(debug=case == "debug"), publisher=publisher)

        await orchestrator.execute(preview_mode=case == "preview", dry_publish=case in ("preview", "dry_publish"))

        assert store.marks == []
        assert [line["mode"] for line in _flow_lines(caplog)] == ["flow"], "the pick itself is still ranked"
        (row,) = await catalog_rows(factory)
        assert row.last_published_at is None


async def test_history_write_failure_does_not_fail_publish(caplog: pytest.LogCaptureFixture) -> None:
    """AC4: a failing ``mark_published`` leaves the result unchanged and logs ``flow_pick_history_write_failed``."""
    s3 = _s3(("a.jpg",))
    async with memory_db() as factory:
        await seed_row(factory, folder=FOLDER, filename="a.jpg", body=BODIES["a.jpg"])
        store = _Store(factory, s3, fail_mark=True)

        result = await _orchestrator(s3, store).execute()

        assert result.success is True and result.archived is True
        assert len(store.marks) == 1
        warnings = [r for r in caplog.records if "flow_pick_history_write_failed" in r.getMessage()]
        assert warnings and all(r.levelname == "WARNING" for r in warnings)
        text = "\n".join(r.getMessage() for r in warnings)
        assert "OperationalError" in text
        for secret in ("hunter2", "secret-statement", "secret-param"):
            assert secret not in text


# --- AC18: fallback ---------------------------------------------------------------------------

FALLBACK_REASONS = [
    "disabled",
    "no_database",
    "storage_not_managed",
    "catalog_read_error",
    "catalog_empty",
    "no_catalogued_candidates",
]


@pytest.mark.parametrize("reason", FALLBACK_REASONS)
async def test_fallback_reasons_use_random_order_and_log_reason(reason: str, caplog: pytest.LogCaptureFixture) -> None:
    """AC18: each reason publishes from a random order and logs one ``flow_pick`` line with mode and reason."""
    s3 = _s3()
    async with memory_db() as factory:
        settings = RuntimeSettings()
        store: Any = _Store(factory, s3)
        orchestrator: WorkflowOrchestrator
        if reason == "storage_not_managed":
            legacy = BaseDummyStorage(images=sorted(BODIES), content=BODIES["a.jpg"])
            orchestrator = WorkflowOrchestrator(
                make_app_config(content={"archive": False}),
                legacy,  # type: ignore[arg-type]
                stub_ai_service(),
                [BaseDummyPublisher()],
                tenant=TENANT,
                image_catalog_store=store,
                settings=settings,
            )
            orchestrator._flow_rng = random.Random(1)  # type: ignore[attr-defined]
            await _seed_cold_start(factory)
        else:
            if reason == "disabled":
                settings = RuntimeSettings(flow_pick_disabled=True)
                await _seed_cold_start(factory)
            elif reason == "no_database":
                store = None
                await _seed_cold_start(factory)
            elif reason == "catalog_read_error":
                store = _ReadFailsStore(factory)
                await _seed_cold_start(factory)
            elif reason == "catalog_empty":
                pass
            else:  # no_catalogued_candidates: rows exist, none matches a listed image
                for name in BODIES:
                    await seed_row(factory, folder=FOLDER, filename=name, body=BODIES[name], etag="stale-etag")
            orchestrator = _orchestrator(s3, store, settings=settings)

        result = await orchestrator.execute()

        assert result.success is True, result.error
        lines = _flow_lines(caplog)
        assert len(lines) == 1, lines
        assert lines[0]["mode"] == "random_fallback"
        assert lines[0]["reason"] == reason
        assert lines[0]["candidates"] == len(BODIES)
        if reason == "catalog_read_error":
            text = json.dumps(lines[0]) + "\n".join(r.getMessage() for r in caplog.records)
            assert "OperationalError" in text
            for secret in ("hunter2", "secret-statement", "secret-param"):
                assert secret not in text


# --- AC19: ranked order -----------------------------------------------------------------------


async def test_automatic_pick_tries_candidates_in_ranked_order(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """AC19: the download loop walks the ranking; the posted-hash check is unchanged and skips to the next."""
    s3 = _s3()
    monkeypatch.setattr("publisher_v2.core.workflow.load_posted_hashes", lambda: {sha256(BODIES["a.jpg"])})
    async with memory_db() as factory:
        await _seed_cold_start(factory)  # ranked order: a (bedroom), b (studio), c (other), d (uncatalogued)
        store = _Store(factory, s3)

        result = await _orchestrator(s3, store).execute()

        assert result.success is True
        assert result.image_name == "b.jpg", "a is ranked first but already posted"
        assert _downloads(s3) == [f"{FOLDER}/a.jpg", f"{FOLDER}/b.jpg"], "downloads follow the ranked order"
        assert store.snapshots == 1
        assert [line["mode"] for line in _flow_lines(caplog)] == ["flow"]


async def test_select_filename_bypasses_ranker(caplog: pytest.LogCaptureFixture) -> None:
    """AC19: ``select_filename`` publishes the named image without reading the snapshot or logging a pick."""
    s3 = _s3()
    async with memory_db() as factory:
        await _seed_cold_start(factory)
        store = _Store(factory, s3)

        result = await _orchestrator(s3, store).execute(select_filename="c.jpg")

        assert result.success is True and result.image_name == "c.jpg"
        assert store.snapshots == 0
        assert _flow_lines(caplog) == []


# --- AC23: preview ----------------------------------------------------------------------------


async def test_preview_returns_pick_reason_and_writes_nothing() -> None:
    """AC23: preview carries the pick reason and writes nothing to the database or storage; no history mark."""
    s3 = _s3()
    async with memory_db() as factory:
        await _seed_cold_start(factory)
        store = _Store(factory, s3)
        before = [(r.filename, r.last_published_at, r.updated_at) for r in await catalog_rows(factory)]

        result = await _orchestrator(s3, store).execute(preview_mode=True, dry_publish=True)

        assert result.success is True, result.error
        assert isinstance(result.pick_reason, str) and result.pick_reason.startswith("flow:")
        assert "bedroom" in result.pick_reason
        assert result.image_name == "a.jpg"
        assert store.marks == []
        assert s3.writes() == []
        assert [(r.filename, r.last_published_at, r.updated_at) for r in await catalog_rows(factory)] == before


def test_print_pick_reason_formats_summary(capsys: pytest.CaptureFixture[str]) -> None:
    """AC23: ``print_pick_reason`` writes the one-line summary to stdout."""
    from publisher_v2.utils.preview import print_pick_reason

    line = "flow: window, run 3/4 (continue), intensity 2→3, tier 1"
    print_pick_reason(line)

    out = capsys.readouterr().out
    assert line in out
    assert out.count("flow:") == 1

    print_pick_reason("random: catalog_empty")
    assert "random: catalog_empty" in capsys.readouterr().out


# --- AC24: log content ------------------------------------------------------------------------


async def test_flow_pick_log_has_no_filename_url_or_secret(caplog: pytest.LogCaptureFixture) -> None:
    """AC24: a ``flow_pick`` line (ranked or fallback) names no file, URL or secret."""
    async with memory_db() as factory:
        s3 = _s3()
        await _seed_cold_start(factory)
        await _orchestrator(s3, _Store(factory, s3)).execute()
        s3_fallback = _s3()
        await _orchestrator(s3_fallback, None).execute()

    lines = _flow_lines(caplog)
    assert [line["mode"] for line in lines] == ["flow", "random_fallback"]
    forbidden = [
        *BODIES,
        FOLDER + "/",
        "http",
        R2_ENDPOINT_HOST,
        R2_ACCESS_KEY,
        R2_SECRET_KEY,
        OPENAI_KEY,
        "X-Amz",
    ]
    for line in lines:
        text = json.dumps(line)
        for item in forbidden:
            assert item not in text, f"{item!r} in {text}"


# --- scope 3: wiring --------------------------------------------------------------------------


async def test_app_and_web_wire_catalog_store_into_orchestrator(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Scope 3: the orchestrator a web service builds keeps the service's store and ranks with it."""
    import json as _json
    from unittest.mock import patch

    from publisher_v2.web.service import WebImageService

    s3 = _s3()
    env = {
        "STORAGE_PATHS": '{"root": "/Photos", "archive": "archive"}',
        "PUBLISHERS": _json.dumps([{"type": "telegram", "channel_id": "@chan"}]),
        "TELEGRAM_BOT_TOKEN": "tg",
        "DROPBOX_APP_KEY": "test_key",
        "DROPBOX_APP_SECRET": "test_secret",  # pragma: allowlist secret
        "DROPBOX_REFRESH_TOKEN": "test_refresh",
        "OPENAI_API_KEY": "sk-test",  # pragma: allowlist secret
        "OPENAI_SETTINGS": json.dumps({"vision_max_dimension": 0, "vision_fallback_enabled": False}),
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("ORCHESTRATOR_BASE_URL", raising=False)
    async with memory_db() as factory:
        monkeypatch.setattr("publisher_v2.web.service.get_session_factory", lambda: factory)
        with patch("publisher_v2.services.storage.dropbox.Dropbox"):
            service = WebImageService()
        service.storage = managed_storage(s3)
        assert service.orchestrator is not None
        service.orchestrator.storage = service.storage
        service.orchestrator.ai_service = stub_ai_service()
        assert service.image_catalog_store is not None
        assert service.orchestrator._image_catalog_store is service.image_catalog_store
        await seed_row(factory, tenant="default", folder=FOLDER, filename="a.jpg", body=BODIES["a.jpg"])
        service.orchestrator._flow_rng = random.Random(1)  # type: ignore[attr-defined]

        await service.orchestrator.execute(preview_mode=True, dry_publish=True)

        lines = _flow_lines(caplog)
        assert [line["mode"] for line in lines] == ["flow"], "the wired store reached the ranker"
