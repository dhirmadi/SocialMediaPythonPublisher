# PUB-135 — Log the Exception Class, Never Its Text: Implementation Summary

**Status:** Done — merged as PR #403 (`f6043d0`), production v77
**Date:** 2026-12-19
**Branch:** `chore/failure-logs-describe-error`, base `origin/main` `69900e9`

## Files Changed (publisher_v2/src/publisher_v2/)
- `utils/logging.py` — new `safe_error_code`; `describe_error` prints `code` through it.
- `services/ai.py` — condense exception logs `describe_error(exc)`; own `except TimeoutError` clause logs `"TimeoutError"`; `_log_condense_failed` takes a named `error` parameter.
- `web/service.py` (`:508`, `:537`, `:1147`), `web/app.py` (`raise_for_service_error` + docstring), `app.py:145`, `services/storage_ops_meter.py`, `web/routers/auth.py`, `tools/migrate_storage.py` ×3 — `error=describe_error(exc)`.
- `config/static_loader.py` — `extra` carries `error_type` only; `pragma: no cover` removed.
- `services/managed_storage.py` — `head_object_failed` / `thumbnail_store_error` `code` through `safe_error_code`, fallbacks kept.

## Tests (new files, publisher_v2/tests/)
`test_describe_error_code.py`, `test_failure_logs_describe_error.py`, `test_failure_log_guard.py`, `web/test_auth_callback_error_log.py`, `tools/test_migrate_storage_error_log.py`. 91 cases. No existing test modified.

## Acceptance Criteria
All handoff test names exist verbatim (verified by code-reviewer). AC1–AC17, AC20, AC21, row 9: pass. AC18: review only (no new I/O). AC19: process — no issue exists; the PR carries no `Closes`.

**AC17b red evidence** (base `69900e9` + new tests, run independently by test-engineer and code-reviewer): 41 failed / 50 passed; every red failed on log content or the missing helper, every pin passed. Guard report on base: exactly 14 calls — ai.py 1836; web/service.py 503, 532, 1142; web/app.py 304; app.py 145; storage_ops_meter.py 197; auth.py 184; migrate_storage.py 95, 181, 192; static_loader.py 354; managed_storage.py 666, 933.

## Quality Gates (code-reviewer rerun)
- ruff format --check: clean (317 files). ruff check: clean. mypy: 0 issues (74 files).
- pytest: 2723 passed, 2 skipped, seed `1535805653` (developer run: seed `3157184163`, same result).
- Coverage 94.92% overall. Touched modules 84–100% (`web/routers/auth.py` lowest at 84%).

## Subagent Verdicts
- architect-reviewer (hardening): approve after 4 must-fix — all applied.
- security-auditor (hardening): approve with changes — attribute allowlist, stricter regex, row 9 fixed not exempted: all applied.
- code-reviewer (final diff): PASS WITH NITS.
- security-auditor (final diff): APPROVE.

## Deviations / amendments (recorded in spec)
- Logger-method call counts as a log call only with ≥1 positional argument (`Future.exception()`).
- AC11: `flush` returns `None`, not `False`.
- Condense timeout: `describe_error` would report `CancelledError` (root cause of a `wait_for` timeout), so a dedicated clause. The general case was fixed after PR review (`root_cause` stops before a `CancelledError`).
- Row 9 (credential paths) moved into scope: two log arguments only.

## Commits (branch `chore/failure-logs-describe-error`)
- `80d001a` Restore the root logger after every test — autouse fixture in `tests/conftest.py`. Pre-existing leak: `setup_logging` (called via the web app in `web/test_forwarded_scheme_real_app.py`) left a root handler on a closed capture stream; `handleError` then printed a traceback chaining the handled exception to stderr, failing the new stderr assertions in random order. Fixed by test-engineer; reproduced and confirmed by the Lead.
- `2820daa` Log failure events through describe_error — src + four test files + `.secrets.baseline` line shift (329) for the existing `web/app.py` entry.
- `35c2ae6` Add a test that keeps failure log calls on describe_error — guard.
- Lead edit outside role split: two `# pragma: allowlist secret` comments on test fixtures for detect-secrets; no behaviour change.

## Final gates (Lead, on `35c2ae6`)
ruff format/check clean; mypy 0 issues; pytest 2723 passed, 2 skipped, seed `2509420220`; coverage 95% overall, touched modules 84–100%. Isolation fix also green on seeds 3457095651, 2818426229, 1535805653, 3157184163.

## PR and merge
- PR #403 opened 2026-12-19; `/code-review medium` found the `wait_for` timeout described as `CancelledError` (fixed TDD in `16d00cf`, test `test_describe_error_reports_wait_for_timeout_as_timeout_error`). Tracebacks from `exc_info` were left to PUB-113 by spec.
- All CI checks green on `16d00cf`; merged as `f6043d0` (merge commit), 2026-12-19.

## Deploy (2026-12-19)
- Staging v310 = `f6043d0` (auto-built on merge): release step exit 0, web startup complete, no crash over ~4 min.
- Promoted to production v77 = `f6043d0`: release step exit 0, web up, startup complete.

## Past-exposure check (2026-12-19)
Every "Caption Eval Nightly" run log still held by GitHub (116 runs; none had expired) was scanned: 0 `caption_condense_failed`, 0 `Error code:`, 0 WARNING lines, 0 organisation-id / masked-key / rate-limit / invalid-key text, 0 tracebacks. No other workflow calls the live API (`code-quality.yml` runs `--offline`). Nothing to delete before disclosure. Downloaded logs were removed afterwards.
