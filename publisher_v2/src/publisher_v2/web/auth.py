"""Authentication and admin-mode guards for the FastAPI admin UI.

Two distinct layers, per ``.claude/rules/web-security.md``:

- ``require_auth`` — HTTP auth for machine clients (Bearer ``WEB_AUTH_TOKEN``
  or Basic ``WEB_AUTH_USER``/``WEB_AUTH_PASS``), also satisfied on its own by a
  valid admin cookie for same-origin browser admins (#91 SEC-3 decision b).
  Set ``WEB_REQUIRE_HEADER_AUTH_WITH_COOKIE`` for the strict mode that demands
  both. It fails closed when nothing is configured, unless
  ``WEB_ALLOW_UNAUTHENTICATED`` is explicitly set for local development.
- ``require_admin`` — admin mode, which Bearer/Basic auth alone never
  satisfies. It requires the signed ``pv2_admin`` cookie, minted solely by the
  Auth0 callback: Auth0 is the only admin login and no password login may be
  added back (#137).

The cookie is stateless and signed with the session secret, bound to the
request's tenant and host so it cannot be replayed across tenants (#91 SEC-1).
Revocation has two levers (#91 SEC-10): an in-process, bounded set of revoked
session ids, and ``WEB_ADMIN_COOKIE_EPOCH`` as the fleet-wide kill switch.
"""

import base64
import hmac
import logging
import os
import secrets

from fastapi import HTTPException, Request, Response, status
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from publisher_v2.config.web_env import load_web_and_auth0_from_env
from publisher_v2.core.exceptions import ConfigurationError

logger = logging.getLogger("publisher_v2.web.auth")


def _get_env(name: str) -> str | None:
    value = os.environ.get(name)
    if value is None or not str(value).strip():
        return None
    return value.strip()


def is_auth_enabled() -> bool:
    """Determine whether web auth is enabled based on environment variables.

    MVP rule:
      - If any of WEB_AUTH_TOKEN or (WEB_AUTH_USER and WEB_AUTH_PASS) is set,
        auth is considered enabled for mutating endpoints.
    """
    token = _get_env("WEB_AUTH_TOKEN")
    user = _get_env("WEB_AUTH_USER")
    pwd = _get_env("WEB_AUTH_PASS")
    return bool(token or (user and pwd))


def _require_header_auth_with_cookie() -> bool:
    """#91 (SEC-3): opt-in strict mode — header auth AND admin cookie."""
    return (_get_env("WEB_REQUIRE_HEADER_AUTH_WITH_COOKIE") or "").lower() in ("1", "true", "yes", "on")


def _allow_unauthenticated() -> bool:
    """Explicit dev opt-in to bypass auth when no backend is configured."""
    return (_get_env("WEB_ALLOW_UNAUTHENTICATED") or "").lower() in ("1", "true", "yes", "on")


async def require_auth(request: Request) -> None:
    """Enforce simple auth for mutating endpoints.

    Supports either:
      - Bearer token via WEB_AUTH_TOKEN, or
      - HTTP Basic auth via WEB_AUTH_USER / WEB_AUTH_PASS, or
      - An active admin cookie (signed) — for same-origin browser admins
        who already authenticated via /auth/callback (Auth0, the only admin login).

    Fail-closed: when no auth backend is configured AND admin mode is not
    configured AND WEB_ALLOW_UNAUTHENTICATED is not set, refuses the request.
    """
    if is_auth_enabled():
        # Header-based auth takes precedence for machine clients.
        auth_header = (request.headers.get("authorization") or "").strip()
        if auth_header:
            if _verify_bearer(auth_header) or _verify_basic(auth_header):
                return
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")
        # No header — fall through to admin cookie check below.

    # Browser admins authenticated via cookie are also allowed for mutating
    # routes. #91 (SEC-3, decision (b)): cookie-alone is the documented default;
    # WEB_REQUIRE_HEADER_AUTH_WITH_COOKIE=1 opts into requiring header auth
    # alongside the cookie when a header backend is configured.
    if is_admin_configured() and is_admin_request(request):
        if is_auth_enabled() and _require_header_auth_with_cookie():
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Header authentication required in addition to the admin cookie",
            )
        return

    if is_auth_enabled():
        # Backend exists but caller provided no valid credentials.
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")

    # No backend configured: require explicit opt-in.
    if _allow_unauthenticated():
        return
    if is_admin_configured():
        # Admin cookie required and was not present.
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=(
            "No auth backend configured. Set AUTH0_DOMAIN/AUTH0_CLIENT_ID for admin actions "
            "(#137: analyze, publish, keep, remove and delete accept nothing else), or "
            "WEB_AUTH_TOKEN / WEB_AUTH_USER+WEB_AUTH_PASS for read-only machine access."
        ),
    )


def _verify_bearer(auth_header: str) -> bool:
    token_cfg = _get_env("WEB_AUTH_TOKEN")
    if not token_cfg or not auth_header.lower().startswith("bearer "):
        return False
    provided = auth_header[7:].strip()
    if not provided:
        return False
    # #87 (SEC-9): compare bytes — compare_digest raises TypeError on
    # non-ASCII str input, which surfaced as a 500 instead of a 401.
    return hmac.compare_digest(provided.encode("utf-8"), token_cfg.encode("utf-8"))


def _verify_basic(auth_header: str) -> bool:
    user_cfg = _get_env("WEB_AUTH_USER")
    pass_cfg = _get_env("WEB_AUTH_PASS")
    if not (user_cfg and pass_cfg) or not auth_header.lower().startswith("basic "):
        return False
    b64 = auth_header[6:].strip()
    try:
        decoded = base64.b64decode(b64).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return False
    if ":" not in decoded:
        return False
    user, pwd = decoded.split(":", 1)
    # Constant-time compare on both components (bytes: see SEC-9 note above).
    return hmac.compare_digest(user.encode("utf-8"), user_cfg.encode("utf-8")) and hmac.compare_digest(
        pwd.encode("utf-8"), pass_cfg.encode("utf-8")
    )


# --- Admin-mode helpers (UI-level guard on top of HTTP auth) ---

ADMIN_COOKIE_NAME = "pv2_admin"

# #91 (SEC-10): in-process revocation of stateless cookies. Bounded and
# TTL-pruned (entries older than the max cookie TTL are useless — the
# signature has expired anyway). Per-process only; the epoch env var is the
# fleet-wide kill switch.
_REVOKED_SIDS: dict[str, float] = {}
_REVOKED_SIDS_MAX = 10_000


def _cookie_epoch() -> str:
    """Rotating WEB_ADMIN_COOKIE_EPOCH invalidates every outstanding cookie."""
    return (os.environ.get("WEB_ADMIN_COOKIE_EPOCH") or "").strip()


def _prune_revoked_sids() -> None:
    import time as _time

    cutoff = _time.time() - 3600  # max cookie TTL clamp
    stale = [sid for sid, ts in _REVOKED_SIDS.items() if ts < cutoff]
    for sid in stale:
        _REVOKED_SIDS.pop(sid, None)
    while len(_REVOKED_SIDS) > _REVOKED_SIDS_MAX:
        _REVOKED_SIDS.pop(next(iter(_REVOKED_SIDS)), None)


def revoke_admin_sid(sid: str) -> None:
    """Revoke a single admin session id in this process (#91 SEC-10).

    Cookies are stateless, so this is best-effort: the set is bounded and
    pruned on every call, and it is not shared with other dynos or workers.
    ``WEB_ADMIN_COOKIE_EPOCH`` is the fleet-wide equivalent.
    """
    import time as _time

    _prune_revoked_sids()
    _REVOKED_SIDS[sid] = _time.time()


def revoke_admin_request(request: Request) -> None:
    """Revoke the sid of the admin cookie presented on ``request`` (#91)."""
    payload = _load_admin_cookie(request.cookies.get(ADMIN_COOKIE_NAME))
    if payload and payload.get("sid"):
        revoke_admin_sid(str(payload["sid"]))


_ADMIN_COOKIE_SALT = "publisher_v2.admin_cookie.v1"
_ADMIN_COOKIE_MODE = "auth0"


def is_admin_configured() -> bool:
    """Check if admin mode is available. Auth0 is the only admin login (#137)."""
    return bool(_get_env("AUTH0_DOMAIN") and _get_env("AUTH0_CLIENT_ID"))


def _admin_cookie_ttl_seconds() -> int:
    """Admin cookie TTL clamped to [60s, 3600s] per .claude/rules/web-security.md."""
    raw = os.environ.get("WEB_ADMIN_COOKIE_TTL_SECONDS")
    try:
        value = int(raw) if raw is not None else 3600
    except ValueError:
        value = 3600
    return max(60, min(value, 3600))


def _cookie_secret() -> str:
    """Return the secret used to sign the admin cookie.

    Reuses the session secret (``WEB_SESSION_SECRET``, then ``SECRET_KEY``) so
    operators only need to configure one.

    #87 (SEC-5): ``WEB_DEBUG`` is a logging flag and must not enable a public
    signing secret, so the insecure development fallback needs its own explicit
    ``WEB_DEV_INSECURE_SECRET`` opt-in.

    Raises:
        RuntimeError: When no secret is configured and the insecure development
            fallback has not been opted into.
    """
    secret = os.environ.get("WEB_SESSION_SECRET") or os.environ.get("SECRET_KEY")
    if secret:
        return secret
    # #87 (SEC-5): WEB_DEBUG is a logging flag — it must not enable a public
    # signing secret. The insecure fallback needs its own explicit opt-in.
    if (os.environ.get("WEB_DEV_INSECURE_SECRET") or "").lower() in ("1", "true", "yes", "on"):
        return "dev_secret_do_not_use_in_prod"
    raise RuntimeError(
        "Missing WEB_SESSION_SECRET / SECRET_KEY required to sign admin cookies. "
        "Set one in the environment, or set WEB_DEV_INSECURE_SECRET=1 for local development."
    )


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(_cookie_secret(), salt=_ADMIN_COOKIE_SALT)


def _normalize_host(value: str | None) -> str | None:
    """Normalize a Host header / runtime host for binding comparisons."""
    if not value:
        return None
    return value.strip().lower() or None


def mint_admin_cookie_value(
    *,
    tenant: str | None = None,
    host: str | None = None,
    mode: str = "auth0",
    email: str | None = None,
) -> str:
    """Mint a signed admin-cookie payload bound to a tenant and host (SEC-1).

    Payload: {"sid", "tenant", "host", "mode", "email"?}. Signature and
    timestamp are embedded by URLSafeTimedSerializer. Exposed so tests can
    construct valid cookies. Only ``mode="auth0"`` exists (#137); any other
    mode raises ``ValueError``.
    """
    if mode != _ADMIN_COOKIE_MODE:
        raise ValueError(f"unsupported admin cookie mode: {mode!r}")
    payload: dict[str, str | None] = {
        "sid": secrets.token_urlsafe(16),
        "tenant": tenant,
        "host": _normalize_host(host),
        "mode": mode,
        "epoch": _cookie_epoch(),
    }
    if email:
        payload["email"] = email
    return _serializer().dumps(payload)


def _load_admin_cookie(token: str | None) -> dict | None:
    """Verify signature and age, then require the bound-payload shape.

    Legacy cookies (pre tenant/host binding) lack the required claims and are
    rejected. Returns the payload dict, or None when the cookie is invalid.
    """
    if not token:
        return None
    try:
        data = _serializer().loads(token, max_age=_admin_cookie_ttl_seconds())
    except SignatureExpired:
        return None
    except BadSignature:
        return None
    except Exception:  # pragma: no cover — defensive
        logger.warning("admin_cookie_decode_unexpected", exc_info=True)
        return None
    if not isinstance(data, dict):
        return None
    if not all(key in data for key in ("sid", "tenant", "host", "mode")):
        return None
    # #137: only Auth0-minted cookies are admin; old password cookies die at once.
    if data.get("mode") != _ADMIN_COOKIE_MODE:
        return None
    # #91 (SEC-10): epoch mismatch (rotated kill switch) and revoked sids fail.
    if str(data.get("epoch") or "") != _cookie_epoch():
        return None
    _prune_revoked_sids()
    if str(data.get("sid")) in _REVOKED_SIDS:
        return None
    return data


def request_binding(request: Request) -> tuple[str | None, str | None]:
    """Resolve the (tenant, host) pair the admin cookie must be bound to.

    Orchestrator mode: tenant middleware sets request.state.tenant/.host.
    Standalone mode: no tenant; the normalized Host header is the binding.
    """
    tenant = getattr(request.state, "tenant", None)
    host = getattr(request.state, "host", None) or request.headers.get("host")
    return tenant, _normalize_host(host)


def set_admin_cookie(
    response: Response,
    expires_in_seconds: int | None = None,
    *,
    secure: bool,
    tenant: str | None = None,
    host: str | None = None,
    mode: str = "auth0",
    email: str | None = None,
) -> None:
    """Set the signed admin-mode cookie on the response, bound to tenant/host.

    ``secure`` comes from the caller's :class:`RuntimeSettings` snapshot (#143).
    It used to be parsed here from ``WEB_SECURE_COOKIES`` with a truthy set that
    did not include ``"on"``, while the snapshot — and therefore HSTS — accepted
    it: ``WEB_SECURE_COOKIES=on`` sent HSTS but an admin cookie without
    ``Secure``. The parameter is keyword-only and has no default so that a new
    call site has to state which setting it means.
    """
    ttl = expires_in_seconds if expires_in_seconds is not None else _admin_cookie_ttl_seconds()
    response.set_cookie(
        key=ADMIN_COOKIE_NAME,
        value=mint_admin_cookie_value(tenant=tenant, host=host, mode=mode, email=email),
        max_age=ttl,
        httponly=True,
        secure=secure,
        samesite="strict",
        path="/",
    )


def clear_admin_cookie(response: Response) -> None:
    """Delete the admin cookie from the browser on ``response``.

    This only ends the session in that browser; use ``revoke_admin_request`` as
    well to invalidate the cookie server-side for anyone holding a copy.
    """
    response.delete_cookie(key=ADMIN_COOKIE_NAME, path="/")


def _current_admin_emails(request: Request) -> set[str]:
    """Lower-cased Auth0 admin allowlist in force for this request, resolved as the callback does.

    Orchestrator mode: the tenant's runtime config (``request.state.config.auth0``). Standalone
    mode: the Auth0 config built from the environment. Empty when no Auth0 config resolves.
    """
    cfg = getattr(request.state, "config", None)
    if cfg is not None:
        auth0 = getattr(cfg, "auth0", None)
    else:
        try:
            _web, auth0 = load_web_and_auth0_from_env()
        except ConfigurationError:
            return set()
    if auth0 is None:
        return set()
    return {e.lower() for e in auth0.admin_emails_list}


def is_admin_request(request: Request) -> bool:
    """Return True when the request carries a valid admin cookie for this tenant.

    Verifies the signed cookie AND its tenant/host binding (SEC-1), and that the
    cookie's ``email`` is on the Auth0 admin allowlist currently in force for the
    request (compared ignoring letter case). Returns False on missing, tampered,
    expired, legacy, or cross-tenant cookies, on cookies without an email, and
    on emails no longer on the allowlist.
    """
    payload = _load_admin_cookie(request.cookies.get(ADMIN_COOKIE_NAME))
    if payload is None:
        return False
    tenant, host = request_binding(request)
    if payload.get("tenant") != tenant:
        return False
    if payload.get("host") != host:
        return False
    email = payload.get("email")
    if not isinstance(email, str) or not email.strip():
        return False
    return email.strip().lower() in _current_admin_emails(request)


def _tenant_admin_available(request: Request) -> bool | None:
    """Per-tenant admin auth policy from the orchestrator runtime config.

    Returns None in standalone mode (no request.state.config); otherwise True
    only when the resolved tenant has Auth0 (a non-None auth0 config), the one
    admin login (#137).
    """
    cfg = getattr(request.state, "config", None)
    if cfg is None:
        return None
    return getattr(cfg, "auth0", None) is not None


def _strict_header_auth_satisfied(request: Request) -> bool:
    """False only in strict mode (``WEB_REQUIRE_HEADER_AUTH_WITH_COOKIE``) without valid header auth."""
    if not (is_auth_enabled() and _require_header_auth_with_cookie()):
        return True
    auth_header = (request.headers.get("authorization") or "").strip()
    return bool(auth_header and (_verify_bearer(auth_header) or _verify_basic(auth_header)))


def is_admin_session(request: Request) -> bool:
    """``require_admin``'s session rule without raising: a valid admin cookie, plus header auth in strict mode."""
    return is_admin_request(request) and _strict_header_auth_satisfied(request)


def require_admin(request: Request) -> None:
    """Enforce admin mode for web-triggered mutating actions.

    Orchestrator mode: the resolved tenant's runtime config decides whether
    any admin login exists for the tenant; a disabled tenant gets 403 even
    with a validly signed cookie. Standalone mode: env-based configuration.
    """
    tenant_policy = _tenant_admin_available(request)
    if tenant_policy is False:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin mode disabled for this tenant",
        )
    if tenant_policy is None and not is_admin_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Admin mode not configured",
        )
    if not is_admin_request(request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required",
        )
    # PUB-048 (AC1): strict mode is enforced here too, not only in
    # ``require_auth``, so a ``require_admin``-only call site cannot forget it.
    # Runs AFTER the cookie check above on purpose: no/invalid cookie must stay
    # 403, not 401. The header is re-verified rather than merely required to be
    # configured — ``require_auth``'s copy of this check is implicitly guarded
    # by "no Authorization header was presented at all", and dropping that guard
    # would 401 every valid header + valid cookie request.
    if not _strict_header_auth_satisfied(request):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Header authentication required in addition to the admin cookie",
        )
