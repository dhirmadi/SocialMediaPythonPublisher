---
name: caption-draft-store-review-traps
description: PUB-100 caption drafts review - format_caption is identity on ASCII fixtures so submitted-vs-published mutants survive; app.py CLI wiring forgotten; debug gate missing; library delete bypasses orchestrator
metadata:
  type: project
---

PUB-100 (pv2_caption_draft, CaptionDraftStore) review on 2026-12-03 found:

- Dropping `submitted=` from `close_published` in core/workflow.py survives the whole PUB-100 suite: fixtures are plain ASCII with no hashtags, so `format_caption` is identity after strip(). Any edited-vs-unedited check that compares pre-format text needs an email fixture with an em dash, curly quote or `#tag` (email path strips/ASCII-folds) to be killable.
- New stores are wired in web/service.py (two orchestrator builds, lines ~302 and ~536) but `app.py` (CLI) builds its own CaptionStore/PublishStore and is easy to forget.
- Workflow gates for side effects are inconsistent: sidecar / caption history check `content.debug`, new code often checks only dry/preview.
- `web/routers/library.py::_delete_from_storage` deletes images without going through `orchestrator.delete_image`, so per-image bookkeeping hooked on delete_image misses library deletes.
- Prod applies migrations via the Procfile `release:` phase (`alembic upgrade head` when DATABASE_URL is set); bumping head breaks tests that assert `upgrade head` == the old revision (pin them explicitly, which is a legitimate test edit).

**Why:** These recur for any new per-image DB bookkeeping hooked into execute/curation.
**How to apply:** For similar items, mutation-check the text mapping, grep `WorkflowOrchestrator(` for every construction site, and compare the new gate against the sidecar-write gate. See [[mutation-check-review-technique]], [[caption-edited-flag-review-traps]].
