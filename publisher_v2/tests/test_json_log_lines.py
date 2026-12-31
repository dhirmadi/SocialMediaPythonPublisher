"""Every line the application writes is one JSON object with redacted values.

The lines are read from the handlers ``setup_logging`` installs, with only the stream swapped, so
each one has passed the real filter and formatter. Names that do not exist on every branch are
imported inside the test that needs them.
"""

from __future__ import annotations

import ast
import copy
import io
import json
import logging
import logging.config
import sys
import textwrap
import warnings
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from json_lines import configured_root, events, only_line, parse_lines

LOGGER_NAME = "publisher_v2.tests.json_lines"
# Joined at runtime so repository scanners do not read fixtures as live values.
VALUE = "v1" + "ZQX"
MARKER = "ZQXLINEMARK"
REDACTED = "[REDACTED]"
MULTI_LINE = "first\nsecond\r\nthird\x0b\x85\u2028end"

SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "publisher_v2"


def _logger() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)


# --- one JSON object per line -------------------------------------------------------------------

Emit = Callable[[pytest.MonkeyPatch], str]


def _through_root(action: Callable[[], None]) -> Emit:
    def emit(_monkeypatch: pytest.MonkeyPatch) -> str:
        _handler, stream = configured_root()
        action()
        return stream.getvalue()

    return emit


def _emit_log_json() -> None:
    from publisher_v2.utils.logging import log_json

    log_json(_logger(), logging.INFO, "evt", count=3)


def _emit_warning() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("always")
        warnings.warn("old call", UserWarning, stacklevel=1)


def _emit_traceback() -> None:
    try:
        raise ValueError(MARKER)
    except ValueError:
        _logger().exception("failed")


def _emit_log_json_traceback() -> None:
    from publisher_v2.utils.logging import log_json

    try:
        raise ValueError(MARKER)
    except ValueError:
        log_json(_logger(), logging.ERROR, "failed_event", exc_info=True)


def _emit_uvicorn_error(_monkeypatch: pytest.MonkeyPatch) -> str:
    from uvicorn.config import LOGGING_CONFIG

    from publisher_v2.utils.logging import setup_logging

    logging.config.dictConfig(copy.deepcopy(LOGGING_CONFIG))
    setup_logging()
    stream = io.StringIO()
    for handler in logging.getLogger("uvicorn").handlers:
        assert isinstance(handler, logging.StreamHandler)
        handler.setStream(stream)
    logging.getLogger("uvicorn.error").info("Started server process [%d]", 7)
    return stream.getvalue()


def _emit_last_resort(monkeypatch: pytest.MonkeyPatch) -> str:
    stream = io.StringIO()
    # ``lastResort`` writes to whatever ``sys.stderr`` is at emit time.
    monkeypatch.setattr(sys, "stderr", stream)
    logging.getLogger().handlers.clear()
    _logger().warning("before setup")
    return stream.getvalue()


@pytest.mark.parametrize(
    ("emit", "level", "logger", "message", "has_traceback"),
    [
        pytest.param(_through_root(_emit_log_json), "INFO", LOGGER_NAME, "evt", False, id="log_json"),
        pytest.param(
            _through_root(lambda: _logger().info("plain")), "INFO", LOGGER_NAME, "plain", False, id="plain_logger"
        ),
        pytest.param(
            _through_root(lambda: _logger().warning('%s has "%d"', "name", 4)),
            "WARNING",
            LOGGER_NAME,
            'name has "4"',
            False,
            id="args",
        ),
        pytest.param(_through_root(_emit_warning), "WARNING", "py.warnings", None, False, id="warning"),
        pytest.param(
            _through_root(lambda: _logger().error(MULTI_LINE)),
            "ERROR",
            LOGGER_NAME,
            MULTI_LINE,
            False,
            id="multi_line_message",
        ),
        pytest.param(_through_root(_emit_traceback), "ERROR", LOGGER_NAME, "failed", True, id="traceback"),
        pytest.param(
            _through_root(_emit_log_json_traceback), "ERROR", LOGGER_NAME, "failed_event", True, id="log_json_traceback"
        ),
        pytest.param(
            _emit_uvicorn_error, "INFO", "uvicorn.error", "Started server process [7]", False, id="uvicorn_error"
        ),
        pytest.param(_emit_last_resort, "WARNING", LOGGER_NAME, "before setup", False, id="last_resort"),
    ],
)
def test_every_line_is_one_json_object(
    monkeypatch: pytest.MonkeyPatch, emit: Emit, level: str, logger: str, message: str | None, has_traceback: bool
) -> None:
    """Whatever writes it, a line is one JSON object with a UTC timestamp, level, logger and message."""
    before = datetime.now(UTC)
    output = emit(monkeypatch)
    after = datetime.now(UTC)

    entry = only_line(output)
    assert entry["level"] == level
    assert entry["logger"] == logger
    if message is None:
        assert "UserWarning: old call" in entry["message"]
    else:
        assert entry["message"] == message
    timestamp = datetime.fromisoformat(entry["timestamp"])
    assert timestamp.utcoffset() == timedelta(0)
    assert before - timedelta(seconds=1) <= timestamp <= after + timedelta(seconds=1)
    if has_traceback:
        assert '  File "' in entry["traceback"]
        assert "ValueError" in entry["traceback"].splitlines()
        assert MARKER not in output
    else:
        assert "traceback" not in entry


def test_format_failure_line_is_json(capsys: pytest.CaptureFixture[str]) -> None:
    """A record that cannot be formatted becomes the fixed ERROR line, without the record's content."""
    _handler, stream = configured_root()

    _logger().info("count %d", MARKER)

    output = stream.getvalue()
    entry = only_line(output)
    timestamp = entry.pop("timestamp")
    assert datetime.fromisoformat(timestamp).utcoffset() == timedelta(0)
    assert entry == {"level": "ERROR", "logger": LOGGER_NAME, "message": "log format error", "error": "TypeError"}
    assert MARKER not in output
    captured = capsys.readouterr()
    assert MARKER not in captured.err + captured.out


# --- log_json fields ----------------------------------------------------------------------------


class _Collect(logging.Handler):
    """Keeps the text of each record as ``caplog`` readers see it."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


@pytest.fixture
def collected() -> Any:
    handler = _Collect()
    _logger().addHandler(handler)
    yield handler.messages
    _logger().removeHandler(handler)


def test_log_json_fields_are_top_level(collected: list[str]) -> None:
    """Fields sit next to ``message`` with their JSON types; the record's own text stays a JSON string."""
    from publisher_v2.utils.logging import log_json

    _handler, stream = configured_root()
    fields: dict[str, Any] = {
        "count": 3,
        "ratio": 0.5,
        "ok": True,
        "nothing": None,
        "names": ["a", "b"],
        "nested": {"x": {"y": 1}},
        "correlation_id": "line-id",
    }

    log_json(_logger(), logging.INFO, "evt_name", **fields)
    log_json(_logger(), logging.INFO, "evt_bare")
    log_json(_logger(), logging.INFO, "evt_stamped", timestamp="2026-01-02T03:04:05+00:00")

    full, bare, stamped = parse_lines(stream.getvalue())
    timestamp = full.pop("timestamp")
    assert datetime.fromisoformat(timestamp).utcoffset() == timedelta(0)
    assert full == {"level": "INFO", "logger": LOGGER_NAME, "message": "evt_name", **fields}
    assert set(bare) == {"timestamp", "level", "logger", "message"}, "no ID is written when there is none"
    assert stamped["timestamp"] == "2026-01-02T03:04:05+00:00"

    text = json.loads(collected[0])
    assert text == {"timestamp": timestamp, "message": "evt_name", **fields}


def test_owned_keys_are_not_overwritten() -> None:
    """A field named like a key the formatter writes is kept under ``field_<name>``."""
    from publisher_v2.utils.logging import log_json

    _handler, stream = configured_root()
    fields: dict[str, Any] = {"traceback": "own traceback", "stack": "own stack"}

    log_json(_logger(), logging.WARNING, "evt", **fields)
    try:
        raise ValueError("plain")
    except ValueError:
        log_json(_logger(), logging.ERROR, "evt", exc_info=True, **fields)

    plain, failed = parse_lines(stream.getvalue())
    for entry, level in ((plain, "WARNING"), (failed, "ERROR")):
        assert (entry["level"], entry["logger"]) == (level, LOGGER_NAME)
        assert entry["field_traceback"] == "own traceback"
        assert entry["field_stack"] == "own stack"
        assert "stack" not in entry
    assert "traceback" not in plain
    assert "ValueError" in failed["traceback"].splitlines()


class _Opaque:
    """Not a JSON type; its text must not reach the line."""

    def __repr__(self) -> str:
        return MARKER

    __str__ = __repr__


@pytest.mark.parametrize(
    ("value", "written"),
    [
        pytest.param(_Opaque(), "_Opaque", id="object"),
        pytest.param({"inner": [_Opaque()]}, {"inner": ["_Opaque"]}, id="nested"),
        pytest.param(b"abc", "bytes", id="bytes"),
        pytest.param({1}, "set", id="set"),
        pytest.param(Decimal("1.5"), "Decimal", id="decimal"),
        pytest.param(date(2026, 1, 2), "date", id="date"),
    ],
)
def test_unserialisable_value_is_written_as_type_name(value: object, written: object) -> None:
    """A value that is not a JSON type is written as its type name, and the call does not raise."""
    from publisher_v2.utils.logging import log_json

    _handler, stream = configured_root()

    log_json(_logger(), logging.INFO, "evt", field=value, other=1)

    output = stream.getvalue()
    entry = only_line(output)
    assert entry["field"] == written
    assert (entry["message"], entry["other"]) == ("evt", 1)
    assert MARKER not in output


def test_non_finite_numbers_are_written_as_strings(collected: list[str]) -> None:
    """NaN and the infinities, which JSON does not have, are written as strings at any depth."""
    from publisher_v2.utils.logging import log_json

    _handler, stream = configured_root()
    nan, inf = float("nan"), float("inf")

    log_json(_logger(), logging.INFO, "evt", ratio=nan, high=inf, nested={"items": [-inf, 1.5]})

    expected = {"ratio": "NaN", "high": "Infinity", "nested": {"items": ["-Infinity", 1.5]}}
    entry = only_line(stream.getvalue())
    assert {key: entry[key] for key in expected} == expected
    text = only_line(collected[0] + "\n")
    assert {key: text[key] for key in expected} == expected


class _TouchyError(Exception):
    """Raised by reading ``_Touchy.status_code``."""


class _Touchy(Exception):
    """An exception value that cannot be described; ``reads`` counts the attempts."""

    reads = 0

    @property
    def status_code(self) -> int:
        type(self).reads += 1
        raise _TouchyError(MARKER)


def _too_deep() -> object:
    value: list[Any] = []
    for _ in range(20_000):
        value = [value]
    return value


def _own_member() -> object:
    value: dict[str, Any] = {}
    value["self"] = value
    return value


@pytest.mark.parametrize(
    ("build", "error"),
    [
        pytest.param(_too_deep, "RecursionError", id="too_deep"),
        pytest.param(_own_member, "RecursionError", id="self_referencing"),
        pytest.param(lambda: 10**5000, "ValueError", id="huge_int"),
        pytest.param(_Touchy, "_TouchyError", id="property_raises"),
    ],
)
def test_unprintable_fields_do_not_raise(build: Callable[[], object], error: str, collected: list[str]) -> None:
    """The event is written with the error's class instead of its fields; a disabled level reads nothing."""
    from publisher_v2.utils.logging import log_json

    _handler, stream = configured_root()

    log_json(_logger(), logging.WARNING, "evt", field=build(), other=1)

    output = stream.getvalue()
    entry = only_line(output)
    assert set(entry) == {"timestamp", "level", "logger", "message", "fields_error"}
    assert (entry["level"], entry["message"], entry["fields_error"]) == ("WARNING", "evt", error)
    assert MARKER not in output
    text = json.loads(collected[0])
    assert (text["message"], text["fields_error"]) == ("evt", error)

    reads = _Touchy.reads
    log_json(_logger(), logging.DEBUG, "evt_disabled", field=build())
    assert stream.getvalue() == output
    assert _Touchy.reads == reads

    # The exception being logged is not lost with the fields.
    _handler, stream = configured_root()
    try:
        raise LookupError(MARKER)
    except LookupError:
        log_json(_logger(), logging.ERROR, "evt_failed", exc_info=True, field=build())
    entry = only_line(stream.getvalue())
    assert (entry["level"], entry["message"], entry["fields_error"]) == ("ERROR", "evt_failed", error)
    assert "LookupError" in entry["traceback"].splitlines()
    assert "field" not in entry
    assert MARKER not in stream.getvalue()


# --- redaction before serialisation -------------------------------------------------------------

AWKWARD_TEXTS = [
    pytest.param('token={}" end', id="quote_after"),
    pytest.param('api_key={}\\" tail', id="backslash_and_quote_after"),
    pytest.param("first\nclient_secret={}\nlast", id="newlines_around"),  # pragma: allowlist secret
    pytest.param('body "password": "{}", "user": "x"', id="json_text"),  # pragma: allowlist secret
    pytest.param('C:\\dir\\new token={} "quoted" \\', id="backslashes"),
]


def _emit_field(text: str) -> str:
    from publisher_v2.utils.logging import log_json

    log_json(_logger(), logging.INFO, "evt", detail=text)
    return "detail"


def _emit_nested_field(text: str) -> str:
    from publisher_v2.utils.logging import log_json

    log_json(_logger(), logging.INFO, "evt", outer={"items": [text]})
    return "outer"


def _emit_event(text: str) -> str:
    from publisher_v2.utils.logging import log_json

    log_json(_logger(), logging.INFO, text)
    return "message"


def _emit_plain(text: str) -> str:
    _logger().info(text)
    return "message"


def _emit_argument(text: str) -> str:
    _logger().info("%s", text)
    return "message"


@pytest.mark.parametrize("emit", [_emit_field, _emit_nested_field, _emit_event, _emit_plain, _emit_argument])
@pytest.mark.parametrize("template", AWKWARD_TEXTS)
def test_values_with_quotes_are_masked_and_line_parses(template: str, emit: Callable[[str], str]) -> None:
    """The value is masked, the text around it is kept exactly, and the line is still JSON."""
    _handler, stream = configured_root()

    key = emit(template.replace("{}", VALUE))

    output = stream.getvalue()
    assert VALUE not in output
    written = only_line(output)[key]
    # A backslash directly after the value belongs to it as far as the pattern is concerned.
    expected = template.replace("{}\\", REDACTED).replace("{}", REDACTED)
    if emit in (_emit_field, _emit_nested_field, _emit_event):
        # In a ``log_json`` entry only a plain space ends a value, so a newline and what follows go with it.
        expected = expected.replace(f"{REDACTED}\nlast", REDACTED)
    assert written == ({"items": [expected]} if emit is _emit_nested_field else expected)


#: Whitespace that is not the plain space, control separators included.
INNER_WHITESPACE = ["\n", "\t", "\r", "\x0b", "\x0c", "\x1c", "\x1f", "\x85", "\xa0", "\u2028", "\u3000"]


@pytest.mark.parametrize("emit", [_emit_field, _emit_nested_field, _emit_event])
@pytest.mark.parametrize("space", INNER_WHITESPACE, ids=lambda space: f"u{ord(space):04x}")
@pytest.mark.parametrize(
    ("before", "after"),
    [
        pytest.param("client_" + "sec" + "ret=", " end", id="key_value"),
        pytest.param("db://user:", "@host/db", id="url_userinfo"),
        pytest.param("authorization: bearer ", " end", id="bearer"),
        pytest.param("session" + "id=", "; path=/", id="session_cookie"),
        pytest.param("X-Amz-" + "Signature=", "&x=1", id="signature"),
        pytest.param("https://api.telegram.org/bot", "/sendPhoto", id="bot_url"),
        pytest.param("access_" + "key_id=", " end", id="s3_id"),
        pytest.param("sec" + "ret_access_" + "key=", " end", id="s3_key"),
    ],
)
def test_values_with_inner_whitespace_are_masked(
    before: str, after: str, space: str, emit: Callable[[str], str]
) -> None:
    """Whitespace inside a value does not end it: the part behind it is masked too."""
    _handler, stream = configured_root()
    tail = VALUE + "b" * 20

    key = emit(f"kept {before}{VALUE}{space}{tail}{after}")

    output = stream.getvalue()
    assert VALUE not in output
    assert "b" * 20 not in output
    expected = f"kept {before}{REDACTED}{after}"
    assert only_line(output)[key] == ({"items": [expected]} if emit is _emit_nested_field else expected)


@pytest.mark.parametrize("emit", [_emit_field, _emit_nested_field, _emit_event])
@pytest.mark.parametrize(
    "before",
    [
        pytest.param("authorization: bearer\n", id="after_scheme"),
        pytest.param("authorization:\nbearer ", id="before_scheme"),
        pytest.param("pass" + "word\n= ", id="before_equals"),
        pytest.param("session" + "id\n= ", id="session_before_equals"),
        pytest.param("access_" + "key_id\n", id="s3_id"),
    ],
)
def test_values_with_whitespace_at_the_separator_are_masked(before: str, emit: Callable[[str], str]) -> None:
    """A newline between a key and its value does not hide the value from the masking."""
    _handler, stream = configured_root()
    value = VALUE + "b" * 20

    key = emit(f"kept {before}{value} end")

    output = stream.getvalue()
    assert VALUE not in output
    assert "b" * 20 not in output
    written = only_line(output)[key]
    text = written["items"][0] if emit is _emit_nested_field else written
    assert text.startswith("kept ") and text.endswith("REDACTED] end"), text


def _names() -> list[str]:
    """Sensitive key names, joined at runtime for the repository scanners."""
    word, hidden, key = "pass" + "word", "sec" + "ret", "api_" + "key"
    return [
        word,
        "smtp_" + word,
        "pass" + "wd",
        "web_auth_" + "pass",
        key,
        "AUTH0_CLIENT_" + hidden.upper(),
        "bot_" + "tok" + "en",
        "access_" + "key_id",
        "Authorization",
        "session" + "id",
        "csrf" + "tok" + "en",
        "ds_user_id",
        "r2access_" + "key_id",
        "r2" + hidden + "_access_" + "key",
        word + ":",
        "bot_" + "tok" + "en = ",
        key + "=",
        "Authorization: ",
    ]


@pytest.mark.parametrize("name", _names())
def test_sensitive_keys_are_masked_at_any_depth(name: str, collected: list[str]) -> None:
    """The value under a sensitive key is replaced whatever its type or depth; look-alike keys are kept."""
    from publisher_v2.utils.logging import log_json

    _handler, stream = configured_root()
    fields: dict[str, Any] = {
        name: VALUE,
        "outer": {"plain": "kept", name: {"inner": VALUE}},
        "items": [{name: [VALUE]}, ({name: 12345678},)],
        "empty": [{name: None}, {name: False}, {name: "[OPENAI_KEY_REDACTED]"}],
        "total_tokens": 9,
        "pass" + "word_reset_url": "/x",
    }

    log_json(_logger(), logging.INFO, "evt", **fields)

    output = stream.getvalue()
    expected = {
        name: REDACTED,
        "outer": {"plain": "kept", name: REDACTED},
        "items": [{name: REDACTED}, [{name: REDACTED}]],
        "empty": [{name: None}, {name: False}, {name: "[OPENAI_KEY_REDACTED]"}],
        "total_tokens": 9,
        "pass" + "word_reset_url": "/x",
    }
    entry = only_line(output)
    assert {key: entry[key] for key in expected} == expected
    assert VALUE not in output
    assert "12345678" not in output
    assert VALUE not in collected[0], "the record's own text is masked too"
    assert json.loads(collected[0])["outer"] == expected["outer"]


def test_exception_text_is_removed_from_fields() -> None:
    """Fields keep no text of the logged exception chain; an exception as a value is described."""
    from publisher_v2.utils.logging import log_json

    _handler, stream = configured_root()
    cause = KeyError(MARKER + "-cause")
    error = ValueError(MARKER + " outer")
    error.__cause__ = cause

    log_json(
        _logger(),
        logging.ERROR,
        f"evt {error}",
        exc_info=error,
        detail=f"failed: {error} (kept)",
        nested={"items": [f"because {cause!r}"]},
    )
    log_json(
        _logger(),
        logging.ERROR,
        "evt_own_keys",
        exc_info=error,
        timestamp=f"at {error} (kept)",
        correlation_id=f"id {cause!r} (kept)",
    )
    log_json(_logger(), logging.ERROR, "evt_values", error=ValueError(MARKER), items=[{"e": KeyError(MARKER)}])
    log_json(_logger(), logging.ERROR, "evt_short", exc_info=ValueError("qzx"), detail="failed qzx here")

    output = stream.getvalue()
    assert MARKER not in output
    chained, own_keys, values, short = parse_lines(output)
    assert own_keys["timestamp"].startswith("at ") and own_keys["timestamp"].endswith(" (kept)")
    assert own_keys["correlation_id"].startswith("id ") and own_keys["correlation_id"].endswith(" (kept)")
    assert chained["message"].startswith("evt ")
    assert chained["detail"].startswith("failed: ") and chained["detail"].endswith(" (kept)")
    assert chained["nested"]["items"][0].startswith("because ")
    assert {"KeyError", "ValueError"} <= set(chained["traceback"].splitlines())
    assert (values["error"], values["items"]) == ("ValueError", [{"e": "KeyError"}])
    assert short["detail"] == "failed qzx here", "text under four characters is left alone"


# --- former ``extra=`` fields ---------------------------------------------------------------------


def test_former_extra_fields_are_written(tmp_path: Path) -> None:
    """The static-config and posted-state warnings carry their fields in the line."""
    from publisher_v2.config.static_loader import load_static_config
    from publisher_v2.utils import state

    (tmp_path / "ai_prompts.yaml").write_text("- a\n- list\n", encoding="utf-8")
    (tmp_path / "platform_limits.yaml").write_text("key: [open\n", encoding="utf-8")
    (tmp_path / "preview_text.yaml").write_text("{}\n", encoding="utf-8")
    (tmp_path / "service_limits.yaml").write_text("{}\n", encoding="utf-8")
    cache = state._cache_path()
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text("[]", encoding="utf-8")
    _handler, stream = configured_root()

    load_static_config(str(tmp_path))
    assert state.load_posted() == (set(), set())

    output = stream.getvalue()
    [missing] = events(output, "Static config file missing")
    assert missing["path"] == str(tmp_path / "web_ui_text.en.yaml")
    [not_mapping] = events(output, "Static config file did not contain a mapping; ignoring")
    assert not_mapping["path"] == str(tmp_path / "ai_prompts.yaml")
    [failed] = events(output, "Failed to load static config file")
    assert failed["path"] == str(tmp_path / "platform_limits.yaml")
    assert failed["error_type"] == "ParserError"
    [shape] = events(output, "posted_state_unexpected_shape")
    assert shape["type"] == "list"
    assert {e["level"] for e in (missing, not_mapping, failed, shape)} == {"WARNING"}


# --- login email ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "masked"),
    [
        ("evert@example.com", "e***@example.com"),
        ("a@b.example", "a***@b.example"),
        ("no-at-sign", "***"),
        ("@example.com", "***"),
        ("name@", "***"),
        ("@", "***"),
        ("a@b@example.com", "***"),
        ("", "***"),
        (None, "***"),
        (42, "***"),
        (["a@example.com"], "***"),
        ("a@Sub-1.Example.com", "a***@Sub-1.Example.com"),
        ("a@" + "d" * 253, "a***@" + "d" * 253),
        ("a@" + "d" * 254, "***"),
        ("a@example.com\n", "***"),
        ("a@example.com name", "***"),
        ("a@example.com/path", "***"),
        ("a@ex\u00e4mple.com", "***"),
        ("a@[127.0.0.1]", "***"),
    ],
)
def test_mask_email(value: object, masked: str) -> None:
    """First character and domain of a usable address; ``***`` for anything else."""
    from publisher_v2.utils.logging import mask_email

    assert mask_email(value) == masked


# --- logger calls ---------------------------------------------------------------------------------

_METHODS = frozenset({"debug", "info", "warning", "warn", "error", "exception", "critical", "log"})


def _is_logger(node: ast.expr) -> bool:
    """``logger``, ``self._logger``, ``logging`` or ``logging.getLogger(...)``."""
    if isinstance(node, ast.Call):
        return isinstance(node.func, ast.Attribute) and node.func.attr == "getLogger"
    name = node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""
    return "log" in name.lower()


def _logger_call_offences(source: str) -> list[tuple[int, str]]:
    """Lines of logger-method calls that take an f-string or ``extra=``."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _METHODS):
            continue
        if not _is_logger(node.func.value):
            continue
        if any(isinstance(part, ast.JoinedStr) for arg in node.args for part in ast.walk(arg)):
            found.append((node.lineno, "f-string"))
        if any(keyword.arg == "extra" for keyword in node.keywords):
            found.append((node.lineno, "extra"))
    return found


def test_no_fstring_or_extra_in_logger_calls() -> None:
    """Logger calls take neither; ``log_json`` itself, which hands its fields to the formatter, is exempt."""
    sample = textwrap.dedent(
        """
        logger.info(f"a {b}")
        self._logger.log(10, "a", extra={"b": 1})
        logging.getLogger("x").warning("a" + f"{b}")
        logger.info("a %s", b)
        parser.error(f"a {b}")
        """
    )
    assert _logger_call_offences(sample) == [(2, "f-string"), (3, "extra"), (4, "f-string")]

    files = sorted(SRC_ROOT.rglob("*.py"))
    assert len(files) > 50
    offences = []
    for path in files:
        relative = path.relative_to(SRC_ROOT).as_posix()
        for line, kind in _logger_call_offences(path.read_text(encoding="utf-8")):
            if relative == "utils/logging.py" and kind == "extra":
                continue
            offences.append(f"{relative}:{line} {kind}")
    assert offences == []
