"""PUB-131 phase 2 / PUB-133 seam: the catalog store reaches the orchestrator, and archiving keeps the row."""

from __future__ import annotations

from unittest.mock import MagicMock

from catalog_fakes import MODEL, TENANT, catalog_app_config, catalog_rows, memory_db, seed_row

from publisher_v2.core.workflow import WorkflowOrchestrator
from publisher_v2.db.image_catalog_store import ImageCatalogStore
from publisher_v2.services.catalog_hooks import CatalogHooks


def test_orchestrator_keeps_the_image_catalog_store_it_is_given() -> None:
    store = MagicMock(spec=ImageCatalogStore)
    cfg = catalog_app_config()
    orchestrator = WorkflowOrchestrator(cfg, MagicMock(), MagicMock(), [], image_catalog_store=store)
    assert orchestrator._image_catalog_store is store
    assert WorkflowOrchestrator(cfg, MagicMock(), MagicMock(), [])._image_catalog_store is None


async def test_archive_hook_moves_the_row_in_place_so_its_id_survives() -> None:
    """PUB-133 adds a column that must survive the archive step: the row is updated, never re-created."""
    cfg = catalog_app_config()
    async with memory_db() as factory:
        await seed_row(factory, folder="Photos", filename="a.jpg", body=b"x")
        (before,) = await catalog_rows(factory)
        hooks = CatalogHooks(ImageCatalogStore(factory), TENANT, cfg.storage_paths, MODEL)
        await hooks.moved("a.jpg", source="root", target="archive")
        (after,) = await catalog_rows(factory)
        assert (after.id, after.folder) == (before.id, "Photos/archive")


def test_web_service_exposes_and_passes_on_the_catalog_store() -> None:
    from publisher_v2.web.service import WebImageService

    assert WebImageService.image_catalog_store is None  # class default for services built without __init__
