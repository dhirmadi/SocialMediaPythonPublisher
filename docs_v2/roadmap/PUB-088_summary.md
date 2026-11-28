# PUB-088 — Clear the Unblocked Dependency Advisories: Implementation Summary

**Status:** Implementation Complete
**Date:** 2026-11-28
**PR:** #339

## Files Changed

- `pyproject.toml`: the authlib floor goes from `>=1.6.5` to `>=1.9.1`.
- `uv.lock`: 45 changed lines, still `revision = 3`.

  | Package | Before | After |
  |---|---|---|
  | authlib | 1.8.0 | 1.9.10 |
  | joserfc | 1.7.5 | 1.8.0 |
  | certifi | 2025.11.12 | 2026.11.20 |
  | filelock | 3.32.7 | 4.3.2 |
  | virtualenv | 21.13.0 | 21.15.14 |
  | distlib (side bump) | 0.4.0 | 0.4.4 |
  | packaging (side bump) | 25.0 | 26.4 |

  The authlib `requires-dist` line also changed. virtualenv 21.15 now depends on packaging, which
  was already in the lock.
- `publisher_v2/tests/test_ci_security_gates.py`: two new tests (AC1, AC2). No existing test
  changed.
- `docs_v2/roadmap/PUB-088_plan.yaml`, `PUB-088_summary.md`: the plan and this summary.
- The spec status and the `README.md` row are set to In Progress.
- `.claude/agent-memory/code-reviewer/`: the reviewer's note on uv-lock review traps.

No file under `publisher_v2/src` changed. No entry was added to `.github/pip-audit-ignore.toml`.

## Acceptance Criteria

- [x] **AC1:** `uv.lock` meets all five advisory floors. Test:
  `test_pub088_locked_versions_meet_advisory_floors`, parametrized per package. All 5 cases failed
  in red and pass now.
- [x] **AC2:** the authlib requirement rejects 1.9.0, and every lower bound is ≥ 1.9.1. Test:
  `test_pub088_pyproject_authlib_floor_covers_advisories`.
- [x] **AC3:** the gate reports no advisory for the five packages.
  - Local run (pip-audit 2.10.1, the gate's exact command): `{'pillow': 42}`.
  - CI `security-scan-artifacts` → `pip-audit-report.json` on PR #339: `{'pillow': 42}`.
  - No advisory for any other package appeared. The job stays red on pillow until PUB-089.
- [x] **AC4:** the full suite passes (2101 passed, 2 skipped, seed 3182967660), and so does
  `web/test_auth0.py` (11 passed).
  - The e2e job passed on rerun. Its first run failed on
    `test_enqueuing_clears_finished_queue_entries` ("Locator expected to be hidden"). That is a
    pre-existing flake: the same test failed on `main` and on the docs-only branch of #338 the same
    day, and on a Dependabot branch on 2026-11-16.
- [x] **AC5:** `uv sync --group dev`, then
  `PRE_COMMIT_HOME=<fresh mktemp dir> uv run pre-commit install-hooks`, exits 0.
- [ ] **AC6:** a process step, done at merge. The PR body carries no `Closes #N`. After merge,
  comment on Dependabot #336 that its authlib bump is covered.

## Test Results

```text
pytest (random order, seed 3182967660): 2101 passed, 2 skipped, 27 deselected
test_ci_security_gates.py -k pub088: 6 passed
web/test_auth0.py: 11 passed
```

## Quality Gates

- Format: ✅ (250 files already formatted)
- Lint: ✅
- Type check: ✅ (no issues in 63 source files)
- Tests: 2101 passed, 0 failed
- Coverage: 93.59% overall (gate 85%)
- `uv lock --check`: ✅ (uv 0.11.0 and 0.13.10)

## Subagent Verdicts

- **`code-reviewer`: PASS WITH NITS.**
  - It reran every gate.
  - It confirmed the tests fail against the old lock, that a missing package fails rather than
    skips, and that AC2 accepts later floor raises.
  - Nit: AC2 also requires a `>=`, `==` or `~=` bound, so a bare `>1.9.0` would fail. That is
    stricter than the handoff but consistent with AC2's "lower bound" wording, so it was kept.
- **`security-auditor`: PASS.**
  - It diffed authlib 1.9.10 against 1.8.0 and joserfc 1.8.0 against 1.7.5.
  - `starlette_client` is byte-identical.
  - Nonce validation is now always enforced; the `nonce_supported` escape hatch was removed. That
    tightens checks.
  - A token response that is not a JSON object now raises, and the error lands in `auth.py`'s
    fail-closed handler.
  - A probe against the real library behaved identically on 1.8.0 and 1.9.10 for: PKCE S256,
    state replay, wrong or missing nonce, wrong aud or iss, and `alg=none`.

## Linked Issues

- None closed. No issue tracked the red gate.
- #204 is owned by PUB-078 and is not closed here.

## Notes

- **Lock written with uv 0.11.0, not the latest.** uv 0.13.10 resolved the same packages but
  rewrote the lock from `revision = 3` to `revision = 5`.
  - The Heroku Python buildpack builds from `uv.lock` (the repo has no `requirements.txt`) with its
    own pinned uv. The current revision-3 lock is known to deploy, so the format was kept.
  - CI's unpinned latest uv reads revision 3 under `uv sync --locked`.
  - Follow-up worth an item: pin the uv version used for locking (in `.github/actions/setup` and/or
    `required-version`), so CI, Heroku and local machines don't drift.
- **filelock 3 → 4 and packaging 25 → 26 are major bumps.** filelock is dev-only and not imported
  by `publisher_v2/src`. The full suite passes with both.
- **Follow-up (security-auditor warning, non-blocking):**
  - `test_auth0.py` mocks the whole OAuth client, so CI cannot catch an authlib regression in
    PKCE, nonce, state or id_token validation.
  - A small integration test using the real `OAuth().register(...)` with `auth.py`'s kwargs,
    inline JWKS and a stubbed token fetch would make future authlib bumps verifiable.
  - authlib 1.9 also warns that its httpx integration is deprecated in favour of httpx2.
- **Post-deploy check:** one live Auth0 admin sign-in.
