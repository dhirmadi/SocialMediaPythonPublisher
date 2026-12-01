---
name: caption-closing-nudge-review-traps
description: PUB-094 caption closing nudge review - zsh no word-split in mutation loops, multi-call fallback path unreachable in prod, fixture history has zero question endings
metadata:
  type: project
---

PUB-094 review (2026-11-29, PASS WITH NITS):

- **zsh does not word-split `$T`** - a mutation loop with `T="file1 file2 -q"; uv run pytest $T` ran
  "no tests" for every mutant (looks like a pass/kill mix-up). Wrap mutation loops in `bash -c '...'`.
- `create_multi_caption_pair_from_analysis` has a `not hasattr(generator, "generate_multi")` fallback
  that drops history and builds no platform blocks; `CaptionGeneratorOpenAI` and `_NullGenerator` both
  define `generate_multi`, so only test doubles reach it. Per-call log events missing there are a nit.
- In the multi path every platform always gets an `Angle:` directive (`_angle_directives`), so
  "line after Angle:" is the production placement; the no-directive branch is only the eval prompt render.
- Caption fixture history (`tests/fixtures/captions/history/*.json`, key `captions`) has 0/30 question
  endings per platform, so prompt-history features keyed on questions never fire in nightly runs.

**Why:** non-obvious facts behind PUB-094's verdict.
**How to apply:** on future caption prompt/history diffs, reuse the bash-wrapped mutation recipe
([[mutation-check-review-technique]]) and check fixture history before claiming nightly coverage.
