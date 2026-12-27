# PUB-109 — No Resends After Ambiguous or Partial Success: Implementation Summary

**Status:** PR #442 merged (`e0f74fd`), production v92
**Date:** 2026-12-27

## Files Changed
- `publisher_v2/src/publisher_v2/core/workflow.py` — per-run lease, mark before the send, outcome recording, selection skip, earlier posted set
- `publisher_v2/src/publisher_v2/core/graceful_stop.py` — new; lets a cancelled run record its outcomes within a limit
- `publisher_v2/src/publisher_v2/core/models.py` — `PublishResult.ambiguous`
- `publisher_v2/src/publisher_v2/services/publishers/telegram.py`, `email.py`, `base.py` — outcome classification, one closed HTTP client, explicit timeouts
- `publisher_v2/src/publisher_v2/db/publish_store.py` — `blocked_hashes`
- `publisher_v2/src/publisher_v2/config/static_loader.py`, `static/service_limits.yaml` — Telegram timeouts
- `CONFIGURATION.md`, `ARCHITECTURE.md`

## Acceptance Criteria
AC1-AC14 and AC16-AC19 are met; the tests carry the exact names of the handoff. AC15: the PR states that no issue is closed.

## Quality Gates
Format, lint and types clean; 4271 passed, 1 skipped; e2e 41 passed; coverage 95% with branches.

## Subagent Verdicts
- `code-reviewer`: PASS WITH NITS; 3,801 simulated cancel, kill and store-fault cases and 500 runs on Postgres without a second send. Its test gaps and the vague SQL advice are fixed.
- `security-auditor`: PASS

## Notes
- Accepted: a platform stays held back when the run was cancelled before the send and the release mark also failed, or when the lease had already outlived its TTL.
- Follow-up, existed before: `_sanitize.py` keeps the mail server's text of a certain refusal, addresses included, in the `error` column and the admin response.
- PUB-110 adds the "it arrived" and "send again" actions.

## Staging check (2026-12-27, v345)
Clean start, database ready, signed-out image access refused, all 46 images open, stored analysis and caption served. Not exercised there: sending, the `unknown` mark and the selection skip (publishing is off). No fresh analysis was run, because every image already has a stored caption.

## Production (2026-12-27, v92)
Promoted from staging v345 while the app was idle. Clean start, no migration, health check answered. Still open: the first real post should give `published` records and an archived image.
