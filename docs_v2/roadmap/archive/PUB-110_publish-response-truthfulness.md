# PUB-110: Publish Responses Tell the Operator What Actually Happened

| Field | Value |
|-------|-------|
| **ID** | PUB-110 |
| **Category** | Web UI |
| **Priority** | P1 |
| **Effort** | M |
| **Status** | Done |
| **Dependencies** | PUB-109 (Done) |

## User Story

As an admin, I want the publish response and screen to match what was sent, so that I do not repost by hand or believe a failed action succeeded.

## Problem

Checked against `ea4edee` on 2026-12-27. Paths are relative to `publisher_v2/src/publisher_v2/`.

1. **A partial publish reads as a failure.** `publish_image` sets `any_success = result.success`, which is true only when every platform succeeded (`web/service.py:1402`). The page then says "no platforms reported success".
2. **Unclear deliveries look like failures.** PUB-109 records them as `unknown`, but the response has only `success` and `error`. The operator is not told to check first, and releasing the image takes SQL.
3. **Workflow errors are dropped.** An image that left the folder since the last listing answers 200 with empty results. So does an unreachable publish store; that shape is deliberate (PUB-047 AC8), but nothing says why it is empty.
4. **`platforms` is accepted and ignored.** Asking for `["email"]` publishes to every enabled platform.
5. **The image list goes stale.** Publish does not clear the 30-second listing cache, and a listing that started before an archive, keep, remove or delete can put old data back.
6. **A missing AI service looks like success.** Without a usable credential, analyze answers 200 with an empty caption; the page empties the editors and says a caption was generated.
7. **Error codes are guessed from text.** Any message containing "not found" becomes 404 "Image not found" and is not logged (`web/app.py:288`); AI and storage faults are all 500.
8. **Without a database** a partial publish cannot be retried: the next attempt gets 409, without a warning beforehand.

## Desired Outcome

The response and the page state each platform's outcome truthfully, a request never does something irreversible the caller did not ask for, faults carry the right status code and are logged, and an admin can release a held-back image from the page.

## Scope

**In scope:**
- `any_success` as documented; additive `partial` and `error`; additive `status` and `retryable` per platform
- Refuse a `platforms` list that is not exactly the enabled set
- Clear the listing after a publish; a listing that was overtaken by a change is not cached
- Analyze answers 503 when the AI service is unavailable; the page never empties editors because of an answer without captions
- Status codes by exception type; every 5xx is logged with a traceback
- Admin-only delivery status on the image, with "It arrived" and "Send again" per platform

**Changed from the earlier version (owner decision 2026-12-27):**
- `platforms` is refused instead of honoured. The page never sends it, and a retry already sends only what is missing. Honouring it would need new rules for archiving, the posted set and caption checks, for a caller that does not exist

**Out of scope:**
- Asynchronous publish jobs (measure duration first, see PUB-123)
- Responses that arrive for another image, and what a 401 or 403 does to the admin state (PUB-120)
- A list of all held-back images. The status is shown when an image is opened
- Retrying one platform without a database; the response says it is not possible
- Publishing with hand-written captions while the AI service is down (fails today when there is no stored analysis, and still does, with a clear message)

## Definitions

Per-platform `status`:

| Status | Meaning | `success` | `retryable` |
|---|---|---|---|
| `published` | Sent by this request, or (in `delivery`) recorded as published | true | false |
| `already_published` | Sent earlier; nothing sent now | true | false |
| `failed` | Certainly not delivered | false | true, except as in AC7, or when the outcome could not be recorded |
| `unconfirmed` | May have been delivered, now or earlier | false | false |
| `busy` | Another run holds it or is sending it | false | false |
| `not_sent` | Debug mode: nothing was sent (AC17) | as today | false |

A row is **being sent** in two cases: its status is `leased` and its `leased_at` is younger than the lease TTL; or its status is `unknown` with the error text of a send that has not been recorded (`_SEND_STARTED`) and its `finished_at` is younger than the lease TTL. The mark before the send sets `finished_at`, so there it is the moment the send began; `leased_at` is the start of the run and can be much older. A missing timestamp counts as being sent. Any other `unknown` row is **waiting for a check**. A `leased` row past the TTL was never sent and counts as `failed`.

`delivery` maps each enabled platform that has a row to `{"status": ..., "token": ...}`. The **token** is set only for a platform waiting for a check. It is an opaque value derived from the image's ETag and the row's `leased_at`, so it names one delivery of one version of the image.

The **enabled set** is the set of platforms switched on in the configuration, without the `generic` caption fallback. A platform whose credential is missing still belongs to it.

## Acceptance Criteria

- AC1: Given Telegram succeeds and email fails, then `any_success` and `partial` are true, `results` keeps its three existing keys and gains `status` and `retryable`, and the page stays on the image, names the platform that succeeded and the one that failed, and says that Publish will send only the failed one.
- AC2: Given `platforms` that is empty, or is not exactly the set of enabled platforms, then the answer is 400 and nothing is claimed or sent; given `platforms` omitted, null, or equal to the enabled set in any order, then publishing works as today. The check is in the service, before anything else happens.
- AC3: Given a publish that archives, then the next `/api/images/list` omits the image; given a listing that was started before a publish, keep, remove, delete or library write finished, then its result is not cached. The same holds for the cached flow rows. A request whose listing was overtaken still gets the ETags of the listing it used.
- AC4: Given the AI service cannot be made available (no credential, back-off, or no key), then analyze returns 503 with a fixed text, the editors keep their text and the page does not say a caption was generated; given the feature is switched off, then the 200 answer stays as it is and the editors keep their text too. A stored social caption is still served in both cases, also when only the Stable Diffusion prompt is missing. A forced regenerate gives 503 when the service is unavailable.
- AC5: Given an exception, then the status follows its type and never its message:
  - missing image or stored object → 404
  - AI service unavailable or AI time limit reached → 503; any other AI error → 502
  - storage, credential or orchestrator fault → 503
  - anything else → 500

  Every 502, 503 and 500 is logged once at ERROR with the traceback and correlation ID, and answers with a fixed text and that ID, never the message of the exception. `get_image_details` no longer turns a storage fault into 404, and `GET /api/images/list` uses the same mapping. The AI time limit and the stand-in AI service get their own exception type, in the workflow and in the service.
- AC6: Given a workflow error for the chosen image, then "file not found" answers 404 (also when the folder has become empty; the CLI text stays), "already published" stays 409, and any other error is in the response field `error` with status 200. With no platform enabled, `error` is `no_platform_enabled`. With the publish store unreachable, `results` stays empty, `any_success` false and `error` is `publish_store_unavailable`; the page says that nothing was sent and that it can be tried again.
- AC7: Given no database and a publish where one platform has the post or may have it, then the failed platform's `retryable` is false and the page says it cannot be sent from here; given nothing went out, then it is true and a second publish is not refused.
- AC8: Given a send with an unclear outcome, or a platform still waiting for a check from an earlier run, then its `status` is `unconfirmed`, the publish response carries `delivery`, the page says to check the platform before sending again, and both choices are shown for it when it has a token. Without a token (no database, or no ETag) no choice is shown and the page says it cannot be released from here; given a platform that is being sent by another run, then it is `busy` and no choice is shown.
- AC9: Given every enabled platform was published before, when the image is published, then nothing is sent, every `status` is `already_published`, archiving is completed as today, and the page says nothing new was sent.
- AC10: Given an admin opens an image with publish records, then the response carries `delivery` as defined above, without error texts; given a visitor who is not an admin, then it is null and the database is not asked. Given the lookup fails or takes longer than 2 seconds, then the image still loads, `delivery` is null and one WARNING is logged.
- AC11: Given a platform waiting for a check, when an admin chooses "It arrived", then its row becomes `published`; when they choose "Send again" and confirm, then it becomes `failed` and the next publish sends only that platform. The choice itself sends and archives nothing.
- AC12: Given a choice whose token does not match the platform's current row and the image's current version, or a row that is not `unknown` or is being sent, then nothing changes and the answer is 409 with the reason. This covers a page that was opened before a later send of the same image, and an image that was replaced under the same name. "Send again" is also refused until 5 minutes after the outcome was recorded, because a mail connection that ran into the time limit can live on for a while. The change is one conditional UPDATE that repeats every condition, including tenant and `leased_at`, so two simultaneous choices cannot both succeed. Without a database the answer is 409 too.
- AC13: Given the choice route, then it requires an admin before the body is read, honours `FEATURE_PUBLISH=false` with 403, validates the filename against the listing, takes the image lock, and logs one INFO line with the platform and the choice.
- AC14: Given every enabled platform is `published` or `already_published` and the image is still in the folder, when the admin presses Publish, then the dialog says that nothing will be sent and that this only finishes the image, no captions are asked for or generated, and the request carries `finish_only: true`. Given such a request and a platform that would still have to be sent (a replaced image, a platform switched on since, or no database), then the server claims, generates and sends nothing and answers 409.
- AC15: Preview, dry run and the CLI output and exit codes are unchanged.
- AC16: This item closes no GitHub issue. The PR body says "Part of #202" (its item 5, storage outage shown as 404); PUB-053 closes that issue.
- AC17: Given `content.debug`, then every platform the run pretends to publish has status `not_sent`, `error` is `debug_mode`, `success` and `any_success` stay as they are today, and the page stays on the image and says that nothing was sent.

## Implementation Notes

- `PublishResult` gets additive fields: `recorded: bool = True`, false when the outcome of a send could not be stored (then `retryable` is false), and `skipped: Literal["already_published", "unconfirmed", "busy"] | None = None`, set by the claim for platforms it does not send. `ambiguous` keeps its meaning. The error text for a blocked platform stays. A blocked row that has become `published` by the time it is read counts as `already_published`; any other change in between counts as `busy`.
- The claim asks for the state of blocked platforms only when there are any, inside the same time budget. An error there fails closed like the rest of the claim.
- One read method on the store, for example `platform_states(tenant, content_hash)`, serves the claim and `delivery`; one conditional write serves the two choices. Token comparison happens in the service, on the row that was read; the UPDATE then requires that row's `leased_at`. Both use the same definition of "being sent". Move the `_SEND_STARTED` text to where the store and the workflow share it.
- The choice must not change `leased_at`: a run that is somehow still alive may then still record the true outcome.
- The row key is the ETag from the listing, the same value the workflow uses. The choice route refreshes the listing first, under the image lock, so that a replaced image is not matched to the old row. Without an ETag, `delivery` is null.
- Add `StorageNotFoundError(StorageError)`, raised by the managed storage call helper for the existing "no such object" codes, and `AIUnavailableError(AIServiceError)`. Existing handlers of the parent classes keep working; the library routes keep their own mapping.
- `_curating` already takes the lock and clears the listing; publish can use it. The generation counter goes up in `invalidate_image_listing` and is compared before a listing or the flow rows are stored.
- The page decides whether to move on: only when at least one platform succeeded and `partial` is false.
- Suggested route: `POST /api/images/{filename}/delivery` with `{"platform": "...", "choice": "arrived" | "send_again", "token": "..."}`, answering the new `delivery` map.
- "It arrived" writes no caption history; the text that was sent is not known for certain. The next Publish finishes the image (archive, catalog date).
- `finish_only` is checked in the claim, after reading the published platforms and before any lease is taken, so a refusal leaves no row behind.
- All response changes are additive. Update ARCHITECTURE.md (routes, fields, status codes) and the "Posts awaiting a delivery check" section of CONFIGURATION.md; the SQL stays for command-line use.

## Risks

- `any_success` becomes true for a partial publish. That is what its documentation always said. A page that was open during the deployment says "Publish complete" until it is reloaded.
- A script that sends a subset in `platforms` gets 400, where it now publishes everywhere without being told. That is intended; it goes in the release notes.
- Analyze and publish faults change from 500 to 502 or 503. Nothing in this repository depends on the 500.
- A keep or remove without a configured folder is a `StorageError` and so answers 503, although retrying does not help; the log line names the cause.
- A mail server that takes longer than 5 minutes after the time limit could still accept a message that is then sent again. The page asks to check first.
- Two images with identical bytes share one record, so a choice made on one counts for both. That is how duplicates are recognised today.

## Related

- [PUB-109](PUB-109_publish-outcome-integrity.md), [PUB-054](../PUB-054_publish-state-integrity.md) (built after this item; both edit the claim), PUB-120, PUB-053 (#202)
- Source: full code review of 2026-12-05 at commit `636cb9a`

## Change Log

- 2026-12-05 — Added AC8 (ambiguous outcome handed over by PUB-109) and AC9 (the standalone partial-publish scope bullet had no AC).
- 2026-12-27 — Owner decision: added the two actions for held-back images (AC10).
- 2026-12-27 — Hardened against `ea4edee`: problem re-checked, ACs rewritten and renumbered, statuses defined, effort S → M. Owner decision: built before PUB-054. Owner decision: refuse a `platforms` subset instead of honouring it.
- 2026-12-27 — Independent review: 7 must-fix and 9 smaller findings worked in (delivery token, `finish_only`, age of a running send, debug mode, exception types, test list). "Send again" waits 5 minutes instead of 2.
- 2026-12-27 — Shipped in PR #444 (`2760399`); production v93.
