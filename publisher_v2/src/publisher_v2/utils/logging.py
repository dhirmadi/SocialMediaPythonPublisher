"""Structured JSON logging with mandatory secret redaction.

``RedactingFormatter`` writes every record, whoever logged it, as one JSON object on one
physical line: ``timestamp``, ``level``, ``logger``, ``message``, the ``log_json`` fields, the
request ID (``correlation_id``) and, when there is one, the ``traceback``. Values are redacted
before they are serialised, so the line always parses. Use ``log_json`` rather than
``logger.info`` with an f-string so the fields stay separate; never use ``print``.
"""

import asyncio
import copy
import json
import logging
import math
import re
import sys
import threading
import time
import traceback
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

# Patterns to redact sensitive data from ALL log output. U+F0000 to U+F00FF are stand-ins for whitespace,
# see ``_redact_text``; two patterns also let a key or URL start right behind one.
SENSITIVE_PATTERNS = [
    # OpenAI API keys: sk-xxx, sk-proj-xxx, sk-org-xxx (new formats include hyphens)
    (re.compile(r"sk-[A-Za-z0-9_-]{20,}"), "[OPENAI_KEY_REDACTED]"),
    (re.compile(r"r8_[A-Za-z0-9]+"), "[REPLICATE_TOKEN_REDACTED]"),
    # Telegram bot token format: 123456789:ABC-xyz (digits:alphanumeric)
    (re.compile(r"(?<![0-9])[0-9]{6,}:[A-Za-z0-9_-]{20,}"), "[TELEGRAM_TOKEN_REDACTED]"),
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
    # key=value / "key": "value" pairs. The key is up to twelve ``<alnum>_`` segments followed by
    # one of the listed names, and must end on a word boundary (``password_reset_url`` is left alone).
    # A value already replaced by an earlier, more specific pattern keeps that marker, unless the value
    # goes on behind it after a stand-in.
    (
        re.compile(
            r"((?<![A-Za-z0-9_])(?:(?<=[\U000F0000-\U000F00FF])_)?(?:[A-Za-z0-9]{1,32}_){0,12}"
            r"(?:password|passwd|pwd|auth_pass|secret|api_key|apikey|token|access_key_id|access_key)"
            r"\b[\"']?\s*[:=]\s*[\"']?)(?!\[[A-Z0-9_]*REDACTED\](?![\U000F0000-\U000F00FF]))[^\s\"',;&{}]+",
            re.IGNORECASE,
        ),
        r"\1[REDACTED]",
    ),
    # Authorization header values (Bearer / Basic scheme kept).
    (
        re.compile(r"(\bauthorization[\"']?\s*[:=]\s*[\"']?(?:bearer|basic)\s+)[^\s\"',;]+", re.IGNORECASE),
        r"\1[REDACTED]",
    ),
    # URL userinfo: scheme://user:<value>@host
    (
        re.compile(r"((?:\b[A-Za-z][A-Za-z0-9+.-]{0,31}|[\U000F0000-\U000F00FF])://[^\s:/@]+:)[^\s@/]+(@)"),
        r"\1[REDACTED]\2",
    ),
    # Presigned URL query values.
    (re.compile(r"(\bX-Amz-(?:Signature|Credential|Security-Token)=)[^&\s\"']+", re.IGNORECASE), r"\1[REDACTED]"),
]


def sanitize(message: str) -> str:
    """Redact sensitive patterns from a string."""
    sanitized = message
    for pattern, repl in SENSITIVE_PATTERNS:
        sanitized = pattern.sub(repl, sanitized)
    return sanitized


# Whitespace other than the plain space, each with a private-use stand-in the patterns treat as text.
_INNER_WHITESPACE = "\t\n\x0b\x0c\r\x1c\x1d\x1e\x1f\x85\xa0\u1680" + "".join(map(chr, range(0x2000, 0x200B)))
_INNER_WHITESPACE += "\u2028\u2029\u202f\u205f\u3000"
_STAND_INS = "".join(chr(0xF0000 + i) for i in range(len(_INNER_WHITESPACE)))
_HAS_INNER_WHITESPACE = re.compile(f"[{_INNER_WHITESPACE}]")
_TO_STAND_IN = str.maketrans(_INNER_WHITESPACE, _STAND_INS)
_FROM_STAND_IN = str.maketrans(_STAND_INS, _INNER_WHITESPACE)
# The S3 markers replace the key as well, so what follows one is matched on the marker itself.
_S3_VALUE_REST = re.compile(f"(\\[S3_[A-Z_]+_REDACTED\\])[{_STAND_INS}][^\\s\"',;&{{}}]*")


def _redact_text(text: str) -> str:
    """``sanitize`` for a field, where only a plain space ends a value.

    The text is masked as it is, so whitespace next to a separator is understood, and then with other
    whitespace replaced by stand-ins, so a newline or tab inside a value does not end it.
    """
    masked = sanitize(text)
    if not _HAS_INNER_WHITESPACE.search(masked):
        return masked
    masked = _S3_VALUE_REST.sub(r"\1", sanitize(masked.translate(_TO_STAND_IN)))
    return masked.translate(_FROM_STAND_IN)


#: ID of the request or workflow run being handled; the formatter adds it to every line.
correlation_id_var: ContextVar[str | None] = ContextVar("correlation_id", default=None)


def current_correlation_id() -> str | None:
    """The ID of the request or workflow run in progress, or None outside one."""
    return correlation_id_var.get()


_REDACTED = "[REDACTED]"
_REDACTED_MARKER = re.compile(r"\[[A-Z0-9_]*REDACTED\]")
# Keys whose value is masked whatever it is: the names of the key=value pattern above (alone or
# after a separator), the S3 and session keys with any prefix, and the authorization key.
_SENSITIVE_KEY = re.compile(
    r"(?:(?<![A-Za-z0-9])(?:password|passwd|pwd|auth_pass|secret|api_key|apikey|token|access_key_id|access_key"
    r"|authorization)|access_key_id|secret_access_key|sessionid|csrftoken|ds_user_id)[\s:=]*\Z",
    re.IGNORECASE,
)


def _redact_key(key: Any) -> Any:
    # A tuple would become a list, which cannot be a key; it gets its type name like other non-JSON keys.
    return type(key).__name__ if isinstance(key, tuple) else redact_fields(key)


def _redact_item(key: object, value: Any) -> Any:
    if (
        isinstance(key, str)
        and _SENSITIVE_KEY.search(key)
        and value is not None
        and not isinstance(value, bool)
        and not (isinstance(value, str) and _REDACTED_MARKER.fullmatch(value))
    ):
        return _REDACTED
    return redact_fields(value)


def redact_fields(value: Any) -> Any:
    """Return ``value`` as redacted JSON types, at any depth.

    Strings are masked by ``_redact_text``, exceptions become ``describe_exception`` and the value under a
    sensitive key becomes ``[REDACTED]`` (None, booleans and existing markers are kept). NaN and the
    infinities become strings; a value that is not a JSON type becomes its type name.
    """
    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, dict):
        return {_redact_key(k): _redact_item(k, v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact_fields(v) for v in value]
    if value is None or isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else json.dumps(value)
    if isinstance(value, BaseException):
        return describe_exception(value)
    return type(value).__name__


_DOMAIN = re.compile(r"[A-Za-z0-9.-]{1,253}")


def mask_email(value: object) -> str:
    """First character and domain of an address (``e***@example.com``); ``***`` for anything else."""
    if not isinstance(value, str) or value.count("@") != 1:
        return "***"
    local, domain = value.split("@")
    return f"{local[0]}***@{domain}" if local and _DOMAIN.fullmatch(domain) else "***"


# One or more ``@`` between characters that can be part of an address. A match starts only at the
# start of such a run, and the runs are possessive, so the time is linear in the length of the text.
_ADDRESS_CHAR = r"[^\s@<>()\[\],;:\"]"
_ADDRESS = re.compile(f"(?<!{_ADDRESS_CHAR}){_ADDRESS_CHAR}++(?:@{_ADDRESS_CHAR}++)+")


def mask_emails(text: str) -> str:
    """``text`` with every address-shaped part replaced by its ``mask_email`` form."""
    return _ADDRESS.sub(lambda match: mask_email(match[0].strip("'")), text)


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


def _add_filter_once(handler: logging.Handler) -> None:
    if not any(isinstance(f, SanitizingFilter) for f in handler.filters):
        handler.addFilter(SanitizingFilter())


def _adopt_handler(handler: logging.Handler) -> None:
    """Give ``handler`` the ``RedactingFormatter`` and the filter, once."""
    if not isinstance(handler.formatter, RedactingFormatter):
        handler.setFormatter(RedactingFormatter())
    _add_filter_once(handler)


def _log_uncaught(exc_type: type[BaseException], exc: BaseException, tb: Any) -> None:
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc, tb)
        return
    log_json(logging.getLogger(), logging.CRITICAL, "uncaught_exception", exc_info=(exc_type, exc, tb))


def _log_uncaught_thread(args: threading.ExceptHookArgs) -> None:
    if args.exc_type is SystemExit:
        return
    if issubclass(args.exc_type, KeyboardInterrupt) or args.exc_value is None:
        threading.__excepthook__(args)
        return
    log_json(
        logging.getLogger(),
        logging.CRITICAL,
        "uncaught_exception",
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
    )


#: Third-party loggers held at WARNING whatever level ``setup_logging`` is given.
_PINNED_LOGGERS = (
    "httpx",
    "httpcore",
    "telegram",
    "openai",
    "botocore",
    "aiobotocore",
    "urllib3",
    "authlib",
    # Its per-request INFO line is replaced by the ``http_request`` line of ``web/middleware_request_log.py``.
    "uvicorn.access",
)


def setup_logging(level: int = logging.INFO) -> None:
    """Configure process-wide logging; safe to call more than once.

    - one root ``StreamHandler`` with ``RedactingFormatter`` and ``SanitizingFilter``;
    - the ``uvicorn`` / ``uvicorn.access`` handlers adopt the same formatter and filter;
    - warnings and uncaught exceptions (main thread and threads) are logged through the root
      logger, and handler errors are not echoed to stderr;
    - HTTP and SDK client loggers and ``uvicorn.access`` are held at WARNING.
    """
    console = logging.StreamHandler()
    console.setFormatter(RedactingFormatter())
    console.setLevel(level)
    console.addFilter(SanitizingFilter())

    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(level)
    root.addHandler(console)

    for name in ("uvicorn", "uvicorn.access"):
        for handler in logging.getLogger(name).handlers:
            _adopt_handler(handler)

    logging.captureWarnings(True)
    logging.raiseExceptions = False
    sys.excepthook = _log_uncaught
    threading.excepthook = _log_uncaught_thread

    for name in _PINNED_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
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


#: Record attribute that carries the redacted ``log_json`` entry to the formatter.
_FIELDS_ATTR = "_log_json_entry"


def log_json(logger: logging.Logger, level: int, message: str, **kwargs: Any) -> None:
    """Emit one JSON log line with ``message`` plus ``kwargs`` as fields.

    A ``timestamp`` field (UTC, ISO-8601) is added automatically and the whole entry goes through
    ``redact_fields``, so any value is accepted; when the fields still cannot be written (nested too
    deep, for example) the line has ``fields_error``, the error's class, instead. ``exc_info`` is treated as a logging directive
    rather than payload and forwarded to ``logger.log`` so tracebacks are rendered. The record's
    own message is the entry as a JSON string. Nothing is done when ``level`` is not enabled.
    """
    if not logger.isEnabledFor(level):
        return
    # #87 (REL-8): exc_info is a logging directive, not payload — forward it to
    # logger.log so tracebacks actually appear instead of '"exc_info": true'.
    exc_info = kwargs.pop("exc_info", None)
    timestamp = datetime.now(UTC).isoformat()
    try:
        entry = redact_fields({"timestamp": timestamp, "message": message, **kwargs})
        text = json.dumps(entry)
    except Exception as err:
        event = _redact_text(message) if isinstance(message, str) else type(message).__name__
        entry = {"timestamp": timestamp, "message": event, "fields_error": type(err).__name__}
        text = json.dumps(entry)
    logger.log(level, text, exc_info=exc_info, extra={_FIELDS_ATTR: entry})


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


def describe_exception(exc: BaseException) -> str:
    """Summarise one exception as class, HTTP status and API error code; never its message.

    Unlike ``describe_error`` this does not walk ``__cause__``: it describes ``exc`` itself, which
    is what each level of a rendered traceback needs.
    """
    status = getattr(exc, "status_code", None)
    code = getattr(exc, "code", None)
    response = getattr(exc, "response", None)
    if isinstance(response, dict):  # botocore ClientError
        status = response.get("ResponseMetadata", {}).get("HTTPStatusCode", status)
        code = response.get("Error", {}).get("Code", code)
    parts = [type(exc).__name__]
    if isinstance(status, int):
        parts.append(f"status={status}")
    safe_code = safe_error_code(code)
    if safe_code:
        parts.append(f"code={safe_code}")
    return " ".join(parts)


def describe_error(exc: BaseException) -> str:
    """Summarise an error as class, HTTP status and API error code; never its message.

    A wrapper (``AIServiceError``, ``StorageError``) is described by its innermost ``__cause__``.
    Messages can carry keys, endpoints or signed URLs, so they are never included.
    """
    return describe_exception(root_cause(exc))


_CAUSE_SEPARATOR = "\nThe above exception was the direct cause of the following exception:\n\n"
_CONTEXT_SEPARATOR = "\nDuring handling of the above exception, another exception occurred:\n\n"


def _chain(exc: BaseException, seen: set[int]) -> list[tuple[str, BaseException]]:
    """``(separator, exception)`` pairs in print order: outermost cause/context first, ``exc`` last."""
    levels: list[tuple[str, BaseException]] = []
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if current.__cause__ is not None:
            link, nxt = _CAUSE_SEPARATOR, current.__cause__
        elif current.__context__ is not None and not current.__suppress_context__:
            link, nxt = _CONTEXT_SEPARATOR, current.__context__
        else:
            link, nxt = "", None
        # ``link`` is printed between ``nxt`` and ``current`` (so before ``current``); it is dropped
        # when ``nxt`` was already rendered.
        levels.append((link if nxt is not None and id(nxt) not in seen else "", current))
        current = nxt
    levels.reverse()
    return levels


def _render(exc: BaseException, seen: set[int]) -> str:
    out: list[str] = []
    for separator, level in _chain(exc, seen):
        out.append(separator)
        out.append("Traceback (most recent call last):\n")
        out.extend(traceback.format_tb(level.__traceback__))
        out.append(describe_exception(level) + "\n")
        if isinstance(level, BaseExceptionGroup):
            for index, member in enumerate(level.exceptions, start=1):
                out.append(f"  +---------------- {index} ----------------\n")
                body = _render(member, seen)
                out.extend(f"    | {line}\n" for line in body.splitlines())
    return "".join(out)


def render_traceback(exc: BaseException) -> str:
    """Render ``exc`` and its chain with frames kept and each exception line from ``describe_exception``.

    Messages, notes, ``SyntaxError`` text and locals are never rendered.
    """
    return _render(exc, set())


def _chain_members(exc: BaseException) -> list[BaseException]:
    """Every exception reachable from ``exc`` through cause, context and group members."""
    found: list[BaseException] = []
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        found.append(current)
        for linked in (current.__cause__, current.__context__):
            if linked is not None:
                pending.append(linked)
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
    return found


#: Exception text shorter than this is left in the message.
_MIN_REMOVED_TEXT = 4


def _describe_one(value: object) -> object:
    return describe_exception(value) if isinstance(value, BaseException) else value


def _describe_arg(value: object) -> object:
    """Describe an exception argument, or exceptions one level inside a list, tuple, set or dict."""
    if isinstance(value, BaseException):
        return describe_exception(value)
    if isinstance(value, list | tuple | set | frozenset) and any(isinstance(v, BaseException) for v in value):
        items = [_describe_one(v) for v in value]
        if isinstance(value, list):
            return items
        if isinstance(value, tuple):
            return tuple(items)
        return set(items)
    if isinstance(value, dict) and any(isinstance(v, BaseException) for v in value.values()):
        return {k: _describe_one(v) for k, v in value.items()}
    return value


def _remove_texts(value: Any, texts: list[str]) -> Any:
    """``value`` with every one of ``texts`` cut out of its strings, at any depth."""
    if isinstance(value, str):
        for text in texts:
            value = value.replace(text, "")
        return value
    if isinstance(value, dict):
        return {_remove_texts(k, texts): _remove_texts(v, texts) for k, v in value.items()}
    if isinstance(value, list):
        return [_remove_texts(v, texts) for v in value]
    return value


#: Keys the formatter writes itself; an entry's own field of that name becomes ``field_<name>``.
_OWNED_KEYS = frozenset({"level", "logger", "traceback", "stack"})


class RedactingFormatter(logging.Formatter):
    """Write a record as one JSON object on one line, without exception text.

    The keys are ``timestamp``, ``level``, ``logger`` and ``message``, then the ``log_json`` fields,
    ``correlation_id``, ``traceback`` (from ``render_traceback``) and ``stack``. Exception arguments
    are replaced by ``describe_exception``, and the ``str``/``repr`` (four or more characters) of
    each exception in the logged chain is removed from the message and the fields. Strings are
    redacted before serialisation. Other ``extra=`` attributes are not written.
    """

    def format(self, record: logging.LogRecord) -> str:
        """Format ``record``; on any internal failure return a fixed line without record content."""
        try:
            return self._format(record)
        except Exception as err:
            return json.dumps(
                {
                    "timestamp": datetime.now(UTC).isoformat(),
                    "level": "ERROR",
                    "logger": sanitize(record.name),
                    "message": "log format error",
                    "error": describe_exception(err),
                }
            )

    def _message(self, record: logging.LogRecord) -> str:
        clean = copy.copy(record)
        clean.msg = _describe_arg(record.msg)
        if isinstance(record.args, tuple):
            clean.args = tuple(_describe_arg(a) for a in record.args)
        elif isinstance(record.args, dict):
            clean.args = {k: _describe_arg(v) for k, v in record.args.items()}
        return clean.getMessage()

    def _format(self, record: logging.LogRecord) -> str:
        exc_info = record.exc_info
        exc: BaseException | None = None
        if isinstance(exc_info, BaseException):
            exc = exc_info
        elif isinstance(exc_info, tuple) and len(exc_info) >= 2 and isinstance(exc_info[1], BaseException):
            exc = exc_info[1]

        # The entry comes from the record attribute: the handler's filter rewrites ``record.msg``.
        entry = record.__dict__.get(_FIELDS_ATTR)
        fields: dict[str, Any] = dict(entry) if entry is not None else {"message": self._message(record)}
        if exc is not None:
            # Strings shorter than four characters are kept so ordinary digits and words survive.
            texts = [
                text
                for member in _chain_members(exc)
                for text in (repr(member), str(member))
                if len(text) >= _MIN_REMOVED_TEXT
            ]
            fields = {key: _remove_texts(value, texts) for key, value in fields.items()}
        if entry is None:
            fields["message"] = sanitize(fields["message"])
        elif exc is not None:  # ``log_json`` redacted the entry; removing text can join what was apart
            fields = redact_fields(fields)

        timestamp = fields.pop("timestamp", None) or datetime.fromtimestamp(record.created, UTC).isoformat()
        correlation_id = fields.pop("correlation_id", None) or current_correlation_id()
        line: dict[str, Any] = {
            "timestamp": timestamp,
            "level": record.levelname,
            "logger": sanitize(record.name),
            "message": fields.pop("message"),
        }
        for key, value in fields.items():
            line[f"field_{key}" if key in _OWNED_KEYS else key] = value
        if correlation_id:
            line["correlation_id"] = correlation_id
        if exc is not None:
            line["traceback"] = sanitize(render_traceback(exc).rstrip("\n"))
        if record.stack_info:
            line["stack"] = sanitize(self.formatStack(record.stack_info))
        return json.dumps(line)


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


# ``logging.lastResort`` writes while no handler is configured; give it the same formatting.
if logging.lastResort is not None:
    _adopt_handler(logging.lastResort)
