# PUB-098: Record a Caption as Edited Only When the Operator Changed It

| Field | Value |
|-------|-------|
| **ID** | PUB-098 |
| **Category** | AI |
| **Priority** | P2 |
| **Effort** | S |
| **Status** | Done |
| **Shipped date** | 2026-12-02 |
| **Issue** | none filed: found during the 2026-12-02 caption-quality review |
| **Dependencies** | PUB-051 (Done) |

**Verified:** PR [#369](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/369), merge commit `7e490ac`, deployed as v57 by `git push` (no migrations, clean start). 2215 passed / 2 skipped, coverage 94.02%; ruff check + ruff format --check clean; mypy clean; CI 10/10 green; all 10 Test-first target names present verbatim. `code-reviewer` nits applied. No issue to close (none filed). Production observation, not a code gate: the next unedited web publish should write `caption_edited: False` and an `ai_generated` history row. Existing rows and sidecars keep the old label (no backfill, by scope). No implementation summary was written; this Verified line and PR #369 carry it.

## User Story

As the owner, I want the caption history and sidecars to say which captions I actually rewrote, so
that I can review what the model produced against what I changed and learn from the difference.

## Problem

The web UI always sends the caption text it shows back to `POST /api/images/{filename}/publish`
as `captions` (per platform), whether or not the operator touched it. `WorkflowOrchestrator.execute`
treats any override as an edit:

- `workflow.py`: the history save sets `caption_source = "manual_override"` whenever
  `caption_override or overrides` is set, for every platform.
- `workflow.py`: the PUB-035 sidecar update passes `caption_edited=True` unconditionally.

Measured on production (tenant `fetlife`, 2026-11-24 → 2026-12-02): all 9 published images have a
sidecar `caption_submitted` that is byte-identical to `caption_generated`, yet every sidecar says
`caption_edited: True` and every `pv2_caption_history` row says `manual_override`. The record
cannot tell AI output from operator text, which is the reason it exists.

The comparison needed already exists: PUB-051's `_override_angles` keeps a platform's generated
angle only when the override equals (after `strip()`) the sidecar's `caption_generated[platform]`.
It is applied to angles but not to the source or the edited flag.

## Desired Outcome

A platform's caption is "edited" exactly when the text submitted for it differs (after `strip()`)
from the sidecar's `caption_generated[platform]`, or when that cannot be proven equal. The history
row's `caption_source` is per platform, and the sidecar's `caption_edited` is true when any
submitted platform was edited.

## Scope

**In:**
- `caption_source` per platform in the override history save (`ai_generated` when unedited,
  `manual_override` otherwise).
- Sidecar `caption_edited` derived from the same comparison on the override sidecar update.
- `CaptionStore.save_captions_batch` gains an optional per-platform source map.
- One shared "which platforms are unedited" helper used by the angle logic, the source and the flag.

**Out:**
- Backfilling existing rows or sidecars (the mislabel stays in old data; this review documents it).
- Storing rejected or regenerated drafts.
- Any UI change. The UI reads `caption_submitted`, which is written exactly as today.
- A new `caption_source` value (for example `ai_accepted`); `ai_generated` is reused.

## Acceptance Criteria

- **AC1** Given a web publish with `caption_overrides` where a platform's text equals (after
  `strip()`) the sidecar's `caption_generated[platform]`, when the history is saved, then that
  platform's row has `caption_source = "ai_generated"`.
- **AC2** Given an override whose text differs from `caption_generated[platform]`, then that
  platform's row has `caption_source = "manual_override"`. One publish can store different sources
  for different platforms.
- **AC3** Given an override where the sidecar is missing, has no `caption_generated` for the
  platform, or could not be read, then that platform's row has `caption_source = "manual_override"`
  (unprovable equality counts as edited, as today).
- **AC4** Given an override publish where every submitted platform equals its generated caption,
  when the sidecar is updated, then it records `caption_edited: False`; if any platform differs or
  cannot be compared, `caption_edited: True`. `caption_submitted`, `caption` and
  `caption_updated_at` are written as today.
- **AC5** Given the legacy single `caption_override`, the same comparison runs against each
  published platform's generated caption.
- **AC6** Given a non-override publish (AI captions or a partial-retry reuse), `caption_source`
  stays `ai_generated` and no sidecar edit flag is written, as today.
- **AC7** The comparison reuses the sidecar view the override update already read: an override
  publish makes no extra sidecar download.

## Test-first targets

| AC | Test name (exact function) | File |
|----|----------------------------|------|
| AC1, AC2 | `test_override_history_source_is_per_platform_edit` | `publisher_v2/tests/test_caption_edited_flag.py` |
| AC3 | `test_override_without_generated_caption_records_manual_override` | same |
| AC3 | `test_override_sidecar_read_failure_records_manual_override` | same |
| AC4 | `test_unedited_override_writes_caption_edited_false` | same |
| AC4 | `test_edited_override_writes_caption_edited_true` | same |
| AC5 | `test_legacy_single_override_unedited_records_ai_generated` | same |
| AC6 | `test_ai_caption_publish_records_ai_generated_and_no_edit_flag` | same |
| AC7 | `test_override_publish_reads_sidecar_once` | same |
| AC2, AC4 | `test_partial_override_publish_history_and_flag_cover_their_platforms` | same |
| — | `test_caption_source_by_platform_overrides_default` | `publisher_v2/tests/test_caption_history_db.py` |

Mock boundary: `caption_pipeline_fakes` (fake OpenAI client, `SidecarStorage`, scripted
publishers) and an in-memory SQLite `CaptionStore`, as in the PUB-051 override-angle tests.

## Risks

- A browser could change whitespace inside the text (CRLF). Production data shows byte-identical
  round trips today; a changed byte counts as an edit, which errs toward the current behaviour.
- The legacy single-field publish (body `caption`, no `captions`) writes no `caption_submitted`.
  Before PUB-098 its `caption_edited: True` made `_has_operator_caption` true, so Analyze would not
  regenerate over it (PUB-051 guard, `web/service.py`). An unedited legacy publish now writes
  `False`, so Analyze may regenerate. No operator text is lost: it equalled the AI's. The web UI
  sends `captions` on every publish, so this affects API callers of the legacy field only.

## Related

- PUB-035 (sidecar caption update), PUB-051 (override angles, `_override_angles`), #147
  (`caption_submitted`).
