---
name: review-mode-and-bulk-delete-traps
description: PUB-120 Part B - auto-hide snapshot taken after an await wipes the next batch, step-back index skips on Prev, ignored grid answer still runs the backToGrid fallback
metadata:
  type: project
---

- `handleBulkDelete` reads the module-level `deleteQueue` again after `await fetchGrid()`; a batch started meanwhile is then mistaken for the finished one. Queue identity must be captured before the first await.
- "Stand one before the next image" fixes Next but breaks Prev: always probe BOTH directions after a failed load, at the start, middle and end.
- When a fetch helper returns early for a stale answer, check what its callers do next with shared state (`backToGrid` fallback resets to page 1).
- Surviving mutants in the first version: catch guard in `fetchGrid`, auto-hide identity guard, flat backoff, half window wait, upload pacing off.

**How to apply:** copy the tree (rsync, no .venv/.env), swap index.html, run the e2e file with the worktree's venv: 15 s per mutant, 5 in parallel. See [[request-exclusivity-review-traps]], [[mutation-check-review-technique]].

Second round (queue entries forgotten by name): the server NFC-normalizes upload names, so compare with the upload answer's `key`, not `file.name`. Skipping "deleting" entries loses the forget when that request ends in 429. Emptying a finished queue hides Dismiss and leaves an empty panel. Dropping `reviewList.length > 0` from `advanceAfterCurate` shows a false "No images left."

Third round: forgetting before the upload is sent also drops a confirmed delete when that upload is refused with 409 (file still there); check that the admin sees it.
