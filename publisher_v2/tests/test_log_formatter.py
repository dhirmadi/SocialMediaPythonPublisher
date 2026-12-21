"""The log formatter: traceback rendering, masked fields, exception arguments and uvicorn adoption.

``setup_logging`` installs one root handler and adopts the ``uvicorn`` / ``uvicorn.access``
handlers. Every test here formats through those real handlers with their streams swapped for
``io.StringIO`` after setup. Exception messages carry the marker ``ZQXLOGMARK``; a formatted line
names the exception class (plus status and code) and never repeats the message.
"""

from __future__ import annotations

import copy
import io
import logging
import logging.config
import re
import time
from collections.abc import Callable

import pytest

# Joined at runtime so repository scanners do not read fixtures as live values.
FAKE_VALUE = "v1" + "ZQX"

MARKER = "ZQXLOGMARK"
ROOT_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
LOGGER_NAME = "publisher_v2.tests.log_formatter"
CAUSE_SEPARATOR = "The above exception was the direct cause of the following exception:"
CONTEXT_SEPARATOR = "During handling of the above exception, another exception occurred:"


class Inner(Exception):
    """Innermost exception of a chain."""


class Outer(Exception):
    """Outer exception raised from ``Inner``."""


class First(Exception):
    """Exception being handled when ``Second`` is raised."""


class Second(Exception):
    """Exception raised while handling ``First``."""


class RateLimited(Exception):
    """An upstream-style error with ``status_code`` and ``code``."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.status_code = 429
        self.code = "rate_limit_exceeded"


def _raise_chained() -> None:
    try:
        raise Inner(MARKER)
    except Inner as exc:
        raise Outer(MARKER) from exc


def _chained() -> Outer:
    try:
        _raise_chained()
    except Outer as exc:
        return exc
    raise AssertionError("unreachable")


def _logger() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)


def _configured_root() -> tuple[logging.Handler, io.StringIO]:
    """Run ``setup_logging`` and point the single root handler at a fresh buffer."""
    from publisher_v2.utils.logging import setup_logging

    setup_logging()
    root = logging.getLogger()
    assert len(root.handlers) == 1
    handler = root.handlers[0]
    assert isinstance(handler, logging.StreamHandler)
    stream = io.StringIO()
    handler.setStream(stream)
    return handler, stream


def _uvicorn_config() -> dict:
    from uvicorn.config import LOGGING_CONFIG

    config = copy.deepcopy(LOGGING_CONFIG)
    for formatter in config["formatters"].values():
        formatter["use_colors"] = False
    return config


def _uvicorn_setup() -> dict[str, io.StringIO]:
    """Apply uvicorn's logging config (colours off), then ``setup_logging``; one buffer per logger."""
    from publisher_v2.utils.logging import setup_logging

    logging.config.dictConfig(_uvicorn_config())
    setup_logging()
    streams: dict[str, io.StringIO] = {}
    for name in ("uvicorn", "uvicorn.access"):
        stream = io.StringIO()
        handlers = logging.getLogger(name).handlers
        assert handlers, f"{name} has no handler"
        for handler in handlers:
            assert isinstance(handler, logging.StreamHandler)
            handler.setStream(stream)
        streams[name] = stream
    return streams


def _has_line(output: str, text: str) -> bool:
    return text in output.splitlines()


def _has_class_line(output: str, name: str) -> bool:
    """True when a line, ignoring indentation and group borders (``|``, ``+``, ``-``), is ``name``."""
    return any(re.sub(r"^[\s|+\-]*", "", line).rstrip() == name for line in output.splitlines())


# ---------------------------------------------------------------------------------------------
# Traceback rendering
# ---------------------------------------------------------------------------------------------


def _assert_chained_output(output: str) -> None:
    assert _has_line(output, "Inner"), output
    assert _has_line(output, "Outer"), output
    assert CAUSE_SEPARATOR in output
    assert '  File "' in output
    assert MARKER not in output


def test_chained_cause_traceback_shows_frames_and_class_names_only() -> None:
    """A chained traceback keeps frames and the cause separator; each exception line is its class."""
    _handler, stream = _configured_root()

    try:
        _raise_chained()
    except Outer:
        _logger().warning("x", exc_info=True)

    _assert_chained_output(stream.getvalue())


def test_logger_exception_traceback_shows_frames_and_class_names_only() -> None:
    """``logger.exception`` renders the same way as ``exc_info=True``."""
    _handler, stream = _configured_root()

    try:
        _raise_chained()
    except Outer:
        _logger().exception("x")

    _assert_chained_output(stream.getvalue())


def test_exception_line_shows_class_status_and_code() -> None:
    """The exception line is ``<Class> status=<n> code=<code>``, without module prefix or colon."""
    _handler, stream = _configured_root()

    try:
        raise RateLimited(MARKER)
    except RateLimited:
        _logger().warning("x", exc_info=True)

    output = stream.getvalue()
    assert _has_line(output, "RateLimited status=429 code=rate_limit_exceeded"), output
    assert MARKER not in output


def test_implicit_context_traceback_keeps_separator_and_class_names() -> None:
    """An exception raised while handling another keeps the context separator and both classes."""
    _handler, stream = _configured_root()

    try:
        try:
            raise First(MARKER)
        except First:
            raise Second(MARKER)  # noqa: B904 - the implicit context is what is rendered
    except Second:
        _logger().warning("x", exc_info=True)

    output = stream.getvalue()
    assert CONTEXT_SEPARATOR in output
    assert _has_line(output, "First"), output
    assert _has_line(output, "Second"), output
    assert MARKER not in output


def test_exception_group_members_render_as_class_names() -> None:
    """A group and each member render as class names."""
    _handler, stream = _configured_root()

    try:
        raise ExceptionGroup(MARKER, [ValueError(MARKER), KeyError(MARKER)])
    except ExceptionGroup:
        _logger().warning("x", exc_info=True)

    output = stream.getvalue()
    assert _has_class_line(output, "ExceptionGroup"), output
    assert _has_class_line(output, "ValueError"), output
    assert _has_class_line(output, "KeyError"), output
    assert MARKER not in output


def test_exception_notes_are_omitted() -> None:
    """Notes added to an exception are not rendered."""
    _handler, stream = _configured_root()

    try:
        error = ValueError("plain")
        error.add_note(MARKER)
        raise error
    except ValueError:
        _logger().warning("x", exc_info=True)

    output = stream.getvalue()
    assert _has_line(output, "ValueError"), output
    assert MARKER not in output


def test_precomputed_exc_text_is_not_reused() -> None:
    """A record whose ``exc_text`` was filled by a plain formatter is rendered afresh."""
    handler, stream = _configured_root()
    error = _chained()
    record = _logger().makeRecord(
        LOGGER_NAME, logging.ERROR, __file__, 1, "x", (), (type(error), error, error.__traceback__)
    )
    logging.Formatter(ROOT_FORMAT).format(record)
    assert record.exc_text and MARKER in record.exc_text

    handler.handle(record)

    output = stream.getvalue()
    assert output, "nothing was written"
    assert MARKER not in output


def test_describe_exception_does_not_walk_causes() -> None:
    """``describe_exception`` describes one level; ``describe_error`` still reports the root cause."""
    from publisher_v2.utils.logging import describe_error, describe_exception

    error = _chained()

    assert describe_exception(error) == "Outer"
    assert describe_error(error) == "Inner"


# ---------------------------------------------------------------------------------------------
# Patterns
# ---------------------------------------------------------------------------------------------

KEY_VALUE_CASES = [
    pytest.param("password=" + FAKE_VALUE, id="p01"),  # pragma: allowlist secret
    pytest.param("smtp_password: " + FAKE_VALUE, id="p02"),  # pragma: allowlist secret
    pytest.param('"password": "' + FAKE_VALUE + '"', id="p03"),  # pragma: allowlist secret
    pytest.param("PASSWORD=" + FAKE_VALUE, id="p04"),  # pragma: allowlist secret
    pytest.param("pwd=" + FAKE_VALUE, id="p05"),  # pragma: allowlist secret
    pytest.param("passwd=" + FAKE_VALUE, id="p06"),  # pragma: allowlist secret
    pytest.param("WEB_AUTH_PASS=" + FAKE_VALUE, id="p07"),  # pragma: allowlist secret
    pytest.param("client_secret=" + FAKE_VALUE, id="p08"),  # pragma: allowlist secret
    pytest.param('"client_secret": "' + FAKE_VALUE + '"', id="p09"),  # pragma: allowlist secret
    pytest.param("app_secret=" + FAKE_VALUE, id="p10"),  # pragma: allowlist secret
    pytest.param("session_secret=" + FAKE_VALUE, id="p11"),  # pragma: allowlist secret
    pytest.param("AUTH0_CLIENT_SECRET=" + FAKE_VALUE, id="p12"),  # pragma: allowlist secret
    pytest.param("api_key=" + FAKE_VALUE, id="p13"),  # pragma: allowlist secret
    pytest.param("apikey=" + FAKE_VALUE, id="p14"),  # pragma: allowlist secret
    pytest.param("access_token=" + FAKE_VALUE, id="p15"),  # pragma: allowlist secret
    pytest.param("refresh_token=" + FAKE_VALUE, id="p16"),  # pragma: allowlist secret
    pytest.param("auth_token=" + FAKE_VALUE, id="p17"),  # pragma: allowlist secret
    pytest.param("WEB_AUTH_TOKEN=" + FAKE_VALUE, id="p18"),  # pragma: allowlist secret
    pytest.param('bot_token="' + FAKE_VALUE + '"', id="p19"),  # pragma: allowlist secret
    pytest.param("ORCHESTRATOR_SERVICE_TOKEN=" + FAKE_VALUE, id="p20"),  # pragma: allowlist secret
    pytest.param('"token": "' + FAKE_VALUE + '"', id="p21"),  # pragma: allowlist secret
    pytest.param("id_token=" + FAKE_VALUE, id="p22"),  # pragma: allowlist secret
    pytest.param("R2_SECRET_ACCESS_KEY=" + FAKE_VALUE, id="p23"),  # pragma: allowlist secret
    pytest.param("AWS_ACCESS_KEY_ID=" + FAKE_VALUE, id="p24"),  # pragma: allowlist secret
]

HEADER_URL_CASES = [
    pytest.param("Authorization: Bearer " + FAKE_VALUE, id="h1"),  # pragma: allowlist secret
    pytest.param("'Authorization': 'Basic " + FAKE_VALUE + "'", id="h2"),  # pragma: allowlist secret
    # Scheme joined at runtime so repository scanners do not read the fixture as a live URL.
    pytest.param("postgres" + "://u:" + FAKE_VALUE + "@h/db", id="h3"),  # pragma: allowlist secret
    pytest.param("postgresql+asyncpg" + "://u:" + FAKE_VALUE + "@h/db", id="h4"),  # pragma: allowlist secret
    pytest.param("X-Amz-Signature=" + FAKE_VALUE, id="h5"),  # pragma: allowlist secret
    pytest.param("X-Amz-Credential=" + FAKE_VALUE, id="h6"),  # pragma: allowlist secret
    pytest.param("X-Amz-Security-Token=" + FAKE_VALUE, id="h7"),  # pragma: allowlist secret
]

PASS_THROUGH_CASES = [
    pytest.param("prompt_tokens: 120", id="n01"),
    pytest.param('"completion_tokens": 40', id="n02"),
    pytest.param('"max_output_tokens": 4000', id="n03"),
    pytest.param('"total_tokens": 9', id="n04"),
    pytest.param('"cached_tokens": 5', id="n05"),
    pytest.param("reasoning_tokens=7", id="n06"),
    pytest.param('"tokens": {"prompt": 1}', id="n07"),
    pytest.param("token_count=3", id="n08"),
    pytest.param("password_reset_url=/x", id="n09"),  # pragma: allowlist secret
    pytest.param("password_ref=x", id="n10"),  # pragma: allowlist secret
    pytest.param("bypass=1", id="n11"),
    pytest.param("first_pass=2", id="n12"),
    pytest.param("pass: 5", id="n13"),
]


def _values(cases: list) -> list[str]:
    return [case.values[0] for case in cases]


def _assert_value_masked(message: str) -> None:
    _handler, stream = _configured_root()

    _logger().warning(message)

    output = stream.getvalue()
    assert message.replace(FAKE_VALUE, "[REDACTED]") in output, output
    assert FAKE_VALUE not in output


@pytest.mark.parametrize("message", KEY_VALUE_CASES)
def test_key_value_pairs_are_masked_in_formatted_line(message: str) -> None:
    """The key and separator are kept; the value becomes ``[REDACTED]``."""
    _assert_value_masked(message)


@pytest.mark.parametrize("message", HEADER_URL_CASES)
def test_header_url_and_signature_values_are_masked(message: str) -> None:
    """Header values, URL userinfo and signature query values become ``[REDACTED]``."""
    _handler, stream = _configured_root()
    prefix, _value, suffix = message.partition(FAKE_VALUE)

    _logger().warning(message)

    output = stream.getvalue()
    assert f"{prefix}[REDACTED]{suffix}" in output, output
    assert FAKE_VALUE not in output


@pytest.mark.parametrize("message", PASS_THROUGH_CASES)
def test_counter_and_url_keys_pass_through_unchanged(message: str) -> None:
    """Counter fields and look-alike keys are left as they are."""
    _handler, stream = _configured_root()

    _logger().warning(message)

    assert stream.getvalue().endswith(f" - WARNING - {message}\n"), stream.getvalue()


def test_masking_is_idempotent() -> None:
    """Masking a masked line changes nothing; masked inputs really are masked."""
    from publisher_v2.utils.logging import sanitize

    for message in _values(KEY_VALUE_CASES) + _values(HEADER_URL_CASES):
        once = sanitize(message)
        assert FAKE_VALUE not in once, message
        assert sanitize(once) == once, message
    for message in _values(PASS_THROUGH_CASES):
        assert sanitize(sanitize(message)) == sanitize(message), message


def _timed(action: Callable[[], object]) -> float:
    start = time.perf_counter()
    action()
    return time.perf_counter() - start


def test_masking_handles_long_digit_runs_quickly() -> None:
    """Masking time grows linearly with input length, also for long digit runs."""
    from uvicorn.logging import AccessFormatter

    from publisher_v2.utils.logging import RedactingFormatter, SanitizingFilter, sanitize

    digits = "1" * 100_000
    assert "a" * 30 not in sanitize("123456789:" + "a" * 30)

    for text in (digits + ":" + "a" * 30, digits + ":" + "a" * 5, digits):
        elapsed = _timed(lambda text=text: sanitize(text))
        assert elapsed < 0.5, f"{len(text)} characters took {elapsed:.2f}s"

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    fmt = _uvicorn_config()["formatters"]["access"]["fmt"]
    handler.setFormatter(RedactingFormatter(AccessFormatter(fmt=fmt, use_colors=False), access=True))
    handler.addFilter(SanitizingFilter())
    record = _access_record("/x?" + digits, 200)

    elapsed = _timed(lambda: handler.handle(record))

    assert elapsed < 0.5, f"access line took {elapsed:.2f}s"
    assert '"GET /x HTTP/1.1" 200' in stream.getvalue()


# ---------------------------------------------------------------------------------------------
# Arguments and messages
# ---------------------------------------------------------------------------------------------


def test_exception_argument_renders_as_class_name() -> None:
    """An exception passed as a ``%s`` argument renders as its description."""
    _handler, stream = _configured_root()

    _logger().error("failed: %s", ValueError(MARKER))

    output = stream.getvalue()
    assert "failed: ValueError" in output
    assert MARKER not in output


@pytest.mark.parametrize(
    ("fmt", "args"),
    [
        pytest.param("failed: %s", ([ValueError(MARKER)],), id="list"),
        pytest.param("failed: %s", ((ValueError(MARKER),),), id="tuple"),
        pytest.param("failed: %s", ({ValueError(MARKER)},), id="set"),
        pytest.param("failed: %s %s", ("step", {"error": ValueError(MARKER)}), id="dict_value"),
    ],
)
def test_nested_exception_arguments_render_as_class_names(fmt: str, args: tuple[object, ...]) -> None:
    """Exceptions one level inside a list, tuple, set or dict argument render as their description."""
    _handler, stream = _configured_root()

    _logger().error(fmt, *args)

    output = stream.getvalue()
    assert "failed: " in output
    assert "ValueError" in output, output
    assert MARKER not in output


def test_embedded_exception_repr_is_removed() -> None:
    """A message that embeds the repr of its own ``exc_info`` exception does not repeat it."""
    _handler, stream = _configured_root()
    try:
        raise ValueError(MARKER)
    except ValueError as exc:
        error = exc
    message = (
        "Task exception was never retrieved\n"
        "future: <Task finished name='Task-1' coro=<work() done, defined at work.py:1> "
        f"exception={error!r}>"
    )

    _logger().error(message, exc_info=(type(error), error, error.__traceback__))

    output = stream.getvalue()
    assert "Task exception was never retrieved" in output
    assert MARKER not in output


def _first_line(stream: io.StringIO) -> str:
    return stream.getvalue().splitlines()[0]


_LINE_PREFIX = r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} - " + re.escape(LOGGER_NAME) + " - ERROR - "


def test_short_exception_text_leaves_message_unchanged() -> None:
    """Exception text shorter than four characters is left alone; four or more is removed from the message."""
    _handler, stream = _configured_root()
    _logger().error("code 1 at 10:11", exc_info=KeyError(1))
    assert re.fullmatch(_LINE_PREFIX + re.escape("code 1 at 10:11"), _first_line(stream)), stream.getvalue()

    _handler, stream = _configured_root()
    _logger().error("failed qzx here", exc_info=ValueError("qzx"))
    assert re.fullmatch(_LINE_PREFIX + re.escape("failed qzx here"), _first_line(stream)), stream.getvalue()

    _handler, stream = _configured_root()
    _logger().error("failed qzxw here", exc_info=ValueError("qzxw"))
    first = _first_line(stream)
    assert re.match(_LINE_PREFIX, first), stream.getvalue()
    assert "qzxw" not in stream.getvalue()


def test_log_json_fields_are_masked_in_formatted_line() -> None:
    """Keyword fields of ``log_json`` are masked in the formatted line, not only ``message``."""
    from publisher_v2.utils.logging import log_json

    _handler, stream = _configured_root()

    log_json(_logger(), logging.INFO, "evt", detail="client_secret=" + FAKE_VALUE)  # pragma: allowlist secret

    output = stream.getvalue()
    assert "client_secret=[REDACTED]" in output, output
    assert FAKE_VALUE not in output


def test_plain_record_matches_default_formatter_output() -> None:
    """A record with nothing to mask formats exactly as the default root format does."""
    handler, stream = _configured_root()
    record = _logger().makeRecord(LOGGER_NAME, logging.INFO, __file__, 10, "plain line %s", ("value",), None)
    expected = logging.Formatter(ROOT_FORMAT).format(copy.copy(record))

    handler.handle(record)

    assert stream.getvalue() == expected + "\n"


class _FormatFailure(Exception):
    """Raised by the failing inner formatter."""


class _FailingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        raise _FormatFailure(record.getMessage())


def test_formatter_failure_writes_fixed_line(capsys: pytest.CaptureFixture[str]) -> None:
    """When the inner formatter fails, the handler writes a fixed line and nothing goes to stderr."""
    from publisher_v2.utils.logging import RedactingFormatter

    handler, stream = _configured_root()
    handler.setFormatter(RedactingFormatter(_FailingFormatter()))

    _logger().error("value %s", MARKER)

    output = stream.getvalue()
    assert "log format error: _FormatFailure" in output, output
    assert MARKER not in output
    captured = capsys.readouterr()
    assert MARKER not in captured.err
    assert MARKER not in captured.out


# ---------------------------------------------------------------------------------------------
# Uvicorn
# ---------------------------------------------------------------------------------------------


def _access_record(path: str, status: int) -> logging.LogRecord:
    """A record shaped like uvicorn's access line call."""
    return logging.getLogger("uvicorn.access").makeRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("1.2.3.4:0", "GET", path, "1.1", status),
        None,
    )


def test_uvicorn_error_handler_renders_class_names_only() -> None:
    """uvicorn's ASGI failure line, logged outside ``except`` as uvicorn does, shows class names only."""
    streams = _uvicorn_setup()
    error = _chained()

    logging.getLogger("uvicorn.error").error("Exception in ASGI application\n", exc_info=error)

    output = streams["uvicorn"].getvalue()
    assert "Exception in ASGI application" in output
    assert _has_line(output, "Inner"), output
    assert _has_line(output, "Outer"), output
    assert MARKER not in output


def test_access_line_drops_query_string() -> None:
    """The access line keeps method, path, version and status and drops the query string."""
    streams = _uvicorn_setup()

    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d', "1.2.3.4:0", "GET", f"/x?q={MARKER}", "1.1", 303
    )

    output = streams["uvicorn.access"].getvalue()
    assert '"GET /x HTTP/1.1" 303' in output, output
    assert MARKER not in output


def test_access_line_without_query_matches_uvicorn_default() -> None:
    """An access line with no query string is formatted exactly as uvicorn's own formatter does."""
    from uvicorn.logging import AccessFormatter

    streams = _uvicorn_setup()
    record = _access_record("/api/images/random", 200)
    fmt = _uvicorn_config()["formatters"]["access"]["fmt"]
    expected = AccessFormatter(fmt=fmt, use_colors=False).format(copy.copy(record))

    for handler in logging.getLogger("uvicorn.access").handlers:
        handler.handle(record)

    assert streams["uvicorn.access"].getvalue() == expected + "\n"


def _uvicorn_handler_state() -> list[tuple[str, int, list[int], list[bool]]]:
    from publisher_v2.utils.logging import RedactingFormatter, SanitizingFilter

    state = []
    for name in ("uvicorn", "uvicorn.access"):
        handlers = logging.getLogger(name).handlers
        state.append(
            (
                name,
                len(handlers),
                [sum(isinstance(f, SanitizingFilter) for f in h.filters) for h in handlers],
                [isinstance(h.formatter, RedactingFormatter) for h in handlers],
            )
        )
    return state


def test_setup_logging_adopts_uvicorn_handlers_once() -> None:
    """Each uvicorn handler gets the formatter and one filter; a second setup adds nothing."""
    from publisher_v2.utils.logging import setup_logging

    _uvicorn_setup()

    first = _uvicorn_handler_state()
    for name, count, filters, wrapped in first:
        assert count >= 1, name
        assert filters == [1] * count, name
        assert wrapped == [True] * count, name

    setup_logging()

    assert _uvicorn_handler_state() == first
    assert len(logging.getLogger().handlers) == 1


def test_record_is_written_once_after_repeated_setup() -> None:
    """Calling ``setup_logging`` twice still writes each record once."""
    from publisher_v2.utils.logging import setup_logging

    setup_logging()
    _handler, stream = _configured_root()

    _logger().warning("single line")

    assert stream.getvalue().count("single line") == 1
    assert len(logging.getLogger().handlers) == 1


# ---------------------------------------------------------------------------------------------
# Regression pins
# ---------------------------------------------------------------------------------------------


class Hidden(Exception):
    """Context that ``raise ... from None`` suppresses."""


class Shown(Exception):
    """Exception raised ``from None``."""


def test_suppressed_context_is_not_rendered() -> None:
    """``raise ... from None`` hides the exception being handled."""
    _handler, stream = _configured_root()

    try:
        try:
            raise Hidden(MARKER)
        except Hidden:
            raise Shown(MARKER) from None
    except Shown:
        _logger().warning("x", exc_info=True)

    output = stream.getvalue()
    assert _has_line(output, "Shown"), output
    assert not _has_line(output, "Hidden"), output
    assert CONTEXT_SEPARATOR not in output
    assert MARKER not in output


class CycleA(Exception):
    """One half of a context cycle."""


class CycleB(Exception):
    """The other half of a context cycle."""


def test_cyclic_context_renders_once() -> None:
    """A context cycle renders each exception once and terminates."""
    _handler, stream = _configured_root()
    first, second = CycleA(MARKER), CycleB(MARKER)
    first.__context__ = second
    second.__context__ = first

    _logger().warning("x", exc_info=first)

    lines = stream.getvalue().splitlines()
    assert lines.count("CycleA") == 1, lines
    assert lines.count("CycleB") == 1, lines
    assert MARKER not in stream.getvalue()


def test_non_access_formatter_keeps_query_string() -> None:
    """Without access mode an access-shaped record keeps its query string."""
    from uvicorn.logging import AccessFormatter

    from publisher_v2.utils.logging import RedactingFormatter

    fmt = _uvicorn_config()["formatters"]["access"]["fmt"]
    formatter = RedactingFormatter(AccessFormatter(fmt=fmt, use_colors=False))

    assert '"GET /x?q=1 HTTP/1.1" 200' in formatter.format(_access_record("/x?q=1", 200))


def test_coloured_uvicorn_exception_line_shows_class_names_only() -> None:
    """With colours on, the level prefix keeps its colour and exception lines are class names."""
    from uvicorn.logging import DefaultFormatter

    from publisher_v2.utils.logging import RedactingFormatter

    formatter = RedactingFormatter(DefaultFormatter("%(levelprefix)s %(message)s", use_colors=True))
    error = _chained()
    record = _logger().makeRecord(
        "uvicorn.error", logging.ERROR, __file__, 1, "Exception in ASGI application", (), (Outer, error, None)
    )

    output = formatter.format(record)

    first = output.splitlines()[0]
    assert "\x1b[" in first and "ERROR" in first, repr(first)
    assert _has_line(output, "Inner"), output
    assert _has_line(output, "Outer"), output
    assert MARKER not in output


def test_stack_info_lines_are_pattern_masked() -> None:
    """A record with ``stack_info`` is masked and keeps its stack."""
    _handler, stream = _configured_root()

    _logger().error("client_secret=" + FAKE_VALUE, stack_info=True)  # pragma: allowlist secret

    output = stream.getvalue()
    assert "client_secret=[REDACTED]" in output, output
    assert "Stack (most recent call last):" in output
    assert FAKE_VALUE not in output


def test_repeated_setup_does_not_wrap_twice() -> None:
    """After a second setup no formatter wraps another of its own kind."""
    from publisher_v2.utils.logging import RedactingFormatter, setup_logging

    _uvicorn_setup()
    setup_logging()

    handlers = [h for name in ("", "uvicorn", "uvicorn.access") for h in logging.getLogger(name).handlers]
    assert handlers
    for handler in handlers:
        assert isinstance(handler.formatter, RedactingFormatter), handler
        assert not isinstance(getattr(handler.formatter, "inner", None), RedactingFormatter), handler
