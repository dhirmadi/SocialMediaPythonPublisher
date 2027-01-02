# PUB-107: Implementation plan (interfaces fixed by the Lead, 2026-12-26)

Code goes in the worktree `/Users/evert/Documents/GitHub/SMPP-107` only (branch `pub-107-no-silent-overwrite`).
Run `unset VIRTUAL_ENV` first; the worktree has its own `.venv`. The spec wins over this plan.

## Interfaces

`services/managed_storage.py` and `services/storage_protocol.py`
- `archive_image(...) -> str` and `move_image_with_sidecars(...) -> str`: the stored filename.
- `delete_file_with_sidecar(folder, filename) -> DeleteOutcome`, a frozen dataclass in `storage_protocol.py` with `found: bool` and `sidecar_removed: bool`. One listing first. Image absent: nothing is deleted, `found=False`. Sidecar deleted before the image, and kept when another image shares the stem.
- `ObjectStorageProtocol.move_between_folders(src_folder, dst_folder, filename) -> None`: the library move. Never renames. Raises `StorageConflictError` before any write when the destination has the name, shares the stem or holds the sidecar. Removes its own copies when it fails before any source delete.
- `ObjectStorageProtocol.names_with_stem(folder, filename) -> list[str]`: the objects directly in `folder` with exactly this stem and an image or `.txt` suffix, from a fresh listing. Raises `StorageError` on a fault.
- `StorageConflictError(StorageError)` in `core/exceptions.py`, with `reason: Literal["exists", "shared_name"]`. Never retried.
- One destination lock per event loop and (endpoint, bucket, folder), module level.

`web/service.py`
- `_publish_lock(tenant, filename)` keeps its signature; the key is `(tenant, stem)`.
- `image_lock(tenant, filename)`: async context manager on that lock; raises `PublishInProgressError` at once when it is held. Used by publish, keep, remove, delete and the library routes.

`web/routers/library.py`
- Busy: 409, "Another operation on this image is in progress". Storage fault: 503 without storage text.
- Upload 409s carry `X-Conflict-Reason`: `exists`, `shared_name` or `busy`.

`services/catalog_hooks.py`
- `moved(filename, *, source, target, stored_as: str | None = None)`; `None` means the name did not change.

`web/templates/index.html`
- `exists`: today's text, no Retry. `shared_name`: the server's text, no Retry. `busy`: the server's text, with Retry. A 409 without the header behaves as `exists`.

## Lead decisions after the red phase

1. A library move is refused (409, `shared_name`) whenever the destination holds `<stem>.txt`, also when the source has no sidecar: the image would otherwise take another image's caption.
2. Upload of a name that exists and also shares a stem: `exists` without `overwrite`, `shared_name` with it.
3. Curation storage errors keep today's 500 with a correlation id.
4. Curation delete of an image that is already gone succeeds, as today. Library delete answers 404.
5. A library move cleans up only while no source delete has been attempted. After that nothing is removed: a delete whose answer was lost may have taken effect.
6. A failed clean-up logs `library_move_cleanup_failed` (WARNING) with the error class only, never the key or S3 text.
