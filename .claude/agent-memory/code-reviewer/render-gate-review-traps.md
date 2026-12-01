---
name: render-gate-review-traps
description: PUB-091 #345 thumbnail render semaphore — loop-rebind test cannot fail without contention, retries/timeouts held inside the gate, Starlette 1.7 does not cancel on disconnect
metadata:
  type: project
---

Lessons from reviewing PUB-091 (process-wide `_render_gate` semaphore in `services/managed_storage.py`).

- **asyncio.Semaphore/Lock/Event bind to a loop lazily** (3.12): only when `acquire` has to WAIT.
  A "survives an event loop change" test that runs sequential calls with cap=1 never waits, so it
  passes with the loop check deleted. Kill recipe: per loop, `gather` 2 calls with cap=1 (forces a
  wait and binding); the mutant then raises "bound to a different event loop".
- **Gating download+render puts network time inside the slot**: `download_image` is
  `@_managed_retry` (3 attempts, 1s+2s backoff) with boto connect 30s / read 60s. One stalled R2 GET
  now blocks every tenant's thumbnails (head-of-line), not just its own. Ask for a thumbnail-specific
  timeout or no-retry path.
- **Starlette 1.7 BaseHTTPMiddleware does NOT cancel the endpoint on client disconnect** before
  response start (receive_or_disconnect only returns disconnect when polled). So abandoned grid
  requests run to completion; cancel-releases-slot-while-thread-runs is shutdown-only.
- `del image_bytes` right before leaving the gate with no awaits after is effectively a no-op.
- `draft("RGB", target)` + explicit `resize(target)`: dims are unchanged by construction
  (scale = floor(min(w/tw, h/th)) rounded to power of 2); draft with mode "RGB" never changes mode.

See also [[thumbnail-cache-review-traps]], [[mutation-check-review-technique]].
