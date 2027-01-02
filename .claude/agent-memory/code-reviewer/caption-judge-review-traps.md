---
name: caption-judge-review-traps
description: PUB-103 caption judge - new OpenAI service classes must wrap SDK errors in AIServiceError or harness withheld-error path is bypassed; fakes raise AIServiceError so tests miss it
metadata:
  type: project
---

PUB-103 review (2026-12-03, services/caption_judge.py + caption_eval.py --calibrate/--judge):

- **CaptionJudge.score let openai.* exceptions propagate unwrapped.** Every production AI class in
  services/ai.py wraps `except Exception` into AIServiceError; the harness `_run_judge` catches only
  AIServiceError, so a real AuthenticationError/timeout tracebacks with OpenAI's masked key instead
  of the AC4 withheld message. Tests miss it because the fake judge raises AIServiceError directly.
  Probe: CaptionJudge with a client whose create raises openai.AuthenticationError, call _run_judge.
- build_judge kept SDK default max_retries=2 while ai.py clients use max_retries=0 + tenacity (#84).
- Fixture synthetic check: `git grep -F` each caption, and grep the main checkout's gitignored
  build/judged (real judged set lives there) read-only for the same strings.

**How to apply:** for any new class calling an injected OpenAI client, check exception wrapping and
that a harness test uses a real openai exception type, not a pre-wrapped AIServiceError.
See [[rolling-caption-eval-review-traps]], [[caption-eval-harness-review-traps]].
