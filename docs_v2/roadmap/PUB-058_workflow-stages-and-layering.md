# PUB-058: One Caption Path and Less Dead Code in the Workflow

| Field | Value |
|-------|-------|
| **ID** | PUB-058 |
| **Category** | Foundation |
| **Priority** | P2 |
| **Effort** | M |
| **Status** | In Progress (parts A and B merged 2027-01-01, part C in progress) |
| **Dependencies** | PUB-054, PUB-105 |

## User Story

As a platform maintainer, I want analyze, caption and sidecar to exist once and the code that never runs to be gone, so that a caption fix is made in one place.

## Problem

Checked against `main` `90872e4` on 2027-01-01:

- `core/workflow.py` `_execute` is 978 lines. Web publishing already goes through it. Analyze, caption and sidecar exist twice: in `_execute` and in `web/service.py` `_analyze_and_caption_impl` (286 lines), and the two have drifted (what happens when no caption comes back, the seed for voice examples, where the time limit starts).
- Code that never runs in production: image selection for a storage without content hashes, the single-platform caption+SD call with its `hasattr` probes, `db.get_engine`, `WorkflowResult.dropbox_url`, `ensure_max_width`.
- The old similarity gate (#82) writes a caption again when it is too close to an earlier one. In the production logs at hand (42 checks) it never fired: the highest score was 0.054 against a limit of 0.45. Choosing between three drafts (PUB-105) covers the same need.
- The live-run condition (not debug, not dry-publish, not preview) is written out ten times.

## Scope

**Part A: remove dead code (no change in what is published)**
- Delete the similarity gate and its second generation; keep the `caption_similarity` log line
- Delete `supports_content_hashing` and the selection branch behind it
- Delete the single-platform caption+SD call, its prompts and the probes; port `scripts/vision_token_benchmark.py` to the multi-platform call
- One `live` flag in `_execute`; drop the log guards that changed nothing
- Delete `db.get_engine`, `WorkflowResult.dropbox_url` and `ensure_max_width`

**Part B: tests only**
- Record what a run does today (ordered log events and client calls): happy path, preview, partial publish, retry after partial, expired lease, archive failure, cancel, sidecar reuse, operator captions, failures and time limits of the AI calls
- Record the same for web analyze, the second copy that part C merges
- Tests: `test_workflow_characterization.py`, `web/test_web_analyze_characterization.py`, recorder in `run_trace.py`

**Part C: one shared analyze, caption and sidecar step**
- Web and the workflow run the same step, `AiStage` in `core/ai_stage.py`; the branches that read the always-empty second value of `create_multi_caption_pair_from_analysis` go
- The value itself stays: removing it changes some 40 test lines and `caption_sample.py`, which also runs older versions of the code
- Owner decision 2027-01-01: web keeps its second, simpler caption request when no usable caption comes back
- Owner decision 2027-01-01: web analyze keeps the stored captions when it gets no usable new one (all rejected, or the call failed or timed out); the sidecar then stays as it is

**Dropped on 2027-01-01** (was in the earlier plan)
- Splitting the lease, send, archive and cleanup code into stages: it protects against double posts and works; split it only when a change there needs it
- Moving modules between layers, injected protocols and the 80-line limit: much change for no visible gain
- Merging the two analysis renderers and hashtag instructions: it changes prompts and needs paid comparison runs

**Out of scope:** removing `sd_caption_single_call_enabled`, `sd_caption_system_prompt` and `sd_caption_role_prompt` from the configuration contract (PUB-057). They stay accepted and have no effect.

## Acceptance Criteria

Part A
- AC1: Given a caption close to an earlier one, when captions are written, then there is one generation per candidate, and one `caption_similarity` line (`platform`, `max_similarity`, `history_size`) is logged per returned caption, with or without history
- AC2: Given `src` and `scripts`, when they are searched, then `CAPTION_SIMILARITY_THRESHOLD`, `_apply_similarity_gate`, `diversity_clause`, `excluded_directives`, `supports_content_hashing`, `generate_with_sd`, `create_caption_pair_from_analysis` and any `hasattr` probe on the AI service or generator are absent
- AC3: Given `core/workflow.py`, when it is read, then the live-run condition is written once
- AC4: Given part A ships, when its pull request merges, then [#193](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/193) and [#284](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/284) are closed with `Closes #N` in the PR body

Part B
- AC5: Given the scenarios in the scope, when the tests run on `main`, then each asserts the ordered log events and client calls, and no production file changes

Part C
- AC6: Given the web analyze path and a workflow run, when each analyzes and captions an image, then both run the same step and the tests of part B pass without edits, except for differences listed in the PR
- AC7: Given part C ships, when its pull request merges, then [#280](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/280) is closed with `Closes #280`, and the PR body names what was dropped (the prompt merge) or moved to PUB-057 (the flag)

## Implementation Notes

Differences between the two callers that the tests record. Part C settled the second row (before, Regenerate lost the stored captions) and kept the others:

| | Workflow run | Web analyze |
|---|---|---|
| No usable caption, or the caption call fails or runs out of time | No second request | Asks once for one plain caption |
| No usable caption: the sidecar | Not written, stored captions stay | Stored captions stay; without any, or with a sidecar that has none, it is written without captions |
| Caption with an unlisted link or @mention | Rejected, nobody sees it first | Kept, the operator reviews it |
| Time limit of the AI stage starts | At vision | Before the image download |
| Primary caption | First platform | Email first |
| Voice examples picked by | Content hash, else SHA-256 | SHA-256 of the image bytes, or the filename when vision gets a link |
| Catalog hook | Straight after vision | Last, with `sidecar_written` |
| Image SHA-256 in the sidecar and on drafts | Yes | No |
| Caption history cannot be read | Warning in the log | Debug line only |
| Log events | `vision_analysis_start`, `caption_generated`, ... | Own names with `web_`, and fewer |

- #193 asked for a TF-IDF selector and at most two calls; PUB-102 and PUB-105 replaced those criteria. Part A only removes what PUB-105 made unnecessary.
- `CaptionGeneratorOpenAI.generate` and its prompt helpers stay: the web fallback uses them.
- Log event names stay as they are, except `caption_similarity_regen_failed` and `sd_caption_path_failed`, which go with the code that wrote them, and the `regenerated` field of `caption_similarity`.

## Related

- [#291](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/291) (review that found the dead code), closed [#207](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/207) and [#208](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/208) (stages and layering)

## Change Log

- 2027-01-01: Part B merged (#456). Part C: one shared step, Regenerate keeps stored captions.
- 2027-01-01: Part A shipped (#455). Part B also covers web analyze.
- 2027-01-01: Checked against the code and rewritten as three small parts; stage split, layering and prompt merge dropped. The earlier text is in the git history.
