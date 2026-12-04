"""PUB-104 rollout: vision defaults to high detail at 2048 px.

The orchestrator never projects ``vision_detail`` or ``vision_max_dimension``
(it emits only models, prompts and the credentials ref), so a tenant runs on
these defaults. The owner chose high detail on 2026-12-04 after a blind
comparison run at high/2048.
"""

from __future__ import annotations

import pytest

from publisher_v2.config.loader import _load_openai_settings_from_env
from publisher_v2.config.schema import OpenAIConfig


def test_vision_defaults_to_high_detail_at_2048() -> None:
    cfg = OpenAIConfig()
    assert cfg.vision_detail == "high"
    assert cfg.vision_max_dimension == 2048
    # The fallback keeps its own settings.
    assert cfg.vision_fallback_enabled is True
    assert cfg.vision_fallback_detail == "high"
    assert cfg.vision_fallback_max_dimension == 2048


def test_env_settings_without_vision_keys_default_to_high(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_SETTINGS", "{}")
    settings = _load_openai_settings_from_env()
    assert settings is not None
    assert settings["vision_detail"] == "high"
    assert settings["vision_max_dimension"] == 2048


def test_explicit_low_detail_still_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_SETTINGS", '{"vision_detail": "low", "vision_max_dimension": 1024}')
    settings = _load_openai_settings_from_env()
    assert settings is not None
    assert settings["vision_detail"] == "low"
    assert settings["vision_max_dimension"] == 1024
    assert OpenAIConfig(vision_detail="low").vision_detail == "low"
