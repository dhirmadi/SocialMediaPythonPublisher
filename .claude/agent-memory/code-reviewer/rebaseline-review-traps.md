---
name: rebaseline-review-traps
description: PUB-134 Phase B caption-eval re-baseline - old/new bar tables mix pool composition, like-for-like rescoring recipe, read-only mutation recipe via scratch copy
metadata:
  type: project
---

PUB-134 Phase B review (2026-12-18, twenty live runs replace the PUB-080 baseline, instagram dropped):

- **An old/new bar table is not like-for-like when the pooled platform set changes.** Old bars pooled
  three platforms, new ones two. Strip the removed platform from the old runs, re-derive with
  `generate_thresholds(worst_scores(...))`, and compare again: the "Change" column moved a lot
  (opener +17% became +56%, distinct_1 -6% became -21%, and `word_count_variance` "looser -1%" was
  really about twice as tight, 3.55 to 7.15). Pooled `word_count_variance` is mostly cross-platform
  length spread, see [[caption-eval-harness-review-traps]].
- **"N times as much" claims**: check numerator and denominator are the same kind. Here 2.4x was
  new mean over old *bar*; mean to mean was 3.0x, bar to bar 2.8x.
- **Read-only mutation recipe** (no worktree, no edits to the reviewed tree): rsync the worktree
  without `.git`/`.venv` into the scratchpad, run `<worktree>/.venv/bin/python -m pytest
  -p no:randomly -p no:cacheprovider` with cwd in the copy (pyproject `pythonpath` makes the copy's
  `src` win), mutate fixtures from a Python script that restores from a backup between mutants.
- The Phase B tests catch: wrong/missing model, leftover history file, any hand-edited bar, extra
  platform, short run, runs deleted without regenerating bars. They do not catch a hand-edited
  caption that leaves the worst score alone (no content hash), and `snapshot.json == run20` is
  unpinned on purpose (nightly PRs replace it).
- Evidence checks that worked: `cmp` each committed run against the downloaded artifact,
  `gh run list --workflow ... --created <date>` to prove no run was discarded, createdAt vs previous
  updatedAt to prove one-at-a-time dispatch.

**How to apply:** on any later re-baseline or fixture-regeneration diff, recompute every README
number with the harness loaded via importlib, and redo the comparison on a matching pool before
accepting "looser/tighter" labels. See [[mutation-check-review-technique]].
