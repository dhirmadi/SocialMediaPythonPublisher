"""Best-effort image-catalog hooks for the live paths (PUB-131 phase 2, AC12 and AC13).

The web Analyze, the publish workflow, Keep, Remove and the library routes call these after
their own work has succeeded. A failing catalog write never fails the action: every method
swallows any exception and logs one ``catalog_hook_failed`` WARNING that names the action and
the error's class, HTTP status and code only (``describe_error``).
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from typing import Any

from publisher_v2.config.library_folders import resolve_folder
from publisher_v2.config.schema import StoragePathConfig
from publisher_v2.db.image_catalog_store import ImageCatalogStore
from publisher_v2.services.ai import VisionResult
from publisher_v2.services.catalog_labels import PROMPT_VERSION, SCHEMA_VERSION
from publisher_v2.services.managed_storage import ManagedStorage
from publisher_v2.utils.images import image_features
from publisher_v2.utils.logging import describe_error, log_json

logger = logging.getLogger("publisher_v2.catalog_hooks")

# Each hook call is bounded: a hung R2 HEAD or database call must not hold up Analyze, an upload or a move.
HOOK_TIMEOUT_SECONDS = 10.0


class CatalogHooks:
    """Keeps one tenant's catalog rows in step with analysis, moves, removals and overwrites."""

    def __init__(
        self,
        store: ImageCatalogStore,
        tenant: str,
        paths: StoragePathConfig,
        model: str,
        storage: ManagedStorage | None = None,
        timeout: float = HOOK_TIMEOUT_SECONDS,
    ) -> None:
        """Bind the hooks to a store, a tenant, its folder config and the vision model name.

        ``storage`` (optional) supplies the object's size and ETag through one HEAD request.
        ``timeout`` bounds each hook call in seconds; on expiry it logs the warning like any failure.
        """
        self._store = store
        self._tenant = tenant
        self._paths = paths
        self._model = model
        self._storage = storage
        self._timeout = timeout

    def _fail(self, action: str, exc: Exception) -> None:
        log_json(logger, logging.WARNING, "catalog_hook_failed", action=action, error=describe_error(exc))

    async def record_analysis(
        self,
        filename: str,
        result: VisionResult,
        *,
        data: bytes | None = None,
        sidecar_written: bool = False,
        folder: str = "root",
    ) -> None:
        """Upsert the row for a fresh analysis with its labels, fingerprint and image features."""
        try:
            async with asyncio.timeout(self._timeout):
                folder_key = resolve_folder(self._paths, folder)
                values: dict[str, Any] = {
                    "analysis": dataclasses.asdict(result.analysis),
                    **dataclasses.asdict(result.labels),
                    "status": "ok",
                    "error_category": None,
                    "attempts": 0,
                    "sidecar_written": sidecar_written,
                    "model_version": self._model,
                    "prompt_version": PROMPT_VERSION,
                    "schema_version": SCHEMA_VERSION,
                    "size": len(data) if data is not None else None,
                    "etag": None,
                }
                if self._storage is not None:
                    head = await self._storage.head_object(f"{folder_key}/{filename}".lstrip("/"))
                    if head is not None:
                        values["size"], values["etag"] = head.get("size"), head.get("etag")
                if data is not None:
                    values["sha256"] = await asyncio.to_thread(_sha256, data)
                    try:
                        features = await asyncio.to_thread(image_features, data)
                    except Exception as exc:
                        # An undecodable image still keeps its analysis row; only the features are missing.
                        self._fail("record_analysis_features", exc)
                    else:
                        values.update(
                            width=features.width,
                            height=features.height,
                            orientation=features.orientation,
                            dhash=f"{features.dhash:016x}",
                            captured_at=features.captured_at,
                        )
                await self._store.upsert(self._tenant, folder_key, filename, **values)
        except Exception as exc:
            self._fail("record_analysis", exc)

    async def moved(self, filename: str, *, source: str, target: str, stored_as: str | None = None) -> None:
        """Follow an image from ``source`` to ``target`` (logical folders); moving to ``remove`` deletes the row.

        ``stored_as`` is its name in ``target``; None means the name did not change.
        """
        try:
            async with asyncio.timeout(self._timeout):
                if source == "remove":
                    return
                src = resolve_folder(self._paths, source)
                if target == "remove":
                    await self._store.delete(self._tenant, src, filename)
                    return
                dst = resolve_folder(self._paths, target)
                row = await self._store.get(self._tenant, src, filename)
                if row is None or src == dst:
                    return
                stored = stored_as or filename
                await self._store.delete(self._tenant, dst, stored)
                await self._store.move(
                    self._tenant, src, filename, to_folder=dst, to_filename=stored, size=row.size, etag=row.etag
                )
        except Exception as exc:
            self._fail("moved", exc)

    async def removed(self, filename: str, *, folder: str = "root") -> None:
        """Delete the row of an image that was removed or deleted."""
        try:
            async with asyncio.timeout(self._timeout):
                await self._store.delete(self._tenant, resolve_folder(self._paths, folder), filename)
        except Exception as exc:
            self._fail("removed", exc)

    async def mark_changed(self, filename: str, *, folder: str = "root") -> None:
        """Mark an overwritten image's row as changed so the next sync re-analyses it."""
        try:
            async with asyncio.timeout(self._timeout):
                await self._store.mark_changed(self._tenant, resolve_folder(self._paths, folder), filename)
        except Exception as exc:
            self._fail("mark_changed", exc)


def _sha256(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()
