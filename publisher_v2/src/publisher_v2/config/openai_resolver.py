"""The tenant's OpenAI config with its API key resolved (PUB-131 D1).

Shared by the web service (``WebImageService._ensure_ai_service``) and the catalog command, so
both resolve the key the same way: in orchestrator mode from the tenant's ``openai`` credential
ref, for the authoritative tenant; without a ref (env mode) the config already carries the key.
"""

from __future__ import annotations

from publisher_v2.config.credentials import OpenAICredentials
from publisher_v2.config.schema import OpenAIConfig
from publisher_v2.config.source import ConfigSource, RuntimeConfig


async def resolve_openai_config(source: ConfigSource, runtime: RuntimeConfig) -> OpenAIConfig:
    """Return a copy of the runtime's OpenAI config carrying the resolved API key.

    The runtime config itself is not mutated. Never log or print the result: its repr holds the key.

    Raises:
        CredentialResolutionError: The orchestrator could not resolve the credential ref.
        OrchestratorUnavailableError: The orchestrator could not be reached.
        pydantic.ValidationError: The credential payload is not an OpenAI credential.
    """
    base = runtime.config.openai
    ref = (runtime.credentials_refs or {}).get("openai")
    if not ref:
        # Env mode: the config already carries the key (or none is configured).
        return base.model_copy(deep=True)
    data = await source.get_credentials(runtime.host, ref, tenant=runtime.tenant)
    creds = OpenAICredentials.model_validate(data)
    return base.model_copy(update={"api_key": creds.api_key}, deep=True)
