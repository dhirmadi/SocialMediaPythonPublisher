"""Security response-header middleware.

Adds defense-in-depth headers to every response:

- ``Content-Security-Policy``: blocks framing, restricts default sources to
  same-origin. #91 (SEC-8): ``script-src`` uses a per-request nonce instead of
  ``'unsafe-inline'`` — the template's single inline block carries the nonce.
  ``img-src``/``connect-src`` allow the tenant's own storage origin (#144), so
  the Full Size control can fetch the presigned URL without opening the page up
  to every https origin.
- ``Strict-Transport-Security``: sent when WEB_SECURE_COOKIES is enabled
  (i.e. production-like TLS deployments).
- ``X-Frame-Options: DENY``: legacy clickjacking guard for browsers that ignore
  CSP frame-ancestors.
- ``X-Content-Type-Options: nosniff``: prevents MIME sniffing on responses.
- ``Referrer-Policy: same-origin``: don't leak full URLs to third parties.
- ``Permissions-Policy``: camera, microphone, geolocation, payment and USB
  access are turned off for the page.
- ``Cache-Control: no-store`` on ``/api/`` responses that set no
  ``Cache-Control`` of their own (the thumbnail route sets its own).
"""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
from functools import lru_cache
from typing import Any
from urllib.parse import urlparse

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

from publisher_v2.utils.logging import log_json
from publisher_v2.web.settings import get_runtime_settings

logger = logging.getLogger("publisher_v2.web")

# #144: {storage} is the configured storage origin the Full Size control fetches
# from. It used to be a blanket ``https:``, which let any script on the page ship
# whatever it could read to any https origin.
_CSP_TEMPLATE = (
    "default-src 'self'; "
    "img-src 'self' data: blob:{storage}; "
    "script-src 'self' 'nonce-{nonce}'; "
    "style-src 'self' 'unsafe-inline'; "
    "connect-src 'self'{storage}; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self';"
)

# Dropbox hands out presigned links on rotating uc*.dropboxusercontent.com hosts.
_DROPBOX_CONTENT_ORIGINS = ("https://*.dropboxusercontent.com",)

# A CSP source must be a bare host[:port]. endpoint_url is operator- or, in
# orchestrated mode, tenant-supplied: an unvalidated netloc containing a space
# or a ";" would smuggle an extra source — or a whole extra directive, which
# browsers honour in FIRST-occurrence order, overriding the nonce script-src.
#
# Bracketed IPv6 is deliberately NOT accepted: CSP's host-source grammar has no
# IPv6 production, so a browser drops the whole source. Emitting one is worse
# than emitting nothing — it looks configured while behaving as 'self'.
_SAFE_NETLOC_RE = re.compile(r"[A-Za-z0-9.\-]+(?::[0-9]{1,5})?")
# A netloc longer than a legal DNS name is emitted twice per response (img-src
# and connect-src), so an absurd endpoint gives that tenant a CSP header large
# enough for a reverse proxy to answer with 502. 253 is the DNS name limit;
# the port adds at most 6.
_MAX_NETLOC_LEN = 253 + 6


@lru_cache(maxsize=128)
def _log_rejected_origin(scheme: str, fingerprint: str, tenant: str | None) -> None:
    """Warn once per distinct signal that an operator's storage origin was dropped.

    ``storage_origins_for_config`` runs on every response, so logging inline
    would give a single misconfigured tenant one WARNING per request forever.
    The lru_cache is the de-dup: a repeat call with the same arguments returns
    the memoised ``None`` without logging. Bounded, so an endpoint rotated in a
    loop cannot grow the cache — at the cost that the de-dup is per *value*, not
    per process: once 128 distinct signals evict an earlier one, that one warns
    again. Endpoints come from control-plane config rather than from anything a
    request can vary, so rotating past the bound needs orchestrator access.

    ``tenant`` is included because the event was otherwise unactionable: an
    operator saw that *some* tenant's origin was dropped, identified only by a
    hash of a value they would have to already know. A tenant id is not secret;
    the endpoint is, and it is still only ever logged as a fingerprint — enough
    to tell two broken endpoints apart, not enough to read either. ``scheme``
    comes from urlparse's ``[A-Za-z0-9+.-]`` grammar and is truncated. The
    netloc's *length* is deliberately not logged: on a userinfo-bearing endpoint
    that is a length oracle over a credential.
    """
    log_json(
        logger,
        logging.WARNING,
        "csp_storage_origin_rejected",
        scheme=scheme,
        endpoint=fingerprint,
        tenant=tenant,
    )


def _fingerprint(endpoint: str) -> str:
    return hashlib.sha256(endpoint.encode("utf-8", "replace")).hexdigest()[:8]


def storage_origins_for_config(config: Any, tenant: str | None = None) -> list[str]:
    """Origins a page backed by this config may fetch image bytes from.

    Managed storage: the configured endpoint origin. Dropbox: its content hosts.
    Anything unrecognised or unsafe: nothing extra, leaving the directives at
    ``'self'``.

    ``tenant`` only labels the rejection WARNING; it never reaches the policy.
    """
    if config is None:
        return []
    managed = getattr(config, "managed", None)
    endpoint = getattr(managed, "endpoint_url", None)
    if endpoint:
        try:
            parsed = urlparse(endpoint)
        except ValueError:
            # e.g. "http://[evil" — a malformed tenant endpoint must degrade to
            # 'self', not raise on every request for that tenant. This is the
            # most operator-visible failure, so it must be logged too.
            _log_rejected_origin("unparseable", _fingerprint(endpoint), tenant)
            return []
        netloc = parsed.netloc or ""
        if parsed.scheme in ("http", "https") and len(netloc) <= _MAX_NETLOC_LEN and _SAFE_NETLOC_RE.fullmatch(netloc):
            return [f"{parsed.scheme}://{parsed.netloc}"]
        # Degrading silently leaves an operator with a typo'd endpoint staring at
        # a browser console violation and no server-side signal.
        _log_rejected_origin((parsed.scheme or "")[:16], _fingerprint(endpoint), tenant)
        return []
    if getattr(config, "dropbox", None) is not None:
        return list(_DROPBOX_CONTENT_ORIGINS)
    return []


def _storage_origins(request: Request) -> list[str]:
    """This request's storage origins: the tenant's config, else the startup snapshot."""
    config = getattr(request.state, "config", None)
    if config is None:
        service = getattr(request.state, "web_service", None)
        config = getattr(service, "config", None)
    if config is not None:
        return storage_origins_for_config(config, tenant=getattr(request.state, "tenant", None))
    # Standalone: resolved once at startup, so a cold process still serves the
    # right policy on its very first page render.
    try:
        return list(request.app.state.csp_storage_origins or [])
    except (AttributeError, KeyError):
        return []


_HSTS_VALUE = "max-age=31536000; includeSubDomains"
_PERMISSIONS_POLICY_VALUE = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach the CSP nonce and the security response headers to every response.

    Must be installed outside the tenant middleware: the storage origins are
    read after the downstream call so this request's tenant config is available.
    """

    def __init__(self, app: ASGIApp, *, csp_template: str = _CSP_TEMPLATE) -> None:
        """Wrap ``app``, formatting ``csp_template`` per request.

        The template must contain the ``{nonce}`` and ``{storage}``
        placeholders; it is only overridden in tests.
        """
        super().__init__(app)
        self._csp_template = csp_template

    async def dispatch(self, request: Request, call_next):  # type: ignore[override]
        """Mint a per-request CSP nonce, then set the security headers on the response.

        The nonce is published as ``request.state.csp_nonce`` before the
        downstream call so the template renderer can stamp it on its inline
        script block. Headers are set with ``setdefault``, so a route that
        deliberately sent its own value keeps it. ``Strict-Transport-Security``
        is only added when secure cookies are enabled for this request.
        """
        # Per-request nonce, exposed to the template renderer via request.state.
        nonce = secrets.token_urlsafe(16)
        request.state.csp_nonce = nonce
        response = await call_next(request)
        # Resolved after the downstream call so tenant middleware has attached
        # this request's config.
        origins = _storage_origins(request)
        storage = "" if not origins else " " + " ".join(origins)
        response.headers.setdefault("Content-Security-Policy", self._csp_template.format(nonce=nonce, storage=storage))
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Permissions-Policy", _PERMISSIONS_POLICY_VALUE)
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        if get_runtime_settings(request).secure_cookies:
            response.headers.setdefault("Strict-Transport-Security", _HSTS_VALUE)
        return response
