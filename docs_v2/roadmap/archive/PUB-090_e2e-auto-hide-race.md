# PUB-090: Fix the Auto-Hide Race in the Enqueue e2e Test

| Field | Value |
|-------|-------|
| **ID** | PUB-090 |
| **Category** | Testing |
| **Priority** | P1 |
| **Effort** | XS |
| **Status** | Done |
| **Shipped date** | 2026-11-28 |
| **Dependencies** | — |

**Verified:** PR [#342](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/342), merge commit `d20770c`. Test-only change: target test 10/10 locally, e2e suite 27 passed; ruff check + ruff format clean on the file (see `PUB-090_summary.md`). Nothing to deploy. No delivery review record; archived 2026-12-19 from the merged PR.

## User Story

As a maintainer, I want `test_enqueuing_clears_finished_queue_entries` to wait until the app has
armed its auto-hide timer before it fast-forwards the clock, so that the e2e job stops failing at
random on CI.

## Problem

The e2e test `publisher_v2/tests/e2e/test_ui_behaviours.py::test_enqueuing_clears_finished_queue_entries`
failed in CI on 2026-11-28 on `main` (run 46155474773), on #338, on #339, and three times in a row
on #341. Each time the message was the same: `AssertionError: Locator expected to be hidden` at
line 281, `expect(queue).to_be_hidden()`. It passes locally: 10/10 alone, and 3/3 as part of the
full e2e suite.

**Root cause: the test races the app.** In `web/templates/index.html`, `processUploadQueue`:

1. shows "1/1 done" while the upload finishes;
2. clears `uploadQueueProcessing`;
3. awaits `fetchGrid()`, the grid refresh;
4. only then calls `renderUploadQueue()` (the final render, which unhides `#upload-queue-dismiss`
   because `!processing`) and `scheduleUploadAutoHide()`.

The test waits for "1/1 done" and the upload response, then calls
`page.clock.fast_forward(AUTO_HIDE_DELAY_MS)`. If the grid refresh is still in flight at that point,
the timer is armed *after* the jump. On a paused clock it then never fires, so the queue stays
visible. The slower CI runner widens that window.

The app behaves as specified (PUB-085 AC6). The test is missing a synchronization step. Every other
auto-hide fast-forward in the same file (lines 423, 443, 522, 608, 664 and 682) first waits for
`expect(dismiss).to_be_visible()`, commented "the final render; the auto-hide timer is armed right
after it". Line 280 is the only one without that guard.

## Desired Outcome

The test waits for the same "timer armed" signal as its siblings before fast-forwarding, and the e2e
job passes reliably.

## Scope

**In scope:** add the `#upload-queue-dismiss` visibility wait before the fast-forward at line 280 of
`test_enqueuing_clears_finished_queue_entries`. Everything else the test asserts stays the same.

**Out of scope:** any change to `index.html` or app behaviour, and the other e2e tests, which
already carry the guard.

## Acceptance Criteria

- AC1: Given `test_enqueuing_clears_finished_queue_entries`, when it reaches its final auto-hide
  step, then it asserts `expect(page.locator("#upload-queue-dismiss")).to_be_visible()` before
  `page.clock.fast_forward(AUTO_HIDE_DELAY_MS)`, the same as its sibling tests. All of its existing
  assertions remain.
- AC2: Given the updated test, when the e2e suite runs (`uv run pytest -m e2e -p no:randomly`), then
  it passes locally 10 times in a row on its own, and the PR's CI `e2e` job passes.
- AC3: Given this item ships, when its PR merges, then no issue is closed, since none tracks this
  flake.

## Implementation Notes

- Reuse the sibling pattern verbatim:
  `dismiss = page.locator("#upload-queue-dismiss")`, then
  `expect(dismiss).to_be_visible()  # the final render; the auto-hide timer is armed right after it`.
- This is a genuine test defect (a missing sync point), not a test bent to match broken code: the
  app's ordering is deliberate, see the comment above `scheduleUploadAutoHide()`.

## Related

- PUB-085 (archived): added this test, and the guard pattern used by its siblings.
- PUB-089 (#341): blocked by this flake in CI.
