# Implementation Handoff: PUB-089 — Remove the Descoped Instagram Publisher and Upgrade Pillow to 13

**Hardened:** 2026-11-28
**Status:** Ready for implementation (after PUB-088 merges)

## For Claude Code

### Test-first targets

| AC | Test file | Test name (exact function) |
|----|-----------|----------------------------|
| AC1 | `publisher_v2/tests/test_pub089_instagram_removal.py` (new) | `test_pub089_instagrapi_absent_from_pyproject_and_lock` |
| AC2 | `publisher_v2/tests/test_pub089_instagram_removal.py` | `test_pub089_pillow_locked_at_or_above_13` |
| AC3 | `publisher_v2/tests/test_pub089_instagram_removal.py` | `test_pub089_source_tree_has_no_instagram_outside_redaction` |
| AC4 | `publisher_v2/tests/config/test_loader_env_helpers.py` | `test_pub089_instagram_publisher_entry_skipped_with_warning` |
| AC5 | `publisher_v2/tests/config/test_orchestrator_runtime_config.py` | `test_pub089_orchestrated_instagram_entry_ignored_and_no_instagram_attrs` |
| AC6 (a) | `publisher_v2/tests/test_alembic_migrations.py` (new) | `test_pub089_upgrade_head_drops_instagram_session_table` |
| AC6 (b) | `publisher_v2/tests/test_alembic_migrations.py` | `test_pub089_downgrade_004_recreates_instagram_session_table` |
| AC6 (c) | `publisher_v2/tests/test_alembic_migrations.py` | `test_pub089_upgrade_tolerates_already_missing_table` |
| AC7 | existing image-pipeline tests | No new test. The suite passes on Pillow ≥ 13; any changed expectation is recorded with a reason |
| AC8 | `publisher_v2/tests/web/test_web_hardening.py` | `test_pub089_admin_page_has_no_instagram` |
| AC9 | `publisher_v2/tests/web/test_web_app_additional.py` | `test_publishers_config_endpoint`, **updated**: it now asserts the body keys equal `{"telegram", "email"}` |
| AC10 | — | No pytest test. The PR's `security-scan` job must be green |
| AC11 | — | Process AC: no `Closes #N`. Close Dependabot PR #326 by hand with a comment linking PUB-089; comment on #201 and #203 that their Instagram part no longer applies |

**Red phase:** AC1–AC6, AC8 and AC9 fail before the change. AC4 fails today with
`ConfigurationError: INSTA_PASSWORD required…`. AC5 fails because `platforms.instagram_enabled` and
`config.instagram` exist. AC9 fails because the response carries `instagram`.

**Updating existing tests is a spec change here, not test bending.** There is no Instagram-only
test module; every affected test sits in a mixed file. Known required updates:

| Test | Change | Reason |
|---|---|---|
| `config/test_loader_env_helpers.py`: `insta-pass` and `insta-username` params (~l.369-371), `test_instagram_publisher` (~l.408) | delete | They assert the Instagram branch AC4 removes |
| `config/test_loader_env_helpers.py`: the 12 `_load_publishers_from_env` call sites | unpack 3-tuple `(telegram, email, platforms)` | Return shape changes (Scope) |
| `test_env_centralization.py:67` (`EXPECTED_ENV_READS`) and `:100` (`EXPECTED_ENV_NODES`) | drop the `services/instagram_session.py` entries | File is deleted; leaving them raises `FileNotFoundError` |
| `test_service_limits_static.py:5` | remove the `InstagramPublisher` import and its Instagram-limit tests | The module would not collect |
| `web/test_web_app_additional.py::test_publishers_config_endpoint` | assert keys `{"telegram", "email"}` | AC9 |
| `test_caption_eval_script.py` (~l.625) | drop `"instagram"` from the `build_specs` platform list | Platform removed; fixtures stay (Scope) |
| any test passing `instagram_enabled=` / `instagram=` | remove the argument | `extra="ignore"` would let it pass silently |

**Keep unchanged:** `test_logging_sanitization.py` (~l.169, ~l.200). Those tests cover the redaction
that stays.

List every deleted or changed test in the summary with its reason. Do not change any non-Instagram
assertion. If another test breaks for a reason not covered here, stop and diagnose before editing.

### Test notes

- **AC3:**
  - Walk every file under `publisher_v2/src/publisher_v2`, skipping `__pycache__` directories.
  - Collect relative paths whose text matches `re.compile(r"instagram|instagrapi", re.I)`.
  - Assert that set **is a subset of** `{"utils/logging.py", "services/publishers/_sanitize.py"}`.
  - Separately, assert the two deleted module paths do not exist.
- **AC4:**
  - Call `_load_publishers_from_env([{"type": "instagram", "username": "x"}, <telegram entry>], None)`
    with `TELEGRAM_BOT_TOKEN` set and `INSTA_PASSWORD` unset (`monkeypatch`).
  - Unpack `(telegram, email, platforms)`, and assert that telegram is set and
    `not hasattr(platforms, "instagram_enabled")`.
  - Assert with `caplog` (WARNING) that exactly one record contains `instagram`. The existing
    message is `Unknown publisher type 'instagram' in PUBLISHERS - skipping`.
- **AC5:** this file builds payloads as JSON served through `httpx.MockTransport` and `_make_source`
  (e.g. ~l.193-207), not `OrchestratorPublisher` objects. Add
  `{"id": "ig", "type": "instagram", "enabled": true}` to the payload's `publishers` list next to an
  enabled telegram entry, call `src.get_config(host)`, and assert on `rc.config`: telegram set, and
  no `instagram` attribute on the config or on `config.platforms`.
- **AC6:**
  - Run alembic **only in a subprocess**:
    `subprocess.run([sys.executable, "-m", "alembic", "-c", str(REPO_ROOT / "publisher_v2/alembic.ini"), "upgrade", "head"], cwd=REPO_ROOT, env=env, check=True)`.
  - `env` is a copy of `os.environ` with:
    - `DATABASE_URL=sqlite+aiosqlite:///{tmp_path}/db.sqlite` set;
    - `PGSSLMODE` and `PGSSLROOTCERT` removed;
    - `PYTHONPATH` including `publisher_v2/src`.
  - Running in-process is forbidden. `script_location` is relative to the cwd, and `env.py`'s
    `fileConfig()` disables existing loggers, which breaks later `caplog` tests.
  - Inspect tables with the stdlib `sqlite3`. The version table is `pv2_alembic_version`. For (b),
    find the unique index on `tenant` via `PRAGMA index_list` / `index_info`.
  - For (c): upgrade to `004`, run `DROP TABLE pv2_instagram_session` through `sqlite3`, then
    upgrade to `head`.
- **AC8:** use the real-app fixture pattern already in `web/test_web_hardening.py` to fetch `GET /`.
  Assert `"instagram" not in body.lower()`.

### Mock boundaries

| External service | Mock strategy | Existing fixture |
|-----------------|---------------|------------------|
| Telegram (AC4/AC5 config only) | None needed: config building does not call the Telegram API | — |
| Orchestrator HTTP (AC5) | Existing runtime-config fixtures/stubs in `test_orchestrator_runtime_config.py` | existing |
| Database (AC6) | Real SQLite file in `tmp_path`, no mock | — |
| Instagram | Deleted; nothing left to mock | — |

### Files likely touched

| Area | Files to modify | Files to create / delete |
|-----|-----------------|-----------------|
| Dependencies | `pyproject.toml` (drop `instagrapi`, `pillow>=13.0.0`), `uv.lock` | — |
| Publishers | `services/publishers/__init__.py`, `services/publishers/base.py` (docstring) | **delete** `services/publishers/instagram.py`, `services/instagram_session.py` |
| Config | `config/schema.py` (`InstagramConfig`, `PlatformsConfig.instagram_enabled`, `ApplicationConfig.instagram`), `config/loader.py`, `config/source.py`, `config/orchestrator_models.py` (docstring), `config/static_loader.py` | — |
| Static YAML | `config/static/platform_limits.yaml`, `service_limits.yaml`, `ai_prompts.yaml` | — |
| Core / utils | `core/models.py`, `utils/captions.py`, `utils/preview.py`, `services/ai.py` (comment) | — |
| Web | `web/app.py` (`/api/config/publishers`), `web/templates/index.html` (`PLATFORM_LABELS`) | — |
| DB | `db/models.py` (`InstagramSession`) | `publisher_v2/alembic/versions/005_drop_instagram_session.py` |
| Tests | Instagram-only test modules (delete) and mixed ones (strip Instagram cases) | `test_pub089_instagram_removal.py`, `test_alembic_migrations.py` |
| Docs (docs_v2) | supported-platform mentions; `02_Specifications/SPECIFICATION.md` and `03_Architecture/ARCHITECTURE.md` endpoint rows; `02_Specifications/USER_FLOW.md:58`; `roadmap/README.md` status row | `PUB-089_plan.yaml`, `PUB-089_summary.md` |
| Docs / ops outside docs_v2 | `dotenv.v2.example`, `Makefile`, `scripts/vision_token_benchmark.py` (default `--caption-platform` → `telegram`), `README.md`, `CLAUDE.md`, `AGENTS.md`, `CONTRIBUTING.md`, `SECURITY.md`, `.github/ISSUE_TEMPLATE/{bug_report,feature_request}.md`, `CHANGELOG.md` (new entry only) | — |
| Superseded specs | `roadmap/PUB-082_runtime-platform-captions.md`, `roadmap/PUB-053_shared-dyno-isolation.md`, `roadmap/PUB-077_db-pool-budget.md` ("superseded by PUB-089" notes) | — |
| Unchanged by design | caption-harness fixtures under `tests/fixtures/captions/` | — |
| Unchanged | `utils/logging.py`, `services/publishers/_sanitize.py` (redaction kept; comments may change) | — |

### Non-negotiables for this item

- [ ] **Order:** PUB-088 is merged first. Lock with a current uv (`uvx --from uv uv lock`).
- [ ] **Preview mode:** `utils/preview.py` loses its Instagram branch only. The preview output for
  telegram and email is unchanged, and preview stays side-effect free.
- [ ] **Secrets:**
  - `INSTA_PASSWORD` is no longer read anywhere.
  - Log redaction is not weakened (`utils/logging.py` and `_sanitize.py` stay functionally
    unchanged).
  - `WEB_SESSION_SECRET` stays; it still signs the admin cookie.
- [ ] **Auth:** no route gains or loses auth. `/api/config/publishers` stays unauthenticated, with a
  smaller body.
- [ ] **Migration safety:** `005` uses `DROP TABLE IF EXISTS`, and its downgrade copies `003`'s
  `create_table` verbatim (server defaults and the unique index included). Before writing it,
  record the row count of `pv2_instagram_session` in the summary: a read-only query against
  whichever prod database is live then.
- [ ] **Coverage:** ≥80% on affected modules, ≥85% overall.

### Claude Code command

```text
/implement docs_v2/roadmap/PUB-089_remove-instagram-unblock-pillow.md
```
