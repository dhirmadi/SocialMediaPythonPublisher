---
name: request-exclusivity-review-traps
description: PUB-120 Part A - runExclusive busy flag; surviving mutants (Next click / grid tile not exclusive, finally removed), redundant visibility reset
metadata:
  type: project
---

- Every image load runs inside `runExclusive`; a new entry point (button, gesture, tile) that calls `handleNext`/`loadImageDetail` directly reopens the A-to-B mix-up. Check each new caller.
- First version: making the Next click or the grid tile pick non-exclusive broke no test (AC4 only starts with a swipe). Removing the `finally` in `runExclusive` also survived, because `sendImageAction` and the loads catch their own errors.
- The `visibility = ""` in `showImagePlaceholder` is redundant in Chromium: `src = ""` fires `error`, and the next image hides and reloads.

**How to apply:** rerun these mutants when navigation or image loading in index.html changes (copy the tree to the scratchpad, swap the template, run the PUB-120 e2e file: 12 s each). See [[e2e-playwright-review-traps]], [[publish-response-review-traps]].
