from __future__ import annotations

import json
import logging
from typing import Any

import pytest
from caption_pipeline_fakes import FAKE_IMAGE_BYTES, BaseDummyStorage, make_app_config, stub_ai_service
from fastapi.testclient import TestClient
from web.conftest import FakeS3

from publisher_v2.core.workflow import WorkflowOrchestrator
from publisher_v2.services.publishers.base import Publisher
from publisher_v2.web.app import app


class _DummyStorage(BaseDummyStorage):
    pass


class _DummyPublisher(Publisher):
    @property
    def platform_name(self) -> str:
        return "dummy"

    def is_enabled(self) -> bool:
        return False

    async def publish(self, image_path: str, caption: str) -> Any:  # type: ignore[override]
        return None


@pytest.mark.asyncio
async def test_cli_workflow_emits_timing_log(caplog: pytest.LogCaptureFixture) -> None:
    cfg = make_app_config(content={"hashtag_string": "#tags"})

    storage = _DummyStorage()
    ai = stub_ai_service()
    publishers: list[Publisher] = [_DummyPublisher()]
    orchestrator = WorkflowOrchestrator(cfg, storage, ai, publishers)

    caplog.set_level(logging.INFO, logger="publisher_v2.workflow")

    await orchestrator.execute()

    records = [r for r in caplog.records if "workflow_timing" in r.getMessage()]
    assert records, "Expected workflow_timing log for CLI run"
    entry: dict[str, Any] = json.loads(records[0].getMessage())
    assert entry.get("correlation_id")
    assert isinstance(entry.get("dropbox_list_images_ms"), int)
    assert isinstance(entry.get("image_selection_ms"), int)
    assert isinstance(entry.get("vision_analysis_ms"), int)
    assert isinstance(entry.get("caption_generation_ms"), int)


def test_web_random_image_emits_telemetry(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, env_first_config: None
) -> None:
    s3 = FakeS3()
    s3.add("Photos/img.jpg", FAKE_IMAGE_BYTES)
    monkeypatch.setattr("publisher_v2.services.managed_storage.boto3.client", lambda *a, **k: s3)
    monkeypatch.setenv("FEATURE_AUTO_VIEW", "true")
    client = TestClient(app)

    caplog.set_level(logging.INFO, logger="publisher_v2.web")

    res = client.get("/api/images/random")
    assert res.status_code == 200, res.text

    entries = [json.loads(r.getMessage()) for r in caplog.records if r.name == "publisher_v2.web"]
    timed = [e for e in entries if e.get("message") == "web_random_image"]
    assert len(timed) == 1, f"expected one web_random_image entry, got {entries}"
    assert timed[0].get("correlation_id")
    assert isinstance(timed[0].get("web_random_image_ms"), int)
