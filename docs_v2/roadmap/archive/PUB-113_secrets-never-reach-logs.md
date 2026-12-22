# PUB-113: Secrets Never Reach the Logs

| Field | Value |
|-------|-------|
| **ID** | PUB-113 |
| **Category** | Observability |
| **Priority** | P1 |
| **Effort** | L |
| **Status** | Done |
| **Shipped date** | 2026-12-21 |
| **Dependencies** | PUB-135 (shipped v77: `describe_error`, `safe_error_code`, the failure-log guard). |

**Verified:** PR [#411](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/411), merge commit `f67e2d0`. 2843 passed / 2 skipped in random order (seeds 387975231, 3792112624, 987654) and with `-p no:randomly`; coverage 94.93% overall; ruff check + ruff format --check clean; mypy clean (see `PUB-113_summary.md`). Deployed to production as v79 (2026-12-21) by promotion from staging v314. Staging verified: access lines without query strings, no tracebacks or format errors. Held locally until the fix shipped; archived 2026-12-21.

## User Story

As a platform maintainer, I want every line the app's own processes write to the log drain to carry
no exception message text and no credential, so that the drain never holds a token, password or
key, whatever fails.

## Problem

Re-checked against `main` at `fccf9b2` (2026-12-21), uvicorn 0.55.0, Python 3.12. Paths are
relative to `publisher_v2/src/publisher_v2/` unless they start at the repo root.

1. **Tracebacks are not redacted.** `SanitizingFilter` (`utils/logging.py:56-84`) rewrites only
   `record.msg` and string `record.args`. A record with `exc_info` is formatted by a plain
   `logging.Formatter`, which appends the traceback ending in `module.ExcType: <message>` (plus any
   `__notes__`) for every exception in the chain, and caches it in `record.exc_text`. 17 calls pass
   `exc_info=True` (`core/workflow.py` ×4, `web/app.py` ×4, `web/service.py` ×3, `utils/state.py` ×3,
   `web/auth.py`, `services/ai.py`, `db/caption_store.py`). Pattern redaction alone cannot fix this:
   an SMTP reply, a URL fragment or a pydantic `input_value` matches no pattern.
2. **Exception objects as arguments, and exception reprs inside messages, pass unfiltered.**
   `SanitizingFilter` skips non-`str` args, so `logger.error("failed: %s", exc)` (common in
   third-party code) prints `str(exc)`. asyncio's "Task exception was never retrieved" record embeds
   `exception=ValueError('<message>')` in its message.
3. **Uvicorn's loggers bypass redaction.** The web dyno runs the uvicorn CLI (`Procfile`). Uvicorn
   applies its `LOGGING_CONFIG` (handlers on `uvicorn` and `uvicorn.access`, `propagate=False`;
   `uvicorn.error` has no handler and propagates to `uvicorn`) before importing the app.
   `setup_logging` (`web/app.py:81-90`) replaces only the root handler. An unhandled route exception
   is logged by uvicorn (`h11_impl.py:411-412`, `logger.error(msg, exc_info=exc)`) with the full
   traceback, unfiltered.
4. **The access log records query strings.** `uvicorn.access` args are
   `(client_addr, method, path_with_query, http_version, status)`, so the Auth0 callback line
   carried its `code` and `state`. The flow uses PKCE S256 (`web/routers/auth.py:40`) with a
   confidential client, so a logged code is not redeemable alone; it is still a credential in the
   drain.
5. **Publisher failures log exception text.** `services/publishers/telegram.py:76-77` and
   `email.py:175-176` pass `sanitize_publisher_error(exc)` (pattern-masked `Class: message`, 200
   chars) to `log_publisher_publish(error=...)`. The CLI logs `workflow_complete` with
   `results={k: dataclasses.asdict(v)}` (`app.py:283-292`), which includes the same `error` text.
6. **Config models echo their input.** pydantic renders `input_value=...` in `str(ValidationError)`.
   Confirmed: `OpenAIConfig(api_key=<malformed>)` (`config/schema.py:91`, validator `:185-196`)
   prints most of the key. The same applies to `DropboxConfig`, `ManagedStorageConfig`,
   `TelegramConfig.bot_token`, `EmailConfig.password`, `WebConfig.auth_token`/password,
   `Auth0Config.client_secret`, the five models in `config/credentials.py`, and the models in
   `config/orchestrator_models.py`. `scripts/caption_eval.py:479-483` documents this risk.
7. **Uncaught exceptions and warnings bypass logging.** `sys.excepthook`, `threading.excepthook`
   and `warnings` write straight to stderr: a CLI crash (`app.py:75`, `:296`),
   `tools/backfill_thumbnails.py` (never calls `setup_logging`). One-off dyno output reaches the
   drain. `logging.Handler.handleError` also writes `Message: %r` / `Arguments: %s` to stderr when
   formatting fails.
8. **No password-shaped patterns.** `SENSITIVE_PATTERNS` (`utils/logging.py:20-45`) covers key
   formats (OpenAI, Telegram, Dropbox, S3, R2) but not `password=...`, `"client_secret": "..."`,
   `Authorization: Basic ...`, URL userinfo or presigned-URL signatures. `log_json` kwargs are not
   sanitized at all today (only `message` is).
9. **Debug loggers.** With `WEB_DEBUG=1`, `openai` logs request options and `botocore`/
   `aiobotocore` log signed request headers; neither has a level pinned.
10. **The failure-log guard has blind spots** (recorded by PUB-135): no `scripts/` scan (where
    `scripts/vision_token_benchmark.py:418` calls `logger.exception("Failed on %s", path)`); a
    function defined in an `except` body that uses the exception; class-body statements;
    `from traceback import format_exc` / `import traceback as tb`. It also exempts
    `sanitize_publisher_error` in log calls.

## Desired Outcome

- One formatter wraps every handler the app installs or adopts (root, uvicorn). For each record it:
  replaces exception-object args with a per-level description; renders any traceback with frames
  kept and every exception line replaced by that description (no message, no notes); removes the
  `str()`/`repr()` of each chained exception from the message; masks the whole final line with the
  patterns; never reuses `record.exc_text`; never raises.
- Access lines carry the path, never the query string.
- Publisher failure logs and the CLI's `workflow_complete` carry no `error` text.
  `PublishResult.error` is unchanged by this item.
- Every config and credential model hides its input in `str`/`repr` of validation errors.
- Uncaught exceptions (main thread and threads) and warnings go through logging.
- The guard scans `scripts/`, sees the blind-spot shapes, and no longer exempts
  `sanitize_publisher_error` in log calls.

## Scope

**In scope:**

`utils/logging.py`:
- `describe_exception(exc) -> str`: `<type(exc).__name__>[ status=<int>][ code=<str>]` for this one
  exception (no cause walk), with the same `status_code` and `safe_error_code` rules as today's
  `describe_error`. `describe_error(exc)` becomes `describe_exception(root_cause(exc))`; its output is
  unchanged for every PUB-135 test.
- `render_traceback(exc) -> str`: a small renderer, standard library only. For each level from the
  outermost cause/context inwards (honouring `__suppress_context__`, with a cycle guard of seen
  ids): `Traceback (most recent call last):`, `traceback.format_tb(exc.__traceback__)`, then
  `describe_exception(exc)` as the exception line. Levels are joined with the two standard
  separators. `ExceptionGroup` members are rendered recursively, indented, after the group's line.
  It never calls `format_exception_only`, never prints `__notes__`, never prints `SyntaxError.text`,
  never captures locals.
- `RedactingFormatter(inner: logging.Formatter)`: `format(record)` formats a shallow copy of the
  record through `inner` with `exc_info`, `exc_text` and `stack_info` set to None and with every
  `BaseException` in `args` (tuple or dict values) replaced by `describe_exception(arg)`; appends
  `render_traceback` for `exc_info` and the sanitized stack for `stack_info`; removes from the line
  each `str(e)` and `repr(e)` (non-empty) of every exception in the `exc_info` chain; then applies
  `sanitize()` to the whole line. Any exception inside `format` yields the fixed line
  `log format error: <describe_exception(err)>` (no record content). It keeps the inner formatter's
  format string, colours and `levelprefix`.
- `RedactingFormatter` access mode (`access=True`): if `record.args` is a 5-tuple whose third item
  is a `str`, the copy's third item is cut at the first `?`. Any other shape is left alone.
- `SENSITIVE_PATTERNS` additions (exact shapes in AC9–AC10; anchored, no unbounded `\w*` prefix).
- `setup_logging(level)`:
  - root: one `StreamHandler` with `RedactingFormatter(logging.Formatter(<today's format>))` and a
    `SanitizingFilter`, as today;
  - for each handler on the `uvicorn` and `uvicorn.access` loggers: replace its formatter with
    `RedactingFormatter(<its formatter>, access=<logger is uvicorn.access>)` unless it already is
    one, and add a `SanitizingFilter` to the **handler** unless one is present;
  - `logging.captureWarnings(True)`; `logging.raiseExceptions = False`;
  - `sys.excepthook` and `threading.excepthook` replaced by hooks that log `uncaught_exception` at
    CRITICAL through the root logger with `exc_info` (KeyboardInterrupt keeps the default hook);
  - levels pinned to WARNING for `openai`, `botocore`, `aiobotocore`, `urllib3`, `authlib`
    (in addition to today's httpx, httpcore, telegram);
  - idempotent (AC20).
- `utils/logging.py` at import: `logging.lastResort` (used when a record finds no handler) gets
  `RedactingFormatter(logging.Formatter("%(message)s"))` and a `SanitizingFilter`.
- `tools/backfill_thumbnails.py`: `main` calls `setup_logging`.
- Config models: `hide_input_in_errors=True` in `model_config` of every `BaseModel` subclass in
  `config/credentials.py`, `config/schema.py` and `config/orchestrator_models.py` (existing
  `extra=` settings kept).
- `services/publishers/telegram.py`, `email.py`: `log_publisher_publish(..., error=describe_error(exc))`;
  `PublishResult.error` stays `sanitize_publisher_error(exc)`.
- `app.py` `workflow_complete`: each result logged as `{"success", "post_id"}` only.
- `services/publishers/_sanitize.py`: apply `sanitize()` after its own patterns; docstring no
  longer says the text is logged.
- `scripts/vision_token_benchmark.py:418`: log the failure with `describe_error`.
- Guard (`publisher_v2/tests/test_failure_log_guard.py`): scan `scripts/*.py` too; flag the four
  blind-spot shapes (AC33); move `sanitize_publisher_error` out of the allowed describing calls and
  its ALLOWED case into FLAGGED; update the module docstring.
- `publisher_v2/tests/conftest.py`: the autouse logging fixture also snapshots and restores the
  `uvicorn`, `uvicorn.error` and `uvicorn.access` loggers (handlers, handler filters and formatters,
  level, propagate), `sys.excepthook`, `threading.excepthook`, `logging.raiseExceptions` and
  warnings capture.

**Out of scope:**
- Remaining hardening is tracked separately.

## Acceptance Criteria

Marker: `ZQXLOGMARK`. A "configured handler" is the root handler `setup_logging()` installs, its
stream replaced by an `io.StringIO` after setup.

Traceback rendering
- **AC1** Given `Inner("ZQXLOGMARK")` raised and `Outer("ZQXLOGMARK")` raised `from` it, when logged
  with `logger.warning("x", exc_info=True)` through a configured handler, then the output contains
  the lines `Inner` and `Outer` (each exactly, as its own line), the direct-cause separator and at
  least one `  File "` line, and does not contain `ZQXLOGMARK`.
- **AC2** Given the AC1 exception logged with `logger.exception("x")`, then AC1's output conditions
  hold.
- **AC3** Given an exception with `status_code=429`, `code="rate_limit_exceeded"` and message
  `ZQXLOGMARK`, when logged with `exc_info=True`, then its exception line is exactly
  `<ClassName> status=429 code=rate_limit_exceeded` (no module prefix, no colon) and `ZQXLOGMARK`
  is absent.
- **AC4** Given `Second("ZQXLOGMARK")` raised while handling `First("ZQXLOGMARK")`, when logged,
  then the "During handling" separator, `First` and `Second` appear and `ZQXLOGMARK` does not.
- **AC5** Given `ExceptionGroup("ZQXLOGMARK", [ValueError("ZQXLOGMARK"), KeyError("ZQXLOGMARK")])`,
  when logged, then `ExceptionGroup`, `ValueError` and `KeyError` appear and `ZQXLOGMARK` does not.
- **AC6** Given an exception with `add_note("ZQXLOGMARK")`, when logged, then `ZQXLOGMARK` is absent.
- **AC7** Given a record whose `exc_text` was already set by a plain `logging.Formatter` (so it holds
  the full message), when formatted by the configured handler, then `ZQXLOGMARK` is absent.
- **AC8** Given `describe_exception` and `describe_error` on `Outer`-from-`Inner`, then
  `describe_exception` returns `Outer` and `describe_error` returns `Inner` (PUB-135 behaviour kept).

Patterns
- **AC9** Given each string below as a log message, when formatted by a configured handler, then the
  key and separator are kept and the value becomes `[REDACTED]`. The fixtures (ids `p01`…`p24`)
  pair a short dummy value with each of these key shapes: `password=`, `smtp_password: `,
  `"password": "…"`, `PASSWORD=`, `pwd=`, `passwd=`, `WEB_AUTH_PASS=`, `client_secret=`,
  `"client_secret": "…"`, `app_secret=`, `session_secret=`, `AUTH0_CLIENT_SECRET=`, `api_key=`,
  `apikey=`, `access_token=`, `refresh_token=`, `auth_token=`, `WEB_AUTH_TOKEN=`, `bot_token="…"`,
  `ORCHESTRATOR_SERVICE_TOKEN=`, `"token": "…"`, `id_token=`, `R2_SECRET_ACCESS_KEY=`,
  `AWS_ACCESS_KEY_ID=`. Rule: case-insensitive; the key is an optional run of `<alnum>_` segments
  followed by one of `password`, `passwd`, `pwd`, `auth_pass`, `secret`, `api_key`, `apikey`,
  `token`, `access_key`, `access_key_id`, ending on a word boundary (`token` covers
  `access_token`, `refresh_token`, `auth_token`, `bot_token`, `service_token`, `id_token`;
  `access_key` covers `secret_access_key`); then an optional quote, optional spaces, `:` or `=`,
  optional spaces, optional quote; the value runs to the next whitespace, quote, `,`, `;`, `&`,
  `{`, `}`.
- **AC10** Given each string below (ids `h1`…`h7`), when formatted, then: a Bearer `Authorization`
  header keeps `Authorization: Bearer ` and the value becomes `[REDACTED]`; a quoted Basic
  `Authorization` header likewise; a `postgres://` and a `postgresql+asyncpg://` URL with userinfo
  keep the user and the password becomes `[REDACTED]` (`postgres://u:[REDACTED]@h/db`);
  `X-Amz-Signature=`, `X-Amz-Credential=` and `X-Amz-Security-Token=` keep the key and the value
  becomes `[REDACTED]`.
- **AC11** Given each of `prompt_tokens: 120`, `"completion_tokens": 40`, `"max_output_tokens":
  4000`, `"total_tokens": 9`, `"cached_tokens": 5`, `reasoning_tokens=7`, `"tokens": {"prompt": 1}`,
  `token_count=3`, `password_reset_url=/x`, `password_ref=x`, `bypass=1`, `first_pass=2`, `pass: 5`
  (ids `n01`…`n13`), when formatted, then the line is unchanged.
- **AC12** Given any AC9–AC11 string `s`, then `sanitize(sanitize(s)) == sanitize(s)`.
- **AC12b** Given 100,000 digits followed by `:` and 5 letters (no match), 100,000 bare digits,
  and separately a 100,000-digit query string in an access record, when masked/formatted, then each
  completes in under 0.5 s (every pattern linear; the Telegram-shaped pattern anchored with a digit
  lookbehind).

Arguments and messages
- **AC13** Given `logger.error("failed: %s", ValueError("ZQXLOGMARK"))`, when formatted, then the
  line contains `failed: ValueError` and not `ZQXLOGMARK`.
- **AC13b** Given `logger.error("failed: %s", [ValueError("ZQXLOGMARK")])` and the same with a tuple
  and a dict value, when formatted, then exceptions one level inside a list, tuple, set or dict
  argument render as their class description and `ZQXLOGMARK` is absent.
- **AC14** Given a record whose message embeds `exception=ValueError('ZQXLOGMARK')` and whose
  `exc_info` is that exception (the asyncio "Task exception was never retrieved" shape), when
  formatted, then `ZQXLOGMARK` is absent.
- **AC14b** Given `logger.error("code 1 at 10:11", exc_info=KeyError(1))`-style records (an
  exception whose `str`/`repr` is shorter than 4 characters), when formatted, then the message
  part is unchanged (`code 1 at 10:11`). Removal of `str(e)`/`repr(e)` applies only to the
  message part produced by the inner formatter, and only for strings of 4 or more characters.
- **AC15** Given `log_json(logger, logging.INFO, "evt", detail=<a client_secret key=value pair>)`,
  when formatted by a configured handler, then the line contains `client_secret=[REDACTED]`.
- **AC16** Given a plain record with no exception and no masked text, when formatted by the root
  configured handler, then the output equals `logging.Formatter("%(asctime)s - %(name)s -
  %(levelname)s - %(message)s")` output for the same record.
- **AC17** Given an inner formatter that raises on `format`, when the configured handler emits a
  record whose args contain `ZQXLOGMARK`, then the stream receives `log format error: <Class>` and
  stderr receives nothing containing `ZQXLOGMARK`.

Uvicorn
- **AC18** Given `logging.config.dictConfig` of a deep copy of `uvicorn.config.LOGGING_CONFIG` with
  `use_colors` False on both formatters, then `setup_logging()`, with each uvicorn handler's stream
  replaced by `io.StringIO`, when `logging.getLogger("uvicorn.error").error("Exception in ASGI
  application\n", exc_info=exc)` runs for an AC1 exception, then the uvicorn output contains `Inner`
  and `Outer` and not `ZQXLOGMARK`.
- **AC19** Given the AC18 setup, when a `uvicorn.access` record is emitted with args
  `("1.2.3.4:0", "GET", "/x?q=ZQXLOGMARK", "1.1", 303)`, then the output contains
  `"GET /x HTTP/1.1" 303` and not `ZQXLOGMARK`.
- **AC20** Given the AC18 setup, when an access record has args
  `("1.2.3.4:0", "GET", "/api/images/random", "1.1", 200)`, then the output equals what uvicorn's
  own `AccessFormatter` (same format string, colours off) produces for the same record.
- **AC21** Given the AC18 setup, then each handler on `uvicorn` and `uvicorn.access` has a
  `RedactingFormatter` and exactly one `SanitizingFilter` on the handler; given `setup_logging()`
  called again, the counts are unchanged and the root logger still has exactly one handler.
- **AC22** Given `setup_logging()` called twice, when one record is logged, then it is written once.

Process-wide hooks
- **AC23** Given `setup_logging()`, when `sys.excepthook` is called with an AC1 exception, then a
  CRITICAL `uncaught_exception` record is written by the configured handler with `Inner` and
  `Outer` and without `ZQXLOGMARK`.
- **AC24** Given `setup_logging()`, when a `threading.Thread` target raises an AC1 exception and the
  thread is joined, then AC23's output conditions hold.
- **AC25** Given `setup_logging()`, when `warnings.warn(...)` runs with a message holding a
  `client_secret` key=value pair, then the configured handler receives a `py.warnings` record with
  `client_secret=[REDACTED]`, and nothing is written to stderr directly.
- **AC26** Given `setup_logging()`, then the `openai`, `botocore`, `aiobotocore`, `urllib3` and
  `authlib` loggers are at WARNING; given `setup_logging(logging.DEBUG)`, they stay at WARNING.
- **AC27b** Given `publisher_v2.utils.logging` imported, then `logging.lastResort` has a
  `RedactingFormatter` and a `SanitizingFilter`, and a record with an AC1 exception sent to it
  (no other handler configured) is written without `ZQXLOGMARK`.
- **AC27** Given `tools/backfill_thumbnails.main` run with its storage faked, then `setup_logging`
  was called (root has a `RedactingFormatter` handler).

Config models
- **AC28** Given every `BaseModel` subclass defined in `config/credentials.py`, `config/schema.py`
  and `config/orchestrator_models.py` (discovered by import, not listed by hand), then
  `model_config.get("hide_input_in_errors") is True`.
- **AC29** Given `OpenAIConfig` with a malformed `api_key` containing `ZQXLOGMARK`, and separately
  each of the five credential models with a wrong-type secret field `{"v": "ZQXLOGMARK"}`, when
  validation raises, then `str(err)` and `repr(err)` do not contain `ZQXLOGMARK`.
- **AC30** Given a valid payload for each credential model, including an extra key, when validated,
  then it succeeds and the extra key is kept.

Publisher and CLI logs
- **AC31** Given the Telegram publisher and `send_photo` raising `RuntimeError("ZQXLOGMARK")`, when
  `publish` runs, then the `publisher_publish` record's `error` field equals `RuntimeError`, no
  record contains `ZQXLOGMARK`, and the returned `PublishResult.error` equals
  `sanitize_publisher_error(exc)` (pin). Given the email publisher and its SMTP send raising the
  same, then the same holds.
- **AC32** Given the CLI's normal (non-preview) path with a publish result whose `error` contains
  `ZQXLOGMARK`, when `workflow_complete` is logged, then each result carries only `success` and
  `post_id` and `ZQXLOGMARK` is absent.

Guard
- **AC33** Given synthetic sources, when the guard's scanner runs, then it flags: a log call inside a
  function defined in an `except ... as exc` body that uses `exc`; a class-body log call using an
  exception name from an enclosing handler; `format_exc()` imported with `from traceback import
  format_exc` and used in a log argument; `tb.format_exc()` after `import traceback as tb`; and a
  log call passing `sanitize_publisher_error(exc)` (moved from ALLOWED to FLAGGED). The other
  PUB-135 ALLOWED cases stay allowed.
- **AC34** Given the repository after this change, when the guard runs over
  `publisher_v2/src/publisher_v2/**/*.py`, then it reports no violation (existing test).
- **AC35** Given the repository after this change, when the guard runs over `scripts/*.py`, then it
  reports no violation.

Regression pins (behaviour already implemented; one test each)
- **AC38** `raise B from None` while handling `A`: `A` is not rendered.
- **AC39** a two-exception context cycle renders each exception once and terminates.
- **AC40** a `RedactingFormatter` without access mode leaves `/x?q=1` in an access-shaped record.
- **AC41** uvicorn's `DefaultFormatter` with colours on: the AC1 exception line shows class names
  only and `levelprefix` is kept.
- **AC42** a record with `stack_info=True` whose message is a `client_secret` key=value pair: the
  formatted line is masked and the stack part present.
- **AC43** after a second `setup_logging()`, no handler's `RedactingFormatter` wraps another
  `RedactingFormatter`.
- **AC44** `sys.excepthook(KeyboardInterrupt, ...)` delegates to `sys.__excepthook__` and writes no
  `uncaught_exception` record.

Review checks (no test)
- **AC36** Preview mode stays side-effect free: this item adds no I/O beyond log output.
- **AC37** Given this item ships, when its PR merges, then no GitHub issue is closed (none tracks it
  publicly). #319 is related only.

## Decisions

- **D1 — `PublishResult.error` is not changed by this item.** Log lines get `describe_error` only.
- **D2 — The guard's `sanitize_publisher_error` exemption is removed** for log calls. After AC31 no
  log call uses it (confirmed: with the exemption off, the scanner flags exactly `telegram.py:77`
  and `email.py:176` today).
- **D3 — Frames stay in tracebacks.** File, line and source lines come from deployed code via
  linecache; no locals are captured (no rich/better-exceptions/sentry installed). Only exception
  lines and notes are replaced.
- **D4 — Query strings are dropped from access lines, not selectively masked.** No route needs its
  query in the access log; dropping cannot miss a new parameter.
- **D5 — Own traceback renderer, not a `TracebackException` subclass.** In 3.12 the chain is built
  with the base class and does not keep the exception objects `describe_exception` needs.
- **D6 — Wrap, do not post-process, inner formatters.** The inner formatter never sees `exc_info`,
  `exc_text` or `stack_info`, so it cannot emit a raw traceback; colours and `levelprefix` survive.

## Implementation Notes

- The uvicorn CLI calls `configure_logging` in `Config.__init__` (`config.py:302`; also
  `_subprocess.py:76` for workers/reload) before `config.load()` imports the app, so the uvicorn
  handlers exist when `setup_logging` runs and can be adopted.
- uvicorn's `DefaultFormatter` uses `record.color_message` when colours are on; the final-line
  `sanitize()` covers it, and the record copy's `args` change applies to it too.
- Tests: `deepcopy(LOGGING_CONFIG)`, set `use_colors: False` on both formatters, then
  `handler.setStream(io.StringIO())` after setup. Mirror uvicorn's real call (`logger.error(msg,
  exc_info=exc)` outside an `except`).
- The pattern values in tests match no secret scanner rule; if a scanner still flags a line, add
  `# pragma: allowlist secret` rather than changing the value.
- Test files (neutral names): `publisher_v2/tests/test_log_formatter.py` (AC1–AC22),
  `publisher_v2/tests/test_log_process_hooks.py` (AC23–AC27),
  `publisher_v2/tests/test_config_models_validation_errors.py` (AC28–AC30),
  `publisher_v2/tests/test_publisher_failure_log.py` (AC31),
  `publisher_v2/tests/test_cli_workflow_complete_log.py` (AC32),
  `publisher_v2/tests/test_failure_log_guard.py` (AC33–AC35, extended in place).
- Parametrize ids must be neutral (for models: `dropbox`, `openai`, `telegram`, `smtp`, `storage`;
  for patterns: `p01`…`p24`).

## Public text (while held)

Commit messages, PR title/body, test names, ids and docstrings read as routine logging work
("route log output through one formatter", "drop query strings from access lines", "pin
third-party logger levels"), without describing the weakness or naming held items. No CHANGELOG
entry until disclosure.

## Related

- [PUB-135: Log the Exception Class, Never Its Text](PUB-135_exception-text-in-logs.md)
  (`describe_error`, `safe_error_code`, failure-log guard; shipped v77).
- PUB-016 (structured logging and redaction, archived).
- #319 (log retention) — related only, not closed by this item.

## Change Log

- 2026-12-05 — Noted that related work (including PUB-056) changes part of the premise before this
  item runs.
- 2026-12-21 — Hardened against `fccf9b2`. Credential logging in `web/service.py` already fixed by
  PUB-135. Scope: traceback rendering without messages, exception args and embedded reprs, uvicorn
  handler adoption, access-log query stripping, patterns, config-model input hiding, process hooks
  (excepthook, threading, warnings, fail-closed formatting), third-party logger levels, publisher
  and CLI logs, the guard's `scripts/` scan and blind spots. Independent architect and security
  reviews applied (17 must-fix findings). Effort S → L. Decisions D1–D6. Status Not Started.
- 2026-12-21 — Red phase: import-time `setup_logging` in `web/app.py` replaced by wrapping
  `logging.lastResort` (pytest imports `web/app.py` during collection). AC27b added. The guard's
  plain closure/class-body shapes were already flagged; the new cases use the nested forms the old
  scanner missed.
- 2026-12-21 — Green phase: AC14b added (short exception text must not alter the line;
  removal limited to the message part, length ≥ 4). `test_caption_eval_script.py`'s precondition
  that pydantic echoes the key is reversed by AC29 and updated by the test engineer.
- 2026-12-21 — Review round: code-reviewer PASS WITH NITS, security-auditor APPROVE WITH CHANGES.
  Applied: linear Telegram-shaped pattern + AC12b; nested exception args AC13b; AC9 stems add
  `token`, `access_key`, `access_key_id`, replace `pass` with `auth_pass`; AC10 adds
  `X-Amz-Security-Token`; AC11 adds `first_pass`, `pass: 5`; regression pins AC38–AC44.
- 2026-12-21 — Re-review: code-reviewer PASS WITH NITS, security-auditor APPROVE. Unpinned nits
  recorded in the summary. Status Implementation Complete.
- 2026-12-21 — Merged as PR #411 (`f67e2d0`); staging v314 verified; promoted to production v79.
  Status Done; archived.
