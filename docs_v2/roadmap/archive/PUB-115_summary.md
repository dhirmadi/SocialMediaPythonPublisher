# PUB-115 — Web Request Hardening: Implementation Summary

**Status:** Done — shipped in PR #416, deployed 2026-12-22
**Date:** 2026-12-21

## Files Changed
- `web/routing.py` (new) — `GuardedRoute(APIRoute)`, `check_before_body(guard)` marker, guards `auth_then_admin` / `admin_then_auth`; guard awaited before FastAPI reads the body.
- `web/middleware_body_limit.py` (new) — pure ASGI `BodyLimitMiddleware`: 1 MiB; upload path = upload limit + multipart overhead; declared Content-Length and streaming count → JSON 413; replaces downstream response once cap passed.
- `web/app.py` — `app.router.route_class = GuardedRoute`; publish/voice-profile marked; middleware registered inside SecurityHeaders, outside CSRF/Session/tenant.
- `web/routers/library.py` — router `route_class=GuardedRoute`; move marked; folder `max_length=64`.
- `web/models.py` — PublishRequest / voice-profile length limits (AC7).
- `web/middleware_security.py` — Permissions-Policy; `/api/` no-store (setdefault).
- `config/source.py` — `_check_orchestrator_base_url` (https, or http on localhost/127.0.0.1/::1 only).
- `web/routers/auth.py` — callback error allow-list; log `error` = mapped code, `desc` ≤ 200.
- `web/templates/index.html` — object-literal map of 9 codes → fixed text; generic fallback.
- `.claude/rules/web-security.md` — one neutral bullet.
- `.secrets.baseline` — existing `web/app.py` entry line 329 → 333 (shift only, version 1.4.0).
- `tests/web/test_request_limits.py` (new) — 59 cases.

## Acceptance Criteria
- [x] AC1 — `test_invalid_json_from_anonymous_gets_auth_status`, `test_cookie_request_without_csrf_token_still_403`
- [x] AC2 — `test_declared_oversize_body_returns_413`, `test_chunked_oversize_body_returns_413_without_running_handler`, `test_upload_not_capped_by_json_limit`, `test_oversize_body_refused_before_tenant_lookup`
- [x] AC3 — `test_permissions_policy_on_every_response`, `test_api_responses_are_no_store`, `test_thumbnail_keeps_own_cache_headers`
- [x] AC4 — `test_plain_http_orchestrator_url_refused`, `test_local_http_orchestrator_url_allowed`
- [x] AC5 — `test_unknown_callback_error_maps_to_callback_failed`, `test_allowed_callback_error_passes_through`, `test_page_never_displays_raw_auth_error`
- [x] AC6 — `test_route_auth_matrix.py` byte-identical, green
- [x] AC7 — `test_overlong_caption_refused_before_publish`, `test_overlong_voice_profile_entry_refused`, `test_overlong_folder_name_refused`
- [x] AC8 — no issue closed (#202 stays open)
- Extra guard: `test_marked_endpoints_use_guarded_route`

## Quality Gates
- Format ✅ Lint ✅ mypy ✅ pre-commit (all hooks) ✅
- Tests: 2945 passed, 2 skipped (seed 2341017582; earlier seeds 964029498, 1227309244 and -p no:randomly)
- Coverage: 95% overall; routing 100%, models 100%, middleware_security 99%, middleware_body_limit 98%, source.py 90%, auth router 85%

## Subagent Verdicts
- `code-reviewer`: PASS WITH NITS — OpenAPI diff only adds length constraints; middleware order confirmed; 5 surviving mutants → regression guards added and verified to kill them.
- `security-auditor`: APPROVE WITH NOTES — loopback probes across content types, lying/duplicate/negative Content-Length, chunked, HEAD/OPTIONS/trailing slash, URL-parsing tricks for AC4, callback encoding/case tricks; no bypass; 413 carries security headers.

## Notes / deviations
- Intended order change: a declared-oversize body (including upload) gets 413 before auth, rate limit and CSRF; upload 413 text becomes "Request body too large. Maximum: N bytes". Handler's own declared-length check in `library.py` is now unreachable (kept as defence in depth).
- AC4: the source is built lazily, so a bad URL fails every request instead of the boot (spec wording amended).
- Auth runs twice on the three marked routes (guard + handler); both are side-effect free.
