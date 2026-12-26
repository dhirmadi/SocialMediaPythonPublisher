# PUB-056: Remove the Dropbox Backend and Consolidate Storage

| Field | Value |
|-------|-------|
| **ID** | PUB-056 |
| **Category** | Storage |
| **Priority** | P1 |
| **Effort** | M |
| **Status** | Done |
| **Dependencies** | PUB-047, PUB-063 (both Done) |

**Shipped date:** 2026-12-25
**Verified:** Part A: PRs #433 and #435, merge `cd82ccf`, production v90. Part B: PR #436, merge `2cb641e`, staging v339 (deployed; not exercised in a browser there, not yet in production); 3,782 tests passed, 1 skipped, 96% coverage, 40 browser tests passed. #113, #178 and #274 are closed.

## User Story

As a platform maintainer, I want one storage backend behind one protocol, so that the web and workflow layers stop probing, casting and type-ignoring their way around a backend the orchestrator no longer offers.

## Problem

Paths are relative to `publisher_v2/src/publisher_v2/` unless they start at the repo root.

- The orchestrator no longer offers Dropbox (#113), yet Publisher carries a parallel implementation: `services/storage.py`, `DropboxConfig`, `DropboxCredentials`, branches in `config/source.py`, `config/loader.py`, `services/storage_factory.py` and `web/middleware_security.py`, `tools/migrate_storage.py`, and the `dropbox` dependency.
- `config/loader.py` defaults `STORAGE_PROVIDER` to `dropbox` when unset, and treats **every** value other than `managed` as Dropbox, so a typo also selects Dropbox. `scripts/caption_eval.py` (used by the nightly eval and by the required `caption-eval` check) and `scripts/caption_sample.py` set `DROPBOX_*` placeholders and no `STORAGE_PROVIDER`, so both rely on that default today.
- `tools/backfill_thumbnails.py`, which stays, imports `build_managed_storage_from_env` from `tools/migrate_storage.py`. Deleting the migration tool as it is breaks the backfill tool.
- Tests lean on Dropbox as the generic backend: 91 test files mention it, 33 set or name `DROPBOX_*`, 14 name `DropboxConfig`. `tests/caption_pipeline_fakes.py::BaseDummyStorage` defaults to a `DropboxConfig`, and `real_app_env` in `tests/web/conftest.py` fakes the Dropbox client (a managed counterpart, `managed_real_app`, already exists there).
- The admin page keeps a second, Dropbox-only way to list images (`browseImageList` in `web/templates/index.html`) and assumes `dropbox` until `/api/config/features` answers.
- Two protocols exist because `DropboxStorage` implements only the first (`services/storage_protocol.py`). The web layer silences the gap: five `# type: ignore[assignment]` in `web/routers/library.py` and five `isinstance(self.storage, ManagedStorage)` checks in `web/service.py`.
- `ManagedStorage` repeats its thread-hop and error wrapper per method (copies have drifted; `list_objects`, `put_object` and `move_object` catch only `ClientError`, so connection errors escape) and implements copy+delete three times (#274). #274 also names an extra HEAD per thumbnail cold miss: since PUB-092 a request that carries `version` reads the thumbnail store without a HEAD, and one without `version` needs the HEAD to build the store key. `_last_get_etags` is still kept beside the `_DOWNLOAD_ETAG` context variable that replaced its purpose.
- The library router rebuilds storage keys, moves and deletes by hand (#275). `get_temporary_link` has a retry and a thread hop around a presign that makes no network request (#172).

## Desired Outcome

The Dropbox backend, its config and credential types, the migration tool and its tests, the CSP branch and the dependency are gone (owner decision D1, 2026-12-05). Managed storage has one call helper, one protocol, and `web/` names no concrete storage class.

## Delivery parts

| Part | Stage | Content | Closes |
|------|---------------|---------|--------|
| A | 2 | Removal and test fixture rebase | #113, #178 |
| B | 3a, after PUB-063 and before PUB-107 | Single `ManagedStorage` call helper | #274 |
| C | 7 | Library router, path resolution, presign, protocol and typing: moved to PUB-138 | — |

## Scope

### Part A: removal

Two PRs, in this order. PUB-063 is merged before the first one.

**Check of the `STORAGE_PROVIDER` default (2026-12-23, `main` at `81594eb`)**

| Where | Finding | Action |
|-------|---------|--------|
| Orchestrator (source of every tenant's config) | `origin/main` types the provider as `Literal["managed"]`, creates instances with `managed`, and always emits `managed` | None. No tenant can receive a Dropbox config from the current code |
| Heroku | Four apps: publisher and orchestrator, each production and staging. Both publishers run orchestrated, where `STORAGE_PROVIDER` is not read for tenant storage | None |
| Production logs | Last 1,500 lines: `managed_storage` appears; the only Dropbox word is the timing field `dropbox_list_images_ms` | None |
| `scripts/caption_eval.py`, `scripts/caption_sample.py` | Rely on the default. Both load with managed placeholders, and `caption_eval.py --offline` passes with them (tested) | Fix in PR A2 |
| Tests that set only `DROPBOX_*` | Rely on the default | Fix in PR A1 |
| Workflows, `Procfile`, `Makefile` | No use of the default | None |
| Local environment files, and any deployment outside Heroku | Not inspected: they hold secrets | A leftover Dropbox setting gives a clear startup error (#435) |

**PR A1: tests only, no source change**

1. `BaseDummyStorage`, `make_app_config`, `real_app_env` and the other shared fixtures use managed storage. Reuse `FakeS3` and `managed_real_app`; do not add a second S3 fake (`test_suite_hygiene.py` allows one).
2. Assertions stay as they are. The only exception is a value the old fake itself supplied (a Dropbox file id, revision or path); each such change is listed in the PR body.
3. Before the Dropbox-only tests go in PR A2, every behaviour they prove that managed storage also has is covered on managed storage. Compare at least: error translation on every method, sidecar missing versus sidecar unreadable, a move with a missing sidecar, and retry limits. Dropbox SDK behaviour (rate-limit backoff, auth error mapping, folder creation) goes without a replacement. The PR body carries the comparison table.

**PR A2: removal**

1. Move `build_managed_storage_from_env` to `tools/_managed_storage_env.py`, use it from `tools/backfill_thumbnails.py`, and keep its behaviour. Update the pins in `test_env_centralization.py`.
2. Delete `services/storage.py` (with the temporary `object_exists` stub PUB-063 adds), `tools/migrate_storage.py`, `DropboxConfig`, `DropboxCredentials`, `ApplicationConfig.dropbox`, and the Dropbox branches in `config/source.py`, `config/loader.py`, `services/storage_factory.py` and `web/middleware_security.py`.
3. Delete the Dropbox-only tests: `test_archive_with_sidecar.py`, `test_dropbox_exception_mapping.py`, `test_dropbox_keep_remove_move.py`, `test_dropbox_sidecar.py`, `test_dropbox_storage_service.py`, `test_storage_error_paths.py`, `test_storage_thumbnail.py`, `tools/test_migrate_storage.py`, `tools/test_migrate_storage_error_log.py`, and the Dropbox cases inside shared files. `BaseDummyClient` and `DROPBOX_SECTION` in `tests/caption_pipeline_fakes.py` go with them. The README `.env` example (loaded by `test_docs_commands.py`) and the `_dropbox_retry` mention in `test_managed_storage.py` change to managed.
4. Config: an unset or empty `STORAGE_PROVIDER` means `managed`; any other value is a `ConfigurationError` that names it. A missing `R2_*` variable is a `ConfigurationError` that names the variable. `ApplicationConfig` requires `managed`.
5. Give both caption scripts managed placeholders. The endpoint placeholder uses the reserved `.invalid` domain, so a mistaken call cannot reach a real host.
6. Admin page: remove the Dropbox-only listing path and start from `managed`. `GET /api/config/features` keeps the `storage_provider` field, always `managed`, and `GET /api/images/list` stays: both are endpoint contract.
7. Drop the `dropbox` and `types-requests` dependencies (after the deletions nothing imports `requests`) and refresh `uv.lock` without upgrading anything else.
8. Replace Dropbox wording in user-facing text (preview label and closing line, library 404 detail, delete confirmation), docstrings, `Makefile`, `dotenv.v2.example`, `.github/DEVELOPMENT.md`, `CONTRIBUTING.md`, `AGENTS.md`, `CLAUDE.md`, rules, skills, README, ARCHITECTURE and CONFIGURATION. Archived docs, epics, reviews and existing changelog entries stay as they are.

**Kept on purpose**

- Sidecar fields `dropbox_file_id` and `dropbox_rev`, and the `dropbox_content_hashes` key in `posted.json`. Losing the recorded hashes would make old images look unposted, so the key is not renamed.
- The Dropbox token pattern in `utils/logging.py`: it costs nothing and still protects a leftover token.
- The log fields `dropbox_list_ms` and `dropbox_list_images_ms` (renamed in PUB-138).

### Part B: one call helper (#274)

- One helper pair does the thread hop, one uniform exception tuple and the retry: `_call` (one attempt) and `_run` (`_call` with retry). Retry applies per S3 call. `head_object` and `object_exists` (PUB-063) keep their own bodies and contracts and gain no retry
- One `_move_keys` replaces the three copy+delete implementations
- `list_images` and `list_images_with_hashes` share one private listing method; the redundant immediate-child filter goes
- A thumbnail render takes the original's ETag from its own GET (`_DOWNLOAD_ETAG`); `_last_get_etags` is deleted. The PUB-092 store lookup, its HEAD when no `version` is given, and its two object helpers keep working through `_run`
- Settled 2026-12-25 (found while building PR A1, reproduced offline; decisions B1 to B4 below):
  - boto's own resend goes: `total_max_attempts: 1`. botocore turns today's `max_attempts: 1` into two requests per call, so a lasting 503 costs six requests while three are counted
  - every `BotoCoreError` becomes `StorageError`. Today `ReadTimeoutError` and `ConnectionClosedError` escape raw, because neither subclasses the connection errors the code catches
  - read timeouts, dropped connections, short bodies and HTTP 429 are retried like a 503
  - a move copies the image and the sidecar before it deletes anything, then deletes the sidecar, then the image. Only a not-found answer means "no sidecar"; any other sidecar failure raises. Today that failure is swallowed and the caption stays behind
- PUB-107 builds on this helper. PUB-053's #201 executor lands after it

### Part C

Moved to [PUB-138](../PUB-138_one-storage-protocol-and-library-router.md) on 2026-12-26.

**Out of scope:**
- Renaming sidecar fields such as `dropbox_file_id` and `dropbox_rev`: they stay for compatibility, as do existing sidecar files
- Config model consolidation beyond the Dropbox fields (PUB-057)
- Deleting `WorkflowResult.dropbox_url` (PUB-058)

## Acceptance Criteria

### Part A

- AC1: Given the table above, when PR A2 merges, then every row has an action done or a confirmation recorded, including the owner's for local files and other deployments
- AC2: Given `STORAGE_PROVIDER` is `dropbox` or an unknown value such as `r2`, when standalone config loads, then it fails with a `ConfigurationError` that names the value; given an orchestrator config with provider `dropbox`, then it fails the same way and no credential is requested
- AC2a: Given `STORAGE_PROVIDER` is unset or empty and the `R2_*` variables are set, then config loads with managed storage; given one required `R2_*` variable is missing, then the `ConfigurationError` names that variable and shows no value
- AC3: Given PR A1, when it is reviewed, then it changes no file under `publisher_v2/src`, the full suite passes, and every changed assertion is listed in the PR body with the reason allowed above
- AC3a: Given the comparison table in PR A1, then each behaviour that managed storage shares names a passing managed-storage test
- AC4: Given the removal has merged, when the repo is searched, then `uv.lock` and `pyproject.toml` do not name `dropbox`, no module imports the SDK, `services/storage.py` and `tools/migrate_storage.py` are gone, and no other package version in `uv.lock` changed
- AC4a: Given the migration tool is gone, when `python -m publisher_v2.tools.backfill_thumbnails --help` runs, then it exits 0, and its existing tests pass
- AC5: Given only the environment each caption script fills in itself plus `OPENAI_API_KEY`, when `scripts/caption_eval.py` or `scripts/caption_sample.py` loads config, then it loads with managed storage and makes no storage call
- AC6: Given a sidecar or posted-state file written before the removal, when it is read, then `dropbox_file_id`, `dropbox_rev` and the recorded content hashes are still understood, and an image whose hash is recorded there is not selected again
- AC7: Given active docs, rules and user-facing text, when they are read, then none presents Dropbox as a supported backend
- AC7a: Given the admin page in a browser, when the grid opens, when an image is opened and closed again, and when `/api/config/features` fails, then images are listed through `/api/library/objects` and the page never calls `/api/images/list` to fill the grid
- AC8: Given part A ships, when PR A2 merges, then #113 is closed with `Closes #113` and the evidence in the PR body, and #178 is closed once D1 is commented on #113 and #178

### Part B

- AC9: Given the S3 client raises `EndpointConnectionError`, `ReadTimeoutError` or `ConnectionClosedError`, when any of these runs, then the caller receives `StorageError` with that error as its cause: `list_images`, `list_images_with_hashes`, `download_image`, `get_file_metadata`, `write_sidecar_text`, `download_sidecar_if_exists`, `archive_image`, `move_image_with_sidecars`, `delete_file_with_sidecar`, `list_objects`, `put_object`, `delete_object`, `move_object`, `object_exists`, `sidecar_exists`. Exempt: `head_object` and its wrappers `exists` and `has_stored_thumbnail`
- AC9a: Given one of those errors, an HTTP 429 or a 503 on the first two attempts and success on the third, when a method from the AC9 list other than `object_exists` and `sidecar_exists` runs, then the failing request is sent three times, each counted once, and the method succeeds. `head_object`, `exists`, `has_stored_thumbnail`, `object_exists` and `sidecar_exists` send one request
- AC9b: Given a real boto3 client and a server that always answers 503, when `download_image` runs, then the server receives exactly three requests and three operations are counted
- AC9c: Given a move of an image with a sidecar, then both copies precede both deletes and the sidecar is deleted before the image
- AC9d: Given the sidecar copy fails with anything other than not-found, when `archive_image` or `move_image_with_sidecars` runs, then it raises `StorageError`, nothing is deleted, and repeating the call once storage answers completes the move
- AC9e: Given one step of a move fails once with a transient error, then only that step is sent again
- AC10: Given `publisher_v2/src`, when it is searched, then `copy_object` is called in exactly one place, and `archive_image`, `move_image_with_sidecars` and `move_object` all go through it
- AC11: Given a thumbnail cold miss, then the original is fetched by one GET; with `version` no HEAD is billed, without it exactly one (for the PUB-092 store key); `_last_get_etags` does not exist
- AC12: Given part B ships, when its implementing PR merges, then [#274](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/274) is closed with `Closes #274` in the PR body

AC13 to AC19 (part C) moved to PUB-138.

## Decisions for part A (proposed 2026-12-23, the owner confirms with this spec)

| # | Question | Decision |
|---|----------|----------|
| 1 | `STORAGE_PROVIDER` unset | Means `managed`. It is the only backend, and a missing `R2_*` variable already gives a clear error |
| 2 | `dropbox_content_hashes` in `posted.json` | Keep the name. A rename risks reposting and gains nothing |
| 3 | Dropbox token pattern in `utils/logging.py` | Keep |

## Decisions for part B (confirmed by the owner, 2026-12-25)

| # | Question | Decision | Effect |
|---|----------|----------|--------|
| B1 | Order of a move | Copy both, then delete the sidecar, then the image | A move that fails while copying leaves the source complete and can be repeated. Remaining gaps until PUB-107: the image copy stays at the destination, so a later library move there answers 409; if only the last delete fails, the source keeps the image without its caption; a failed archive after a publish is only logged, as today |
| B2 | boto's hidden resend | Off | A lasting fault costs three requests instead of six. The existence checks lose their one hidden resend. For upload and library move, one storage blip can answer 503. For library delete, which uses `head_object`, a blip on the image check answers 404 and deletes nothing; a blip on the caption check leaves the caption file behind (`sidecar_deleted: false`). Accepted until PUB-107, the next item, replaces the library delete |
| B3 | Read timeouts | Retried, three attempts in all | Per S3 call, a silent R2 is given up on after about 183 s (3 x 60 s plus waits) instead of 120 s. A thumbnail that is stored nowhere can spend that three times (about 549 s instead of 360 s), the last one while holding a render slot. A move stops at its first failed step. Heroku ends a web request at 30 s in all cases, but the work goes on behind it |
| B4 | HTTP 429 | Retried | Same backoff as a 503 |

## Implementation Notes

- The fixture rebase is the largest diff and changes no behaviour; do it first and alone.
- Write the part A handoff (exact test names) after PUB-063 merges, because PUB-063 changes the same storage files.
- PR A2 touches config loading and the content security policy, so it needs the security-auditor review.
- `scripts/caption_sample.py` also runs older commits. A baseline from before managed storage existed can no longer load after this change; the documented baseline `5c086e6` knows `STORAGE_PROVIDER=managed`.
- The orchestrator path reads `storage.provider`; keep the check and accept only `managed`.

## Risks

- Anything still relying on the `STORAGE_PROVIDER` default breaks at startup; part A step 1 is the guard.
- On staging, after PR A2: log in, open the grid, open an image, upload one, analyze it, and delete it, before promoting.
- The nightly caption eval uses the changed placeholders. Watch the first nightly run after the merge.
- If a live tenant still uses Dropbox, removal must wait for its migration, and the migration tool will no longer exist afterwards.

## Success Metrics

- `type: ignore` count in `src` drops from 12 to 6 or fewer.
- The Dropbox-only tests go with no loss of behaviour coverage on managed storage.

## Related

- Tracker [#177](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/177); sub-issues [#205](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/205), [#178](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/178); [#113](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/113)
- [PUB-015: Cloud Storage Adapter (Dropbox)](PUB-015_cloud-storage-dropbox.md), [PUB-023: Storage Protocol Extraction](PUB-023_storage-protocol-extraction.md), [PUB-024: Managed Storage Adapter](PUB-024_managed-storage-adapter.md), [PUB-031: Managed Storage Migration & Admin Library](PUB-031_managed-storage-migration-admin-library.md)
- 2026-09-27 DRY review [#291](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/291): [#274](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/274) and [#275](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/275) absorbed
- PUB-063, PUB-107, PUB-053 (#201)

## Change Log

- 2026-09-27 — Issue-closing contract: added an AC naming every GitHub issue this item closes (implementing PR carries `Closes #N`), so no issue is left stale.
- 2026-09-27 — Absorbed #274 (ManagedStorage wrappers, copy+delete, thumbnail HEAD) and #275 (library router re-implementing storage; storage-path resolution in two config loaders) from the DRY review (#291).
- 2026-12-05 — Owner decision D1: remove the Dropbox backend and the migration tool. Rewritten to removal only, split into parts A, B and C, dependency on PUB-053 dropped, ACs renumbered. PUB-107 builds on part B's helper.
- 2026-12-05 — Refreshed against 636cb9a: re-verified the counts (78 test files, 12 ignores, 5 in the library router, the `STORAGE_PROVIDER` default users). PUB-092 changed the thumbnail HEAD premise: Problem, Part B and AC11 updated; the legacy listing is reachable by direct clients.
- 2026-12-05 — PUB-063 now lands before part A; part A removes its temporary Dropbox stub.
- 2026-12-23 — Part A re-checked against `81594eb` and rewritten: evidence table for the `STORAGE_PROVIDER` default, split into PR A1 (tests) and A2 (removal), counts refreshed. Added what the earlier text missed: `backfill_thumbnails.py` depends on the migration tool, unknown provider values select Dropbox, the admin page has a Dropbox-only listing path. Open questions 1, 2 and 5 turned into proposed decisions.
- 2026-12-25 — Part A shipped. Part B hardened against `cd82ccf`: AC9 widened, AC9a to AC9e added, AC10 made searchable, decisions B1 to B4 proposed. An independent review ran on a working prototype; its ten findings are applied (B1 to B3 effects corrected, AC9 and AC9a list the methods by name). The boto resend was measured against a local server (botocore 1.44.18): two requests per call today, one with `total_max_attempts: 1`.
- 2026-12-26 — Part B shipped in PR #436. Parts A and B archived; part C (#172, #205, #275) moved to PUB-138.
