---
name: failure-log-guard-review-traps
description: Failure-log describe_error guard review (PUB-135) - red-run recipe without touching .git, regex \d unicode nit, AST guard blind spots
metadata:
  type: project
---

- Red-evidence recipe that does not touch `.git`: `git archive <base> publisher_v2 pyproject.toml | tar -x -C <scratch>`, copy the new untracked tests in, run `<worktree>/.venv/bin/python -m pytest -p no:randomly --no-cov <files>` from the scratch dir. Pins pass, reds fail, guard report lists the sites.
- `safe_error_code` regex `\d{3}` matches Unicode digits in a str pattern (no re.ASCII); spec-literal, harmless, nit only.
- AST guard (`test_failure_log_guard.py`) blind spots not in the spec's known-limits list: closures defined inside an `except` (nested FunctionDef scanned without the handler name), class-body statements, `from traceback import format_exc`. None exist in src as of 2026-12-19.

**How to apply:** for later edits to the guard, re-run the closure/import-from scan and the red recipe; see [[mutation-check-review-technique]].
