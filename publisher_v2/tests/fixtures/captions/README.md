# Caption evaluation fixtures (PUB-049)

Everything in this directory is **synthetic test data written for the caption
evaluation harness**, except `snapshot.json` and `baseline_runs/` (see below).
None of the synthetic files is production output, and none of it is the literal
text from the owner's caption review — that text is not stored anywhere
retrievable. Do not cite them as evidence of what the model actually produced on
any date.

## `clone_set.json` (AC1)

Six captions **constructed** to reproduce the clone shape the owner flagged.
The construction rule, verbatim:

1. **Identical opener** — every caption starts with the same three words,
   `There is something`.
2. **Identical closer** — every caption ends with the same one-line closing
   sentence, `Stay a while.`
3. **Low word-count spread** — the six captions run 50–55 words, a spread of
   9.6% of the mean, i.e. under the 15% bar AC1 asks for.
4. **Disjoint middles** — the body of each caption uses deliberately different
   vocabulary, so that word-trigram overlap stays at the floor forced by rules
   1 and 2 (three shared trigrams per pair: `there is something`,
   `is something about`, `stay a while`).
5. **One tell per caption** — each caption carries at least one stock
   AI-caption phrase, so the tells lexicon has something to find. The phrases
   used are: the shared `there is something about` opener, plus `isn't just`,
   `in a world where`, `a testament to`, `let's be honest`, and `whether
   you're`. The default lexicon in `utils/caption_metrics.py` must cover these,
   or AC1's test fails.

Why this matters: rules 1–4 together are exactly the case
`trigram_jaccard` cannot see. Measured with the existing implementation, the
**maximum pairwise `trigram_jaccard` across all fifteen pairs is 0.0323** —
under the 0.04 ceiling the spec's Problem section records — while any editor
would call these six captions clones. That gap is what AC1 asserts.

## `analyses/*.json` (AC2, AC3, AC5)

Twenty `ImageAnalysis` field dumps (fields only, no image bytes), matching the
dataclass in `publisher_v2/src/publisher_v2/core/models.py`. `description`,
`tags` and `mood` are varied on purpose so the snapshot generated from them is
not itself a clone set.

## `history/*.json` (AC2, AC3, AC5)

One file per platform, each holding the "last 30 published captions" the
harness scores a new caption against. Synthesised from a varied pool of
sentences; not production history. There are two, `email` and `telegram`: the
platforms that have their own entry in the static caption registry. The
`instagram` file was deleted in PUB-134, a platform PUB-089 removed.

## `tenant_example.json` (PUB-102)

A synthetic tenant file for `scripts/caption_eval.py --rolling`: an obviously
fictional example photographer's `system_prompt` and `role_prompt`, six
`Example voice line ...` entries as the `voice_profile`, and a few
`voice_profile_tags`. It is the default when `--rolling` runs without
`--tenant`, so the mode and its tests work without a real persona. It holds no
production text. A real tenant file must never be committed here (the
repository is public): keep it under `build/` or outside the checkout.

## `judged_example.json` (PUB-103)

A synthetic judged set in the `--calibrate` file format: eight items, two per
analysis for `a01`-`a04` (analyses copied from `analyses/`), one caption per arm
(`old`, `new`), each with an invented 1-5 `owner_score`. The captions and
scores were written for the test; they are not production captions and not the
owner's scores. The real judged set, the owner's scores and the tenant persona
are never committed (the repository is public).

## `snapshot.json`, `baseline_runs/` and `caption_eval_thresholds.json`

**Live model output, not hand-written fixtures.** The current baseline was
taken on 2026-12-18 (PUB-134 Phase B). It replaced the PUB-080 baseline, which
is described at the end of this section.

### The current baseline

| | |
|---|---|
| Runs | `baseline_runs/run1.json` to `run20.json`: twenty `--nightly` runs of the Caption Eval Nightly workflow |
| Commit | `main` at `8d1ba34` |
| When | 2026-12-18, 13:22 to 14:34 UTC, one run at a time |
| Caption model | `gpt-6-luna` |
| Vision / judge model | `gpt-6-luna` (the nightly analyses no image; this model judges the best-of-three drafts) |
| Platforms | `email`, `telegram` (40 captions per run) |

Each run records its models in its own top-level `caption_model` and
`vision_model` keys. The workflow passes no model, so these are the publisher's
built-in defaults (PUB-129).

Actions run ids, in order `run1` to `run20`: 50304101287, 50304798050,
50305491439, 50306474117, 50306945489, 50307428277, 50308103714, 50308626043,
50309102863, 50309685280, 50310524514, 50311328470, 50311894392, 50312552210,
50313506986, 50314219485, 50314991655, 50315556583, 50316134014, 50316711948.
Every run generated all 40 captions; none was discarded or retried.

- `snapshot.json`: a copy of `run20.json` at the time of the re-baseline. The
  nightly does not change it: each run uploads its own `snapshot.json` in the
  `caption-eval-report` artifact. To refresh this file, copy it by hand from an
  artifact and open an ordinary pull request; the baseline runs stay put.
- `caption_eval_thresholds.json`: nine bars **derived** from all twenty runs, one
  bar **fixed by hand**.
  - Derived: the worst score across the runs (highest for a "max" metric,
    lowest for a "min" metric) with the PUB-049 10% margin, so every baseline
    run passes. Identical runs vary far more than 10% (see the ranges below),
    which is why the bars do not come from one run or from the mean.
  - Fixed by hand: `closing_question_share` is `{"direction": "max", "value":
    0.5}` (PUB-094). Deriving it from these runs gives 0.01, because no run had
    a closing question.

### Old and new bars

The committed PUB-080 bars pooled three platforms, so they are not directly
comparable with bars for two. The third column re-derives the PUB-080 bars from
the same ten runs with the `instagram` captions removed; the "like for like"
column compares the new bar with that.

| Bar | Direction | PUB-080 bar (committed, three platforms) | PUB-080 runs, `email` + `telegram` only | PUB-134 bar | Change against the committed bar | Change like for like |
|---|---|---|---|---|---|---|
| `opener_closer_trigram_share` | max | 0.33 | 0.2475 | 0.385 | looser (+17%) | looser (+56%) |
| `two_sentence_emoji_rhythm_share` | max | 0.01 | 0.01 | 0.01 | unchanged | unchanged |
| `tells_lexicon_hit_rate` | max | 0.073333 | 0.0825 | 0.01 | tighter (-86%) | tighter (-88%) |
| `tfidf_bigram_cosine` | max | 0.005522 | 0.006845 | 0.00878 | looser (+59%) | looser (+28%) |
| `vision_field_overlap` | max | 0.171276 | 0.17491 | 0.47378 | looser (+177%) | looser (+171%) |
| `closing_question_share` | max | 0.5 | 0.5 | 0.5 | unchanged (fixed by hand) | unchanged (fixed by hand) |
| `sentence_count_variance` | min | 0.359 | 0.287438 | 0.21375 | looser (-40%) | looser (-26%) |
| `word_count_variance` | min | 7.199 | 3.54994 | 7.146 | looser (-1%) | tighter (+101%) |
| `distinct_1` | min | 0.285968 | 0.339425 | 0.269751 | looser (-6%) | looser (-21%) |
| `distinct_2` | min | 0.706061 | 0.735313 | 0.655878 | looser (-7%) | looser (-11%) |

Scores behind the bars, both on `email` + `telegram`:

| Metric | Better is | PUB-080 runs: range (mean) | PUB-134 runs: range (mean) |
|---|---|---|---|
| `opener_closer_trigram_share` | lower | 0.0500 to 0.2250 (0.0975) | 0.1000 to 0.3500 (0.2338) |
| `two_sentence_emoji_rhythm_share` | lower | 0 in every run | 0 in every run |
| `tells_lexicon_hit_rate` | lower | 0.0000 to 0.0750 (0.0275) | 0 in every run |
| `tfidf_bigram_cosine` | lower | 0.0036 to 0.0062 (0.0045) | 0.0035 to 0.0080 (0.0055) |
| `vision_field_overlap` | lower | 0.1182 to 0.1590 (0.1364) | 0.3953 to 0.4307 (0.4125) |
| `closing_question_share` | lower | 0.0250 to 0.1250 (0.0775) | 0 in every run |
| `sentence_count_variance` | higher | 0.3194 to 0.5600 (0.4426) | 0.2375 to 0.4994 (0.3509) |
| `word_count_variance` | higher | 3.9444 to 8.3900 (5.9651) | 7.9400 to 32.0694 (19.3067) |
| `distinct_1` | higher | 0.3771 to 0.4022 (0.3874) | 0.2997 to 0.3372 (0.3176) |
| `distinct_2` | higher | 0.8170 to 0.8641 (0.8432) | 0.7288 to 0.7844 (0.7543) |

What the comparison does and does not say:

- **The new bars describe today's output; they do not say it is better.** Like
  for like, six bars are looser and two are tighter.
- **Where today's captions score worse than the PUB-080 runs.**
  `vision_field_overlap` is about three times as high (mean 0.136 to 0.413):
  captions reuse far more of the image analysis wording. Openers and closers
  repeat more (mean 0.10 to 0.23). `distinct_1` and `distinct_2` are lower, and
  their ranges no longer overlap the old ones: the vocabulary across a run is
  less varied.
- **Where they score better.** No tells and no closing question in any of the
  800 captions, and caption length varies about three times as much.
- **What the comparison cannot separate.** The PUB-080 runs are from September
  and October 2026 on `gpt-4o-mini`. Between them and these runs lie the model
  change and every caption-path change since (PUB-099 to PUB-105). The table
  shows the sum.
- **Two bars sit at the 0.01 floor** (`two_sentence_emoji_rhythm_share`,
  `tells_lexicon_hit_rate`) because every run scored 0. With 40 captions the
  smallest nonzero rate is 0.025, so a single hit turns a night red.
- **Expected noise.** Deriving the bars from nineteen runs and testing the
  twentieth, for each run in turn, fails 2 of 20 (once on `word_count_variance`,
  once on `tfidf_bigram_cosine`). Expect roughly one red night in ten with
  nothing wrong. PUB-080's remedy stands: add runs, do not widen the margin.

### To re-baseline

A deliberate, reviewed step; the nightly never does this. Take the runs from
Actions, not from a local machine, so that every run uses the same models:
dispatch the workflow one run at a time
(`gh workflow run "Caption Eval Nightly"`), download each
`caption-eval-report` artifact (`gh run download <id> -n caption-eval-report`)
and copy its `snapshot.json` to `baseline_runs/run<N>.json`. Then run

```bash
PYTHONPATH=publisher_v2/src uv run python scripts/caption_eval.py --generate-thresholds \
  $(for f in publisher_v2/tests/fixtures/captions/baseline_runs/run*.json; do printf -- '--snapshot %s ' "$f"; done) \
  --out publisher_v2/tests/fixtures/captions/caption_eval_thresholds.json
```

and set `closing_question_share` back to `{"direction": "max", "value": 0.5}`
by hand. Update the table above.

Tests in `publisher_v2/tests/` hold the result together:

- `test_every_baseline_run_records_the_baseline_models_and_live_platforms`: every
  run has 20 entries, the baseline models and only `email` and `telegram`. A
  re-baseline on another model changes the model named in that test.
- `test_committed_bars_equal_the_derived_bars_except_the_fixed_closing_bar`: the
  committed bars are exactly what the committed runs derive.
- `test_committed_thresholds_admit_every_recorded_baseline_run`: no recorded run
  crosses the committed bars.

### The PUB-080 baseline (replaced, in git history)

Ten runs with caption model `gpt-4o-mini` over three platforms (`email`,
`instagram`, `telegram`): five from the workflow on `main` at `4e146ad`,
2026-09-27 (Actions runs 36321465445, 36321644178, 36321719207, 36321802429,
36321879634), and five run locally on `main` at `74ac9fe`, 2026-10-13, added
because the nightly was failing its own scoring step on about 60% of nights.
They remain in the repository's history, for example at `8d1ba34`.
