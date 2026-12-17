"""Web-side glue for the background catalog sync after an upload (PUB-131 phase 2, AC21).

``request_catalog_sync`` is called by the upload route after a stored upload: it never raises and
never waits. ``run_service_catalog_sync`` is what the scheduler runs: the same ``run_catalog`` sync
as ``tools/catalog.py`` for the service's tenant, silent on stdout and stderr. The tenant advisory
lock holds one connection and the store's sessions run one at a time, so a run needs at most 2
connections from the web pool.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import Request

from publisher_v2.db import get_session_factory
from publisher_v2.services.catalog_sync import CatalogSyncScheduler
from publisher_v2.services.managed_storage import ManagedStorage
from publisher_v2.tools.catalog import CatalogRun, run_catalog
from publisher_v2.utils.logging import describe_error, log_json

logger = logging.getLogger("publisher_v2.web.catalog_sync")


def request_catalog_sync(request: Request, service: Any) -> None:
    """Ask for a debounced background catalog sync of the service's tenant; never raises, never waits."""
    try:
        settings = service._settings
        if not settings.catalog_sync_on_upload:
            return
        state = request.app.state
        scheduler = getattr(state, "catalog_sync", None)
        if scheduler is None:
            scheduler = state.catalog_sync = CatalogSyncScheduler(settings.catalog_sync_debounce_seconds)
        scheduler.request(service._tenant, lambda: run_service_catalog_sync(service))
    except Exception as exc:
        log_json(logger, logging.WARNING, "catalog_sync_request_failed", error=describe_error(exc))


async def run_service_catalog_sync(service: Any) -> CatalogRun | None:
    """Run the catalog sync for the service's tenant, or log why it was skipped and return None."""
    settings = service._settings
    session_factory = get_session_factory()
    reason: str | None = None
    ai = None
    if not settings.catalog_sync_on_upload:
        reason = "disabled"
    elif session_factory is None:
        reason = "no_database"
    elif not isinstance(service.storage, ManagedStorage):
        reason = "no_managed_storage"
    else:
        ai = await service._ensure_ai_service()
        if ai is None:
            reason = "no_openai_key"
    if reason is not None or ai is None:
        log_json(logger, logging.INFO, "catalog_sync_skipped", reason=reason)
        return None
    return await run_catalog(
        command="sync",
        storage=service.storage,
        config=service.config,
        tenant=service._tenant,
        session_factory=session_factory,
        analyzer=ai.analyzer,
        report=False,
    )
