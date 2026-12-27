from __future__ import annotations

import email
from email.header import decode_header
from pathlib import Path

import pytest
from PIL import Image

from publisher_v2.config.schema import EmailConfig, TelegramConfig
from publisher_v2.services.publishers.email import EmailPublisher
from publisher_v2.services.publishers.telegram import TelegramPublisher


class _DummySMTP:
    def __init__(self, *_args, **_kwargs) -> None:
        self.starttls_called = False
        self.login_args: tuple[str, str] | None = None
        self.sent_messages: list[tuple[str, tuple[str, ...], str]] = []
        self.closed = False
        self.fail = False

    # Context-manager protocol — the publisher now uses ``with smtplib.SMTP(...)``
    # so QUIT/close always runs even when sendmail raises.
    def __enter__(self) -> _DummySMTP:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.quit()

    def starttls(self, context=None) -> None:
        if self.fail:
            raise RuntimeError("tls failure")
        self.starttls_called = True

    def login(self, user: str, pwd: str) -> None:
        if self.fail:
            raise RuntimeError("login failure")
        self.login_args = (user, pwd)

    def sendmail(self, sender: str, recipients: list[str], message: str) -> None:
        if self.fail:
            raise RuntimeError("send failure")
        self.sent_messages.append((sender, tuple(recipients), message))

    def quit(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_email_publisher_disabled_without_config() -> None:
    publisher = EmailPublisher(config=None, enabled=True)
    result = await publisher.publish("image.jpg", "caption")
    assert result.success is False
    assert "Disabled" in (result.error or "")


@pytest.mark.asyncio
async def test_email_publisher_sends_and_confirms(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    smtp = _DummySMTP()
    monkeypatch.setattr("publisher_v2.services.publishers.email.smtplib.SMTP", lambda *args, **kwargs: smtp)

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr("publisher_v2.services.publishers.email.asyncio.to_thread", fake_to_thread)

    image_path = tmp_path / "image.jpg"
    with Image.new("RGB", (10, 10), color="red") as img:
        img.save(image_path)

    config = EmailConfig(
        sender="sender@example.com",
        recipient="upload@example.com",
        password="pwd",
        smtp_server="smtp.example.com",
        caption_target="both",
        subject_mode="private",
        confirmation_to_sender=True,
        confirmation_tags_count=1,
    )
    publisher = EmailPublisher(config=config, enabled=True)

    context = {"analysis_tags": [" #Happy ", "#Happy", "Mo0dy!!!"], "alt_text": "A person standing by a window."}
    result = await publisher.publish(str(image_path), "Hello World", context=context)

    assert result.success is True
    assert smtp.starttls_called is True
    assert len(smtp.sent_messages) == 2
    assert smtp.sent_messages[1][1] == ("sender@example.com",)  # fallback when no admin emails
    # Parse the message and decode the subject header (handles RFC 2047 encoding for emojis)
    first_msg = email.message_from_string(smtp.sent_messages[0][2])
    first_subject_raw = first_msg["Subject"]
    decoded_parts = decode_header(first_subject_raw)
    first_subject = "".join(
        part.decode(enc or "utf-8") if isinstance(part, bytes) else part for part, enc in decoded_parts
    )
    assert "Private: Hello World" in first_subject
    confirm_raw = smtp.sent_messages[1][2]
    confirm_msg = email.message_from_string(confirm_raw)
    confirm_body = confirm_msg.get_payload(0).get_payload(decode=True).decode()  # type: ignore[union-attr]
    assert "Image Tags (FetLife context): happy" in confirm_body


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "caption",
    [" ".join(f"word{i % 7}abc" for i in range(60)), "x" * 400],
    ids=["word_boundary_cut", "no_boundary_cut"],
)
@pytest.mark.parametrize("subject_mode", ["normal", "private", "avatar"])
async def test_fetlife_subject_truncation_uses_ascii_ellipsis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, subject_mode: str, caption: str
) -> None:
    """PUB-084 wave 5: an over-limit FetLife subject is cut with "...", never the unicode ellipsis.

    FetLife may strip "\u2026" (``_sanitize_for_fetlife`` rewrites it for that reason), and the
    prefix still counts toward the subject limit (#146).
    """
    from publisher_v2.utils.captions import platform_caption_limit

    smtp = _DummySMTP()
    monkeypatch.setattr("publisher_v2.services.publishers.email.smtplib.SMTP", lambda *args, **kwargs: smtp)

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr("publisher_v2.services.publishers.email.asyncio.to_thread", fake_to_thread)

    image_path = tmp_path / "image.jpg"
    with Image.new("RGB", (10, 10), color="red") as img:
        img.save(image_path)

    config = EmailConfig(
        sender="sender@example.com",
        recipient="upload@example.com",
        password="pwd",
        smtp_server="smtp.example.com",
        caption_target="subject",
        subject_mode=subject_mode,
        confirmation_to_sender=False,
    )
    publisher = EmailPublisher(config=config, enabled=True)

    limit = platform_caption_limit("email")
    assert len(caption) > limit
    result = await publisher.publish(str(image_path), caption)

    assert result.success is True
    msg = email.message_from_string(smtp.sent_messages[0][2])
    subject = "".join(
        part.decode(enc or "utf-8") if isinstance(part, bytes) else part for part, enc in decode_header(msg["Subject"])
    )
    assert len(subject) <= limit, f"{subject_mode}: {len(subject)} > {limit}"
    assert "\u2026" not in subject, f"{subject_mode}: unicode ellipsis in subject tail {subject[-20:]!r}"
    assert subject.endswith("..."), f"{subject_mode}: got tail {subject[-20:]!r}"


@pytest.mark.asyncio
async def test_email_publisher_confirmation_uses_admin_login_emails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    smtp = _DummySMTP()
    monkeypatch.setattr("publisher_v2.services.publishers.email.smtplib.SMTP", lambda *args, **kwargs: smtp)

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr("publisher_v2.services.publishers.email.asyncio.to_thread", fake_to_thread)

    image_path = tmp_path / "image.jpg"
    with Image.new("RGB", (10, 10), color="red") as img:
        img.save(image_path)

    config = EmailConfig(
        sender="smtp@example.com",
        recipient="upload@example.com",
        password="pwd",
        smtp_server="smtp.example.com",
        confirmation_to_sender=True,
    )
    publisher = EmailPublisher(
        config=config,
        enabled=True,
        admin_login_emails=["  A@Example.com ", "a@example.com", "c@other.com"],
    )

    result = await publisher.publish(str(image_path), "Hi")

    assert result.success is True
    assert len(smtp.sent_messages) == 2
    assert smtp.sent_messages[1][1] == ("A@Example.com", "c@other.com")  # deduped case-insensitively


@pytest.mark.asyncio
async def test_email_publisher_handles_exception(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    smtp = _DummySMTP()
    smtp.fail = True
    monkeypatch.setattr("publisher_v2.services.publishers.email.smtplib.SMTP", lambda *args, **kwargs: smtp)

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr("publisher_v2.services.publishers.email.asyncio.to_thread", fake_to_thread)

    image_path = tmp_path / "image.jpg"
    image_path.write_bytes(b"imagedata")

    config = EmailConfig(
        sender="sender@example.com",
        recipient="upload@example.com",
        password="pwd",
        smtp_server="smtp.example.com",
        caption_target="subject",
        subject_mode="normal",
        confirmation_to_sender=False,
    )
    publisher = EmailPublisher(config=config, enabled=True)

    result = await publisher.publish(str(image_path), "Caption")
    assert result.success is False
    assert "failure" in (result.error or "")


class _FakeTelegramBot:
    def __init__(self, *_args, **_kwargs) -> None:
        self.sent: tuple[str, str] | None = None
        self.fail = False
        self.attempts = 0

    async def send_photo(self, chat_id: str, photo, caption: str):
        self.attempts += 1
        if self.fail:
            raise RuntimeError("send fail")
        self.sent = (chat_id, caption)

        class Message:
            message_id = 123

        return Message()

    async def shutdown(self) -> None:
        return None


class _FakeTelegramRequest:
    """``HTTPXRequest`` stand-in: closing it is what releases the HTTP client (PUB-109).

    ``Bot.shutdown()`` does nothing on a bot that was never initialised, so the tests below assert
    on this object instead of on the bot.
    """

    def __init__(self, **_kwargs) -> None:
        self.shutdown_called = False

    async def shutdown(self) -> None:
        self.shutdown_called = True


def _install_fake_telegram(monkeypatch: pytest.MonkeyPatch, bot: _FakeTelegramBot) -> _FakeTelegramRequest:
    """Patch the bot and its request object; the bot must be given that request for both roles."""
    http_request = _FakeTelegramRequest()

    def _make_bot(token: str, request=None, get_updates_request=None) -> _FakeTelegramBot:
        assert request is http_request
        assert get_updates_request is http_request
        return bot

    module = "publisher_v2.services.publishers.telegram"
    # raising=False: without a module-level HTTPXRequest the assertion in _make_bot fails, not the patch.
    monkeypatch.setattr(f"{module}.HTTPXRequest", lambda **_kwargs: http_request, raising=False)
    monkeypatch.setattr(f"{module}.telegram.Bot", _make_bot)
    return http_request


@pytest.mark.asyncio
async def test_telegram_publisher_success(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bot = _FakeTelegramBot()
    http_request = _install_fake_telegram(monkeypatch, bot)

    config = TelegramConfig(bot_token="token", channel_id="channel")
    publisher = TelegramPublisher(config=config, enabled=True)

    image_path = tmp_path / "image.jpg"
    image_path.write_bytes(b"img")

    result = await publisher.publish(str(image_path), "caption", context={"alt_text": "A person standing by a window."})
    assert result.success is True
    assert bot.sent == ("channel", "caption")
    assert http_request.shutdown_called is True


@pytest.mark.asyncio
async def test_telegram_publisher_handles_errors(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bot = _FakeTelegramBot()
    bot.fail = True
    http_request = _install_fake_telegram(monkeypatch, bot)

    config = TelegramConfig(bot_token="token", channel_id="channel")
    publisher = TelegramPublisher(config=config, enabled=True)

    image_path = tmp_path / "image.jpg"
    image_path.write_bytes(b"img")

    result = await publisher.publish(str(image_path), "caption")
    assert result.success is False
    assert bot.attempts == 1
    assert http_request.shutdown_called is True


async def test_email_subject_folds_line_breaks_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#147: a multi-line caption killed the send (a header cannot hold a newline).

    Folding on *all* whitespace would also collapse runs of spaces and rewrite
    tabs, U+00A0 and the CJK ideographic space in subjects that were going out
    verbatim before, so only the line breaks are folded.
    """
    import email as email_mod
    from email.header import decode_header, make_header

    smtp = _DummySMTP()
    monkeypatch.setattr("publisher_v2.services.publishers.email.smtplib.SMTP", lambda *args, **kwargs: smtp)

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr("publisher_v2.services.publishers.email.asyncio.to_thread", fake_to_thread)

    image_path = tmp_path / "image.jpg"
    with Image.new("RGB", (10, 10), color="red") as img:
        img.save(image_path)

    config = EmailConfig(
        sender="sender@example.com",
        recipient="upload@example.com",
        password="pwd",
        smtp_server="smtp.example.com",
        caption_target="subject",
        subject_mode="normal",
        confirmation_to_sender=False,
    )
    publisher = EmailPublisher(config=config, enabled=True)
    caption = "Tokyo　Night  and\ttabs\nsecond line"

    result = await publisher.publish(str(image_path), caption)

    assert result.success is True, result.error
    parsed = email_mod.message_from_string(smtp.sent_messages[0][2])
    subject = str(make_header(decode_header(parsed["Subject"])))
    assert "\n" not in subject and "\r" not in subject, "a header cannot hold a line break"
    assert subject == "Tokyo　Night  and\ttabs second line", subject


# --- PUB-084 AC16 (#281): the FetLife subject prefix counts toward the email limit ------


@pytest.mark.parametrize("caption_target", ["subject", "both"])
@pytest.mark.parametrize(("subject_mode", "prefix"), [("normal", ""), ("private", "Private: "), ("avatar", "Avatar: ")])
async def test_prefixed_subject_never_exceeds_email_limit(
    subject_mode: str, prefix: str, caption_target: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Owner decision on #281: ``"Private: "``/``"Avatar: "`` counts toward the 240-character
    FetLife subject limit measured in #146, so a caption already at the limit is shortened to
    make room for the prefix — on the service message and the confirmation copy alike."""
    from email.header import make_header

    from publisher_v2.config.static_loader import get_static_config

    limit = get_static_config().platform_limits.email.max_caption_length
    assert limit, "static config has no email caption limit"

    smtp = _DummySMTP()
    monkeypatch.setattr("publisher_v2.services.publishers.email.smtplib.SMTP", lambda *args, **kwargs: smtp)

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr("publisher_v2.services.publishers.email.asyncio.to_thread", fake_to_thread)

    image_path = tmp_path / "image.jpg"
    with Image.new("RGB", (10, 10), color="red") as img:
        img.save(image_path)

    config = EmailConfig(
        sender="sender@example.com",
        recipient="upload@example.com",
        password="pwd",
        smtp_server="smtp.example.com",
        caption_target=caption_target,
        subject_mode=subject_mode,
        confirmation_to_sender=True,
    )
    publisher = EmailPublisher(config=config, enabled=True)
    words = " ".join(f"rope{i}" for i in range(100))
    caption = words[: limit - 1].rstrip() + "."
    caption = caption + "a" * (limit - len(caption)) if len(caption) < limit else caption
    assert len(caption) == limit

    result = await publisher.publish(str(image_path), caption)

    assert result.success is True, result.error
    assert len(smtp.sent_messages) == 2
    for _sender, _rcpts, raw in smtp.sent_messages:
        subject = str(make_header(decode_header(email.message_from_string(raw)["Subject"])))
        assert subject.startswith(prefix), subject
        assert len(subject) <= limit, f"{subject_mode}/{caption_target}: subject is {len(subject)} > {limit}"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("original", "sent_suffix", "expected"),
    [
        ("lingerie-1369.jpg", ".jpg", "lingerie-1369.jpg"),
        ("IMG_0042.PNG", ".png", "IMG_0042.PNG"),
        ("café photo.jpg", ".jpg", "café photo.jpg"),
        # The sent copy was converted to JPEG: the extension must match the bytes.
        ("holiday.webp", ".jpg", "holiday.jpg"),
        ("sub/dir/photo.jpg", ".jpg", "photo.jpg"),
        ("bad\r\nX-Injected: 1.jpg", ".jpg", "bad X-Injected: 1.jpg"),
        (None, ".jpg", "tmpabc.email.jpg"),
    ],
    ids=["plain", "extension_case", "non_ascii", "converted", "path", "line_break", "no_original"],
)
async def test_email_attachment_keeps_original_filename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, original: str | None, sent_suffix: str, expected: str
) -> None:
    """Both messages name the attachment after the stored image, not the temporary copy."""
    smtp = _DummySMTP()
    monkeypatch.setattr("publisher_v2.services.publishers.email.smtplib.SMTP", lambda *args, **kwargs: smtp)

    image_path = tmp_path / f"tmpabc.email{sent_suffix}"
    with Image.new("RGB", (10, 10), color="red") as img:
        img.save(image_path)

    config = EmailConfig(
        sender="sender@example.com",
        recipient="upload@example.com",
        password="pwd",  # noqa: S106 — test value
        smtp_server="smtp.example.com",
        confirmation_to_sender=True,
    )
    context = {"image_filename": original} if original else None
    result = await EmailPublisher(config=config, enabled=True).publish(str(image_path), "Hello", context=context)

    assert result.success is True, result.error
    assert len(smtp.sent_messages) == 2
    for _, _, raw in smtp.sent_messages:
        msg = email.message_from_string(raw)
        assert [part.get_filename() for part in msg.walk() if part.get_filename()] == [expected]
        assert msg["X-Injected"] is None
