from __future__ import annotations

from publisher_v2.config.schema import OpenAIConfig
from publisher_v2.services.ai import AIService, CaptionGeneratorOpenAI, VisionAnalyzerOpenAI


class _DummyAnalyzer(VisionAnalyzerOpenAI):
    def __init__(self) -> None:
        pass


def test_ai_service_uses_default_rate_limit(monkeypatch) -> None:
    monkeypatch.delenv("AI_RATE_PER_MINUTE", raising=False)
    cfg = OpenAIConfig(api_key="sk-xxxxxxxxxxxxxxxxxxxxxxxx", vision_model="gpt-4o", caption_model="gpt-4o-mini")
    ai = AIService(analyzer=_DummyAnalyzer(), generator=CaptionGeneratorOpenAI(cfg))
    # PUB-105 AC7 raised the default from 20 to 120; the limiter exposes it as its minimum interval.
    assert ai._rate_limiter._min_interval == 60.0 / 120
