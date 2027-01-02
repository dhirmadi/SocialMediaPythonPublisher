# PUB-057: Delete Dead Settings and Config Paths That Never Run

| Field | Value |
|-------|-------|
| **ID** | PUB-057 |
| **Category** | Config |
| **Priority** | P1 |
| **Effort** | M |
| **Status** | Proposal |
| **Dependencies** | PUB-138; PUB-058 (Done) |

## User Story

As a platform maintainer, I want settings that nothing reads and config paths that never run deleted, so that a reader is not misled about how the platform is configured.

## Trimmed 2026-12-05 (owner decision)

The dead code has to go; the configuration does not have to be consolidated. Cut, and **not** closed by this item:

- One source for platform limits and styles, including `_MAX_LEN`
- One `parse_bool` (PUB-116 fixes its `vision_fallback_enabled` parse on its own)
- Injecting `RuntimeSettings` everywhere and moving env reads into `config/`
- Generating the orchestrator mapping from one schema
- The per-field precedence table
- Loader validation through the models, defaults defined once and Auth0 env construction ([#287](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/287), stays open)
- UI and preview text defined in three places ([#290](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/290), stays open)

## Problem

Config code is kept for paths that no longer run ([#288](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/288), from the 2026-09-27 DRY review [#291](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/291)):

- `EnvConfigSource` and the `ConfigSource` protocol: standalone builds its config through `load_application_config`, so only `OrchestratorConfigSource` runs in production
- INI leftovers: `config_file_path` plumbing from `CONFIG_PATH` (`config/source.py`, `web/service.py`) and `--config`, which only logs a warning (`config/loader.py:466-472`)
- Dead fields and classes: `WebConfig`, `PlatformLimit.caption_target/subject_mode/max_hashtags`, `ConfirmationTagsConfig`, `OpenAIConfig.model`
- Legacy aliases and test-only helpers: `AUTO_VIEW`, `SMTP_SERVER`/`SMTP_PORT` (silently builds `EmailConfig(sender="")`), `_safe_log_config`, `REDACT_KEYS`, `host_utils.extract_tenant`
- Phantom knob: `services/ai.py` reads `vision_max_completion_tokens`, a field no model defines
- `sd_caption_single_call_enabled` is dead once PUB-058 stops reading it

`InstagramConfig.session_file`, listed in earlier drafts, is already gone (PUB-089). `EmailConfig.caption_target` is live and is not part of this item.

## Desired Outcome

No dead or phantom setting and no config path that cannot run. Behaviour of the surviving paths is unchanged.

## Scope

**In scope:**
1. Delete `EnvConfigSource`, the `ConfigSource` protocol and the duplicated mode detection (the factory returns `OrchestratorConfigSource`, which also removes `hasattr(source, "check_connectivity")` in `web/app.py`); the INI leftovers (`CONFIG_PATH` and `config_file_path` plumbing, `log_config_source`, the INI-worded `None` checks); `app.py` warns once on `--config`
2. Delete dead fields, classes, aliases and helpers: all of `WebConfig` and `ApplicationConfig.web` (`web_env` returns `Auth0Config` only), `PlatformLimit.caption_target/subject_mode/max_hashtags`, `ConfirmationTagsConfig` and its YAML block, `OpenAIConfig.model`, `AUTO_VIEW`, the `SMTP_SERVER`/`SMTP_PORT` fallback (require `EMAIL_SERVER` when email is configured), `_safe_log_config`, `REDACT_KEYS`, `host_utils.extract_tenant`; delete the `vision_max_completion_tokens` knob or make it a real `OpenAIConfig` field, and say which in the PR
3. After PUB-058: remove `sd_caption_single_call_enabled` from schema, loader, source and orchestrator models, with the orchestrator contract PR merged first (leftover of [#280](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/280), which PUB-058 closes)

**Out of scope:**
- Everything listed under "Trimmed 2026-12-05"
- Dropbox fields (PUB-056)

## Acceptance Criteria

- AC1: Given `config/`, when it is searched, then `EnvConfigSource`, the `ConfigSource` protocol and any `config_file_path` parameter are absent, `get_config_source()` has one implementation, and `src` reads no `CONFIG_PATH`
- AC2: Given `--config` on the CLI, then it is still accepted and warns once
- AC3: Given `ApplicationConfig` and the config modules, then no `web` field, `WebConfig`, `ConfirmationTagsConfig`, `OpenAIConfig.model`, dead `PlatformLimit` field, `_safe_log_config`, `REDACT_KEYS` or `extract_tenant` exists
- AC4: Given `AUTO_VIEW`, `SMTP_SERVER` or `SMTP_PORT`, then nothing reads them, configured email without `EMAIL_SERVER` fails with an error naming it, and the removal has a CHANGELOG note; production config vars are confirmed not to set them before merge
- AC5: Given `vision_max_completion_tokens`, then it is either a declared field read directly or absent from `ai.py`
- AC6: Given `sd_caption_single_call_enabled`, when the orchestrator contract PR is merged and linked, then no reference remains in `src`
- AC7: Given a representative env, when `load_application_config` runs before and after, then every surviving field is identical (snapshot test)
- AC8: Given this item ships, when its implementing PRs merge, then [#288](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/288) is closed with `Closes #288` in the PR body; #287 and #290 stay open and no PR claims them

## Implementation Notes

- One PR per scope step.
- Removing `SMTP_*` and `AUTO_VIEW` is a config-semantics change; confirm Heroku config vars first.
- Coordinate with #202 (`STANDALONE_HOST`, PUB-053): its only check lives in `EnvConfigSource`, which step 1 deletes.
- Deleting the dead `PlatformLimit` fields includes the matching keys in `config/static/platform_limits.yaml`.
- Line numbers and dead-symbol lists are re-verified in the handoff; they drift as earlier items land.
- Test first: a failing test per step that names the dead path; keep the real-loader tests unchanged.

## Risks

- A deployment still setting a removed alias would lose that setting; AC4's config-var check is the guard.

## Success Metrics

- No config symbol in `src` that only tests reference.

## Related

- [#288](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/288) (closed here); [#287](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/287), [#290](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/290) (open, not owned by this item)
- [#206](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/206) was closed as "tracked in PUB-057"; its consolidation work is now cut
- Prior fixes #97 (INI removal), #143 (runtime-settings injection)

## Change Log

- 2026-09-27: Folded in #206/#173; absorbed #287, #288, #290 and parts of #280/#281 from the DRY review (#291).
- 2026-12-05: Trimmed per owner decision to dead settings and never-run paths. Consolidation cut, including #287 and #290 (both stay open). Retitled, steps and ACs renumbered, effort L to M, PUB-058 added as a dependency for the flag removal.
- 2026-12-05 — Refreshed against 636cb9a: every named dead symbol still exists; added the `STANDALONE_HOST` and YAML-key notes. Scope and ACs unchanged.
