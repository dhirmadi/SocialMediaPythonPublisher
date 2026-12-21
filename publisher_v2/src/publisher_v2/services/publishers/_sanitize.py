"""Clean up publisher error strings for ``PublishResult.error``.

Exception messages from SDKs can carry request details:
- Telegram URLs embed the bot identifier: ``https://api.telegram.org/bot<ID>/sendPhoto``
- SMTP server responses can echo the username/AUTH line.

``sanitize_publisher_error`` masks well-known patterns (its own plus the shared
``sanitize`` patterns) and trims length. The result is stored with the publish
record and returned to the admin UI; log lines use ``describe_error`` instead.
"""

from __future__ import annotations

import re

from publisher_v2.utils.logging import sanitize

_TELEGRAM_TOKEN_RE = re.compile(r"\bbot[0-9]{6,}:[A-Za-z0-9_-]{20,}", re.IGNORECASE)
_BEARER_RE = re.compile(r"(bearer)\s+[A-Za-z0-9._\-]+", re.IGNORECASE)
_BASIC_RE = re.compile(r"(basic)\s+[A-Za-z0-9+/=]+", re.IGNORECASE)
_AUTH_KV_RE = re.compile(r'(authorization|password|secret|token|api[_-]?key)\s*[:=]\s*["\']?\S+', re.IGNORECASE)
# Strip embedded URLs entirely — they often carry credentials in the path/query.
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)

_MAX_LEN = 200


def sanitize_publisher_error(exc: BaseException) -> str:
    """Return a redacted, length-capped representation of ``exc``."""
    raw = f"{type(exc).__name__}: {exc}"
    redacted = _TELEGRAM_TOKEN_RE.sub("bot<redacted>", raw)
    redacted = _BEARER_RE.sub(r"\1 <redacted>", redacted)
    redacted = _BASIC_RE.sub(r"\1 <redacted>", redacted)
    redacted = _AUTH_KV_RE.sub(r"\1=<redacted>", redacted)
    redacted = _URL_RE.sub("<url>", redacted)
    redacted = sanitize(redacted)
    if len(redacted) > _MAX_LEN:
        redacted = redacted[: _MAX_LEN - 1] + "…"
    return redacted
