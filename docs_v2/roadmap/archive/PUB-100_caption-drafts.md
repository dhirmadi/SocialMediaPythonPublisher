# PUB-100: Keep Every Caption Draft and What Happened to It

| Field | Value |
|-------|-------|
| **ID** | PUB-100 |
| **Category** | AI |
| **Priority** | P1 |
| **Effort** | M |
| **Status** | Done |
| **Shipped date** | 2026-12-03 |
| **Issue** | none filed: step 2 of the 2026-12-03 caption improvement plan |
| **Dependencies** | PUB-098 (Done) |

**Verified:** PR [#372](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/372), merge commit `ae40dfc`, deployed as v59 by `git push`. Release ran alembic 005 → 006 (`pv2_caption_draft` created). 2228 passed / 2 skipped, coverage 94% (`caption_draft_store.py` 94%); ruff format/check and mypy clean; CI green; all Test-first target names present verbatim. `code-reviewer` findings (formatting test, CLI wiring, debug gate) fixed before merge. Known follow-ups, not in scope: the library delete route bypasses the draft close, and concurrent saves for one image can leave two open drafts. The table starts empty at v59 (no backfill, by scope). No issue to close (none filed).

## User Story

As the owner, I want every caption the model writes kept with what I did with it, so that I can see
how often I publish the model's text unchanged and learn from the drafts I rewrote or threw away.

## Problem

`pv2_caption_history` is written only when a publish succeeds. A draft the operator regenerates,
rewrites, or discards with the image is never stored, and the sidecar keeps only the latest draft.
So there is no record of rejected drafts, no edit rate, and nothing to learn from.

Generation sites: web Analyze (`WebImageService._analyze_and_caption_impl`, `force_refresh` =
regenerate) and `WorkflowOrchestrator.execute` (scheduled/CLI publish). Decisions: publish
(`POST /api/images/{filename}/publish`, through `execute`), remove (`/remove`) and delete
(`/delete`). There is no reject endpoint; a regenerate replaces the open draft.

## Desired Outcome

A `pv2_caption_draft` table holds one row per platform per generated draft, with its outcome filled
in when the operator acts. A store method reports the unedited-publish rate.

## Scope

**In:**
- Table `pv2_caption_draft` (migration 006) and `CaptionDraftStore`.
- Writes from web Analyze (AI path only, not a sidecar cache hit) and from `execute`'s AI caption
  generation; outcomes from publish, remove and delete.
- `outcome_summary` for the unedited-publish rate; the same retention as caption history.

**Out:**
- Any UI or new endpoint (a later item can show the rate).
- Backfilling drafts from sidecars.
- Using the drafts for prompts (PUB-101).
- Keep: a kept image stays in play, so its open draft stays open.

## Acceptance Criteria

- **AC1** Migration `006` creates `pv2_caption_draft` with: `id` (BigInteger PK), `tenant`,
  `image_filename`, `image_sha256` (nullable), `platform`, `draft_text`, `model_version` (nullable),
  `angle` (nullable), `source` (`analyze` | `regenerate` | `workflow`), `created_at`, `outcome`
  (nullable: `published_unedited` | `published_edited` | `superseded` | `removed` | `deleted`),
  `published_text` (nullable), `outcome_at` (nullable), and an index on
  (`tenant`, `image_filename`, `platform`, `created_at` desc). Downgrade drops it.
- **AC2** A web Analyze that calls the model stores one draft per returned platform, `source`
  `analyze`, or `regenerate` when `force_refresh` is set; an Analyze served from the sidecar cache
  stores nothing.
- **AC3** Storing a draft marks every earlier open draft (outcome NULL) of the same tenant, image and
  platform `superseded`, with `outcome_at` set.
- **AC4** `execute` that generates captions with the model stores them as drafts with `source`
  `workflow` and the image sha256; preview mode, dry publish and `content.debug` store nothing (web
  Analyze in debug stores nothing either). The CLI wires the store like the web service.
- **AC5** A successful publish closes, per published platform, the newest open draft of that tenant,
  image and platform: `published_unedited` when the published text equals the draft after `strip()`,
  otherwise `published_edited`; `published_text` holds the published text. A platform that failed to
  publish keeps its draft open. A publish with no open draft writes nothing for that platform.
- **AC6** Remove marks the image's open drafts `removed`; delete marks them `deleted`. Keep, and
  remove or delete in preview / dry-run mode, leave drafts open.
- **AC7** `CaptionDraftStore.outcome_summary(tenant, since)` returns the counts per outcome and
  `unedited_rate` = unedited / (unedited + edited), or None with no published drafts. `since` filters
  on `created_at`; other tenants' rows never count.
- **AC8** Draft rows older than `caption_history_retention_days` are pruned when drafts are saved.
  Unlike caption history there is no minimum kept: drafts feed no prompt.
- **AC9** No caption text is logged; a draft-store failure is logged (content-free) and never fails
  Analyze, publish, remove or delete. Without a database every draft call is a no-op.

## Test-first targets

| AC | Test name (exact function) | File |
|----|----------------------------|------|
| AC1 | `test_migration_006_creates_caption_draft_table` | `publisher_v2/tests/test_alembic_migrations.py` |
| AC2, AC3 | `test_analyze_stores_drafts_and_supersedes_open_ones` | `publisher_v2/tests/test_caption_drafts.py` |
| AC2 | `test_analyze_cache_hit_stores_no_draft` | same |
| AC4 | `test_workflow_generation_stores_drafts_not_in_preview` | same |
| AC5 | `test_publish_closes_drafts_as_unedited_or_edited` | same |
| AC5 | `test_unedited_email_with_formatting_closes_unedited` | same |
| AC4, AC5 | `test_ai_caption_publish_closes_unedited` | same |
| AC4 | `test_debug_mode_stores_no_drafts` | same |
| AC5 | `test_failed_platform_keeps_draft_open` | same |
| AC6 | `test_remove_and_delete_close_open_drafts` | same |
| AC7 | `test_outcome_summary_reports_unedited_rate` | same |
| AC8 | `test_old_drafts_are_pruned` | same |
| AC9 | `test_draft_store_failure_never_fails_the_action` | same |

Mock boundary: `caption_pipeline_fakes` (fake OpenAI, `SidecarStorage`, scripted publishers) and an
in-memory SQLite database, as in `test_caption_edited_flag.py`.

## Risks

- Draft rows add one insert per Analyze; one tenant publishes about one image a day, so volume is
  tiny. Retention reuses the caption-history setting.
- Analyze has no image sha256; drafts are matched by tenant, filename and platform, as the sidecar is.

## Related

- PUB-098 (edited flag), PUB-101 (voice examples from edits), PUB-035 (caption history).
