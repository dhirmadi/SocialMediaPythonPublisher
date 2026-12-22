# PUB-079: Dependabot Scope: Exclude the Archived Tree and Decide the `pip` Entry

| Field | Value |
|-------|-------|
| **ID** | PUB-079 |
| **Category** | Ops |
| **Priority** | P1 |
| **Effort** | S |
| **Status** | Done |
| **Dependencies** | PUB-055, PUB-066 (both merged) |
| **Supersedes** | PUB-072, PUB-073, PUB-075, PUB-076 |

## User Story

As a maintainer, I want Dependabot to leave the archived tree alone and to declare no redundant updater, so that its PR queue is signal.

## Trimmed 2026-12-05 (owner decision D9)

What is left is that nothing updates `code_v1`. The filename keeps its old slug. Cut:

- The manifest-per-ecosystem test (from PUB-072)
- The requirements-guard `-c`/`--constraint` and punctuation gaps (from PUB-073)
- The `instagrapi` major `ignore` rule: stale, PUB-089 removed Instagram and `instagrapi`
- The `requires-python` narrowing and `pydantic` pin note (from PUB-076): stale, they existed for the `instagrapi` pin
- Closing the five noise PRs: #254, #255, #256, #258 and #260 are already closed

## Problem

- `code_v1/requirements.txt` is tracked, and the Python updaters opened PRs from it for V1-only dependencies against a tree `CLAUDE.md` says must never be edited. `.github/dependabot.yml` has no exclusion today. It is still happening: the `pip` updater's PR #363, bumping `instagrapi` in `code_v1/requirements.txt`, was merged on 2026-12-04.
- The `pip` and `uv` entries both cover `/` and proposed identical bumps. The comment in the file still defers the `pip` question to PUB-072, which no longer exists as an open item.

## Desired Outcome

No Dependabot PR touches `code_v1/`, the live tree is still updated, and the `pip` entry is removed or justified.

## Scope

**In scope:**
- Exclude `code_v1/` from every Python ecosystem entry (`exclude-paths`, or a per-dependency `ignore` if `exclude-paths` proves not to apply; verify by an actual run)
- Decide the `pip` entry: remove it, amending `test_dependabot_config_groups_weekly_pip_and_actions_updates` (PUB-055 AC5) in the same change, or keep it with a comment saying what it covers that `uv` does not
- A test pinning the exclusion

**Out of scope:**
- Deleting `code_v1/requirements.txt`
- Everything listed under "Trimmed 2026-12-05"

## Acceptance Criteria

- AC1: Given `.github/dependabot.yml`, when `test_ci_security_gates.py::test_dependabot_excludes_the_archived_v1_tree` runs, then it asserts every Python ecosystem entry excludes `code_v1/`; it is shown red before the change
- AC2: Given the `pip` entry, then it is either removed (with the PUB-055 AC5 test now covering `uv` and `github-actions`) or kept with a comment naming what it covers; the PUB-072 comment is gone
- AC3: Given the quality gates, then all pass
- AC4: This item closes no GitHub issue

## PR Checklist (verified after merge, not in CI)

- Force a Dependabot run. After merge, verify no new PR targets `code_v1/`, none proposes a V1-only dependency, and live-tree updates still run without errors. Link the run in the summary.

## Risks

- Too broad an exclusion could silence the live tree; the forced run is the check.
- `dependabot.yml` exclusions may not govern security-update PRs raised from alerts once alerts are enabled (unverified). If one targets `code_v1/`, record it and dismiss the alert as not used.

## Success Metrics

- Zero Dependabot PRs against `code_v1/` over the following month, with live-tree PRs still arriving.

## Related

- PUB-055 (#236) introduced `.github/dependabot.yml`; PUB-066 (#245, #253) unblocked the Python updaters.
- Supersedes [PUB-072](PUB-072_dependabot-ecosystem-manifest-check.md), [PUB-073](PUB-073_requirements-guard-completeness.md), [PUB-075](PUB-075_dependabot-scope-to-live-tree.md), [PUB-076](PUB-076_uv-resolution-instagrapi-pydantic.md); of their scope only PUB-075's tree exclusion and the `pip` question remain.

## Change Log

- 2026-09-27 — Roadmap review: trimmed from 14 ACs to 11; moved live-verification and PR-closing steps to a PR Checklist section (verified after merge, not spec-level ACs). Simplified PUB-074 prep step to a convention note.
- 2026-09-27 — Folded PUB-074 (guard test mutation proof) into this item's prep step during roadmap
  review: its two doc-edit deliverables are now a prerequisite step here rather than a standalone
  roadmap item. PUB-074 moved to archive/ as Superseded.
- 2026-09-27 — Created by merging PUB-072, PUB-073, PUB-075 and PUB-076 at the user's request to
  reduce the number of separately-tracked security roadmap items (12 → fewer, grouped by shared
  file/tooling).
- 2026-12-05 — Trimmed per owner decision D9 to the `code_v1/` exclusion and the `pip` entry decision; stale Instagram criteria removed. Retitled, ACs renumbered, effort M to S.
- 2026-12-05 — Refreshed against 636cb9a: added the merged `code_v1` PR #363 as current evidence; the five noise PRs are confirmed closed. Scope and ACs unchanged.
- 2026-12-22 — Implemented. `pip` entry removed: of its seven PRs, five edited `code_v1/requirements.txt` and two edited `pyproject.toml` and were closed; `uv` covers `pyproject.toml` and the lockfile. `code_v1/**` excluded from the `uv` entry, whose PRs #383 and #384 still targeted it. Status Done; archived.
