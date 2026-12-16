"""PUB-131 scope 4 / D1: one OpenAI config resolver, shared by the web service and the catalog CLI.

``publisher_v2.config.openai_resolver.resolve_openai_config(source, runtime)`` is extracted from
``WebImageService._ensure_ai_service``. The web service must call it (patched at its use site
here) instead of resolving the key itself. The ``ConfigSource`` is a stub (an external system: the
orchestrator); OpenAI is the suite's ``FakeOpenAI``.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from caption_pipeline_fakes import FakeOpenAI, install_fake_openai, make_app_config

from publisher_v2.config.schema import ManagedStorageConfig, OpenAIConfig
from publisher_v2.config.source import RuntimeConfig

RESOLVED_KEY = "sk-resolved-by-shared-resolver"  # pragma: allowlist secret


def _runtime() -> RuntimeConfig:
    cfg = make_app_config(
        managed=ManagedStorageConfig(
            access_key_id="k", secret_access_key="s", endpoint_url="https://r2.local", bucket="b"
        ),
        openai={"api_key": None, "vision_model": "gpt-6-luna"},
    )
    return RuntimeConfig(host="a.example.test", tenant="a", config=cfg, credentials_refs={"openai": "ref-openai"})


class _Source:
    """``ConfigSource`` stub: orchestrated, answers the OpenAI credential ref."""

    def __init__(self) -> None:
        self.credential_calls: list[tuple[str, str, str | None]] = []

    def is_orchestrated(self) -> bool:
        return True

    async def get_credentials(self, host: str, ref: str, *, tenant: str | None = None) -> dict[str, Any]:
        self.credential_calls.append((host, ref, tenant))
        return {"provider": "openai", "version": "1", "api_key": RESOLVED_KEY}


def _service(source: _Source, runtime: RuntimeConfig) -> Any:
    with patch("publisher_v2.web.service.create_storage") as fake_storage:
        fake_storage.return_value = AsyncMock()
        from publisher_v2.web.service import WebImageService

        return WebImageService(runtime=runtime, config_source=source)  # type: ignore[arg-type]


async def test_web_service_uses_shared_openai_resolver(monkeypatch: pytest.MonkeyPatch) -> None:
    """D1: ``_ensure_ai_service`` gets its OpenAI config from ``resolve_openai_config``."""
    from publisher_v2.config.openai_resolver import resolve_openai_config

    fake = install_fake_openai(monkeypatch, FakeOpenAI())
    runtime = _runtime()
    source = _Source()

    # The resolver itself: the tenant's OpenAI config with the key from the credential ref,
    # resolved for the authoritative tenant; the runtime's own config is not mutated.
    resolved = await resolve_openai_config(source, runtime)
    assert isinstance(resolved, OpenAIConfig)
    assert resolved.api_key == RESOLVED_KEY
    assert resolved.vision_model == "gpt-6-luna"
    assert source.credential_calls == [("a.example.test", "ref-openai", "a")]
    assert runtime.config.openai.api_key is None

    # The web service delegates to it, at its use site.
    shared = OpenAIConfig(api_key="sk-from-the-patched-resolver", vision_model="gpt-6-luna")
    spy = AsyncMock(return_value=shared)
    monkeypatch.setattr("publisher_v2.web.service.resolve_openai_config", spy)
    service = _service(source, runtime)
    clients_before = len(fake.client_kwargs)

    ai = await service._ensure_ai_service()

    assert ai is not None
    spy.assert_awaited_once()
    args = spy.await_args
    assert args is not None
    called_source, called_runtime = (list(args.args) + [args.kwargs.get("source"), args.kwargs.get("runtime")])[:2]
    assert called_source is source
    assert called_runtime is runtime
    assert service.config.openai.api_key == "sk-from-the-patched-resolver"  # pragma: allowlist secret
    new_clients = fake.client_kwargs[clients_before:]
    assert new_clients, "the AI service builds its OpenAI clients"
    assert {kw.get("api_key") for kw in new_clients} == {"sk-from-the-patched-resolver"}


@pytest.mark.parametrize("with_ref", [True, False], ids=["orchestrator-ref", "env-no-ref"])
async def test_resolver_returns_deep_copy_not_sharing_nested_models(with_ref: bool) -> None:
    """Security #3: the resolved config shares no nested model with the runtime's cached config."""
    from publisher_v2.config.openai_resolver import resolve_openai_config
    from publisher_v2.config.schema import ModelLifecycle

    lifecycle = ModelLifecycle(
        warning="retiring", shutdown_date="2027-01-14", recommended_replacement="gpt-6-luna", severity="warning"
    )
    cfg = make_app_config(
        managed=ManagedStorageConfig(
            access_key_id="k", secret_access_key="s", endpoint_url="https://r2.local", bucket="b"
        ),
        openai={
            "api_key": None if with_ref else "sk-env-mode-key",
            "vision_model": "gpt-6-luna",
            "vision_model_lifecycle": lifecycle,
            "caption_model_lifecycle": lifecycle,
        },
    )
    runtime = RuntimeConfig(
        host="a.example.test",
        tenant="a",
        config=cfg,
        credentials_refs={"openai": "ref-openai"} if with_ref else None,
    )

    resolved = await resolve_openai_config(_Source(), runtime)

    original = runtime.config.openai
    assert resolved is not original
    assert resolved.vision_model_lifecycle == original.vision_model_lifecycle
    assert resolved.vision_model_lifecycle is not original.vision_model_lifecycle
    assert resolved.caption_model_lifecycle is not original.caption_model_lifecycle
