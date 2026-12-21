# PUB-090 — Fix the Auto-Hide Race in the Enqueue e2e Test: Implementation Summary

**Status:** Implementation Complete
**Date:** 2026-11-28

## Files Changed

- `publisher_v2/tests/e2e/test_ui_behaviours.py`, in `test_enqueuing_clears_finished_queue_entries`:
  - added the `dismiss` locator;
  - added `expect(dismiss).to_be_visible()` before the final `page.clock.fast_forward(AUTO_HIDE_DELAY_MS)`;
  - added one docstring sentence explaining the wait.

  All existing assertions are kept.
- `docs_v2/roadmap/PUB-090_*` and the `README.md` row.

No change under `publisher_v2/src/`.

## Acceptance Criteria

- [x] AC1: the test waits for the final render, signalled by `#upload-queue-dismiss` becoming
  visible, before fast-forwarding. This is the same guard as the six sibling call sites.
- [x] AC2: the test passes 10 times in a row locally, and the full e2e suite passes (27 passed). The
  CI `e2e` job is confirmed on the PR.
- [x] AC3: no issue is closed.

## Why this is a test fix, not a test bent to pass

`processUploadQueue` in `index.html` arms the auto-hide timer only after `await fetchGrid()`. The test
fast-forwarded the paused clock as soon as "1/1 done" appeared. When the grid refresh had not
finished, the timer was armed after the jump and never fired. CI showed this as `Locator expected to
be hidden`: once on `main`, once each on #338 and #339, and three times in a row on #341.

The app's ordering is deliberate, and every other auto-hide test already waits for the final render.
Only this test was missing the sync point.

## Quality Gates

- ruff check and ruff format on the file: ✅
- e2e: 27 passed locally; target test 10/10

## Subagent Verdicts

- `test-engineer`: implemented the fix (test-only change, so no developer phase was needed).
- `code-reviewer`: verdict recorded on the PR.
