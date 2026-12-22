# PUB-114: Revocation Takes Effect Within a Stated Bound

| Field | Value |
|-------|-------|
| **ID** | PUB-114 |
| **Category** | Foundation |
| **Priority** | P1 |
| **Effort** | M |
| **Status** | Done |
| **Dependencies** | — |

## User Story

As a platform maintainer, I want suspended tenants and removed admins to lose access within a stated time, so that access always follows the current configuration.

## Problem (re-checked against `bfc9a7e`, 2026-12-22)

- A 404 sets a negative cache but does not evict the cached runtime config (`config/source.py:385-388`). Once the negative entry expires and the orchestrator then fails, the suspended tenant is served again from the old entry with its old credentials and admin list. `OrchestratorUnavailableError` and any other exception (`:394-404`) serve a stale entry with no age limit, and nothing is logged beyond a counter.
- The admin cookie (`web/auth.py:253-278`, `:365-377`) is checked for signature, tenant and host only; removing an email from the Auth0 allowlist does not end that admin's access until the cookie expires (up to its TTL, default one hour).
- `prune_expired` (`db/caption_store.py:145-192`) keeps the 20 newest rows per tenant across all platforms, not per platform: a quiet platform's history can be pruned to zero by traffic on another.
- The CLI always uses tenant `default` (`core/workflow.py:90`), so with a shared database it does not share dedup or history with the web app's tenant.

## Desired Outcome

Revocation is effective within a stated bound.

## Scope

**In scope:**
- Evict the cached runtime config on 404 (and on "not bound to publisher_v2")
- Serve stale only for `OrchestratorUnavailableError`, only up to **3600 s past the entry's freshness expiry** (owner decision 2026-12-22), and log each stale serve
- Any other fetch/parse failure is not masked by stale data
- Re-check the cookie's email against the current allowlist on each admin check
- Per-platform retention floor
- CLI `--tenant`; refuse a shared database without one (owner decision 2026-12-22)

**Out of scope:**
- Posted-state file tenancy (PUB-054)
- The general negative cache and single-flight (PUB-053 #196); the cache merge (PUB-053 #289)

## Acceptance Criteria

- AC1: Given a cached config for a host and a later 404 for it, when the negative entry has expired and the orchestrator then fails (`OrchestratorUnavailableError`), then the host is not served (`OrchestratorUnavailableError` is raised, not the old config). Same for "not bound to publisher_v2".
- AC2: Given a cached config past its freshness and an `OrchestratorUnavailableError`, then the stale config is served while the entry is at most 3600 s past its freshness expiry, and each stale serve logs a WARNING `runtime_config_stale_served` with the host and the whole-second age past expiry (no config content); beyond 3600 s, `OrchestratorUnavailableError` is raised and nothing stale is served.
- AC3: Given a cached config past its freshness and a fetch that fails with anything other than `OrchestratorUnavailableError` or `TenantNotFoundError` (for example a parse or validation error, or a `ConfigurationError`), then no stale config is served: the error surfaces as `OrchestratorUnavailableError` (as it does today with no cache), and the event is logged with `describe_error` only.
- AC4: Given an admin cookie minted for email A and A later removed from the tenant's Auth0 allowlist (the runtime config now carries the new list), then that cookie no longer counts as admin: `GET /api/admin/status` reports not admin and admin-gated routes answer exactly as for a request without a cookie. The check is case-insensitive. A cookie without an email claim no longer counts as admin (one re-login after deploy). Standalone mode uses its env allowlist the same way.
- AC5: Given a tenant with 30 rows older than the retention window on a quiet platform and 200 such rows on a busy one, when `prune_expired` runs with the default floor of 20, then each platform keeps exactly its 20 newest rows; other tenants are untouched. Works on SQLite and PostgreSQL.
- AC6: every expected status in `test_route_auth_matrix.py` is unchanged; no change weakens `require_admin` or `require_auth`. Test fixtures that mint admin cookies (shared web fixtures, the matrix, e2e conftest and direct `mint_admin_cookie_value` calls) add an `email` claim and the matching allowlist entry, which the new cookie contract requires; no assertion changes.
- AC7: Given the CLI with a database and `--tenant X`, then caption history and publish records are read and written under `X`. Given a database and no `--tenant`, when any `pv2_*` table with a tenant column holds a row whose tenant is not `default`, then the CLI exits with code 2 and a message naming `--tenant`, before any publish, AI call or write. Given no database, or a database holding only `default` rows, then behaviour is unchanged.
- AC8: No GitHub issue is closed (#202 stays open for its other parts).

## Implementation Notes

- Stale cap: a module constant `STALE_MAX_AGE_SECONDS = 3600`; the cache needs each entry's expiry (or fetch time) to compute the age. Keep the existing stale counter.
- Allowlist: the callback already passes the email to `mint_admin_cookie_value`; `is_admin_request` compares it with the allowlist resolved the same way the callback resolves it (orchestrated: `request.state.config.auth0`; standalone: env). Touches auth enforcement: owner-approved (2026-12-05); security audit required.
- Retention: row_number per platform or a per-platform loop; keep the existing signature and log line.
- CLI: `--tenant` flag; the check queries tenant columns read-only.

## Related

- Source: full code review of 2026-12-05 at commit `636cb9a`. Paths are relative to `publisher_v2/src/publisher_v2/` unless they start at the repo root.
- PUB-053 (#196, #202 stale ceiling and retention floor, #289), PUB-054, PUB-100, PUB-101

## Change Log

- 2026-12-05 — Owner approved the allowlist re-check; stale maximum age flagged for hardening; CLI tenant AC added.
- 2026-12-22 — Hardened against `bfc9a7e`. Owner decisions: stale maximum 3600 s past expiry; CLI refuses a shared database without `--tenant`.
- 2026-12-22 — AC6 amended: 206 existing tests minted admin cookies without an email and set no allowlist; their fixtures gain both (setup only, expected statuses unchanged).
- 2026-12-22 — Shipped in PR #418. Status Done; archived. Remaining hardening is tracked separately.
