# PUB-107: Managed Storage Never Silently Overwrites or Half-Moves an Image

| Field | Value |
|-------|-------|
| **ID** | PUB-107 |
| **Category** | Storage |
| **Priority** | P0 |
| **Effort** | M |
| **Status** | Done |
| **Dependencies** | PUB-056 and PUB-063 (both Done) |

**Shipped date:** 2026-12-27
**Verified:** PR #438, merge `07604df`, staging v341, production v91. 4,036 tests passed, 1 skipped, 96% coverage, 41 browser tests passed. On staging with real R2: keep, remove, library move, both deletes and the upload refusals. Not exercised live: archiving after a publish, and the locks between simultaneous requests.

## User Story

As a publisher operator, I want archive, keep, remove and move to preserve every image and caption file, so that a reused file name or a storage hiccup never destroys work.

## Problem

Checked against `2cb641e` (2026-12-26). PUB-056 part B already fixed the swallowed sidecar error, the copy and delete order, and unwrapped transport errors for keep, remove and archive. Still open:

- `archive_image` and `move_image_with_sidecars` never check the destination. A second `image.jpg` that is archived or kept overwrites the first image and its caption.
- Library move still swallows every sidecar error, and moves the image completely before the caption.
- Library delete deletes the image first, swallows a failed caption delete, and reads a storage fault on the image as 404.
- Curation delete deletes the image first and ignores a refused caption delete.
- `a.jpg` and `a.png` share `a.txt`, so moving or deleting one takes the other's caption.
- Keep, remove, delete and the library routes do not take the publish lock, so an image can move while it is being published.
- The image catalog (PUB-131, newer than this spec) follows a move by file name. If a move stores `image.jpg` as `image-2.jpg`, `CatalogHooks.moved` would delete the catalog row of the older `keep/image.jpg` and record the new image under that name.
- The upload page shows "already exists" and offers no retry for every 409. This item adds two other reasons for a 409.

## Desired Outcome

No storage operation destroys an existing object without an explicit overwrite request, and a failed operation can be safely repeated.

## Scope

**In scope:**
- Non-destructive destination naming for `archive_image` and `move_image_with_sidecars`
- Copy-both-then-delete ordering, safe to repeat
- Sidecar errors other than not-found surface
- Transport errors wrapped in `StorageError` (done in PUB-056 part B; pinned here)
- Shared-stem protection on upload, library move, curation, archive and delete
- Per-stem lock for publish, keep, remove, delete and library move
- Library move follows AC4, AC5 and AC7 (both copies before any delete; only not-found is ignored). Library delete removes the sidecar before the image and surfaces errors other than not-found
- Library routes map `StorageError` to 503 (today a 500)

**Out of scope:**
- The `head_object` fail-open guards (PUB-063)
- Collapsing the copy/delete implementations (done in PUB-056 part B)
- Cross-process locking (CLI or a second worker)
- The Lightroom sync, which writes to the bucket with `rclone`: it takes no lock and can still overwrite an image while it is being moved
- Analyze writes sidecars without the lock: during a move it can leave an orphan sidecar, or write a caption between the copy and the source delete, which is then lost
- Repairing images already overwritten

## Definitions

- **Image:** a `.jpg`, `.jpeg` or `.png` object, suffix compared case-insensitively.
- **Stem:** the filename without its extension.
- **Free name:** a name `N` in a destination folder such that no image in that folder is named `N` or shares `N`'s stem, and no `<stem of N>.txt` exists there.
- **Chosen name:** the original name if free; otherwise `<stem>-<k><ext>` for the smallest `k >= 2` that is free. Image and sidecar use the same chosen stem.
- **Resume:** the destination holds an image under the original or a suffixed name whose ETag equals the source image's ETag, AND either the source has no sidecar, or that name has no sidecar and no other image in the destination shares its stem (owner, 2026-12-27), or both sidecar ETags are equal. That name is reused (the original first, then the smallest `k`). Otherwise a free name is chosen. Free name, chosen name and resume apply to `archive_image` and `move_image_with_sidecars` only, and never when the destination folder is the source folder (AC20).

## Acceptance Criteria

- AC1: Given `keep/image.jpg` and `keep/image.txt` exist, when a different `image.jpg` with a sidecar is kept, then the old pair is byte-identical and the new pair is stored as `keep/image-2.jpg` and `keep/image-2.txt`.
- AC2: Given the same precondition in the remove and archive folders, when remove and archive run, then AC1 holds.
- AC3: Given `keep/image.png` (or only `keep/image.txt`) exists, when `image.jpg` is kept, then it is stored under `image-2`.
- AC4: Given the sidecar copy raises a `ClientError` other than not-found, when an image is moved, then the call raises `StorageError` and both source files still exist.
- AC5: Given the sidecar copy raises not-found, when an image is moved, then the image moves and the call succeeds.
- AC6: Given a move failed after the image copy succeeded, when the same call is repeated, then the destination holds exactly one image and one sidecar for it and the source holds neither.
- AC7: Given a move, then no source object is deleted before every copy has succeeded, and a source sidecar that no other image shares is deleted before the source image.
- AC8: Given the final source delete raises `ReadTimeoutError` after taking effect, when the operation retries that delete, then the call succeeds.
- AC9: Given the S3 client raises `ReadTimeoutError` or `ConnectionClosedError`, when any of `list_images`, `list_images_with_hashes`, `download_image`, `get_temporary_link`, `get_file_metadata`, `write_sidecar_text`, `download_sidecar_if_exists`, `archive_image`, `move_image_with_sidecars`, `delete_file_with_sidecar`, `list_objects`, `put_object`, `delete_object` or `move_object` runs, then the caller receives `StorageError`. `head_object` keeps its contract.
- AC10: Given `a.jpg` exists in a folder, when `a.png` is uploaded to it (with or without `overwrite=true`, and even if `a.png` is already there) or moved into it through the library, then the response is 409 and nothing is written.
- AC11: Given `a.jpg` and `a.png` already share `a.txt`, when one is kept, removed, archived or library-moved, then the sidecar is copied with it and the source sidecar remains.
- AC12: Given the same pair, when one is deleted (curation delete or library delete), then `a.txt` remains, and the library delete answers `sidecar_deleted: false`.
- AC13: Given a publish of an image is in progress in this process, when keep, remove, delete, library delete or library move targets it or an image sharing its stem, then the response is 409 and no storage write is made.
- AC14: Given a keep, remove, delete, library delete or library move is in progress, when publish targets that image, then the response is 409 and nothing is sent.
- AC15: Given `preview_mode` or `dry_run`, when `WorkflowOrchestrator.keep_image`, `remove_image` or `delete_image` runs, then no storage call is made; given preview or dry publish, when `execute` runs, then `archive_image` is not called.
- AC16: This item closes no GitHub issue (#275 stays with PUB-138).
- AC17: Given the destination already holds the same image bytes with a different sidecar, when the image is moved, then it is stored under a free name and both captions survive.
- AC18: Given the destination holds `<stem>.txt` and the source has a sidecar, when a library move targets it, then the response is 409 and nothing is written.
- AC19: Given a library move or delete hits a storage error other than not-found on the sidecar, then the response is 503; for a move both source files remain, for a delete (library or curation) the image remains. Any other `StorageError` in a library route also answers 503, and no response carries storage error text.
- AC20: Given the destination folder resolves to the source folder, when `archive_image` or `move_image_with_sidecars` runs, then it raises `StorageError` and no copy or delete is made.
- AC21: Given two concurrent moves into one destination folder that would choose the same name (`image.jpg` resolving to `image-2`, and `image-2.jpg`), when both finish, then both images and both captions survive.
- AC22: Given a library move hits a storage error before any source delete, when it fails, then the destination objects that this request created are removed (best-effort, a failed removal is logged and the answer stays 503), objects that existed before are untouched, and repeating the request succeeds once storage answers.
- AC23: Given a keep, remove, delete, library delete, library move, publish or another upload holds the stem lock, when an upload targets that name or stem, then the response is 409 and nothing is written; upload holds the lock from its existence and stem checks to its last write.

- AC24: Given a keep or archive stores the image under another name, when the catalog follows the move, then the moved image's row carries the stored name and the row of the image that already had the original name is unchanged.
- AC25: Given an upload answers 409, then the response header `X-Conflict-Reason` is `exists`, `shared_name` or `busy`, and the upload page shows the matching text; only `busy` offers Retry.

## Owner decisions (2026-12-05)

- A failed library move removes only what it created (AC22). The library move does not apply **Resume**, so the PUB-048 AC11 refusal stands.
- Upload takes the stem lock (AC23).

## Risks

- Delete removes the sidecar first: if the image delete then fails, the image stays without its caption. Accepted, because the operator asked for the delete and can repeat it.
- A move deletes the source sidecar first: if the image delete then fails, the source stays publishable without its caption until the move is repeated. Both files are already at the destination; a workflow archive only logs the failure.

## Interactions

- PUB-109: both change publish paths. This lock is keyed on the stem, so `a.jpg` and `a.png` can no longer publish at the same time; PUB-109 AC9 needs images with different stems. An image left `unknown` may still be curated.
- PUB-054: the database requirement does not replace this in-process lock; curation does not read the publish store.
- PUB-059 (later): its single `_curate` keeps the lock and the `preview_mode`/`dry_run` parameters.

## Implementation Notes

- Determine names from two listings with prefix `<folder>/<stem>`, one for the source and one for the destination (count each page in the ops meter); take ETags from those listings and filter to exact stem and `<stem>-<k>` names. The stem lock covers only the source name, so choosing or checking a destination name and copying to it also holds a lock per destination folder (a separate lock from the publish lock), for curation, archive and library moves (AC21).
- Build on `_run`, `_copy_key`, `_delete_key` and `_move_keys` in `services/managed_storage.py` (PUB-056 part B). `copy_object` stays called in one place.
- `delete_file_with_sidecar` serves curation delete and library delete, so sidecar-first ordering and error surfacing apply to both.
- Retry each S3 call, not the whole move: retrying the whole method after a delete has taken effect fails on a missing source. Keep no whole-method retry on moves or delete. `_is_transient_s3_error` already covers timeouts and dropped connections.
- ETags of multipart uploads can change on copy. Resume then does not match and a suffixed duplicate is made. That is safe; do not compare sizes as a fallback.
- Invalidate thumbnails for the source key and the chosen destination key.
- `archive_image` and `move_image_with_sidecars` return the stored filename; the workflow passes it to `CatalogHooks.moved` (AC24). The remove action deletes the row, so it needs no name.
- Move `_publish_lock` use into a helper both `web/service.py` and `web/routers/library.py` can call; the lock is keyed on `(tenant, stem)`, for publish too, and fails fast. `PublishInProgressError` already maps to 409 in `raise_for_service_error`, whose detail `Publish already in progress` stays (pinned by a test; wording is PUB-110's). Library routes do not use that function and must map it explicitly, with "Another operation on this image is in progress". Upload takes the same lock (AC23). A library route takes the lock before its existence and stem checks and holds it to the last write.
- The library router cannot reuse `move_image_with_sidecars` (its target is relative to the source folder). It needs one storage method on `ObjectStorageProtocol` that takes full source and destination folders, built on the same single copy+delete helper. Library delete can call `delete_file_with_sidecar`, which must then report whether a sidecar was removed.
- Sidecar presence in the library routes must not come from `head_object` (a fault reads as absent); use the listing or PUB-063's `object_exists`.
- Document the new 409 and 503 answers in `docs_v2/03_Architecture/ARCHITECTURE.md`.
- The workflow's own archive runs inside the publish lock already; storage methods must not take the lock.
- A library delete costs three operations: one listing and two deletes. PUB-138 AC4 relies on that.

## Related

- Source: full code review of 2026-12-05 at commit `636cb9a`. Paths are relative to `publisher_v2/src/publisher_v2/` unless they start at the repo root; line numbers are from that commit.
- PUB-063, PUB-056, PUB-138 (#275), PUB-131, PUB-120, PUB-048

## Change Log

- 2026-12-05 — Spec hardened for Claude Code handoff.
- 2026-12-05 — Owner decision D1: Dropbox scope and its AC removed (former AC11-AC20 are now AC10-AC19). Now lands after PUB-056 parts A and B and builds on the #274 helper.
- 2026-12-05 — Re-hardened against `636cb9a`: AC7, AC9, AC10, AC12, AC14, AC15 and AC19 tightened; AC20 (same-folder move) and AC21 (concurrent destination choice) added; line references refreshed; open decisions O1 and O2, risks and interactions recorded.
- 2026-12-05 — Owner decisions recorded: AC22 (failed library move removes its own copies) and AC23 (upload takes the stem lock). The Lightroom sync is outside the lock.
- 2026-12-26 — Re-checked against `2cb641e` after PUB-056 shipped. Problem list refreshed; AC4, AC5, AC7, AC8 and AC9 are now mostly regression tests. AC24 (catalog follows the stored name) and AC25 (upload conflict reasons) added, confirmed by the owner: both faults would be caused by this item.
