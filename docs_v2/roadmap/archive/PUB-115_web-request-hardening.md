# PUB-115: Web Request Hardening: Authenticate Before Parsing, Bound Every Body

| Field | Value |
|-------|-------|
| **ID** | PUB-115 |
| **Category** | Web UI |
| **Priority** | P1 |
| **Effort** | S |
| **Status** | Done |
| **Dependencies** | — |

## User Story

As a platform maintainer, I want anonymous requests rejected before they cost memory or orchestrator calls, so that one client cannot exhaust a small dyno.

## Problem (re-checked against `b84383a`, 2026-12-21)

- Publish (`web/app.py:606-625`, `body: PublishRequest | None`), voice-profile (`web/app.py:934`, `body: VoiceProfileUpdateRequest`) and library move (`web/routers/library.py:878`, `body: LibraryMoveRequest`) declare a JSON body, so FastAPI reads and validates it before the handler's `require_auth`/`require_admin` calls run: invalid anonymous JSON returns 422, and a body of any size is read before rejection. No global body limit exists (upload has its own streaming limit, `library.py:641`).
- `SecurityHeadersMiddleware` (`web/middleware_security.py:176-195`) sets CSP, X-Frame-Options, nosniff, Referrer-Policy, HSTS, but no `Permissions-Policy` and no `Cache-Control` on API responses, some of which carry presigned URLs.
- `ORCHESTRATOR_BASE_URL` is accepted with any scheme (`config/source.py:262-269`).
- The login callback forwards the provider's `error` query value unencoded into `/?auth_error=` (`web/routers/auth.py:124-125`), and the page shows `"Authentication Error: " + authError` (`templates/index.html:2584-2586`, via `textContent`, so content spoofing, not script).
- Body models have no string length limits (`web/models.py:69-81`, `:143-146`, `routers/library.py:170-178`).

## Desired Outcome

Unauthenticated requests are refused before body parsing; bodies and strings are bounded; standard headers are present; login error text is fixed.

## Scope

**In scope:**
- Auth enforced before the body is read for the three JSON-body routes, by a custom `APIRoute` class (or equivalent) that runs the route's own auth order before FastAPI reads the body; a `Depends` is not sufficient. Handlers keep their existing in-body auth calls.
- Pure ASGI body-size middleware: 1 MiB for every request except `/api/library/upload`, whose cap is its existing upload limit plus multipart allowance; refuses on declared `Content-Length` and while streaming (chunked)
- `max_length` on body models
- `Cache-Control: no-store` on `/api/` responses that do not set their own; a restrictive `Permissions-Policy` on every response
- https required for the orchestrator URL outside localhost
- Callback `error` allow-list and fixed UI messages
- Matching wording in `.claude/rules/web-security.md` (owner-approved)

**Out of scope:**
- Rate limiting, host negative cache, readiness caching (PUB-053 #196, #198)
- The other items of #202 (this item covers only its callback allow-list)
- Changing any auth status code or order

## Acceptance Criteria

- AC1: Given an anonymous request (no credentials, and separately a wrong Bearer token) with invalid JSON to publish, voice-profile or library move, then the status equals the status the same request gets today with a valid body (401/403/503 per route; voice-profile keeps `require_admin` before `require_auth`; CSRF 403 first for cookie requests), never 422. The test derives the expected status by sending the valid body in the same setup.
- AC2: Given a request whose declared `Content-Length` exceeds 1 MiB on any route other than upload, then 413 before any body byte is read; given a chunked body (no `Content-Length`) that passes 1 MiB from an authenticated admin, then 413 and the handler never runs. Upload keeps working up to its own limit (a body over 1 MiB but within the upload limit is not refused by the middleware).
- AC3: Given any response (HTML, API, error, 413), then it carries `Permissions-Policy: camera=(), microphone=(), geolocation=(), payment=(), usb=()`; given any `/api/` response that set no `Cache-Control` itself, then it carries `Cache-Control: no-store`; the thumbnail route keeps its existing cache headers and ETag/304 behaviour (PUB-092).
- AC4: Given `ORCHESTRATOR_BASE_URL` with a scheme other than https on a host other than `localhost`, `127.0.0.1` or `::1`, then constructing the orchestrator config source raises `ConfigurationError` (the source is built lazily on first use, like the existing missing-token check, so every request fails until the URL is fixed); http on those local hosts and any https URL are accepted.
- AC5: Given a callback `error` value outside the allow-list (`access_denied`, `login_required`, `consent_required`, `interaction_required`, `unauthorized`), then the redirect is `/?auth_error=callback_failed`; an allow-listed value is passed through. The logged `auth_callback_error` event carries the mapped code and a description capped at 200 characters. The page maps every known `auth_error` code to a fixed message and shows a generic fixed message for any other value; the raw query value is never displayed.
- AC6: `publisher_v2/tests/web/test_route_auth_matrix.py` passes unchanged.
- AC7: Given an authenticated admin request with a string over its `max_length`, then 422 and nothing is published, stored or moved. Limits: `PublishRequest.platforms` ≤ 10 items of ≤ 32 chars; `caption` ≤ 4096; `captions` ≤ 10 entries, keys ≤ 32, values ≤ 4096; voice-profile entries ≤ 2200 chars (the existing ≤ 20 entries rule and its 400 stay); move `target_folder`/`source_folder` ≤ 64.
- AC8: No GitHub issue is closed by this item (#202 stays open for its other parts).

## Implementation Notes

- Auth status codes are a contract; keep today's order of 401, 403 and 503. Owner-approved: auth before body parsing and matching wording in `.claude/rules/web-security.md` (2026-12-05). Security audit required.
- Body-limit middleware sits inside `SecurityHeadersMiddleware` (so 413 gets headers) and outside CSRF/tenant middleware (so oversize bodies cost no orchestrator call).
- **Deploy check:** production and staging `ORCHESTRATOR_BASE_URL` use https.

## Related

- Source: full code review of 2026-12-05 at commit `636cb9a`.
- PUB-053 (#202 callback allow-list part), PUB-059, PUB-092, `.claude/rules/web-security.md`

## Change Log

- 2026-12-05 — Owner decision: auth-before-parsing and rule wording approved; each PR still gets a security audit.
- 2026-12-05 — Added the library-move body (also parsed before auth), and ACs for `Permissions-Policy` and `max_length`.
- 2026-12-21 — Hardened against `b84383a`: line refs; concrete limits (1 MiB, string lengths), header values, local-host list, callback allow-list; AC1 expected status derived from the valid-body request; AC2 chunked case and upload exemption; AC8 no issue closed. Status → Hardened.
- 2026-12-21 — AC4 wording: the config source is built lazily, so a bad URL fails every request rather than the boot (found in review). Intended order change recorded: a declared-oversize body (including upload) now gets 413 before auth, rate limit and CSRF.
- 2026-12-22 — Shipped in PR #416. Status Done; archived.
