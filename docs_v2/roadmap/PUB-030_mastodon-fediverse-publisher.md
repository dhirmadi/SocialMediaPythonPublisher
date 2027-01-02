# PUB-030: Mastodon / Fediverse Publisher

| Field | Value |
|-------|-------|
| **ID** | PUB-030 |
| **Category** | Publishing |
| **Priority** | P1 |
| **Effort** | M |
| **Status** | Deferred |
| **Dependencies** | Orchestrator [PUB_02](https://github.com/dhirmadi/platform-orchestrator/blob/main/docs/10_Roadmap/PUB_02_MastodonFediversePublisherConfig.md) (planned, not built); [PUB-111](archive/PUB-111_strip-image-metadata.md); coordinate with [PUB-108](archive/PUB-108_credential-failure-must-not-drop-platform.md), [PUB-109](archive/PUB-109_publish-outcome-integrity.md) |

## What has to be settled first

Deferred by the owner on 2026-12-05. No handoff is written until the open points are resolved:

1. **Orchestrator contract.** Production is orchestrated and the contract owner ships first. Orchestrator PUB_02 is `planned`; its [#97](https://github.com/dhirmadi/platform-orchestrator/issues/97) is closed but no Mastodon support is in its code. Its draft also does not match today's runtime schema: it shows a `publishers.mastodon` object and a `platforms.mastodon_enabled` flag, while the publisher receives a `publishers[]` array of `{id, type, enabled, credentials_ref, config}` and derives the enable flags itself. The shape under "Proposed contract" needs the orchestrator's agreement.
2. ~~Metadata stripping~~: shipped with PUB-111. The new publisher must send the clean copy, as the others do.
3. **Owner decisions** (below).

## User Story

As a publisher operator, I want to publish images with captions, a sensitive-media flag and a content warning to a Mastodon instance, so that I can reach Fediverse communities while following their content-warning etiquette.

## Problem

The publisher has no Fediverse support. Mastodon has built-in content warnings and sensitive-media flags, and rules are set per instance.

## Desired Outcome

A Mastodon publisher that behaves like the other publishers: enabled per tenant, captioned by the existing pipeline, leased, recorded and reported per platform.

## Owner decisions needed

| # | Question | Proposed answer |
|---|----------|-----------------|
| O1 | Build it at all, and when, and before or after Bluesky? It waits for orchestrator support | After PUB-027 |
| O2 | Which server is the target? Only Mastodon's API is verified here | Mastodon only; others are "may work" |
| O3 | Defaults for content warning, visibility, sensitive | `"NSFW"`, `unlisted`, `true` (as in orchestrator PUB_02) |
| O4 | Accept the added caption cost (each of the 3 drafts and the judge grow with each platform) | Accept |

## Facts verified 2026-12-05

Code (`publisher_v2/src/publisher_v2/`, commit `636cb9a`): the list of files and caption-pipeline notes in [PUB-027](PUB-027_bluesky-publisher.md#facts-verified-2026-12-05) apply here, except that a 500-character platform does not take the short-limit path (threshold 300).

API ([docs.joinmastodon.org](https://docs.joinmastodon.org/methods/media/), `mastodon/mastodon` source):

- Upload is `POST /api/v2/media`; v1 is deprecated. Images normally return 200; 202 means processing, then poll `GET /api/v1/media/:id` (206 while processing). Alt text is `description`.
- `POST /api/v1/statuses` takes `sensitive`, `spoiler_text`, `visibility` (`public`, `unlisted`, `private`, `direct`) and an `Idempotency-Key` header (kept up to 1 hour).
- **The content warning counts toward the character limit** (`status_length_validator.rb`: default 500, graphemes, `spoiler_text` plus text, each URL counted as 23).
- `GET /api/v2/instance` reports the instance's limits; the documented example shows 500 characters, 16,777,216-byte images and 1500-character descriptions.
- Pixelfed, Pleroma and Akkoma compatibility was **not** verified. Misskey has a different API.

## Scope

**In scope:**
- `MastodonPublisher` in `services/publishers/mastodon.py` using `httpx.AsyncClient`; no new dependency
- Config in both env-first and orchestrator mode, content warning, sensitive flag, visibility, alt text, configurable length limit
- Every file listed for PUB-027

**Out of scope:**
- More than one Mastodon account per tenant, threads, polls, DMs, follow or boost automation, OAuth registration
- Reading limits from `/api/v2/instance`
- Guarantees for non-Mastodon servers
- The orchestrator's own changes

## Proposed contract (needs orchestrator agreement)

- Orchestrator: `publishers[]` entry `{"type": "mastodon", "enabled": true, "credentials_ref": ..., "config": {"instance_url": ..., "content_warning": ..., "visibility": ..., "sensitive": ..., "max_caption_length": ...}}`; `/v1/credentials/resolve` returns `{"provider": "mastodon", "version": ..., "instance_url": ..., "access_token": ...}`.
- Env-first: `PUBLISHERS` entry `{"type": "mastodon", "instance_url": ..., ...}` plus secret `MASTODON_ACCESS_TOKEN`.
- `instance_url` is an `https` origin (no user info, path, query or fragment). In orchestrator mode the config and credential values must be equal, so a token is never sent to another host. Redirects are not followed.
- `PlatformsConfig.mastodon_enabled` is a publisher-internal flag, default false.

## Acceptance Criteria

- AC1: Given `mastodon_enabled` with complete config, then `build_publishers` includes an enabled Mastodon publisher after the existing ones; with the flag off or credentials missing it is disabled and never called
- AC2: Given valid credentials, when `publish()` runs, then the image is uploaded to `/api/v2/media`, one status is created with the media id, and the result is success with the status id as `post_id`
- AC3: Given upload returns 202, then the media is polled until ready before the status is created; if it is not ready within the publish budget the result is failed and no status is created
- AC4: Given `context["alt_text"]`, then it is the media `description`, cut to 1500 characters; without it the field is omitted
- AC5: Given no overrides, then the status has `sensitive` true, `spoiler_text` "NSFW" and visibility `unlisted`; configured values replace each, and an invalid visibility is a configuration error
- AC6: Given a content warning of length W and a limit L (default 500), then the caption is at most L minus W characters; W not smaller than L is a configuration error
- AC7: Given Mastodon enabled, then `CaptionSpec.for_platforms` includes `mastodon` with the tenant's effective limit; disabled, the specs and caption prompts are unchanged
- AC8: Given an instance URL that is not a plain `https` origin, or that differs between config and credential, then the platform fails and no request carries the token
- AC9: Given an upload fails with a network error or 5xx, then it is attempted at most 3 times and the result is failed, not ambiguous
- AC10: Given status creation times out, drops after sending or returns 5xx, then it is not retried in this run and the result is `success=False, ambiguous=True` (PUB-109); a 4xx is failed, not ambiguous. The request always carries an `Idempotency-Key` derived from the media id
- AC11: Given a Mastodon failure of any kind, then other platforms still publish, and the token appears in no result or log
- AC12: Given env-first config with the entry and no `MASTODON_ACCESS_TOKEN`, then loading fails with a configuration error naming the variable
- AC13: Given orchestrator config, then the entry maps to `MastodonConfig` and the secret is resolved lazily; a resolution failure gives a failed Mastodon result as in PUB-108
- AC14: Given preview or dry run, then no HTTP request is made to the instance and no publish state changes; CLI preview shows the formatted Mastodon caption
- AC15: Given the web API and UI, then `/api/config/publishers` returns a `mastodon` boolean, the caption editor is labelled "Mastodon", the limit shown matches AC6, and `captions` overrides must cover it when enabled
- AC16: This item closes no GitHub issue (#278 belongs to PUB-059)

## Implementation Notes

- The length limit is per tenant, while `platform_caption_limit` and `format_caption` read static config only. Both need the tenant value passed through, including in `web/service.py::_platform_limits` and the workflow and CLI preview calls. `tests/test_captions_formatting.py` uses `"mastodon"` as its example of an unknown platform and will need another name.

## Related

- [PUB-017](archive/PUB-017_multi-platform-publishing.md), [PUB-025](archive/PUB-025_platform-adaptive-captions.md), [PUB-026](archive/PUB-026_ai-alt-text.md)
- [PUB-027](PUB-027_bluesky-publisher.md): sibling

## Change Log

- 2026-12-05 — The owner cut PUB-059's typed platform captions, so this item no longer waits on it. Effort S to M: adding a platform stays a change across several files.
- 2026-12-05 — Re-verified against current code and API. Status Not Started to Proposal (orchestrator contract, PUB-111, owner decisions). Media upload moved to v2; content warning now counted against the limit; untestable multi-server AC and Misskey claim removed; status creation no longer retried; instance URL constrained; ACs rewritten.
- 2026-12-05 — Deferred by the owner: needs orchestrator support that does not exist.
