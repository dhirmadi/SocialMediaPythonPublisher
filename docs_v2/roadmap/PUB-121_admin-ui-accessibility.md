# PUB-121: Admin UI Meets WCAG 2.2 AA

| Field | Value |
|-------|-------|
| **ID** | PUB-121 |
| **Category** | Web UI |
| **Priority** | P2 |
| **Effort** | M |
| **Status** | Proposal |
| **Dependencies** | PUB-120 (Done); PUB-128 frontend split |

## User Story

As an admin using a keyboard or screen reader, I want every action reachable and announced, so that I can run the app without a mouse or sight.

## Problem

Grid thumbnails are click-only `div`s; the upload control cannot be focused; modals lack dialog semantics, focus management and Escape; the status line and toasts have no live region; search, sort and voice inputs lack labels; `<`, `>` and the upload icon lack accessible names; toast contrast is about 3.7:1. No screen-reader test has been run yet.

## Desired Outcome

No WCAG 2.2 AA violation in the audited flows, enforced in CI.

## Scope

**In scope:**
- Real buttons for thumbnails; native `<dialog>`; focusable upload
- Live regions, labels, accessible names
- Contrast fixes
- Automated axe check in the e2e job
- One manual keyboard and screen-reader pass, recorded

**Out of scope:**
- AAA criteria
- Redesign

## Acceptance Criteria

- AC1: Given keyboard only, then login-to-publish, curate, upload and bulk delete can all be completed
- AC2: Given a dialog is open, then focus is inside it, Escape closes it and focus returns
- AC3: Given a publish result, then it is announced through a live region
- AC4: Given the automated check on the main views, then it reports zero serious or critical violations
- AC5: All text meets 4.5:1 contrast

## Implementation Notes

Adding an axe package is a new dev dependency and needs approval.

## Related

- Source: full code review of 2026-12-05 at commit `636cb9a`. Paths are relative to `publisher_v2/src/publisher_v2/` unless they start at the repo root; line numbers are from that commit.
- PUB-085, PUB-120

## Change Log

- 2026-12-05 — Added the PUB-128 frontend split as a dependency.
