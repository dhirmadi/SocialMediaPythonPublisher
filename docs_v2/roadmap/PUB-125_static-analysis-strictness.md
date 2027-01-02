# PUB-125: Strict Typing and a Wider Lint Rule Set

| Field | Value |
|-------|-------|
| **ID** | PUB-125 |
| **Category** | Foundation |
| **Priority** | P2 |
| **Effort** | M |
| **Status** | Proposal |
| **Dependencies** | — |

## User Story

As a platform maintainer, I want the type checker and linter to catch the defect classes this review found by hand, so that they do not return.

## Problem

mypy is not strict (38 errors under `--strict`, 14 files). Ruff does not select complexity, blind-except, pytest-style, logging or datetime families; on `src` there are 52 blind excepts, 18 complex functions and 30 functions with too many arguments.

## Desired Outcome

mypy strict passes; the added ruff families are enforced with a ratchet for existing complexity.

## Scope

**In scope:**
- `strict = true`
- Add `PT, PIE, RET, PTH, DTZ, G, LOG, RUF, T20, BLE, C90`, one family per PR
- Per-file ignores with reasons; `preview.py` exempt from print rule

**Out of scope:**
- Refactoring large functions (PUB-058, PUB-128)
- Switching type checker

## Acceptance Criteria

- AC1: Given `uv run mypy publisher_v2/src`, then zero errors under strict
- AC2: Given a new blind `except Exception` without an annotated reason, then lint fails
- AC3: Given a new function over the complexity limit, in any file, then lint fails (existing ones are exempted per function, not per file)
- AC4: No runtime behaviour changes; the same tests pass with no assertion weakened
- AC5: Given the ruff configuration, then every family listed in Scope is selected and each ignore states its reason

## Implementation Notes

The counts in Problem are from `636cb9a`. PUB-056 and PUB-058 deleted code since, so measure again at hardening.

## Related

- Source: full code review of 2026-12-05 at commit `636cb9a`. Paths are relative to `publisher_v2/src/publisher_v2/` unless they start at the repo root; line numbers are from that commit.
- PUB-060, PUB-058

## Change Log

- 2026-12-05 — AC3 no longer allows per-file complexity exemptions; AC4 allows lint-driven test edits (`PT`); added AC5 (all families enforced).
