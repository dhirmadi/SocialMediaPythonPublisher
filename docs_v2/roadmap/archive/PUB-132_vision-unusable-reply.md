# PUB-132: Reject an Unusable Vision Reply Instead of Treating It as an Empty Analysis

| Field | Value |
|-------|-------|
| **ID** | PUB-132 |
| **Category** | AI |
| **Priority** | P2 |
| **Effort** | S |
| **Status** | Done |
| **Shipped date** | 2026-12-16 |
| **Dependencies** | — |

**Verified:** PR [#391](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/391), merge commit `00a3db1`; issue #388 closed. 2373 passed / 2 skipped in random order (seeds 2307333235, 1581004071), coverage 94% overall; ruff check + ruff format --check clean; mypy clean (see `PUB-132_summary.md`). Production v77 (2026-12-19) is built from a `main` that contains it. No delivery review record; archived 2026-12-19 from the merged PR.

## User Story

As the owner, I want a refused or empty vision reply to count as a failure, so that Analyze and the daily publish never write or post captions built from an analysis that says nothing.

## Problem

`VisionAnalyzerOpenAI._analyze_core` (`services/ai.py:660`) reads `message.content or "{}"` and never looks at `message.refusal` or `finish_reason`. A reply with no content parses as `{}` and becomes an `ImageAnalysis` with an empty `description` and `mood`. No error is raised, so the fallback pass never runs.

Reproduced on 2026-12-16 against `origin/main` with a scripted client (vision model `gpt-6-luna`):

| Reply | Result today |
|---|---|
| `refusal` set, content null | accepted, empty analysis |
| `finish_reason` `content_filter`, content null | accepted, empty analysis |
| `finish_reason` `length`, content empty | accepted, empty analysis |
| content `{}` | accepted, empty analysis |
| `{"description": null, "mood": null}` | accepted, `description` and `mood` are the string `"None"` |
| content `[]` or `null` | already raises (`AttributeError` wrapped as `openai_error`) |
| truncated JSON with `finish_reason` `length` | already raises `json_decode_error` after one same-size re-ask |

Effects:
- **Web Analyze** returns 200 and writes captions and a sidecar from nothing. With `force_refresh` it overwrites a good sidecar.
- **Publish** (`core/workflow.py:538-560`) generates captions from the empty analysis and posts them.
- **Metering.** Tokens of a vision call that ends in an error are never metered today. Once unusable replies raise, refused calls would also go unmetered.

A 50-image spike on gpt-6-luna on 2026-12-16 saw no such replies, so the frequency is unknown but not zero in principle.

## Desired Outcome

An unusable vision reply raises a categorised `AIServiceError`. The existing fallback pass then tries once more at the fallback size. If that also fails:
- web Analyze returns an error and writes nothing;
- publish fails and posts nothing, **except** when the operator supplied a caption for every target, in which case it publishes those captions without alt text or tags;
- the tokens of every failed call are still metered.

## Scope

**In scope:**
- `services/ai.py`: the reply guard in `_analyze_core`; null-safe `description` and `mood`; usage carried on the error and combined across the fallback in `analyze()`.
- `core/exceptions.py`: `VisionReplyError(AIServiceError)` with a `category`; an optional `usage` on `AIServiceError`.
- `core/workflow.py`: meter the failed vision usage; continue without an analysis when every publish target has an operator caption and the failure is a `VisionReplyError`.
- `web/service.py`: meter the failed vision usage, then re-raise.
- `publisher_v2/tests/caption_pipeline_fakes.py`: `FakeCompletion` gains `refusal` and `finish_reason`.

**Out of scope:**
- The catalog's own reply parsing (PUB-131). It classifies these replies itself.
- A dedicated HTTP status or message for an unusable reply. Web Analyze uses the existing generic 500 (`raise_for_service_error`).
- Continuing a publish with operator captions when vision fails for a transient reason (network, 5xx, timeout). That stays a failure, as today.
- Catching `AIServiceError` in the CLI (`app.py`). Unchanged: other vision failures already propagate the same way.
- Caption-stage replies (`generate*`). They already reject empty captions.

## Acceptance Criteria

Categories are exactly: `refusal`, `content_filter`, `length`, `empty_reply`, `empty_description`, `json_decode_error`.

### Reply guard (`services/ai.py`)

- **AC1** Given a vision reply whose `message.refusal` is a non-blank string, when `_analyze_core` runs, then it raises `VisionReplyError` with `category == "refusal"` after exactly one completion call (no same-size re-ask).
- **AC2** Given a vision reply with `finish_reason == "content_filter"`, when `_analyze_core` runs, then it raises `VisionReplyError` with `category == "content_filter"` after one call.
- **AC3** Given a vision reply with `finish_reason == "length"`, whatever its content (empty, truncated JSON or complete JSON), when `_analyze_core` runs, then it raises `VisionReplyError` with `category == "length"` after one call. This replaces the same-size re-ask for a length-truncated reply; a non-JSON reply with `finish_reason` `stop` keeps the PUB-051 AC8 re-ask.
- **AC4** Given a vision reply whose content is `None`, `""` or whitespace, with no refusal and `finish_reason` `stop`, when `_analyze_core` runs, then it raises `VisionReplyError` with `category == "empty_reply"` after one call.
- **AC5** Given a reply that parses as JSON but is not an object (`[]`, `null`, `"x"`), or an object whose `description` is missing, null, empty or whitespace, when `_analyze_core` runs, then it raises `VisionReplyError` with `category == "empty_description"` after one call.
- **AC6** Given a reply that is not JSON on both the first call and the PUB-051 AC8 re-ask, when `_analyze_core` runs, then it raises `VisionReplyError` with `category == "json_decode_error"` and the message `"Vision returned non-JSON response"` (unchanged), after exactly two calls.
- **AC7** Given a valid object with a non-blank `description` and `"mood": null`, when `_analyze_core` runs, then `analysis.mood == ""` (not `"None"`). Likewise a `description` of `"  d  "` becomes `"d"`.
- **AC8** Given a refusal whose text contains a sentinel string, when the analysis fails, then the sentinel appears neither in `str(exc)` nor in any captured log record. No error message from this guard contains the words "not found" (the web layer maps that text to 404).
- **AC9** Given each failing reply in AC1–AC6, when `_analyze_core` runs, then the `vision_analysis` log event has `ok=False` and `error_type` equal to the category.
- **AC10** Given a reply set with `finish_reason` absent and no `refusal` attribute (the shape existing test doubles use), when the content is a valid object with a description, then the analysis succeeds as before.

### Fallback and usage (`services/ai.py`)

- **AC11** Given fallback enabled, a primary reply that is refused (usage 300 tokens) and a fallback reply that is valid (usage 200), when `analyze()` runs, then it returns the fallback analysis and an `AIUsage` with `total_tokens == 500`.
- **AC12** Given fallback enabled and both passes refused (300 + 200 tokens), when `analyze()` runs, then it raises a `VisionReplyError` whose `usage.total_tokens == 500` and whose `category` is the fallback's (a refused primary with a `content_filter` fallback raises `content_filter`).
- **AC13** Given fallback disabled and a refused primary reply (300 tokens), when `analyze()` runs, then it raises `VisionReplyError` with `usage.total_tokens == 300`.
- **AC14** Given a primary reply refused (300 tokens) and a fallback that fails with a non-retryable `AIServiceError` carrying no usage, when `analyze()` runs, then the raised error's `usage.total_tokens == 300`.

### Web Analyze (`web/service.py`)

- **AC15** Given an Analyze request with `force_refresh=true` and vision refused on both passes, when the request runs, then the endpoint returns 500, no caption call is made, no sidecar is written, no caption draft is saved, and the response body contains no refusal text.
- **AC16** Given the case in AC15 with a usage meter, when the request runs, then the meter receives the failed vision usage (500 tokens) before the error is returned.

### Publish (`core/workflow.py`)

- **AC17** Given a publish with no caption override and vision refused on both passes, when `execute` runs, then it raises `AIServiceError`, no caption call is made, no publisher's `publish()` is called, no sidecar is written, and the failed vision usage is emitted to the usage meter.
- **AC18** Given a publish with `caption_overrides` covering every publish target (or a non-blank `caption_override`) and vision refused on both passes, when `execute` runs, then every target publishes its operator caption, `context` carries no `alt_text` and no `tags` (the context is `None`), the result is successful, a `vision_unusable_reply_publish_continues` warning is logged with `category=<category>` and without any reply text, and the failed vision usage (both passes) is emitted to the usage meter.
- **AC19** Given `caption_overrides` covering only some targets and vision refused on both passes, when `execute` runs, then it raises `AIServiceError` and nothing is published.
- **AC20** Given `caption_overrides` covering every target and vision failing with a plain `AIServiceError` (not a `VisionReplyError`, e.g. a non-retryable API error), when `execute` runs, then it raises and nothing is published (unchanged behaviour).
- **AC21** Given `execute(preview_mode=True)` and vision refused on both passes, when it runs, then it raises `AIServiceError` and no publisher, sidecar or state write happens.

- **AC23** Given `caption_override` set and vision refused on both passes, when `execute` runs with `preview_mode=True`, and separately with `dry_publish=True`, then it continues without an analysis and no publisher's `publish()` is called, no sidecar is written, no caption draft or history row is saved, and nothing is archived.

### Usage on other analysis failures (`services/ai.py`)

- **AC24** Given a reply with a non-blank `description` whose other fields cannot be built into an analysis (e.g. `"tags": 5`), when `_analyze_core` runs, then it raises `AIServiceError` whose `usage` holds that call's tokens.

### Issues

- **AC22** Given this item ships, when its implementing PR merges, then #388 is closed with `Closes #388` in the PR body.

## Implementation Notes

- Read `refusal` and `finish_reason` with `getattr(..., None)`: many test doubles build replies without them.
- Order of checks for each reply: refusal → content_filter → length → empty content → JSON parse (with the existing one re-ask on a non-JSON reply) → object with non-blank description. Only the non-JSON case is re-asked; every other category goes straight to the fallback pass.
- `VisionReplyError` is not retryable: `_is_retryable_ai_error` already returns False for an `AIServiceError` with no `__cause__`. Raise it without `from`, except the JSON case, which keeps `from exc` (a `JSONDecodeError` is not retryable either).
- `usage` is an optional attribute on `AIServiceError` (default `None`) so `analyze()` can attach the combined primary + fallback usage to whichever error it re-raises. In the success-after-fallback path, the primary error's usage is added to the returned usage.
- In the workflow, decide "every target has an operator caption" against `publish_targets` (the targets this run leases). Use the non-blank values only, as `overrides` already does.
- Error messages name only the category, for example `"Vision returned no usable analysis (refusal)"`.
- PUB-131 (in progress, `../SMPP-pub-131`) extracts `parse_vision_payload` from `_analyze_core` and hooks the same `analyze` call sites in `workflow.py` and `web/service.py`. Expect a merge conflict; keep these edits small and local.

## Risks

- **Analyze shows an error where it used to show empty captions.** Intended. The UI shows "Internal error (ref …)"; the log has the category.
- **A length-truncated reply skips the same-size re-ask.** The fallback pass sends a smaller image with the same completion budget, so it may truncate again. Acceptable: the re-ask at the same budget was equally likely to truncate.
- **An image the model always refuses can only be published with operator captions.** Intended; AC18 keeps that path open.

## Success Metrics

- No `vision_analysis` event with `ok=True` and an empty description in production logs after deploy.
- `vision_analysis` events with `error_type` in the new categories give the real frequency.

## Related

- #388: the bug this item fixes (closed here, AC22).
- PUB-131: image catalog; detects the same replies in its own batch parsing. Not changed here.
- PUB-041: vision fallback pass. PUB-051 AC8: the non-JSON re-ask, kept for `finish_reason` `stop`.
- PUB-081 (uncommitted, `../SMPP-pub081`): skips vision when every caption is supplied and the sidecar has tags. AC18 still applies when it cannot.
