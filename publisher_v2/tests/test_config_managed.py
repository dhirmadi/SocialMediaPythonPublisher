"""Tests for PUB-024: Config/credential/standalone tests for managed provider (AC15-AC24)."""

from __future__ import annotations

import re

import pytest
from caption_pipeline_fakes import MANAGED_STORAGE_ENV
from pydantic import ValidationError

from publisher_v2.config.schema import (
    ApplicationConfig,
    ContentConfig,
    ManagedStorageConfig,
    OpenAIConfig,
    PlatformsConfig,
    StoragePathConfig,
)
from publisher_v2.core.exceptions import ConfigurationError


# AC15: ApplicationConfig model validator
class TestApplicationConfigValidator:
    def test_managed_only_validates(self) -> None:
        cfg = ApplicationConfig(
            managed=ManagedStorageConfig(
                access_key_id="AKID",
                secret_access_key="SECRET",
                endpoint_url="https://r2.example.com",
                bucket="bucket",
            ),
            storage_paths=StoragePathConfig(image_folder="tenant/instance"),
            openai=OpenAIConfig(api_key="sk-test"),
            platforms=PlatformsConfig(),
            content=ContentConfig(),
        )
        assert cfg.managed is not None


# AC16: StoragePathConfig exists with correct fields
class TestStoragePathConfig:
    def test_fields_exist(self) -> None:
        sp = StoragePathConfig(image_folder="/Photos")
        assert sp.image_folder == "/Photos"
        assert sp.archive_folder == "archive"
        assert sp.folder_keep == "keep"
        assert sp.folder_remove == "reject"

    def test_custom_values(self) -> None:
        sp = StoragePathConfig(
            image_folder="tenant/instance",
            archive_folder="tenant/instance/archive",
            folder_keep="tenant/instance/keep",
            folder_remove="tenant/instance/remove",
        )
        assert sp.image_folder == "tenant/instance"
        assert sp.archive_folder == "tenant/instance/archive"


# AC19: OrchestratorConfigSource.__init__ needs no storage variables
class TestOrchestratorNeedsNoStorageEnv:
    def test_init_succeeds_without_storage_variables(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ORCHESTRATOR_BASE_URL", "https://orch.example.com")
        monkeypatch.setenv("ORCHESTRATOR_SERVICE_TOKEN", "svc-token")
        for name in MANAGED_STORAGE_ENV:
            monkeypatch.delenv(name, raising=False)

        from publisher_v2.config.source import OrchestratorConfigSource

        # Should NOT raise ConfigurationError
        source = OrchestratorConfigSource()
        assert source.is_orchestrated()


# AC22: Standalone STORAGE_PROVIDER=managed
class TestStandaloneManagedProvider:
    def test_managed_env_builds_config(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # #97 stage 4: env-only configuration (INI removed)
        monkeypatch.setenv("PUBLISHERS", "[]")
        monkeypatch.setenv("OPENAI_SETTINGS", "{}")
        monkeypatch.setenv("STORAGE_PROVIDER", "managed")
        monkeypatch.setenv("STORAGE_PATHS", '{"root": "/managed/images", "archive": "/managed/archive"}')
        monkeypatch.setenv("R2_ACCESS_KEY_ID", "AKID")
        monkeypatch.setenv("R2_SECRET_ACCESS_KEY", "SECRET")
        monkeypatch.setenv("R2_ENDPOINT_URL", "https://r2.example.com")
        monkeypatch.setenv("R2_BUCKET_NAME", "bucket")
        monkeypatch.setenv("R2_REGION", "auto")
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test-key-for-testing")

        from publisher_v2.config.loader import load_application_config

        cfg = load_application_config()
        assert cfg.managed is not None
        assert cfg.managed.access_key_id == "AKID"
        assert cfg.managed.bucket == "bucket"
        assert cfg.storage_paths.image_folder == "/managed/images"


# AC24: ManagedStorageCredentials model
class TestManagedStorageCredentials:
    def test_credential_model_parses(self) -> None:
        from publisher_v2.config.credentials import ManagedStorageCredentials

        creds = ManagedStorageCredentials(
            provider="managed",
            version="abc123",
            access_key_id="AKID",
            secret_access_key="SECRET",
            endpoint_url="https://r2.example.com",
            bucket="publisher-media",
            region="auto",
        )
        assert creds.provider == "managed"
        assert creds.access_key_id == "AKID"


# --- PUB-056: managed storage is the only provider ------------------------------------------------

_REQUIRED_R2_VARIABLES = ("R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_ENDPOINT_URL", "R2_BUCKET_NAME")


@pytest.fixture
def managed_standalone_env(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """A complete standalone environment with ``STORAGE_PROVIDER`` unset; returns the ``R2_*`` values.

    Each value is distinct, so an error message that shows one is caught. A leftover set of
    ``DROPBOX_*`` variables is present and must never select anything.
    """
    r2 = {
        "R2_ACCESS_KEY_ID": "zq-access-key",
        "R2_SECRET_ACCESS_KEY": "zq-hidden-value",  # pragma: allowlist secret
        "R2_ENDPOINT_URL": "https://zq-endpoint.invalid",
        "R2_BUCKET_NAME": "zq-bucket",
    }
    env = {
        **r2,
        "STORAGE_PATHS": '{"root": "/Photos"}',
        "PUBLISHERS": "[]",
        "OPENAI_SETTINGS": "{}",
        "OPENAI_API_KEY": "sk-test-key-for-testing",  # pragma: allowlist secret
        "DROPBOX_APP_KEY": "leftover",
        "DROPBOX_APP_SECRET": "leftover",  # pragma: allowlist secret
        "DROPBOX_REFRESH_TOKEN": "leftover",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("STORAGE_PROVIDER", raising=False)
    monkeypatch.delenv("R2_REGION", raising=False)
    return r2


@pytest.mark.parametrize("provider", ["dropbox", "r2", "managedd"])
def test_pub056_unknown_storage_provider_is_rejected(
    monkeypatch: pytest.MonkeyPatch, managed_standalone_env: dict[str, str], provider: str
) -> None:
    """AC2: any ``STORAGE_PROVIDER`` other than ``managed`` is a ``ConfigurationError`` naming the value."""
    from publisher_v2.config.loader import load_application_config

    monkeypatch.setenv("STORAGE_PROVIDER", provider)

    with pytest.raises(ConfigurationError) as info:
        load_application_config()

    message = str(info.value)
    # A whole word: "managed" as the accepted value must not pass for "managedd", nor R2_* for "r2".
    assert re.search(rf"(?<!\w){provider}(?!\w)", message), message
    assert not [value for value in managed_standalone_env.values() if value in message], message


@pytest.mark.parametrize(
    "provider",
    [
        pytest.param(None, id="unset"),
        pytest.param("", id="empty"),
        pytest.param("  ", id="blank"),
        pytest.param(" Managed ", id="trimmed_and_case_folded"),
    ],
)
def test_pub056_default_storage_provider_is_managed(
    monkeypatch: pytest.MonkeyPatch, managed_standalone_env: dict[str, str], provider: str | None
) -> None:
    """AC2a: no provider named means managed storage, built from the ``R2_*`` variables."""
    from publisher_v2.config.loader import load_application_config

    if provider is not None:
        monkeypatch.setenv("STORAGE_PROVIDER", provider)

    managed = load_application_config().managed

    assert managed is not None
    assert (managed.access_key_id, managed.secret_access_key, managed.endpoint_url, managed.bucket) == tuple(
        managed_standalone_env[name] for name in _REQUIRED_R2_VARIABLES
    )


@pytest.mark.parametrize("missing", _REQUIRED_R2_VARIABLES)
def test_pub056_missing_r2_variable_is_named(
    monkeypatch: pytest.MonkeyPatch, managed_standalone_env: dict[str, str], missing: str
) -> None:
    """AC2a: a missing ``R2_*`` variable is named, and no other variable's value is shown."""
    from publisher_v2.config.loader import load_application_config

    monkeypatch.delenv(missing)

    with pytest.raises(ConfigurationError) as info:
        load_application_config()

    message = str(info.value)
    assert missing in message
    assert not [value for value in managed_standalone_env.values() if value in message], message


def test_pub056_application_config_requires_managed() -> None:
    """AC2: ``managed`` is a required section, and ``None`` does not count as one."""
    sections = {
        "storage_paths": StoragePathConfig(image_folder="/Photos"),
        "openai": OpenAIConfig(api_key="sk-test"),
        "platforms": PlatformsConfig(),
        "content": ContentConfig(),
    }

    for managed in ({}, {"managed": None}):
        with pytest.raises(ValidationError) as info:
            ApplicationConfig(**sections, **managed)
        assert [error["loc"] for error in info.value.errors(include_input=False)] == [("managed",)]
