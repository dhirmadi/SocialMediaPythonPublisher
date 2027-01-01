# PUB-120 Part B: Admin Page Fixes for Search, Large Deletes and Review Mode

| Field | Value |
|-------|-------|
| **ID** | PUB-120 (Part B) |
| **Category** | Web UI |
| **Priority** | P3 |
| **Effort** | M |
| **Status** | Done |
| **Dependencies** | [PUB-120 Part A](PUB-120_one-image-request-at-a-time.md) (Done) |

**Shipped date:** 2027-01-01
**Verified:** PR #453, merge commit `2cb8398`; 4643 passed / 1 skipped, 123 browser tests passed, coverage 95%; ruff, format and mypy clean. Checked on staging (v355) in Chrome: a delayed older search is ignored, 23 deletes pause after 18 and finish without a refusal, and review mode keeps its position after a failed or missing image. In production since v98. Not checked: Safari, a real phone.

## Problem

Found in the code review at `636cb9a` and confirmed by reading `b100dd3`:

1. A library search answer that arrives late replaces the newer one.
2. A bulk delete of more than 20 images runs into the server limit of 20 per minute; the rest fails.
3. In review mode an image that fails to load is skipped, because the position moves first.
4. The voice profile panel is never shown, yet every page load requests its data.

## Scope

All in `web/templates/index.html`; no server code.

- Library searches that answer out of order: the newest request wins, for errors too.
- Bulk delete of more than 20 images: paced below the server limit of 20 per minute, and a 429 waits and continues instead of failing.
- Review mode: a failed Next, Previous or load after Keep/Remove/Delete no longer skips an image. An image that is gone (404) leaves the list and the one after it is tried.
- The voice profile panel and its start-up request are removed. It was never shown, and what it saved was lost when the app slept; the profile lives in the orchestrator. The endpoint stays.

**Dropped or parked** (owner, 2027-01-01)

- Re-checking the session after a 401 or 403: dropped. Only rare cases, and it changes a security rule.
- Replace or rename on an upload name conflict: parked. The message already says what to do.
- One shared confirmation dialog helper: dropped as a goal of its own.

## Acceptance Criteria

- **B1:** Given two library searches, when the older one answers last, with a result or an error, then the grid shows the newer result.
- **B2:** Given 23 selected images, when they are deleted, then the queue waits before it reaches the server limit, continues by itself, no request is refused and all 23 are deleted.
- **B3:** Given the server answers 429 to a delete, then that file waits and is tried again without a click; after four such tries it is marked failed with Retry.
- **B4:** Given a bulk delete is running, when Retry is pressed on a failed file, then it is deleted in the same run; a second bulk delete does not start until the first has finished.
- **B5:** Given review mode, when Next or Previous fails to load an image, then the position stays, and pressing it again loads that same image.
- **B6:** Given review mode, when the image to show is gone (404), then it leaves the list and the one after it in that direction is shown; one press gives up after five missing images.
- **B7:** Given review mode, when the image after a Keep fails to load, then Next loads that image and Previous loads the one just before the kept image.
- **B8:** Given the page is loaded, signed in or not, then it requests no voice profile and contains no panel for it.
- **B9:** Given a bulk delete is waiting, when a queued file is moved, deleted or uploaded anew in this page, then that name is not deleted by the queue, and the page says so when an upload caused it; when the page is closed or reloaded, the browser asks first. Not covered: a file replaced from another tab or device (needs an ETag check on the server).

No GitHub issue is resolved by this item.

## Tests

`publisher_v2/tests/e2e/test_pub120_part_b.py`, 34 cases; each test names its criterion. `test_auto_hide_never_drops_a_batch_after_two_overlapping_clean_ones` in `test_ui_behaviours.py` expected a late listing to replace a newer one; that step now checks the opposite (B1).

## Notes

- B9 came out of the security audit: deletes go by file name, and the pause made the time in which a file can be replaced much longer.
- B4, B6 and B7 were widened in the code review.
- Open: a file replaced from another tab or device during the pause is deleted by name. Closing that needs an ETag check on the server and its own item.
- During a large delete the "selected" count is not updated until the run ends.
