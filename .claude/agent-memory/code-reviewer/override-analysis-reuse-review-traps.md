---
name: override-analysis-reuse-review-traps
description: PUB-081 review - prefetched sidecar text widens stale-write window across publish; extra analyze gate is untested; copy-to-scratchpad mutation recipe
metadata:
  type: project
---

PUB-081 (every-caption publish reuses sidecar tags/alt_text, skips vision), reviewed 2026-12-14.

- The prefetch reads the sidecar BEFORE vision/publish and hands the raw text to
  `update_sidecar_with_caption`, so the read-modify-write window now spans the whole publish
  (seconds), not just the update. No in-workflow write sits in between (generate_and_upload_sidecar
  lives only in the AI-caption elif branch, unreachable with overrides), but a concurrent web Analyze
  on the same image would be overwritten. The spec asked for this; treat it as a warning, not a blocker.
- Developer added `features.analyze_caption_enabled` to the prefetch gate. Removing it fails no test.
  It keeps analyze-off runs unchanged (no tags in the context); flag it as an untested nit, not drift.
- Mutation without touching the worktree: rsync the repo minus .venv/.git into the scratchpad,
  mutate there, and run with the worktree's `.venv/bin/python -m pytest --no-cov`. The 3 git-dependent
  hygiene tests (test_requirements_files x2, test_removed_scripts_are_not_referenced) fail in
  such a copy. Those failures come from the copy, not the mutation. See [[mutation-check-review-technique]].

Re-review 2026-12-21 (replayed onto main after PUB-131/132/133):
- The analyze gate now has a test (`test_analyze_feature_off_does_not_reuse_sidecar_analysis`); dropping it goes red.
- Surviving mutant: the `not tags` (empty list) check. AC4 only tests a missing `tags` key.
- `_every_caption_supplied` duplicates PUB-132's `_every_target_has_operator_caption`.
- Nothing in the workflow writes the sidecar between the prefetch and the update. `catalog_hooks.record_analysis`
  is DB-only, and `mark_published` (PUB-133) is DB-only. PUB-131 AC12 only promises catalog rows for "a publish
  that runs vision", so a skipped record is in spec.
- Whole-feature kill: perl `s/(# PUB-081: every caption supplied.*?\n            if )\(/$1False and (/s`
  turns 8 tests red, including AC12.
