# PUB-089: Remove the Descoped Instagram Publisher and Upgrade Pillow to 13

| Field | Value |
|-------|-------|
| **ID** | PUB-089 |
| **Category** | Publishing |
| **Priority** | P1 |
| **Effort** | L |
| **Status** | Done |
| **Shipped date** | 2026-11-28 |
| **Dependencies** | PUB-088 (land first, so the two lock changes do not conflict) |

**Verified:** PR [#341](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/341), merge commit `0a1ce19`. 2047 passed / 2 skipped in random order (seed 905234275), coverage 93.69% overall; ruff check + ruff format --check clean; mypy clean (see `PUB-089_summary.md`). AC11 done: Dependabot PR #326 closed; #201 and #203 commented. Production v77 (2026-12-19) is built from a `main` that contains it. No delivery review record; archived 2026-12-19 from the merged PR.

## User Story

As a platform maintainer, I want the Instagram publisher and its instagrapi dependency removed, so
that Pillow can move to 13 and the 42 Pillow advisories, in the library that decodes every image
the publisher handles, are fixed.

## Problem

**Pillow is pinned below its fix by a dependency for a descoped platform.** The pip-audit gate
reports 42 Pillow 12.3.0 advisories, and all of them are fixed in 13.0.0 (measured 2026-11-28; see
PUB-088). Every instagrapi release from 2.6.9 to 2.18.20 requires `pillow<13`. `pyproject.toml`
caps instagrapi `<3` deliberately: 3.x swaps the HTTP transport to curl-cffi and changes session
persistence, which the mocked tests cannot verify. Dependabot's #326 (instagrapi 2.18.20 → 3.0.25)
has been open since then.

**Instagram is already descoped everywhere else:**

- The orchestrator removed Instagram from the caption surface and runtime contract (PLT_12): the
  platform-captions map is validated to `telegram | email | generic`
  (`orchestrator/api/schemas/runtime.py`).
- The publisher-side Instagram adoption item PUB_03 was abandoned with "no revival".
- In orchestrated mode — the only mode production runs — `config/source.py` hard-codes
  `instagram_enabled=False` and `instagram=None` (around lines 559 and 601). Instagram cannot run
  in production today.
- `fetlife-production-org` has no Instagram config vars (checked 2026-11-28).
- Row count of `pv2_instagram_session` in prod: not measured. Check it before writing migration
  `005`, and record it in the summary. A non-zero count changes nothing in scope (the data cannot
  be used), but it must be known.

**What remains is dead weight with real cost:**

| Area | Footprint |
|---|---|
| Source | 21 files under `publisher_v2/src`, including `services/publishers/instagram.py`, `services/instagram_session.py`, `InstagramConfig` and `PlatformsConfig.instagram_enabled` in `config/schema.py`, the `PUBLISHERS` `"instagram"` branch plus `INSTA_PASSWORD` in `config/loader.py`, static YAML entries (`platform_limits.yaml`, `service_limits.yaml`, `ai_prompts.yaml`) and `web/templates/index.html` |
| Tests | 38 test modules plus 12 caption-harness fixture JSON files (none Instagram-only) |
| Schema | migration `003_create_instagram_session.py` |
| Docs | ~50 `docs_v2` files |
| Open work | issue #201 item 1 (Instagram socket timeout, owned by PUB-053) |

## Desired Outcome

- Publisher V2 has no Instagram publisher, no instagrapi, no Instagram config surface and no
  `pv2_instagram_session` table.
- Pillow is locked at ≥ 13. Together with PUB-088, the pip-audit gate reports zero advisories and
  `security-scan` is green.
- Existing configurations that still mention Instagram keep starting: the entry is skipped with a
  warning, never a crash.

## Scope

**In scope:**
- Delete `services/publishers/instagram.py`, `services/instagram_session.py` and their tests.
- Remove `InstagramConfig`, `PlatformsConfig.instagram_enabled`, `ApplicationConfig.instagram`
  (`config/schema.py:456`), and every reader of those (`core/models.py`, `config/source.py`,
  `config/loader.py`, `services/publishers/__init__.py`, `utils/preview.py`, `utils/captions.py`,
  `services/ai.py`, …).
- Remove the Instagram slots from the static YAML files (`platform_limits.yaml`, `service_limits.yaml`,
  `ai_prompts.yaml`) **and** the matching model fields in `config/static_loader.py`
  (`PlatformLimitsConfig.instagram`, `InstagramLimits`, `ServiceLimitsConfig.instagram`, the `instagram` default
  caption style) in the same change. The static models use `extra="ignore"`, so a leftover YAML key
  would be silently dropped rather than crash, but nothing may be left behind.
- Remove the Instagram caption limit (2200) and hashtag capping (`_limit_instagram_hashtags`) from
  `utils/captions.py`.
- Remove `"instagram"` from the web UI's `PLATFORM_LABELS` in `web/templates/index.html`.
- Remove the `InstagramSession` ORM model from `db/models.py`.
- **Intentional endpoint contract change:** `GET /api/config/publishers` drops its `instagram` key
  and returns `telegram` and `email` only. This was checked on 2026-11-28: the bundled UI no longer
  fetches this endpoint, the orchestrator never calls it, and its only in-repo consumer is
  `test_publishers_config_endpoint`. Record the change in `docs_v2/02_Specifications/SPECIFICATION.md`.
- A new Alembic migration, `005`, that drops `pv2_instagram_session`. Its downgrade recreates the
  table exactly as `003` defines it.
- Remove `instagrapi` from `pyproject.toml`. Raise the floor to `pillow>=13.0.0` and re-lock.
- Fix any Pillow 13 API break in the image pipeline: `utils/images.py`, `services/managed_storage.py`,
  `web/routers/library.py` and `web/app.py`.
- `config/loader.py::_load_publishers_from_env` returns a 3-tuple `(telegram, email, platforms)`
  instead of today's 4-tuple. All call sites, including the 12 in
  `tests/config/test_loader_env_helpers.py`, unpack the new shape.
- Update `docs_v2` so Telegram and Email are the supported platforms. Archived roadmap items and
  history are left as they are. This includes:
  - the `/api/config/publishers` rows in `02_Specifications/SPECIFICATION.md` and
    `03_Architecture/ARCHITECTURE.md` (key set `telegram`, `email`);
  - `02_Specifications/USER_FLOW.md:58`, which wrongly says the UI loads that endpoint.
- Update Instagram mentions outside `docs_v2`:
  - `dotenv.v2.example` (drop `INSTA_PASSWORD` and the instagram `PUBLISHERS` example);
  - `Makefile` (its `instagrapi` grep);
  - `scripts/vision_token_benchmark.py` (the `--caption-platform` default `instagram` becomes
    `telegram`);
  - `README.md`, `CLAUDE.md`, `AGENTS.md`, `CONTRIBUTING.md`, `SECURITY.md`, and
    `.github/ISSUE_TEMPLATE/{bug_report,feature_request}.md`.
  Existing `CHANGELOG.md` history stays; add one new entry for the removal and the endpoint
  contract change.
- Amend the open specs this supersedes, each with a "superseded by PUB-089" note:
  - `PUB-082_runtime-platform-captions.md` (its "`instagram` stays in `ai_prompts.yaml`" decision,
    lines ~55-57);
  - `PUB-053_shared-dyno-isolation.md` (AC8, the Instagram socket-timeout outcome, and the Instagram
    part of #203);
  - `PUB-077_db-pool-budget.md` (AC5's Instagram-session reference).

**Out of scope:**
- The orchestrator: it is already Instagram-free (PLT_12).
- Any replacement Instagram integration.
- The rest of issue #201 and PUB-053. Only item 1 becomes moot.
- Migration `003` itself. History stays; `005` drops the table.
- Caption-harness fixtures (`tests/fixtures/captions/snapshot.json`, `baseline_runs/run*.json`,
  `history/instagram.json`, `caption_eval_thresholds.json`). They stay unchanged as historical data:
  `scripts/caption_eval.py` falls back to `generic`, and regenerating them needs live runs. Only the
  platform list passed to `build_specs` in `test_caption_eval_script.py` drops `instagram`.
- Log redaction in `utils/logging.py` (the `IGT:2:` bearer pattern, the `instagrapi` logger
  silencing) and `services/publishers/_sanitize.py`. Redaction stays as defence in depth: removing
  it gains nothing, and the security rules forbid weakening it. Comments there may be reworded.

## Acceptance Criteria

- AC1: Given `pyproject.toml` and `uv.lock` after this item, when they are read, then neither
  contains `instagrapi`.
- AC2: Given `uv.lock`, when the `pillow` package is read, then its version is ≥ 13.0.0, and
  `pyproject.toml` requires `pillow>=13.0.0`.
- AC3: Given `publisher_v2/src`, when it is searched case-insensitively for `instagram|instagrapi`,
  then:
  - neither `services/publishers/instagram.py` nor `services/instagram_session.py` exists;
  - no file imports `instagrapi`;
  - the matching files are a **subset** of `{utils/logging.py, services/publishers/_sanitize.py}`,
    the redaction kept out of scope. `_sanitize.py`'s only match is a comment, which may be
    reworded away.
  The walk covers every file under `publisher_v2/src/publisher_v2` except `__pycache__`
  directories.
- AC4: Given the entries `[{"type": "instagram", "username": "x"}, <valid telegram entry>]`, with
  `TELEGRAM_BOT_TOKEN` set and `INSTA_PASSWORD` unset, when
  `config.loader._load_publishers_from_env(entries, None)` runs, then:
  - it returns without raising;
  - the telegram config is set;
  - the returned `platforms` has no `instagram_enabled` attribute;
  - exactly one WARNING record contains `instagram`.
  Today the same input raises `ConfigurationError: INSTA_PASSWORD required…`.
- AC5: Given an orchestrator runtime payload whose `publishers` list holds an enabled telegram entry
  and `{"id": "ig", "type": "instagram", "enabled": true}`, when the config source's
  `get_config(host)` builds it, then:
  - it builds without error;
  - the telegram publisher is configured;
  - neither the resulting config nor its `platforms` has any `instagram` attribute.
  Today the result carries `instagram_enabled=False` / `instagram=None`.
- AC6: Given a fresh SQLite database (`sqlite+aiosqlite:///<tmp_path>/db.sqlite` as `DATABASE_URL`),
  when the real migration chain runs, then:
  - (a) after `upgrade head`, the version is `005` and `pv2_instagram_session` does not exist;
  - (b) after `downgrade 004`, the table exists with exactly the columns `id`, `tenant`,
    `session_blob`, `blocked_until`, `updated_at`, and `tenant` carries a unique index;
  - (c) at revision `004`, with the table already dropped by hand, `upgrade head` still succeeds.
    That proves the `IF EXISTS` guard.
  - Alembic runs in a **subprocess**: `sys.executable -m alembic -c <absolute path to
    publisher_v2/alembic.ini> …`, with `cwd` = repo root, and an env carrying `DATABASE_URL` but not
    `PGSSLMODE`/`PGSSLROOTCERT`.
  - Running in-process is not allowed, for two reasons. `alembic.ini`'s `script_location` is
    relative to the cwd. And `env.py` calls `fileConfig()`, whose default
    `disable_existing_loggers=True` would disable `publisher_v2.*` loggers and break later `caplog`
    tests under random order.
  - The hardening spike confirmed that the existing 001–004 chain upgrades and downgrades cleanly on
    SQLite through `env.py`. No migration test exists today, so this adds the first one.
- AC7: Given Pillow ≥ 13, when the image-pipeline tests run (thumbnails, resizing, format handling,
  EXIF), then they pass unchanged. The hardening spike ran the full suite on Pillow 13.0.0 with no
  failures and no Pillow warnings, so zero changes are expected. Any test whose expected output
  changes anyway is updated only with a recorded reason, per the CLAUDE.md test-failure rule.
- AC8: Given the admin page `GET /` rendered by the web app, when its HTML is inspected, then it
  contains no `instagram` (case-insensitive).
- AC9: Given the web app, when `GET /api/config/publishers` is called, then the JSON body's keys are
  exactly `{"telegram", "email"}`. This is the intentional contract change in Scope.
- AC10: Given the gate's exact command from `.github/workflows/security-scan.yml`, with PUB-088
  merged, when it runs, then it reports zero advisories, or only advisories published after
  2026-11-28, each recorded in the summary and tracked separately. Verified by the PR's
  `security-scan` job and its `pip-audit-report.json` artifact.
- AC11: Given this item ships, when its implementing PR merges, then no issue is closed with
  `Closes #N`, since none is owned by this item:
  - #201 and #203 are owned by PUB-053 and **not closed**. A comment on each notes that its
    Instagram part no longer applies.
  - #273 (Instagram tenant `"default"`) is already closed.
  - Dependabot PR #326 (a PR, not an issue) is closed by hand as superseded, with a comment linking
    this item.

## Implementation Notes

- AC4 needs no new code path. Once the `elif entry_type == "instagram"` branch in
  `config/loader.py` is deleted, the entry reaches the existing
  `Unknown publisher type '…' in PUBLISHERS - skipping` warning. Test it through that log line.
- **Pillow 13:** the hardening spike installed 13.0.0 over the locked 12.3.0 and ran the full suite:
  2095 passed, and no warning mentioned PIL. Still read the 13.0.0 release notes for removed or
  changed APIs, and grep the PIL-importing modules for each one: `utils/images.py`,
  `services/managed_storage.py`, `web/routers/library.py`, `web/app.py` and
  `scripts/vision_token_benchmark.py`. Removing instagrapi also drops `pycryptodomex` and `pysocks`
  from the lock; `requests` stays (via dropbox). Lock with a current uv (see
  the PUB-088 note); an old local uv rewrites the whole `uv.lock`.
- **Tests that set Instagram fields:** `PlatformsConfig` uses pydantic's default `extra="ignore"`,
  so a test that still passes `instagram_enabled=True` after the field is gone keeps passing
  silently while testing nothing. Remove those arguments rather than relying on a failure to find
  them, e.g. `grep -rn "instagram" publisher_v2/tests` after the change.
- **Migration `005` downgrade:** copy `003`'s `create_table` verbatim, including
  `server_default=""` on `session_blob`, `server_default=sa.func.now()` on `updated_at`, and
  `unique=True` on `tenant`.
- **Migration `005`:** guard the drop with `IF EXISTS`. Copy the downgrade's column list from `003`.
  The publisher release step runs `alembic upgrade head` when `DATABASE_URL` is set, so the drop
  happens on deploy.
- `INSTA_PASSWORD` appears in tests that assert the current hard failure, notably the `insta-pass`
  case in `publisher_v2/tests/config/test_loader_env_helpers.py`, plus `test_config_loader.py`,
  `test_publishers_platforms.py`, `test_docs_commands.py` and `web/conftest.py`. These assert
  behaviour this item deliberately changes (AC4), so updating them is a spec change, not test
  bending. Name each one in the summary.

## Risks

- **A Pillow 13 rendering change alters thumbnails or resized output.** The spike makes this unlikely.
  Mitigation: AC7, plus one manual thumbnail check after deploy.
- **A standalone (non-orchestrated) deployment still relies on Instagram.** None is known; production
  is orchestrated. Mitigation: AC4 degrades to skip-with-warning instead of failing.
- **The table drop is one-way in practice.** The Procfile `release:` phase runs `alembic upgrade
  head` against the live database, and a Heroku rollback does not run the downgrade. That is
  harmless: the old code touches the table only when Instagram is enabled, which orchestrated mode
  never does. Take the prod row count against whichever database is live at implementation time,
  since the Hetzner cutover is in flight.
- **Wide surface:** 38 test modules and ~50 docs. Mitigation: mechanical removal guarded by AC3 and
  AC8, done after PUB-088, so the lock diff stays readable.

## Success Metrics

- `security-scan` is green on `main` for the first time since at least 2026-11-16.
- No `instagram` symbol under `publisher_v2/src` outside the two redaction modules (AC3).

## Related

- PUB-088: clears the five unblocked packages; land it first.
- Orchestrator PLT_12 (`docs/10_Roadmap/PLT_12_RemoveInstagramFromPlatformSurface.md`) and the
  abandoned PUB_03: the platform-level descoping this completes.
- PUB-053 (#201, #203): the Instagram socket timeout, session re-keying and AC8 become moot;
  amended by this item. #201 and #203 are **not closed here**.
- PUB-082, PUB-077: amended by this item (see Scope).
- #273: already closed; its subject (the shared Instagram session row) disappears with the table.
- Dependabot #326: superseded and closed by AC11.

## Change Log

- 2026-11-28 — Independent review applied: subprocess-only migration test, AC3 subset, AC4/AC5 test levels, test-update list, cross-spec amendments, non-docs_v2 surfaces.
- 2026-11-28 — Spec hardened for Claude Code handoff: endpoint contract change made explicit (AC9), migration test made concrete (AC6), AC3 reconciled with kept redaction, Pillow 13 spike recorded.
