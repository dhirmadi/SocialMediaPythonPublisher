"""SMTP transport: the email publisher connects over verified TLS before logging in.

- Ports other than 465 use STARTTLS with a certificate- and host-verifying context.
- Port 465 uses implicit TLS (``SMTP_SSL``) with the same kind of context.
- A plaintext configuration (``use_tls=False`` on a non-465 port) is refused before connecting.
- A failed handshake or a server without STARTTLS never reaches ``login``.
"""

from __future__ import annotations

import contextlib
import datetime
import ipaddress
import logging
import smtplib
import socket
import ssl
import threading
from pathlib import Path
from typing import Any

import pytest

from publisher_v2.config.schema import EmailConfig
from publisher_v2.services.publishers.email import EmailPublisher

# Built at runtime so no credential-looking literal sits in the source.
LOGIN_SENTINEL = "pw" + "ZQX" + "9"

REFUSAL = "SMTP requires TLS: enable use_tls or use port 465"


class _RecordingSMTP:
    """Stand-in for ``smtplib.SMTP`` / ``SMTP_SSL`` recording the conversation."""

    def __init__(self, kind: str, args: tuple, kwargs: dict, recorder: _Recorder) -> None:
        self.kind = kind
        self.args = args
        self.kwargs = kwargs
        self._recorder = recorder

    def __enter__(self) -> _RecordingSMTP:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def starttls(self, context: Any = None) -> None:
        self._recorder.calls.append("starttls")
        self._recorder.starttls_contexts.append(context)
        if self._recorder.starttls_error is not None:
            raise self._recorder.starttls_error

    def login(self, user: str, pwd: str) -> None:
        self._recorder.calls.append("login")
        self._recorder.login_args.append((user, pwd))

    def sendmail(self, sender: str, recipients: list[str], message: str) -> None:
        self._recorder.calls.append("sendmail")
        self._recorder.sent.append((sender, tuple(recipients)))


class _Recorder:
    def __init__(self) -> None:
        self.constructed: list[_RecordingSMTP] = []
        self.calls: list[str] = []
        self.starttls_contexts: list[Any] = []
        self.login_args: list[tuple[str, str]] = []
        self.sent: list[tuple] = []
        self.starttls_error: BaseException | None = None

    def of_kind(self, kind: str) -> list[_RecordingSMTP]:
        return [c for c in self.constructed if c.kind == kind]


@pytest.fixture
def smtp(monkeypatch: pytest.MonkeyPatch) -> _Recorder:
    recorder = _Recorder()

    def _factory(kind: str):
        def _make(*args: Any, **kwargs: Any) -> _RecordingSMTP:
            conn = _RecordingSMTP(kind, args, kwargs, recorder)
            recorder.constructed.append(conn)
            return conn

        return _make

    monkeypatch.setattr("publisher_v2.services.publishers.email.smtplib.SMTP", _factory("SMTP"))
    monkeypatch.setattr("publisher_v2.services.publishers.email.smtplib.SMTP_SSL", _factory("SMTP_SSL"))
    return recorder


@pytest.fixture
def image(tmp_path: Path) -> str:
    from PIL import Image

    p = tmp_path / "img.jpg"
    Image.new("RGB", (2, 2), color=(40, 120, 40)).save(p, format="JPEG")
    return str(p)


def _config(**overrides: Any) -> EmailConfig:
    base: dict[str, Any] = dict(
        sender="sender@example.com",
        recipient="to@example.com",
        password=LOGIN_SENTINEL,
        smtp_server="smtp.example.com",
        smtp_port=587,
        use_tls=True,
        confirmation_to_sender=False,
    )
    base.update(overrides)
    return EmailConfig(**base)


def _host_port(conn: _RecordingSMTP) -> tuple[Any, Any]:
    args = list(conn.args)
    host = args[0] if len(args) > 0 else conn.kwargs.get("host")
    port = args[1] if len(args) > 1 else conn.kwargs.get("port")
    return host, port


def _assert_verifying(ctx: Any) -> None:
    assert isinstance(ctx, ssl.SSLContext), f"expected an ssl.SSLContext, got {ctx!r}"
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True


# --- AC1 -------------------------------------------------------------------


async def test_starttls_uses_verifying_context(smtp: _Recorder, image: str) -> None:
    """Non-465 port with use_tls: STARTTLS gets a verifying context, before login."""
    result = await EmailPublisher(config=_config(), enabled=True).publish(image, "caption")

    assert result.success is True
    assert len(smtp.of_kind("SMTP")) == 1
    assert smtp.of_kind("SMTP_SSL") == []
    assert len(smtp.starttls_contexts) == 1
    _assert_verifying(smtp.starttls_contexts[0])
    assert smtp.calls.index("starttls") < smtp.calls.index("login")


async def test_starttls_keeps_configured_timeout(smtp: _Recorder, image: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The STARTTLS connection still uses the static SMTP timeout."""
    from publisher_v2.config.static_loader import get_static_config

    monkeypatch.setattr(get_static_config().service_limits.smtp, "timeout_seconds", 7.5)

    result = await EmailPublisher(config=_config(), enabled=True).publish(image, "caption")

    assert result.success is True
    (conn,) = smtp.of_kind("SMTP")
    assert _host_port(conn) == ("smtp.example.com", 587)
    assert conn.kwargs.get("timeout") == 7.5
    assert smtp.calls[0] == "starttls"


# --- AC2 -------------------------------------------------------------------


async def test_certificate_failure_skips_login(smtp: _Recorder, image: str) -> None:
    """A certificate that does not verify stops the send before login."""
    smtp.starttls_error = ssl.SSLCertVerificationError(1, "certificate verify failed")

    result = await EmailPublisher(config=_config(), enabled=True).publish(image, "caption")

    assert result.success is False
    assert smtp.login_args == []
    assert smtp.sent == []
    assert "login" not in smtp.calls
    assert "sendmail" not in smtp.calls


def _self_signed_cert(tmp_path: Path) -> tuple[Path, Path]:
    pytest.importorskip("cryptography")
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "server.crt"
    key_path = tmp_path / "server.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


class _LoopbackSMTPServer:
    """Single-connection SMTP server on 127.0.0.1 offering STARTTLS with a self-signed cert."""

    def __init__(self, cert_path: Path, key_path: Path) -> None:
        self.commands: list[str] = []
        self.errors: list[str] = []
        self._tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._tls.load_cert_chain(str(cert_path), str(key_path))
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(1)
        self._listener.settimeout(5)
        self.port: int = self._listener.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, name="loopback-smtp", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._thread.join(timeout=5)
        self._listener.close()

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()

    def _serve(self) -> None:
        try:
            conn, _ = self._listener.accept()
        except OSError as exc:
            self.errors.append(type(exc).__name__)
            return
        conn.settimeout(5)
        try:
            self._conversation(conn)
        except (OSError, ssl.SSLError) as exc:
            self.errors.append(type(exc).__name__)
        finally:
            with contextlib.suppress(OSError):
                conn.close()

    def _conversation(self, conn: socket.socket) -> None:
        sock: socket.socket = conn
        reader = sock.makefile("rb")

        def send(line: str) -> None:
            sock.sendall(line.encode("ascii") + b"\r\n")

        send("220 loopback ESMTP ready")
        while True:
            raw = reader.readline()
            if not raw:
                return
            line = raw.decode("ascii", "replace").rstrip("\r\n")
            self.commands.append(line)
            verb = line.split(" ", 1)[0].upper()
            if verb in ("EHLO", "HELO"):
                send("250-loopback")
                send("250-STARTTLS")
                send("250 AUTH PLAIN LOGIN")
            elif verb == "STARTTLS":
                send("220 ready to start TLS")
                reader.close()
                sock = self._tls.wrap_socket(conn, server_side=True)
                reader = sock.makefile("rb")
            elif verb == "AUTH":
                send("235 authenticated")
            elif verb == "DATA":
                send("354 end with <CRLF>.<CRLF>")
                while True:
                    chunk = reader.readline()
                    if not chunk or chunk in (b".\r\n", b".\n"):
                        break
                send("250 queued")
            elif verb == "QUIT":
                send("221 bye")
                return
            else:
                send("250 ok")


async def test_self_signed_server_never_receives_auth(
    tmp_path: Path, image: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real STARTTLS server with a self-signed certificate never sees an AUTH command."""
    cert_path, key_path = _self_signed_cert(tmp_path)
    from publisher_v2.config.static_loader import get_static_config

    monkeypatch.setattr(get_static_config().service_limits.smtp, "timeout_seconds", 5)

    server = _LoopbackSMTPServer(cert_path, key_path)
    server.start()
    try:
        config = _config(smtp_server="127.0.0.1", smtp_port=server.port, use_tls=True)
        result = await EmailPublisher(config=config, enabled=True).publish(image, "caption")
    finally:
        server.stop()

    assert not server.alive, "loopback SMTP server thread did not finish"
    verbs = [c.split(" ", 1)[0].upper() for c in server.commands]
    assert "STARTTLS" in verbs, f"client never issued STARTTLS: {verbs}"
    assert "AUTH" not in verbs, f"server received AUTH: {verbs}"
    assert "MAIL" not in verbs, f"server received MAIL: {verbs}"
    assert result.success is False


# --- AC3 -------------------------------------------------------------------


async def test_port_465_uses_implicit_tls(smtp: _Recorder, image: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Port 465 uses SMTP_SSL with a verifying context and no STARTTLS."""
    from publisher_v2.config.static_loader import get_static_config

    monkeypatch.setattr(get_static_config().service_limits.smtp, "timeout_seconds", 9.0)

    result = await EmailPublisher(config=_config(smtp_port=465, use_tls=True), enabled=True).publish(image, "caption")

    assert result.success is True
    assert smtp.of_kind("SMTP") == []
    (conn,) = smtp.of_kind("SMTP_SSL")
    assert _host_port(conn) == ("smtp.example.com", 465)
    assert conn.kwargs.get("timeout") == 9.0
    _assert_verifying(conn.kwargs.get("context"))
    assert "starttls" not in smtp.calls
    assert smtp.login_args == [("sender@example.com", LOGIN_SENTINEL)]


async def test_port_465_ignores_use_tls_false(smtp: _Recorder, image: str) -> None:
    """Port 465 uses implicit TLS even when use_tls is False."""
    result = await EmailPublisher(config=_config(smtp_port=465, use_tls=False), enabled=True).publish(image, "caption")

    assert result.success is True
    assert smtp.of_kind("SMTP") == []
    (conn,) = smtp.of_kind("SMTP_SSL")
    assert _host_port(conn) == ("smtp.example.com", 465)
    _assert_verifying(conn.kwargs.get("context"))
    assert "starttls" not in smtp.calls


# --- AC4 -------------------------------------------------------------------


async def test_plaintext_refused_without_connecting(smtp: _Recorder, image: str) -> None:
    """use_tls=False on a non-465 port is refused before any connection is opened."""
    result = await EmailPublisher(config=_config(smtp_port=587, use_tls=False), enabled=True).publish(image, "caption")

    assert result.success is False
    assert result.error == REFUSAL
    assert smtp.constructed == []
    assert smtp.login_args == []
    assert smtp.sent == []


# --- AC5 -------------------------------------------------------------------


async def test_server_without_starttls_skips_login(smtp: _Recorder, image: str) -> None:
    """A server that does not offer STARTTLS never reaches login."""
    smtp.starttls_error = smtplib.SMTPNotSupportedError("STARTTLS extension not supported by server.")

    result = await EmailPublisher(config=_config(), enabled=True).publish(image, "caption")

    assert result.success is False
    assert smtp.login_args == []
    assert smtp.sent == []


# --- AC6 -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "starttls_error"),
    [
        pytest.param(
            {},
            ssl.SSLCertVerificationError(1, "certificate verify failed"),
            id="certificate_failure",
        ),
        pytest.param({"smtp_port": 587, "use_tls": False}, None, id="plaintext_refused"),
        pytest.param(
            {},
            smtplib.SMTPNotSupportedError("STARTTLS extension not supported by server."),
            id="no_starttls",
        ),
    ],
)
async def test_failure_paths_never_log_password(
    smtp: _Recorder,
    image: str,
    caplog: pytest.LogCaptureFixture,
    overrides: dict,
    starttls_error: BaseException | None,
) -> None:
    """The password never appears in log records or in the result error on the failure paths."""
    smtp.starttls_error = starttls_error
    caplog.set_level(logging.DEBUG)

    result = await EmailPublisher(config=_config(**overrides), enabled=True).publish(image, "caption")

    assert result.success is False
    assert smtp.login_args == []
    assert LOGIN_SENTINEL not in (result.error or "")
    assert LOGIN_SENTINEL not in caplog.text
    for record in caplog.records:
        assert LOGIN_SENTINEL not in record.getMessage()
        assert LOGIN_SENTINEL not in str(getattr(record, "__dict__", {}))
