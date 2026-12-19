"""Structured JSON logging with mandatory secret redaction.

Every log line the application emits goes through ``sanitize``, either directly
via ``log_json`` or via the ``SanitizingFilter`` that ``setup_logging`` attaches
to the root handler — the filter is what catches secrets logged by third-party
libraries (httpx, instagrapi) that never call our helpers. Use ``log_json``
rather than ``logger.info`` with an f-string so the payload stays machine
readable; never use ``print``.
"""

import asyncio
import json
import logging
import re
import time
from datetime import UTC, datetime
from typing import Any

# Patterns to redact sensitive data from ALL log output
SENSITIVE_PATTERNS = [
    # OpenAI API keys: sk-xxx, sk-proj-xxx, sk-org-xxx (new formats include hyphens)
    (re.compile(r"sk-[A-Za-z0-9_-]{20,}"), "[OPENAI_KEY_REDACTED]"),
    (re.compile(r"r8_[A-Za-z0-9]+"), "[REPLICATE_TOKEN_REDACTED]"),
    # Telegram bot token format: 123456789:ABC-xyz (digits:alphanumeric)
    (re.compile(r"[0-9]{6,}:[A-Za-z0-9_-]{20,}"), "[TELEGRAM_TOKEN_REDACTED]"),
    # Telegram API URLs containing bot token
    (re.compile(r"api\.telegram\.org/bot[^/\s]+"), "api.telegram.org/bot[REDACTED]"),
    # Dropbox tokens (start with sl.)
    (re.compile(r"sl\.[A-Za-z0-9_-]{100,}"), "[DROPBOX_TOKEN_REDACTED]"),
    # S3/R2 access key IDs (typically 16-128 alphanumeric chars)
    (re.compile(r"(?:access_key_id[\"':\s=]+)[A-Za-z0-9]{16,}"), "[S3_ACCESS_KEY_REDACTED]"),
    # S3/R2 secret access keys (long alphanumeric)
    (re.compile(r"(?:secret_access_key[\"':\s=]+)[A-Za-z0-9+/=]{20,}"), "[S3_SECRET_KEY_REDACTED]"),
    # R2/S3 endpoint URLs (may contain account IDs)
    (re.compile(r"https://[a-f0-9]{32}\.r2\.cloudflarestorage\.com"), "[R2_ENDPOINT_REDACTED]"),
    # #133: Instagram session material. instagrapi logs request/response bodies
    # at DEBUG and ERROR, and WEB_DEBUG=1 is enough to reach DEBUG in production.
    # Both the cookie form (sessionid=...) and the JSON/dict form
    # ("sessionid": "..."), which is the shape of Client.get_settings() and of
    # instagrapi's own `last_json` debug line.
    (re.compile(r"(sessionid)[\"']?\s*[=:]\s*[\"']?[^;,\s\"'}]+"), r"\1=[REDACTED]"),
    (re.compile(r"(csrftoken)[\"']?\s*[=:]\s*[\"']?[^;,\s\"'}]+"), r"\1=[REDACTED]"),
    (re.compile(r"(ds_user_id)[\"']?\s*[=:]\s*[\"']?[^;,\s\"'}]+"), r"\1=[REDACTED]"),
    (re.compile(r"IGT:2:[A-Za-z0-9+/=_-]+"), "[INSTAGRAM_BEARER_REDACTED]"),
]


def sanitize(message: str) -> str:
    """Redact sensitive patterns from a string."""
    sanitized = message
    for pattern, repl in SENSITIVE_PATTERNS:
        sanitized = pattern.sub(repl, sanitized)
    return sanitized


class SanitizingFilter(logging.Filter):
    """Logging filter that redacts sensitive data from ALL log records.

    This filter applies sanitization to:
    - The formatted message (record.msg after % formatting)
    - Any string arguments in record.args

    This catches secrets leaked by third-party libraries like httpx/httpcore
    that log HTTP URLs containing tokens.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """Redact secrets from ``record`` in place and always keep the record.

        Mutates ``record.msg`` and ``record.args``; nothing is ever dropped, so
        this filter changes content but never log volume.
        """
        # Sanitize the message
        if record.msg and isinstance(record.msg, str):
            record.msg = sanitize(record.msg)

        # Sanitize args if they exist
        if record.args:
            if isinstance(record.args, dict):
                record.args = {k: sanitize(str(v)) if isinstance(v, str) else v for k, v in record.args.items()}
            elif isinstance(record.args, tuple):
                record.args = tuple(sanitize(str(a)) if isinstance(a, str) else a for a in record.args)

        return True  # Always allow the record through (after sanitization)


def setup_logging(level: int = logging.INFO) -> None:
    """Configure logging with sanitization filter applied to ALL handlers.

    This ensures secrets are redacted from:
    - Our application logs
    - Third-party library logs (httpx, httpcore, telegram, etc.)
    """
    formatter = logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")

    # Create handler with sanitizing filter
    console = logging.StreamHandler()
    console.setFormatter(formatter)
    console.setLevel(level)
    console.addFilter(SanitizingFilter())  # Redact secrets from ALL output

    # Configure root logger
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(level)
    root.addHandler(console)

    # Reduce verbosity of HTTP client libraries (they log at INFO by default)
    # Even with sanitization, we don't need detailed HTTP logs in production
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("telegram").setLevel(logging.WARNING)
    # #133: instagrapi logs the username at INFO and full response bodies /
    # last_json at DEBUG. Nothing at INFO carries a password or session token,
    # but neither belongs in production logs. Left alone at DEBUG, which is
    # exactly when an operator is diagnosing a login failure and wants them.
    if level > logging.DEBUG:
        # CRITICAL, not WARNING: instagrapi dumps the full response body at
        # ERROR when a private response will not parse as JSON, which WARNING
        # does not suppress. Its own failures still reach us as exceptions.
        for _noisy in ("instagrapi", "private_request", "public_request"):
            logging.getLogger(_noisy).setLevel(logging.CRITICAL)


def log_json(logger: logging.Logger, level: int, message: str, **kwargs: Any) -> None:
    """Emit one JSON log line with ``message`` plus ``kwargs`` as fields.

    A ``timestamp`` field (UTC, ISO-8601) is added automatically and ``message``
    is sanitized. ``exc_info`` is treated as a logging directive rather than
    payload and forwarded to ``logger.log`` so tracebacks are rendered. All
    other keyword arguments must be JSON-serialisable.
    """
    # #87 (REL-8): exc_info is a logging directive, not payload — forward it to
    # logger.log so tracebacks actually appear instead of '"exc_info": true'.
    exc_info = kwargs.pop("exc_info", None)
    entry: dict[str, Any] = {
        "timestamp": datetime.now(UTC).isoformat(),
        "message": sanitize(message),
        **kwargs,
    }
    logger.log(level, json.dumps(entry), exc_info=exc_info)


_SAFE_ERROR_CODE = re.compile(r"(?:[A-Za-z_]{1,48}|\d{3})")


def safe_error_code(value: object) -> str | None:
    """Return ``value`` when it is a plain error-code token, else a fixed placeholder.

    A token is an exact ``str`` of 1-48 letters or underscores, or exactly three digits.
    Any other non-empty ``str`` (including ``str`` subclasses) becomes ``"unrecognised"``;
    ``None``, ``""`` and non-``str`` values give ``None``.
    """
    if not isinstance(value, str) or not value:
        return None
    if type(value) is str and _SAFE_ERROR_CODE.fullmatch(value):
        return value
    return "unrecognised"


def root_cause(exc: BaseException) -> BaseException:
    """The innermost ``__cause__`` of ``exc`` (``exc`` itself when it has none).

    The walk stops before an ``asyncio.CancelledError`` cause and returns the exception it caused,
    so a ``TimeoutError`` raised by ``asyncio.wait_for`` is reported as itself.
    """
    root = exc
    seen = {id(root)}
    while (
        root.__cause__ is not None
        and id(root.__cause__) not in seen
        and not isinstance(root.__cause__, asyncio.CancelledError)
    ):
        root = root.__cause__
        seen.add(id(root))
    return root


def describe_error(exc: BaseException) -> str:
    """Summarise an error as class, HTTP status and API error code; never its message (PUB-131 AC9).

    A wrapper (``AIServiceError``, ``StorageError``) is described by its innermost ``__cause__``.
    Messages can carry keys, endpoints or signed URLs, so they are never included.
    """
    root = root_cause(exc)
    status = getattr(root, "status_code", None)
    code = getattr(root, "code", None)
    response = getattr(root, "response", None)
    if isinstance(response, dict):  # botocore ClientError
        status = response.get("ResponseMetadata", {}).get("HTTPStatusCode", status)
        code = response.get("Error", {}).get("Code", code)
    parts = [type(root).__name__]
    if isinstance(status, int):
        parts.append(f"status={status}")
    safe_code = safe_error_code(code)
    if safe_code:
        parts.append(f"code={safe_code}")
    return " ".join(parts)


def now_monotonic() -> float:
    """Return a monotonically increasing timestamp suitable for measuring durations."""
    return time.perf_counter()


def elapsed_ms(start: float) -> int:
    """Return the elapsed time in integer milliseconds since ``start``."""
    return int((time.perf_counter() - start) * 1000)


def log_publisher_publish(
    logger: logging.Logger,
    platform: str,
    start: float,
    success: bool,
    error: str | None = None,
) -> None:
    """Emit a structured ``publisher_publish`` line with the elapsed duration.

    ``start`` must come from ``now_monotonic``. Logs at INFO when ``success`` is
    true and at ERROR otherwise, so a failed publish is visible without the
    caller choosing a level.
    """
    duration_ms = elapsed_ms(start)
    level = logging.INFO if success else logging.ERROR
    log_json(
        logger,
        level,
        "publisher_publish",
        platform=platform,
        duration_ms=duration_ms,
        success=success,
        error=error,
    )
