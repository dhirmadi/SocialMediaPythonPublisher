"""PUB-056 AC2: the orchestrator source accepts only the ``managed`` storage provider."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from publisher_v2.config.orchestrator_client import OrchestratorClient
from publisher_v2.config.source import OrchestratorConfigSource
from publisher_v2.core.exceptions import ConfigurationError, CredentialResolutionError, OrchestratorUnavailableError

HOST = "xxx.tenants.invalid"
BASE_URL = "https://orchestrator.invalid"

_RUNTIME_REPLY: dict[str, Any] = {
    "schema_version": 2,
    "tenant": "xxx",
    "app_type": "publisher_v2",
    "config_version": "cfg",
    "ttl_seconds": 600,
    "config": {
        "features": {},
        "storage": {"provider": "dropbox", "credentials_ref": "storage-ref", "paths": {"root": "/Photos"}},
        "publishers": [],
        "ai": {"credentials_ref": "ai-ref"},
        "content": {},
    },
}
_DROPBOX_CREDENTIAL_REPLY = {
    "provider": "dropbox",
    "version": "v1",
    "refresh_token": "leftover",  # pragma: allowlist secret
}


@pytest.fixture
def requested_paths() -> list[str]:
    """Every path the source asked the orchestrator for, in order."""
    return []


@pytest.fixture
def source(monkeypatch: pytest.MonkeyPatch, requested_paths: list[str]) -> OrchestratorConfigSource:
    """The real config source; the HTTP transport answers with a complete Dropbox tenant.

    The app variables such a tenant once needed are set, so nothing but the provider can fail.
    """

    def _answer(request: httpx.Request) -> httpx.Response:
        requested_paths.append(request.url.path)
        if request.url.path == "/v1/runtime/by-host":
            return httpx.Response(200, json=_RUNTIME_REPLY)
        return httpx.Response(200, json=_DROPBOX_CREDENTIAL_REPLY)

    monkeypatch.setenv("ORCHESTRATOR_BASE_URL", BASE_URL)
    monkeypatch.setenv("ORCHESTRATOR_SERVICE_TOKEN", "svc-token")
    monkeypatch.setenv("ORCHESTRATOR_BASE_DOMAIN", "tenants.invalid")
    monkeypatch.setenv("DROPBOX_APP_KEY", "leftover")
    monkeypatch.setenv("DROPBOX_APP_SECRET", "leftover")
    built = OrchestratorConfigSource()
    built._client = OrchestratorClient(
        base_url=BASE_URL,
        service_token="svc-token",
        prefer_post=True,
        client=httpx.AsyncClient(transport=httpx.MockTransport(_answer), base_url=BASE_URL),
    )
    return built


async def test_pub056_orchestrator_dropbox_provider_is_rejected_without_credentials(
    source: OrchestratorConfigSource, requested_paths: list[str]
) -> None:
    """AC2: the provider is refused by name before any credential request.

    ``get_config`` reports every configuration failure as ``OrchestratorUnavailableError``, with the
    ``ConfigurationError`` as its cause.
    """
    with pytest.raises(OrchestratorUnavailableError) as info:
        await source.get_config(HOST)

    assert isinstance(info.value.__cause__, ConfigurationError)
    assert "dropbox" in str(info.value.__cause__)
    assert requested_paths == ["/v1/runtime/by-host"]


async def test_pub056_dropbox_credential_reply_is_unsupported(source: OrchestratorConfigSource) -> None:
    """AC2: a credential reply for the removed provider is an unsupported one."""
    with pytest.raises(CredentialResolutionError, match="Unsupported provider: dropbox"):
        await source.get_credentials(HOST, "storage-ref", tenant="xxx")
