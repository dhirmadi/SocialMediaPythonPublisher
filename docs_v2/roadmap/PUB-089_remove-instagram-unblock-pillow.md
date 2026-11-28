# PUB-089: Remove the Descoped Instagram Publisher and Upgrade Pillow to 13

| Field | Value |
|-------|-------|
| **ID** | PUB-089 |
| **Category** | Publishing |
| **Priority** | P1 |
| **Effort** | L |
| **Status** | Proposal |
| **Dependencies** | PUB-088 (land first, so the two lock changes do not conflict) |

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
| Tests | 48 test files |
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
- Remove `InstagramConfig`, `PlatformsConfig.instagram_enabled`, the `instagram` field on the
  publishers config, and every reader of those (`core/models.py`, `config/source.py`,
  `config/loader.py`, `services/publishers/__init__.py`, `utils/preview.py`, `utils/captions.py`,
  `services/ai.py`, …).
- Remove the Instagram slots from the static YAML files, and from the web UI template and its JS.
- A new Alembic migration, `005`, that drops `pv2_instagram_session`. Its downgrade recreates the
  table exactly as `003` defines it.
- Remove `instagrapi` from `pyproject.toml`. Raise the floor to `pillow>=13.0.0` and re-lock.
- Fix any Pillow 13 API break in the image pipeline: `utils/images.py`, `services/managed_storage.py`,
  `web/routers/library.py` and `web/app.py`.
- Update `docs_v2` so Telegram and Email are the supported platforms. Archived roadmap items and
  history are left as they are.

**Out of scope:**
- The orchestrator: it is already Instagram-free (PLT_12).
- Any replacement Instagram integration.
- The rest of issue #201 and PUB-053. Only item 1 becomes moot.
- Migration `003` itself. History stays; `005` drops the table.

## Acceptance Criteria

- AC1: Given `pyproject.toml` and `uv.lock` after this item, when they are read, then neither
  contains `instagrapi`.
- AC2: Given `uv.lock`, when the `pillow` package is read, then its version is ≥ 13.0.0, and
  `pyproject.toml` requires `pillow>=13.0.0`.
- AC3: Given `publisher_v2/src`, when it is searched, then no file imports `instagrapi`, and neither
  `services/publishers/instagram.py` nor `services/instagram_session.py` exists.
- AC4: Given env-first config with `PUBLISHERS` containing `{"type": "instagram", "username": "x"}`
  next to a valid telegram entry, and `INSTA_PASSWORD` unset, when config loads, then:
  - loading succeeds;
  - the telegram publisher is configured;
  - no Instagram publisher exists;
  - one WARNING log names the skipped `instagram` type.
  Today the same input raises `ConfigurationError: INSTA_PASSWORD required…`.
- AC5: Given the orchestrated config path, when a runtime config is built, then the result has no
  Instagram attribute or flag at all. Today it has `instagram_enabled=False` / `instagram=None`.
- AC6: Given a database at revision `004`, when `alembic upgrade head` runs, then
  `pv2_instagram_session` no longer exists. Given revision `005`, when `alembic downgrade 004` runs,
  then the table exists again with `003`'s columns.
- AC7: Given Pillow ≥ 13, when the image-pipeline tests run (thumbnails, resizing, format handling,
  EXIF), then they pass unchanged. Any test whose expected output changes because of Pillow 13 is
  updated only with a recorded reason, per the CLAUDE.md test-failure rule.
- AC8: Given the admin page `GET /` rendered by the web app, when its HTML is inspected, then it
  contains no `instagram` (case-insensitive).
- AC9: Given the gate's exact command from `.github/workflows/security-scan.yml`, with PUB-088
  merged, when it runs, then it reports zero advisories.
- AC10: Given this item ships, when its PR merges, then:
  - Dependabot PR #326 is closed as superseded, with a comment linking this item;
  - #201 is **not** closed (owned by PUB-053), but a comment notes that its item 1 no longer
    applies.

## Implementation Notes

- AC4 needs no new code path. Once the `elif entry_type == "instagram"` branch in
  `config/loader.py` is deleted, the entry reaches the existing
  `Unknown publisher type '…' in PUBLISHERS - skipping` warning. Test it through that log line.
- **Pillow 13:** read the 13.0.0 release notes for removed or changed APIs before the bump, and grep
  the five PIL-importing modules for each one. Run the image tests first on 12.3.0 and then on 13.x,
  so failures can be attributed.
- **Migration `005`:** guard the drop with `IF EXISTS`. Copy the downgrade's column list from `003`.
  The publisher release step runs `alembic upgrade head` when `DATABASE_URL` is set, so the drop
  happens on deploy.
- `utils/logging.py` / `services/publishers/_sanitize.py`: remove only Instagram-specific
  redaction. Keep generic secret redaction.
- `INSTA_PASSWORD` appears in tests that assert the current hard failure, notably the `insta-pass`
  case in `publisher_v2/tests/config/test_loader_env_helpers.py`, plus `test_config_loader.py`,
  `test_publishers_platforms.py`, `test_docs_commands.py` and `web/conftest.py`. These assert
  behaviour this item deliberately changes (AC4), so updating them is a spec change, not test
  bending. Name each one in the summary.

## Risks

- **A Pillow 13 rendering change alters thumbnails or resized output.** Mitigation: AC7, plus one
  manual thumbnail check after deploy.
- **A standalone (non-orchestrated) deployment still relies on Instagram.** None is known; production
  is orchestrated. Mitigation: AC4 degrades to skip-with-warning instead of failing.
- **Wide surface:** 48 test files and ~50 docs. Mitigation: mechanical removal guarded by AC3 and
  AC8, done after PUB-088, so the lock diff stays readable.

## Success Metrics

- `security-scan` is green on `main` for the first time since at least 2026-11-16.
- No `instagram` symbol under `publisher_v2/src`.

## Related

- PUB-088: clears the five unblocked packages; land it first.
- Orchestrator PLT_12 (`docs/10_Roadmap/PLT_12_RemoveInstagramFromPlatformSurface.md`) and the
  abandoned PUB_03: the platform-level descoping this completes.
- PUB-053 (#201): item 1, the Instagram socket timeout, becomes moot. #201 is **not closed here**.
- Dependabot #326: superseded and closed by AC10.
