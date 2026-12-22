# PUB-095: Request Shape for Reasoning Models (gpt-6-luna)

| Field | Value |
|-------|-------|
| **ID** | PUB-095 |
| **Category** | AI |
| **Priority** | P0 (deadline 2027-01-14) |
| **Effort** | S |
| **Status** | Done |
| **Shipped date** | 2026-11-29 |
| **Issue** | [#359](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/359) |
| **Dependencies** | none. Orchestrator side: dhirmadi/platform-orchestrator#270 |

**Verified:** PR [#360](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/360), merge commit `4633258`; issue #359 closed. 2175 passed / 2 skipped, coverage 93.98% overall; ruff check clean; mypy clean (PR body). Production v77 (2026-12-19) is built from a `main` that contains it. No summary file or delivery review record; archived 2026-12-19 from the merged PR.

## User Story

As the owner, I want captions to keep working after OpenAI retires `gpt-4o-mini`, so that my posts
keep going out after 2027-01-14 without me noticing the model change.

## Problem

OpenAI shuts down `gpt-4o-mini`, `gpt-4o`, `gpt-4.1` and `gpt-4.1-mini` in the API on 2027-01-14
(deprecations page, notice 2026-10-14). The named replacement, `gpt-6-luna`, is a reasoning model.
Production uses `gpt-4o-mini` for vision and caption, set platform-wide by the orchestrator
(`PLATFORM_AI_VISION_MODEL` / `PLATFORM_AI_CAPTION_MODEL`).

Every OpenAI call in `services/ai.py` uses a request shape that `gpt-6-luna` rejects. Measured live on
2026-11-29 (tenant `fetlife`, read-only one-off dyno):

| Request to `gpt-6-luna` | Result |
|---|---|
| Today's code, model name swapped | `400 Unsupported parameter: 'max_tokens' ... Use 'max_completion_tokens' instead.` |
| `reasoning_effort="low"` with `temperature`, `frequency_penalty`, `presence_penalty` | `400` for each |
| `reasoning_effort="none"` with `frequency_penalty` / `presence_penalty` | `500` server error |
| `reasoning_effort="none"`, `temperature=0.9`, `response_format=json_object` | OK |
| Vision, `reasoning_effort="low"`, no `temperature` | OK |

A five-image comparison picked **setup 4**: luna vision at effort `low`, luna caption at effort `none`.
It was cheaper per post ($0.00072 against $0.00105), as fast for captions (1.6 s against 1.8 s), and
named visible detail where `gpt-4o-mini` wrote generic prose. All email captions stayed under 240.

Call sites, all in `publisher_v2/src/publisher_v2/services/ai.py`:
`VisionAnalyzerOpenAI._create_vision_completion`, `CaptionGeneratorOpenAI.generate`,
`CaptionGeneratorOpenAI.generate_with_sd`, `CaptionGeneratorOpenAI._condense_caption`,
`CaptionGeneratorOpenAI.generate_multi`.

## Desired Outcome

One pure function adapts a request for reasoning models just before it is sent. Non-reasoning models
keep today's request byte for byte.

For a model whose id starts with `gpt-5`, `gpt-6`, `o1`, `o3` or `o4`:

1. `max_tokens` becomes `max_completion_tokens`.
2. `reasoning_effort` is `low` for vision. For caption calls (generate, generate_with_sd, condense,
   generate_multi) it is `none` when the model accepts it (`gpt-6-luna`, `gpt-6-sol`, `gpt-6.1-terra`
   per OpenAI's GPT-6 guide) and `low` otherwise.
3. `frequency_penalty` and `presence_penalty` are never sent.
4. `temperature` is sent only at effort `none`.
5. At effort `low`, the token cap gains `REASONING_TOKEN_HEADROOM` (2048) for reasoning tokens
   (measured 210–450 on luna). Calls without a cap stay without one.

## Acceptance Criteria

| # | Criterion | Test-first |
|---|---|---|
| AC1 | Vision on `gpt-6-luna` sends `reasoning_effort="low"`, `max_completion_tokens = vision_max_completion_tokens + 2048`, `response_format` json_object, and no `max_tokens` or `temperature` | red |
| AC2 | `generate_multi` on `gpt-6-luna` sends `reasoning_effort="none"`, the same `temperature` as today, `max_completion_tokens = _multi_call_max_tokens(specs)`, and no `max_tokens`, `frequency_penalty` or `presence_penalty` | red |
| AC3 | `generate` (email) on `gpt-6-luna` sends `reasoning_effort="none"`, `max_completion_tokens=80`, today's temperature, no `presence_penalty`, no `max_tokens` | red |
| AC4 | `generate_with_sd` applies the rules to `sd_caption_model` (luna: effort `none`, `max_completion_tokens=256`, no penalty) | red |
| AC5 | The condense pass on `gpt-6-luna` sends `reasoning_effort="none"`, `max_completion_tokens=80`, `temperature=0.3`, no `max_tokens` | red |
| AC6 | A reasoning model without `none` support (`gpt-6.1-sol`, `o3`) gets caption effort `low`, no `temperature`, no penalties, and the cap plus 2048 | red |
| AC7 | `gpt-4o-mini` requests are unchanged: `temperature`, penalties and `max_tokens` as today, no `reasoning_effort`, no `max_completion_tokens` | pin |
| AC8 | Prefix detection: `gpt-5`, `gpt-6-luna`, `gpt-6.1-sol`, `o1-mini`, `o3`, `o4-mini` are reasoning; `gpt-4o-mini`, `gpt-4.1`, `gpt-4o` and `-chat` aliases (`gpt-5-chat-latest`) are not | red |
| AC9 | Quality gates green: ruff check + format, mypy, full pytest, coverage ≥85% | n/a |

Live verification (not a code gate), done 2026-11-30 before merge: the branch's `ai.py` was copied
into an ephemeral one-off dyno of `fetlife-production-org` (slug `ai.py` md5 equal to `origin/main`),
and two random images went through `analyze` + `create_multi_caption_pair_from_analysis` for the
live tenant with the models swapped in memory. `gpt-4o-mini` unchanged; `gpt-6-luna` (setup 4)
produced analysis, SD caption and both platform captions, email 203 and 237 characters. Read-only:
no publish, no sidecar, no history write.

## Out of Scope

- The model switch: that is orchestrator env, after this ships to production (orchestrator #270).
- Config knobs for effort or headroom: fixed per stage in code.
- The Responses API.

## Rollout

1. Merge and promote to `fetlife-production-org`. No behaviour change while the model is `gpt-4o-mini`.
2. Orchestrator allows `gpt-6*` ids and switches `PLATFORM_AI_VISION_MODEL` / `PLATFORM_AI_CAPTION_MODEL`
   to `gpt-6-luna` (#270).

## Considered and Cut

- **Effort as orchestrator-projected config.** Adds a contract field on both sides for a value we want
  fixed. Cut.
- **Switching all models to `max_completion_tokens`.** OpenAI accepts it for `gpt-4o-mini` too, but it
  would change today's requests and their tests for no gain before the switch. Cut.
- **Retry-on-400 parameter stripping.** The penalty case returns 500, not 400, so a retry loop would
  not find it. Cut in favour of explicit rules.
