---
name: publish-state-integrity-review-traps
description: PUB-054 - old-vs-new selection differential recipe, surviving mutants, claim-time nothing-left semantics
metadata:
  type: project
---

- Differential recipe: `git archive HEAD` as old tree, changed files rsynced over a second archive as new tree; enumerate (hash listed, in file by content hash, in file by SHA) for 3 images (512 cases) with `dry_publish=True` and compare pick, downloads, error. With all hashes listed and both hashes saved, picks are identical.
- Mutants no test caught (2026-12-31): date set when a retry fails and the catalog has no date; +1 count at the claim; state-file entry counted before the store row; second state-file read in automatic selection.
- At the claim, `nothing_left_to_publish` can be reported while new images remain (selection query failed). The spec asks for this.
- Shell commands that contain the database variable's name are denied; do not grep docs for it.

**How to apply:** rerun for changes to `_pick_image`, `_PassedOver` or `closed_hashes`. See [[publish-outcome-review-traps]], [[mutation-check-review-technique]].
