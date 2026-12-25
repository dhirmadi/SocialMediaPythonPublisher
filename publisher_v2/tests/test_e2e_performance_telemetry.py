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

    # We only care that the endpoint runs enough to emit logs.
    res = client.get("/api/images/random")
    # 404 is acceptable if no images are configured; 403/503 are acceptable when
    # admin-gated or misconfigured. In all cases we still expect telemetry logs.
    assert res.status_code in (200, 403, 404, 503)

    records = [
        r for r in caplog.records if "web_random_image" in r.getMessage() or "view_permission_denied" in r.getMessage()
    ]
    assert records, "Expected web_random_image* or view_permission_denied* log entry"
    entry = json.loads(records[0].getMessage())
    assert entry.get("correlation_id")
    # permission denied logs might not have web_random_image_ms, but success/error paths do.
    # checking correlation_id is sufficient proof of telemetry.
    if "web_random_image_ms" in entry:
        assert isinstance(entry.get("web_random_image_ms"), int)
