# PUB-135: Log the Exception Class, Never Its Text

| Field | Value |
|-------|-------|
| **ID** | PUB-135 |
| **Category** | Observability |
| **Priority** | P2 |
| **Effort** | S |
| **Status** | Done |
| **Shipped date** | 2026-12-19 |
| **Dependencies** | PUB-131 (`describe_error`, shipped). Coordinated with PUB-113 and PUB-134 (same public log). |

**Verified:** PR [#403](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/403), merge commit `f6043d0`. 2723 passed / 2 skipped in random order (seeds 1535805653, 3157184163, 2509420220) before the review fix `16d00cf`; all CI checks green on `16d00cf`. Coverage 95% overall, touched modules 84–100%; ruff check + ruff format --check clean; mypy clean (see `PUB-135_summary.md`). Deployed to production as v77 (2026-12-19) by promotion from staging v310. Every nightly caption-eval log GitHub still held was scanned after deploy: none carried these events or upstream error text. Held locally until the fix shipped; archived with PUB-113.

## User Story

As a platform maintainer, I want every failure log to record what kind of error happened and never
what the upstream service said, so that a public CI log or a log drain cannot carry an account
identifier, a response body or part of a key.

## Problem

Line numbers are from `origin/main` at `087c9e1`. Paths are relative to
`publisher_v2/src/publisher_v2/` unless they start at the repo root.

**Re-checked 2026-12-19 against `origin/main` at `69900e9`** (PUB-129 and PUB-134 merged): only
`config/loader.py` and `config/schema.py` changed under `publisher_v2/src`; every site below is
at the same line with the same code. The path is more exposed than when this was written: since
PUB-134 the nightly captions every history platform with its own registry entry, the
re-baselined snapshot carries `email`, and `--rolling` defaults to `telegram,email`. A second,
broader scan found sites 10 and 11 (below) and 16 safe calls that pass the exception into a
helper whose annotated exception parameter is itself only described (`caption_draft_store`,
`catalog`, `managed_storage._log_store_error`); those shaped AC15.

### The finding

- `services/ai.py:1836`, in `CaptionGeneratorOpenAI._handle_overshoot`: when the condense call
  raises, the handler calls `self._log_condense_failed(..., reason="exception", error=str(exc))`,
  and `_log_condense_failed` (`:1864`) writes that to `caption_condense_failed` at WARNING.
- `_condense_caption` (`:1898`) calls `self.client.chat.completions.create` directly. It has no
  retry decorator and no wrapper, so `exc` is the raw OpenAI SDK error. The SDK builds that text
  as `Error code: <status> - <decoded response body>`, or the raw response text when the body is
  not JSON (`openai/_base_client.py`, SDK 2.11.0). The log line therefore carries whatever the
  upstream service, or a proxy in front of it, put in the response.
- Every other failure log in that file records the class only: `sd_caption_path_failed`
  (`:2086`), `caption_candidate_failed` (`:2159`) and `caption_candidate_judge_failed` (`:2267`,
  `:2281`) log `error_type=type(exc).__name__`, and `vision_fallback_triggered` (`:682`) logs
  `describe_error(...)`. The code says why at `:2155`: "Type only: the error text can quote the
  request or a partly masked key."
- The path is live. A platform is "short-limit" when its caption limit is at most 300 characters
  (`SHORT_LIMIT_THRESHOLD`, `ai.py:111`); `email` is 240 (`utils/captions.py:76`). An over-long
  email caption goes to `_handle_overshoot` (`ai.py:1805`).
- `scripts/caption_eval.py --nightly` runs this code in GitHub Actions on the public repository
  (`.github/workflows/caption-eval-nightly.yml`). The fixture history has an `email` platform, so
  the nightly builds an email spec. The script installs no log handler, so a WARNING goes through
  Python's last-resort handler to stderr with no filter at all, and from there into the public
  workflow log.
- Production gets the same line. `setup_logging` attaches `SanitizingFilter`, but that redacts by
  pattern, and nothing in a rate-limit or server-error body matches a pattern.
- The script already withholds this text on its own failure path: `_generation_failed`
  (`scripts/caption_eval.py:646`) says "the underlying error is withheld because it can quote key
  material". The condense WARNING bypasses that decision.

### What can appear in the line

- A rate-limit response (429) names the OpenAI organisation ID, the model, and the account's
  limit, usage and request size. This is the realistic case: the condense call is one extra
  request right after a caption call.
- An authentication response (401) quotes the API key in OpenAI's own partial mask. This case is
  barely reachable: the condense call only runs seconds after a caption call succeeded with the
  same key.
- A non-JSON body (a gateway or proxy error page) is copied verbatim.

### Evidence, and its limit

This was derived by reading the code. **It was not observed in a real log**, neither in an
Actions run nor in production. It was reproduced offline against the `origin/main` source with a
stubbed client that raises `openai.RateLimitError` and `openai.AuthenticationError` built the way
the SDK builds them, with invented response bodies:

- with no handler (the nightly's situation), the full body appeared in `caption_condense_failed`
  on stderr;
- after `setup_logging(logging.INFO)` (production's situation), the line was identical: no
  redaction pattern matched.

The response texts in that reproduction were written by hand to resemble OpenAI's.

### Sibling sites

A scan of `publisher_v2/src` for log calls that receive `str(exc)`, `repr(exc)` or an f-string
containing a caught exception found these. None passes `repr(exc)` or an f-string; all pass
`str(exc)`.

| # | Site | Event (level) | What the text can be | Owner |
|---|------|---------------|----------------------|-------|
| 1 | `services/ai.py:1836` | `caption_condense_failed` (WARNING) | Raw OpenAI response body | **This item** |
| 2 | `web/service.py:1147` | `web_sd_caption_error` (ERROR) | `AIServiceError`, whose message embeds the OpenAI body (`ai.py:1640`, `:1704`, `:1977`) | **This item** |
| 3 | `web/app.py:308` (`raise_for_service_error`, via `msg = str(exc)` at `:298`) | `<event>_error` (ERROR) | Any service-layer exception, including `AIServiceError` and `StorageError` with upstream text | **This item**, see Decision D1 |
| 4 | `app.py:145` | `storage_error` (ERROR) | `StorageError`, whose message embeds the storage SDK's text | **This item** |
| 5 | `services/storage_ops_meter.py:204` | `storage_ops_metering_failed` (WARNING) | Orchestrator client error (request URL, response text) | **This item** |
| 6 | `web/routers/auth.py:184` | `auth_callback_exception` (ERROR) | Auth0 / authlib error and its description | **This item** |
| 7 | `tools/migrate_storage.py:95`, `:181`, `:192` | `migration_sidecar_error` (WARNING), `migration_download_error`, `migration_upload_error` (ERROR) | Dropbox or R2 SDK text | **This item** |
| 8 | `config/static_loader.py:356` | "Failed to load static config file" (WARNING, in `extra=`) | YAML parser text. Not rendered by the current formatter | **This item** |
| 10 | `services/managed_storage.py:662`–`:672` | `head_object_failed` (WARNING), `code=` | botocore `Error.Code`, an upstream string from the response body, unfiltered (same weakness as D2, outside `describe_error`) | **This item** (added 2026-12-19) |
| 11 | `services/managed_storage.py:930`–`:942` (`_log_store_error`) | `thumbnail_store_error` (WARNING), `code=` | Same: botocore `Error.Code` unfiltered | **This item** (added 2026-12-19) |
| 9 | `web/service.py:508`, `:537` | `email_credential_unexpected_error`, `telegram_credential_unexpected_error` (ERROR) | pydantic `ValidationError`, which prints `input_value`: the worst of the set, since a malformed credential payload would print the secret | **This item** (two log arguments; moved into scope at hardening). PUB-113 made the config models hide their input |

Tracebacks are a related class that is not `str(exc)` in a log call: 17 calls pass
`exc_info=True`, and a traceback ends with the exception text. PUB-113 fixed them.

## Desired Outcome

A failure log line says which class of error happened, and its HTTP status and API error code when
the error has them. It never contains the exception's message, `repr`, or `args`.

`publisher_v2.utils.logging.describe_error` is the right helper, with one change. It already is
the convention for this (15 call sites since PUB-131, 12 of them `error=describe_error(exc)` in a
`log_json` call). It walks
to the innermost `__cause__`, so a wrapped `AIServiceError` is described by the OpenAI error
underneath, and prints:

```
<ClassName>[ status=<int>][ code=<str>]
```

For the cases above: `RateLimitError status=429 code=rate_limit_exceeded`,
`AuthenticationError status=401 code=invalid_api_key`, and `TimeoutError` when the 10-second
condense timeout fires. (Corrected at implementation: on 3.12 `asyncio.wait_for` raises
`TimeoutError` chained from the cancelled call's `CancelledError`, and `describe_error` walks to
the innermost cause, so the condense path catches `TimeoutError` in its own clause and logs
`error="TimeoutError"`. Any other `describe_error` caller wrapping `wait_for` would log
`CancelledError` for a timeout; fixed after PR review: `root_cause` stops before a `CancelledError`, so a
`wait_for` timeout wrapped as `AIServiceError("ai stage timeout")` is described as
`TimeoutError`.) It reads `status_code`, `code` and (for botocore) `response`; it never
converts the exception to text.

The one change: `describe_error` passed `code` through unfiltered, and `code` is a string taken
from the upstream response body. PUB-134's security review rejected the helper for the nightly's
exit message for exactly that reason. Since this item puts `describe_error` output on the same
public log, the helper is tightened here: `code` is printed only when it is a plain token, and is
replaced by `unrecognised` otherwise. That fixes all existing callers at once and keeps one helper.

## Scope

**In scope:**
- `caption_condense_failed` logs `error=describe_error(exc)` on the exception path. The event
  name, level, `reason` values and the fallback to truncation do not change.
- Sibling sites 2 to 8 log `describe_error(exc)` in the field that held the text.
- Row 9 (`web/service.py:508`, `:537`) also logs `error=describe_error(exc)` (moved into scope at
  hardening, 2026-12-19). This is two log arguments only; the rest of those paths is out of scope.
- `describe_error` prints `code` only when it is exactly a `str` (`type(value) is str`, not a
  subclass) that `re.fullmatch`es `(?:[A-Za-z_]{1,48}|\d{3})`; otherwise `code=unrecognised`.
  (Covers OpenAI's lower-case codes, the mixed-case storage codes such as `NoSuchKey` and
  `PreconditionFailed`, and three-digit HTTP-style codes such as `404`; rejects `-`, `.` and
  mixed digits, which every API key and access key format needs. Tightened at hardening from the
  draft's `[A-Za-z0-9_.-]{1,64}`, which accepted key shapes.) The filter is one public function in
  `utils/logging.py`, `safe_error_code(value: object) -> str | None`: the value when it is such a
  token; `"unrecognised"` for any other non-empty `str`, including any non-empty `str` subclass
  instance; `None` for `None`, `""` and any non-`str` value. `describe_error` uses it.
- Sites 10 and 11 pass their botocore code through `safe_error_code`. Their existing fallbacks
  stay: `head_object_failed` still logs `code="unknown"` for an empty code, and
  `thumbnail_store_error` still logs `code=None`. The 404 / `NoSuchKey` / `NotFound` check in
  `head_object` still compares the raw code (it is not logged).
- A guard test that fails when a log call inside an `except` handler, or inside a function whose
  parameter is annotated as an exception, receives the exception's text (AC15).
- `raise_for_service_error`'s docstring (`web/app.py`) is rewritten to say what is logged after
  this item.

**Out of scope:**
- Tracebacks from `exc_info=True`: PUB-113.
- Changing log levels or event names.
- Remaining hardening is tracked separately.

## Acceptance Criteria

In every test below the fake exception carries the marker `ZQXEXCMESSAGE` in its `args` and in its
`str()` and `repr()`, and the test asserts the marker is absent from every captured log record
(message, arguments and rendered output) and from stdout and stderr. (Hardening renamed the
marker from the draft's: tracked test code must not describe the weakness while the item is
held.)

**Condense path**

- AC1: Given a short-limit spec (`email`, 240) and a condense call that raises an error with
  `status_code == 429` and `code == "rate_limit_exceeded"`, when `_handle_overshoot` runs, then
  one `caption_condense_failed` record is logged at WARNING with `reason == "exception"` and
  `error == "<class name> status=429 code=rate_limit_exceeded"`, and the marker is absent.
- AC2: Given the same spec and a condense call that outlives `CONDENSE_TIMEOUT_SECONDS`, when
  `_handle_overshoot` runs, then `caption_condense_failed` has `reason == "exception"` and
  `error == "TimeoutError"`.
- AC3: Given AC1 or AC2, then the returned caption is the `smart_truncate` result, no longer than
  the limit, and a `caption_truncated` record follows: the fallback is unchanged.
- AC4: Given a condense call that returns text still over the limit, when `_handle_overshoot`
  runs, then `caption_condense_failed` has `reason == "overshoot"`, a `condensed_length`, and no
  `error` field: unchanged.

**The helper**

- AC5: Given an exception whose `code` is one of `"rate_limit_exceeded"`, `"NoSuchKey"`,
  `"PreconditionFailed"`, `"invalid_api_key"`, `"404"`, when `describe_error` runs, then the
  output ends with `code=<that value>`.
- AC6: Given an exception whose `code` is one of `"ZQXEXCMESSAGE x"`, `"a\nb"`, `"abc\n"`, a
  49-character letters-only string, a key-shaped string with a `-` separator, an access-key-shaped
  string ending in a digit, or a non-empty `str` subclass instance, when `describe_error` runs,
  then the output contains `code=unrecognised` and not the value. Given `code` is `None`, `""`, an
  `int` or a `dict`, then the output has no `code=` part (today's behaviour).
- AC7: Given an exception whose `__str__` and `__repr__` raise, when `describe_error` runs, then
  it returns the class name and does not raise.

**Sibling sites**

- AC8: Given caption generation raises an `AIServiceError` whose cause has `status_code == 429`,
  when the web analyse path handles it (`web/service.py`), then `web_sd_caption_error` is logged
  at ERROR with `error` equal to `describe_error` of that exception, with `image` and
  `correlation_id` unchanged, and the marker is absent.
- AC9 (Decision D1): Given a route handler passes an unmapped exception to
  `raise_for_service_error`, then `<event>_error` is logged at ERROR with
  `error == describe_error(exc)`, `error_type`, `correlation_id` and the timing field; the marker
  is absent; and the response is still HTTP 500 with `Internal error (ref <correlation_id>)`.
  The "not found" substring routing to HTTP 404 still works: it reads the message but does not
  log it.
- AC10: Given `orchestrator.execute` raises `StorageError` in the CLI **with preview off**, then
  `storage_error` is logged with `error == describe_error(exc)`, the marker is absent from the
  log, and the exit code is still 1.
- AC11: Given `post_usage` raises during a flush, then `storage_ops_metering_failed` is logged at
  WARNING with `error == describe_error(exc)` and its other fields unchanged, the marker is
  absent, and `flush` still returns `None` without raising (the post runs in the background drain;
  `_post_batch` is what returns `False`; corrected at implementation).
- AC12: Given the Auth0 callback raises, then `auth_callback_exception` is logged at ERROR with
  `error == describe_error(exc)`, the marker is absent, and the redirect to
  `/?auth_error=callback_failed` is unchanged.
- AC13: Given a sidecar copy, an image download or an image upload raises in
  `tools/migrate_storage.py`, then the matching `migration_*_error` record has
  `error == describe_error(exc)` and `file` unchanged, the marker is absent, and the error
  counting and continue-on-error behaviour are unchanged.
- AC14: Given the static config file cannot be parsed, then the warning's `extra` carries
  `error_type` (the class name) and no `error` key.

**Guard**

- AC15 (the rule): A scanner function in the guard test, given Python source text and a path,
  returns `(path, line, event)` for every *log call* that receives *exception text*, where `line`
  is the `Call` node's `lineno` and `event` is the first string-literal positional argument after
  the logger and level (or `None`). Definitions:
  - a **log call** is a call to `log_json`, `log_publisher_publish`, a logger method
    (`debug`, `info`, `warning`, `warn`, `error`, `exception`, `critical`, `log` called on an
    attribute **with at least one positional argument**, so `future.exception()` at
    `services/storage.py:89` is not a log call), or a function or method whose name starts with `log_` or `_log`;
  - an **exception name** is the name bound by an enclosing `except ... as <name>`, or a
    parameter of the enclosing function annotated with `BaseException`, `Exception`, or a class
    name ending in `Error` or `Exception` (this is how site 3 is caught: `raise_for_service_error`
    receives `exc: Exception`). A local assigned from an exception name, from
    `<name>.__cause__` / `<name>.__context__`, or from a conditional expression of these, is an
    exception name too (alias);
  - **exception text** is any argument (positional, keyword including `**mapping`, or a value in
    a dict literal such as `extra=`), other than the `exc_info` keyword, that contains an
    exception name or a tainted local **except** where every occurrence sits inside
    `describe_error(...)`, `safe_error_code(...)`, `sanitize_publisher_error(...)`,
    `type(<x>).__name__`, `isinstance(<x>, ...)`, or a read of an allowlisted attribute:
    `status_code`, `category`, `backoff`. Every other attribute (`code`, `args`, `response`,
    `description`, `__cause__` read inline, ...) is exception text. (PUB-113 later removed
    `sanitize_publisher_error` from the allowed calls.);
  - a **tainted local** is a name assigned anywhere in the same function from an expression that
    is exception text by the rule above. Taint is function-scoped: a log call after the `except`
    block that receives it is flagged. Tainted locals take the same exemptions (so
    `code=safe_error_code(code)` passes);
  - a call to `logger.exception(...)`, or any `traceback.format_*` call or `sys.exc_info()` inside
    a log argument, is always flagged (none exist today);
  - **bare-name exemption:** passing the bare exception name (or alias) to a log helper is allowed
    when every function of that name defined in the same module has a parameter annotated as an
    exception type (those bodies are already checked under the parameter rule). Passing it bare
    to any other log call is exception text.
  - the `exc_info` keyword is ignored by the scanner and neither tested as allowed nor flagged:
    tracebacks belong to PUB-113.
- AC16 (scanner, synthetic): Given a source snippet for each shape below, the scanner returns
  exactly the stated `(line, event)`. Flagged: `str(exc)`; `repr(exc)`; an f-string with `{exc}`;
  `"%s" % exc`; `"{}".format(exc)`; `logger.warning("x %s", exc)`; bare `exc` to `log_json`;
  `exc.args`; `exc.response`; `exc.code`; `exc.description`; `str(exc.__cause__)` inline; a local
  (`msg = str(exc)` then `error=msg`); a local assigned in the handler and logged after the
  block; `log_json(..., **payload)` with `payload = {"error": str(exc)}`; a `_log*` helper keyword
  (`self._log_x(error=str(exc))`); a parameter-annotated function
  (`def f(exc: Exception): log_json(..., error=str(exc))`); an alias (`cause = exc.__cause__`,
  then `error=str(cause)`); `extra={"error": str(exc)}` to a logger method; any
  `logger.exception(...)`; `traceback.format_exc()` in a log argument. Not flagged:
  `describe_error(exc)`; `type(exc).__name__`; `safe_error_code(code)` where `code` is tainted;
  `sanitize_publisher_error(exc)` through a local; `exc.category`; `exc.status_code`; bare `exc`
  to a same-module helper whose parameter is annotated `BaseException`; a log call with no
  exception name in scope.
- AC17 (scanner, real tree): Given every module under `publisher_v2/src/publisher_v2`, the
  scanner returns nothing. The test has no known-exceptions list.
- AC17b (red evidence, process): run on `origin/main` before implementation, the AC17 test fails
  and its report lists sites 1 to 11 (by `Call` line: ai.py 1836, service.py 503, 532, 1142,
  app.py 305, app.py (CLI) 145, storage_ops_meter.py 197, auth.py 184, migrate_storage.py 95,
  181, 192, static_loader.py 354, managed_storage.py 666, 933, give or take the exact `Call`
  line), and nothing else; and each test marked red in the handoff fails. The summary records the
  run.

**Added sites**

- AC20: Given `head_object` gets a `ClientError` whose `Error.Code` is `"ZQXEXCMESSAGE x"` (not a
  token), then `head_object_failed` logs `code == "unrecognised"` and the marker is absent; given
  `"AccessDenied"`, it logs `code == "AccessDenied"`; given `""`, it logs `code == "unknown"`;
  given `"NoSuchKey"`, nothing is logged and `None` is returned (unchanged).
- AC21: Given a thumbnail store read raises `StorageError` caused by a `ClientError` whose
  `Error.Code` is `"ZQXEXCMESSAGE x"`, then `thumbnail_store_error` logs `code == "unrecognised"`,
  `error == "ClientError"` and the marker is absent; with code `"SlowDown"` it logs
  `code == "SlowDown"`.

**Behaviour that must not change**

- AC18: Given preview mode, then nothing in this item publishes, archives or writes state: the
  change is to log arguments and one pure helper only. Verified by the code review (no new
  I/O, no new call outside a log argument) and by the existing preview tests staying green; no
  new test.

**Issue closing**

- AC19: No public GitHub issue existed for this finding, and none was created while the item was
  held (owner decision of 2026-12-05). When the implementing pull request merged, its body carried
  no `Closes #N` for it and no issue was left open by it. #319 and the issues of related items are
  related only and are not closed here.

## Decisions (settled at hardening, 2026-12-19)

- **D1 — `raise_for_service_error` (site 3): accepted.** It logs `error=describe_error(exc)` and
  keeps `error_type`. For an unexpected error with no status or code (a `KeyError`, a
  `ValueError`) the log carries only the class name; the operator loses the free text. Accepted
  because this handler is where upstream response text reached the production log at ERROR on
  every failed analyse or publish. The "not found" routing to 404 still reads `str(exc)`; it does
  not log it.
- **D2 — tightening `describe_error`: accepted**, through `safe_error_code` (Scope), which sites
  10 and 11 also use.
- **D3 — order against PUB-113.** Settled by moving row 9's two log arguments into this item: the
  guard has no exceptions, and PUB-113 builds on `describe_error`.
- **D4 — public text while held (added at hardening).** Branch `chore/failure-logs-describe-error`.
  Commits, PR title and body, code comments and test names describe what the code does (log
  through `describe_error`; `safe_error_code` normalises unusual codes), never what was exposed,
  where, or how. No `PUB-135` ID appears in any tracked file, commit message or PR text. The new
  `raise_for_service_error` docstring states current behaviour only, never what it did before.
  Keep the time from PR open to merge short (the nightly runs from `main`, so its exposure ends
  at merge). No CHANGELOG entry in the implementing PR; it is added by the disclosure PR, which
  moves this spec and its summary to `archive/` after the fix is merged, deployed to staging,
  verified, and promoted to production.

## Implementation Notes

- The change at each site is one expression. `describe_error` is imported from
  `publisher_v2.utils.logging`, which every one of these modules already imports `log_json` from
  (except `config/static_loader.py`, which uses the stdlib logger and only needs the class name).
- `_log_condense_failed` takes `**extra: Any`, which is how free text got in. Give `error` a
  named, typed parameter, or pass the exception and describe it inside the helper.
- `services/sidecar.py:133` matches `"status=412"` in `describe_error` output. The `code` change
  does not touch the status part; keep a test on that line green.
- Existing tests that assert on these events: `publisher_v2/tests/test_ai_email_length_control.py`
  (`caption_condense_failed`, around lines 330 to 511) and
  `publisher_v2/tests/test_storage_ops_meter.py:79` (`storage_ops_metering_failed`). Check whether
  any of them asserts on the text of `error`; if one does, it changes because this spec changes
  the behaviour, and the summary says so.
- A working prototype of the guard's scan (an `ast.NodeVisitor` that tracks the names bound by
  enclosing `except` handlers) produced the Problem table. Its first version missed site 1,
  because the call goes through a helper, and site 3, because the text goes through a local
  variable. AC15 names both shapes for that reason.
- Async hygiene: nothing here adds I/O. `describe_error` is pure and synchronous.
- The implementing pull request was described as making failure logs consistent with the
  `describe_error` convention; the reasoning stayed in this file until it shipped.

## Priority Assessment

| Criterion | Score (1-5) | Notes |
|-----------|-------------|-------|
| User impact | 1 | No user-visible change |
| Operational necessity | 2 | Nothing is broken; a public log can carry an account identifier |
| Tech debt reduction | 2 | One convention for failure logs, and a guard that keeps it |
| Strategic alignment | 3 | Enforces an existing security rule |
| Effort estimate | 1 | Nine one-line changes, one helper change, one guard test |
| Risk | 1 | Log arguments only |

Score: 8 / 2 = 4.0, which would suggest P1. Set to **P2** on severity (below): no credential is
exposed by the main finding.

## Severity

**Low.**

- What leaks is an account identifier and usage numbers, not a credential. An organisation ID
  cannot be used to authenticate.
- The one case that involves key material prints OpenAI's own mask of the key, and needs the key
  to be rejected seconds after it was accepted.
- The trigger needs two things together: an email caption over 240 characters, and the condense
  call failing. Neither is rare alone; a 429 on the extra call is the likely combination.
- The exposure that matters is the public Actions log (readable by any signed-in GitHub user,
  kept 90 days). Production logs are private.
- Not observed. After the deploy, every nightly run log GitHub still held was scanned for
  `caption_condense_failed`, `Error code:` and upstream error text: none found.
- It was still worth fixing: it broke a written project rule, the script's own author decided
  this text must be withheld, and the fix is one line.

## Risks

- **Less diagnostic text.** Mitigation: status and code cover the upstream cases; D1 records the
  case they do not cover.
- **The guard is too broad or too narrow.** Mitigation: AC16 pins it to the nine known sites on
  the old code and zero on the new.
- **Merge overlap** with PUB-134 (same log, different file). Mitigation: this item does not touch
  `scripts/caption_eval.py`.

## Success Metrics

- The guard test is in the suite and green.
- A search of a nightly run's log and of the production log for `Error code:` finds nothing from
  these events.

## Related

- [PUB-113: Secrets Never Reach the Logs](PUB-113_secrets-never-reach-logs.md): tracebacks,
  config-model validation errors, pattern redaction. This item covers what no pattern can.
- PUB-134 (Point the Nightly Caption Eval at What Production Writes): its security review of
  2026-12-18 produced this finding, which was left out of that public spec.
- PUB-131 (`describe_error`, AC9), PUB-046 (the condense pass).
- Source: code reading and offline reproduction, 2026-12-18, `origin/main` at `087c9e1`.

---

2026-12-19 — Reconciled architect-reviewer and security-auditor findings (allowlist guard,
stricter code regex, row 9 moved into scope, AC10 preview off, scanner returns event).
2026-12-19 — Spec hardened for Claude Code handoff (re-checked against `69900e9`; sites 10, 11
added; guard rule rewritten for parameters, aliases and safe helpers; D1, D2 accepted; D4 added).
2026-12-19 — Merged as PR #403 (`f6043d0`), deployed to production v77.
2026-12-21 — Archived with PUB-113 after its production deploy.
