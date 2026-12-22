# PUB-108: A Credential Failure Must Not Silently Drop a Platform

| Field | Value |
|-------|-------|
| **ID** | PUB-108 |
| **Category** | Publishing |
| **Priority** | P0 |
| **Effort** | S |
| **Status** | Done |
| **Dependencies** | — |

## User Story

As a publisher operator, I want a platform whose secret cannot be resolved to be reported as failed, so that an image is never archived without reaching every enabled platform.

## Problem

`WebImageService._ensure_email_publisher` and `_ensure_telegram_publisher` (`web/service.py:483-539`, called from `_ensure_publishers` at `:541-546`, at `6478eb7`) set `config.platforms.*_enabled = False` on the cached tenant service when credential resolution fails. One transient orchestrator error disables the platform until the service is rebuilt (up to 600 s). Reproduced: only Telegram ran, the image was archived, the response reported success, and the next publish did not retry the credential.

## Desired Outcome

Enabled platforms stay enabled. A platform that cannot be made ready is reported as failed, blocks archiving, and is retried on the next publish. Retry needs a publish store; without one, if another platform succeeded, the image stays in the folder and publish answers 409. In orchestrated mode that case ends when PUB-054 makes a database mandatory.

## Scope

**Why removing the flag mutation is not enough:** a publisher without a secret reports `is_enabled() == False`, so the workflow would still skip it silently and archive. The platform must take part in the run and fail.

**In scope:**
- Orchestrated web path (`web/service.py`): never change `config.platforms.*_enabled`
- A platform that is enabled in config but has no secret after resolution (resolution error, invalid payload, or no credential ref) takes part in publish as a failed result
- Resolution is attempted again on every publish
- `content.debug`: an unavailable platform is still reported as failed (today's no-send branch would report it as sent)

**Out of scope:**
- CLI and standalone mode: the env loader already refuses to start without the secret
- Email listed by the orchestrator without `password_ref`, recipient or sender, which `config/source.py` never marks enabled (see Open question)
- Telegram listed by the orchestrator without `channel_id`: `config/source.py` never marks it enabled, so it is skipped silently (see Open question)
- Standalone and CLI: an email entry with no sender or SMTP server loads as enabled but `EmailPublisher.is_enabled()` is false, so it is skipped silently
- Overlapping publishes of different images with a store: a retry may wait for the lease TTL (tracked separately)
- Retry backoff: publishes are user-initiated and rate limited
- Retrying a partial publish without a publish store (orchestrated mode: removed by PUB-054; standalone: tracked separately)
- Credential cache behaviour (PUB-053)

## Acceptance Criteria

- AC1: Given SMTP resolution raises `OrchestratorUnavailableError` (and, separately, `CredentialResolutionError`), when publish runs, then Telegram is sent, the email result is `success=False` with error `credential unavailable`, `archived` is false and `config.platforms.email_enabled` is still true.
- AC2: Given a publish store and AC1 happened, when the next publish resolves the credential, then only email is sent and the image is archived.
- AC3: Given Telegram resolution fails the same way, then AC1 and AC2 hold with the platforms swapped.
- AC4: Given the credential payload fails validation (`ValidationError`, `TypeError`, `JSONDecodeError`, `TenantNotFoundError`) or carries an empty secret, then the result is as in AC1.
- AC5: Given Telegram (and, separately, email) is enabled with no credential ref, when publish runs, then its result is `success=False` with error `credential not configured` and the image is not archived.
- AC6: Given every enabled platform is unavailable, then nothing is sent (both fake send logs are empty), the image is not archived, `any_success` is false and `results` holds exactly the enabled platforms, each `success=False` with its fixed reason.
- AC7: Given a failed resolution, then a later publish calls the credential source again for that ref. Given two overlapping publishes of different filenames, gated so that the failing resolution completes between the other run's `_ensure_publishers` and its publisher selection (and again in the reverse completion order), then each response's `results` holds exactly the enabled platforms.
- AC8: Given a failed resolution, then `/api/config/publishers` and caption coverage still include the platform.
- AC9: Given publish is disabled, then publish raises `PermissionError` before any credential call (regression guard, passes before the change).
- AC10: Given any of these failures, including a schema-invalid payload that carries a sentinel secret, then no log line or response contains the sentinel or exception text.
- AC11: This item closes no GitHub issue.
- AC12: Given `content.debug` and an unavailable platform, then its result is `success=False` with the fixed reason, `any_success` is false and nothing is sent.
- AC14: Given standalone mode (no orchestrator) with email enabled but not ready (no sender), when publish runs, then `results` has no `email` key and no `UnavailablePublisher` is built (regression pin: standalone unchanged).
- AC13: Given no publish store and AC1 happened, then the image is still in the folder and a second publish raises `AlreadyPublishedError` (409) and sends nothing. Given no store and every platform unavailable, then the second publish is not refused.

## Implementation Notes

- Add a small `UnavailablePublisher(Publisher)` in `services/publishers/`: `platform_name` from the constructor, `is_enabled()` true, `publish()` returns `PublishResult(success=False, ...)` with the fixed reason and does no I/O. In orchestrated mode only, `WebImageService._ensure_publishers` swaps it in after `build_publishers` for every config-enabled platform whose built publisher is not `is_enabled()`, whatever the reason; with no recorded failure reason (an empty `bot_token` or `password` validates) it reports `credential unavailable`. On a real publish the workflow needs no change: the lease is claimed, marked `failed`, and retried next time. Its no-send branch (`core/workflow.py`, the `else` that records `success=True`) must not report an `UnavailablePublisher` as success: call its `publish()`, which does no I/O (AC12).
- Each `_ensure_*_publisher` returns its failure reason (or None); nothing about the failure is stored on the service, which is shared by overlapping requests. `_ensure_publishers` builds the list from those return values. Build and swap in a local list, then assign once. Invariant: every list `_ensure_publishers` assigns to `self.publishers` holds, for each platform enabled in config, either a publisher that reports `is_enabled()` or an `UnavailablePublisher`.
- Failure logs keep using `describe_error(exc)` (class, status, code only); never exception text. The no-send branch is `core/workflow.py:986-990`; archiving requires `all_success` (`:1180-1195`).
- Per-platform failure is chosen over a whole-publish 503, so one broken secret does not stop the other platform.

## Open question (does not block)

Should an email publisher the orchestrator lists without `password_ref`, or a Telegram entry without `channel_id`, also be reported as failed? Both are skipped at config mapping time, so the swap rule never sees them. This is an orchestrator contract question; no item owns it yet.

## Related

- Source: full code review of 2026-12-05 at commit `636cb9a`. Paths are relative to `publisher_v2/src/publisher_v2/` unless they start at the repo root; line numbers are from that commit. Re-checked 2026-12-21 at `6478eb7`: every finding still present.
- #86 removed the same pattern for AI credentials

## Change Log

- 2026-12-05 — Spec hardened for Claude Code handoff.
- 2026-12-05 — Re-checked against `636cb9a` and the owner decisions: corrected line numbers and the owner of the no-store case, and the test patterns in the handoff. ACs unchanged.
- 2026-12-05 — Adversarial review: an empty secret passed validation and would still drop the platform; AC4 and the swap rule now cover it.
- 2026-12-05 — Second independent review: added AC12 (debug reported an unavailable platform as sent) and AC13 (no-store case); AC6, AC7, AC9 and AC10 tightened; remaining silent-skip paths listed as out of scope.
- 2026-12-21 — Re-checked against `6478eb7`: findings unchanged; line numbers refreshed; logging note points to `describe_error` (PUB-135/PUB-113 shipped). ACs unchanged.
- 2026-12-21 — Review: AC5 extended to email; AC14 added (standalone pin; the orchestrated-only guard was otherwise untested).
- 2026-12-21 — Shipped in PR #414. Status Done; archived.
