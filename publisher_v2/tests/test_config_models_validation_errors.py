"""Config and runtime models keep their input out of validation error text.

Every pydantic model in the config package sets ``hide_input_in_errors``, so ``str`` and
``repr`` of a ``ValidationError`` name the field and the problem but not the value. Values
carry the marker ``ZQXLOGMARK``.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

# Joined at runtime so repository scanners do not read fixtures as live values.
FAKE_VALUE = "v1" + "ZQX"

MARKER = "ZQXLOGMARK"
MODEL_MODULES = (
    "publisher_v2.config.credentials",
    "publisher_v2.config.schema",
    "publisher_v2.config.orchestrator_models",
)


def _models() -> Iterator[type[BaseModel]]:
    """Every ``BaseModel`` subclass defined (not imported) in the config model modules."""
    for module_name in MODEL_MODULES:
        module = importlib.import_module(module_name)
        for obj in vars(module).values():
            if isinstance(obj, type) and issubclass(obj, BaseModel) and obj.__module__ == module_name:
                yield obj


def test_config_models_hide_input_in_errors() -> None:
    """Each model's config sets ``hide_input_in_errors``."""
    models = list(_models())
    assert len(models) >= 10, [m.__name__ for m in models]

    missing = [
        f"{m.__module__}.{m.__qualname__}" for m in models if m.model_config.get("hide_input_in_errors") is not True
    ]

    assert missing == []


def _openai_config() -> Any:
    from publisher_v2.config.schema import OpenAIConfig

    return OpenAIConfig(api_key="xx-" + MARKER + "a" * 40)  # pragma: allowlist secret


def _payload(model_name: str, **fields: Any) -> Callable[[], Any]:
    def _build() -> Any:
        from publisher_v2.config import credentials

        return getattr(credentials, model_name).model_validate(fields)

    return _build


_WRONG = {"v": MARKER}

INVALID_CASES = [
    pytest.param(_openai_config, id="openai_config"),
    pytest.param(_payload("DropboxCredentials", provider="dropbox", version="1", refresh_token=_WRONG), id="dropbox"),
    pytest.param(_payload("OpenAICredentials", provider="openai", version="1", api_key=_WRONG), id="openai"),
    pytest.param(_payload("TelegramCredentials", provider="telegram", version="1", bot_token=_WRONG), id="telegram"),
    pytest.param(_payload("SMTPCredentials", provider="smtp", version="1", password=_WRONG), id="smtp"),
    pytest.param(
        _payload(
            "ManagedStorageCredentials",
            provider="managed",
            version="1",
            access_key_id="AKIDEXAMPLEVALUE",
            secret_access_key=_WRONG,
            endpoint_url="https://example.invalid",
            bucket="bucket",
        ),
        id="storage",
    ),
]


@pytest.mark.parametrize("build", INVALID_CASES)
def test_config_model_validation_error_omits_input(build: Callable[[], Any]) -> None:
    """``str`` and ``repr`` of the validation error do not contain the rejected value."""
    with pytest.raises(ValidationError) as info:
        build()

    assert MARKER not in str(info.value)
    assert MARKER not in repr(info.value)


VALID_CASES = [
    pytest.param(
        "DropboxCredentials",
        {"provider": "dropbox", "version": "1", "refresh_token": FAKE_VALUE},  # pragma: allowlist secret
        id="dropbox",
    ),
    pytest.param(
        "OpenAICredentials",
        {"provider": "openai", "version": "1", "api_key": FAKE_VALUE},  # pragma: allowlist secret
        id="openai",
    ),
    pytest.param(
        "TelegramCredentials",
        {"provider": "telegram", "version": "1", "bot_token": FAKE_VALUE},  # pragma: allowlist secret
        id="telegram",
    ),
    pytest.param(
        "SMTPCredentials",
        {"provider": "smtp", "version": "1", "password": FAKE_VALUE},  # pragma: allowlist secret
        id="smtp",
    ),
    pytest.param(
        "ManagedStorageCredentials",
        {
            "provider": "managed",
            "version": "1",
            "access_key_id": "AKIDEXAMPLEVALUE",
            "secret_access_key": FAKE_VALUE,  # pragma: allowlist secret
            "endpoint_url": "https://example.invalid",
            "bucket": "bucket",
        },
        id="storage",
    ),
]


@pytest.mark.parametrize(("model_name", "payload"), VALID_CASES)
def test_config_model_accepts_valid_payload_with_extra_key(model_name: str, payload: dict[str, Any]) -> None:
    """A valid payload validates and an extra key is kept."""
    from publisher_v2.config import credentials

    model = getattr(credentials, model_name).model_validate({**payload, "added_later": "kept"})

    assert model.model_extra == {"added_later": "kept"}
    assert model.version == "1"
