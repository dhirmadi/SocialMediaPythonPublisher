# PUB-109: Publish Outcomes: No Resends After Ambiguous or Partial Success

| Field | Value |
|-------|-------|
| **ID** | PUB-109 |
| **Category** | Publishing |
| **Priority** | P0 |
| **Effort** | M |
| **Status** | Done |
| **Dependencies** | PUB-056 part A, PUB-063, PUB-107, PUB-112, PUB-126 (all Done); coordinate with PUB-054 (lease state), which follows |

## User Story

As a publisher operator, I want a post that may have been delivered never to be sent again automatically, so that my audience does not receive duplicates.

## Problem

- Email: the confirmation copy is sent after the service mail inside the same `try`. If it fails, the publish is recorded `failed` and resent. `confirmation_to_sender` defaults to on, so a rejected confirmation address makes every publish "fail" after delivery. Reproduced.
- Email: a disconnect or timeout during DATA or QUIT is recorded `failed`.
- Telegram: `TimedOut` (5 s default read timeout) is recorded `failed`, although Telegram may have accepted the photo. The `unknown` state only covers the outer 120 s timeout. The bot's HTTP client is never closed, because `Bot.shutdown()` does nothing on an uninitialised bot.
- `WorkflowOrchestrator._lease_tokens` is instance state keyed by platform on a shared per-tenant orchestrator (`core/workflow.py:148, 1461, 1503`). Overlapping publishes of different images lose each other's marks; rows stay `leased` and, if the image stays in the folder, can be posted again after the TTL. Reproduced.
- A run that stops while it sends, or while it records the results, leaves its rows `leased`. After the TTL (600 s) the image is sent again. Two ways to get there: the process is killed (a deploy: uvicorn waits for the request without limit and the platform kills it after 30 s, so no code runs), or the run is cancelled. Reproduced for a cancel on `384a9bc`: both platforms had received the post and both rows stayed `leased`.
- Without a store, the posted set is written only after the sidecar and history updates, so a cancellation in between loses it.
- A retry that owns no lease can still rewrite the sidecar with caption text that was never sent.

## Desired Outcome

Every send ends as published, failed (certainly not delivered) or unknown (possibly delivered). Only `failed` is retried automatically.

## Scope

**In scope:**
- Lease tokens held per run, not on the orchestrator
- `PublishResult.ambiguous: bool = False` (additive). `success=False, ambiguous=True` means possibly delivered and is recorded `unknown`
- Telegram and email outcome classification
- Selection skips images blocked only by `unknown`
- Sidecar update only when this run sent something
- With a store, each row is marked `unknown` just before its send starts and overwritten with the outcome after it (the crash-safety part of #200, taken over from PUB-054 without its `publishing` status)
- On a cancel, one bounded attempt to record the outcomes
- Images held back by `unknown` are visible in the log and in the run's result

**Out of scope:**
- The rest of #200: selection through the store and the TTL floor (PUB-054)
- A process killed while sending without a store (standalone only; accepted)
- Fully published but unarchived images in selection (PUB-054)
- An operator screen to resolve `unknown` rows
- Response and UI wording (PUB-110)
- Unexpected exceptions escaping a publisher (stays `failed`; publishers must not raise)

## Classification

| Platform | Condition | Result |
|---|---|---|
| Telegram | error before `send_photo` is awaited (file, client construction) | failed |
| Telegram | `BadRequest`, `Forbidden`, `InvalidToken`, `RetryAfter`, `ChatMigrated`, `Conflict` | failed |
| Telegram | `TimedOut` or `NetworkError` whose `__cause__` is `httpx.ConnectTimeout`, `httpx.PoolTimeout`, `httpx.ConnectError`, `httpx.InvalidURL` or `UnicodeError` | failed |
| Telegram | any other `TimedOut` or `NetworkError`, and any other exception from `send_photo` | ambiguous |
| Telegram | error from client shutdown | does not change the result |
| Email | any error before the service `sendmail` is called (message build, connect, STARTTLS, login) | failed |
| Email | service `sendmail` raises `SMTPRecipientsRefused`, `SMTPSenderRefused`, `SMTPHeloError`, `SMTPNotSupportedError`, `SMTPDataError` with `smtp_code >= 400`, or `ValueError` (includes `UnicodeError`; raised only before the message body is sent) | failed |
| Email | service `sendmail` raises anything else, including `SMTPDataError` with any other code | ambiguous |
| Email | any error after the service `sendmail` returned (confirmation build or send, QUIT) | success, warning logged |
| Workflow | publisher exceeds `publish_timeout_for` | ambiguous; error text stays `publish timeout` |
| Workflow | the run, or a publisher task, is cancelled before the publisher returned | ambiguous |

`BadRequest` subclasses `NetworkError`: test the rejection types first. For email, capture the outcome in a `try/except` directly around the service `sendmail` call and store it; never classify the exception that leaves the `with` block, because the QUIT on exit can replace it.

## Acceptance Criteria

- AC1: Given the service `sendmail` returns and the confirmation `sendmail` raises, then the result is success and `email_confirmation_failed` is logged without addresses or exception text.
- AC2: Given the service `sendmail` returns and closing the SMTP session raises, then the result is success.
- AC3: Given the service `sendmail` raises `SMTPServerDisconnected` or `TimeoutError`, then `success` is false and `ambiguous` is true; given each rejection type or a login error, then `ambiguous` is false.
- AC4: Given each Telegram row of the table, then the result matches it.
- AC5: Given `send_photo` succeeds and client shutdown raises, then the result is success.
- AC6: Given a Telegram publish, success or failure, then the HTTP client it created is shut down, and connect, read, write, media-write and pool timeouts are set explicitly, with defaults each below the default publish timeout
- AC7: Given an ambiguous result and a publish store, then the row is `unknown`, the image is not archived, and a second run does not send that platform.
- AC8: Given an ambiguous result and no publish store, then the image's hashes are written to the posted set and a second run does not send, even if another platform failed in the same run (that platform is then not retried)
- AC9: Given two overlapping runs of different images on one orchestrator, then every row of both ends with its own run's final status.
- AC10: Given an override publish where no platform in this run's publish targets ended success or ambiguous (rows pre-filled as already published do not count), then the sidecar is unchanged. An ambiguous-only run does update the sidecar; caption history and draft closing stay success-only
- AC11: Given a publish store and the first candidate's enabled platforms are all `published` or `unknown` with at least one `unknown`, when automatic selection runs (hashing and legacy branches), then another image is chosen, and one WARNING `selection_skipped_unconfirmed` names each skipped image with its hash; when nothing else is left, the error is `No new images to post (N awaiting a delivery check)`; selecting such an image by name still reports the blocked platforms.
- AC12: Given the store query for AC11 fails, then selection proceeds as today and the claim still fails closed.
- AC13: Given preview or dry run, then nothing is sent, no publish record is written and no blocked-hash query changes state.
- AC14: Given a publish store and a failed result that is not ambiguous, then it is still retried on the next run as today
- AC15: This item closes no GitHub issue (#200 stays with PUB-054).
- AC16: Given the run is cancelled while publishers are sending, then each platform whose publisher had returned is recorded with its own result and each other one is `unknown` (with a store), or the image's hashes are written to the posted set unless every result is a certain failure (without), the cancellation still propagates, and a second run does not send the platforms that are `published` or `unknown`.
- AC17: Given every publisher has returned and the run is cancelled while it records the results or at any later step, then every row is recorded as in AC16 or stays `unknown`, never `leased`, (with a store) or the posted set holds the hashes (without), and the cancellation still propagates.
- AC18: Given a publish store, when a publisher is called, then its row is already `unknown` with this run's lease token; a run killed at any later moment leads to no second send of that platform, also after the TTL.
- AC19: Given the mark before the send fails or matches no row, then that platform is not sent, its result is a failure that is not ambiguous, and the other platforms are unaffected.

## Implementation Notes

- `execute()` creates a local `dict[str, datetime]` and passes it to the claim and to `_mark_publish`; delete `self._lease_tokens`. Keep the PUB-086 cancellation release working on the same dict.
- Selection (AC11): drop candidates blocked by content hash before `_flow_order`, so that the log and the preview reason describe the image that is chosen; check SHA-256 after the download. The "all duplicates" fast path counts blocked images as not available, so a folder with only posted and blocked images downloads nothing. Preview runs the query too, so it shows the image a real run would take.
- Row status: success → `published`; ambiguous → `unknown`; otherwise `failed`. The error text `delivery unconfirmed: ...` is only for ambiguity returned by a publisher; the workflow's own timeout keeps `publish timeout` and sets `ambiguous=True`.
- New read-only store method, for example `blocked_hashes(tenant, platforms) -> set[str]`: the hashes where every platform passed in is `published` or `unknown` and at least one is `unknown`; an empty platform list gives an empty set. Pass the names of the enabled publishers, PUB-108's unavailable ones included. The method is used by `_select_image` for automatic selection only: skip any candidate whose content hash or SHA-256 is in the set. Adding it to the posted sets alone is not enough, because the content-hash path only deprioritises by content hash and skips by SHA-256. Bound the query with the existing claim timeout.
- Telegram: create the client inside the `try`. Pass one `HTTPXRequest` (with the timeouts) as both `request` and `get_updates_request`, and await its `shutdown()` in `finally` inside `try/except`. `Bot.shutdown()` is a no-op on an uninitialised bot. Timeout values live in `service_limits.yaml`.
- Email: build the message and call `as_string()` before the `try` around the service `sendmail`, so a build or file error stays `failed`.
- Before the send (AC18, AC19): `mark(..., "unknown", error="send started; outcome not recorded", lease_token=...)`, concurrently for all rendered platforms, then send. `mark` is fenced on `leased_at` only, so the outcome can overwrite it, and `acquire_lease` never reclaims `unknown`. `UnavailablePublisher` does no I/O: do not mark it before. A certain failure whose final mark fails stays held back; that is the price of never sending twice.
- Compute every text and timeout first, then create the publisher tasks with no `await` in between, and clear `pending_leases` per platform only when its mark before the send has landed. Otherwise an error for the second platform lets the first post go out unrecorded.
- Cancellation (AC16, AC17): cancel the unfinished publisher tasks, wait for them, classify each, make one shielded attempt to record, write the posted set, then re-raise. The attempt is limited by `publish_claim_timeout_seconds`; that limit starts at the cancel. A normal run puts no new limit on marks. Run marks concurrently. A cancelled run does no sidecar, history, catalog or archive work.
- A platform without a lease token is never marked: log a warning. `mark` without a token writes unfenced.
- Write the posted set (AC8, AC17) directly after the marks, before the sidecar, history and draft steps. Its conditions stay the same: with a store only when every platform succeeded, without one on any success or ambiguous result.
- Until PUB-110, an ambiguous result shows in the UI as that platform's error. Use the error text `delivery unconfirmed: check the platform before reposting`.
- Suggested timeouts: connect 10 s, read 60 s, write 30 s, media write 60 s, pool 5 s. A longer read timeout than today's 5 s also makes ambiguous results rarer. They apply per socket operation; the 120 s publish timeout stays the overall limit.
- Known cost: a connection lost before the server has the message (for example at `MAIL FROM`), and a Telegram HTTP error other than the listed rejections (such as 413), count as ambiguous. That can hold back a post that was not delivered; it never sends one twice.
- Operators clear an `unknown` row by hand (table `pv2_publish_record`: `failed` to send again, `published` if it arrived); document the query in `docs_v2/05_Configuration/CONFIGURATION.md`, with the `selection_skipped_unconfirmed` log line that links a hash to its image (the table has no filename).
- PUB-054 no longer needs the `publishing` status, its migration or the `--release-publishing` flag; `unknown` stays terminal.
- PUB-112 lands first: the email connection may be `SMTP` or implicit-TLS `SMTP_SSL`, and it may refuse before login. The Email rows apply to both; those refusals are `failed`.
- The no-store rule (AC8) covers every run without a store. After PUB-054 that means standalone mode only.

## Related

- Source: full code review of 2026-12-05 at commit `636cb9a`. Paths are relative to `publisher_v2/src/publisher_v2/` unless they start at the repo root; line numbers are from that commit.
- PUB-054, PUB-086, #139, PUB-110

## Change Log

- 2026-12-05 — Spec hardened for Claude Code handoff.
- 2026-12-05 — Re-checked against `636cb9a` and the planned order: recorded PUB-056/126/112 as earlier, tightened the selection note, and corrected the existing-test notes in the handoff. ACs unchanged.
- 2026-12-05 — Adversarial review: specified timeout text and row statuses, `blocked_hashes` semantics, message build outside the send `try`, PUB-063/107 ordering; added AC16 (cancel during send).
- 2026-12-27 — Re-checked against `384a9bc`: all listed defects are still there. AC16 made precise; AC17 added for a cancel after sending (reproduced); posted set written earlier; timeouts suggested; known cost recorded.
- 2026-12-27 — Independent review: a deploy kills the process, so a cancel handler alone does not help. Rows are now marked `unknown` before the send (AC18, AC19; taken from PUB-054, owner decision). Held-back images are logged and named in the result; causes that prove nothing was sent added to the table.
- 2026-12-27 — Shipped in PR #442 (`e0f74fd`); production v92.
