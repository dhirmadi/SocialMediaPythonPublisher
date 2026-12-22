"""Request body size cap (pure ASGI middleware).

Every HTTP request body is capped at 1 MiB, except the library upload, whose cap is
its configured upload limit plus the multipart envelope allowance. A declared
``Content-Length`` over the cap is answered with 413 before any body byte is read; a
body without one (chunked) is counted as it is received and refused with 413 once it
passes the cap.

Registered inside ``SecurityHeadersMiddleware`` (so the 413 carries the standard
headers) and outside the CSRF and tenant middleware (so an oversize body costs no
tenant resolution).
"""

from __future__ import annotations

from fastapi import HTTPException, status
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from publisher_v2.web.routers.library import _MULTIPART_OVERHEAD_BYTES, _get_max_upload_bytes
from publisher_v2.web.settings import get_runtime_settings

DEFAULT_MAX_BODY_BYTES = 1024 * 1024
UPLOAD_PATH = "/api/library/upload"


def _too_large(limit: int) -> str:
    return f"Request body too large. Maximum: {limit} bytes"


class BodyTooLargeError(HTTPException):
    """Raised from ``receive`` when a streamed body passes its cap; answered with 413."""

    def __init__(self, limit: int) -> None:
        """Build the 413 for a body over ``limit`` bytes."""
        super().__init__(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail=_too_large(limit))


class BodyLimitMiddleware:
    """Refuse request bodies over their cap with 413 ``{"detail": ...}``."""

    def __init__(self, app: ASGIApp, *, max_body_bytes: int = DEFAULT_MAX_BODY_BYTES) -> None:
        """Wrap ``app``; ``max_body_bytes`` is the cap for every path except the upload."""
        self.app = app
        self.max_body_bytes = max_body_bytes

    def _limit_for(self, scope: Scope) -> int:
        if scope.get("path") == UPLOAD_PATH:
            return _get_max_upload_bytes(get_runtime_settings(Request(scope))) + _MULTIPART_OVERHEAD_BYTES
        return self.max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Check the declared length, then count the streamed body against the cap."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        limit = self._limit_for(scope)
        declared = Request(scope).headers.get("content-length")
        if declared:
            try:
                declared_bytes = int(declared)
            except ValueError:
                declared_bytes = None
            if declared_bytes is not None and declared_bytes > limit:
                await self._refuse(scope, receive, send, limit)
                return

        received = 0
        exceeded = False
        response_started = False

        async def counting_receive() -> Message:
            nonlocal received, exceeded
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    exceeded = True
                    raise BodyTooLargeError(limit)
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal response_started
            if exceeded and not response_started:
                # The downstream answer to a body that passed the cap is replaced by the 413 below.
                return
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, counting_receive, guarded_send)
        except Exception:
            # Once the cap is passed, whatever the downstream raised while reading
            # (the 413 itself, or a wrapper around it) is answered with the 413.
            if not exceeded or response_started:
                raise
        if exceeded and not response_started:
            await self._refuse(scope, receive, send, limit)

    @staticmethod
    async def _refuse(scope: Scope, receive: Receive, send: Send, limit: int) -> None:
        response = JSONResponse({"detail": _too_large(limit)}, status_code=status.HTTP_413_CONTENT_TOO_LARGE)
        await response(scope, receive, send)
