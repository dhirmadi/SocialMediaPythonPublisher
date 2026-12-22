"""Request ID and one log line per request (pure ASGI middleware).

Gives every HTTP request an ID, which all lines logged while handling it carry and which is
returned in ``X-Correlation-ID``, and writes one ``http_request`` line when the request ends.
Registered last, so it wraps every other middleware and covers requests they refuse. Bodies
and responses pass through unbuffered.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from http import HTTPMethod

from fastapi.routing import iter_route_contexts
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.routing import Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from publisher_v2.utils.logging import correlation_id_var, elapsed_ms, log_json, now_monotonic, sanitize

logger = logging.getLogger("publisher_v2.web")

# #144: fullmatch, not match — "$" also matches just before a trailing newline,
# so "abc\n" passed and the newline reached the correlation id and every log line.
_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9._-]{1,128}")
# The method is free text on the wire; any other one is logged as ``OTHER``.
_METHODS = frozenset(HTTPMethod)


def _get_correlation_id(request: Request) -> str:
    """Echo X-Request-ID only when it is short, log/header-safe (#87 SEC-12) and unchanged by redaction."""
    header = request.headers.get("X-Request-ID")
    if header and _REQUEST_ID_RE.fullmatch(header) and sanitize(header) == header:
        return header
    return str(uuid.uuid4())


def _route_template(scope: Scope) -> str:
    """The path template of the request's route, never the path itself; ``unmatched`` without one.

    A request refused before routing has no route in its scope, so it is matched here against the
    app's routes, included routers resolved, with the router's own preference: the first full
    match, else the first route that knows the path but not the method. A failing lookup also gives
    ``unmatched``: it must not change the outcome of the request.
    """
    try:
        return _find_route_template(scope) or "unmatched"
    except Exception:
        return "unmatched"


def _find_route_template(scope: Scope) -> str | None:
    path = getattr(scope.get("route"), "path", None)
    if path:
        return str(path)
    partial: str | None = None
    for route in iter_route_contexts(scope["app"].routes):
        match, _ = route.matches(scope)
        if match is Match.FULL:
            return str(route.path)
        if match is Match.PARTIAL and partial is None:
            partial = str(route.path)
    return partial


class RequestLogMiddleware:
    """Set the request ID and log method, route template, status and duration of each request."""

    def __init__(self, app: ASGIApp) -> None:
        """Wrap ``app``."""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Run the request under its ID; log it once it has ended, however it ended."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        start = now_monotonic()
        correlation_id = _get_correlation_id(Request(scope))
        # Not reset afterwards: the server logs an unhandled error from this same task, after this returns.
        correlation_id_var.set(correlation_id)
        scope.setdefault("state", {})["correlation_id"] = correlation_id
        status: int | None = None

        async def send_with_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)["X-Correlation-ID"] = correlation_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        except asyncio.CancelledError:
            status = None
            raise
        except Exception:
            status = 500
            raise
        finally:
            if not (scope["path"].startswith("/health") and status is not None and status < 400):
                log_json(
                    logger,
                    logging.INFO,
                    "http_request",
                    method=scope["method"] if scope["method"] in _METHODS else "OTHER",
                    route=_route_template(scope),
                    status=status,
                    duration_ms=elapsed_ms(start),
                )
