# Implementation Handoff: PUB-090 — Fix the Auto-Hide Race in the Enqueue e2e Test

**Hardened:** 2026-11-28
**Status:** Ready for implementation

## For Claude Code

### Test-first targets

| AC | Test file | Test name (exact function) |
|----|-----------|----------------------------|
| AC1 | `publisher_v2/tests/e2e/test_ui_behaviours.py` | `test_enqueuing_clears_finished_queue_entries` (existing; add the dismiss wait) |
| AC2 | same | Same test, run 10× locally, plus the CI `e2e` job |
| AC3 | — | Process AC: no `Closes #N` |

**Red phase note:** the race does not reproduce locally, so the defect is shown by the evidence in
the spec, not by a red run: three consecutive CI failures, and the line-280 guard that the other six
call sites have.

### Mock boundaries

None. This is a Playwright e2e test against the existing `live_app` fixture.

### Files likely touched

| Area | Files to modify | Files to create |
|-----|-----------------|-----------------|
| Tests | `publisher_v2/tests/e2e/test_ui_behaviours.py` | — |
| Docs | `docs_v2/roadmap/README.md` (row) | `PUB-090_summary.md` |

### Non-negotiables for this item

- [ ] No change under `publisher_v2/src/`.
- [ ] Every existing assertion in the test stays.
- [ ] Preview, secrets and auth: N/A.

### Claude Code command

```text
/implement docs_v2/roadmap/PUB-090_e2e-auto-hide-race.md
```
