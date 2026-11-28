# Implementation Handoff: PUB-088 — Clear the Unblocked Dependency Advisories

**Hardened:** 2026-11-28
**Status:** Ready for implementation

## For Claude Code

### Test-first targets

| AC | Test file | Test name (exact function) |
|----|-----------|----------------------------|
| AC1 | `publisher_v2/tests/test_ci_security_gates.py` | `test_pub088_locked_versions_meet_advisory_floors` |
| AC2 | `publisher_v2/tests/test_ci_security_gates.py` | `test_pub088_pyproject_authlib_floor_covers_advisories` |
| AC3 | — | No pytest test. Count advisories per package in `pip-audit-report.json` from the PR's `security-scan-artifacts` upload and from one local run of the gate command; none may name the five packages. The job's red colour is not evidence. Record both counts in the summary |
| AC4 | existing suite, incl. `publisher_v2/tests/web/test_auth0.py` | No new test. The full suite and the e2e job must pass unchanged |
| AC5 | — | No pytest test. Run `uv sync --group dev`, then `PRE_COMMIT_HOME=$(mktemp -d) uv run pre-commit install-hooks`; record the exit code in the summary. A green CI `pre-commit` job is not evidence (cached envs) |
| AC6 | — | Process AC: the PR body carries no `Closes #N`; after merge, comment on Dependabot #336 |

**Red phase:** every package still below its floor at branch time must fail AC1 in red, and AC2
must fail while the floor is below 1.9.1. If Dependabot #336 merged first, some may already pass:
record which in the summary. AC1's test must parametrize, or otherwise report each package separately, so a failure
names the package that is below its floor.

**AC1 test shape:**
- Read `uv.lock` from the repo root with `tomllib`.
- Look up each `[[package]]` by `name`, and compare `packaging.version.Version(version)` against
  this floor table: authlib 1.9.1, joserfc 1.7.6, certifi 2026.10.18, filelock 4.2.1,
  virtualenv 21.14.10.
- A package missing from the lock fails the test; it does not skip.

**AC2 test shape:**
- Read `[project].dependencies` from `pyproject.toml` with `tomllib`.
- Find the `authlib` entry: parse each entry with `packaging.requirements.Requirement` and match on
  `packaging.utils.canonicalize_name`.
- Assert that the specifier set rejects 1.9.0, and that every `>=`, `==` or `~=` bound in it is
  ≥ 1.9.1.
- Do **not** assert that it accepts 1.9.1. A later floor raise (e.g. `>=1.9.5`) must keep the test
  green.

### Mock boundaries

| External service | Mock strategy | Existing fixture |
|-----------------|---------------|------------------|
| None | AC1 and AC2 read repository files only; no network, no mocks | — |
| Auth0 (AC4) | Already mocked by the existing tests in `test_auth0.py` | existing |

### Files likely touched

| Area | Files to modify | Files to create |
|-----|-----------------|-----------------|
| Dependencies | `pyproject.toml` (`authlib>=1.9.1`) **first**, then `uv.lock` (seven package blocks plus the authlib `requires-dist` line, ~50 lines; confirm with `uv lock --check`) | — |
| Tests | `publisher_v2/tests/test_ci_security_gates.py` | — |
| Docs | `docs_v2/roadmap/README.md` (status row) | `PUB-088_plan.yaml`, `PUB-088_summary.md` |

### Non-negotiables for this item

- [ ] **Lock via a current uv** (`uvx --from uv uv lock --upgrade-package …`). If the `uv.lock` diff
  is far above ~50 lines, stop and check the uv version. Never run a blanket `uv lock --upgrade`.
- [ ] **No ignore entries:** the PR merges with `security-scan` red on pillow (admin override if
  that check is required).
- [ ] **Preview mode:** N/A. No runtime code change.
- [ ] **Secrets:** N/A.
- [ ] **Auth:** authlib backs the Auth0 admin login. `test_auth0.py` must pass, and the summary
  records any behaviour change from the authlib 1.9 changelog.
- [ ] **Coverage:** unchanged; ≥85% overall still enforced.

### Claude Code command

```text
/implement docs_v2/roadmap/PUB-088_unblocked-dependency-advisories.md
```
