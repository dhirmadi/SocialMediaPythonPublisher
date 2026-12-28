# PUB-120: Admin UI Runs One Image Request at a Time

| Field | Value |
|-------|-------|
| **ID** | PUB-120 |
| **Category** | Web UI |
| **Priority** | P1 |
| **Effort** | S |
| **Status** | Done |
| **Dependencies** | PUB-110 (Done) |

**Shipped date:** 2026-12-28
**Verified:** PR #447, merge commit `5263e2e`; 4432 passed / 1 skipped, 89 browser tests passed, coverage 95%; ruff, format and mypy clean. Checked on staging (v349) in Chrome: navigation is blocked while Analyze runs, the caption stays with its image, and grid, Next and Previous work. In production since v94. Not checked: Safari, a real phone.

## User Story

As an admin, I want the screen to stay consistent while a request runs, so that I never publish one photo with another photo's caption.

## Problem

Reproduced in a headless browser against the real app at `b8e103c`:

1. Analyze image A, swipe to B while it runs: A's text fills B's editors.
2. The same through "back to grid" and picking B there.
3. With the publish dialog open for A, the keyboard still reaches Next. After confirming, the page sends A's captions with B's file name, because the name is read after the dialog and the captions before it.
4. In curate mode, swiping during Keep, Remove or Delete takes the wrong entry off the on-screen review list. The server moves the right file.
5. After moving to B, A's photo stays visible until B's thumbnail has downloaded, while the buttons already act on B. An admin who judges by the photo can keep, remove or publish the wrong image. (Found in the plan review.)
6. Full Size on a phone reads the file name after the download, so A's photo can be shared under B's name. (Found in the plan review.)

Cause of 1 to 4: `disableButtons` covers only some buttons, not Previous, Back to grid, Regenerate or swipe, and the nested image loads switch the buttons back on before the outer request is finished.

## Desired Outcome

While one image action or image load runs, no other can start, and a request always concerns the image that was on screen when the admin pressed the button.

## Scope

**In scope**, all in `web/templates/index.html`:

- One busy flag. It is taken by the image actions (analyze, regenerate, publish, delivery choice, keep, remove, delete), Next, Previous, swipe, picking a grid tile, and the start-up load. It covers an open confirmation dialog, too, and is always released: on success, error and cancel.
- While it is taken, those controls and Back to grid do nothing. The buttons among them are shown disabled; a swipe gives no animation.
- An image action reads the file name once, when it starts. Full Size does the same with the file name and the link; it does not take the busy flag.
- When another image is shown, the previous photo is hidden at once and the new one appears when it has loaded or failed. The space stays reserved, so the buttons do not move.
- Second safety: an answer for an image that is no longer on screen is not applied. The status line names the image instead.

**Out of scope:**

- Bulk delete pacing, replace or rename on an upload conflict, what a 401 or 403 does to the admin state, the hidden voice profile panel, and out-of-order grid searches: a later part of this item, not planned yet
- Client-side timeouts. The hosting router ends a silent request after 30 seconds; a reload always frees the page.
- Text typed into the editors while Analyze runs is still replaced by the answer for that same image.
- Trapping keyboard focus in dialogs (PUB-121)
- Server code, endpoints, `.claude/rules/web-security.md`

## Acceptance Criteria

- **AC1:** Given an analyze or regenerate request for A that has not answered, when the admin swipes, or presses Next, Previous, Back to grid or Regenerate, then no request is sent, A stays on screen, and A's answer fills A's editors.
- **AC2:** Given the publish dialog is open for A, when Next is activated by keyboard, then A stays on screen, and confirming sends A's captions to A.
- **AC3:** Given curate mode and a Keep request for A that has not answered, when the admin swipes, then nothing happens; after the answer the review list lacks A and only A, and the next image is shown.
- **AC4:** Given an image is still loading, when the admin swipes again, then no second load starts.
- **AC5:** Given an action succeeds, fails with an error, or is cancelled in its dialog, then the controls work again.
- **AC6:** Given an analyze answer for an image that is not the current one, then the editors keep their text and the status line names the image the answer was for.
- **AC7:** Given no request is running, then navigation, grid and all image actions behave as before (existing browser tests pass unchanged), in curate mode and for a viewer without admin rights too.
- **AC8:** Given B's data has arrived but its thumbnail has not, then A's photo is no longer visible and the photo area keeps its height; the photo area shows again when the thumbnail has loaded or failed.
- **AC9:** Given Full Size is preparing A's photo and the admin moves to B, then what is shared or opened is A's photo under A's name.

No GitHub issue is resolved by this item.

## Implementation Notes

- Take the flag where the admin starts something (event handlers, `postImageAction`, `selectGridItem`, start-up), not inside `loadImageDetail`, `apiGetRandom` or `advanceAfterCurate`: those also run inside an action.
- `disableButtons(false)` must keep the buttons disabled while the flag is taken. The nested loads and `updateAdminUI` call it during an action.
- `backToGrid` checks the flag but does not take it; a grid that is still loading must not block picking a tile.
- Start-up takes the flag before its first request. Otherwise an early swipe takes it and the start-up load is skipped.
- Photo hiding: set `visibility: hidden` before changing `src`, clear it on `load` and on `error`. Do not remove `src`: the photo then loses its box and the controls move.
- `selectGridItem` checks the flag before it switches to the detail view.
- `disableButtons` runs at start-up through `updateAdminUI`; look up the Regenerate button before that.

## Related

- PUB-110 (publish responses and delivery choices), PUB-107 (upload conflicts), PUB-121 (accessibility), PUB-128 (template split)

## Change Log

- 2026-12-28: Shipped in PR #447.
- 2026-12-28: Re-checked against `b8e103c`. Narrowed to one image request at a time; the other points of the original item are left for later. Added the publish dialog case. Plan review added AC8, AC9 and the checks for curate mode and viewers.
- 2026-12-05: Written from the full code review at `636cb9a`.
