---
name: best-of-n-caption-review-traps
description: PUB-105 best-of-n captions - AsyncRateLimiter is 3s min-interval (not a bucket) so n=3 + judges = 27s of sleeps before latency, past Heroku H12 on sync web Analyze; conftest pin pre-populates static cache
metadata:
  type: project
---

PUB-105 review (2026-12-04, AIService best-of-n + judge gate):

- **AsyncRateLimiter spaces every acquire 60/rate s apart (3s at 20/min); it has no burst.** Concurrency
  via asyncio.gather buys nothing. n=3 with 2 platforms = 3 gens + 6 judge acquires = 27.0s measured
  with zero model latency (n=1: 3.0s). Web Analyze is synchronous in the request; Heroku H12 is 30s;
  ai_stage_timeout is 150s, so the deadline does not catch it. Probe: scratch script with
  caption_pipeline_fakes + RuntimeSettings(ai_rate_per_minute=20) + fake judge, time the call.
- conftest `_single_caption_candidate` calls get_static_config() at setup, so the cache is no longer
  empty at test start; tests that setenv PV2_STATIC_CONFIG_DIR without cache_clear get the default.
- caption_eval build_service uses production AIService: shipped YAML 3 makes nightly eval best-of-3
  and its --judge metric is biased by selection on the same judge.
- Judge calls emit no AIUsage, so usage metering misses them.

**How to apply:** any change adding OpenAI calls per request: count limiter acquires x 60/rate and
compare to the 30s H12 window for web paths. See [[caption-judge-review-traps]].

Round 2 (2026-12-04): AC7 (rate 120), AC8 (candidate_failed, judge-build failure = pass), AC9
(score_with_usage) all landed; 6 source mutants in _select_candidate all killed. Mutation recipe that
works here: rsync worktree minus .venv/.git to scratchpad, run the worktree's .venv/bin/python -m
pytest from the copy (pyproject pythonpath resolves to the copy's src). Residual nit: a candidate that
raises after its first generation (in the #82 regen) loses that generation's usage (pre-existing at n=1).
