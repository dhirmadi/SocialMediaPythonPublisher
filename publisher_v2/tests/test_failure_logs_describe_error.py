"""Failure logs record an error's class, HTTP status and API code through ``describe_error``.

Each test raises an error whose message, ``args`` and ``repr`` carry the marker ``ZQXEXCMESSAGE``
and checks that the marker appears in no captured log record and in neither stdout nor stderr,
while the surrounding behaviour (levels, event names, fallbacks, return values) stays as it was.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import sys
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from botocore.exceptions import ClientError
from caption_pipeline_fakes import MANAGED_STORAGE_ENV
from json_lines import configured_root, events

from publisher_v2.utils.logging import describe_error

MARKER = "ZQXEXCMESSAGE"


class _UpstreamError(Exception):
    """An upstream-style error with ``status_code`` and ``code``; its message carries the marker."""

    def __init__(self, status_code: int | None = None, code: str | None = None) -> None:
        super().__init__(f"upstream said {MARKER}")
        self.status_code = status_code
        self.code = code


def _payload(rec: logging.LogRecord) -> dict[str, Any]:
    try:
        payload = json.loads(rec.getMessage())
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _records(caplog: pytest.LogCaptureFixture, event: str) -> list[tuple[logging.LogRecord, dict[str, Any]]]:
    """``(record, payload)`` for each ``log_json`` record whose message is ``event``."""
    return [(rec, _payload(rec)) for rec in caplog.records if _payload(rec).get("message") == event]


def _assert_marker_absent(caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]) -> None:
    for record in caplog.records:
        assert MARKER not in record.getMessage(), record.getMessage()
        assert MARKER not in repr(record.args)
    assert MARKER not in caplog.text
    captured = capsys.readouterr()
    assert MARKER not in captured.out
    assert MARKER not in captured.err


# ---------------------------------------------------------------------------------------------
# Condense pass
# ---------------------------------------------------------------------------------------------


def _generator():
    from publisher_v2.config.schema import OpenAIConfig
    from publisher_v2.services.ai import CaptionGeneratorOpenAI

    return CaptionGeneratorOpenAI(
        OpenAIConfig(
            api_key="sk" + "-test",  # pragma: allowlist secret
            vision_model="gpt-4o",
            caption_model="gpt-4o-mini",
        )
    )


def _email_spec():
    from publisher_v2.core.models import CaptionSpec

    return CaptionSpec(platform="email", style="one sentence", hashtags="", max_length=240)


def _overlong(n: int) -> str:
    """``n`` characters with no sentence boundary or trailing space."""
    unit = "ropexxx"
    return (unit * (n // len(unit) + 1))[:n]


def _condense_raising(error: BaseException) -> Callable[..., Any]:
    async def _raise(*_args: Any, **_kwargs: Any) -> str:
        raise error

    return _raise


async def _condense_hanging(*_args: Any, **_kwargs: Any) -> str:
    await asyncio.sleep(10)
    return "never"


async def test_condense_exception_logs_describe_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """A raising condense call is logged as class, status and code, once, at WARNING."""
    gen = _generator()
    monkeypatch.setattr(gen, "_condense_caption", _condense_raising(_UpstreamError(429, "rate_limit_exceeded")))
    caplog.set_level(logging.DEBUG)

    await gen._handle_overshoot(_overlong(300), _email_spec())

    records = _records(caplog, "caption_condense_failed")
    assert len(records) == 1, caplog.text
    rec, payload = records[0]
    assert rec.levelno == logging.WARNING
    assert payload["reason"] == "exception"
    assert payload["error"] == "_UpstreamError status=429 code=rate_limit_exceeded"
    _assert_marker_absent(caplog, capsys)


async def test_condense_timeout_logs_timeout_error_class(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """A condense call that outlives its timeout is logged as ``TimeoutError``."""
    gen = _generator()
    monkeypatch.setattr(gen, "_condense_caption", _condense_hanging)
    monkeypatch.setattr("publisher_v2.services.ai.CONDENSE_TIMEOUT_SECONDS", 0.01)
    caplog.set_level(logging.DEBUG)

    await gen._handle_overshoot(_overlong(300), _email_spec())

    records = _records(caplog, "caption_condense_failed")
    assert len(records) == 1, caplog.text
    _rec, payload = records[0]
    assert payload["reason"] == "exception"
    assert payload["error"] == "TimeoutError"
    _assert_marker_absent(caplog, capsys)


@pytest.mark.parametrize("failure", ["exception", "timeout"])
async def test_condense_exception_still_truncates_and_logs_truncated(
    failure: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """After a failed condense call the caption is still truncated to the limit and ``caption_truncated`` follows."""
    from publisher_v2.services.ai import smart_truncate

    gen = _generator()
    if failure == "exception":
        monkeypatch.setattr(gen, "_condense_caption", _condense_raising(_UpstreamError(429, "rate_limit_exceeded")))
    else:
        monkeypatch.setattr(gen, "_condense_caption", _condense_hanging)
        monkeypatch.setattr("publisher_v2.services.ai.CONDENSE_TIMEOUT_SECONDS", 0.01)
    caplog.set_level(logging.DEBUG)
    caption = _overlong(300)

    result = await gen._handle_overshoot(caption, _email_spec())

    assert result == smart_truncate(caption, 240)
    assert len(result) <= 240
    wanted = ("caption_condense_failed", "caption_truncated")
    order = [p["message"] for r in caplog.records for p in [_payload(r)] if p.get("message") in wanted]
    assert order == ["caption_condense_failed", "caption_truncated"]
    ((_rec, truncated),) = _records(caplog, "caption_truncated")
    assert truncated["truncated_length"] == len(result)
    assert MARKER not in json.dumps(truncated)


async def test_condense_overshoot_logs_length_without_error_field(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """A condense result still over the limit logs ``reason=overshoot`` with its length and no ``error`` field."""
    gen = _generator()
    still_over = _overlong(280)

    async def _still_over(*_args: Any, **_kwargs: Any) -> str:
        return still_over

    monkeypatch.setattr(gen, "_condense_caption", _still_over)
    caplog.set_level(logging.DEBUG)

    await gen._handle_overshoot(_overlong(300), _email_spec())

    records = _records(caplog, "caption_condense_failed")
    assert len(records) == 1, caplog.text
    rec, payload = records[0]
    assert rec.levelno == logging.WARNING
    assert payload["reason"] == "overshoot"
    assert isinstance(payload["condensed_length"], int)
    assert payload["condensed_length"] > 240
    assert "error" not in payload
    _assert_marker_absent(caplog, capsys)


# ---------------------------------------------------------------------------------------------
# Web analyse path
# ---------------------------------------------------------------------------------------------


async def test_web_caption_error_logs_describe_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """A failing caption call in web analyse logs ``describe_error`` with image and correlation id unchanged."""
    from publisher_v2.core.exceptions import AIServiceError
    from publisher_v2.core.models import ImageAnalysis

    monkeypatch.setenv("STORAGE_PATHS", '{"root": "/Photos", "archive": "archive"}')
    monkeypatch.setenv("PUBLISHERS", "[]")
    monkeypatch.setenv("OPENAI_SETTINGS", "{}")
    for key, value in MANAGED_STORAGE_ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("OPENAI_API_KEY", "sk" + "-test")

    error = AIServiceError(f"caption call failed {MARKER}")
    error.__cause__ = _UpstreamError(429, "rate_limit_exceeded")

    with patch("publisher_v2.services.managed_storage.boto3.client"):
        from publisher_v2.web.service import WebImageService

        service = WebImageService()
        service.storage.list_images_with_hashes = AsyncMock(return_value=[("test.jpg", "")])  # type: ignore[method-assign]
        service.storage.download_image = AsyncMock(return_value=b"image-bytes")  # type: ignore[method-assign]
        service.storage.get_temporary_link = AsyncMock(return_value="http://temp")  # type: ignore[method-assign]
        service.storage.download_sidecar_if_exists = AsyncMock(return_value=None)  # type: ignore[method-assign]
        analysis = ImageAnalysis(description="Test", mood="neutral", tags=["test"], nsfw=False, safety_labels=[])
        ai = service.ai_service
        ai.analyzer.analyze = AsyncMock(return_value=(analysis, None))  # type: ignore[method-assign, union-attr]
        ai.create_multi_caption_pair_from_analysis = AsyncMock(side_effect=error)  # type: ignore[method-assign, union-attr]
        ai.create_caption_pair_from_analysis = AsyncMock(side_effect=error)  # type: ignore[method-assign, union-attr]
        ai.create_caption_from_analysis = AsyncMock(return_value=("fallback caption", []))  # type: ignore[method-assign, union-attr]
        caplog.set_level(logging.DEBUG)

        result = await service.analyze_and_caption("test.jpg", correlation_id="cid-analyse")

    assert result.caption == "fallback caption"
    records = _records(caplog, "web_sd_caption_error")
    assert len(records) == 1, caplog.text
    rec, payload = records[0]
    assert rec.levelno == logging.ERROR
    assert payload["error"] == describe_error(error)
    assert payload["error"] == "_UpstreamError status=429 code=rate_limit_exceeded"
    assert payload["image"] == "test.jpg"
    assert payload["correlation_id"] == "cid-analyse"
    _assert_marker_absent(caplog, capsys)


# ---------------------------------------------------------------------------------------------
# raise_for_service_error
# ---------------------------------------------------------------------------------------------


def test_service_error_logs_describe_error_and_returns_500_ref(
    caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """An unmapped service error logs ``describe_error`` plus type, correlation id and timing; the reply is a 500 ref."""
    from fastapi import HTTPException
    from fastapi.responses import Response

    from publisher_v2.utils.logging import now_monotonic
    from publisher_v2.web.app import RequestTelemetry, raise_for_service_error

    error = RuntimeError(f"service call failed {MARKER}")
    error.__cause__ = _UpstreamError(429, "rate_limit_exceeded")
    response = Response()
    telemetry = RequestTelemetry(correlation_id="cid-route", start_time=now_monotonic())
    _handler, stream = configured_root(logging.DEBUG)
    # ``setup_logging`` replaced the root handlers; caplog still supplies the records checked below.
    logging.getLogger().addHandler(caplog.handler)

    with pytest.raises(HTTPException) as raised:
        raise_for_service_error(error, "analyze", response, telemetry)

    assert raised.value.status_code == 500
    assert raised.value.detail == "Internal error (ref cid-route)"
    assert response.headers["X-Correlation-ID"] == "cid-route"
    records = _records(caplog, "analyze_error")
    assert len(records) == 1, caplog.text
    rec, payload = records[0]
    assert rec.levelno == logging.ERROR
    assert payload["error"] == describe_error(error)
    assert payload["error"] == "_UpstreamError status=429 code=rate_limit_exceeded"
    assert payload["error_type"] == "RuntimeError"
    assert payload["correlation_id"] == "cid-route"
    assert isinstance(payload["analyze_ms"], int)
    # The record carries ``exc_info``, which caplog's own formatter prints with the message. The line
    # that counts is the configured handler's, so that output is checked instead of ``caplog.text``.
    output = stream.getvalue()
    assert MARKER not in output
    [line] = events(output, "analyze_error")
    assert {"RuntimeError", "_UpstreamError status=429 code=rate_limit_exceeded"} <= set(line["traceback"].splitlines())
    for record in caplog.records:
        assert MARKER not in record.getMessage()
        assert MARKER not in repr(record.args)
    captured = capsys.readouterr()
    assert MARKER not in captured.out
    assert MARKER not in captured.err


def test_service_error_not_found_message_does_not_choose_the_status(
    caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """A service error whose message says "not found" is a 500 like any other, logged without its message.

    PUB-110 AC5 changed this test: the status follows the type of the exception. It used to pin a 404
    that was read from the message and was not logged at all.
    """
    from fastapi import HTTPException
    from fastapi.responses import Response

    from publisher_v2.utils.logging import now_monotonic
    from publisher_v2.web.app import RequestTelemetry, raise_for_service_error

    telemetry = RequestTelemetry(correlation_id="cid-404", start_time=now_monotonic())
    _handler, stream = configured_root(logging.DEBUG)
    logging.getLogger().addHandler(caplog.handler)

    for message in (f"path/not_found {MARKER}", f"Image Not Found {MARKER}"):
        with pytest.raises(HTTPException) as raised:
            raise_for_service_error(RuntimeError(message), "analyze", Response(), telemetry)
        assert raised.value.status_code == 500
        assert "cid-404" in raised.value.detail
        assert MARKER not in raised.value.detail

    lines = _records(caplog, "analyze_error")
    assert [payload["correlation_id"] for _record, payload in lines] == ["cid-404", "cid-404"]
    assert all(record.levelno == logging.ERROR for record, _payload in lines)
    # As above: the configured handler's output counts, caplog's own formatter prints the message.
    captured = capsys.readouterr()
    assert MARKER not in stream.getvalue() + captured.out + captured.err
    assert not any(MARKER in record.getMessage() for record in caplog.records)


# ---------------------------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------------------------


async def test_cli_storage_error_logs_describe_error_and_exits_1(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """With preview off, a storage failure in the CLI logs ``describe_error`` and exits 1."""
    from publisher_v2.app import main_async
    from publisher_v2.core.exceptions import StorageError

    error = StorageError(f"storage call failed {MARKER}")
    error.__cause__ = _UpstreamError(403, "AccessDenied")

    cfg = SimpleNamespace(
        content=SimpleNamespace(debug=False),
        features=SimpleNamespace(analyze_caption_enabled=True, publish_enabled=True),
        openai=SimpleNamespace(vision_model="gpt-4o", caption_model="gpt-4o-mini"),
    )
    ai_service = MagicMock()
    ai_service.aclose = AsyncMock()
    orchestrator = MagicMock()
    orchestrator.execute = AsyncMock(side_effect=error)

    monkeypatch.setattr(sys, "argv", ["app.py"])
    monkeypatch.setattr("publisher_v2.app.setup_logging", lambda *_a, **_k: None)
    monkeypatch.setattr("publisher_v2.app.load_application_config", lambda *_a: cfg)
    monkeypatch.setattr("publisher_v2.app.create_storage", lambda _cfg, **_kw: MagicMock())
    monkeypatch.setattr("publisher_v2.app.VisionAnalyzerOpenAI", lambda _cfg: MagicMock())
    monkeypatch.setattr("publisher_v2.app.CaptionGeneratorOpenAI", lambda _cfg: MagicMock())
    monkeypatch.setattr("publisher_v2.app.AIService", lambda *_a, **_kw: ai_service)
    monkeypatch.setattr("publisher_v2.app.build_publishers", lambda _cfg: [])
    monkeypatch.setattr("publisher_v2.app.WorkflowOrchestrator", lambda *_a, **_kw: orchestrator)
    caplog.set_level(logging.DEBUG)

    exit_code = await main_async()

    assert exit_code == 1
    assert orchestrator.execute.await_args.kwargs["preview_mode"] is False
    records = _records(caplog, "storage_error")
    assert len(records) == 1, caplog.text
    rec, payload = records[0]
    assert rec.levelno == logging.ERROR
    assert payload["error"] == describe_error(error)
    assert payload["error"] == "_UpstreamError status=403 code=AccessDenied"
    _assert_marker_absent(caplog, capsys)


# ---------------------------------------------------------------------------------------------
# Storage-ops meter
# ---------------------------------------------------------------------------------------------


async def test_storage_ops_flush_failure_logs_describe_error(
    caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """A failed usage post logs ``describe_error`` with its other fields unchanged; flush still does not raise."""
    from publisher_v2.services.storage_ops_meter import StorageOpsMeter

    error = _UpstreamError(502, "bad_gateway")
    client = MagicMock()
    client.post_usage = AsyncMock(side_effect=error)
    storage = MagicMock()
    storage.drain_ops_count = MagicMock(return_value=10)
    meter = StorageOpsMeter(client=client, tenant_id="tenant-A", storage=storage)
    caplog.set_level(logging.DEBUG)

    assert await meter.flush() is None
    for _ in range(20):  # let the background drain pass finish
        await asyncio.sleep(0)

    client.post_usage.assert_awaited_once()

    records = _records(caplog, "storage_ops_metering_failed")
    assert len(records) == 1, caplog.text
    rec, payload = records[0]
    assert rec.levelno == logging.WARNING
    assert payload["error"] == describe_error(error)
    assert payload["error"] == "_UpstreamError status=502 code=bad_gateway"
    assert payload["metric"] == "storage_ops_requests"
    assert payload["quantity"] == 10
    assert payload["tenant_id"] == "tenant-A"
    _assert_marker_absent(caplog, capsys)


# ---------------------------------------------------------------------------------------------
# Static config
# ---------------------------------------------------------------------------------------------


def test_static_config_parse_failure_logs_error_type_only(
    tmp_path: Any, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """An unparsable static config file logs its path and error class, and no ``error`` field."""
    import yaml

    from publisher_v2.config.static_loader import load_static_config

    broken = f"key: [{MARKER}\n  other: {{{MARKER}\n"
    try:
        yaml.safe_load(broken)
    except yaml.YAMLError as exc:
        expected_type = type(exc).__name__
    else:  # pragma: no cover - the fixture text must not parse
        pytest.fail("fixture YAML parsed")
    (tmp_path / "ai_prompts.yaml").write_text(broken, encoding="utf-8")
    caplog.set_level(logging.DEBUG)

    load_static_config(str(tmp_path))

    failures = [r for r in caplog.records if "Failed to load static config file" in r.getMessage()]
    assert len(failures) == 1, caplog.text
    assert failures[0].levelno == logging.WARNING
    payload = json.loads(failures[0].getMessage())
    assert payload["message"] == "Failed to load static config file"
    assert payload["error_type"] == expected_type
    assert "error" not in payload
    assert payload["path"] == str(tmp_path / "ai_prompts.yaml")
    for rec in caplog.records:
        assert MARKER not in repr(vars(rec))
    _assert_marker_absent(caplog, capsys)


# ---------------------------------------------------------------------------------------------
# Credential resolution
# ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("platform", "ref_key", "payload", "event"),
    [
        pytest.param(
            "email",
            "smtp",
            {"provider": "smtp", "version": "1", "password": [MARKER]},
            "email_credential_unexpected_error",
            id="email",
        ),
        pytest.param(
            "telegram",
            "telegram",
            {"provider": "telegram", "version": "1", "bot_token": [MARKER]},
            "telegram_credential_unexpected_error",
            id="telegram",
        ),
    ],
)
async def test_credential_unexpected_error_logs_describe_error(
    platform: str,
    ref_key: str,
    payload: dict[str, Any],
    event: str,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A malformed credential payload logs ``describe_error`` of the validation error and leaves the platform enabled."""
    from pydantic import ValidationError

    from publisher_v2.config.credentials import SMTPCredentials, TelegramCredentials
    from publisher_v2.web.service import WebImageService

    model = SMTPCredentials if platform == "email" else TelegramCredentials
    try:
        model.model_validate(payload)
    except ValidationError as exc:
        expected = describe_error(exc)
    else:  # pragma: no cover - the payload must not validate
        pytest.fail("payload validated")

    svc = WebImageService.__new__(WebImageService)
    svc.logger = logging.getLogger("publisher_v2.web")
    svc._runtime = SimpleNamespace(host="tenant.example.test", tenant="tenant", credentials_refs={ref_key: "ref-1"})
    svc._config_source = SimpleNamespace(get_credentials=AsyncMock(return_value=payload))
    svc.config = SimpleNamespace(
        platforms=SimpleNamespace(email_enabled=True, telegram_enabled=True),
        email=SimpleNamespace(password=None),
        telegram=SimpleNamespace(bot_token=None),
    )
    caplog.set_level(logging.DEBUG)

    if platform == "email":
        await svc._ensure_email_publisher()
        assert svc.config.platforms.email_enabled is True
    else:
        await svc._ensure_telegram_publisher()
        assert svc.config.platforms.telegram_enabled is True

    records = _records(caplog, event)
    assert len(records) == 1, caplog.text
    rec, logged = records[0]
    assert rec.levelno == logging.ERROR
    assert logged["host"] == "tenant.example.test"
    assert logged["error"] == expected
    assert logged["error"] == "ValidationError"
    _assert_marker_absent(caplog, capsys)


# ---------------------------------------------------------------------------------------------
# Storage error codes
# ---------------------------------------------------------------------------------------------


def _managed_config():
    from publisher_v2.config.schema import ManagedStorageConfig

    return ManagedStorageConfig(
        access_key_id="test-access-id",
        secret_access_key="test-access-value",  # pragma: allowlist secret
        endpoint_url="https://test.r2.example",
        bucket="test-bucket",
        region="auto",
    )


def _client_error(code: str, operation: str, status: int = 403) -> ClientError:
    return ClientError(
        {"Error": {"Code": code, "Message": f"m {MARKER}"}, "ResponseMetadata": {"HTTPStatusCode": status}},
        operation,
    )


def _head_storage(error: ClientError):
    from publisher_v2.services.managed_storage import ManagedStorage

    client = MagicMock()
    client.head_object.side_effect = error
    with patch("publisher_v2.services.managed_storage.boto3") as boto:
        boto.client.return_value = client
        return ManagedStorage(_managed_config())


async def test_head_object_unusual_code_logs_unrecognised(
    caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """A head failure whose code is not a plain token logs ``code=unrecognised``."""
    storage = _head_storage(_client_error(f"{MARKER} x", "HeadObject"))
    caplog.set_level(logging.DEBUG)

    assert await storage.head_object("folder/a.jpg") is None

    records = _records(caplog, "head_object_failed")
    assert len(records) == 1, caplog.text
    rec, payload = records[0]
    assert rec.levelno == logging.WARNING
    assert payload["code"] == "unrecognised"
    _assert_marker_absent(caplog, capsys)


@pytest.mark.parametrize(
    ("code", "logged"),
    [
        pytest.param("AccessDenied", "AccessDenied", id="token"),
        pytest.param("", "unknown", id="empty_is_unknown"),
        pytest.param("NoSuchKey", None, id="missing_is_quiet"),
    ],
)
async def test_head_object_failure_keeps_token_and_fallback_codes(
    code: str, logged: str | None, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """A token code is logged as-is, an empty one as ``unknown``, and a missing object stays quiet."""
    storage = _head_storage(_client_error(code, "HeadObject"))
    caplog.set_level(logging.DEBUG)

    assert await storage.head_object("folder/a.jpg") is None

    records = _records(caplog, "head_object_failed")
    if logged is None:
        assert records == []
    else:
        assert len(records) == 1, caplog.text
        assert records[0][1]["code"] == logged
    _assert_marker_absent(caplog, capsys)


class _ThumbnailS3:
    """boto3 S3 stand-in: serves one original; every GET of a stored thumbnail raises ``store_error``."""

    def __init__(self, original_key: str, body: bytes, store_error: ClientError) -> None:
        import hashlib

        self.original_key = original_key
        self.body = body
        self.etag = hashlib.md5(body, usedforsecurity=False).hexdigest()
        self.store_error = store_error

    def head_object(self, **kwargs: Any) -> dict[str, Any]:
        return {"ETag": f'"{self.etag}"', "ContentLength": len(self.body), "LastModified": None}

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        if kwargs["Key"] == self.original_key:
            return {"Body": io.BytesIO(self.body), "ETag": f'"{self.etag}"', "ContentLength": len(self.body)}
        raise self.store_error

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        return {}

    def close(self) -> None:
        return None


async def _read_thumbnail_with_store_error(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    from PIL import Image

    from publisher_v2.config.runtime_settings import RuntimeSettings
    from publisher_v2.services import managed_storage
    from publisher_v2.services.managed_storage import ManagedStorage
    from publisher_v2.services.storage_protocol import ThumbnailSize

    monkeypatch.setattr(managed_storage, "_RENDER_GATE", None)
    monkeypatch.setattr(managed_storage, "_managed_wait", lambda _state: 0.0)
    buf = io.BytesIO()
    with Image.new("RGB", (400, 300), color="red") as img:
        img.save(buf, format="PNG")
    s3 = _ThumbnailS3("Photos/img.jpg", buf.getvalue(), _client_error(code, "GetObject", status=503))
    with patch("publisher_v2.services.managed_storage.boto3") as boto:
        boto.client = MagicMock(return_value=s3)
        storage = ManagedStorage(_managed_config(), settings=RuntimeSettings())

    data, _etag = await storage.get_thumbnail_with_etag(
        "/Photos", "img.jpg", size=ThumbnailSize.W256H256, version=s3.etag
    )
    assert data, "the thumbnail is still rendered after a store read failure"


async def test_thumbnail_store_unusual_code_logs_unrecognised(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """A stored-thumbnail read failure with a non-token code logs ``code=unrecognised`` and the cause class."""
    caplog.set_level(logging.DEBUG)

    await _read_thumbnail_with_store_error(monkeypatch, f"{MARKER} x")

    records = [r for r in _records(caplog, "thumbnail_store_error") if r[1].get("op") == "read"]
    assert len(records) == 1, caplog.text
    rec, payload = records[0]
    assert rec.levelno == logging.WARNING
    assert payload["code"] == "unrecognised"
    assert payload["error"] == "ClientError"
    _assert_marker_absent(caplog, capsys)


async def test_thumbnail_store_error_keeps_token_code(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """A stored-thumbnail read failure with a token code logs that code."""
    caplog.set_level(logging.DEBUG)

    await _read_thumbnail_with_store_error(monkeypatch, "SlowDown")

    records = [r for r in _records(caplog, "thumbnail_store_error") if r[1].get("op") == "read"]
    assert len(records) == 1, caplog.text
    _rec, payload = records[0]
    assert payload["code"] == "SlowDown"
    assert payload["error"] == "ClientError"
    _assert_marker_absent(caplog, capsys)
