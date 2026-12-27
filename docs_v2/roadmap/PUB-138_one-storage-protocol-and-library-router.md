# PUB-138: One Storage Protocol and a Library Router That Uses It

| Field | Value |
|-------|-------|
| **ID** | PUB-138 |
| **Category** | Storage |
| **Priority** | P1 |
| **Effort** | M |
| **Status** | Proposal |
| **Dependencies** | PUB-056 (Done), PUB-107 (Done) |

Split from [PUB-056](archive/PUB-056_dropbox-removal-or-typing.md), where this was part C. The scope is unchanged. Paths are relative to `publisher_v2/src/publisher_v2/`.

## Problem

- Two storage protocols exist in `services/storage_protocol.py` for a backend that is gone. The web layer silences the gap with `# type: ignore[assignment]` in `web/routers/library.py` and `isinstance(..., ManagedStorage)` checks in `web/service.py`.
- The library router builds storage keys, moves and deletes by hand and keeps a cursor listing the UI never reaches (#275). Two config loaders resolve the same storage paths separately.
- `get_temporary_link` has a retry and a thread hop around a presign that makes no network request (#172).

## Desired Outcome

Managed storage has one protocol, the library router calls it for every key, move and delete, and `web/` names no concrete storage class.

## Scope

**In scope:**

- Library router (#275): delete the legacy cursor listing, which the UI never reaches (only a client that sends `cursor` with default sort and offset does; keep accepting and ignoring `cursor`, it is endpoint contract); one prefix resolver shared by router and storage; one `resolve_storage_paths(root, archive, keep, remove)` shared by `config/loader.py` and `config/source.py`; public `object_key(folder, name)` and `sidecar_name(filename)`; the router calls storage-owned object+sidecar delete and move. PUB-063 and PUB-107 behaviour is preserved
- `get_temporary_link` (#172): drop the retry and the thread hop, keep the `StorageError` translation
- Collapse to one storage protocol; remove `StorageNotSupportedError` if unused; remove the five ignores and the `isinstance` checks outside `services/`
- Rename `dropbox_list_ms` to `storage_list_ms`

**Out of scope:**
- Renaming the sidecar fields `dropbox_file_id` and `dropbox_rev`
- Config model consolidation (PUB-057)
- Deleting `WorkflowResult.dropbox_url` (PUB-058)

## Acceptance Criteria

- AC1: Given `web/routers/library.py`, when it is searched, then it contains zero `type: ignore`
- AC2: Given the layering test runs, then `web/` names no concrete storage class and no `isinstance(..., ManagedStorage)` exists outside `services/`
- AC3: Given the protocols module, then one storage protocol remains, and the workflow timing field is `storage_list_ms`
- AC4: Given `web/routers/library.py`, then it builds no object key or sidecar name by hand; a library delete bills at most three storage ops (PUB-107 adds the shared-stem listing); `GET /api/library` with `cursor` still answers 200
- AC5: Given the same storage paths, when standalone and orchestrated config resolve them, then both use one function with one set of defaults
- AC6: Given `get_temporary_link`, then it has no retry and no thread hop (or a comment names the network call that justifies them) and still raises `StorageError` on failure
- AC7: Given this item ships, when its implementing PRs merge, then #205, [#172](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/172) and [#275](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/275) are closed with `Closes #N` in the PR body

## Open questions

1. Whether the old `dropbox_list_ms` log key is emitted alongside `storage_list_ms` for one release.
2. Whether `get_temporary_link` stays on the single protocol or moves behind a capability.
3. Whether standalone config accepts an already-rooted prefix, as orchestrated config does (#275).
4. Whether the layering rule covers `tools/`: `tools/backfill_thumbnails.py` uses `ManagedStorage` directly.

## Related

- [#172](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/172), [#205](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/205), [#275](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/275)

## Change Log

- 2026-12-26 — Created from PUB-056 part C when parts A and B were archived. Needs hardening after PUB-107 ships.
