---
name: r2-thumbnail-store-review-traps
description: PUB-092 R2 thumbnail store — version-miss leaves old memory entry (byte double-count), HEAD-vs-GET label order guards immutability, backfill counts swallowed write failures as built
metadata:
  type: project
---

Lessons from reviewing PUB-092 (store at `<image_folder>/_thumbs/<size>/<etag>.jpg`, `version=` arg, `get_thumbnail_with_etag`).

- **A version miss leaves the old memory entry in place**, so `_store_thumb` must evict-before-insert
  or `_thumb_cache_bytes` double-counts and the cache silently shrinks. The fix shipped with NO test:
  deleting the evict line left all 63 thumbnail tests green.
- **Memory-entry label order matters for `immutable`:** `_regenerate_thumbnail` labels with
  `recorded or etag` (GET first). Flipping to HEAD-first also survives every test, yet a HEAD/GET race
  would label Y's bytes as X and a later `version=X` memory hit gets a one-year immutable header.
- Per-task ContextVar for the downloaded ETag IS covered, but only indirectly (backfill renders two
  sizes of one photo concurrently).
- Backfill: `_write_stored_thumbnail` never raises, so a failed store PUT counts as `built` with exit 0.
- Endpoint 304/long-lived tests run on a mock service; "no HEAD/GET on 304" is proven only as
  "get_thumbnail not called". The real trust check only touches the cached listing.
- Copying the uncommitted worktree with rsync (exclude .venv/.git, symlink .venv) is the mutation
  recipe when most work is uncommitted (detached worktree would miss it).

See also [[thumbnail-cache-review-traps]], [[render-gate-review-traps]], [[mutation-check-review-technique]].
