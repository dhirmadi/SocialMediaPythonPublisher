"""A failed publish logs the error's class description; the result keeps the cleaned-up text.

The Telegram bot and the SMTP client raise an error whose message carries ``ZQXLOGMARK``. The
``publisher_publish`` record names the class only, while ``PublishResult.error`` keeps the
``sanitize_publisher_error`` text the admin UI shows. When the post may have been delivered, the
result carries a fixed text instead (PUB-109).
"""

from __future__ import annotations

import json
import logging
import smtplib
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from telegram.error import BadRequest

from publisher_v2.config.schema import EmailConfig, TelegramConfig
from publisher_v2.core.models import PublishResult
from publisher_v2.services.publishers._sanitize import sanitize_publisher_error
from publisher_v2.services.publishers.email import EmailPublisher
from publisher_v2.services.publishers.telegram import TelegramPublisher

MARKER = "ZQXLOGMARK"

Publish = Callable[[pytest.MonkeyPatch, Path, Exception], Awaitable[PublishResult]]


async def _publish_telegram(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, error: Exception) -> PublishResult:
    class _Bot:
        async def send_photo(self, **_kwargs: Any) -> None:
            raise error

        async def shutdown(self) -> None:
            return None

    monkeypatch.setattr("publisher_v2.services.publishers.telegram.telegram.Bot", lambda **_kwargs: _Bot())
    image = tmp_path / "image.jpg"
    image.write_bytes(b"img")
    publisher = TelegramPublisher(TelegramConfig(bot_token="v1", channel_id="channel"), enabled=True)
    return await publisher.publish(str(image), "caption")


async def _publish_email(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, error: Exception) -> PublishResult:
    class _SMTP:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            return None

        def __enter__(self) -> _SMTP:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def starttls(self, context=None) -> None:
            return None

        def login(self, _user: str, _pwd: str) -> None:
            return None

        def sendmail(self, *_args: Any) -> None:
            raise error

    monkeypatch.setattr("publisher_v2.services.publishers.email.smtplib.SMTP", _SMTP)
    image = tmp_path / "image.jpg"
    with Image.new("RGB", (4, 4), color="red") as img:
        img.save(image)
    config = EmailConfig(
        sender="sender@example.com",
        recipient="upload@example.com",
        password="v1",  # pragma: allowlist secret
    )
    publisher = EmailPublisher(config, enabled=True)
    return await publisher.publish(str(image), "caption")


def _payload(record: logging.LogRecord) -> dict[str, Any]:
    try:
        payload = json.loads(record.getMessage())
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _assert_logged_by_class(caplog: pytest.LogCaptureFixture, error: Exception) -> None:
    publish_records = [_payload(r) for r in caplog.records if _payload(r).get("message") == "publisher_publish"]
    assert len(publish_records) == 1, caplog.text
    assert publish_records[0]["success"] is False
    assert publish_records[0]["error"] == type(error).__name__
    for record in caplog.records:
        assert MARKER not in record.getMessage()


@pytest.mark.parametrize(
    ("publish", "error"),
    [
        pytest.param(_publish_telegram, BadRequest(MARKER), id="telegram"),
        pytest.param(_publish_email, smtplib.SMTPDataError(550, MARKER), id="email"),
    ],
)
async def test_publisher_failure_log_uses_class_description(
    publish: Publish,
    error: Exception,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The ``publisher_publish`` record's ``error`` is the class name; the result text is unchanged.

    The errors are refusals: since PUB-109 only a certain failure keeps its text in the result.
    """
    caplog.set_level(logging.INFO)

    result = await publish(monkeypatch, tmp_path, error)

    _assert_logged_by_class(caplog, error)
    assert result.success is False
    assert MARKER in (result.error or "")
    assert result.error == sanitize_publisher_error(error)


@pytest.mark.parametrize(
    "publish",
    [pytest.param(_publish_telegram, id="telegram"), pytest.param(_publish_email, id="email")],
)
async def test_unconfirmed_delivery_log_uses_class_description(
    publish: Publish,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """PUB-109: an unexpected error while sending logs its class; the result has the fixed text."""
    caplog.set_level(logging.INFO)
    error = RuntimeError(MARKER)

    result = await publish(monkeypatch, tmp_path, error)

    _assert_logged_by_class(caplog, error)
    assert result.success is False
    assert result.error == "delivery unconfirmed: check the platform before reposting"
