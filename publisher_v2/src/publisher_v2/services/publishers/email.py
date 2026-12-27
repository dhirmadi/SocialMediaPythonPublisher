"""SMTP publisher: sends the image as an attachment to the configured recipient.

Used for the FetLife-style upload-by-email flow, and optionally sends a second
confirmation copy — with the analysis tags appended — to the admin addresses.
"""

import asyncio
import logging
import os
import smtplib
import ssl
from email.header import Header
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from publisher_v2.config.schema import EmailConfig
from publisher_v2.config.static_loader import get_static_config
from publisher_v2.core.models import PublishResult
from publisher_v2.services.publishers.base import DELIVERY_UNCONFIRMED, Publisher
from publisher_v2.utils.captions import normalize_tags, platform_caption_limit, smart_truncate
from publisher_v2.utils.logging import describe_error, log_json, log_publisher_publish, now_monotonic

logger = logging.getLogger("publisher_v2.publishers.email")

_IMPLICIT_TLS_PORT = 465
_TLS_REQUIRED_ERROR = "SMTP requires TLS: enable use_tls or use port 465"


def _dedupe_email_recipients(emails: list[str]) -> list[str]:
    """Preserve order; strip whitespace; case-insensitive uniqueness."""
    seen: set[str] = set()
    out: list[str] = []
    for raw in emails:
        e = raw.strip()
        if not e:
            continue
        key = e.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
    return out


def _attachment_name(image_path: str, original: str | None) -> str:
    """Name the attachment after the stored image instead of the temporary copy.

    When the copy was converted to another format, the original stem gets the
    copy's extension, so the name always matches the attached bytes.
    """
    sent_name = os.path.basename(image_path)
    # A header cannot hold a line break; storage keys may contain a path.
    name = " ".join(os.path.basename(original or "").splitlines())
    if not name:
        return sent_name
    stem, ext = os.path.splitext(name)
    sent_ext = os.path.splitext(sent_name)[1]
    return name if ext.lower() == sent_ext.lower() else f"{stem}{sent_ext}"


def _open_smtp(config: EmailConfig, timeout: float, context: ssl.SSLContext) -> smtplib.SMTP:
    """Open the SMTP connection: implicit TLS on port 465, plain socket otherwise.

    On any other port the caller upgrades the connection with STARTTLS using
    the same ``context`` before logging in.
    """
    if config.smtp_port == _IMPLICIT_TLS_PORT:
        return smtplib.SMTP_SSL(config.smtp_server, config.smtp_port, timeout=timeout, context=context)
    return smtplib.SMTP(config.smtp_server, config.smtp_port, timeout=timeout)


# Errors of ``sendmail`` raised only before the server has accepted the message.
_REFUSALS = (
    smtplib.SMTPRecipientsRefused,
    smtplib.SMTPSenderRefused,
    smtplib.SMTPHeloError,
    smtplib.SMTPNotSupportedError,
    ValueError,
)


def _certainly_not_delivered(error: Exception) -> bool:
    """Whether an error of the service ``sendmail`` proves that the mail was not accepted."""
    if isinstance(error, smtplib.SMTPDataError):
        # A code below 400 (-1 for an unreadable reply) is no refusal.
        return error.smtp_code >= 400
    return isinstance(error, _REFUSALS)


class EmailPublisher(Publisher):
    """Publish an image by emailing it, with an optional confirmation copy.

    Subject/body placement and the subject prefix follow the config's
    ``caption_target`` and ``subject_mode``; the SMTP timeout comes from static
    service limits.
    """

    def __init__(
        self,
        config: EmailConfig | None,
        enabled: bool,
        *,
        admin_login_emails: list[str] | None = None,
    ):
        """Configure the SMTP sender, its recipient, and the confirmation-copy addresses.

        ``admin_login_emails`` are deduplicated case-insensitively in order and
        receive the confirmation copy; empty falls back to the sender itself.
        The publisher enables itself only when ``enabled`` is set and sender,
        recipient and password are all present — missing credentials disable it
        rather than failing at send time.
        """
        self._config = config
        self._admin_login_emails = _dedupe_email_recipients(list(admin_login_emails or []))
        self._enabled = (
            enabled and config is not None and bool(config.sender) and bool(config.recipient) and bool(config.password)
        )

    @property
    def platform_name(self) -> str:
        """Return the platform key used in results and logs: ``"email"``."""
        return "email"

    def is_enabled(self) -> bool:
        """Return True only when email is enabled and sender/recipient/password are configured."""
        return self._enabled

    async def publish(self, image_path: str, caption: str, context: dict | None = None) -> PublishResult:
        """Send the image as an attachment, plus a confirmation copy when configured.

        Never raises: SMTP and file errors come back as a ``PublishResult`` with
        ``success=False`` and a sanitized message that cannot leak the password.
        Only the service mail decides the result: an error while sending it that
        is not a refusal gives an ``ambiguous`` result with a fixed message, and
        a failed confirmation copy or session close is only logged.
        Line breaks in the caption are folded into spaces before it is used as a
        subject header. ``context["analysis_tags"]``, when present, is
        normalized into the tag line of the confirmation copy. The attachment is
        named after ``context["image_filename"]`` when present. The blocking SMTP
        conversation runs in a worker thread.

        The connection is always encrypted and the server certificate and host
        name are verified: port 465 uses implicit TLS, any other port uses
        STARTTLS before login. ``use_tls=False`` on a port other than 465 is
        refused before any connection is opened.
        """
        config = self._config
        if not self._enabled or not config:
            return PublishResult(success=False, platform=self.platform_name, error="Disabled or not configured")

        password = config.password
        if password is None:
            return PublishResult(success=False, platform=self.platform_name, error="Password not configured")

        start = now_monotonic()
        if config.smtp_port != _IMPLICIT_TLS_PORT and not config.use_tls:
            log_publisher_publish(logger, self.platform_name, start, success=False, error=_TLS_REQUIRED_ERROR)
            return PublishResult(success=False, platform=self.platform_name, error=_TLS_REQUIRED_ERROR)

        attachment_name = _attachment_name(image_path, (context or {}).get("image_filename"))

        try:

            def _build_message(to_addrs: str | list[str], subject: str, body: str) -> MIMEMultipart:
                msg = MIMEMultipart()
                # A header cannot hold a line break: since #147 the caption comes
                # from a free-form per-platform editor, so a multi-line one reached
                # here and the send died with HeaderWriteError. Only the line breaks
                # are folded — splitting on all whitespace would also collapse
                # runs of spaces and rewrite tabs, U+00A0 and the CJK ideographic
                # space in subjects that were going out verbatim before.
                subject = " ".join(subject.splitlines())
                # Use Header for RFC 2047 encoding of non-ASCII chars (emojis, etc.)
                msg["Subject"] = str(Header(subject, "utf-8"))
                msg["From"] = config.sender
                to_header = to_addrs if isinstance(to_addrs, str) else ", ".join(to_addrs)
                msg["To"] = to_header
                msg.attach(MIMEText(body, "plain", "utf-8"))
                with open(image_path, "rb") as f:
                    img = MIMEImage(f.read())
                    img.add_header("Content-Disposition", "attachment", filename=attachment_name)
                    msg.attach(img)
                return msg

            def _send_confirmation(server: smtplib.SMTP, subject: str, service_body: str) -> None:
                analysis_tags: list = []
                if context and isinstance(context.get("analysis_tags"), list):
                    analysis_tags = context.get("analysis_tags") or []
                tags = normalize_tags(analysis_tags, config.confirmation_tags_count)
                tags_line = (
                    f"Image Tags (FetLife context): {', '.join(tags)}"
                    if tags
                    else "Image Tags (FetLife context): (none)"
                )
                confirm_body = f"{service_body}\n\n---\n{tags_line}"
                confirm_rcpt = self._admin_login_emails or [config.sender]
                confirm_msg = _build_message(confirm_rcpt, subject, confirm_body)
                server.sendmail(config.sender, confirm_rcpt, confirm_msg.as_string())

            def _converse(server: smtplib.SMTP, tls_context: ssl.SSLContext) -> Exception | None:
                """Log in and send both mails; returns the error of the service ``sendmail``, if any."""
                if config.smtp_port != _IMPLICIT_TLS_PORT:
                    server.starttls(context=tls_context)
                server.login(config.smtp_username or config.sender, password)

                prefix_map = {
                    "normal": "",
                    "private": "Private: ",
                    "avatar": "Avatar: ",
                }
                prefix = prefix_map.get((config.subject_mode or "normal").lower(), "")

                if config.caption_target.lower() == "subject" or config.caption_target.lower() == "both":
                    # #281: the prefix counts toward the FetLife subject limit (#146).
                    subject_caption = smart_truncate(
                        caption, platform_caption_limit("email") - len(prefix), ellipsis="..."
                    )
                    service_subject = f"{prefix}{subject_caption}"
                else:  # "body"
                    service_subject = f"{prefix}Photo upload"

                # Built outside the try below: a build error is always a certain failure.
                service_msg = _build_message(config.recipient, service_subject, caption).as_string()
                try:
                    server.sendmail(config.sender, [config.recipient], service_msg)
                except Exception as exc:  # classified by the caller; the QUIT that follows must not replace it
                    return exc

                if config.confirmation_to_sender:
                    try:
                        _send_confirmation(server, service_subject, caption)
                    except Exception as exc:  # the service mail was accepted; the copy cannot undo that
                        log_json(
                            logger,
                            logging.WARNING,
                            "email_confirmation_failed",
                            platform=self.platform_name,
                            error=describe_error(exc),
                        )
                return None

            def _send_emails() -> Exception | None:
                # Use the context manager so QUIT always runs and the
                # connection is closed even when sendmail raises mid-batch.
                # #97 stage 3: timeout from static config (was hard-coded 30);
                # the login user honors the wired email_server fields.
                timeout = get_static_config().service_limits.smtp.timeout_seconds or 30
                # The default context verifies the server certificate and host name.
                tls_context = ssl.create_default_context()
                send_finished = False
                send_error: Exception | None = None
                try:
                    with _open_smtp(config, timeout, tls_context) as server:
                        send_error = _converse(server, tls_context)
                        send_finished = True
                except Exception as exc:  # the QUIT on leaving the block can fail in any way
                    if not send_finished:
                        raise
                    log_json(
                        logger,
                        logging.WARNING,
                        "email_session_close_failed",
                        platform=self.platform_name,
                        error=describe_error(exc),
                    )
                return send_error

            send_error = await asyncio.to_thread(_send_emails)
            if send_error is not None:
                if _certainly_not_delivered(send_error):
                    raise send_error
                log_publisher_publish(
                    logger, self.platform_name, start, success=False, error=describe_error(send_error)
                )
                return PublishResult(
                    success=False, platform=self.platform_name, error=DELIVERY_UNCONFIRMED, ambiguous=True
                )
            log_publisher_publish(logger, self.platform_name, start, success=True)
            return PublishResult(success=True, platform=self.platform_name)
        except Exception as exc:
            from publisher_v2.services.publishers._sanitize import sanitize_publisher_error

            safe = sanitize_publisher_error(exc)
            log_publisher_publish(logger, self.platform_name, start, success=False, error=describe_error(exc))
            return PublishResult(success=False, platform=self.platform_name, error=safe)
