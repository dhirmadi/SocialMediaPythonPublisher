"""PUB-131 phase 2, AC12: a fresh web Analyze upserts the catalog row (best effort).

Built on the ``analyze_service`` harness (real ``WebImageService``; only vision, captions and storage
are stubbed) with real ``CatalogHooks`` over in-memory SQLite. ``analyze_detailed`` replaces
``analyze`` only when the service has hooks and debug is off; a sidecar cache hit writes nothing
(decision 8); labels never reach the caption stage or the response.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from catalog_fakes import (
    LABELS,
    MODEL,
    assert_hook_failure_logged,
    broken_store,
    catalog_rows,
    image,
    memory_db,
    sha256,
    vision_result,
)

from publisher_v2.db.image_catalog_store import ImageCatalogStore
from publisher_v2.services.catalog_hooks import CatalogHooks

BODY = image("red", (64, 48))
TENANT = "default"  # the standalone web app's tenant (runtime.tenant is None)
UPLOAD_SIDECAR = "publisher_v2.services.sidecar.generate_and_upload_sidecar"


def _wire(service: Any, store: Any) -> Any:
    """Give ``service`` catalog hooks and a vision stub that has ``analyze_detailed``."""
    result = vision_result()
    service.ai_service.analyzer.analyze_detailed = AsyncMock(return_value=result)
    service.catalog_hooks = CatalogHooks(
        store=store, tenant=service._tenant, paths=service.config.storage_paths, model=MODEL
    )
    return result


async def test_fresh_analyze_upserts_catalog_row_with_labels(analyze_service: Callable[..., Any]) -> None:
    service = analyze_service(image_bytes=BODY)
    async with memory_db() as factory:
        result = _wire(service, ImageCatalogStore(factory))

        with patch(UPLOAD_SIDECAR, new=AsyncMock(return_value=1.0)):
            response = await service.analyze_and_caption("img.jpg")

        assert response.caption == "fresh AI caption"
        service.ai_service.analyzer.analyze_detailed.assert_awaited_once()
        service.ai_service.analyzer.analyze.assert_not_awaited()
        rows = await catalog_rows(factory, TENANT)
        assert [(r.folder, r.filename) for r in rows] == [("Photos", "img.jpg")]
        row = rows[0]
        assert service._tenant == TENANT
        assert row.sha256 == sha256(BODY)
        assert row.analysis == dataclasses.asdict(result.analysis)
        assert {k: getattr(row, k) for k in LABELS} == LABELS
        assert (row.status, row.error_category, row.attempts) == ("ok", None, 0)
        assert row.model_version == MODEL
        assert row.sidecar_written is True
        assert (row.width, row.height) == (64, 48)

        # AC14: the labels stay out of the caption stage and out of the response.
        handed = service.ai_service.create_multi_caption_pair_from_analysis.await_args.args[0]
        assert not set(LABELS) & set(dataclasses.asdict(handed))
        assert not set(LABELS) & set(response.model_dump())


async def test_analyze_without_bytes_upserts_row_without_sha(analyze_service: Callable[..., Any]) -> None:
    """The legacy presigned-URL path (``vision_max_dimension`` 0) has no bytes: no hash, no image features."""
    service = analyze_service(env={"OPENAI_SETTINGS": '{"vision_max_dimension": 0}'}, image_bytes=BODY)
    async with memory_db() as factory:
        _wire(service, ImageCatalogStore(factory))

        with patch(UPLOAD_SIDECAR, new=AsyncMock(return_value=1.0)):
            await service.analyze_and_caption("img.jpg")

        service.ai_service.analyzer.analyze_detailed.assert_awaited_once_with("http://temp")
        service.storage.download_image.assert_not_awaited()
        rows = await catalog_rows(factory, TENANT)
        assert len(rows) == 1
        assert rows[0].sha256 is None
        assert (rows[0].width, rows[0].height, rows[0].dhash) == (None, None, None)
        assert rows[0].status == "ok"
        assert rows[0].location == LABELS["location"]


async def test_catalog_write_failure_does_not_fail_analyze(
    analyze_service: Callable[..., Any], caplog: pytest.LogCaptureFixture
) -> None:
    service = analyze_service(image_bytes=BODY)
    _wire(service, broken_store())

    with caplog.at_level(logging.WARNING), patch(UPLOAD_SIDECAR, new=AsyncMock(return_value=1.0)):
        response = await service.analyze_and_caption("img.jpg")

    assert response.caption == "fresh AI caption"
    assert response.sidecar_written is True
    assert_hook_failure_logged(caplog)


async def test_analyze_served_from_sidecar_cache_writes_no_row(analyze_service: Callable[..., Any]) -> None:
    sidecar = 'sd prompt\n\n# ---\n# caption_generated: {"email": "Email cap?"}\n'
    service = analyze_service(sidecar=sidecar, image_bytes=BODY)
    async with memory_db() as factory:
        _wire(service, ImageCatalogStore(factory))

        response = await service.analyze_and_caption("img.jpg")

        assert response.cached is True
        service.ai_service.analyzer.analyze_detailed.assert_not_awaited()
        assert await catalog_rows(factory, TENANT) == []


async def test_force_refresh_with_a_sidecar_upserts_the_row(analyze_service: Callable[..., Any]) -> None:
    sidecar = 'sd prompt\n\n# ---\n# caption_generated: {"email": "Email cap?"}\n'
    service = analyze_service(sidecar=sidecar, image_bytes=BODY)
    async with memory_db() as factory:
        _wire(service, ImageCatalogStore(factory))

        with patch(UPLOAD_SIDECAR, new=AsyncMock(return_value=1.0)):
            response = await service.analyze_and_caption("img.jpg", force_refresh=True)

        assert response.cached is False
        assert [r.filename for r in await catalog_rows(factory, TENANT)] == ["img.jpg"]


async def test_debug_analyze_calls_analyze_and_writes_no_row(analyze_service: Callable[..., Any]) -> None:
    service = analyze_service(image_bytes=BODY)
    async with memory_db() as factory:
        _wire(service, ImageCatalogStore(factory))
        service.config.content.debug = True

        await service.analyze_and_caption("img.jpg")

        service.ai_service.analyzer.analyze.assert_awaited_once()
        service.ai_service.analyzer.analyze_detailed.assert_not_awaited()
        assert await catalog_rows(factory, TENANT) == []


async def test_service_without_catalog_hooks_calls_analyze_as_before(analyze_service: Callable[..., Any]) -> None:
    service = analyze_service(image_bytes=BODY)
    service.ai_service.analyzer.analyze_detailed = AsyncMock(side_effect=AssertionError("analyze_detailed ran"))
    assert getattr(service, "catalog_hooks", None) is None, "no database in the test environment, so no hooks"

    response = await service.analyze_and_caption("img.jpg")

    assert response.caption == "fresh AI caption"
    service.ai_service.analyzer.analyze.assert_awaited_once()
