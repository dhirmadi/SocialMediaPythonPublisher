# PUB-063: Distinguish "absent" from "could not tell" in head_object

| Field | Value |
|-------|-------|
| **ID** | PUB-063 |
| **Category** | Foundation |
| **Priority** | P1 |
| **Effort** | S |
| **Status** | Done |
| **Dependencies** | PUB-048 (lands before PUB-056) |

**Verified:** PR #428, merge `2f90626`; 3,566 tests passed, 96% coverage, 31 browser tests passed. Staging v332: new upload 200, same name again 409. Production v88 (2026-12-24).

> Numbering note: PUB-062 is claimed by an in-flight spec branch (`spec/pub-062-drain-request-timeout`), so this item takes 063.

## User Story

As an operator, I want a write guard that cannot tell whether an object exists to refuse the write rather than assume the object is absent, so that a transient storage fault cannot silently destroy an image I already have.

## Problem

Paths are relative to `publisher_v2/src/publisher_v2/`; line numbers are from commit `636cb9a`; re-checked on 2026-12-23 against `81594eb`, where both guards are unchanged (`web/routers/library.py:481` and `:561`).

`ManagedStorage.head_object` (`services/managed_storage.py:642-675`) documents that it "never raises: any ClientError yields None". A 403, a throttle and a 503 are therefore indistinguishable from a genuine 404 at every call site. The non-404 branch logs a `head_object_failed` warning (#142) and returns `None` anyway.

That collapse was a reasonable default when the only consumer was the migration tool's resume gate (PUB-056 removes the tool later), where reading "missing" costs a re-copy. PUB-048 then added two **write guards** built on the same call, and for those the collapse is backwards:

1. `web/routers/library.py:472` — AC9's upload guard. `head_object(key) is not None` decides whether an existing image is overwritten. On a transient non-404, an existing image reads as absent and `overwrite=false` overwrites it.
2. `web/routers/library.py:551` — AC11's move guard. Same shape: a destination collision reads as "destination free", and `move_object` copies over it then deletes the source, destroying the destination object.

Only `ClientError` is flattened: a `BotoCoreError` (timeout, no connection) escapes `head_object`, so those faults already refuse the write, as a 500.

Both guards exist specifically to prevent silent data loss, and both fail **open** in exactly that direction under fault. Found by `security-auditor` during PUB-048 (first at the upload site, then confirmed inherited by the move site) and accepted there as out of scope rather than solved.

Not every caller is affected. `WebImageService.ensure_known_object` (`web/service.py:686-701`) and `_delete_from_storage` map a `None` for the image to a 404, so they fail **closed** — a fault makes them refuse, which is safe. `_delete_from_storage` also heads the sidecar (`web/routers/library.py:499`), where a fault reads as "no sidecar" and leaves an orphan `.txt`; nothing is destroyed; a later item handles it. Among the web callers, only the two write guards can destroy data.

## Desired Outcome

A caller that needs to know whether an object exists can tell the difference between "the store says no" and "the store would not answer", and the two PUB-048 write guards refuse the write in the second case rather than proceeding.

## Scope

**In scope:**
- A way for a caller to get the non-404 fault surfaced rather than flattened — e.g. `object_exists(key) -> bool` that re-raises `StorageError` on a non-404 code, leaving `head_object`'s current signature and swallowing behavior untouched for existing callers
- Upload (AC9) and move (AC11) guards switched onto it, answering 503 when existence cannot be determined
- The accepted-risk entries in PUB-048 updated to point here once closed

**Out of scope:**
- Changing `head_object`'s own contract or its other callers
- `exists()` (`services/managed_storage.py:677-679`): it has the same collapse, but its callers are `has_stored_thumbnail`, where a fault at worst re-renders a derived thumbnail, and the migration tool, which PUB-056 removes
- The check-then-act race in both guards (concurrent requests), which is a separate accepted risk
- The orphaned-sidecar overwrite residual from PUB-048 AC11
- The migration tool: until PUB-056 removes it, a faulted HEAD still reads as absent there and it can overwrite newer R2 images or sidecars with the Dropbox copy. Accepted; do not re-run it against a bucket the tenant is already writing to

## Acceptance Criteria

- AC1: Given the S3 client raises `ClientError` with any code other than `404`, `NoSuchKey` or `NotFound` (test `403`, `SlowDown`, `503`, `InternalError` and an empty `Error` dict) for `head_object`, when `ManagedStorage.object_exists(key)` is called, then it raises `StorageError`.
- AC2: Given the client raises `ClientError` with code `404`, `NoSuchKey` or `NotFound`, when `object_exists(key)` is called, then it returns `False` without retrying; given the call succeeds, then it returns `True`.
- AC3: Given the client raises a `BotoCoreError` subclass (`ReadTimeoutError`, `EndpointConnectionError`), when `object_exists(key)` is called, then it raises `StorageError`.
- AC4: Given `head_object` is called directly and the client raises a non-404 `ClientError`, then it still returns `None` and still logs `head_object_failed`.
- AC5: Given `a.jpg` exists and `head_object` answers 403, when `a.jpg` is uploaded without `overwrite=true`, then the response is 503 with detail `Could not confirm whether the file exists. Please retry.`, `library_existence_check_failed` is logged, and `put_object` is never called.
- AC6: Given `a.jpg` exists in the source folder and the destination `head_object` answers 403, when it is moved, then the response is 503 with the same detail and log event, and neither `copy_object` nor `delete_object` is called.
- AC7: Given the store answers normally, then upload still answers 409 for an existing name and 200 otherwise, `overwrite=true` still replaces without a `head_object` or `object_exists` call, and move still answers 409 for an existing destination and 200 otherwise.
- AC8: Given one `object_exists` call that succeeds, returns 404, or raises (`SlowDown` or 503 `ClientError`, `EndpointConnectionError`), then the client's `head_object` is called exactly once and the storage operation counter rises by exactly 1.
- AC9: This item closes no GitHub issue (#168 is already closed).

## Implementation Notes

- The method name is `object_exists(key: str) -> bool`. Add it to `ObjectStorageProtocol` next to `head_object`, and to `DropboxStorage` as a stub raising `StorageNotSupportedError` like its other object methods (temporary; PUB-056 deletes the class). Classify "absent" with the existing `_is_missing_key_error` and wrap both `ClientError` and `BotoCoreError`. Do not change `exists()` or `head_object`.
- Document the 503 on upload and move in `docs_v2/03_Architecture/ARCHITECTURE.md` (Admin Library API).
- The 503 is raised in `web/routers/library.py` (the library routes do not map `StorageError` today; it would be a 500). Detail text: `Could not confirm whether the file exists. Please retry.` Never echo the S3 error code.
- Log `library_existence_check_failed` with `operation` (`upload` or `move`), `error_type` (class name of `exc.__cause__`) and, when the cause is a `ClientError`, `code` (the S3 error code, passed through `safe_error_code`, or `unknown`). No key, filename or message text. The code goes to the log only, never into the response. AC5's test asserts `code == "403"`.
- Catch `StorageError` around the `object_exists` call only; errors from `put_object` and `move_object` keep their current handling.
- `ManagedStorage.sidecar_exists` (PUB-131) already has these semantics for one sidecar. It delegates to `object_exists` with its own key, so the rule exists once. Its callers see one difference: a timeout arrives as `StorageError` instead of a raw botocore error. Its only caller, `tools/catalog.py`, treats both the same.
- Catch `BotoCoreError`, not the tuple the other methods use: `ReadTimeoutError` is not a botocore `ConnectionError`, so that tuple lets it escape.
- The `StorageError` text carries no key and no S3 message, only the class name of the cause.
- No retry decorator on `object_exists`: the operator retries, and one counted call keeps metering exact. botocore may resend a failed request once by itself; that second request is not counted, as for every storage method.
- A 403 for a missing key happens when credentials lack list permission. Before deploy, check that an upload of a new name succeeds on staging with the production credential shape.

## Risks

- A store that answers 403 for a *missing* key under some IAM configurations would turn a legitimate first upload into a 503. 403 always raises. If staging shows 403 for missing keys, fix the credential's list permission before deploy.
- Converting a silent success into a 503 is a user-visible availability change on a path that currently always succeeds. It is the correct trade (an image is worth more than an upload attempt), but it should be called out in the PR body.

## Success Metrics

- Both PUB-048 write guards refuse rather than overwrite when existence cannot be determined, proven by a test that injects a 403 at the client seam.
- `head_object`'s own behavior and every existing caller are unchanged.

## Related

- [PUB-048: Auth and Library Uniformity](PUB-048_auth-and-library-uniformity.md) — added the two write guards; its Risks section records this fail-open as accepted pending this item
- #142 — made presence the migration tool's resume gate, which is why `head_object` swallows
- [#168](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/168): **not closed by this item** — this spec fixes only the web write guards and leaves `head_object`'s contract unchanged; #168 is owned by PUB-053 (the `head_object` item of #202)

## Change Log

- 2026-09-22 — Raised from a `security-auditor` finding on PUB-048 (#223), flagged there at the AC9 upload guard and confirmed inherited by the AC11 move guard. Filed as a proposal rather than fixed in-place, because the fix changes a storage-layer contract used by callers outside the web layer.
- 2026-09-27 — Recorded that #168 is not closed by this item; PUB-053 owns it.
- 2026-12-05 — Spec hardened for Claude Code handoff.
- 2026-12-05 — Assumes PUB-056 has removed Dropbox and the migration tool. Dropped the Dropbox AC; the former AC10 is now AC9.
- 2026-12-05 — Re-hardened against `636cb9a`: line references refreshed; AC2, AC5, AC6 and AC7 tightened; the contract expected from PUB-056 moved into the handoff.
- 2026-12-05 — Owner decision: this item lands before PUB-056, because the data-loss risk exists today. Adds a temporary `DropboxStorage` stub.
- 2026-12-05 — Second independent review: AC1 and AC8 tightened against a still fail-open or retrying implementation; log fields and catch scope pinned; migration tool residual accepted.
- 2026-12-23 — Re-checked against `81594eb` before implementation: problem unchanged; `safe_error_code` for the logged code (PUB-113); `sidecar_exists` (PUB-131) delegates to the new method; `BotoCoreError` named explicitly.
- 2026-12-24 — Shipped in PR #428; Status Done, archived. The upload guard was confirmed on staging. The move guard is covered by automated tests only: the admin page has no move action.
