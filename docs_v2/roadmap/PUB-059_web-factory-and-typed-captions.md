# PUB-059: Web Route, Publisher and Service Duplication Cleanup

| Field | Value |
|-------|-------|
| **ID** | PUB-059 |
| **Category** | Web UI |
| **Priority** | P2 |
| **Effort** | M |
| **Status** | Proposal |
| **Dependencies** | PUB-058 (Done) |

## User Story

As a platform maintainer, I want the copied route, publisher, preview and service-construction code written once and the dead web surface deleted, so that a fix lands in one place.

## Trimmed 2026-12-05 (owner decision)

The web app factory and typed captions are not needed. The filename keeps its old slug. Cut:

- From [#209](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/209): `create_app`, moving module globals to `app.state`, the import-time env read, moving image and config routes into new routers, the single service dependency and `get_service` deletion, one CSP origin source, fewer `conftest.py` resets
- From [#210](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/210): `Platform`, `PlatformCaptions`, `SidecarDocument`, `parse_model_json`, frozen `ApplicationConfig` and the voice-profile mutation, `getattr` defaults, typed response models, the `dict[str, Any]` and module-global ratchets

Consequence: adding a platform (PUB-027, PUB-030) stays a change across several files.

## Problem

Found by the 2026-09-27 DRY review ([#291](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/291)); paths are relative to `publisher_v2/src/publisher_v2/`:

- Routes repeat the auth prologue and error handling; keep, remove and delete are three copies with a doubly checked feature flag ([#276](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/276))
- The two remaining publishers (Telegram, email; Instagram went with PUB-089) repeat the enabled, timing and failure wrapper ([#278](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/278))
- Dead web surface: OpenAPI metadata with no schema served, duplicate logout and health routes, Auth0 dead branches, the #137 `mode` leftover ([#279](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/279))
- The CLI preview rebuilds sidecar metadata and the email subject by hand and has drifted ([#282](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/282))
- `WebImageService` builds `AIService` three times (a fourth copy is in `app.py`) and the orchestrator in two places, the eager standalone one without the meter arguments (no effect today, as standalone has no meters); credential resolvers are copied ([#285](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/285))

## Desired Outcome

Each of these written once, dead surface gone, every kept route path and status code unchanged.

## Scope

**In scope:**
- Routes (#276): a `require_admin_action` dependency for the admin image routes (voice-profile keeps its own guard order, which decides 401 vs 403; no auth weakening, see `.claude/rules/web-security.md`); a router-level dependency on `library.router` covering auth, `_check_library_available` and a storage accessor; one `run_service(event, ...)` helper, with the thumbnail's `DecompressionBombError` moved into `raise_for_service_error`; one curation route handler and one `WebImageService._curate(filename, action)`, the feature flag checked once. The curation `preview_mode`/`dry_run` parameters stay: PUB-107 AC15 requires them to block storage calls, so that part of #276 is not done and the issue is closed saying so
- Dead web surface (#279): the `responses=`/`deprecated=`/`_UPLOAD_REQUEST_BODY` metadata; `POST /api/admin/logout`, and `GET /health` once no external probe uses it; the Auth0 router's dead branches; the cookie `mode=` write parameter (read-side check kept); the unused middleware knobs `csp_template`, `api_prefix`, `trust_forwarded_headers`
- Publisher template (#278): `Publisher.publish()` does the enabled check, timing and sanitised failure logging around an abstract `_publish(...) -> post_id`; `platform_name` is a class attribute; one `email_subject(config, caption)` computed before connecting
- CLI preview (#282): plain functions `build_sidecar_metadata`, `sidecar_model_version`, `utc_now_iso_z` in `services/sidecar.py` used by writer and preview; the preview uses `email_subject`; preview widths from static config; dead sidecar parameters, wrong docstring and dead preview helpers deleted
- Service construction (#285): one `_resolve_secret(ref_key, model, field)`; one `AIService.from_openai_config(...)`; the orchestrator built only lazily, in one place; redundant lock, imports and `getattr` probes removed; `_publish_lock` becomes a plain dict if every publishing deployment has a publish store, otherwise the PR says why not. PUB-107's lock between publish and curation, keyed by tenant and file stem (its AC13 and AC14), is needed with or without a store and is preserved

None of these needs the cut work: #282 uses plain functions instead of `SidecarDocument`, and #285 needs no factory.

**Out of scope:**
- Everything listed under "Trimmed 2026-12-05"
- Splitting large modules (PUB-128), new platforms, template redesign

## Acceptance Criteria

- AC1: Given every admin and library route, when the existing auth tests run with no status-code edits, then each returns the same 401/403/404/503 as before
- AC2: Given keep, remove and delete, then one route handler and one `_curate` serve them and the feature flag is checked in one place
- AC3: Given the web package, then no `responses=` metadata, no `/api/admin/logout` route and no cookie `mode=` write parameter remain, the other items in the #279 scope bullet are gone, and `GET /health` is removed or its external user is named; the PR is audited by the security-auditor subagent
- AC4: Given each publisher, then it implements only `_publish`, and failure results and logs are unchanged
- AC5: Given one fixture image, when `--preview` and the real writer run, then the sidecar metadata is identical, the preview's email subject equals `EmailPublisher`'s, and preview stays side-effect free
- AC6: Given either mode, then the orchestrator is constructed by one code path, lazily, with whatever usage and storage-ops meters the service has
- AC7: Given AI, email and telegram secrets, then one helper resolves them
- AC8: Given every kept route, when the route table is compared before and after, then paths and methods are identical apart from the removals in AC3
- AC9: Given this item ships, when its implementing PRs merge, then [#276](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/276), [#278](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/278), [#279](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/279), [#282](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/282) and [#285](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/285) are closed with `Closes #N` in the PR body; #278's "PUB-027/030 reference the template" is met by their 2026-12-05 notes

## Implementation Notes

- One PR per sub-issue. After PUB-058.
- PUB-109 (before this item) adds `PublishResult.ambiguous` and email and Telegram outcome classification; the `publish()` template must keep both.
- Test first: a route-table snapshot, then one failing test per duplication.
- Removing routes is an endpoint-contract change; confirm no external caller first.

## Risks

- A shared route dependency can silently change guard order; AC1 is the guard.

## Success Metrics

- About 450 lines removed from `src` (sum of the sub-issue estimates).

## Related

- Sub-issues of [#291](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/291): #276, #278, #279, #282, #285
- [#209](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/209), [#210](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/210) and the `get_service` snapshot defect [#173](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/173) were closed as "tracked" in this roadmap; their work is now cut and not tracked elsewhere
- [PUB-027](PUB-027_bluesky-publisher.md), [PUB-030](PUB-030_mastodon-fediverse-publisher.md) benefit from the publisher template but no longer depend on this item

## Change Log

- 2026-09-27 — Folded in #209 and #210.
- 2026-09-27 — Absorbed #276, #278, #279, #282 and #285 from the DRY review (#291).
- 2026-12-05 — Trimmed per owner decision: app factory, router move and typed captions work cut (#209, #210). Kept #276, #278, #279, #282, #285. Retitled, ACs renumbered, PUB-057 dependency dropped.
- 2026-12-05 — Consistency fix: curation preview/dry-run parameters and the PUB-107 lock are kept.
- 2026-12-05 — Refreshed against 636cb9a: publisher and construction counts corrected (Instagram removed; standalone has no meters, so AC6 now requires one construction path). Other scope re-verified.
