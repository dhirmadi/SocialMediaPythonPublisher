---
name: publisher-swap-review-traps
description: PUB-108 - unavailable-platform stand-in in web publish path; which mutants the concurrency test cannot kill, and a full-tree scratch recipe
metadata:
  type: project
---

- `self.publishers` is only read by `_ensure_orchestrator`, right after the same run assigned its own list, so "assign incrementally across an await" is invisible to the spec's AC7 gate (hold the failing resolution, hold the other run's download). It is only observable on the FIRST publish, when `_ensure_orchestrator` awaits `_ensure_ai_service()` before `WorkflowOrchestrator(self.publishers)`. To kill it, gate the openai credential resolution, not SMTP.
- A concurrent run's success writes the secret into the shared `self.config`, so the failing run usually ends up sending that platform anyway; set-equality asserts still hold.
- Dropping the `_is_orchestrated()` guard on the swap survives the whole suite: standalone silent-skip is unpinned.
- Full-suite mutation needs a full-tree copy (`rsync -a --exclude .git --exclude .venv ./ <scratch>`), not just `publisher_v2`+pyproject: ~165 doc/lock/script tests fail otherwise. Diff FAILED lists vs an unmutated baseline (3 env failures there are normal).

**How to apply:** for later edits to `_ensure_publishers` or the no-send branch, rerun these mutants; see [[mutation-check-review-technique]].
