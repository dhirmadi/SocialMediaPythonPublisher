# PUB-060: Test and Docs Hygiene

| Field | Value |
|-------|-------|
| **ID** | PUB-060 |
| **Category** | Foundation |
| **Priority** | P2 |
| **Effort** | M |
| **Status** | Proposal |
| **Dependencies** | PUB-057, PUB-058, PUB-124 (Done) |
| **Absorbs** | PUB-070 (Starlette TestClient cookie migration — test-suite change, same domain) |

## User Story

As a platform maintainer, I want every test to check something and allow-list tests to stop ratifying debt, and the documentation to describe the code that exists, so that a green suite means the product works and a new contributor is not told to use INI files.

## Trimmed 2026-12-05 (owner decision)

These are not needed, so they are cut:

- Test-tree reorganisation: folding `web_integration/` into `web/` and grouping top-level tests into packages
- Rewriting the prompt-wording tests so they survive rewording
- The precedence table in `CONFIGURATION.md` (cut with PUB-057)

The Problem text below still describes both for the record. [#211](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/211) was closed as "tracked here"; those two parts are no longer tracked.

The dependency on PUB-059 is dropped: its only reason was that the app factory would remove `conftest.py` resets, and the factory is cut. PUB-057 and PUB-058 remain for contradictions 4, 6, 10 and 13.

## Problem

Review [#177](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/177), architecture A8 and D. Suite at `636cb9a`: 1,743 test functions, 195 `test_*.py` files, about 48.7k lines (2.5× source), 127 files flat in the top-level test dir, `web_integration/` a six-module tier overlapping `web/`. (The counts of wording tests below date from the review and were not recounted.) About 44 tests pin repository state (`test_env_centralization.py` pins exact env-read sets and AST node counts, ratifying 25 ad-hoc reads; `test_coverage_gate_config.py` nine tests on pyproject, Makefile and CI text; `test_docs_commands.py` thirteen tests parsing AGENTS.md and CLAUDE.md; also `test_test_isolation.py`, `test_docs_feature_flags.py`); some are legitimate guards (`test_layering.py`), the concern is allow-lists that ratify debt. 59 tests (regex heuristic; the true count is likely higher) assert on prompt wording and break on any rewording of `ai_prompts.yaml`: `test_caption_context_intelligence.py` 15, `test_ai_prompt_payload.py` 10, `test_pub028_smart_hashtags.py` 8, `test_caption_history_db.py` 6. Four tests have no assertion (listed under Scope). `web/test_web_service_coverage.py` exists to cover line numbers (its header still lists "Line 51 … Lines 80-86"). `test_e2e_performance_telemetry.py` skips unless a workspace `.env` exists (`:62-68`) and never runs in CI. `conftest.py` rebinds `dotenv.load_dotenv` across all loaded modules at import (`:65-85`) and again per test, and clears `AUTH0_AUTHORIZED_EMAILS` (`:201`), which no code reads (code reads `ADMIN_LOGIN_EMAILS` / `AUTH0_ADMIN_EMAIL_ALLOWLIST`). Three commits this weekend restored tests clobbered by concurrent branches. Fourteen documentation contradictions: AGENTS.md still says INI and "HTTP auth + admin cookie"; ARCHITECTURE.md is version 2.6 from December 2025 with INI and DI claims; CONFIGURATION.md documents an INI load order in the same file that says INI is gone; SECURITY.md, README, two rules files and the CLAUDE.md package layout are stale. #145 closed without touching most of them. Two docstring linters run with the same convention: the pydocstyle 6.3.0 hook cannot parse PEP 695 generics (`class RuntimeConfigCache[K, V]`, `class CredentialCache[K, V]`), prints "Cannot parse file" and reports those modules clean, while ruff `D` (enabled in #167) checks them (#176). Four code comments and labels found during #167 are also stale (#175).

## Desired Outcome

No allow-list test can grow; a check fails any test with no assertion and no expected exception; suite time not materially worse. Every listed documentation line corrected, with a test that keeps the false statements out.

## Scope

**In scope (tests, one PR each):**
- Allow-list tests converted to ratchets (pinned sets may only shrink)
- `test_web_service_coverage.py` replaced by behaviour tests for the same paths, or deleted once PUB-058 covers them
- A check, run with the suite, that fails any test with no assertion and no expected exception. Counted as checks: an `assert` statement, an `assert*` or `_assert*` call (including mock `assert_*`), `pytest.raises`, `pytest.warns`, `pytest.fail` and Playwright `expect(...)`. No per-test allow-list
- Every test it flags is given an assertion or deleted. At `636cb9a` an AST scan finds four: `test_storage_error_paths.py::test_ensure_folder_exists_ignores_conflict_error`, `test_storage_ops_meter.py::test_flush_never_raises` and `::test_cancel_task_none_is_a_noop`, `config/test_loader_env_helpers.py::test_allows_path_without_traversal` (some may go with PUB-056 first). The check must accept an aliased `pytest.raises` and ignore fixtures named `test_*`
- `conftest.py`: the `AUTH0_AUTHORIZED_EMAILS` clear removed; the import-time dotenv rebind removed, keeping the per-test one
- Repeated test helpers moved into shared modules (from PUB-126, 2026-12-27); no assertion changes
- pydocstyle pre-commit hook dropped (#176), after re-confirming ruff parity with a deliberately broken docstring for each of D100, D101, D102, D103, D107, D205 and D415. The hook's exclude comment in `.pre-commit-config.yaml` goes with it, and the hook lists in `CLAUDE.md` and `AGENTS.md` drop pydocstyle

**Owned elsewhere (do not implement twice):** [PUB-126](archive/PUB-126_test-suite-strictness.md) (Done) did the telemetry test and the `TestClient` cookie migration with its `require_admin` mutation check (absorbed from PUB-070). PUB-124 creates `test_docs_consistency.py` and corrects what is wrong today.

**In scope (docs, one PR each):**
- Extend PUB-124's `tests/test_docs_consistency.py`, where it does not already, to ban `web_admin_pw`, `Dropbox is source of truth` and `HTTP auth + ` and to assert CLAUDE.md's layout lists every top-level package. Whatever of the list below PUB-124 has not corrected is corrected here
- AGENTS.md; ARCHITECTURE.md (version, date, stage pipeline, layering rule); CONFIGURATION.md (INI paragraphs out); README.md; SECURITY.md (CI gates); `.claude/rules/architecture.md`, `.claude/rules/testing.md`; CLAUDE.md layout. The listed lines are the fourteen contradictions in #212, re-checked at `636cb9a` where a current line is given:
  1. `AGENTS.md:46` "Use `.env` + INI config" and `:151` "Secrets come from `.env` and INI config files"
  2. `AGENTS.md:47` "admin requires HTTP auth + server-enforced admin cookie" (a cookie alone satisfies `require_auth`; Auth0 is the only admin login, #137)
  3. `.claude/rules/architecture.md:15` "Storage: Dropbox is source of truth" (managed storage is the orchestrator path)
  4. `.claude/rules/architecture.md` "all orchestration lives here" while `web/service.py` is a second orchestrator (follows PUB-058, whose AC10 rewrites this file)
  5. `ARCHITECTURE.md:3-4` "Version: 2.6 / Last Updated: December 21, 2025"; `:36`, `:216` "Dynamic Layer: `.env` + INI"
  6. `ARCHITECTURE.md:11-19` Application → Domain → Infrastructure with DI, while `core/workflow.py` imports concrete services (follows PUB-058)
  7. `CONFIGURATION.md` INI lines contradicting its own removal note (`:76-78`): `:122-123` "(from INI)", `:351` "Dynamic | `.env` + INI", `:357` load-order step "INI file parsed and validated", `:381` "Use INI for deployment-specific folders", `:384` "Put secrets in INI", `:393` "maintaining backward compatibility", and the INI fallback/migration text at `:458-480`
  8. `README.md` still presents Dropbox as the image source (`:18`, `:32`, `:45`; also PUB-056 part A). Its second half, the pre-#137 image-route auth text, is gone. Its project tree also shows `services/ai/` and `services/storage/` directories that do not exist
  9. `SECURITY.md:80`, `:94` ignore `*.ini` and `chmod 600 configfiles/*.ini`
  10. `config/schema.py:374` `WebConfig` docstring "future INI-based overrides" on fields nothing reads (follows PUB-057, which deletes the fields)
  11. `.claude/rules/testing.md:28` lists Dropbox as the canonical dependency to mock
  12. `tests/conftest.py` dead env clear (the tests bullet above; the INI fixture is already gone)
  13. `.claude/rules/web-security.md:14` names `WEB_ADMIN_COOKIE_TTL_SECONDS` (true) while `WebConfig.admin_cookie_ttl_seconds` claims to be the setting (dead; resolved by PUB-057 deleting the field)
  14. `CLAUDE.md` package layout omits `db/` and `tools/`
- Stale code comments and labels (#175), one small PR: `utils/preview.py:259` prints "Config File:" although INI is gone and `--config` is ignored (relabel as the config source or drop the line); ~~dead `normalize_name` at `scripts/migrate_features.py:43` deleted (not the used one in `refine_features.py`)~~ (obsolete: both scripts were deleted by PUB-084 wave 4); `config/source.py:253` `OrchestratorConfigSource` docstring "Full implementation is added in Stories 02-05" corrected; `web/models.py:127` `action: str  # "keep" or "remove"` corrected to the three values the code produces (`"delete"` included, with an empty `destination_folder`) or removed in favour of the class docstring

**Out of scope:**
- New tests for new behaviour (each PUB item carries its own)

## Acceptance Criteria

- AC1: Given an allow-list test, when a new entry is added to the pinned set, then the test fails; when an entry is removed, then it passes
- AC2: Given a test with no assertion and no expected exception, when the suite runs, then the run fails naming it (shown by a fixture test and a mutation check in the PR)
- AC3: Given the suite on `main`, then the check in AC2 passes with no per-test exemption
- AC4: Given the suite wall time recorded when this item starts (same machine, `-p no:randomly`, median of three runs), when measured the same way at the end, then it is no more than 10% slower
- AC5: Given the suite, when run three times with random seeds, then it passes each time
- AC6: Given each test PR, when its pass count is compared with `main`, then it is the same apart from the additions and deliberate deletions listed in the PR body
- AC7: Given `.pre-commit-config.yaml`, then exactly one docstring linter (ruff `D`) runs, covering every file including the PEP 695 modules, and the hook lists in `CLAUDE.md` and `AGENTS.md` match the config
- AC8: Given a deliberately broken docstring in `config/runtime_cache.py`, when the pre-commit hooks run, then the run fails
- AC9: Given the fourteen contradictions listed above, when this item ships, then every line is corrected or deleted (by this item or PUB-124) and `test_docs_consistency.py` passes, including the CLAUDE.md layout assertion
- AC10: Given ARCHITECTURE.md, then the version and date are current and the layering section matches `test_layering.py`
- AC11: Given `--preview` output, then it does not claim to read a config file; no docstring in `config/source.py` describes shipped work as forthcoming; the `CurationResponse.action` comment matches the three values or is gone
- AC12: This item closes no open GitHub issue (#175, #176, #211 and #212 are already closed as tracked here)

## Implementation Notes

- Docs that describe something PUB-057 or PUB-058 changes follow that item's merge.
- The no-assertion check can be a small plugin in `conftest.py` that walks each test function body with `ast` at collection.
- Verification: `uv run ruff format --check . && uv run ruff check .`; `for s in 1 2 3; do WEB_SESSION_SECRET=x uv run pytest -q -p no:cacheprovider -p randomly --randomly-seed=$RANDOM || exit 1; done`; `WEB_SESSION_SECRET=x uv run pytest -q -p no:cacheprovider -k "docs"`.

## Risks

- A static check cannot see an assertion inside a helper whose name does not start with `assert`; rename the helper rather than exempting the test.
- The docs test must allow an explicit "removed in #97" sentence; use an allow-list of exact sentences.

## Success Metrics

- No test passes without checking something.
- Repo-state allow-lists only shrink.

## Related

- Tracker [#177](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/177); sub-issues [#211](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/211), [#212](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/212); carries the work of [#176](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/176) and [#175](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/175). #211, #212, #176 and #175 were folded into this spec on 2026-09-27 and are tracked here
- PUB-051 (Done) started the wording-test rewrite; PUB-057 deletes the dead `WebConfig` fields behind contradictions 10 and 13; PUB-058 rewrites the layering and orchestration docs behind contradictions 4 and 6
- [PUB-070](archive/PUB-070_starlette-testclient-cookie-migration.md) — absorbed into this item (2026-09-27 roadmap review); parent tracker [#243](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/243)
- Prior fixes #135 (order-independent suite), #141 (coverage gate), #145 (docs drift), #167 (docstrings)

## Change Log

- 2026-09-27 — Absorbed PUB-070 (Starlette TestClient cookie migration) — same domain (test-suite hygiene), same priority (P2). Added its scope as a bullet, its ACs as AC14/AC15. PUB-070 moved to archive/ as Absorbed.
- 2026-09-27 — Folded in #211, #212, #176 and #175 so they can close as "tracked in PUB-060". Added from #211: the repo-state and wording-test file lists, the four test packages, the structural-assertion kinds, the six no-assert test locations, "keep the per-test dotenv rebind", the ordering after PUB-059, and the pass-count gate (AC9). Added from #212: the fourteen contradictions, re-checked at `main` `949b2d1` (moved lines updated: `CONFIGURATION.md` INI lines, `ARCHITECTURE.md:216`, `schema.py:376`, `web-security.md:14`), the grep test landing with the first doc PR, and AC12 (every listed line corrected). Added from #176: the ruff parity check, the exclude-comment and hook-list updates (including `AGENTS.md:28`, which #176 did not name), AC10 and AC11. Added #175's four stale comments and labels as a docs-in-code bullet with AC13. Recorded that PUB-051 (Done) has started the wording-test rewrite.
- 2026-09-28 — Marked obsolete, superseded by PUB-084: the `test_scripts_heroku_hetzner_clone.py` no-assert test and the `migrate_features.py` `normalize_name` deletion (scope bullet and AC13 clause) — wave 4 deleted the clone script, its test and the docs-migration scripts; the `minimal_ini_content` fixture removal — wave 2 already removed it.
- 2026-12-05 — Trimmed per owner decision: test-tree reorganisation and the wording-test rewrite cut. No-assert tests are now enforced by a check. PUB-059 dependency replaced by PUB-057, PUB-058, PUB-124. Fixed 136 s wall-time bar replaced by a relative one. ACs renumbered (old to new): 1 to 1; 3 to 2-3; 5 to 4; 8 to 5; 9 to 6; 10 to 7; 11 to 8; 12 to 9; 7 to 10; 13 to 11; 12 is new. Old AC2 is cut; old AC4, AC14 and AC15 belong to PUB-126; old AC6 to PUB-124.
- 2026-12-05 — Refreshed against 636cb9a: recounted the suite, updated line references, and marked the INI fixture and the README auth text as already fixed. ACs unchanged.
- 2026-12-27 — Took over the repeated test helpers from PUB-126 (owner decision).

## Scope overlap (added 2026-12-05)

PUB-124 takes the first pass at the documentation contradictions and creates the consistency test; PUB-126 takes the telemetry and cookie-warning work. Do not implement them twice.
