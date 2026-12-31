# PUB-054: Publish State Integrity — Database-Required State, Dedup Through the Store, Publishing Lease

| Field | Value |
|-------|-------|
| **ID** | PUB-054 |
| **Category** | Foundation |
| **Priority** | P1 |
| **Effort** | M |
| **Status** | Done |
| **Dependencies** | PUB-047, PUB-109, PUB-110 (all Done) |

## User Story

As a publisher operator, I want a run to either publish something new, or tell me plainly that nothing is left, and never to post the same image twice or block another tenant's image, so that the cron log means what it says.

## Problem

Review [#177](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/177), security H1 and performance H3, M1, M10:

1. **Posted state is not tenant-keyed.** `utils/state.py` keeps one `posted.json` per process. Automatic selection reads it with or without a publish store; a named image (web publish) is refused by it only without a store. In orchestrated mode without a database, tenant A's publish makes tenant B's byte-identical upload return 409 "Image already published", which reveals that someone else published it.
2. **Selection ignores fully published images.** PUB-109 made automatic selection pass over images held back by `unknown`, but an image that is `published` on every platform is still picked when it is in the folder. The claim then pre-fills every platform as success and the run reports `success=True` with nothing posted. With `content.archive=false`, or when archiving keeps failing, this repeats.
3. **An idle run looks like a failed run.** "No new images to post" and "No images found" exit with 1, the same as a crash.

4. **Finishing an image changes its publish date.** A run that sends nothing because every platform already has the post still stamps the catalog with the current time (`mark_published`), so the flow-aware pick believes it was posted today. PUB-110's finish button does this too.

**Who is affected (checked 2026-12-28 against `b8e103c`).** Both hosted apps have a database, so item 1 cannot happen there today; the change makes that a rule. Item 4 can happen in production. Items 2 and 3 concern command-line runs only: the web app always publishes a named image, and production has no scheduled runs.

## Desired Outcome

Orchestrated mode requires a database and never touches the posted-state file. An automatic run posts something new, or ends as `nothing_left_to_publish` with its own exit code.

## Scope

**In scope:**
- Orchestrated mode (web lifespan and CLI start) refuses to start without `DATABASE_URL`, with a `ConfigurationError` naming the variable (#199, owner decision). "Orchestrated" is `not RuntimeSettings.is_standalone` in both places
- Orchestrated mode neither reads nor writes the posted-state file, and a real run without a publish store sends nothing there: with the file gone, nothing else would stop a second post. No tenant key, no file migration; standalone mode is unaffected
- Automatic selection passes over images that are `published` on every enabled platform, with the same single query as PUB-109's held-back images (#200)
- A run that sent nothing does not move an existing publish date in the catalog
- Outcome `nothing_left_to_publish`, for automatic runs only: `WorkflowResult.outcome`, a log event of that name and CLI exit code 3
- `CONFIGURATION.md` documents the rule, the outcome and the exit codes

**Dropped:**
- Automatic archiving of leftover published images (owner decision 2026-12-31): such images stay in the folder, are counted in the log line, and are finished by name (`--select`) or with the page's finish button
- `publishing` status and migration (2026-12-27, PUB-109 made it unnecessary)
- Longer lease TTL floor (owner decision 2026-12-27): since PUB-109 a run whose lease was taken over cannot mark its row, and without that mark it does not send. A short TTL can waste an AI call but no longer cause a second post. Only the outdated comment in `runtime_settings.py` is corrected

**In scope (absorbed 2026-09-27 from the DRY review, [#291](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/291)):**
- While #199 is done, `utils/state.py` collapses the paired helpers (`load_posted_hashes`/`load_posted_content_hashes`, `save_posted_hash`/`save_posted_content_hash`) into `load_posted() -> (hashes, content_hashes)` and `save_posted(sha, content_hash)`: one read for the selection, and one locked read and write for the save (part of [#284](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/284))
- While the claim and marks are edited for #200: a `_key(tenant, content_hash, platform)` helper replaces the repeated WHERE clauses in `db/publish_store.py`, including PUB-110's `resolve_unknown`; `_claim_publish_targets`' unreachable `store is None` guard goes (its `nonlocal` went with PUB-110) (part of [#284](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/284))

**Out of scope:**
- Runs without an enabled platform: an image is picked, nothing is sent and the exit code is 1, as today
- Postgres timeouts and fail-closed claim (PUB-047)
- Workflow stage extraction (PUB-058); this item adds the minimum to `_select_image` and the claim and does not restructure

- A named image that is already published everywhere: today's behaviour stays (nothing is sent, the archive is completed). The web answer says so since PUB-110
- An image that another run is sending right now counts as awaiting a delivery check until its outcome is recorded, as today

## Acceptance Criteria

- AC1: Given orchestrated mode and no `DATABASE_URL` (unset or blank), when the web app or the CLI starts, then it fails with a `ConfigurationError` naming `DATABASE_URL` before any storage, AI or publish call; given the CLI finds that variable only in its environment file, then it starts; given standalone mode without it, then both start as before. The mode comes from the process environment only: an orchestrator address that is only in the CLI's environment file does not make the run orchestrated. The refusal also applies to `--preview` and `--dry-publish`. A refused web start leaves `app.state.runtime_settings` unset.
- AC2: Given orchestrated mode with a database, when an automatic and a named run execute, then the posted-state file is neither read nor written and not created; given standalone mode, then the file behaves as before, with or without a database. Given orchestrated mode and an orchestrator object without a publish store, when a real run would send, then it stops before the AI stage with the error `publish_store_unavailable`; preview, dry-run, debug and publish-disabled runs work.
- AC3: Given three images of which two are `published` on every enabled platform and archive is off, when a run selects, then the third is chosen every time, whatever the order.
- AC4: Given an image `published` on some enabled platforms and `failed` or absent on another, then it can still be selected, and only the missing platform is sent. In standalone mode an image in the state file stays excluded, as today.
- AC5: Given every image is fully published and archive is off, when a run executes, then `outcome` is `nothing_left_to_publish`, `success` is false, nothing is downloaded when the listing has content hashes, one INFO `nothing_left_to_publish` is logged with the counts of published and held-back images, and the CLI exits with 3. The error text is `No new images to post (all duplicates)`, or the one about a delivery check when images are held back.
- AC6: Given an empty image folder, only held-back images, or only images in the state file (standalone), then the outcome and exit code are those of AC5; the error texts stay as today (`No images found`, `No new images to post (N awaiting a delivery check)`). Given a named image, then `outcome` is None and the exit code is 1, also when the folder is empty. The log line counts images from the state file separately, and `selection_skipped_unconfirmed` lists held-back images only.
- AC7: Automatic archiving is dropped (owner decision 2026-12-31). Given archive is on and only fully published images are left, when an automatic run executes, then nothing is archived or sent and the outcome is that of AC5; finishing one by name (`--select`) works as today.
- AC8: Given the store query fails, then selection goes on as today and the claim still fails closed. Whatever led to it, a run that finds every enabled platform already published at the claim ends as `nothing_left_to_publish`, with `success` false and exit code 3, when the image was selected automatically; the archive step runs as today. A platform that is busy or unconfirmed at the claim makes the run fail as today (exit code 1).
- AC9: Given a standalone run, when its state file access is counted, then the selection reads it at most once, and saving takes the lock once, with one read and at most one write inside it. The read inside the lock stays: without it two runs could lose each other's entries.
- AC10: Given `db/publish_store.py`, then the `(tenant, content_hash, platform)` predicate is built in one place (checked in review, no source-scanning test), and the existing store tests pass; only those of the renamed selection query change.
- AC11: Given a lease that was taken over by another run, when the first run gets to its send, then it does not send (this pins the reason the TTL floor is unchanged). Covered by `test_pub109_no_send_when_the_first_mark_fails[lease-reclaimed]`; no new test.
- AC12: Given a run in which no platform it sent to succeeded, then an existing publish date in the catalog stays, also when the retry of one platform fails; given there is no date and every enabled platform is published, then it is set to the current time.
- AC13: Given this item ships, when its implementing PRs merge, then #199 and #200 are closed with `Closes #N` in the PR body. The PR body says "Part of #284" (PUB-058 closes it) and explains why #200's floor change was dropped. #181 is closed separately, once both answers are in the orchestrator contract and quoted on the issue.

## Implementation Notes

- One read-only store method answers both questions in one query, for example `closed_hashes(tenant, platforms) -> dict[str, bool]`: every hash whose rows for all `platforms` are `published` or `unknown`, mapped to whether any is `unknown`. It replaces `blocked_hashes`; its bounds, tenant filter and empty-platform rule stay.
- Drop fully published candidates in the same step as held-back ones, before the ranking, and check SHA-256 after the download for images without a content hash.
- `WorkflowResult.outcome: str | None = None` is additive. The web response does not change.
- CLI exit codes: 0 posted, 1 failed, 2 tenant refused, 3 nothing left. Preview keeps 1 for "nothing to show".
- One shared helper does the refusal. Web: load the settings into a local variable, check them, and only then store them on `app.state`; otherwise a refused start leaves them behind, because only the shutdown part clears them. CLI: after `load_application_config`, not at the top, because that call reads the environment file; the mode comes from the settings the run already holds. `/health/ready` and the release phase are unaffected.
- Orchestrated tests that run the lifespan without a database need one (SQLite) or the standalone setting. Do not weaken the check for tests.
- The orchestrator object gets the mode from the settings it already holds; do not read the environment in `core/workflow.py`. This object is also built by the web service, where the store is None if `init_db` never ran.
- Keep the file format, including the `dropbox_content_hashes` key.
- #181: (1) orchestrated mode requires a database; (2) an `auth` block is sent only with a non-empty admin list, otherwise the answer is 404 (contract lines 155-157, seen 2026-12-27). Whether the contract also states (1) still has to be checked in the orchestrator repo.
- Before release: confirm that every orchestrated deployment has `DATABASE_URL`. Production and staging answered `caption_history_db: ok` on 2026-12-27.
- Clarified during the build (2026-12-31):
  - A run that finds everything published at the claim counts that image under `published`, on top of the images passed over at selection.
  - An image that is both in the store rows and in the state file counts once, under what the store says.
  - `--dry-publish` with nothing left exits with 3; only `--preview` keeps 1.
  - A named image that is already published everywhere keeps today's answer (`success` true, exit code 0, `outcome` None). AC6's exit code 1 is for a named image that cannot be found or is refused.
  - No publish date is set when the catalog has none, nothing was sent and some enabled platform is not published.
  - An orchestrated run without a store on an empty folder ends as `nothing_left_to_publish`; the `publish_store_unavailable` stop applies once an image is selected.

## Risks

- The release phase skips the migrations when the database setting is missing, so such a release passes and the app then does not start. Set the database before the first start of a new instance.
- Preview, dry-run, debug and publish-disabled runs on a folder with only published images show nothing, where they show an image today; `--select` still does. Goes in the release notes.

- A hosted app that loses its database setting will no longer start. That is intended: it is visible at once, where today it would silently share state.
- Switching on a new platform with archive off makes every old image in the folder selectable for that platform, one per run. In standalone mode the state file still prevents it; in orchestrated mode it did so only as long as the file existed, which on Heroku is until the next restart. Goes into `CONFIGURATION.md`.
- A scheduler that treats every non-zero exit code as a failure sees no difference; one that checks for exactly 1 does. The change goes in the release notes.

## Success Metrics

- Scheduled runs show `nothing_left_to_publish` on idle days instead of `success` or a failure.

## Related

- Tracker [#177](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/177); sub-issues [#199](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/199), [#200](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/200), [#181](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/181)
- [PUB-006: Core Workflow Dedup Performance](PUB-006_core-workflow-dedup.md)
- Prior fixes #85 (Postgres publish state), #139 (lease expiry)
- 2026-09-27 DRY review [#291](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/291): posted-state and `PublishStore` parts of [#284](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/284) absorbed (Scope, AC9, AC10)

- #315 (a cancel between a lease commit and the workflow recording it wedges the lease until its TTL) is handled separately by [PUB-086](PUB-086_release-leases-claimed-before-cancel.md).

## Change Log

- 2026-09-27 — Issue-closing contract: added an AC naming every GitHub issue this item closes (implementing PR carries `Closes #N`), so no issue is left stale.
- 2026-09-27 — Absorbed the posted-state helper pairs and the repeated `PublishStore` WHERE clause / claim closure from #284 (DRY review #291); added AC8.
- 2026-09-28 — Noted PUB-086 (#315) as a separately shipped lease-release fix.
- 2026-12-05 — Owner decision: orchestrated mode refuses to start without `DATABASE_URL`; replaces the tenant-keyed file option. Scope, AC1, AC7, AC8 and notes updated; H1 retitled.
- 2026-12-05 — Recorded the PUB-109 hand-over: `blocked_hashes` includes `publishing`, `unknown` stays terminal.
- 2026-12-05 — Refreshed against 636cb9a: corrected line references and the posted-file veto description; noted that the CLI is env-first only. Scope and ACs unchanged.
- 2026-12-27 — Owner decision: the crash safety of #200 moved to PUB-109, without the `publishing` status, its migration or the CLI flag. AC4 and AC5 adjusted.
- 2026-12-27 — Re-checked against `ea4edee` after PUB-109: problem statement and ACs rewritten (renumbered); recorded that only command-line runs select automatically; idle runs and leftover archiving specified; the TTL floor change proposed for removal.
- 2026-12-27 — Owner decisions: the TTL floor change is dropped, and PUB-110 is built first. Re-check the claim-related notes and the handoff against PUB-110's code before starting.
- 2026-12-28 — Re-checked against `b8e103c` after PUB-110. Corrected: the CLI check has to run after the environment file is read; AC9 forbade the read inside the lock. Added: no send in orchestrated mode without a store (AC2), named images keep exit code 1 (AC6), leftovers use `finish_only` (AC7), the publish date in the catalog (AC12).
- 2026-12-28 — Independent review with two trial versions: six must-fix points worked in (web start-up order, runs that find everything published at the claim, publish date on failed retries, state-file images, CLI mode). AC7 proposed for removal, owner decision open.
- 2026-12-31 — Owner decision: automatic archiving of leftovers (AC7) dropped. The documented route "set the row to `published`, the next run completes it" becomes "then finish it by name"; the user documentation is corrected.
- 2026-12-31 — Shipped in #449 and released to production (v95). Archived.
