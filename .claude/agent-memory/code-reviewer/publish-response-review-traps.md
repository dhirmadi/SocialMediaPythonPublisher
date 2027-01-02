---
name: publish-response-review-traps
description: PUB-110 - delivery panel ignores FEATURE_PUBLISH, switched-off platforms count in any_success, surviving UI mutants, Postgres check for resolve_unknown
metadata:
  type: project
---

- With `FEATURE_PUBLISH=false` the page is in curate mode, not `/random`: `open_admin_page` hangs there, so set the cookie and wait for `/api/images/<name>` instead. New admin controls must be checked in this mode; a 403 drops the page out of admin mode.
- `posted_platforms` returns every platform with a row, also ones switched off since: check flags computed over `publish_results`.
- Mutants no test caught (2026-12-27): `setDelivery(null)` on logout and in `showImagePlaceholder`, disabling the delivery buttons, the empty-results guard in `apiPublish`, and the fallback AI timeout type in the service.
- `resolve_unknown` was checked on Postgres.app with a non-UTC server zone: conditions, NULLs and an 8-way race all held.

**How to apply:** rerun for changes to the delivery panel or the publish answer. See [[publish-outcome-review-traps]], [[mutation-check-review-technique]].
