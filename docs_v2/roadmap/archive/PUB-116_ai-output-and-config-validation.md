# PUB-116: Validate AI Output and AI Settings Before They Are Used

| Field | Value |
|-------|-------|
| **ID** | PUB-116 |
| **Category** | AI |
| **Priority** | P2 |
| **Effort** | S |
| **Status** | Done |
| **Dependencies** | — |

## User Story

As a publisher operator curating content, I want empty, malformed or risky model output stopped before publishing, so that nothing odd is posted automatically.

## Problem

- Multi-platform captions accept an empty string, and an object becomes literal text such as `{'caption': 'x'}`.
- No output check for links or @mentions on paths that publish without human review.
- `bool("false")` is true for `vision_fallback_enabled` (`config/loader.py:556`).
- The vision fallback now uses the same settings as the first pass and also fires on permanent 400/401 errors, so it only adds calls.
- Token usage is lost when a paid call fails to parse; caption retries bypass the rate limiter.

## Desired Outcome

Only well-formed captions can be published, and settings mean what they say.

## Scope

**In scope:**
- Reject empty and non-string captions per platform; if no valid candidate remains for a platform, nothing is sent to it and its lease is released
- On publishes with no operator-supplied caption, reject a platform caption containing a URL, bare domain or @mention that does not appear verbatim in any tenant-configured text (system and role prompts, voice profile, platform styles, hashtag string)
- Parse the boolean correctly
- Remove or redefine the fallback; never retry permanent errors
- Meter usage before parsing; acquire the limiter per attempt

**Out of scope:**
- Caption quality work (PUB-052, PUB-064)
- Content moderation service

## Acceptance Criteria

- AC1: Given the model returns `""` or an object for a platform, then that candidate is rejected
- AC2: Given a publish with no operator-supplied caption, when a platform's only candidates contain a URL, bare domain or @mention absent from tenant-configured text, then nothing is sent to that platform and the reason is logged; one that appears verbatim there is allowed
- AC3: Given `vision_fallback_enabled` set to the string `false`, then it is false
- AC4: Given a 401 from vision, then exactly one call is made
- AC5: Given a paid response that fails to parse, then its tokens are metered
- AC6: Given a platform with no valid candidate, then it is reported failed, its lease is released and the image is not archived
- AC7: Given caption retries, then each attempt acquires the rate limiter

## Implementation Notes

Prompt text must not change in this item; run the caption harness if it does. `vision_fallback_*` settings stay accepted (config contract).

## Decisions (2026-12-22, checked against `1bb18ca`)

- **D1 Fallback redefined, not removed.** It runs only when the model answered and the reply is unusable (`VisionReplyError`). Request errors never trigger it, permanent or transient (the retry layer already made 3 attempts). Kept for unusable replies because the catalog backfill relies on it, even though primary and fallback settings are equal by default.
- **D2 Rejection is per platform.** Missing, blank and non-text values are left out. With several candidates, a platform the best one lacks is filled from the next candidate that has it.
- **D3 Links are checked only where nobody reviews.** The workflow passes the configured text; web analyze does not, since the operator sees the caption. Captions reused from a sidecar are checked too, and written again when they hold an unknown link.
- **D4 All platforms rejected** is a normal result with each platform failed (`no valid caption`), not an aborted run.
- **D5 Web editor** leaves a platform with no valid caption empty instead of showing another platform's text.
- **D6 Final check on the formatted text**, right before sending: removing hashtags for email can join text into a new mention or domain.

Remaining hardening is tracked separately.

## Related

- Source: full code review of 2026-12-05 at commit `636cb9a`. Paths are relative to `publisher_v2/src/publisher_v2/` unless they start at the repo root; line numbers are from that commit.
- PUB-105, PUB-057

## Change Log

- 2026-12-05 — AC2 now matches the scope rule (configured URLs allowed); added AC6 (rejected platform outcome) and AC7 (limiter per attempt).
- 2026-12-22 — Decisions D1 to D6 recorded. Shipped in PR #421. Status Done; archived.
