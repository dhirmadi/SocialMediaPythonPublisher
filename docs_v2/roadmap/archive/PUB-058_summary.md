# PUB-058 — One caption path and less dead code: Implementation Summary

**Status:** Part A #455 (`f9d983b`, production v99), part B #456 (`3b8ad18`, tests only), part C #457 (`ce5d6dc`, production v100)
**Date:** 2027-01-02

## What Changed
- **Part A:** the similarity gate, the single-platform caption+SD call, the selection branch for storage without content hashes and other code that never ran are gone. `core/workflow.py` has one `live` flag.
- **Part B:** tests record the ordered log events and client calls of a publish run and of web analyze: `test_workflow_characterization.py`, `web/test_web_analyze_characterization.py`, recorder in `run_trace.py`.
- **Part C:** `core/ai_stage.py` (`AiStage`) holds analyze, caption and sidecar once; `core/workflow.py` and `web/service.py` both use it. Tests: `test_pub058c_one_ai_stage.py`.

## Visible Change
Regenerate without a usable new caption keeps the stored captions. Before, they were lost.

## Quality Gates (part C)
- Format, lint, type check: clean
- Tests: 4691 passed; 123 browser tests passed
- Coverage: 95% overall

## Subagent Verdicts (part C)
- `code-reviewer`: PASS WITH NITS; the nits are fixed
- `security-auditor`: PASS

## Linked Issues
- #193 and #284, closed by #455
- #280, closed by #457

## Notes
- `create_multi_caption_pair_from_analysis` still returns its always-empty second value; removing it would change many tests and a script that also runs older code.
- Staging: Analyze and Regenerate worked on one photo. Keeping the stored captions could not be triggered there; only the tests cover it.
- The `sd_caption_*` settings stay accepted without effect until PUB-057.
