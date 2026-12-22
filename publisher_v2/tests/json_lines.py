"""Read the log output of the configured handlers: one JSON object per physical line.

Not collected (no ``test_`` prefix). ``configured_root`` runs the real ``setup_logging`` and swaps
only the stream of the handler it installed, so what is parsed went through the real filter and
formatter.
"""

from __future__ import annotations

import io
import json
import logging
from typing import Any

import pytest


def _no_constants(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def parse_lines(output: str) -> list[dict[str, Any]]:
    """Every physical line of ``output`` as a JSON object; fails the test on any other line."""
    if not output:
        return []
    assert output.endswith("\n"), f"last line is not terminated: {output[-300:]!r}"
    entries: list[dict[str, Any]] = []
    for line in output[:-1].split("\n"):
        try:
            entry = json.loads(line, parse_constant=_no_constants)
        except ValueError:
            pytest.fail(f"not one JSON object per line: {line[:300]!r}")
        assert isinstance(entry, dict), f"not a JSON object: {line[:300]!r}"
        entries.append(entry)
    assert len(output.splitlines()) == len(entries), f"unescaped line separator in {output[:300]!r}"
    return entries


def only_line(output: str) -> dict[str, Any]:
    """The single line of ``output`` as a JSON object."""
    assert output, "nothing was written"
    entries = parse_lines(output)
    assert len(entries) == 1, f"expected one line, got {len(entries)}: {output[:600]!r}"
    return entries[0]


def events(output: str, message: str) -> list[dict[str, Any]]:
    """The lines whose ``message`` is ``message``."""
    return [entry for entry in parse_lines(output) if entry.get("message") == message]


def configured_root(level: int = logging.INFO) -> tuple[logging.Handler, io.StringIO]:
    """Run ``setup_logging`` and point the single root handler at a fresh buffer."""
    from publisher_v2.utils.logging import setup_logging

    setup_logging(level)
    root = logging.getLogger()
    assert len(root.handlers) == 1
    handler = root.handlers[0]
    assert isinstance(handler, logging.StreamHandler)
    stream = io.StringIO()
    handler.setStream(stream)
    return handler, stream
