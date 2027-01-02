---
name: no-silent-overwrite-review-traps
description: PUB-107 storage moves - library move partial failure then "delete it first" loses the caption, Resume into a shared stem, mutants the suite misses
metadata:
  type: project
---

Reviewed 2026-12-26 (uncommitted, base 8f65bfe). Re-check when moves, stem locks or the library routes change:

- A move deletes the source caption before the source image. After a failed image delete the only caption is at the destination, so any text saying "delete the destination" (the 409 detail, ARCHITECTURE.md) leads to a lost caption.
- Resume matches one name by ETag and does not look at other images with that stem, so it can write a caption next to a sibling image.
- Mutants that survived the whole suite: source-folder lock and lock sorting in `move_between_folders`, "missing image copy tolerated" in `_copy_pairs`, listing invalidation after a failed upload/delete, clean-up stopping at the first failure.
- Handlers are not cancelled on client disconnect (checked with uvicorn), so cancellation-only overwrites are not reachable from HTTP.

**Why:** the tests are strong on single faults and thin on "what does the operator do next" sequences.
**How to apply:** script the follow-up steps the error text recommends, not only the fault. See [[mutation-check-review-technique]].

Recipe: gates need a `git clone` plus rsync overlay (three docs-hygiene tests fail in a copy without `.git`); mutants run in `cp -cR` copies with PYTHONPATH set, ~11 s for the storage and library files.
