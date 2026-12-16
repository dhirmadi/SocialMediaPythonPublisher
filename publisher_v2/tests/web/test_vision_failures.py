from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock

import pytest
from caption_pipeline_fakes import (
    BaseDummyPublisher,
    BaseDummyStorage,
    FakeCompletion,
    FakeOpenAI,
    make_app_config,
    stub_ai_service,
)

from publisher_v2.core.exceptions import AIServiceError
from publisher_v2.core.workflow import WorkflowOrchestrator
from publisher_v2.services.ai import VisionAnalyzerOpenAI


@pytest.fixture
def vision(monkeypatch: pytest.MonkeyPatch) -> VisionAnalyzerOpenAI:
    analyzer = VisionAnalyzerOpenAI(make_app_config(openai={"vision_fallback_enabled": True}).openai)
    monkeypatch.setattr(analyzer, "_prepare_image_url", AsyncMock(return_value=("http://temp", False)))
    monkeypatch.setattr(analyzer, "client", FakeOpenAI(script=["{}"]))
    return analyzer


@pytest.mark.parametrize(
    ("content", "reason", "refusal", "category"),
    [
        (None, "stop", "declined", "refusal"),
        (" ", "stop", None, "empty_content"),
        ('{"description":"partial"}', "length", None, "length"),
        (None, "content_filter", None, "content_filter"),
        ('{"description":"  "}', "stop", None, "invalid_description"),
        ('{"description":null}', "stop", None, "invalid_description"),
        ("[]", "stop", None, "invalid_description"),
    ],
)
async def test_unusable_reply(
    vision: VisionAnalyzerOpenAI, content: str | None, reason: str, refusal: str | None, category: str
) -> None:
    reply = FakeCompletion("")
    choice = reply.choices[0]
    choice.message.content = content
    choice.message.refusal = refusal
    choice.finish_reason = reason
    vision.client.script = [reply]

    with pytest.raises(AIServiceError, match=category):
        await vision.analyze("http://temp")
    assert len(vision.client.calls) == 2


async def test_fallback_recovers(vision: VisionAnalyzerOpenAI) -> None:
    vision.client.script = ["", {"description": "A boat"}]
    analysis, _ = await vision.analyze("http://temp")
    assert analysis.description == "A boat"


async def test_analyze_stops_before_captioning(
    vision: VisionAnalyzerOpenAI, analyze_service: Callable[..., Any]
) -> None:
    service = analyze_service()
    service.ai_service.analyzer = vision
    with pytest.raises(AIServiceError, match="invalid_description"):
        await service.analyze_and_caption("img.jpg")
    service.ai_service.create_multi_caption_pair_from_analysis.assert_not_awaited()


async def test_publish_stops_before_delivery(vision: VisionAnalyzerOpenAI) -> None:
    publisher = BaseDummyPublisher()
    workflow = WorkflowOrchestrator(
        make_app_config(), BaseDummyStorage(images=["test.jpg"]), stub_ai_service(analyzer=vision), [publisher]
    )
    with pytest.raises(AIServiceError, match="invalid_description"):
        await workflow.execute()
    assert not publisher.publish_calls
