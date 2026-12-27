"""PUB-109: an email publish ends as sent, certainly not sent, or possibly sent.

Only the connection is faked: ``_ScriptedSMTP`` is the real ``smtplib.SMTP`` with scripted server
replies, so ``sendmail`` and the QUIT on leaving the ``with`` block raise what they raise in production.
Every case runs on STARTTLS (port 587) and on implicit TLS (port 465).
"""

from __future__ import annotations

import json
import logging
import smtplib
import ssl
from collections.abc import Callable
from pathlib import Path
from typing import Any, ClassVar

import pytest
from PIL import Image

from publisher_v2.config.schema import EmailConfig
from publisher_v2.core.models import PublishResult
from publisher_v2.services.publishers.email import EmailPublisher

UNCONFIRMED = "delivery unconfirmed: check the platform before reposting"

SENDER = "sender@example.com"
RECIPIENT = "upload@example.com"
ADMIN = "admin@example.com"
# Part of every scripted error text; it must never reach a log line.
DETAIL = "ZQXDETAIL"
LOGIN_SENTINEL = "pw" + "ZQX" + "9"
PRIVATE = (SENDER, RECIPIENT, ADMIN, DETAIL, LOGIN_SENTINEL)

# A scripted step: an error to raise, a server reply, or a side effect before the normal reply.
Step = Exception | tuple[int, bytes] | Callable[[], None]

_NORMAL_REPLIES = {"data": (354, b"go ahead"), "quit": (221, b"bye")}


class _Server:
    """The scripted server: what goes wrong where, and what it received.

    Steps are keyed ``connect``, ``starttls``, ``login``, ``quit`` or ``<mail>:<command>``, where
    ``<mail>`` is ``service`` or ``confirmation`` and ``<command>`` is an SMTP command, ``body`` (the
    reply after the message) or ``sendmail`` (raised by the client library itself).
    """

    def __init__(self) -> None:
        self.steps: dict[str, Step] = {}
        self.connections: list[str] = []
        self.sendmail_calls: list[tuple[str, ...]] = []
        self.accepted: list[tuple[str, ...]] = []
        self.quits = 0

    def run(self, key: str) -> tuple[int, bytes] | None:
        step = self.steps.get(key)
        if isinstance(step, Exception):
            raise step
        if callable(step):
            step()
            return None
        return step


class _ScriptedSMTP(smtplib.SMTP):
    server: ClassVar[_Server]
    kind = "SMTP"

    def __init__(self, host: str, port: int, timeout: float, context: Any = None) -> None:
        super().__init__(local_hostname="localhost", timeout=timeout)  # no host: opens no connection
        self.server.connections.append(self.kind)
        self._mail = ""
        self._rcpts: tuple[str, ...] = ()
        self._command = ""
        self.server.run("connect")

    def starttls(self, **_kwargs: Any) -> tuple[int, bytes]:  # type: ignore[override]
        self.server.run("starttls")
        return 220, b"ready"

    def login(self, *_args: Any, **_kwargs: Any) -> tuple[int, bytes]:  # type: ignore[override]
        self.server.run("login")
        return 235, b"ok"

    def sendmail(self, from_addr: str, to_addrs: Any, msg: Any, *args: Any, **kwargs: Any) -> Any:
        self._rcpts = tuple(to_addrs)
        self._mail = "confirmation" if self.server.sendmail_calls else "service"
        self.server.sendmail_calls.append(self._rcpts)
        self.server.run(f"{self._mail}:sendmail")
        return super().sendmail(from_addr, to_addrs, msg, *args, **kwargs)

    def send(self, s: Any) -> None:
        # smtplib sends commands as text and the message as bytes.
        self._command = "body" if isinstance(s, bytes) else s.split()[0].lower()

    def getreply(self) -> tuple[int, bytes]:
        if self._command == "quit":
            self.server.quits += 1
        key = "quit" if self._command == "quit" else f"{self._mail}:{self._command}"
        reply = self.server.run(key) or _NORMAL_REPLIES.get(self._command, (250, b"ok"))
        if self._command == "body" and reply[0] == 250:
            self.server.accepted.append(self._rcpts)
        return reply


class _ScriptedSMTPSSL(_ScriptedSMTP):
    kind = "SMTP_SSL"


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> _Server:
    scripted = _Server()
    monkeypatch.setattr(_ScriptedSMTP, "server", scripted, raising=False)
    monkeypatch.setattr("publisher_v2.services.publishers.email.smtplib.SMTP", _ScriptedSMTP)
    monkeypatch.setattr("publisher_v2.services.publishers.email.smtplib.SMTP_SSL", _ScriptedSMTPSSL)
    return scripted


@pytest.fixture(params=[587, 465], ids=["starttls", "implicit-tls"])
def port(request: pytest.FixtureRequest) -> int:
    return request.param


@pytest.fixture
def image(tmp_path: Path) -> Path:
    path = tmp_path / "image.jpg"
    with Image.new("RGB", (4, 4), color="red") as img:
        img.save(path)
    return path


async def _publish(image: Path, port: int, *, confirmation: bool = True) -> PublishResult:
    config = EmailConfig(
        sender=SENDER,
        recipient=RECIPIENT,
        password=LOGIN_SENTINEL,
        smtp_server="smtp.example.com",
        smtp_port=port,
        confirmation_to_sender=confirmation,
    )
    publisher = EmailPublisher(config, enabled=True, admin_login_emails=[ADMIN])
    return await publisher.publish(str(image), "caption")


def _outcome(result: PublishResult) -> str:
    """``sent``, ``failed`` (certainly not delivered) or ``ambiguous`` (possibly delivered)."""
    assert hasattr(result, "ambiguous"), "PublishResult has no 'ambiguous' field"
    if result.success:
        assert result.ambiguous is False, "a success is never ambiguous"
        return "sent"
    return "ambiguous" if result.ambiguous else "failed"


def _events(caplog: pytest.LogCaptureFixture, event: str) -> list[tuple[int, dict[str, Any]]]:
    found = []
    for record in caplog.records:
        try:
            payload = json.loads(record.getMessage())
        except ValueError:
            continue
        if isinstance(payload, dict) and payload.get("message") == event:
            found.append((record.levelno, payload))
    return found


def _assert_logs_are_clean(caplog: pytest.LogCaptureFixture) -> None:
    formatter = logging.Formatter()  # also renders a traceback, if one was logged
    for record in caplog.records:
        line = formatter.format(record)
        for private in PRIVATE:
            assert private not in line, f"{private!r} was logged: {line}"


# --- AC1: the confirmation copy never changes the result ------------------------------------------

_CONFIRMATION_FAILURES: dict[str, tuple[str, Step]] = {
    "recipient-refused": ("confirmation:rcpt", (550, f"{ADMIN} {DETAIL}".encode())),
    "sender-refused": ("confirmation:mail", (550, f"{SENDER} {DETAIL}".encode())),
    "message-rejected": ("confirmation:body", (554, DETAIL.encode())),
    "disconnected": ("confirmation:body", smtplib.SMTPServerDisconnected(DETAIL)),
    "timeout": ("confirmation:sendmail", TimeoutError(DETAIL)),
    "unexpected-error": ("confirmation:sendmail", RuntimeError(f"{ADMIN} {DETAIL}")),
}


@pytest.mark.parametrize("failure", [*_CONFIRMATION_FAILURES, "build-error"])
async def test_pub109_confirmation_failure_keeps_success(
    failure: str, server: _Server, port: int, image: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """AC1: the service mail was accepted, so a failing confirmation copy is only a warning."""
    caplog.set_level(logging.DEBUG)
    if failure == "build-error":
        # The image is gone once the service mail was accepted, so building the copy fails.
        server.steps["service:body"] = image.unlink
    else:
        key, step = _CONFIRMATION_FAILURES[failure]
        server.steps[key] = step

    result = await _publish(image, port)

    assert server.accepted == [(RECIPIENT,)], "only the service mail was accepted"
    assert result.success is True, f"the service mail was delivered, but the result is {result}"
    assert _outcome(result) == "sent"
    assert result.error is None
    warnings = _events(caplog, "email_confirmation_failed")
    assert [level for level, _ in warnings] == [logging.WARNING], caplog.text
    assert [payload["success"] for _, payload in _events(caplog, "publisher_publish")] == [True]
    _assert_logs_are_clean(caplog)


async def test_pub109_confirmation_failure_survives_a_quit_failure(
    server: _Server, port: int, image: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """AC1 and AC2 together: neither the confirmation nor the QUIT error undoes the delivery."""
    caplog.set_level(logging.DEBUG)
    server.steps["confirmation:body"] = (554, DETAIL.encode())
    server.steps["quit"] = (421, DETAIL.encode())

    result = await _publish(image, port)

    assert result.success is True, f"the service mail was delivered, but the result is {result}"
    assert _outcome(result) == "sent"
    assert len(_events(caplog, "email_confirmation_failed")) == 1, caplog.text
    _assert_logs_are_clean(caplog)


# --- AC2: an error while closing the session ------------------------------------------------------


@pytest.mark.parametrize("confirmation", [True, False], ids=["with-confirmation", "without-confirmation"])
@pytest.mark.parametrize(
    "step",
    [
        pytest.param((421, DETAIL.encode()), id="error-reply"),
        pytest.param(TimeoutError(DETAIL), id="timeout"),
        pytest.param(ssl.SSLError(DETAIL), id="tls-error"),
    ],
)
async def test_pub109_quit_failure_keeps_success(
    step: Step, confirmation: bool, server: _Server, port: int, image: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """AC2: QUIT fails after everything was accepted; the result is success and a warning is logged."""
    caplog.set_level(logging.DEBUG)
    server.steps["quit"] = step

    result = await _publish(image, port, confirmation=confirmation)

    assert server.quits == 1
    assert server.accepted == ([(RECIPIENT,), (ADMIN,)] if confirmation else [(RECIPIENT,)])
    assert result.success is True, f"the service mail was delivered, but the result is {result}"
    assert _outcome(result) == "sent"
    assert result.error is None
    warnings = [r for r in caplog.records if r.name.startswith("publisher_v2") and r.levelno == logging.WARNING]
    assert len(warnings) == 1, f"expected one warning about the session: {caplog.text}"
    assert _events(caplog, "email_confirmation_failed") == [], "the confirmation did not fail"
    _assert_logs_are_clean(caplog)


# --- AC3: outcome of the service mail -------------------------------------------------------------

_REFUSED = (550, f"{RECIPIENT} {DETAIL}".encode())

_BEFORE_SEND: dict[str, tuple[str, Step]] = {
    "connect-timeout": ("connect", TimeoutError(DETAIL)),
    "connect-disconnected": ("connect", smtplib.SMTPServerDisconnected(DETAIL)),
    "login-refused": ("login", smtplib.SMTPAuthenticationError(535, f"{SENDER} {DETAIL}".encode())),
    "login-disconnected": ("login", smtplib.SMTPServerDisconnected(DETAIL)),
}

_CERTAIN_FAILURES: dict[str, tuple[str, Step]] = {
    "recipient-refused": ("service:rcpt", _REFUSED),
    "sender-refused": ("service:mail", _REFUSED),
    "data-refused": ("service:data", (451, DETAIL.encode())),
    "message-rejected": ("service:body", (554, DETAIL.encode())),
    "message-deferred": ("service:body", (421, DETAIL.encode())),
    "message-rejected-400": ("service:body", (400, DETAIL.encode())),
    "helo-refused": ("service:sendmail", smtplib.SMTPHeloError(500, DETAIL.encode())),
    "not-supported": ("service:sendmail", smtplib.SMTPNotSupportedError(DETAIL)),
    "value-error": ("service:sendmail", ValueError(DETAIL)),
    "unicode-error": ("service:sendmail", UnicodeEncodeError("ascii", "é", 0, 1, DETAIL)),
}

_AMBIGUOUS_FAILURES: dict[str, tuple[str, Step]] = {
    "disconnected-after-message": ("service:body", smtplib.SMTPServerDisconnected(DETAIL)),
    "disconnected-at-data": ("service:data", smtplib.SMTPServerDisconnected(DETAIL)),
    "disconnected-at-mail-from": ("service:mail", smtplib.SMTPServerDisconnected(DETAIL)),
    "timeout": ("service:body", TimeoutError(DETAIL)),
    "unreadable-reply": ("service:body", (-1, DETAIL.encode())),
    "unexpected-positive-reply": ("service:body", (251, DETAIL.encode())),
    "code-just-below-400": ("service:body", (399, DETAIL.encode())),
    "tls-error": ("service:body", ssl.SSLError(DETAIL)),
    "os-error": ("service:body", ConnectionResetError(DETAIL)),
    "other-smtp-error": ("service:sendmail", smtplib.SMTPException(f"{RECIPIENT} {DETAIL}")),
    "unexpected-error": ("service:sendmail", RuntimeError(f"{RECIPIENT} {DETAIL}")),
}


def _assert_not_sent(result: PublishResult, expected: str, server: _Server, caplog: pytest.LogCaptureFixture) -> None:
    assert result.success is False
    assert _outcome(result) == expected
    if expected == "ambiguous":
        assert result.error == UNCONFIRMED
    else:
        assert result.error, "a certain failure keeps its reason"
        assert result.error != UNCONFIRMED
        assert LOGIN_SENTINEL not in result.error
    assert server.accepted == []
    assert [payload["success"] for _, payload in _events(caplog, "publisher_publish")] == [False]
    assert _events(caplog, "email_confirmation_failed") == []
    _assert_logs_are_clean(caplog)


@pytest.mark.parametrize("quit_fails", [False, True], ids=["quit-ok", "quit-fails"])
@pytest.mark.parametrize(
    ("expected", "key", "step"),
    [
        *(pytest.param("failed", *row, id=f"failed-{name}") for name, row in _CERTAIN_FAILURES.items()),
        *(pytest.param("ambiguous", *row, id=f"ambiguous-{name}") for name, row in _AMBIGUOUS_FAILURES.items()),
    ],
)
async def test_pub109_service_send_classification(
    expected: str,
    key: str,
    step: Step,
    quit_fails: bool,
    server: _Server,
    port: int,
    image: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC3: each error of the service ``sendmail`` maps to its row, also when QUIT replaces the error."""
    caplog.set_level(logging.DEBUG)
    server.steps[key] = step
    if quit_fails:
        # With an ambiguous send, QUIT raises a type that is a certain failure when sending, and vice versa.
        server.steps["quit"] = TimeoutError(DETAIL) if expected == "failed" else ValueError(DETAIL)

    result = await _publish(image, port)

    assert server.sendmail_calls == [(RECIPIENT,)], "one attempt, and no confirmation after a failed send"
    _assert_not_sent(result, expected, server, caplog)


@pytest.mark.parametrize("failure", [*_BEFORE_SEND, "missing-image"])
async def test_pub109_error_before_the_service_send_is_a_certain_failure(
    failure: str, server: _Server, port: int, image: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """AC3: nothing was sent yet, so even a disconnect or timeout is ``failed``."""
    caplog.set_level(logging.DEBUG)
    if failure == "missing-image":
        image = image.with_name("missing.jpg")
    else:
        key, step = _BEFORE_SEND[failure]
        server.steps[key] = step

    result = await _publish(image, port)

    assert server.sendmail_calls == []
    _assert_not_sent(result, "failed", server, caplog)


async def test_pub109_starttls_error_is_a_certain_failure(
    server: _Server, image: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """AC3: a failed upgrade to TLS happens before the send (port 587 only)."""
    caplog.set_level(logging.DEBUG)
    server.steps["starttls"] = ssl.SSLError(DETAIL)

    result = await _publish(image, 587)

    assert server.connections == ["SMTP"]
    assert server.sendmail_calls == []
    _assert_not_sent(result, "failed", server, caplog)


async def test_pub109_accepted_mail_is_a_success(
    server: _Server, port: int, image: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Without an error both mails go out, on the connection type the port asks for, and nothing warns."""
    caplog.set_level(logging.DEBUG)

    result = await _publish(image, port)

    assert server.connections == ["SMTP_SSL" if port == 465 else "SMTP"]
    assert server.accepted == [(RECIPIENT,), (ADMIN,)]
    assert _outcome(result) == "sent"
    assert [r for r in caplog.records if r.name.startswith("publisher_v2") and r.levelno >= logging.WARNING] == []
    _assert_logs_are_clean(caplog)
