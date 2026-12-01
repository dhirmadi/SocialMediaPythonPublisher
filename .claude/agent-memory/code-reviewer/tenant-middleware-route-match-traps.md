---
name: tenant-middleware-route-match-traps
description: PUB-097 review - verified Starlette/FastAPI route-match behaviour for the tenant middleware's unrouted skip (HEAD, OPTIONS, slash redirect, root_path)
metadata:
  type: project
---

Probed on fastapi 0.141.1 / starlette 1.7.0 (2026-12-01), real app with faked config source.

**Why:** each needed a live probe; reuse unless fastapi/starlette or the app's routes change.
**How to apply:** when reviewing anything that classifies requests via `route.matches(scope)`.

- FastAPI `APIRoute` does NOT auto-add HEAD for GET routes: `HEAD /` is PARTIAL -> 405, no lookup.
- No CORSMiddleware, no Mount/StaticFiles in `web/app.py`; `OPTIONS` on any route is PARTIAL -> 405.
- Trailing-slash requests (`/api/images/list/`) match NONE; router's redirect_slashes 307s them
  with zero lookups. Side effect: an unknown host now gets a 307 there instead of tenant 404.
- `root_path` is stripped by `get_route_path` in both the middleware check and the router, so
  classification stays consistent behind a prefix.
- `%2F` in a `{filename}` param and `//api/...` match NONE -> plain `{"detail":"Not Found"}`.
- Mutants: always-True reds AC1/AC2, always-False reds AC3, `is not Match.NONE` reds `POST /` test
  (CSRF does not 403 a cookieless POST /, so it reaches 405).
- `dependencies.get_request_service` falls back to the standalone lru_cache singleton when
  `request.state.web_service` is missing, so a misclassified routed request in orchestrated mode
  would not 404, it would hit that fallback.
