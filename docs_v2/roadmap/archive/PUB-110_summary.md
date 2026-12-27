# PUB-110 — Publish Responses Tell the Operator What Actually Happened: Implementation Summary

**Status:** PR #444 merged (`2760399`), production v93
**Date:** 2026-12-27

## Files Changed
- `publisher_v2/src/publisher_v2/core/workflow.py` — `finish_only`, claim states, whether an outcome was recorded
- `publisher_v2/src/publisher_v2/core/exceptions.py`, `core/models.py` — exception types per fault; `PublishResult.recorded` and `skipped`
- `publisher_v2/src/publisher_v2/db/publish_store.py` — platform states and the conditional update for a choice
- `publisher_v2/src/publisher_v2/services/ai.py`, `managed_storage.py` — unavailable and not-found errors by type
- `publisher_v2/src/publisher_v2/web/app.py`, `service.py`, `models.py` — response fields, status codes, delivery route, listing cache
- `publisher_v2/src/publisher_v2/web/templates/index.html` — delivery panel and publish messages
- `ARCHITECTURE.md`, `CONFIGURATION.md`, `.claude/rules/web-security.md`

## Acceptance Criteria
AC1-AC15 and AC17 are met; the tests carry the exact names of the handoff. AC16: the PR says "Part of #202" and closes no issue.

## Quality Gates
Format, lint and types clean; 4432 passed, 1 skipped; e2e 60 passed; coverage 95% with branches.

## Reviews
- Code review: pass with nits. Fixed: choices shown while publishing is off, a switched-off platform counted as a success, a wrong refusal text in debug mode.
- Security audit: pass with nits. The rule file now lists the delivery route.

## Notes
- `results` leaves out a platform only when it was published earlier and is switched off now. What the run did itself is always reported.
- Staging has publishing switched off, so the partial-publish messages and the delivery choices have only run in automated tests.
