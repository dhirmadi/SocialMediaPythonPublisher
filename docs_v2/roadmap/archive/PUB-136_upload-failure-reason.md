# PUB-136: Show why an upload failed

| Field | Value |
|-------|-------|
| **ID** | PUB-136 |
| **Category** | Web UI |
| **Priority** | P2 |
| **Effort** | S |
| **Status** | Done |
| **Dependencies** | PUB-063 (Done; its 503 message is only useful when it is visible) |

**Verified:** PR #429, merge `b71dc46`; 3,566 tests passed, 39 browser tests passed. Confirmed by the owner on staging v333. Production v88 (2026-12-24).

## Problem

When an upload fails, the admin page shows "1 upload(s) failed: name.jpg" and a Retry button. The server sends the reason, but the page puts it only in the hover text of the file name, so it is easy to miss and unreachable on a touch screen. For a file that already exists, Retry can never succeed, and the server's text mentions `?overwrite=true`, which the page does not offer. Found by the owner on staging on 2026-12-24 while testing PUB-063.

## Desired Outcome

An admin sees why each upload failed, in plain words, and is offered Retry only when it can help.

## Scope

**In scope** (`publisher_v2/src/publisher_v2/web/templates/index.html` only):
- A visible reason under the file name of every failed queue row. The row renderer is shared, so failed deletes show their reason too.
- A page-side text for an existing file (upload answered 409), and no Retry button for it.

**Out of scope:**
- Server responses, status codes and texts (unchanged; other clients may read them)
- An "overwrite" button in the page
- Hiding Retry for other failures

## Acceptance Criteria

- AC1: Given a photo name that already exists, when it is uploaded from the page, then its row shows `A photo with this name already exists. Rename your file, or delete the existing photo first.` as visible text, has no Retry button, and the stored photo is unchanged.
- AC2: Given the server answers an upload with 503 and detail `Could not confirm whether the file exists. Please retry.`, then the row shows that text and a Retry button; when Retry is pressed and the upload succeeds, then the row is done and shows no reason.
- AC3: Given a failure response without a usable text detail (not JSON, or `detail` is not a string), then the row shows `Upload failed (<status>)` and a Retry button.
- AC4: Given a server detail containing HTML, then it is shown as literal text and creates no element.
- AC5: Given a delete from the delete queue fails, then its row shows the server's reason and keeps its Retry button. Without a usable text detail it shows `Delete failed (<status>)`.
- AC6: Given rows that are queued, uploading, waiting or done, then they show no reason; the hover text of a file name is the full file name.
- AC7: This item closes no GitHub issue.

## Implementation Notes

- New element `.uq-reason` below `.uq-name` in the same row, filled with `textContent`. `.uq-name` keeps only the name (existing tests read it). The reason wraps; the name still truncates.
- Carry the HTTP status from `uploadSingleFile` to the entry. Upload's only 409 is "already exists".
- `Network error` and `Rate limit reached` (after the automatic retries) are shown the same way, with Retry.
- The existing browser test that expects a Retry button for an existing file pins the old behaviour and changes with this spec.

## Change Log

- 2026-12-24 — Created from owner feedback on staging; owner approved the build.
- 2026-12-24 — Shipped in PR #429; Status Done, archived.
