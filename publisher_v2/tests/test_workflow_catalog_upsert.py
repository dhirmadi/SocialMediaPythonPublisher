"""PUB-131 phase 2, AC12: a publish that runs vision upserts the catalog row (best effort).

The orchestrator calls ``analyzer.analyze_detailed`` (instead of ``analyze``) only when catalog hooks
are set and the run is a real one: never in preview, debug or dry-publish, where it calls
``analyze`` exactly as before. Labels stay out of ``ImageAnalysis`` and out of the caption prompts
(AC14); a failing catalog write never fails the publish.
"""

from __future__ import annotations

import dataclasses
import logging
from typing import Any

import pytest
from caption_pipeline_fakes import (
    BaseDummyAnalyzer,
    BaseDummyGenerator,
    BaseDummyPublisher,
    BaseDummyStorage,
    make_app_config,
    stub_ai_service,
)
from catalog_fakes import (
    LABELS,
    MODEL,
    TENANT,
    assert_hook_failure_logged,
    broken_store,
    catalog_rows,
    image,
    memory_db,
    sha256,
    vision_result,
)

from publisher_v2.core.models import ImageAnalysis
from publisher_v2.core.workflow import WorkflowOrchestrator
from publisher_v2.db.image_catalog_store import ImageCatalogStore
from publisher_v2.services.catalog_hooks import CatalogHooks

BODY = image("red", (64, 48))


class _DetailedAnalyzer(BaseDummyAnalyzer):
    """A vision analyzer with the catalog's ``analyze_detailed``; records which entry point ran."""

    def __init__(self) -> None:
        super().__init__()
        self.analyze_calls = 0
        self.detailed_calls: list[str | bytes] = []
        self.result = vision_result()

    async def analyze(self, url_or_bytes: str | bytes) -> tuple[ImageAnalysis, None]:
        self.analyze_calls += 1
        return await super().analyze(url_or_bytes)

    async def analyze_detailed(self, source: str | bytes, *, fallback: bool = False) -> Any:
        self.detailed_calls.append(source)
        return self.result


class _CaptionSpy(BaseDummyGenerator):
    """Records every analysis the caption stage is handed."""

    def __init__(self) -> None:
        super().__init__(caption="a caption")
        self.analyses: list[ImageAnalysis] = []

    async def generate_multi(self, analysis: ImageAnalysis, specs: Any, **kwargs: Any) -> tuple[dict[str, str], None]:
        self.analyses.append(analysis)
        return await super().generate_multi(analysis, specs, **kwargs)


def _cfg(**content: Any) -> Any:
    return make_app_config(content={"archive": False, **content}, storage_paths={"image_folder": "/Photos"})


def _orchestrator(
    cfg: Any, analyzer: Any, hooks: Any, generator: Any = None, content: bytes = BODY
) -> tuple[WorkflowOrchestrator, BaseDummyStorage]:
    storage = BaseDummyStorage(images=["test.jpg"], content=content)
    from publisher_v2.services.ai import AIService

    ai = stub_ai_service(analyzer, generator) if generator is not None else stub_ai_service(analyzer)
    assert isinstance(ai, AIService)
    orchestrator = WorkflowOrchestrator(cfg, storage, ai, [BaseDummyPublisher()], tenant=TENANT, catalog_hooks=hooks)  # type: ignore[arg-type]
    return orchestrator, storage


def _hooks(factory: Any, cfg: Any) -> CatalogHooks:
    return CatalogHooks(store=ImageCatalogStore(factory), tenant=TENANT, paths=cfg.storage_paths, model=MODEL)


async def test_publish_with_vision_upserts_catalog_row_best_effort(caplog: pytest.LogCaptureFixture) -> None:
    cfg = _cfg()
    async with memory_db() as factory:
        analyzer, generator = _DetailedAnalyzer(), _CaptionSpy()
        orchestrator, _storage = _orchestrator(cfg, analyzer, _hooks(factory, cfg), generator)

        result = await orchestrator.execute()

        assert result.success is True
        rows = await catalog_rows(factory)
        assert [(r.folder, r.filename) for r in rows] == [("Photos", "test.jpg")]
        row = rows[0]
        assert analyzer.detailed_calls == [BODY], "vision ran once, on the selected image's bytes"
        assert analyzer.analyze_calls == 0
        assert row.sha256 == sha256(BODY)
        assert row.analysis == dataclasses.asdict(analyzer.result.analysis)
        assert {k: getattr(row, k) for k in LABELS} == LABELS
        assert (row.status, row.model_version) == ("ok", MODEL)
        assert row.width == 64 and row.height == 48 and row.dhash is not None

        # AC14: the closed-choice labels reach neither the analysis nor any caption prompt.
        assert generator.analyses, "the caption stage ran"
        for analysis in generator.analyses:
            assert not set(LABELS) & set(dataclasses.asdict(analysis))

    # Best effort: with a catalog that is down the publish still succeeds and says why in one warning.
    broken = CatalogHooks(store=broken_store(), tenant=TENANT, paths=cfg.storage_paths, model=MODEL)
    # (A different image: file-based posted state would refuse a second publish of the same bytes.)
    orchestrator, _storage = _orchestrator(cfg, _DetailedAnalyzer(), broken, content=image("blue"))
    with caplog.at_level(logging.WARNING):
        result = await orchestrator.execute()
    assert result.success is True
    assert_hook_failure_logged(caplog)


async def test_publish_followed_by_archive_leaves_one_row_in_the_archive_folder() -> None:
    cfg = _cfg(archive=True)
    async with memory_db() as factory:
        orchestrator, storage = _orchestrator(cfg, _DetailedAnalyzer(), _hooks(factory, cfg))

        result = await orchestrator.execute()

        assert result.archived is True and storage.archives == 1
        rows = await catalog_rows(factory)
        assert [(r.folder, r.filename) for r in rows] == [("Photos/archive", "test.jpg")]
        assert rows[0].tie_type == LABELS["tie_type"], "the analysis and labels moved with the row"


async def test_publish_without_catalog_hooks_calls_analyze_as_before() -> None:
    cfg = _cfg()
    analyzer = _DetailedAnalyzer()
    orchestrator, _storage = _orchestrator(cfg, analyzer, None)

    result = await orchestrator.execute()

    assert result.success is True
    assert (analyzer.analyze_calls, analyzer.detailed_calls) == (1, [])


async def test_hooks_with_an_analyzer_lacking_analyze_detailed_publish_without_upsert() -> None:
    cfg = _cfg()
    async with memory_db() as factory:
        analyzer = BaseDummyAnalyzer()
        orchestrator, _storage = _orchestrator(cfg, analyzer, _hooks(factory, cfg))

        result = await orchestrator.execute()

        assert result.success is True
        assert await catalog_rows(factory) == []


async def test_preview_debug_and_dry_publish_write_no_catalog_row() -> None:
    cases: list[tuple[str, dict[str, Any], dict[str, Any]]] = [
        ("preview", {}, {"preview_mode": True}),
        ("debug", {"debug": True}, {}),
        ("dry_publish", {}, {"dry_publish": True}),
    ]
    for label, content, run_flags in cases:
        cfg = _cfg(**content)
        async with memory_db() as factory:
            analyzer = _DetailedAnalyzer()
            orchestrator, _storage = _orchestrator(cfg, analyzer, _hooks(factory, cfg))

            await orchestrator.execute(**run_flags)

            assert await catalog_rows(factory) == [], f"{label} wrote a catalog row"
            assert analyzer.detailed_calls == [], f"{label} must call analyze exactly as before"
            assert analyzer.analyze_calls == 1, label
