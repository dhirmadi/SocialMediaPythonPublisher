# PUB-089 — Remove the Descoped Instagram Publisher and Upgrade Pillow to 13: Implementation Summary

**Status:** Implementation Complete
**Date:** 2026-11-28

## Pre-check

- Prod `pv2_instagram_session` row count: **0**. Read-only `SELECT count(*)` against the Heroku prod
  database (`fetlife-production-org`), which was still the live database on 2026-11-28.
- Neither `fetlife-production-org` nor `fetlife-staging-org` has an Instagram config var. Checked
  by name only.

## Files Changed

**Deleted**
- `publisher_v2/src/publisher_v2/services/publishers/instagram.py`
- `publisher_v2/src/publisher_v2/services/instagram_session.py`

**Source** (`publisher_v2/src/publisher_v2/`)
- `config/schema.py`: removed `InstagramConfig`, `PlatformsConfig.instagram_enabled` and
  `ApplicationConfig.instagram`.
- `config/loader.py`: the Instagram `PUBLISHERS` branch is gone, so an instagram entry hits the
  existing "Unknown publisher type … skipping" warning.
  - `INSTA_PASSWORD` is no longer read.
  - `_load_publishers_from_env` returns `(telegram, email, platforms)`.
- `config/source.py`: dropped `instagram_enabled=False` and `instagram=None`. Orchestrator
  instagram entries were already ignored, and their `credentials_ref` is never resolved.
- `config/static_loader.py` plus `config/static/{platform_limits,service_limits,ai_prompts}.yaml`:
  - removed the instagram caption style default;
  - removed `PlatformLimitsConfig.instagram`, `InstagramLimits` and `ServiceLimitsConfig.instagram`;
  - removed the matching YAML blocks.
- `core/models.py`: instagram removed from the `for_platforms` enabled map.
- `services/publishers/__init__.py`: no `InstagramPublisher`.
- `utils/captions.py`: removed the 2200 limit and `_limit_instagram_hashtags`. Smart-hashtag
  normalization keeps `max_count=30`, as every remaining platform already had.
- `utils/preview.py`: the Instagram branch is removed. Preview stays side-effect free.
- `web/app.py`: `GET /api/config/publishers` returns `telegram` and `email` only. This is the
  intentional contract change; the route's auth is unchanged.
- `web/templates/index.html`: `instagram` removed from `PLATFORM_LABELS`.
- `db/models.py`: `InstagramSession` removed.
- Docstrings only: `services/publishers/base.py`, `config/orchestrator_models.py`, `services/ai.py`.
- Unchanged by design: `utils/logging.py` and `services/publishers/_sanitize.py` (redaction).

**Migration**
- `publisher_v2/alembic/versions/005_drop_instagram_session.py` (new): `DROP TABLE IF EXISTS
  pv2_instagram_session`. Its downgrade is 003's `create_table`, copied verbatim.

**Dependencies**
- `pyproject.toml`: instagrapi removed, together with its cap comment; the floor is now
  `pillow>=13.0.0`.
- `uv.lock`: locked with uv 0.11.0 and still `revision = 3`.
  - instagrapi 2.18.20, pycryptodomex 3.23.0 and pysocks 1.7.1 are removed.
  - pillow goes from 12.3.0 to 13.0.0.

**Docs and other surfaces**
- `docs_v2`:
  - `02_Specifications/SPECIFICATION.md` and `03_Architecture/ARCHITECTURE.md`: the endpoint row
    now lists the keys `telegram` and `email`.
  - `02_Specifications/USER_FLOW.md:58`: corrected; the UI does not load that endpoint.
  - Platform mentions in `ORCHESTRATOR_RUNTIME_CONFIG_SCHEMA_REFERENCE.md`, `SYSTEM_DESIGN.md`,
    `SECURITY_PRIVACY.md`, `AI_PROMPTS_AND_MODELS.md`, `CONFIGURATION.md` and the roadmap `README.md`.
  - "Superseded by PUB-089" notes in PUB-053 (AC8, the Instagram parts of #201 and #203), PUB-077
    (AC5) and PUB-082 (the "instagram stays" decision, AC9).
  - PUB-027 and PUB-059 lose their stale Instagram mentions (reviewer nit).
- Outside `docs_v2`: `dotenv.v2.example`, `Makefile`, `scripts/vision_token_benchmark.py`
  (`--caption-platform` default is now `telegram`), `README.md`, `CLAUDE.md`, `AGENTS.md`,
  `CONTRIBUTING.md`, `SECURITY.md`, `.github/DEVELOPMENT.md` (commit example),
  `.github/ISSUE_TEMPLATE/{bug_report,feature_request}.md`, and one new `CHANGELOG.md` entry.
- `docs_v2/roadmap/PUB-088_summary.md`: AC6 ticked (the Dependabot #336 comment was posted).
- `.claude/agent-memory/code-reviewer/`: the reviewer's platform-removal note.

**Left alone as history:** `docs_v2/roadmap/archive`, `08_Epics`, `09_Reviews`, `10_Testing`, the
caption-harness fixtures under `tests/fixtures/captions/`, and migration 003.

## Acceptance Criteria

- [x] **AC1:** instagrapi is absent from `pyproject.toml` and `uv.lock`
  (`test_pub089_instagrapi_absent_from_pyproject_and_lock`).
- [x] **AC2:** pillow is locked at ≥ 13.0.0, and `pyproject.toml` requires `pillow>=13.0.0`
  (`test_pub089_pillow_locked_at_or_above_13`).
- [x] **AC3:** the matches for `instagram|instagrapi` under `src` are a subset of the two redaction
  files, and both deleted modules are gone
  (`test_pub089_source_tree_has_no_instagram_outside_redaction`).
- [x] **AC4:** an instagram `PUBLISHERS` entry is skipped with exactly one WARNING. The loader returns
  the 3-tuple, and `platforms` has no `instagram_enabled`
  (`test_pub089_instagram_publisher_entry_skipped_with_warning`).
- [x] **AC5:** an orchestrated instagram publisher entry is ignored, telegram is still configured,
  and no `instagram` attribute remains
  (`test_pub089_orchestrated_instagram_entry_ignored_and_no_instagram_attrs`).
- [x] **AC6:** Alembic runs in a subprocess against SQLite. Tests:
  - (a) `test_pub089_upgrade_head_drops_instagram_session_table`
  - (b) `test_pub089_downgrade_004_recreates_instagram_session_table` (checks the columns and the
    unique `tenant` index)
  - (c) `test_pub089_upgrade_tolerates_already_missing_table`

  (b) and (c) also assert that head is `005`. Without that, (b) would pass without migration 005
  ever running.
- [x] **AC7:** the image-pipeline tests pass unchanged on Pillow 13.0.0, with no PIL warnings.
  - The PIL calls in use resolve warning-free under `-W error`.
  - The decompression-bomb ceiling still works: a 9000×9000 PNG raises `DecompressionBombError`.
- [x] **AC8:** the admin page `GET /` contains no `instagram` (`test_pub089_admin_page_has_no_instagram`).
- [x] **AC9:** `GET /api/config/publishers` returns exactly the keys `{"telegram", "email"}`
  (`test_publishers_config_endpoint`, updated).
- [ ] **AC10:** the PR's `security-scan` artifact reports zero advisories. Pending CI on the PR.
- [ ] **AC11:** to do at merge. The PR body carries no `Closes #N`. Close Dependabot PR #326 by
  hand with a comment, and comment on #201 and #203.

## Changed or Deleted Existing Tests

These are spec changes, as the handoff allows, not tests bent to pass. No non-Instagram assertion
was weakened; the code reviewer verified this.

| Test file | Change | Reason |
|---|---|---|
| `test_publishers_platforms.py` | Deleted 37 Instagram publisher and session-store tests and their fakes | They tested the deleted publisher and session store |
| `config/test_loader_env_helpers.py` | Deleted the `insta-pass` and `insta-username` params and `test_instagram_publisher`; unpackings switched to the 3-tuple | AC4; the return shape changed |
| `test_env_centralization.py` | Dropped the `services/instagram_session.py` entries | File deleted |
| `test_service_limits_static.py` | Removed the `InstagramPublisher` import and the Instagram delay test | The module would not collect |
| `web/test_web_app_additional.py` | Asserts the keys `{telegram, email}`; the stub drops the Instagram fields | AC9 |
| `test_config_loader.py`, `test_docs_commands.py`, `web/conftest.py`, `config/test_loader_integration.py`, `test_app_cli.py`, `conftest.py` | Removed the Instagram config, `INSTA_PASSWORD` handling and the mocks (`conftest.py`: docstring only) | Removed config surface |
| `caption_pipeline_fakes.py`, `test_caption_spec.py`, `test_workflow_multi_caption.py`, `test_caption_context_intelligence.py`, `web/test_web_service_coverage.py` | Instagram removed from config helpers and spec expectations; telegram + email used instead | The instagram spec was removed |
| `test_captions_formatting.py`, `test_captions_platform_limits_static.py`, `test_static_config_loader.py` | Removed the Instagram limit and hashtag-cap tests and assertions | The limit and cap were removed |
| `test_preview_helpers_more.py`, `test_utils_support.py` | Removed the Instagram stub publisher and its preview lines | The preview branch was removed |
| `test_publish_variants.py` | Removed the Instagram 1080 px variant; `len(paths)` goes from 3 to 2 | The variant was removed. The no-shared-path invariant is still asserted |
| `test_caption_eval_script.py` | `build_specs` uses telegram, email and **generic** | Deviation, see Notes |
| `test_pub028_smart_hashtags.py`, `test_ai_prompt_payload.py`, `test_caption_angle_rotation.py` | The hashtag-on or third spec is now the real **generic** registry spec. Workflow rotation tests use telegram + email | Deviation, see Notes |
| `test_owner_voice_corpus_workflow.py`, `test_owner_voice_corpus.py` | Instagram dropped from the platform list; the tag key is now telegram | The test claims a "real platform name" |

**Kept unchanged:**
- `test_logging_sanitization.py`, because the redaction it covers stays.
- Tests that use `"instagram"` only as an opaque platform label: publish-store, caption-history,
  workflow partial-publish, sidecar parser and cache, and hand-built `CaptionSpec` dicts. Those code
  paths treat the platform name as a string, and AC3 only covers `src`.

## Test Results

```text
pytest (random order, seed 905234275, code-reviewer rerun): 2047 passed, 2 skipped, 27 deselected
Coverage: 93.69% overall
Affected modules: loader 95%, source 90%, static_loader 97%, core/models 97%, db/models 95%,
  publishers/__init__ 100%, captions 99%, preview 95%, web/app 94%
```

## Quality Gates

- Format: ✅ (251 files)
- Lint: ✅
- Type check: ✅ (no issues in 61 files)
- Tests: 2047 passed, 0 failed
- Coverage: 93.69% overall; ≥ 90% on every affected module
- `uv lock --check`: ✅ (`revision = 3`)

## Subagent Verdicts

- **`code-reviewer`: PASS WITH NITS.**
  - It reran every gate, checked test integrity across the 30 changed test files, and confirmed
    the scope was complete.
  - Nits: record the generic substitution (done below); fix stale mentions in PUB-027, PUB-059 and
    DEVELOPMENT.md (fixed); set the status (done).
- **`security-auditor`: PASS.**
  - Redaction is unchanged. `INSTA_PASSWORD` is no longer read. `WEB_SESSION_SECRET` still signs the
    admin cookie.
  - An instagram entry is skipped without logging or resolving any credential.
  - `/api/config/publishers` leaks nothing new, and no route lost auth.
  - Migration 005 drops only that table and is safe to re-run.
  - Pillow 13 bomb protection was verified at runtime.
  - Operator warning: remove any leftover `INSTA_PASSWORD`. Checked: neither Heroku app has one.

## Linked Issues

- None closed with `Closes #N`; none is owned by this item.
- #201 and #203: owned by PUB-053 and not closed. A comment on each, at merge, will say their
  Instagram parts no longer apply.
- #273: already closed.
- Dependabot PR #326 (instagrapi 3): to be closed by hand at merge as superseded.

## Notes

- **Generic replaces instagram in some tests.** Instagram was the only platform spec with
  `hashtags: true`, so `generic` is now the only hashtag-on spec. Tests that need one now use the
  real `generic` registry spec: `test_caption_eval_script.py`, `test_pub028_smart_hashtags.py`,
  `test_ai_prompt_payload.py`, and `test_caption_angle_rotation.py` for its AIService-level tests.
  - At the AIService level this builds a telegram + email + generic set that production never
    builds, because generic is emitted only when no platform is enabled. That is acceptable for
    those unit tests and is deliberate.
  - The workflow-level rotation tests now cover two platforms instead of three.
- **Lock tooling:** as in PUB-088, the lock was written with uv 0.11.0 to keep `revision = 3`.
- **e2e not run locally:** Playwright's chromium is not installed on this machine, and nothing under
  `tests/e2e` mentions instagram. CI runs that suite.
- **Post-deploy:**
  - Migration 005 drops the empty table in the release phase.
  - Check one thumbnail by hand under Pillow 13.
