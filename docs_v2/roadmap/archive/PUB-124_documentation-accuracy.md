# PUB-124: Documentation Matches the Code

| Field | Value |
|-------|-------|
| **ID** | PUB-124 |
| **Category** | Foundation |
| **Priority** | P1 |
| **Effort** | S |
| **Status** | Done |
| **Dependencies** | — |

## User Story

As a contributor or reporter, I want the project documents to be true, so that I and coding agents follow the right rules.

## Problem

- `CONTRIBUTING.md` states MIT (the project is GPL-3.0), links missing files and `ORIGINAL_OWNER`, and names flake8 and a 70% coverage bar.
- `SECURITY.md` has placeholder contacts and obsolete supported versions.
- `AGENTS.md`, `publisher_v2/AGENTS.md`, `.cursorrules` and `.github/DEVELOPMENT.md` describe removed INI config, the old auth model or tools not used.
- README layout and roadmap sections are stale; `verify_view_permissions` docstring states the wrong default.

## Desired Outcome

No document contradicts the code or the security rules.

## Scope

**In scope:**
- Rewrite CONTRIBUTING and SECURITY short and accurate; `SECURITY.md` points to GitHub private vulnerability reporting and gives no email address (owner decision)
- Reduce agent files to pointers to one source of truth, keeping the gate tables that `test_docs_commands.py` parses, or changing that test in the same PR
- README layout and roadmap
- A consistency test for the known failure terms
- Fix the docstring

**Out of scope:**
- Archived `docs_v1`
- Docs that depend on later refactors (stay with PUB-058, PUB-059)

## Acceptance Criteria

- AC1: Given the licence statements across the repo, then all say GPL-3.0-or-later
- AC2: Given every relative link in the root documents, then it resolves, asserted by a test in `test_docs_consistency.py` that runs in CI
- AC3: Given `test_docs_consistency.py`, then it finds no banned term (INI configuration, password login, flake8) outside an explicit allow-list of sentences
- AC4: Given `SECURITY.md`, then it points to GitHub private vulnerability reporting, which is enabled, and contains no email address
- AC5: The consistency test fails when a banned term is reintroduced
- AC6: Given each contradiction listed in Problem (licence, links, tooling and coverage bar, security contacts and versions, agent files, README layout and roadmap, `verify_view_permissions` docstring), then it is corrected or deleted

## Implementation Notes

PUB-056 already removed the Dropbox wording. PUB-125 updates any gate text it changes. Re-check the Problem list first: some lines were corrected since (#425, #460). `test_docs_consistency.py` does not exist yet.

A PR that rewords auth rules in agent files still gets a security audit.

Takes the AGENTS.md, SECURITY.md and README docs scope that was PUB-060's old AC6; the full contradiction list (PUB-060 AC9) and the ARCHITECTURE.md header and layering (PUB-060 AC10) stay there.

## Related

- Source: full code review of 2026-12-05 at commit `636cb9a`. Paths are relative to `publisher_v2/src/publisher_v2/` unless they start at the repo root; line numbers are from that commit.
- PUB-060

## Delivered

Checked against the files of 2027-01-02 before the work started. Tests: `publisher_v2/tests/test_docs_consistency.py`.

- CONTRIBUTING, SECURITY and `.cursorrules` are rewritten short; `.github/DEVELOPMENT.md` is a pointer.
- `.github/DOCUMENTATION_GUIDE.md` is deleted: it described folders that do not exist. `.claude/rules/docs.md` holds the
  rules for documents.
- Also corrected, not in the Problem list: the admin model in `.cursor/rules/`, `SECURITY_PRIVACY.md` and the security
  auditor's instructions, and the README, which still announced the deferred Bluesky and Mastodon publishers.
- `dotenv.v2.example` no longer offers an admin user name and password, which no code reads, or INI files.
- `SECURITY.md` no longer promises response times, a hall of fame or a bounty.
- `AGENTS.md` keeps its tables, because tests compare them with `CLAUDE.md`.

## Change Log

- 2027-01-02 — Done.
- 2026-12-05 — SECURITY.md points to GitHub private vulnerability reporting, no email (AC4). Security audit for auth-rule wording.
- 2026-12-05 — AC2 now requires the link check to run in CI.
- 2026-12-05 — Added AC6 so every listed contradiction has a criterion.
