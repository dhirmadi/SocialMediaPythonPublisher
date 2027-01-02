---
name: log-formatter-review-traps
description: PUB-113 log formatter - shell deny list blocks env var names in commands, mutation survivors, pattern bounds, red/pin of guard tests
metadata:
  type: project
---

- Auto-mode deny list matches substrings of the whole command: putting the web session env var
  name (even `NAME=x` before pytest) gets the call denied. The root conftest already sets it; drop it.
- Guard tests: the scanner lives in the test file, so "red" for new FLAGGED ids cannot be shown by
  running new tests on base source. Prove them by mutating the scanner in a scratch copy instead.
- Survivors seen (2026-12-21): `__suppress_context__` check, cycle guard, access-mode gating
  (5-tuple cut applied without `access=True`), `color_message` pop (tests run colours off),
  stack_info path, double-wrap idempotency (only isinstance checked), `raiseExceptions=False`,
  KeyboardInterrupt default hook, `sanitize()` inside `sanitize_publisher_error`. Behaviour probed by
  hand was correct for all of them.
- Recipe: rsync worktree (no .git/.venv) to scratchpad, a python script that str-replaces one hunk,
  runs `<worktree>/.venv/bin/python -m pytest -p no:randomly -p no:cacheprovider --no-cov <files>`,
  restores. 40 mutants in ~2 min.

- Fix round (same day): bound raised to 12 segments, `token` stem, a lookahead that keeps existing
  `[..._REDACTED]` markers (pinned by old test_logging_sanitization tests). Equivalent mutants: dropping
  `Security-Token` from the X-Amz pattern (the generic `token` stem still masks it) and dropping the
  `\b` after the stem (the `[:=]` that must follow already bounds it).
- Removing the cycle guard makes the cycle test hang, not fail (no pytest-timeout installed): set a
  subprocess timeout in mutation scripts and count a hang as killed.

See [[mutation-check-review-technique]], [[failure-log-guard-review-traps]].
