"""PUB-133 AC20/AC21: ``WebImageService.get_random_image`` ranks when publishing is enabled.

The service is the real standalone ``WebImageService`` over a real ``ManagedStorage`` (``CatalogS3``)
and an in-memory SQLite catalog (its stores come from ``get_session_factory``, patched). Tenant is
``"default"``. ``service._flow_rng`` is the seam for randomness (see ``test_workflow_flow_pick.py``).

Listing: a.jpg (bedroom), b.jpg (studio), c.jpg (location other), d.jpg (no catalog row). With no
history the ranked order is a, b, c, d (one candidate per tier, so the order is fixed).
"""

from __future__ import annotations

import json
import logging
import random
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import patch

import pytest
from catalog_fakes import CatalogS3, image, managed_storage, memory_db, seed_row

from publisher_v2.web.service import WebImageService

FOLDER = "Photos"
BODIES = {
    name: image(colour)
    for name, colour in (("a.jpg", "red"), ("b.jpg", "green"), ("c.jpg", "blue"), ("d.jpg", "yellow"))
}


@pytest.fixture
async def service(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> AsyncIterator[WebImageService]:
    caplog.set_level(logging.INFO)
    env = {
        "STORAGE_PATHS": '{"root": "/Photos", "archive": "archive"}',
        "PUBLISHERS": json.dumps([{"type": "telegram", "channel_id": "@chan"}]),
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
    s3 = CatalogS3()
    for name, body in BODIES.items():
        s3.add(f"{FOLDER}/{name}", body)
    async with memory_db() as factory:
        monkeypatch.setattr("publisher_v2.web.service.get_session_factory", lambda: factory)
        with patch("publisher_v2.services.storage.dropbox.Dropbox"):
            svc = WebImageService()
        svc.storage = managed_storage(s3)
        for name, location in (("a.jpg", "bedroom"), ("b.jpg", "studio"), ("c.jpg", "other")):
            await seed_row(
                factory, tenant="default", folder=FOLDER, filename=name, body=BODIES[name], location=location
            )
        svc._flow_rng = random.Random(3)  # type: ignore[attr-defined]
        yield svc


def _count_snapshots(service: WebImageService, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    store = service.image_catalog_store
    assert store is not None
    real = store.flow_snapshot
    tenants: list[str] = []

    async def counting(tenant: str) -> Any:
        tenants.append(tenant)
        return await real(tenant)

    monkeypatch.setattr(store, "flow_snapshot", counting)
    return tenants


def _flow_lines(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    lines = []
    for record in caplog.records:
        try:
            data = json.loads(record.getMessage())
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("message") == "flow_pick":
            lines.append(data)
    return lines


async def test_publish_mode_random_endpoint_walks_ranking(
    service: WebImageService, caplog: pytest.LogCaptureFixture
) -> None:
    """AC20: with publishing enabled each call returns the best-ranked image not recently shown."""
    assert service.config.features.publish_enabled is True

    shown = [(await service.get_random_image()).filename for _ in range(4)]

    assert shown == ["a.jpg", "b.jpg", "c.jpg", "d.jpg"], "repeated calls walk down the ranking"
    lines = _flow_lines(caplog)
    assert len(lines) == 4 and {line["mode"] for line in lines} == {"flow"}
    assert all(line["candidates"] == 4 for line in lines)
    # Every image shown: the list resets and the ranking starts again, as the random pick did.
    again = await service.get_random_image()
    assert again.filename == "a.jpg"
    # The response contract is unchanged.
    assert again.temp_url and again.thumbnail_url.startswith("/api/images/a.jpg/thumbnail")
    assert again.sha256 is None


async def test_publish_disabled_keeps_random_pick(service: WebImageService, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC20: with publishing disabled (curate mode) the pick stays random and never reads the catalog."""
    service.config.features.publish_enabled = False
    reads = _count_snapshots(service, monkeypatch)

    shown = [(await service.get_random_image()).filename for _ in range(4)]

    assert sorted(shown) == ["a.jpg", "b.jpg", "c.jpg", "d.jpg"], "still shuffles without replacement"
    assert reads == []


async def test_flow_snapshot_cached_until_listing_invalidated(
    service: WebImageService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC21: the snapshot is read once within the listing TTL and again after ``invalidate_image_listing``."""
    reads = _count_snapshots(service, monkeypatch)

    for _ in range(3):
        await service.get_random_image()
    assert reads == ["default"], "one read for three calls, for the web tenant"

    service.invalidate_image_listing()
    await service.get_random_image()
    assert reads == ["default", "default"]
