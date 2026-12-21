"""Route class that runs an endpoint's credential checks before its request body is read.

FastAPI reads and validates a declared JSON body before the endpoint function runs, so an
auth call inside the function only happens after the body has been parsed. Endpoints marked
with :func:`check_before_body` get their guard run first, in the same order the endpoint
itself calls the auth helpers; the endpoint keeps its own calls as well. Paths, response
models and the OpenAPI body schema are unchanged.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Coroutine
from typing import Any, TypeVar

from fastapi import Request, Response
from fastapi.routing import APIRoute

from publisher_v2.web.auth import require_admin, require_auth

Guard = Callable[[Request], Awaitable[None]]
_F = TypeVar("_F", bound=Callable[..., Any])

_GUARD_ATTR = "__guard_before_body__"


async def auth_then_admin(request: Request) -> None:
    """``require_auth`` then ``require_admin`` — the order most admin routes use."""
    await require_auth(request)
    require_admin(request)


async def admin_then_auth(request: Request) -> None:
    """``require_admin`` then ``require_auth`` — the voice-profile order."""
    require_admin(request)
    await require_auth(request)


def check_before_body(guard: Guard) -> Callable[[_F], _F]:
    """Mark an endpoint so :class:`GuardedRoute` runs ``guard`` before reading the body.

    Apply below the route decorator, so the mark is present when the route is built.
    """

    def mark(endpoint: _F) -> _F:
        setattr(endpoint, _GUARD_ATTR, guard)
        return endpoint

    return mark


class GuardedRoute(APIRoute):
    """``APIRoute`` that awaits an endpoint's marked guard before FastAPI parses the body.

    A guard's ``HTTPException`` goes through the app's exception handlers exactly as it
    would from inside the endpoint.
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        """Wrap the standard handler with the endpoint's guard, when it has one."""
        handler = super().get_route_handler()
        guard: Guard | None = getattr(self.endpoint, _GUARD_ATTR, None)
        if guard is None:
            return handler

        async def guarded_handler(request: Request) -> Response:
            await guard(request)
            return await handler(request)

        return guarded_handler
