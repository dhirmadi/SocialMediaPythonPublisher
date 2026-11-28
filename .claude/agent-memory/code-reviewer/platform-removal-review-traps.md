---
name: platform-removal-review-traps
description: PUB-089 Instagram removal review - generic-as-third-spec substitution, opaque platform labels in tests, alembic subprocess test pattern, scope greps
metadata:
  type: project
---
- After PUB-089 only telegram/email (hashtags: false) remain; `generic` (hashtags: true) is the only hashtag-on registry entry, and `CaptionSpec.for_platforms` emits it ONLY when no platform is enabled. Tests that need 3 specs or a hashtag-on spec merge `{**for_platforms(tg+email), **for_platforms(none)}` - a synthetic combo production never builds. **Why:** acceptable at AIService level, but not for workflow-level tests. **How to apply:** in caption tests, check a "3 platforms" or "smart hashtags on" claim is not silently vacuous (look for an `any(spec.hashtags ...)` style guard).
- Tests still using `"instagram"` as an opaque string label (publish_store, partial-publish, sidecar parser, hand-built CaptionSpec) are fine: those code paths are platform-agnostic. AC3's grep only covers `publisher_v2/src`.
- Alembic migration tests run in a subprocess (`sys.executable -m alembic -c <abs ini>`, cwd=repo root) because `script_location` is cwd-relative and `env.py` fileConfig() disables loggers (breaks caplog under random order). First such test: `tests/test_alembic_migrations.py`.
- Scope grep recipe: `git grep -il instagram -- . ':!docs_v2' ':!code_v1' ':!docs_v1' ':!publisher_v2/tests'` plus docs_v2 minus archive/08_Epics/09_Reviews/10_Testing (history). Related: [[uv-lock-bump-review-traps]]
