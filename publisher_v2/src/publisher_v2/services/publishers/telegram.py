"""Telegram publisher: posts the image with its caption to a configured channel.

Uses python-telegram-bot's async ``send_photo``. Failures never raise — they
are sanitised (the bot token can appear in SDK error strings) and returned as
an unsuccessful ``PublishResult``. That result is ``ambiguous`` unless the error
proves that Telegram did not accept the photo.
"""

import logging

import httpx
import telegram
from telegram.error import BadRequest, ChatMigrated, Conflict, Forbidden, InvalidToken, NetworkError, RetryAfter
from telegram.request import HTTPXRequest

from publisher_v2.config.schema import TelegramConfig
from publisher_v2.config.static_loader import get_static_config
from publisher_v2.core.models import PublishResult
from publisher_v2.services.publishers.base import DELIVERY_UNCONFIRMED, Publisher
from publisher_v2.utils.logging import describe_error, log_json, log_publisher_publish, now_monotonic

logger = logging.getLogger("publisher_v2.publishers.telegram")

# Telegram answered and refused the request. BadRequest is also a NetworkError.
_REJECTIONS = (BadRequest, Forbidden, InvalidToken, RetryAfter, ChatMigrated, Conflict)
# Causes of a NetworkError (TimedOut included) that arise before the request is sent.
_NEVER_SENT = (httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ConnectError, httpx.InvalidURL, UnicodeError)


def _certainly_not_delivered(error: Exception) -> bool:
    """Whether an error of ``send_photo`` proves that the photo was not posted."""
    if isinstance(error, _REJECTIONS):
        return True
    return isinstance(error, NetworkError) and isinstance(error.__cause__, _NEVER_SENT)


def _open_request() -> HTTPXRequest:
    """The HTTP client of one publish, with the timeouts of ``service_limits.yaml``."""
    limits = get_static_config().service_limits.telegram
    return HTTPXRequest(
        connect_timeout=limits.connect_timeout_seconds,
        read_timeout=limits.read_timeout_seconds,
        write_timeout=limits.write_timeout_seconds,
        media_write_timeout=limits.media_write_timeout_seconds,
        pool_timeout=limits.pool_timeout_seconds,
    )


async def _close_request(request: HTTPXRequest) -> None:
    """Close the HTTP client. ``Bot.shutdown()`` does nothing on a bot that was not initialised."""
    try:
        await request.shutdown()
    except Exception as exc:  # the outcome of the send is known; closing cannot change it
        log_json(logger, logging.WARNING, "telegram_client_close_failed", error=describe_error(exc))


class TelegramPublisher(Publisher):
    """Publisher that sends photos to a Telegram channel via a bot."""

    def __init__(self, config: TelegramConfig | None, enabled: bool):
        """Configure the publisher and decide up front whether it can publish.

        The publisher only counts as enabled when ``enabled`` is set and the
        config actually carries both a bot token and a channel id, so a
        half-filled config disables it rather than failing at publish time.

        Args:
            config: Telegram bot token and channel id; None when unconfigured.
            enabled: Whether Telegram is switched on for this tenant.
        """
        self._config = config
        self._enabled = enabled and config is not None and bool(config.bot_token) and bool(config.channel_id)

    @property
    def platform_name(self) -> str:
        """Return the platform identifier used in results and log records."""
        return "telegram"

    def is_enabled(self) -> bool:
        """Return True when a bot token and channel id were both configured."""
        return self._enabled

    async def publish(self, image_path: str, caption: str, context: dict | None = None) -> PublishResult:
        """Send the local image with ``caption`` to the configured channel.

        Never raises: a disabled publisher, a missing token or any SDK error
        comes back as ``PublishResult(success=False)`` with a sanitised message,
        so one platform's failure cannot abort the run. On success the Telegram
        message id is returned as ``post_id``. An error that leaves open whether
        the photo was posted gives an ``ambiguous`` result with a fixed message.
        The HTTP client is always closed afterwards.

        Args:
            image_path: Path to the already-downloaded image on local disk.
            caption: Caption text to attach to the photo.
            context: Unused; present for the Publisher interface.
        """
        if not self._enabled or not self._config:
            return PublishResult(success=False, platform=self.platform_name, error="Disabled or not configured")

        token = self._config.bot_token
        if not token:
            return PublishResult(success=False, platform=self.platform_name, error="bot_token not configured")
        start = now_monotonic()
        request: HTTPXRequest | None = None
        sending = False
        try:
            request = _open_request()
            bot = telegram.Bot(token=token, request=request, get_updates_request=request)
            with open(image_path, "rb") as f:  # noqa: ASYNC230 — file handle needed by async send_photo
                sending = True
                message = await bot.send_photo(chat_id=self._config.channel_id, photo=f, caption=caption)
            log_publisher_publish(logger, self.platform_name, start, success=True)
            return PublishResult(success=True, platform=self.platform_name, post_id=str(message.message_id))
        except Exception as exc:
            from publisher_v2.services.publishers._sanitize import sanitize_publisher_error

            log_publisher_publish(logger, self.platform_name, start, success=False, error=describe_error(exc))
            if sending and not _certainly_not_delivered(exc):
                return PublishResult(
                    success=False, platform=self.platform_name, error=DELIVERY_UNCONFIRMED, ambiguous=True
                )
            return PublishResult(success=False, platform=self.platform_name, error=sanitize_publisher_error(exc))
        finally:
            if request is not None:
                await _close_request(request)
