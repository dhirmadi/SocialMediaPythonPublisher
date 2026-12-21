"""Operator CLI: pre-build a tenant's R2 thumbnail store (PUB-092).

Usage:
    uv run python -m publisher_v2.tools.backfill_thumbnails --prefix <image_folder> [--dry-run]

For every image directly in the folder it ensures a stored ``w256h256`` and ``w960h640``
thumbnail, building missing ones through ``ManagedStorage.get_thumbnail_with_etag`` with the
listing ETag as ``version`` (the same render path the web app uses). R2 credentials come from
the environment, exactly as for ``tools/migrate_storage.py``. ``--dry-run`` writes nothing.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from typing import TYPE_CHECKING

from publisher_v2.config.runtime_settings import load_runtime_settings
from publisher_v2.services.storage_protocol import ThumbnailSize
from publisher_v2.tools.migrate_storage import build_managed_storage_from_env
from publisher_v2.utils.logging import log_json, setup_logging

if TYPE_CHECKING:
    from publisher_v2.services.managed_storage import ManagedStorage

logger = logging.getLogger("publisher_v2.tools.backfill_thumbnails")

SIZES = (ThumbnailSize.W256H256, ThumbnailSize.W960H640)


async def backfill(storage: ManagedStorage, prefix: str, *, dry_run: bool = False) -> dict[str, int]:
    """Ensure every image directly under ``prefix`` has both stored thumbnail sizes.

    Counts are per thumbnail (image x size): ``built`` (verified in the store with one
    HeadObject), ``skipped`` (already stored, one HeadObject each), ``failed`` (error, or the
    store write did not land), plus ``would_build`` when ``dry_run``.
    """
    counts = {"built": 0, "skipped": 0, "failed": 0}
    if dry_run:
        counts["would_build"] = 0
    # Renders are capped by ManagedStorage's process-wide render gate; this bounds the
    # in-flight HEADs and store reads around them to the same number.
    slots = asyncio.Semaphore(max(1, load_runtime_settings().thumbnail_max_concurrency))

    async def _one(filename: str, etag: str, size: ThumbnailSize) -> None:
        async with slots:
            try:
                if await storage.has_stored_thumbnail(prefix, str(size), etag):
                    counts["skipped"] += 1
                    return
                if dry_run:
                    counts["would_build"] += 1
                    return
                _data, effective = await storage.get_thumbnail_with_etag(prefix, filename, size=size, version=etag)
                # The web path swallows store-write errors (AC11); here only a stored object counts.
                if not await storage.has_stored_thumbnail(prefix, str(size), effective):
                    counts["failed"] += 1
                    log_json(
                        logger,
                        logging.WARNING,
                        "backfill_thumbnail_not_stored",
                        key=f"{prefix.strip('/')}/{filename}",
                        size=str(size),
                    )
                    return
                counts["built"] += 1
            except Exception as exc:
                counts["failed"] += 1
                log_json(
                    logger,
                    logging.WARNING,
                    "backfill_thumbnail_failed",
                    key=f"{prefix.strip('/')}/{filename}",
                    size=str(size),
                    error=type(exc).__name__,
                )

    images = await storage.list_images_with_hashes(prefix)
    await asyncio.gather(*(_one(name, etag, size) for name, etag in images for size in SIZES))
    return counts


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for the backfill tool."""
    parser = argparse.ArgumentParser(description="Pre-build a tenant's R2 thumbnail store (PUB-092).")
    parser.add_argument("--prefix", required=True, help="The tenant's image folder (e.g. tenant/instance)")
    parser.add_argument("--dry-run", action="store_true", help="Report what would be built; no writes")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Entry point for ``python -m publisher_v2.tools.backfill_thumbnails``; prints a JSON summary."""
    args = parse_args(argv)
    setup_logging()
    storage = build_managed_storage_from_env()

    async def _run() -> dict[str, int]:
        try:
            return await backfill(storage, args.prefix, dry_run=args.dry_run)
        finally:
            await storage.aclose()

    result = asyncio.run(_run())
    sys.stdout.write(json.dumps(result) + "\n")
    return 1 if result["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
