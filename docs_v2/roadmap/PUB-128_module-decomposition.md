# PUB-128: Split the Oversized Modules Not Covered Elsewhere

| Field | Value |
|-------|-------|
| **ID** | PUB-128 |
| **Category** | Foundation |
| **Priority** | P3 |
| **Effort** | L |
| **Status** | Proposal |
| **Dependencies** | PUB-058, PUB-056, PUB-120 |

## User Story

As a platform maintainer, I want modules small enough to review, so that changes stop landing in 2,000-line files.

## Problem

`services/ai.py` 2355 lines, `web/templates/index.html` 2894, `web/service.py` 1356, `services/managed_storage.py` 1089. `workflow.py` is covered by PUB-058.

## Desired Outcome

Cohesive modules with unchanged behaviour and a size ratchet.

## Scope

**In scope:**
- `services/ai/` package: client, vision, prompts, generation, selection, voice
- `managed_storage` into client wrapper, storage and thumbnails
- Split `web/service.py` by use case
- `index.html` into static ES modules and CSS with no build step (owner-approved 2026-12-05)
- Size ratchet test

**Out of scope:**
- Behaviour changes
- A frontend framework
- `workflow.py` (PUB-058)

## Acceptance Criteria

- AC1: Given each split, then the existing tests pass with import-path changes only
- AC2: Given a listed file grows past its recorded limit, then a test fails
- AC3: Given the frontend split, then the CSP stays nonce-based with no `unsafe-inline` added
- AC4: Prompt text is byte-identical before and after the `ai` split
- AC5: Given the frontend split, then every check that a string or element is absent from the page also covers the new static files, and the e2e suite passes

## Implementation Notes

One pure-move PR per module.

PUB-056, PUB-058 and PUB-107 have reshaped `web/service.py`, `ai.py` and `managed_storage.py`: re-measure and set the limits at hardening. No static-file route exists today; the split adds one (the CSP's `'self'` already allows same-origin scripts).

## Related

- Source: full code review of 2026-12-05 at commit `636cb9a`. Paths are relative to `publisher_v2/src/publisher_v2/` unless they start at the repo root; line numbers are from that commit.
- PUB-056 (#274), PUB-058, PUB-059

## Change Log

- 2026-12-05 — The no-build-step frontend split is approved.
- 2026-12-05 — Added AC5 so absence checks do not go vacuous after the split; AC2 names a failing test; noted premise changes and the new static route.
