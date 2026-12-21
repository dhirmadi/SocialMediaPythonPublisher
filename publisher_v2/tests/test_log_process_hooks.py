"""Process-wide logging set up by ``setup_logging``: exception hooks, warnings and logger levels.

Uncaught exceptions (main thread and other threads) and warnings are routed through the root
handler, so they get the same formatting as every other line. Exception messages carry the
marker ``ZQXLOGMARK``; the formatted output names classes only.
"""

from __future__ import annotations

import io
import logging
import sys
import threading
import warnings

import pytest

# Joined at runtime so repository scanners do not read fixtures as live values.
FAKE_VALUE = "v1" + "ZQX"

MARKER = "ZQXLOGMARK"
PINNED_LOGGERS = ("openai", "botocore", "aiobotocore", "urllib3", "authlib")


class Inner(Exception):
    """Innermost exception of a chain."""


class Outer(Exception):
    """Outer exception raised from ``Inner``."""


def _raise_chained() -> None:
    try:
        raise Inner(MARKER)
    except Inner as exc:
        raise Outer(MARKER) from exc


def _configured_root(level: int = logging.INFO) -> io.StringIO:
    from publisher_v2.utils.logging import setup_logging

    setup_logging(level)
    root = logging.getLogger()
    assert len(root.handlers) == 1
    handler = root.handlers[0]
    assert isinstance(handler, logging.StreamHandler)
    stream = io.StringIO()
    handler.setStream(stream)
    return stream


def _assert_uncaught_output(output: str, err: str) -> None:
    assert "CRITICAL" in output, output
    assert "uncaught_exception" in output, output
    lines = output.splitlines()
    assert "Inner" in lines, output
    assert "Outer" in lines, output
    assert MARKER not in output
    assert MARKER not in err


def test_uncaught_exception_is_logged_with_class_names_only(capsys: pytest.CaptureFixture[str]) -> None:
    """``sys.excepthook`` logs ``uncaught_exception`` at CRITICAL through the root handler."""
    stream = _configured_root()
    try:
        _raise_chained()
    except Outer as exc:
        error = exc

    sys.excepthook(type(error), error, error.__traceback__)

    _assert_uncaught_output(stream.getvalue(), capsys.readouterr().err)


def test_thread_exception_is_logged_with_class_names_only(capsys: pytest.CaptureFixture[str]) -> None:
    """An exception escaping a thread is logged the same way."""
    stream = _configured_root()

    thread = threading.Thread(target=_raise_chained, name="log-hook-thread")
    thread.start()
    thread.join()

    _assert_uncaught_output(stream.getvalue(), capsys.readouterr().err)


def test_warnings_are_routed_through_logging(capsys: pytest.CaptureFixture[str]) -> None:
    """``warnings.warn`` reaches the root handler as a ``py.warnings`` record, masked like any line."""
    stream = _configured_root()
    message = "ZQX client_secret=" + FAKE_VALUE  # pragma: allowlist secret

    with warnings.catch_warnings():
        warnings.simplefilter("always")
        warnings.warn(message, UserWarning, stacklevel=1)

    output = stream.getvalue()
    assert "py.warnings" in output, output
    assert "client_secret=[REDACTED]" in output, output
    assert FAKE_VALUE not in output
    assert "ZQX" not in capsys.readouterr().err


def test_third_party_logger_levels_are_pinned() -> None:
    """Third-party loggers sit at WARNING after setup, also when setup asks for DEBUG."""
    from publisher_v2.utils.logging import setup_logging

    setup_logging()
    assert {name: logging.getLogger(name).level for name in PINNED_LOGGERS} == dict.fromkeys(
        PINNED_LOGGERS, logging.WARNING
    )

    setup_logging(logging.DEBUG)
    assert {name: logging.getLogger(name).level for name in PINNED_LOGGERS} == dict.fromkeys(
        PINNED_LOGGERS, logging.WARNING
    )


class _FakeStorage:
    """Stand-in for the managed storage the backfill tool builds from the environment."""

    async def list_images_with_hashes(self, prefix: str) -> list[tuple[str, str]]:
        return []

    async def aclose(self) -> None:
        return None


def test_backfill_thumbnails_main_configures_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    """The backfill tool configures logging before it runs."""
    from publisher_v2.tools import backfill_thumbnails

    monkeypatch.setattr(backfill_thumbnails, "build_managed_storage_from_env", lambda: _FakeStorage())

    assert backfill_thumbnails.main(["--prefix", "tenant/instance"]) == 0

    from publisher_v2.utils.logging import RedactingFormatter

    assert any(isinstance(h.formatter, RedactingFormatter) for h in logging.getLogger().handlers)


def test_last_resort_handler_uses_redacting_formatter(monkeypatch: pytest.MonkeyPatch) -> None:
    """The handler used when no other handler is configured formats like the configured ones."""
    from publisher_v2.utils.logging import RedactingFormatter, SanitizingFilter

    handler = logging.lastResort
    assert handler is not None
    assert isinstance(handler.formatter, RedactingFormatter)
    assert sum(isinstance(f, SanitizingFilter) for f in handler.filters) == 1

    stream = io.StringIO()
    # ``lastResort`` writes to whatever ``sys.stderr`` is at emit time.
    monkeypatch.setattr(sys, "stderr", stream)
    logging.getLogger().handlers.clear()
    logger = logging.getLogger("publisher_v2.tests.last_resort")
    monkeypatch.setattr(logger, "propagate", True)
    try:
        _raise_chained()
    except Outer:
        logger.error("x", exc_info=True)

    output = stream.getvalue()
    lines = output.splitlines()
    assert "Inner" in lines, output
    assert "Outer" in lines, output
    assert MARKER not in output


def test_keyboard_interrupt_keeps_default_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    """An interrupt goes to the interpreter's default hook and is not logged as uncaught."""
    stream = _configured_root()
    calls: list[type[BaseException]] = []
    monkeypatch.setattr(sys, "__excepthook__", lambda exc_type, _exc, _tb: calls.append(exc_type))

    sys.excepthook(KeyboardInterrupt, KeyboardInterrupt(), None)

    assert calls == [KeyboardInterrupt]
    assert "uncaught_exception" not in stream.getvalue()
