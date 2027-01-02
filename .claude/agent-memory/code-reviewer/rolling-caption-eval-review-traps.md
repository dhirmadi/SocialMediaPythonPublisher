---
name: rolling-caption-eval-review-traps
description: PUB-102 rolling eval - asyncio.run per pass reuses AsyncOpenAI pool (Event loop is closed), raw vs format_caption history, handling regex flags craft lines
metadata:
  type: project
---

PUB-102 review (2026-12-03, scripts/caption_eval.py --rolling/--score):

- **One `asyncio.run` per pass with one shared AsyncOpenAI client**: verified with a local
  ThreadingHTTPServer + AsyncOpenAI(base_url=127.0.0.1) - call in loop 2 raises APIConnectionError
  (cause RuntimeError "Event loop is closed") from the stale keep-alive connection; loop 3 works.
  In the harness tenacity retries it (1s), so it "works" but burns a retry per pass boundary. Fix:
  one asyncio.run over all passes. Check any script that loops asyncio.run around a cached client.
- Production feeds caption history as `format_caption(platform, text, smart_hashtags)` output
  (workflow `_published_captions`); harnesses feed raw generator captions. Email path differs
  (hashtags stripped, ASCII sanitize, curly quotes gone).
- Tests fake `build_service` and explode `build_generator`, so the `model_copy(update=overrides)`
  seam is untested; `tenant_persona` / role checks compare to schema defaults, and production
  `config/source.py` skips empty prompts (truthiness) while `is not None` overrides do not.
- PHOTOGRAPHER_HANDLING_RE `i (adjust|pull|lay|position|touch|guide)` and `my hands` flag craft
  lines ("I adjusted the lamp"); misses "posed her", "placed her", "had her", "I'd tied", "tying".
  VIEWER_FANTASY_RE misses curly `you’d`, "you could", "if you"; CONTENT_ANGLES has
  `direct_address`, so viewer address is partly by design.

**How to apply:** on later eval-harness diffs, check loop/client lifetime, history text shape vs
production, and probe lexicon regexes with craft and contraction sentences. See
[[caption-eval-harness-review-traps]], [[mutation-check-review-technique]].
