# PUB-127: Remove Dead Files and Code Not Owned by Another Item

| Field | Value |
|-------|-------|
| **ID** | PUB-127 |
| **Category** | Foundation |
| **Priority** | P2 |
| **Effort** | S |
| **Status** | Proposal |
| **Dependencies** | — |

## User Story

As a platform maintainer, I want dead files and code gone, so that nothing misleads a reader or a tool.

## Problem

- Tracked `coverage-current.xml` (74%, 2025) is uploaded to Codecov beside the real report.
- `.flake8`; unused `.browse-modal` CSS and `bodyEl` (`web/templates/index.html`); `SHORT_LIMIT_MAX_TOKENS_MULTI` (`services/ai.py`); `ALLOWED_MIME_TYPES` (`web/routers/library.py`, named only in a docstring); the stale `ADMIN_USERNAME`/`ADMIN_PASSWORD` examples are already gone (PUB-124); `types-requests` is already gone (PUB-056).
- Unread `CaptionHistoryConfig.max_tokens_budget` (`config/static_loader.py`); test-only `verify_curation_folders` and `ensure_folder_exists`.
- Placeholder author and a `0.1.0` version in `pyproject.toml` that matches neither the released tag (`v1.0.0`) nor `CHANGELOG.md` (2.6.0).
- `scripts/` copies production code: `_UNUSED_ENV_PLACEHOLDERS`/`_fill_unused_env` exist in both `caption_eval.py` and `caption_sample.py`, and `vision_token_benchmark.py` has its own, drifted vision-JSON-to-`ImageAnalysis` mapper (#283, moved from the superseded PUB-064). The mapper lacks `alt_text`, `distinctive_detail`, `sensory_detail`, `mood_note` and `sd_caption`.
- The overshoot step (condense if short, else `smart_truncate` and log) was pasted into `generate`, `generate_with_sd` (gone with PUB-058) and `_parse_platform_captions` in `services/ai.py`; the `caption_truncated` lines in all three carry no `event` field. Left unowned by the superseded [PUB-052](archive/PUB-052_caption-candidate-selection.md) (part of #281, closed).

## Desired Outcome

Each listed item is removed or justified in place.

## Scope

**In scope:**
- The items above
- Correct project metadata
- Owner check of ignored `configfiles/*.ini` for live credentials
- One `scripts/_harness_env.py` for the env placeholders; one `analysis_from_vision_json(data)` in `services/ai.py`, used by `_analyze_core` and the benchmark (#283)
- One `_fit_to_length(caption, spec)` for the overshoot step, reusing `_handle_overshoot` and `_truncate_and_log`, in every remaining copy

**Out of scope:**
- `WebConfig`, INI plumbing, `_safe_log_config`, `extract_tenant`, `ConfirmationTagsConfig`, `max_hashtags` (PUB-057)
- `get_engine`, workflow dead code (PUB-058)
- `/api/admin/logout`, `print_curation_action`, web dead surface (PUB-059)
- `code_v1`/`docs_v1`

## Acceptance Criteria

- AC1: Given the repository, then `coverage-current.xml` and `.flake8` are absent and Codecov receives one report
- AC2: Given each removed symbol, then no reference remains
- AC3: Given the quality gates, then all pass
- AC4: Given `pyproject.toml`, then author and version are real
- AC5: Given `src` and `scripts/`, then one vision-JSON-to-`ImageAnalysis` mapper and one env-placeholder helper exist, and `scripts/vision_token_benchmark.py` runs end to end without `generate_with_sd`
- AC6: Given this item ships, when its implementing PR merges, then [#283](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/283) is closed with `Closes #283` in the PR body
- AC7: Given `services/ai.py`, then exactly one function implements the overshoot condense-or-truncate step, and every truncation it performs logs `event="caption_truncated"`

## Implementation Notes

- `ensure_folder_exists` is part of the storage protocol; remove it from the protocol and the managed backend together, with its only caller `verify_curation_folders` and their tests.
- PUB-056 and PUB-058 have shipped. PUB-058 removed `generate_with_sd` and moved the benchmark off it, so check each item under Problem again at hardening.
- The caption script tests read `_UNUSED_ENV_PLACEHOLDERS` and `_fill_unused_env` from the script modules; move them with the helper.

## Related

- Source: full code review of 2026-12-05 at commit `636cb9a`. Paths are relative to `publisher_v2/src/publisher_v2/` unless they start at the repo root; line numbers are from that commit.
- PUB-057, PUB-058, PUB-059, #279, #288

## Change Log

- 2026-12-05 — Rechecked against `main` 636cb9a: every listed item is still present; added file paths, the #283 harness cleanup (AC5, AC6), the unowned overshoot helper from PUB-052 (AC7) and the ordering notes.
