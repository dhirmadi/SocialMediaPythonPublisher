# PUB-120 — One image request at a time: Implementation Summary

**Status:** PR #447 merged (`5263e2e`), production v94
**Date:** 2026-12-28

## Files Changed
- `publisher_v2/src/publisher_v2/web/templates/index.html` — busy flag (`runExclusive`), action tied to its file name, previous photo hidden during a load, Full Size reads name and link once
- `publisher_v2/tests/e2e/test_pub120_one_request_at_a_time.py` — 29 cases

## Acceptance Criteria
All tests from the handoff table exist under their exact names and pass (AC1 to AC9).

Added beyond the table: `test_pub120_photo_shows_again_after_the_placeholder`, `test_pub120_same_photo_loaded_again_stays_visible` (AC8); the cases `unusable-answer` and `dialog-error` (AC5); Next button and grid tile as starting points (AC4).

## Quality Gates
- Format, lint, type check: clean
- Tests: 4432 passed, 1 skipped; 89 browser tests passed
- Coverage: 95% overall

## Subagent Verdicts
- `code-reviewer`: PASS WITH NITS; the test gap is closed
- `security-auditor`: PASS

## Linked Issues
None.

## Notes
- The `finally` in `runExclusive` has no test of its own; it matters only for an unexpected exception.
- Only Chromium was used. Safari and a real phone were not tested.
