# PUB-108 — A Credential Failure Must Not Silently Drop a Platform: Implementation Summary

**Status:** Done — shipped in PR #414, deployed 2026-12-21
**Date:** 2026-12-21

## Files Changed
- `publisher_v2/src/publisher_v2/services/publishers/unavailable.py` (new) — `UnavailablePublisher`: always enabled, `publish()` returns a failed result with a fixed reason (`credential unavailable` / `credential not configured`), no I/O.
- `services/publishers/__init__.py` — export.
- `web/service.py` — `_ensure_email_publisher` / `_ensure_telegram_publisher` return a reason and never change `config.platforms.*_enabled`; `_ensure_publishers` builds a local list, swaps in `UnavailablePublisher` for every config-enabled platform whose publisher is not ready (orchestrated mode only), assigns once. Failure logs keep `describe_error`.
- `core/workflow.py` — no-send (debug) branch calls `UnavailablePublisher.publish()` instead of recording success.
- Tests: new `tests/web/test_publish_platform_unavailable.py` (33 cases); `tests/test_failure_logs_describe_error.py` flag assertions flipped False→True (AC1/AC8 require the flag to stay on).

## Acceptance Criteria
AC1–AC10, AC12–AC14 tested with the handoff names; AC9 and AC14 are regression pins; AC11 at PR time (no issue closed).

## Test Results / Quality Gates
2876 passed, 2 skipped (random seed 1824601204 and file order). ruff format/check, mypy clean. Coverage 95.1% overall; `web/service.py` 92%, `core/workflow.py` 97%, `unavailable.py` 100%.

## Subagent Verdicts
- `code-reviewer`: PASS WITH NITS — mutation check killed flag mutation, swap removal, debug success branch, distinct reason; orchestrated-only guard now killed by AC14.
- `security-auditor`: APPROVE — sentinel in every failure kind never reached logs, response or publish-store rows; 10 overlapping publishes never saw a partial list; no archive with a failed platform.

## Notes
- Not covered by a test: a mutant that assigns `self.publishers` incrementally across an await. The implementation assigns one fully built list with no await in between, so the invariant holds; a test would need to gate the first `_ensure_orchestrator` on a fresh service.
- When overlapping publishes race, a run whose resolution failed may still send if the other run resolved the same tenant's credential into the shared config first (same tenant; result sets stay correct).
- Errors from `get_credentials` outside the caught list still surface as a 500 (unchanged).
