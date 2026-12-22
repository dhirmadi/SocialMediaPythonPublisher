# PUB-114 — Revocation Takes Effect: Implementation Summary

**Status:** Done — shipped in PR #418, deployed 2026-12-22
**Date:** 2026-12-22

## Files Changed
- `config/runtime_cache.py` — `expires_at(key)`, `delete(key)`.
- `config/source.py` — `STALE_MAX_AGE_SECONDS = 3600`; evict on both `TenantNotFoundError` paths; stale only for `OrchestratorUnavailableError` within the limit, WARNING `runtime_config_stale_served` (host, stale_age_seconds); other failures logged `runtime_config_load_failed` (describe_error) and raised as `OrchestratorUnavailableError("Failed to load runtime config")`.
- `web/auth.py` — `_current_admin_emails(request)` (orchestrated: `request.state.config.auth0`; standalone: `load_web_and_auth0_from_env()`; none/ConfigurationError → empty); `is_admin_request` requires the cookie `email` in that set, ignoring letter case.
- `db/caption_store.py` — retention floor per platform via `row_number() over (partition by platform …)`.
- `db/__init__.py` — `has_other_tenant_rows` (read-only, all `pv2_*` tenant tables).
- `app.py` — `--tenant`; blank counts as missing; DB init moved before storage/AI; shared-database refusal and failed-check refusal exit 2 (`cli_tenant_required`, `cli_tenant_check_failed`).
- Docs: `ORCHESTRATOR_RUNTIME_CONFIG_SCHEMA_REFERENCE.md` §3.1, `SPECIFICATION.md` §13, `USER_FLOW.md` §2.1/§8, `README.md`.
- Tests: 4 new files + `tests/admin_identity.py`; ~20 existing test files setup-only (cookie `email`, allowlist env / runtime auth0 list); `.secrets.baseline` line-number shifts only.

## Acceptance Criteria
- [x] AC1 — `test_not_found_evicts_cached_config`, `test_unbound_host_evicts_cached_config`
- [x] AC2 — `test_unavailable_serves_stale_within_limit_and_logs`, `test_unavailable_beyond_limit_serves_nothing`
- [x] AC3 — `test_other_failures_never_serve_stale`, `test_raised_error_carries_no_exception_text`
- [x] AC4 — `test_removed_email_loses_admin`, `test_allowlist_check_ignores_case` (renamed from the spec's original name), `test_cookie_without_email_is_not_admin`, `test_standalone_env_allowlist_rechecked`, `test_half_configured_auth0_is_not_admin`
- [x] AC5 — `test_each_platform_keeps_its_floor`, `test_other_tenants_untouched_by_prune`
- [x] AC6 — matrix expected statuses unchanged (setup gained email + allowlist, amended AC6)
- [x] AC7 — `test_named_tenant_used_for_history_and_records`, `test_shared_database_without_tenant_refused`, `test_default_only_database_unchanged`, `test_empty_tenant_counts_as_missing`, `test_database_check_failure_exits_cleanly`
- [x] AC8 — no issue closed

## Quality Gates
- Format ✅ Lint ✅ mypy ✅ pre-commit ✅ (baseline line shifts only)
- Tests: 2964 passed, 2 skipped (seed 1247489318); e2e 29 passed
- Coverage: 95% overall; runtime_cache 100%, db/__init__ 100%, caption_store 97%, app.py 96%, auth.py 93%, source.py 92%

## Subagent Verdicts
- `code-reviewer`: BLOCKED → resolved (docstring wording; baseline line numbers; password-mode test re-isolated; nits: half-configured Auth0 and no-exception-text now pinned). Mutation checks killed all listed mutants; refusal placement mutant survives but spec-compliant.
- `security-auditor`: APPROVE WITH NOTES (blank `--tenant`, DB-check failure → both fixed).

## Notes
- No forced re-login: the Auth0 callback has minted the cookie with `email` since long before this change (`web/routers/auth.py` `set_admin_cookie(..., email=email)`), so live admin cookies already carry it and keep working while the email stays on the allowlist.
- Remaining hardening is tracked separately.
