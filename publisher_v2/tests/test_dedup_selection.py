from __future__ import annotations

import hashlib
import json

import pytest
from caption_pipeline_fakes import (
    BaseDummyGenerator,
    BaseDummyPublisher,
    BaseDummyStorage,
    make_app_config,
    stub_ai_service,
)

from publisher_v2.core.workflow import WorkflowOrchestrator
from publisher_v2.utils.state import _cache_path


class DedupTestStorage(BaseDummyStorage):
    """Storage with configurable content for dedup testing."""

    def __init__(self, content: bytes) -> None:
        super().__init__(content=content)
        self._images = ["a.jpg", "b.jpg"]


class DisabledPublisher(BaseDummyPublisher):
    """Publisher that is disabled and should never be called."""

    def __init__(self) -> None:
        super().__init__(platform="noop", enabled=False)

    async def publish(self, image_path: str, caption: str, context=None):
        raise AssertionError("should not publish in debug")


@pytest.mark.asyncio
async def test_dedup_skips_already_posted(monkeypatch, tmp_path):
    # Seed cache with hash of our content (current dict schema).
    content = b"samebytes"
    h = hashlib.sha256(content).hexdigest()
    cache = _cache_path()
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"hashes": [h]}))

    cfg = make_app_config(content={"hashtag_string": "#h", "archive": True})
    storage = DedupTestStorage(content)
    ai = stub_ai_service(generator=BaseDummyGenerator(caption="hello world #tags"))
    orch = WorkflowOrchestrator(cfg, storage, ai, [DisabledPublisher()])
    result = await orch.execute()
    assert result.success is False
    assert result.error and "No new images" in result.error
