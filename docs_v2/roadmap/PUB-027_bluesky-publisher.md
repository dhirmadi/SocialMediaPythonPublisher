# PUB-027: Bluesky Publisher

| Field | Value |
|-------|-------|
| **ID** | PUB-027 |
| **Category** | Publishing |
| **Priority** | P1 |
| **Effort** | M |
| **Status** | Deferred |
| **Dependencies** | Orchestrator [PUB_01](https://github.com/dhirmadi/platform-orchestrator/blob/main/docs/10_Roadmap/PUB_01_BlueskyPublisherConfig.md) (planned, not built); [PUB-111](archive/PUB-111_strip-image-metadata.md); coordinate with [PUB-108](archive/PUB-108_credential-failure-must-not-drop-platform.md), [PUB-109](archive/PUB-109_publish-outcome-integrity.md) |

## What has to be settled first

Deferred by the owner on 2026-12-05. No handoff is written until the open points are resolved:

1. **Orchestrator contract.** Production is orchestrated and the contract owner ships first. Orchestrator PUB_01 is `planned`; its [#96](https://github.com/dhirmadi/platform-orchestrator/issues/96) is closed but no Bluesky support is in its code. Its draft also does not match today's runtime schema: it shows a `publishers.bluesky` object and a `platforms.bluesky_enabled` flag, while the publisher receives a `publishers[]` array of `{id, type, enabled, credentials_ref, config}` and derives the enable flags itself. The shape under "Proposed contract" needs the orchestrator's agreement.
2. ~~Metadata stripping~~: shipped with PUB-111. The new publisher must send the clean copy, as the others do.
3. **Owner decisions** (below).

## User Story

As a publisher operator, I want to publish images with captions and content self-labels to Bluesky, so that I can reach an audience there with correctly labelled artistic nude and kink photography.

## Problem

The publisher posts to Telegram and email only. Bluesky has an open API (AT Protocol), uses app passwords (no app review or OAuth), and supports self-labels (`porn`, `sexual`, `nudity`, `graphic-media`) that viewers' moderation settings act on.

## Desired Outcome

A Bluesky publisher that behaves like the other publishers: enabled per tenant, captioned by the existing pipeline, leased, recorded and reported per platform.

## Owner decisions needed

| # | Question | Proposed answer |
|---|----------|-----------------|
| O1 | Build it at all, and when? It waits for orchestrator support | After the cleanup items |
| O2 | Default self-label when the tenant sends none, and whether an empty list is allowed | `["sexual"]`; empty list rejected |
| O3 | Accept the added caption cost: each enabled platform adds text to each of the 3 drafts and adds judge calls | Accept |
| O4 | Confirm Bluesky's current community guidelines allow the intended content (not verified here) | Owner reads them |

## Facts verified 2026-12-05

Code (`publisher_v2/src/publisher_v2/`, commit `636cb9a`):

- Adding a platform touches: `config/schema.py`, `config/loader.py` (env-first `PUBLISHERS`), `config/source.py` (orchestrator mapping and credential `provider` dispatch), `config/credentials.py`, `core/models.py` (`CaptionSpec.for_platforms` hard-codes telegram and email), `config/static/ai_prompts.yaml` and `platform_limits.yaml`, `config/static_loader.py` (`PlatformLimitsConfig` needs a field), `utils/captions.py` (`_MAX_LEN`), `services/publishers/` (class, factory, `_sanitize.py`), `utils/logging.py` (redaction), `web/service.py` (`_ensure_*_publisher`), `web/app.py` (`/api/config/publishers` returns keys `telegram`, `email`), `web/templates/index.html` (`PLATFORM_LABELS`), `utils/preview.py`. PUB-059 was trimmed, so there is no typed-caption shortcut; its publisher template ([#278](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/278)) is still open.
- Caption pipeline: best-of-3 drafts (`service_limits.yaml`, `caption_candidates: 3`) with a rule gate and judge, similarity gate, content angles, voice profile and learned voice. These work per platform key from `CaptionSpec`, so Bluesky joins by being in that dict.
- `SHORT_LIMIT_THRESHOLD = 300` (`services/ai.py`): a 300-character platform takes the short-limit path (word budget, condense pass on overshoot). Test this with Bluesky enabled beside email.
- Publish history, drafts and publish records store the platform as a string; no migration.

Protocol (lexicon copies in the `MarshalX/atproto` repository):

- Post text: 300 graphemes and 3000 bytes. Self-labels: `com.atproto.label.defs#selfLabels`.
- Image blob: at most 2,000,000 bytes. `alt` is required (may be empty).
- Tag facets: `app.bsky.richtext.facet#tag`, UTF-8 byte offsets, tag without `#`, at most 64 graphemes.
- Calls: `com.atproto.server.createSession`, `com.atproto.repo.uploadBlob`, `com.atproto.repo.createRecord`.
- The `atproto` SDK (0.0.75) requires `httpx<0.29.0`; this repo locks `httpx` 0.29.0.

## Scope

**In scope:**
- `BlueskyPublisher` in `services/publishers/bluesky.py`, calling the three XRPC endpoints with `httpx.AsyncClient`. **No new dependency**; the SDK is not used
- Config in both env-first and orchestrator mode, self-labels, alt text, hashtag facets, image size cap
- Every file listed under "Facts verified"

**Out of scope:**
- Threads, multiple images, video, replies, reposts, DMs, mentions and link facets, OAuth
- Discovering a self-hosted PDS from a handle (set `service_url`)
- The orchestrator's own changes

## Proposed contract (needs orchestrator agreement)

- Orchestrator: `publishers[]` entry `{"type": "bluesky", "enabled": true, "credentials_ref": ..., "config": {"content_labels": [...], "service_url": ...}}`; `/v1/credentials/resolve` returns `{"provider": "bluesky", "version": ..., "handle": ..., "app_password": ...}`.
- Env-first: `PUBLISHERS` entry `{"type": "bluesky", "handle": ..., "content_labels": [...]}` plus secret `BLUESKY_APP_PASSWORD`.
- `service_url` is optional, `https` only, default `https://bsky.social`.
- `PlatformsConfig.bluesky_enabled` is a publisher-internal flag, default false.

## Acceptance Criteria

- AC1: Given `bluesky_enabled` with complete config, then `build_publishers` returns telegram, email, bluesky in that order and the Bluesky publisher is enabled; with the flag off or credentials missing it is disabled and never called
- AC2: Given valid credentials, when `publish()` runs, then createSession, uploadBlob and createRecord are called once each, the record has `text`, `createdAt` and an `app.bsky.embed.images` embed, and the result is success with the record URI as `post_id`
- AC3: Given a longer caption, then `format_caption("bluesky", ...)` returns at most 300 characters
- AC4: Given Bluesky enabled, then `CaptionSpec.for_platforms` includes `bluesky` (max 300) after the existing platforms; disabled, the specs and caption prompts are unchanged
- AC5: Given `context["alt_text"]`, then it is the image `alt`; without it `alt` is an empty string
- AC6: Given a caption with hashtags after multi-byte characters, then each tag facet's byte range covers exactly `#tag`
- AC7: Given configured labels, then the record self-labels carry them; with none configured the O2 default applies; an unknown label is a configuration error
- AC8: Given an image whose variant exceeds 2,000,000 bytes, then the uploaded blob is within the limit, carries no metadata (PUB-111) and the source file is unchanged
- AC9: Given createSession or uploadBlob fails with a network error or 5xx, then it is attempted at most 3 times and the result is failed, not ambiguous
- AC10: Given createRecord times out, drops after sending or returns 5xx, then it is not retried and the result is `success=False, ambiguous=True` (PUB-109); a 4xx is failed, not ambiguous
- AC11: Given a Bluesky failure of any kind, then other platforms still publish, and no password, token or authorization header appears in the result or logs
- AC12: Given env-first config with the entry and no `BLUESKY_APP_PASSWORD`, then loading fails with a configuration error naming the variable
- AC13: Given orchestrator config, then the entry maps to `BlueskyConfig` and the secret is resolved lazily; a resolution failure gives a failed Bluesky result as in PUB-108, never a silently dropped platform
- AC14: Given preview or dry run, then no HTTP request is made to Bluesky and no publish state changes; CLI preview shows the formatted Bluesky caption
- AC15: Given the web API and UI, then `/api/config/publishers` returns a `bluesky` boolean, the caption editor is labelled "Bluesky", and `captions` overrides must cover it when enabled
- AC16: This item closes no GitHub issue (#278 belongs to PUB-059)

## Related

- [PUB-017](archive/PUB-017_multi-platform-publishing.md), [PUB-025](archive/PUB-025_platform-adaptive-captions.md), [PUB-026](archive/PUB-026_ai-alt-text.md)
- [PUB-030](PUB-030_mastodon-fediverse-publisher.md): sibling; implement one first and reuse its shape

## Change Log

- 2026-12-05 — The owner cut PUB-059's typed platform captions, so this item no longer waits on it. Effort S to M: adding a platform stays a change across several files.
- 2026-12-05 — Re-verified against current code and protocol. Status Not Started to Proposal (orchestrator contract, PUB-111, owner decisions). SDK replaced by `httpx` (version conflict); post creation is no longer retried (duplicate posts); ACs rewritten; stale Instagram and archive links fixed.
- 2026-12-05 — Deferred by the owner: needs orchestrator support that does not exist.
