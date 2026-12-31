"""PUB-109: a Telegram publish ends as sent, certainly not sent, or possibly sent.

The network is faked below ``telegram``: the real ``Bot`` and ``HTTPXRequest`` run over an
``httpx.MockTransport``, so the errors and their causes are the ones the library raises. Rows the
library cannot be made to raise that way replace ``Bot.send_photo``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import warnings
from collections.abc import AsyncGenerator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import telegram
from telegram.error import (
    BadRequest,
    ChatMigrated,
    Conflict,
    Forbidden,
    InvalidToken,
    NetworkError,
    RetryAfter,
    TelegramError,
    TimedOut,
)
from telegram.warnings import PTBDeprecationWarning

from publisher_v2.config.runtime_settings import RuntimeSettings
from publisher_v2.config.schema import TelegramConfig
from publisher_v2.config.static_loader import ServiceLimitsConfig, get_static_config
from publisher_v2.core.models import PublishResult
from publisher_v2.services.publishers.telegram import TelegramPublisher

UNCONFIRMED = "delivery unconfirmed: check the platform before reposting"

# Shaped like a real token, built at runtime so no credential-looking literal sits in the source.
BOT_ID = "123456789"
KEY_PART = "ZQXKEY" + "a" * 29
# Part of every scripted error text; it must never reach a log line.
DETAIL = "ZQXDETAIL"

TIMEOUT_FIELDS = (
    "connect_timeout_seconds",
    "read_timeout_seconds",
    "write_timeout_seconds",
    "media_write_timeout_seconds",
    "pool_timeout_seconds",
)

_REAL_ASYNC_CLIENT = httpx.AsyncClient


class _TelegramApi:
    """The scripted Telegram server and every HTTP client that was opened to reach it."""

    def __init__(self) -> None:
        self.clients: list[httpx.AsyncClient] = []
        self.requests: list[httpx.Request] = []
        self.error: Exception | None = None
        self.reply: tuple[int, Any] = (
            200,
            {"ok": True, "result": {"message_id": 321, "date": 1, "chat": {"id": -100, "type": "channel"}}},
        )
        self.client_error: Exception | None = None
        self.close_error: Exception | None = None
        self.hang = False
        self.reached = asyncio.Event()

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.reached.set()
        if self.hang:
            await asyncio.Event().wait()
        if self.error is not None:
            raise self.error
        status, body = self.reply
        return httpx.Response(status, content=body if isinstance(body, bytes) else json.dumps(body).encode())

    def assert_closed(self) -> None:
        assert len(self.clients) == 1, f"expected one HTTP client per publish, {len(self.clients)} were opened"
        assert self.clients[0].is_closed, "the HTTP client was left open"


@pytest.fixture
async def api(monkeypatch: pytest.MonkeyPatch) -> AsyncGenerator[_TelegramApi]:
    fake = _TelegramApi()

    class _Client(_REAL_ASYNC_CLIENT):
        def __init__(self, **kwargs: Any) -> None:
            if fake.client_error is not None:
                raise fake.client_error
            super().__init__(**{**kwargs, "transport": httpx.MockTransport(fake.handle), "trust_env": False})
            fake.clients.append(self)

        async def aclose(self) -> None:
            await super().aclose()
            if fake.close_error is not None:
                raise fake.close_error

    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    yield fake
    for client in fake.clients:
        await _REAL_ASYNC_CLIENT.aclose(client)


@pytest.fixture
def image(tmp_path: Path) -> Path:
    path = tmp_path / "image.jpg"
    path.write_bytes(b"img")
    return path


async def _publish(image: Path) -> PublishResult:
    config = TelegramConfig(bot_token=f"{BOT_ID}:{KEY_PART}", channel_id="-100")
    return await TelegramPublisher(config, enabled=True).publish(str(image), "caption")


def _outcome(result: PublishResult) -> str:
    """``sent``, ``failed`` (certainly not delivered) or ``ambiguous`` (possibly delivered)."""
    assert hasattr(result, "ambiguous"), "PublishResult has no 'ambiguous' field"
    if result.success:
        assert result.ambiguous is False, "a success is never ambiguous"
        return "sent"
    return "ambiguous" if result.ambiguous else "failed"


def _assert_outcome(result: PublishResult, expected: str, caplog: pytest.LogCaptureFixture) -> None:
    assert _outcome(result) == expected, result
    if expected == "ambiguous":
        assert result.error == UNCONFIRMED
    elif expected == "failed":
        assert result.error, "a certain failure keeps its reason"
        assert result.error != UNCONFIRMED
    assert KEY_PART not in (result.error or ""), "the bot token is in the result"

    formatter = logging.Formatter()  # also renders a traceback, if one was logged
    # httpx logs its own request lines, which the app's log set-up masks; this is about our records.
    lines = [formatter.format(r) for r in caplog.records if r.name.startswith("publisher_v2")]
    for line in lines:
        assert KEY_PART not in line, "the bot token was logged"
        assert DETAIL not in line, f"exception text was logged: {line}"
    published = [json.loads(line) for line in lines if '"publisher_publish"' in line]
    assert [p["success"] for p in published] == [expected == "sent"], caplog.text


def _caused_by(error: Exception, cause: Exception) -> Exception:
    error.__cause__ = cause
    return error


def _during(error: Exception, context: Exception) -> Exception:
    """``error`` raised while handling ``context``, without ``raise ... from``."""
    error.__context__ = context
    return error


def _refusal(status: int, **parameters: int) -> tuple[int, dict[str, Any]]:
    return status, {"ok": False, "error_code": status, "description": DETAIL, "parameters": parameters}


# --- AC4 ------------------------------------------------------------------------------------------

# What the server or the transport does -> outcome.
_REPLIES: dict[str, tuple[str, tuple[int, Any]]] = {
    "bad-request": ("failed", _refusal(400)),
    "forbidden": ("failed", _refusal(403)),
    "invalid-token": ("failed", _refusal(401)),
    "retry-after": ("failed", _refusal(429, retry_after=30)),
    "chat-migrated": ("failed", _refusal(400, migrate_to_chat_id=-200)),
    "conflict": ("failed", _refusal(409)),
    "too-large": ("ambiguous", _refusal(413)),
    "server-error": ("ambiguous", _refusal(500)),
    "bad-gateway": ("ambiguous", _refusal(502)),
    "unreadable-reply": ("ambiguous", (200, b"<html>")),
    "incomplete-reply": ("ambiguous", (200, {"ok": True, "result": {"message_id": 321}})),
}

_TRANSPORT_ERRORS: dict[str, tuple[str, Exception]] = {
    "connect-timeout": ("failed", httpx.ConnectTimeout(DETAIL)),
    "pool-timeout": ("failed", httpx.PoolTimeout(DETAIL)),
    "connect-error": ("failed", httpx.ConnectError(DETAIL)),
    "invalid-url": ("failed", httpx.InvalidURL(DETAIL)),
    "unicode-error": ("failed", UnicodeEncodeError("idna", "é", 0, 1, DETAIL)),
    "read-timeout": ("ambiguous", httpx.ReadTimeout(DETAIL)),
    "write-timeout": ("ambiguous", httpx.WriteTimeout(DETAIL)),
    "read-error": ("ambiguous", httpx.ReadError(DETAIL)),
    "write-error": ("ambiguous", httpx.WriteError(DETAIL)),
    "server-disconnected": ("ambiguous", httpx.RemoteProtocolError(DETAIL)),
    "read-error-after-connect-error": (
        "ambiguous",
        _caused_by(httpx.ReadError(DETAIL), httpx.ConnectError(DETAIL)),
    ),
    "value-error": ("ambiguous", ValueError(DETAIL)),
    "unexpected-error": ("ambiguous", RuntimeError(DETAIL)),
}


def _flood_control() -> RetryAfter:
    """The library warns about its own future change of ``retry_after``, which the publisher never reads."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", PTBDeprecationWarning)
        return RetryAfter(30)


# Raised by ``send_photo`` itself. BadRequest and TimedOut are both NetworkError subclasses.
_SEND_PHOTO_ERRORS: dict[str, tuple[str, Exception]] = {
    "bad-request-caused-by-timeout": ("failed", _caused_by(BadRequest(DETAIL), httpx.ReadTimeout(DETAIL))),
    "bad-request": ("failed", BadRequest(DETAIL)),
    "forbidden": ("failed", Forbidden(DETAIL)),
    "invalid-token": ("failed", InvalidToken(DETAIL)),
    "retry-after": ("failed", _flood_control()),
    "chat-migrated": ("failed", ChatMigrated(-200)),
    "conflict": ("failed", Conflict(DETAIL)),
    "timed-out-while-connecting": ("failed", _caused_by(TimedOut(DETAIL), httpx.ConnectTimeout(DETAIL))),
    "timed-out-without-cause": ("ambiguous", TimedOut(DETAIL)),
    "network-error-without-cause": ("ambiguous", NetworkError(DETAIL)),
    "network-error-with-context-only": ("ambiguous", _during(NetworkError(DETAIL), httpx.ConnectError(DETAIL))),
    "other-telegram-error": ("ambiguous", TelegramError(DETAIL)),
    "unexpected-error": ("ambiguous", RuntimeError(DETAIL)),
}


@pytest.mark.filterwarnings("ignore:Deprecated since version v22.2:telegram.warnings.PTBDeprecationWarning")
@pytest.mark.parametrize(
    ("source", "name"),
    [
        *(("reply", name) for name in _REPLIES),
        *(("transport", name) for name in _TRANSPORT_ERRORS),
        *(("send_photo", name) for name in _SEND_PHOTO_ERRORS),
    ],
)
async def test_pub109_telegram_classification(
    source: str,
    name: str,
    api: _TelegramApi,
    image: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC4: each error of ``send_photo`` maps to its row, and the photo is sent at most once."""
    caplog.set_level(logging.DEBUG)
    if source == "reply":
        expected, api.reply = _REPLIES[name]
    elif source == "transport":
        expected, api.error = _TRANSPORT_ERRORS[name]
    else:
        expected, error = _SEND_PHOTO_ERRORS[name]

        async def _raise(*_args: Any, **_kwargs: Any) -> None:
            raise error

        monkeypatch.setattr(telegram.Bot, "send_photo", _raise)

    result = await _publish(image)

    assert len(api.requests) == (0 if source == "send_photo" else 1)
    assert result.success is False
    _assert_outcome(result, expected, caplog)


def _break_client(api: _TelegramApi, _image: Path, _monkeypatch: pytest.MonkeyPatch) -> None:
    api.client_error = RuntimeError(f"{DETAIL} bot{BOT_ID}:{KEY_PART}")


def _break_bot(_api: _TelegramApi, _image: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _refuse(*_args: Any, **_kwargs: Any) -> None:
        raise InvalidToken(f"{DETAIL} bot{BOT_ID}:{KEY_PART}")

    monkeypatch.setattr("publisher_v2.services.publishers.telegram.telegram.Bot", _refuse)


def _remove_image(_api: _TelegramApi, image: Path, _monkeypatch: pytest.MonkeyPatch) -> None:
    image.unlink()


@pytest.mark.parametrize(
    ("break_it", "clients"),
    [
        pytest.param(_break_client, 0, id="http-client-construction"),
        pytest.param(_break_bot, 1, id="bot-construction"),
        pytest.param(_remove_image, 1, id="missing-image"),
    ],
)
async def test_pub109_error_before_the_send_is_a_certain_failure(
    break_it: Callable[[_TelegramApi, Path, pytest.MonkeyPatch], None],
    clients: int,
    api: _TelegramApi,
    image: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC4, AC6: nothing was sent, so it is ``failed``, never an exception, and no client stays open."""
    caplog.set_level(logging.DEBUG)
    break_it(api, image, monkeypatch)

    try:
        result = await _publish(image)
    except Exception as exc:  # noqa: BLE001 - any exception here is the defect under test
        pytest.fail(f"publish raised {type(exc).__name__} instead of returning a failed result")

    assert api.requests == []
    _assert_outcome(result, "failed", caplog)
    if clients:
        api.assert_closed()
    else:
        assert api.clients == []


# --- AC5 ------------------------------------------------------------------------------------------


async def test_pub109_shutdown_error_keeps_success(
    api: _TelegramApi, image: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """AC5: the photo was accepted; an error while closing the client does not change that."""
    caplog.set_level(logging.DEBUG)
    api.close_error = RuntimeError(f"{DETAIL} bot{BOT_ID}:{KEY_PART}")

    result = await _publish(image)

    _assert_outcome(result, "sent", caplog)
    assert result.post_id == "321"
    assert result.error is None
    api.assert_closed()


@pytest.mark.parametrize(
    ("expected", "error"),
    [
        pytest.param("failed", httpx.ConnectError(DETAIL), id="failed"),
        pytest.param("ambiguous", httpx.ReadTimeout(DETAIL), id="ambiguous"),
    ],
)
async def test_pub109_shutdown_error_keeps_the_send_outcome(
    expected: str, error: Exception, api: _TelegramApi, image: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The shutdown row of the table for a send that did not succeed."""
    caplog.set_level(logging.DEBUG)
    api.error = error
    api.close_error = RuntimeError(DETAIL)

    result = await _publish(image)

    _assert_outcome(result, expected, caplog)
    api.assert_closed()


# --- AC6 ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("ending", ["success", "failed", "ambiguous", "cancelled"])
async def test_pub109_client_closed_and_timeouts_set(
    ending: str, api: _TelegramApi, image: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC6: one client per publish, always closed, with the five timeouts of ``service_limits.yaml``."""
    static_dir = tmp_path / "static"
    static_dir.mkdir()
    values = dict(zip(TIMEOUT_FIELDS, (11.0, 12.0, 13.0, 14.0, 15.0), strict=True))
    (static_dir / "service_limits.yaml").write_text(json.dumps({"telegram": values}), encoding="utf-8")
    monkeypatch.setenv("PV2_STATIC_CONFIG_DIR", str(static_dir))
    get_static_config.cache_clear()

    if ending == "cancelled":
        api.hang = True
        task = asyncio.create_task(_publish(image))
        await asyncio.wait_for(api.reached.wait(), timeout=10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        if ending != "success":
            api.error = httpx.ConnectError(DETAIL) if ending == "failed" else httpx.ReadTimeout(DETAIL)
        result = await _publish(image)
        assert result.success is (ending == "success")

    api.assert_closed()
    client = api.clients[0].timeout
    assert (client.connect, client.read, client.write, client.pool) == (11.0, 12.0, 13.0, 15.0)
    # What the photo request really ran with: an upload uses the media write timeout.
    assert [r.extensions["timeout"] for r in api.requests] == [
        {"connect": 11.0, "read": 12.0, "write": 14.0, "pool": 15.0}
    ]


@pytest.mark.parametrize("source", ["packaged-yaml", "built-in-defaults"])
def test_pub109_default_timeouts_are_below_the_publish_timeout(source: str) -> None:
    """AC6: each default is set, and ends before the publish timeout would."""
    limits = get_static_config().service_limits if source == "packaged-yaml" else ServiceLimitsConfig()
    section = getattr(limits, "telegram", None)
    assert section is not None, "service_limits has no 'telegram' section"
    if source == "packaged-yaml":
        assert "telegram" in limits.model_fields_set, "service_limits.yaml has no 'telegram' section"
        assert section.model_fields_set == set(TIMEOUT_FIELDS)
    publish_timeout = RuntimeSettings().publish_timeout_seconds
    for field in TIMEOUT_FIELDS:
        value = getattr(section, field)
        assert value is not None, field
        assert 0 < value < publish_timeout, f"{field}={value}"
