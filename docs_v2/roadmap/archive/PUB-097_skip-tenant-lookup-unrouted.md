# PUB-097: Skip the Orchestrator Lookup for Unrouted Paths

| Field | Value |
|-------|-------|
| **ID** | PUB-097 |
| **Category** | Ops |
| **Priority** | P2 |
| **Effort** | XS |
| **Status** | Done |
| **Shipped date** | 2026-12-01 |
| **Issue** | [#364](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/364) |
| **Dependencies** | none |

**Verified:** PR [#365](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/365), merge commit `e689bbb`, deployed as v55 (promoted from staging v274, `683cd7c`); closes #364. 2205 passed / 2 skipped, coverage 94.02% overall, `web/middleware.py` 100%; ruff check + ruff format --check clean; mypy clean; CI 10/10 green. `code-reviewer` PASS WITH NITS (both applied), `security-auditor` PASS. AC1/AC2 tests verified red before the change. The release started cleanly with no migrations. Production observation, not a code gate: after a scanner hit on `fetlife.shibari.photo`, `org-prod` router logs should show no `POST /v1/runtime/by-host` from Publisher in that minute. No implementation summary was written; this Verified line and PR #365 carry it.

## User Story

As the owner, I want scanner traffic against Publisher to stop waking the orchestrator, so that bot
hits do not spend the shared Heroku Eco dyno-hour pool on two apps at once.

## Problem

`tenant_middleware` (`publisher_v2/src/publisher_v2/web/middleware.py`) runs before routing and calls
`get_config_source().get_config(host)` for every path except `/health*`. A request such as
`GET /.env` therefore triggers `/v1/runtime/by-host` (and `/v1/credentials/resolve`) against the
orchestrator whenever the 600 s runtime cache has expired, only for the request to end in a 404.
Since 2026-12-01 both production apps run on Eco dynos that sleep after 30 minutes idle and share one
1000-hour monthly pool, so each such request can wake the orchestrator too.

The same holds for a request whose path exists but whose method does not (`POST /`, `HEAD /`): it
resolves the tenant and then answers 405.

## Desired Outcome

Before resolving the tenant, the middleware checks the request against the app's own route table
(`route.matches(scope)` over `request.app.router.routes`). It resolves the tenant only on a full
match (path and method). On a partial match (path exists, method does not) or no match, it passes
the request straight to the router, which answers 405 or 404 as it does today for a known tenant.
The route table stays the single source of truth; no hand-kept path allowlist.

## Acceptance Criteria

- **AC1** — `GET /.env` and `GET /wp-admin/phpinfo.php` with a tenant host return 404 and never call
  `get_config`.
- **AC2** — A method the path does not accept (`POST /`) returns 405 and never calls `get_config`.
- **AC3** — Routed requests resolve the tenant exactly as today: `GET /`, an `/api/*` route and an
  `/auth/*` route each call `get_config` once with the request host.
- **AC4** — A routed request for an unknown host still returns `404 {"error": "Not found"}`, and that
  response still carries the security headers (the SEC-12 test moves off the unrouted `/api/images`).
- **AC5** — A routed request while the orchestrator is unavailable still returns
  `503 {"error": "Service unavailable"}`.
- **AC6** — `/health*` is unchanged: no tenant lookup.
- **AC7** — The tenant-factory singleton test drives the middleware through a real route instead of
  `/api/no-such-route` and keeps its assertions (the middleware registers the tenant service).
- **AC8** — Given this item ships, when its implementing PR merges, then #364 is closed with
  `Closes #364` in the PR body.

## Test Traceability

| AC | Test |
|----|------|
| AC1 | `publisher_v2/tests/web/test_tenant_middleware_unrouted.py::test_exempt_paths_skip_orchestrator_lookup` |
| AC2 | `publisher_v2/tests/web/test_tenant_middleware_unrouted.py::test_wrong_method_skips_orchestrator_lookup` |
| AC3 | `publisher_v2/tests/web/test_tenant_middleware_unrouted.py::test_routed_paths_resolve_tenant` |
| AC4 | `publisher_v2/tests/web/test_tenant_middleware_unrouted.py::test_routed_unknown_host_returns_tenant_404`, `publisher_v2/tests/web/test_middleware_order_correlation.py::TestMiddlewareOrder::test_unknown_tenant_404_carries_security_headers` |
| AC5 | `publisher_v2/tests/web/test_tenant_middleware_unrouted.py::test_routed_orchestrator_unavailable_returns_503` |
| AC6 | `publisher_v2/tests/web/test_tenant_middleware_unrouted.py::test_exempt_paths_skip_orchestrator_lookup` |
| AC7 | `publisher_v2/tests/test_tenant_factory_eviction.py::TestProcessFactorySingleton::test_middleware_and_shutdown_share_one_instance` |
| AC8 | PR body (`Closes #364`), checked by `/verify` |

## Accepted Behaviour Changes

Found by the security audit; both fail closed and are accepted.

- **Unknown hosts no longer get one uniform 404.** An unrouted path now answers with the router's
  `{"detail": "Not Found"}` 404 or `{"detail": "Method Not Allowed"}` 405 instead of the tenant
  `{"error": "Not found"}` 404, which shows the route table. That table is the same on every host and
  already visible on any real tenant. No tenant data is exposed, and for unrouted paths real and
  unknown hosts now answer alike.
- **Trailing-slash variants redirect before the tenant check.** `GET /api/images/list/` on an unknown
  host returns Starlette's `redirect_slashes` 307 to the same host without the slash (known tenants
  already got this). Following it reaches the routed path and the tenant 404. The Host echo only
  matters behind a shared cache that ignores Host, which Heroku's router is not.
- `HEAD` stays a 405 (FastAPI does not add `HEAD` to `GET` routes), now without a lookup.

## Out of Scope

- Blocking scanners before they reach Heroku (edge proxy). It needs the `shibari.photo` DNS zone moved
  and the orchestrator's Hetzner DNS integration rewritten.
- Changing the runtime cache TTL.
- Bots still wake Publisher itself; only the Publisher-to-orchestrator wake chain goes away.
