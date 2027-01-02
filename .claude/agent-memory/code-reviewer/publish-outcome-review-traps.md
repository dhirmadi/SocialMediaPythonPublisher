---
name: publish-outcome-review-traps
description: PUB-109 - step-cancel/kill simulator recipe with positive control, Postgres.app for real asyncpg checks, unpinned guards in _run_send and the finally release
metadata:
  type: project
---

- Simulator that worked: in-memory store with `sleep(0)` around each write, cancel (once / repeated / every step) or freeze at loop step k, age `leased_at`, run again (auto + by name), count sends that were not certain failures. About 3,800 cases in 100 s. Always run a positive control (first mark written as `failed`): it must report double sends.
- Postgres.app is installed (`/Applications/Postgres.app/Contents/Versions/latest/bin`): initdb in the scratchpad, own port, truncate between runs or old rows contaminate the counts.
- Mutants no test caught (2026-12-27): `timeout.expired()` and `task.cancelling()` in `_run_send`; `if not already_cancelled` and `stop.begin(cancel)` around the final lease release.
- A local HTTP server must read the whole upload before answering, else the client sees a reset and every Telegram case looks ambiguous.

**How to apply:** rerun these for any change to `_publish_and_record`, `GracefulStop` or the lease release. See [[lease-expiry-review-traps]], [[mutation-check-review-technique]].
