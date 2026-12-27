# PUB-107: Implementation Summary

**Status:** Implementation complete and reviewed; PR #438 merged (`07604df`), staging v341 verified, production v91 (2026-12-27)
**Date:** 2026-12-27

## Files changed
- `services/managed_storage.py`, `services/storage_protocol.py`, `core/exceptions.py`: free names, Resume, folder locks, shared captions, clean-up after a failed library move
- `core/workflow.py`, `services/catalog_hooks.py`: the catalog follows the stored name
- `web/service.py`, `web/routers/library.py`, `web/templates/index.html`: one lock per stem, 409 reasons, 503 on storage faults
- `docs_v2/03_Architecture/ARCHITECTURE.md`
- Tests: `test_pub107_managed_moves.py`, `test_pub107_transport_errors.py`, `web/test_pub107_library_safety.py`, plus updated tests and fakes

## Acceptance criteria
AC1 to AC15 and AC17 to AC25 are met; all test names match the handoff. AC16 (closes no issue) goes in the PR body.

## Results
4036 passed, 1 skipped (seeds 2416610750, 6107432, 1002861425, 2029302703, 270879354, 4214838334); e2e 41 passed (1931633542); coverage 96%, 98% on `managed_storage.py`; ruff, format and mypy clean.

## S3 requests with a caption (before, after)
Keep, remove, archive 4, 6. Curation delete 2, 3. Library delete 4, 3. Library move from root 5, 7. Upload 2, 3.

## Reviews
- `code-reviewer`: PASS WITH NITS. W1 (409 text that led to a lost caption) fixed; W3 (six untested safeguards) covered and proven by mutation. W2 fixed with the owner's approval (2026-12-27); a second review of that change: PASS.
- `security-auditor`: PASS, two low warnings, listed below.

## Known limits
- A library move cancelled halfway leaves its copies at the destination.
- Clean-up could delete a file an outside writer put under the same name at that moment (the Lightroom sync is out of scope).
- Uploading over an orphan caption file adopts that caption.
- A library move of an image that just vanished answers 503, then 404.

## Staging check (2026-12-27, v341, real R2)
Keep and remove with a used name stored `-2` files, both captions intact; `.png` beside `.jpg` 409 `shared_name`; repeated upload 409 `exists`; library move onto a taken name 409 and nothing changed; library moves carried the captions; both deletes worked. Not checked: publish and archive (publishing is off on staging) and the locks (staging runs two workers, `WEB_CONCURRENCY` unset; production runs one).
