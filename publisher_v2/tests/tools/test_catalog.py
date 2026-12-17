"""PUB-131 phase 1: ``publisher_v2.tools.catalog`` (``plan``, ``--mode sync``, ``--dry-run``).

Most tests drive the async core ``run_catalog(...)`` directly with the real ``ManagedStorage``
(boto3 faked by ``CatalogS3``), a real ``VisionAnalyzerOpenAI`` (``AsyncOpenAI`` faked by
``FakeOpenAI``) and an in-memory SQLite catalog. The ``main(argv)`` tests patch only the named
seams: ``get_config_source``, ``resolve_openai_config`` (wrapped, not replaced) and ``init_db``.
The per-tenant lock ``tenant_lock`` is patched only to report "held" (AC20).

Interface the tests target (see the PUB-131 test report):

- ``run_catalog(*, command, storage, config, tenant, session_factory, analyzer, dry_run=False,
  limit=None, folder=None) -> CatalogRun`` with ``exit_code``, ``selected`` (``(folder, filename)``
  pairs planned for analysis) and ``summary`` (the dict printed as one JSON line on stdout).
- Row ``folder`` values are storage key prefixes without leading or trailing slashes
  (``"Photos"``, ``"Photos/keep"``).
"""

from __future__ import annotations

import asyncio
import base64
import logging
import re
import sqlite3
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import openai
import pytest
from caption_pipeline_fakes import VISION_NEUTRAL, FakeOpenAI, install_fake_openai
from catalog_fakes import (
    FALLBACK_DETAIL,
    LABELS,
    MODEL,
    OPENAI_KEY,
    PRIMARY_DETAIL,
    R2_ACCESS_KEY,
    R2_ENDPOINT,
    R2_ENDPOINT_HOST,
    R2_SECRET_KEY,
    SD_CAPTION,
    TENANT,
    CatalogS3,
    by_colour,
    catalog_app_config,
    catalog_openai_config,
    catalog_rows,
    colour_of_bytes,
    colour_of_request,
    current_versions,
    detail_of_request,
    image,
    managed_storage,
    memory_db,
    openai_error,
    png,
    rows_by_name,
    seed_row,
    sha256,
    summary_from,
    vision_reply,
)
from sqlalchemy import create_engine, event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from publisher_v2.config.schema import ApplicationConfig
from publisher_v2.config.source import RuntimeConfig
from publisher_v2.services.sidecar_parser import parse_sidecar_text

HOST = "tenant-a.example.test"


# --- harness -----------------------------------------------------------------------------


@pytest.fixture
async def db() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    async with memory_db() as factory:
        yield factory


async def _run(
    command: str,
    s3: CatalogS3,
    factory: async_sessionmaker[AsyncSession] | None,
    *,
    cfg: ApplicationConfig | None = None,
    tenant: str = TENANT,
    dry_run: bool = False,
    limit: int | None = None,
    folder: str | None = None,
) -> Any:
    """``run_catalog`` with the real storage and a real analyzer (build it after installing the OpenAI fake)."""
    from publisher_v2.services.ai import VisionAnalyzerOpenAI
    from publisher_v2.tools.catalog import run_catalog

    cfg = cfg or catalog_app_config()
    return await run_catalog(
        command=command,
        storage=managed_storage(s3),
        config=cfg,
        tenant=tenant,
        session_factory=factory,
        analyzer=VisionAnalyzerOpenAI(cfg.openai),
        dry_run=dry_run,
        limit=limit,
        folder=folder,
    )


def _selected(run: Any) -> set[tuple[str, str]]:
    return {(folder.strip("/"), name) for folder, name in run.selected}


def _selected_names(run: Any) -> set[str]:
    return {name for _folder, name in run.selected}


def _fake(monkeypatch: pytest.MonkeyPatch, *script: Any) -> FakeOpenAI:
    return install_fake_openai(monkeypatch, FakeOpenAI(script=list(script) if script else [vision_reply()]))


def _spy_analyze_detailed(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool]]:
    """Record ``(image colour, fallback)`` per ``analyze_detailed`` call; the real method still runs."""
    from publisher_v2.services.ai import VisionAnalyzerOpenAI

    calls: list[tuple[str, bool]] = []
    real = VisionAnalyzerOpenAI.analyze_detailed

    async def spy(self: Any, source: Any, *, fallback: bool = False) -> Any:
        calls.append((colour_of_bytes(source) if isinstance(source, bytes) else "url", fallback))
        return await real(self, source, fallback=fallback)

    monkeypatch.setattr(VisionAnalyzerOpenAI, "analyze_detailed", spy)
    return calls


def _calls_by_colour(fake: FakeOpenAI) -> dict[str, list[str]]:
    """Vision request details per image colour, in call order."""
    out: dict[str, list[str]] = {}
    for call in fake.calls:
        out.setdefault(colour_of_request(call), []).append(detail_of_request(call))
    return out


# --- AC1 ---------------------------------------------------------------------------------


async def test_sync_run_catalogs_new_image_with_labels_features_and_versions(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC1: a new image gets an ``ok`` row with the analysis, all labels, features and the three versions."""
    from publisher_v2.utils.images import image_features

    body = image("red", (64, 48))
    s3 = CatalogS3()
    s3.add("Photos/a.jpg", body)
    fake = _fake(monkeypatch, vision_reply(dict(LABELS, tie_type="takate kote")))

    run = await _run("sync", s3, db)

    assert run.exit_code == 0
    assert len(fake.calls) == 1
    assert detail_of_request(fake.calls[0]) == PRIMARY_DETAIL
    rows = await catalog_rows(db)
    assert len(rows) == 1
    row = rows[0]
    assert (row.tenant, row.folder, row.filename) == (TENANT, "Photos", "a.jpg")
    assert row.status == "ok"
    assert row.error_category is None
    assert row.attempts == 0
    # The full analysis.
    assert row.analysis["description"] == VISION_NEUTRAL["description"]
    assert row.analysis["mood"] == VISION_NEUTRAL["mood"]
    assert row.analysis["alt_text"] == VISION_NEUTRAL["alt_text"]
    assert row.analysis["sd_caption"] == SD_CAPTION
    # Every label, normalised (takate kote is a chest harness).
    assert {k: getattr(row, k) for k in LABELS} == dict(LABELS, tie_type="chest_harness")
    # The deterministic features of the original bytes.
    features = image_features(body)
    assert (row.width, row.height, row.orientation) == (64, 48, "landscape")
    assert row.dhash == f"{features.dhash:016x}"
    assert row.captured_at is None
    # Identity and storage fingerprint.
    assert row.sha256 == sha256(body)
    assert row.size == len(body)
    assert row.etag == s3.etag("Photos/a.jpg")
    # Versions.
    assert {k: getattr(row, k) for k in current_versions()} == current_versions()
    assert row.created_at is not None and row.updated_at is not None
    # It had no sidecar, so one was written.
    assert row.sidecar_written is True
    assert "Photos/a.txt" in s3.objects


async def test_sync_run_writes_missing_sidecar_in_the_image_folder(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC1: a missing sidecar is written beside its image, in that image's own folder, in today's format."""
    bodies = {
        "Photos/r.jpg": image("red"),
        "Photos/keep/g.jpg": image("green"),
        "Photos/archive/b.jpg": image("blue"),
    }
    s3 = CatalogS3()
    for key, body in bodies.items():
        s3.add(key, body)
    _fake(monkeypatch, by_colour({c: vision_reply() for c in ("red", "green", "blue")}))

    run = await _run("sync", s3, db)

    assert run.exit_code == 0
    for image_key, body in bodies.items():
        folder, name = image_key.rsplit("/", 1)
        sidecar_key = f"{folder}/{name.rsplit('.', 1)[0]}.txt"
        assert sidecar_key in s3.puts, f"no sidecar written at {sidecar_key}"
        text = s3.objects[sidecar_key].decode("utf-8")
        sd_caption, meta = parse_sidecar_text(text)
        assert sd_caption == SD_CAPTION
        assert meta is not None
        assert meta.get("image_file") == name
        assert meta.get("sha256") == sha256(body)
        # Labels never go into the sidecar.
        for field in ("tie_type", "rope_material", "pose_family", "light_key", "face_visible"):
            assert field not in text
    # Never beside the root image for a keep/archive image.
    assert "Photos/g.txt" not in s3.objects
    assert "Photos/b.txt" not in s3.objects
    rows = rows_by_name(await catalog_rows(db))
    assert {name: row.folder for name, row in rows.items()} == {
        "r.jpg": "Photos",
        "g.jpg": "Photos/keep",
        "b.jpg": "Photos/archive",
    }
    assert all(row.sidecar_written for row in rows.values())


# --- AC2 ---------------------------------------------------------------------------------


async def test_plan_includes_root_keep_archive_and_excludes_remove_folder(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC2: plan covers root, keep and archive under the tenant's own folder names, never the remove folder."""
    s3 = CatalogS3()
    s3.add("Photos/r.jpg", image("red"))
    s3.add("Photos/favourites/k.jpg", image("green"))
    s3.add("Photos/done/a.png", png("blue"))
    s3.add("Photos/trash/x.jpg", image("yellow"))  # the remove folder
    s3.add("Photos/keep/not-configured.jpg", image("cyan"))  # not this tenant's keep folder
    s3.add("Photos/r.txt", b"a sidecar, not an image")
    s3.add("Photos/_thumbs/w256h256/abc.jpg", image("white"))
    fake = _fake(monkeypatch)
    cfg = catalog_app_config(archive_folder="done", folder_keep="favourites", folder_remove="trash")

    run = await _run("plan", s3, db, cfg=cfg)

    assert run.exit_code == 0
    assert _selected(run) == {("Photos", "r.jpg"), ("Photos/favourites", "k.jpg"), ("Photos/done", "a.png")}
    assert not [k for op, k in s3.calls if op == "get_object" and "/trash/" in k]
    assert fake.calls == []


async def test_folder_and_limit_options_restrict_selection(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC2: ``--folder`` restricts the folders and ``--limit N`` the number of images; argv parses both."""
    from publisher_v2.tools.catalog import parse_args

    s3 = CatalogS3()
    for key, colour in {
        "Photos/r1.jpg": "red",
        "Photos/r2.jpg": "green",
        "Photos/r3.jpg": "blue",
        "Photos/keep/k1.jpg": "yellow",
        "Photos/keep/k2.jpg": "magenta",
        "Photos/archive/a1.jpg": "cyan",
    }.items():
        s3.add(key, image(colour))
    _fake(monkeypatch)

    keep = await _run("plan", s3, db, folder="keep")
    assert _selected(keep) == {("Photos/keep", "k1.jpg"), ("Photos/keep", "k2.jpg")}

    archive = await _run("plan", s3, db, folder="archive")
    assert _selected(archive) == {("Photos/archive", "a1.jpg")}

    limited = await _run("plan", s3, db, limit=2)
    assert len(limited.selected) == 2

    root_one = await _run("plan", s3, db, folder="root", limit=1)
    assert len(root_one.selected) == 1
    assert next(iter(_selected(root_one)))[0] == "Photos"

    everything = await _run("plan", s3, db)
    assert len(everything.selected) == 6

    args = parse_args(["plan", "--host", HOST, "--folder", "keep", "--limit", "2"])
    assert (args.command, args.host, args.folder, args.limit, args.dry_run) == ("plan", HOST, "keep", 2, False)
    sync_args = parse_args(["--mode", "sync", "--host", HOST, "--folder", "archive", "--dry-run"])
    assert (sync_args.mode, sync_args.folder, sync_args.dry_run, sync_args.limit) == ("sync", "archive", True, None)
    for bad in (["plan", "--host", HOST, "--folder", "reject"], ["plan", "--host", HOST, "--folder", "remove"]):
        with pytest.raises(SystemExit):
            parse_args(bad)


# --- AC3 ---------------------------------------------------------------------------------


async def test_plan_skips_ok_rows_at_current_versions_with_matching_size_and_etag(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC3: an ``ok`` row at the current versions whose size and ETag still match is skipped."""
    done = image("red")
    s3 = CatalogS3()
    s3.add("Photos/done.jpg", done)
    s3.add("Photos/keep/done-too.jpg", image("yellow"))
    s3.add("Photos/new.jpg", image("blue"))
    await seed_row(db, folder="Photos", filename="done.jpg", body=done)
    await seed_row(db, folder="Photos/keep", filename="done-too.jpg", body=image("yellow"))
    fake = _fake(monkeypatch, by_colour({"blue": vision_reply()}))

    plan = await _run("plan", s3, db)
    assert _selected(plan) == {("Photos", "new.jpg")}

    sync = await _run("sync", s3, db)
    assert sync.exit_code == 0
    assert [colour_of_request(c) for c in fake.calls] == ["blue"]
    rows = rows_by_name(await catalog_rows(db))
    assert rows["done.jpg"].analysis == {"description": "an earlier analysis", "mood": "calm"}
    assert rows["new.jpg"].status == "ok"


async def test_plan_includes_changed_outdated_empty_or_retryable_rows(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC3: included when not ok with attempts < 3, the description is empty, a version differs, or the bytes changed."""
    cases: dict[str, tuple[str, dict[str, Any]]] = {
        "failed-once.jpg": ("red", {"status": "failed", "error_category": "decode", "attempts": 1, "analysis": None}),
        "empty-twice.jpg": (
            "green",
            {"status": "empty_reply", "error_category": "length", "attempts": 2, "analysis": None},
        ),
        "refused-once.jpg": (
            "grey",
            {"status": "refused", "error_category": "refusal", "attempts": 1, "analysis": None},
        ),
        "no-description.jpg": ("blue", {"analysis": {"description": "", "mood": "calm"}}),
        "old-prompt.jpg": ("yellow", {"prompt_version": "an-older-prompt"}),
        "old-schema.jpg": ("magenta", {"schema_version": "an-older-schema"}),
        "old-model.jpg": ("cyan", {"model_version": "gpt-4o"}),
        "new-etag.jpg": ("white", {"etag": "0" * 32}),
        "replaced.jpg": ("black", {"replaced": True}),
    }
    s3 = CatalogS3()
    for name, (colour, fields) in cases.items():
        body = image(colour)
        s3.add(f"Photos/{name}", body)
        if fields.pop("replaced", False):
            # The row describes the bytes the file held before it was overwritten.
            await seed_row(db, folder="Photos", filename=name, body=image("black", (40, 40)))
        else:
            await seed_row(db, folder="Photos", filename=name, body=body, **fields)
    control = image("orange")
    s3.add("Photos/current.jpg", control)
    await seed_row(db, folder="Photos", filename="current.jpg", body=control)
    _fake(monkeypatch)

    plan = await _run("plan", s3, db)

    assert _selected_names(plan) == set(cases)


async def test_plan_stops_retrying_after_three_attempts(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC3: a non-ok row is retried only while ``attempts`` is below 3."""
    cases = {
        "failed-3.jpg": ("red", "failed", "decode", 3),
        "refused-3.jpg": ("green", "refused", "refusal", 3),
        "empty-4.jpg": ("blue", "empty_reply", "empty_reply", 4),
        "failed-2.jpg": ("yellow", "failed", "storage", 2),
    }
    s3 = CatalogS3()
    for name, (colour, status, category, attempts) in cases.items():
        body = image(colour)
        s3.add(f"Photos/{name}", body)
        await seed_row(
            db,
            folder="Photos",
            filename=name,
            body=body,
            status=status,
            error_category=category,
            attempts=attempts,
            analysis=None,
        )
    fake = _fake(monkeypatch, by_colour({"yellow": vision_reply()}))

    plan = await _run("plan", s3, db)
    assert _selected_names(plan) == {"failed-2.jpg"}

    sync = await _run("sync", s3, db)
    assert sync.exit_code == 0
    assert [colour_of_request(c) for c in fake.calls] == ["yellow"]
    rows = rows_by_name(await catalog_rows(db))
    assert rows["failed-3.jpg"].status == "failed" and rows["failed-3.jpg"].attempts == 3
    assert rows["failed-2.jpg"].status == "ok"


# --- AC4 ---------------------------------------------------------------------------------


async def test_existing_or_shared_stem_sidecar_is_never_touched(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC4: an existing sidecar, including one shared by two images with the same stem, is never written."""
    s3 = CatalogS3()
    s3.add("Photos/a.jpg", image("red"))
    s3.add("Photos/a.txt", b"existing sidecar for a\n")
    s3.add("Photos/d.jpg", image("green"))
    s3.add("Photos/d.png", png("blue"))
    s3.add("Photos/d.txt", b"existing sidecar shared by d.jpg and d.png\n")
    s3.add("Photos/keep/k.jpg", image("magenta"))
    s3.add("Photos/keep/k.txt", b"existing keep sidecar\n")
    s3.add("Photos/n.jpg", image("yellow"))  # no sidecar: gets one
    _fake(monkeypatch, by_colour({c: vision_reply() for c in ("red", "green", "blue", "magenta", "yellow")}))

    run = await _run("sync", s3, db)

    assert run.exit_code == 0
    for key, text in {
        "Photos/a.txt": b"existing sidecar for a\n",
        "Photos/d.txt": b"existing sidecar shared by d.jpg and d.png\n",
        "Photos/keep/k.txt": b"existing keep sidecar\n",
    }.items():
        assert s3.objects[key] == text, key
        assert key not in s3.puts, f"{key} was overwritten"
    rows = rows_by_name(await catalog_rows(db))
    assert set(rows) == {"a.jpg", "d.jpg", "d.png", "k.jpg", "n.jpg"}
    for name in ("a.jpg", "d.jpg", "d.png", "k.jpg"):
        assert rows[name].status == "ok", name
        assert rows[name].sidecar_written is False, name
    assert rows["n.jpg"].sidecar_written is True
    assert "Photos/n.txt" in s3.puts


# --- AC5b --------------------------------------------------------------------------------


def _request_width(kwargs: dict[str, Any]) -> int:
    """The pixel width of the image a vision request embeds."""
    from io import BytesIO

    from caption_pipeline_fakes import image_part
    from PIL import Image

    part = image_part(kwargs)
    assert part is not None
    with Image.open(BytesIO(base64.b64decode(str(part["url"]).split(",", 1)[1]))) as img:
        return img.width


@pytest.mark.parametrize("analyzer_fallback", [False, True], ids=["analyzer-fallback-off", "analyzer-fallback-on"])
async def test_sync_empty_or_refused_result_retried_once_at_fallback_settings(
    analyzer_fallback: bool, db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC5b: an unusable reply gets exactly one more vision pass, at the fallback settings; never a third.

    PUB-132: the analyzer raises ``VisionReplyError`` for an unusable reply. With its own fallback
    off, the catalog makes one ``analyze_detailed(fallback=True)`` call. With it on, the analyzer's
    primary+fallback chain is the second pass and the catalog adds nothing.
    """
    s3 = CatalogS3()
    s3.add("Photos/truncated.jpg", image("red"))
    s3.add("Photos/refused.jpg", image("green"))
    s3.add("Photos/fine.jpg", image("blue"))
    s3.add("Photos/filtered.jpg", image("yellow"))
    fake = _fake(
        monkeypatch,
        by_colour(
            {
                "red": [vision_reply(content="", finish_reason="length"), vision_reply()],
                "green": [vision_reply(content=None, refusal="I can't help with that.")],
                "blue": [vision_reply()],
                "yellow": [vision_reply(content="", finish_reason="content_filter"), vision_reply(description="")],
            }
        ),
    )
    detailed = _spy_analyze_detailed(monkeypatch)
    # Primary at full size (64 px wide), fallback resized to 32 px, so the dimension is visible too.
    cfg = catalog_app_config(
        openai_cfg=catalog_openai_config(vision_fallback_enabled=analyzer_fallback, vision_fallback_max_dimension=32)
    )

    run = await _run("sync", s3, db, cfg=cfg)

    assert run.exit_code == 0
    per_image: dict[str, list[bool]] = {}
    for colour, fallback in detailed:
        per_image.setdefault(colour, []).append(fallback)
    if analyzer_fallback:
        assert per_image == {"red": [False], "green": [False], "blue": [False], "yellow": [False]}
    else:
        assert per_image == {"red": [False, True], "green": [False, True], "blue": [False], "yellow": [False, True]}
    assert _calls_by_colour(fake) == {
        "red": [PRIMARY_DETAIL, FALLBACK_DETAIL],
        "green": [PRIMARY_DETAIL, FALLBACK_DETAIL],
        "blue": [PRIMARY_DETAIL],
        "yellow": [PRIMARY_DETAIL, FALLBACK_DETAIL],
    }
    widths: dict[str, list[int]] = {}
    for call in fake.calls:
        widths.setdefault(colour_of_request(call), []).append(_request_width(call))
    assert widths == {"red": [64, 32], "green": [64, 32], "blue": [64], "yellow": [64, 32]}
    rows = rows_by_name(await catalog_rows(db))
    assert rows["truncated.jpg"].status == "ok"
    assert (rows["refused.jpg"].status, rows["refused.jpg"].error_category) == ("refused", "refusal")
    assert rows["refused.jpg"].attempts == 1
    assert rows["fine.jpg"].status == "ok"
    # Primary filtered, fallback with an empty description: the last pass's category is stored.
    assert (rows["filtered.jpg"].status, rows["filtered.jpg"].error_category) == ("empty_reply", "empty_description")


async def test_sync_ai_error_after_analyzer_fallback_is_not_retried(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC5b: an ``AIServiceError`` (after the analyzer's own fallback) triggers no further call."""
    s3 = CatalogS3()
    s3.add("Photos/broken.jpg", image("red"))
    s3.add("Photos/fine.jpg", image("blue"))
    error = openai_error(openai.BadRequestError, 400, "invalid_image_format", "The image could not be read.")
    fake = _fake(monkeypatch, by_colour({"red": error, "blue": vision_reply()}))
    detailed = _spy_analyze_detailed(monkeypatch)

    run = await _run("sync", s3, db)

    assert [c for c in detailed if c[0] == "red"] == [("red", False)], "one analyze_detailed call, never retried"
    # The analyzer's own fallback made the second (and last) OpenAI call for that image.
    assert _calls_by_colour(fake)["red"] == [PRIMARY_DETAIL, FALLBACK_DETAIL]
    rows = rows_by_name(await catalog_rows(db))
    assert rows["broken.jpg"].status == "failed"
    assert rows["broken.jpg"].attempts == 1
    assert rows["fine.jpg"].status == "ok", "one failed image does not stop the run"
    assert run.exit_code in (0, 1)


# --- AC9 ---------------------------------------------------------------------------------


def _forbidden(bodies: list[bytes]) -> list[str]:
    """Strings that must never appear in any output or log line."""
    found = [
        OPENAI_KEY,
        R2_ACCESS_KEY,
        R2_SECRET_KEY,
        R2_ENDPOINT_HOST,
        "X-Amz-Signature",
        "data:image",
        "/9j/",  # base64 of a JPEG header
        "\\xff\\xd8",  # repr of JPEG bytes
    ]
    found += [base64.b64encode(body)[8:40].decode("ascii") for body in bodies]
    return found


async def test_catalog_output_never_contains_secrets_urls_or_image_bytes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC9: no key, R2 endpoint, signed URL or image bytes in stdout, stderr or any log record."""
    caplog.set_level("DEBUG")
    bodies = [image("red"), image("green"), image("blue")]
    s3 = CatalogS3()
    s3.add("Photos/a.jpg", bodies[0])
    s3.add("Photos/keep/b.jpg", bodies[1])
    s3.add("Photos/c.jpg", bodies[2])
    leaky = openai_error(
        openai.AuthenticationError,
        401,
        "invalid_api_key",
        f"Incorrect API key provided: {OPENAI_KEY}. Image at {R2_ENDPOINT}/b/Photos/c.jpg?X-Amz-Signature=abc",
    )
    harness = _MainHarness(monkeypatch, tmp_path, s3)
    harness.fake_openai(by_colour({"red": vision_reply(), "green": vision_reply(), "blue": leaky}))

    assert await harness.main(["plan", "--host", HOST]) == 0
    await harness.main(["--mode", "sync", "--host", HOST])
    await harness.main(["--mode", "sync", "--host", HOST, "--dry-run"])

    captured = capsys.readouterr()
    everything = "\n".join([captured.out, captured.err, caplog.text, *(str(r.__dict__) for r in caplog.records)])
    assert summary_from(captured.out), "the runs printed their summaries"
    for secret in _forbidden(bodies):
        assert secret not in everything, f"output leaked {secret[:12]!r}..."
    assert harness.rows(), "the sync run wrote rows"


async def test_catalog_errors_show_only_class_status_and_code(
    db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC9: an error is reported as class, HTTP status and API error code; its message never appears."""
    caplog.set_level("DEBUG")
    marker = "SECRET-DETAIL-FROM-THE-API"
    s3 = CatalogS3()
    s3.add("Photos/a.jpg", image("red"))
    s3.add("Photos/locked.jpg", image("green"))
    s3.fail_get["Photos/locked.jpg"] = CatalogS3.error("AccessDenied", "GetObject", 403)
    s3.fail_get["Photos/locked.jpg"].response["Error"]["Message"] = f"{marker} {R2_ENDPOINT}/b/Photos/locked.jpg"
    error = openai_error(
        openai.BadRequestError, 400, "invalid_image_format", f"{marker}: bad image, key {OPENAI_KEY} at {R2_ENDPOINT}"
    )
    _fake(monkeypatch, by_colour({"red": error}))

    await _run("sync", s3, db)

    captured = capsys.readouterr()
    everything = "\n".join([captured.out, captured.err, caplog.text, *(str(r.__dict__) for r in caplog.records)])
    assert "BadRequestError" in everything
    assert "400" in everything
    assert "invalid_image_format" in everything
    assert marker not in everything
    assert OPENAI_KEY not in everything
    assert R2_ENDPOINT_HOST not in everything
    rows = rows_by_name(await catalog_rows(db))
    assert rows["a.jpg"].status == "failed"
    assert rows["locked.jpg"].status == "failed"
    for row in rows.values():
        assert marker not in str(row.error_category)


# --- AC11 --------------------------------------------------------------------------------


async def test_plan_and_dry_run_write_nothing_and_call_no_openai(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC11: plan and ``--dry-run`` write no row, nothing to R2, and call no OpenAI endpoint."""
    s3 = CatalogS3()
    s3.add("Photos/new.jpg", image("red"))
    s3.add("Photos/keep/also-new.jpg", image("green"))
    s3.add("Photos/archive/moved.jpg", image("blue"))
    await seed_row(db, folder="Photos", filename="moved.jpg", body=image("blue"))  # moved: reconcile would move it
    await seed_row(db, folder="Photos", filename="gone.jpg", body=image("yellow"))  # gone: reconcile would delete it
    before = [(r.folder, r.filename, r.status, r.updated_at) for r in await catalog_rows(db)]
    fake = _fake(monkeypatch)

    plan = await _run("plan", s3, db)
    dry = await _run("sync", s3, db, dry_run=True)

    assert plan.exit_code == 0 and dry.exit_code == 0
    assert {"new.jpg", "also-new.jpg"} <= _selected_names(plan)
    assert {"new.jpg", "also-new.jpg"} <= _selected_names(dry)
    assert fake.calls == []
    assert s3.writes() == []
    assert s3.puts == []
    assert [(r.folder, r.filename, r.status, r.updated_at) for r in await catalog_rows(db)] == before


# --- AC15 --------------------------------------------------------------------------------


async def test_run_summary_reports_status_duplicates_moves_tokens_cost_substitutions(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC15: the summary counts status and category, duplicates, moved and removed rows, tokens, cost, substitutions."""
    from publisher_v2.tools.catalog import PRICES_AS_OF, estimate_cost_usd

    s3 = CatalogS3()
    s3.add("Photos/a.jpg", image("red"))
    s3.add("Photos/keep/a-copy.jpg", image("red"))  # same bytes: a duplicate
    s3.add("Photos/c.jpg", image("green"))  # empty twice
    s3.add("Photos/archive/m.jpg", image("blue"))  # moved here from Photos/m.jpg
    await seed_row(db, folder="Photos", filename="m.jpg", body=image("blue"))
    await seed_row(db, folder="Photos", filename="gone.jpg", body=image("yellow"))  # bytes nowhere: removed
    fake = _fake(
        monkeypatch,
        by_colour(
            {
                "red": vision_reply(dict(LABELS, location="kitchen", intensity="high"), usage=(60, 40)),
                "green": vision_reply(content="", usage=(60, 40)),
            }
        ),
    )

    run = await _run("sync", s3, db)

    summary = summary_from(capsys.readouterr().out)
    assert summary == run.summary
    assert sorted(colour_of_request(c) for c in fake.calls) == ["green", "green", "red"]
    assert summary["status"].get("empty_reply") == 1
    assert summary["status"].get("ok", 0) >= 1
    assert summary["categories"].get("empty_reply") == 1
    assert summary["duplicates"] == 1
    assert summary["moved"] == 1
    assert summary["removed"] == 1
    assert summary["tokens"] == {"prompt": 180, "completion": 120, "total": 300}
    assert summary["estimated_cost_usd"] == pytest.approx(estimate_cost_usd(MODEL, 180, 120))
    assert estimate_cost_usd(MODEL, 1_000_000, 1_000_000) > 0
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", PRICES_AS_OF)
    assert {k: v for k, v in summary["substitutions"].items() if v} == {"location": 1, "intensity": 1}

    rows = rows_by_name(await catalog_rows(db))
    assert "gone.jpg" not in rows
    assert rows["m.jpg"].folder == "Photos/archive"
    assert rows["a-copy.jpg"].analysis == rows["a.jpg"].analysis
    assert rows["a.jpg"].location == "other" and rows["a.jpg"].intensity is None


# --- AC18 --------------------------------------------------------------------------------


async def test_reconcile_moves_row_to_new_path_found_by_sha_without_openai_call(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC18: a row whose path is gone follows its SHA-256 to the listed path; no OpenAI call."""
    blue, green = image("blue"), image("green")
    s3 = CatalogS3()
    s3.add("Photos/keep/m.jpg", blue)
    s3.add("Photos/keep/m.txt", b"moved sidecar\n")
    s3.add("Photos/archive/n-renamed.jpg", green)
    await seed_row(db, folder="Photos", filename="m.jpg", body=blue, analysis={"description": "moved one"})
    await seed_row(db, folder="Photos", filename="n.jpg", body=green, analysis={"description": "renamed one"})
    fake = _fake(monkeypatch)

    plan = await _run("plan", s3, db)
    assert plan.exit_code == 0
    assert _selected(plan) == set(), "a moved image needs no analysis"
    assert plan.summary["moved"] == 2
    assert {(r.folder, r.filename) for r in await catalog_rows(db)} == {("Photos", "m.jpg"), ("Photos", "n.jpg")}

    sync = await _run("sync", s3, db)

    assert sync.exit_code == 0
    assert fake.calls == []
    rows = await catalog_rows(db)
    assert {(r.folder, r.filename): r.analysis["description"] for r in rows} == {
        ("Photos/keep", "m.jpg"): "moved one",
        ("Photos/archive", "n-renamed.jpg"): "renamed one",
    }
    assert all(r.status == "ok" for r in rows)
    assert s3.objects["Photos/keep/m.txt"] == b"moved sidecar\n"


async def test_reconcile_deletes_row_whose_bytes_are_gone(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC18: a row whose path is gone and whose bytes are found nowhere is deleted (this tenant only)."""
    here = image("red")
    s3 = CatalogS3()
    s3.add("Photos/here.jpg", here)
    await seed_row(db, folder="Photos", filename="here.jpg", body=here)
    await seed_row(db, folder="Photos", filename="gone.jpg", body=image("yellow"))
    await seed_row(db, folder="Photos", filename="gone.jpg", body=image("yellow"), tenant="tenant-b")
    fake = _fake(monkeypatch)

    run = await _run("sync", s3, db)

    assert run.exit_code == 0
    assert fake.calls == []
    assert [(r.folder, r.filename) for r in await catalog_rows(db)] == [("Photos", "here.jpg")]
    assert [(r.folder, r.filename) for r in await catalog_rows(db, tenant="tenant-b")] == [("Photos", "gone.jpg")]
    assert run.summary["removed"] == 1


# --- AC19 --------------------------------------------------------------------------------

_FIVE = {
    "Photos/1.jpg": "red",
    "Photos/2.jpg": "green",
    "Photos/3.jpg": "blue",
    "Photos/4.jpg": "yellow",
    "Photos/5.jpg": "magenta",
}


def _five_images() -> CatalogS3:
    s3 = CatalogS3()
    for key, colour in _FIVE.items():
        s3.add(key, image(colour))
    return s3


class _Crash(BaseException):
    """Stands in for the process dying mid-run (not an ``Exception``: nothing may swallow it)."""


async def test_rerun_after_crash_plans_only_remaining_images(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC19: each finished image is committed before the next starts, so a rerun plans only the rest."""
    s3 = _five_images()
    calls = {"n": 0}

    def _reply(_kwargs: dict[str, Any]) -> Any:
        calls["n"] += 1
        if calls["n"] == 3:
            raise _Crash()
        return vision_reply()

    _fake(monkeypatch, _reply)

    with pytest.raises(_Crash):
        await _run("sync", s3, db)

    done = [r for r in await catalog_rows(db) if r.status == "ok"]
    assert len(done) == 2, "the two finished images were committed before the crash"
    done_names = {r.filename for r in done}

    plan = await _run("plan", s3, db)
    assert _selected_names(plan) == {key.rsplit("/", 1)[1] for key in _FIVE} - done_names

    fake = _fake(monkeypatch)
    rerun = await _run("sync", s3, db)
    assert rerun.exit_code == 0
    assert len(fake.calls) == 3
    assert {r.filename: r.status for r in await catalog_rows(db)} == {k.rsplit("/", 1)[1]: "ok" for k in _FIVE}


@pytest.mark.parametrize(
    ("error_cls", "status", "code", "calls_per_image"),
    [
        pytest.param(openai.AuthenticationError, 401, "invalid_api_key", 1, id="401-auth"),
        # _ai_retry treats RateLimitError as transient (3 attempts, unchanged); the waits are made instant below.
        pytest.param(openai.RateLimitError, 429, "insufficient_quota", 3, id="429-insufficient-quota"),
    ],
)
async def test_three_consecutive_fatal_openai_errors_stop_run_with_exit_1(
    error_cls: type[openai.APIStatusError],
    status: int,
    code: str,
    calls_per_image: int,
    db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """AC19: three fatal OpenAI errors in a row (401, or 429 ``insufficient_quota``) stop the run with exit 1.

    Fatal means: after ``analyze()``'s own retries and fallback, the underlying cause is an
    ``AuthenticationError``/``PermissionDeniedError``, or a 429 whose code is ``insufficient_quota``.
    """
    from publisher_v2.services.ai import VisionAnalyzerOpenAI

    async def _no_wait(_seconds: float) -> None:
        return None

    # Only the wait between _ai_retry's attempts is skipped; the retry policy itself is unchanged.
    monkeypatch.setattr(VisionAnalyzerOpenAI._analyze_core.retry, "sleep", _no_wait)  # type: ignore[attr-defined]

    cfg = catalog_app_config(openai_cfg=catalog_openai_config(vision_fallback_enabled=False))
    fatal = openai_error(error_cls, status, code, "The request was refused.")
    fake = _fake(monkeypatch, fatal)

    run = await _run("sync", _five_images(), db, cfg=cfg)

    assert run.exit_code == 1
    attempted = {colour_of_request(c) for c in fake.calls}
    assert len(attempted) == 3, "the run stops after the third image in a row fails fatally"
    assert len(fake.calls) == 3 * calls_per_image
    assert summary_from(capsys.readouterr().out)
    assert len(await catalog_rows(db)) <= 3

    if error_cls is not openai.AuthenticationError:
        return

    # Errors that are not consecutive do not stop the run.
    calls = {"n": 0}

    def _alternate(_kwargs: dict[str, Any]) -> Any:
        calls["n"] += 1
        return fatal if calls["n"] % 2 else vision_reply()

    async with memory_db() as other_db:
        fake2 = _fake(monkeypatch, _alternate)
        run2 = await _run("sync", _five_images(), other_db, cfg=cfg)
        assert run2.exit_code == 0
        assert len(fake2.calls) == 5
        statuses = sorted(r.status for r in await catalog_rows(other_db))
        assert statuses == ["failed", "failed", "failed", "ok", "ok"]


async def test_three_consecutive_db_write_failures_stop_run_with_exit_1(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC19: three database write failures in a row stop the run with exit code 1 (store calls raise)."""
    engine = db.kw["bind"]

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def _fail_catalog_writes(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        verb = statement.lstrip().split(" ", 1)[0].upper()
        if verb in ("INSERT", "UPDATE", "DELETE") and "pv2_image_catalog" in statement:
            raise sqlite3.OperationalError("disk I/O error")

    fake = _fake(monkeypatch)

    run = await _run("sync", _five_images(), db)

    assert run.exit_code == 1
    assert len(fake.calls) <= 3, "the run stops at the third failed write"
    assert summary_from(capsys.readouterr().out)


async def test_missing_database_stops_write_steps_but_not_plan(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC19: without a database, sync stops with an error before any work; plan and ``--dry-run`` still run."""
    s3 = _five_images()
    fake = _fake(monkeypatch)

    sync = await _run("sync", s3, None)
    assert sync.exit_code == 1
    captured = capsys.readouterr()
    assert "database" in (captured.out + captured.err).lower()
    assert fake.calls == []
    assert s3.writes() == []
    assert s3.count("get_object") == 0

    plan = await _run("plan", s3, None)
    assert plan.exit_code == 0
    assert _selected_names(plan) == {k.rsplit("/", 1)[1] for k in _FIVE}

    dry = await _run("sync", s3, None, dry_run=True)
    assert dry.exit_code == 0
    assert fake.calls == []
    assert s3.writes() == []


async def test_download_or_decode_failure_marks_image_failed_and_continues(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC19: a failed download (``storage``) or undecodable image (``decode``) is marked failed; the run goes on."""
    s3 = CatalogS3()
    s3.add("Photos/bad.jpg", b"this is not an image at all")
    s3.add("Photos/locked.jpg", image("red"))
    s3.fail_get["Photos/locked.jpg"] = CatalogS3.error("AccessDenied", "GetObject", 403)
    s3.add("Photos/good.jpg", image("green"))
    fake = _fake(monkeypatch, by_colour({"green": vision_reply()}))

    run = await _run("sync", s3, db)

    rows = rows_by_name(await catalog_rows(db))
    assert (rows["bad.jpg"].status, rows["bad.jpg"].error_category) == ("failed", "decode")
    assert (rows["locked.jpg"].status, rows["locked.jpg"].error_category) == ("failed", "storage")
    assert rows["good.jpg"].status == "ok"
    assert [colour_of_request(c) for c in fake.calls] == ["green"]
    summary = summary_from(capsys.readouterr().out)
    assert summary == run.summary
    assert summary["categories"].get("decode") == 1
    assert summary["categories"].get("storage") == 1


# --- AC20 --------------------------------------------------------------------------------


async def test_second_concurrent_run_for_tenant_stops_before_listing(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC20: when the tenant's catalog lock is held, the run stops with an error before listing anything."""
    from publisher_v2.tools import catalog

    asked: list[str] = []

    @asynccontextmanager
    async def _held(session_factory: Any, tenant: str) -> AsyncIterator[bool]:
        asked.append(tenant)
        yield False

    monkeypatch.setattr(catalog, "tenant_lock", _held)
    s3 = _five_images()
    fake = _fake(monkeypatch)

    run = await _run("sync", s3, db)

    assert run.exit_code == 1
    assert asked == [TENANT]
    captured = capsys.readouterr()
    assert "a catalog run is already active" in (captured.out + captured.err)
    assert s3.count("list_objects_v2") == 0
    assert s3.calls == []
    assert fake.calls == []
    assert await catalog_rows(db) == []


# --- D1 and the DB pool: through main(argv) -----------------------------------------------


class _StubSource:
    """``ConfigSource`` stub (the orchestrator is an external system)."""

    def __init__(self) -> None:
        self.hosts: list[str] = []
        self.credential_calls: list[tuple[str, str, str | None]] = []
        self.runtime: RuntimeConfig | None = None

    def is_orchestrated(self) -> bool:
        return True

    async def get_config(self, host: str) -> RuntimeConfig:
        self.hosts.append(host)
        self.runtime = RuntimeConfig(
            host=host,
            tenant=TENANT,
            config=catalog_app_config(openai_cfg=catalog_openai_config(api_key=None)),
            credentials_refs={"openai": "ref-openai"},
        )
        return self.runtime

    async def get_credentials(self, host: str, ref: str, *, tenant: str | None = None) -> dict[str, Any]:
        self.credential_calls.append((host, ref, tenant))
        return {"provider": "openai", "version": "1", "api_key": OPENAI_KEY}


class _MainHarness:
    """Runs ``main(argv)`` off the test loop with the named seams patched and a file SQLite catalog."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, s3: CatalogS3) -> None:
        from publisher_v2.db.models import Base
        from publisher_v2.tools import catalog

        self.monkeypatch = monkeypatch
        self.s3 = s3
        self.db_file = tmp_path / "catalog.sqlite"
        sync_engine = create_engine(f"sqlite:///{self.db_file}")
        Base.metadata.create_all(sync_engine)
        sync_engine.dispose()
        self.source = _StubSource()
        self.resolver_calls: list[tuple[Any, Any]] = []
        self.init_db_calls: list[dict[str, Any]] = []
        self.fake: FakeOpenAI | None = None

        real_resolver = catalog.resolve_openai_config

        async def _resolver(source: Any, runtime: Any) -> Any:
            self.resolver_calls.append((source, runtime))
            return await real_resolver(source, runtime)

        def _init_db(settings: Any, **kwargs: Any) -> async_sessionmaker[AsyncSession]:
            self.init_db_calls.append(dict(kwargs))
            engine = create_async_engine(f"sqlite+aiosqlite:///{self.db_file}")
            return async_sessionmaker(bind=engine, expire_on_commit=False, class_=AsyncSession)

        monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{self.db_file}")
        monkeypatch.setattr(catalog, "get_config_source", lambda: self.source)
        monkeypatch.setattr(catalog, "resolve_openai_config", _resolver)
        monkeypatch.setattr(catalog, "init_db", _init_db)

    def fake_openai(self, *script: Any) -> FakeOpenAI:
        self.fake = _fake(self.monkeypatch, *script)
        return self.fake

    async def main(self, argv: list[str]) -> int:
        from publisher_v2.tools.catalog import main

        with patch("publisher_v2.services.managed_storage.boto3") as boto:
            boto.client = MagicMock(return_value=self.s3)
            return await asyncio.to_thread(main, argv)

    def rows(self) -> list[Any]:
        from publisher_v2.db.models import ImageCatalog

        engine = create_engine(f"sqlite:///{self.db_file}")
        try:
            with Session(engine) as session:
                return list(session.execute(select(ImageCatalog).order_by(ImageCatalog.filename)).scalars().all())
        finally:
            engine.dispose()


async def test_host_resolves_tenant_config_and_openai_key_via_shared_resolver(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """D1: ``--host`` goes through ``get_config_source()``; the OpenAI key through ``resolve_openai_config``."""
    s3 = CatalogS3()
    s3.add("Photos/a.jpg", image("red"))
    harness = _MainHarness(monkeypatch, tmp_path, s3)
    fake = harness.fake_openai(vision_reply())

    code = await harness.main(["--mode", "sync", "--host", HOST, "--limit", "1"])

    assert code == 0
    assert harness.source.hosts == [HOST]
    assert len(harness.resolver_calls) == 1
    called_source, called_runtime = harness.resolver_calls[0]
    assert called_source is harness.source
    assert called_runtime is harness.source.runtime
    assert harness.source.credential_calls == [(HOST, "ref-openai", TENANT)]
    assert fake.client_kwargs and {kw.get("api_key") for kw in fake.client_kwargs} == {OPENAI_KEY}
    assert len(fake.calls) == 1
    rows = harness.rows()
    assert [(r.tenant, r.folder, r.filename, r.status) for r in rows] == [(TENANT, "Photos", "a.jpg", "ok")]


async def test_catalog_uses_small_db_pool(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Implementation note: the catalog opens at most 2 database connections; ``init_db``'s defaults are unchanged."""
    from publisher_v2.config.runtime_settings import RuntimeSettings
    from publisher_v2.db import dispose_engine, get_engine, init_db

    s3 = CatalogS3()
    s3.add("Photos/a.jpg", image("red"))
    harness = _MainHarness(monkeypatch, tmp_path, s3)
    harness.fake_openai(vision_reply())

    assert await harness.main(["plan", "--host", HOST]) == 0
    await harness.main(["--mode", "sync", "--host", HOST])

    assert harness.init_db_calls, "the catalog initialises the database through init_db"
    for kwargs in harness.init_db_calls:
        pool_size = kwargs.get("pool_size")
        max_overflow = kwargs.get("max_overflow")
        assert pool_size is not None and max_overflow is not None, kwargs
        assert 1 <= pool_size <= 2
        assert pool_size + max_overflow <= 2

    # init_db itself: the pool arguments are honoured, and the defaults stay 3 + 5.
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pw@127.0.0.1:5/none")  # pragma: allowlist secret
    try:
        assert init_db(RuntimeSettings(), pool_size=1, max_overflow=1) is not None
        engine = get_engine()
        assert engine is not None
        assert (engine.pool.size(), engine.pool._max_overflow) == (1, 1)  # type: ignore[attr-defined]
        await dispose_engine()
        assert init_db(RuntimeSettings()) is not None
        engine = get_engine()
        assert engine is not None
        assert (engine.pool.size(), engine.pool._max_overflow) == (3, 5)  # type: ignore[attr-defined]
    finally:
        await dispose_engine()


# --- review round 1 (B1-B3, W1-W2, N2, N5, security) --------------------------------------


async def test_sync_follows_moved_image_by_sha_when_etag_differs(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """B3 / AC18: a moved image whose ETag changed (e.g. a multipart copy) but whose bytes did not is followed by SHA-256.

    The row moves to the new path with its analysis, no OpenAI call is made, and the row is not
    deleted at the end of the run.
    """
    blue = image("blue")
    s3 = CatalogS3()
    s3.add("Photos/archive/m.jpg", blue, etag="0123456789abcdef0123456789abcdef-2")
    await seed_row(db, folder="Photos", filename="m.jpg", body=blue, analysis={"description": "moved one"})
    fake = _fake(monkeypatch)

    run = await _run("sync", s3, db)

    assert run.exit_code == 0
    assert fake.calls == []
    rows = await catalog_rows(db)
    assert [(r.folder, r.filename) for r in rows] == [("Photos/archive", "m.jpg")]
    row = rows[0]
    assert row.analysis == {"description": "moved one"}
    assert row.status == "ok"
    assert row.sha256 == sha256(blue)
    assert row.etag == "0123456789abcdef0123456789abcdef-2"
    assert run.summary["moved"] == 1
    assert run.summary["removed"] == 0

    # The same follow when the moved path is not among the images ``--limit`` selects for analysis:
    # the limit restricts analysis only, so the row still moves instead of being deleted.
    green = image("green")
    s3.add("Photos/keep/n.jpg", green, etag="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-4")
    s3.add("Photos/0-first.jpg", image("red"))  # sorts first, so --limit 1 selects only this one
    await seed_row(db, folder="Photos", filename="n.jpg", body=green, analysis={"description": "moved two"})
    fake = _fake(monkeypatch, by_colour({"red": vision_reply()}))

    limited = await _run("sync", s3, db, limit=1)

    assert limited.exit_code == 0
    assert {colour_of_request(c) for c in fake.calls} <= {"red"}, "the moved image is never analysed"
    moved_rows = {(r.folder, r.filename): r for r in await catalog_rows(db)}
    assert ("Photos", "n.jpg") not in moved_rows
    assert ("Photos/keep", "n.jpg") in moved_rows, "the moved image's row was deleted, not followed"
    assert moved_rows[("Photos/keep", "n.jpg")].analysis == {"description": "moved two"}
    assert limited.summary["removed"] == 0


@pytest.mark.parametrize("new_etag", [None, "fedcba9876543210fedcba9876543210-3"], ids=["same-etag", "other-etag"])
async def test_folder_option_does_not_delete_rows_of_images_in_other_folders(
    new_etag: str | None, db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """B1: reconciliation sees root, keep and archive; ``--folder``/``--limit`` restrict only what is analysed.

    A row at root whose image now sits in archive is moved (or at least kept), never deleted, and
    costs no OpenAI call, even when the run is limited to ``--folder root``.
    """
    blue = image("blue")
    s3 = CatalogS3()
    s3.add("Photos/archive/r.jpg", blue, etag=new_etag)
    s3.add("Photos/new1.jpg", image("red"))
    s3.add("Photos/new2.jpg", image("green"))
    await seed_row(db, folder="Photos", filename="r.jpg", body=blue, analysis={"description": "archived one"})
    fake = _fake(monkeypatch, by_colour({"red": vision_reply(), "green": vision_reply()}))

    run = await _run("sync", s3, db, folder="root", limit=1)

    assert run.exit_code == 0
    assert len(run.selected) == 1
    assert {folder for folder, _name in _selected(run)} == {"Photos"}
    assert {colour_of_request(c) for c in fake.calls} <= {"red", "green"}, "the moved image is never analysed"
    rows = rows_by_name(await catalog_rows(db))
    assert "r.jpg" in rows, "the row of an image that moved to another folder was deleted"
    assert rows["r.jpg"].analysis == {"description": "archived one"}
    assert rows["r.jpg"].folder in ("Photos/archive", "Photos")
    assert run.summary["removed"] == 0


async def test_sidecar_head_error_other_than_404_skips_write(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """B2: when HEAD on the sidecar fails with anything but 404 (503, 403), no sidecar is written; the row is stored."""
    s3 = CatalogS3()
    s3.add("Photos/busy.jpg", image("red"))
    s3.add("Photos/denied.jpg", image("green"))
    s3.fail_head["Photos/busy.txt"] = CatalogS3.error("ServiceUnavailable", "HeadObject", 503)
    s3.fail_head["Photos/denied.txt"] = CatalogS3.error("AccessDenied", "HeadObject", 403)
    _fake(monkeypatch, by_colour({"red": vision_reply(), "green": vision_reply()}))

    run = await _run("sync", s3, db)

    assert run.exit_code == 0
    assert [k for k in s3.puts if k.endswith(".txt")] == []
    assert not [kw for kw in s3.put_kwargs if str(kw.get("Key", "")).endswith(".txt")], "a sidecar PUT was attempted"
    rows = rows_by_name(await catalog_rows(db))
    for name in ("busy.jpg", "denied.jpg"):
        assert rows[name].status == "ok", name
        assert rows[name].sidecar_written is False, name


async def test_catalog_sidecar_write_is_conditional(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Security #2 / AC4: the catalog's sidecar PUT carries ``IfNoneMatch="*"``; a 412 leaves the existing sidecar."""
    s3 = CatalogS3()
    s3.add("Photos/n.jpg", image("red"))  # no sidecar: written, conditionally
    s3.add("Photos/r.jpg", image("green"))
    s3.add("Photos/r.txt", b"a sidecar written between the check and the write\n")
    s3.hide_from_head.add("Photos/r.txt")  # HEAD says missing; the PUT must still not overwrite it
    _fake(monkeypatch, by_colour({"red": vision_reply(), "green": vision_reply()}))

    run = await _run("sync", s3, db)

    assert run.exit_code == 0
    sidecar_puts = [kw for kw in s3.put_kwargs if str(kw.get("Key", "")).endswith(".txt")]
    assert sidecar_puts, "the catalog wrote no sidecar at all"
    for kwargs in sidecar_puts:
        assert kwargs.get("IfNoneMatch") == "*", f"unconditional sidecar PUT to {kwargs.get('Key')}"
    assert "Photos/n.txt" in s3.puts
    assert s3.objects["Photos/r.txt"] == b"a sidecar written between the check and the write\n"
    assert "Photos/r.txt" not in s3.puts
    rows = rows_by_name(await catalog_rows(db))
    assert rows["n.jpg"].sidecar_written is True
    assert rows["r.jpg"].status == "ok"
    assert rows["r.jpg"].sidecar_written is False


async def test_plan_includes_exhausted_row_when_version_changed(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """W1 / AC3: a version change re-includes a row even when its attempts reached the cap."""
    s3 = CatalogS3()
    old, current = image("red"), image("green")
    s3.add("Photos/old-prompt.jpg", old)
    s3.add("Photos/still-exhausted.jpg", current)
    exhausted: dict[str, Any] = {"status": "failed", "error_category": "openai", "attempts": 3, "analysis": None}
    await seed_row(db, folder="Photos", filename="old-prompt.jpg", body=old, prompt_version="older", **exhausted)
    await seed_row(db, folder="Photos", filename="still-exhausted.jpg", body=current, **exhausted)
    _fake(monkeypatch)

    plan = await _run("plan", s3, db)

    assert _selected_names(plan) == {"old-prompt.jpg"}


async def test_main_setup_errors_print_only_class_status_code(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """W2 / security #1: an error during ``main``'s setup exits 1 with the class name only: no message, no traceback."""
    from publisher_v2.tools import catalog

    s3 = CatalogS3()
    s3.add("Photos/a.jpg", image("red"))
    harness = _MainHarness(monkeypatch, tmp_path, s3)
    harness.fake_openai(vision_reply())

    class DatabaseSetupError(RuntimeError):
        pass

    def _broken_init_db(_settings: Any, **_kwargs: Any) -> Any:
        raise DatabaseSetupError(f"could not connect to {R2_ENDPOINT} with secret {OPENAI_KEY}")

    monkeypatch.setattr(catalog, "init_db", _broken_init_db)

    for argv in (["plan", "--host", HOST], ["--mode", "sync", "--host", HOST]):
        try:
            code = await harness.main(argv)
        except Exception as exc:  # the bug: the exception escapes main with its message and traceback
            pytest.fail(f"main raised {type(exc).__name__} instead of returning exit code 1")
        assert code == 1, argv
        captured = capsys.readouterr()
        output = captured.out + captured.err
        assert "DatabaseSetupError" in output, argv
        assert R2_ENDPOINT_HOST not in output
        assert OPENAI_KEY not in output
        assert "Traceback" not in output


async def test_plan_and_dry_run_do_not_resolve_openai_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Security #4: read-only runs (``plan``, ``--mode sync --dry-run``) never fetch the OpenAI key."""
    s3 = CatalogS3()
    s3.add("Photos/a.jpg", image("red"))
    harness = _MainHarness(monkeypatch, tmp_path, s3)
    fake = harness.fake_openai(vision_reply())

    assert await harness.main(["plan", "--host", HOST]) == 0
    assert await harness.main(["--mode", "sync", "--host", HOST, "--dry-run"]) == 0

    assert harness.resolver_calls == []
    assert harness.source.credential_calls == []
    assert harness.source.hosts == [HOST, HOST], "the tenant config is still loaded for --host"
    assert fake.calls == []


async def test_download_failure_keeps_previous_analysis_on_row(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """N2 / AC19: a changed image that fails to download is ``failed``/``storage``; its earlier analysis stays."""
    s3 = CatalogS3()
    s3.add("Photos/x.jpg", image("green"))  # changed since the row was written
    s3.fail_get["Photos/x.jpg"] = CatalogS3.error("AccessDenied", "GetObject", 403)
    earlier = {"description": "an earlier analysis", "mood": "calm"}
    await seed_row(db, folder="Photos", filename="x.jpg", body=image("red"), analysis=earlier)
    fake = _fake(monkeypatch)

    run = await _run("sync", s3, db)

    assert fake.calls == []
    assert run.exit_code == 0
    row = rows_by_name(await catalog_rows(db))["x.jpg"]
    assert (row.status, row.error_category) == ("failed", "storage")
    assert row.analysis == earlier
    assert {k: getattr(row, k) for k in LABELS} == LABELS


async def test_duplicate_copies_from_current_ok_source(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """N5 / D3: with two ``ok`` rows for the same bytes, a duplicate copies the one at the current versions."""
    red = image("red")
    s3 = CatalogS3()
    s3.add("Photos/a-old.jpg", red)
    s3.add("Photos/b-current.jpg", red)
    s3.add("Photos/keep/c.jpg", red)
    await seed_row(
        db,
        folder="Photos",
        filename="a-old.jpg",
        body=red,
        analysis={"description": "analysed with an older prompt"},
        prompt_version="an-older-prompt",
        location="window",
    )
    await seed_row(
        db,
        folder="Photos",
        filename="b-current.jpg",
        body=red,
        analysis={"description": "analysed with the current prompt"},
        location="dojo",
    )
    fake = _fake(monkeypatch)

    run = await _run("sync", s3, db, folder="keep")

    assert run.exit_code == 0
    assert fake.calls == []
    copy = rows_by_name(await catalog_rows(db))["c.jpg"]
    assert copy.folder == "Photos/keep"
    assert copy.analysis == {"description": "analysed with the current prompt"}
    assert copy.location == "dojo"
    assert {k: getattr(copy, k) for k in current_versions()} == current_versions()
    assert run.summary["duplicates"] == 1


# --- phase 2: the web sync shares run_catalog (AC21) ---------------------------------------------


async def test_run_catalog_reports_lock_held_and_quiet_run_prints_no_summary(
    db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``lock_held`` tells the web scheduler to retry; ``report=False`` keeps the web process's stdout clean."""
    from publisher_v2.tools import catalog

    s3 = _five_images()
    _fake(monkeypatch)

    quiet = await _run_quiet(s3, db)
    assert quiet.exit_code == 0 and quiet.lock_held is False
    assert capsys.readouterr().out == "", "report=False prints no summary line"

    @asynccontextmanager
    async def _held(session_factory: Any, tenant: str) -> AsyncIterator[bool]:
        yield False

    monkeypatch.setattr(catalog, "tenant_lock", _held)
    held = await _run_quiet(s3, db)
    assert held.exit_code == 1 and held.lock_held is True


async def _run_quiet(s3: CatalogS3, factory: async_sessionmaker[AsyncSession]) -> Any:
    from publisher_v2.services.ai import VisionAnalyzerOpenAI
    from publisher_v2.tools.catalog import run_catalog

    cfg = catalog_app_config()
    return await run_catalog(
        command="sync",
        storage=managed_storage(s3),
        config=cfg,
        tenant=TENANT,
        session_factory=factory,
        analyzer=VisionAnalyzerOpenAI(cfg.openai),
        report=False,
    )


@pytest.fixture(autouse=True)
def _no_stale_console_handlers() -> Iterator[None]:
    """Other tests (lifespan, ``setup_logging``) leave a console handler bound to a closed capture stream.

    A log line through it prints "Logging error" on the stderr these tests assert on, so the result would
    depend on test order. Drop plain console handlers for the test and put them back afterwards.
    """
    root = logging.getLogger()
    saved = list(root.handlers)
    root.handlers[:] = [h for h in saved if type(h) is not logging.StreamHandler]
    try:
        yield
    finally:
        root.handlers[:] = saved
