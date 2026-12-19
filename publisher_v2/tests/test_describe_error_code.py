"""``describe_error`` prints an error's class, HTTP status and API code; ``safe_error_code`` filters the code.

A code is printed as-is only when it is a plain token (letters and underscores, or a three-digit
number). Any other non-empty string prints as ``code=unrecognised``; anything that is not a string
prints no code at all.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from publisher_v2.core.exceptions import AIServiceError
from publisher_v2.utils.logging import describe_error

MARKER = "ZQXEXCMESSAGE"


class _CodedError(Exception):
    """An upstream-style error carrying ``status_code`` and ``code``, with the marker in its message."""

    def __init__(self, code: Any, status_code: int | None = None) -> None:
        super().__init__(f"upstream said {MARKER}")
        self.code = code
        self.status_code = status_code


class _StrSubclass(str):
    """A ``str`` subclass instance: never printed, even when its text looks like a token."""


TOKEN_CODES = ["rate_limit_exceeded", "NoSuchKey", "PreconditionFailed", "invalid_api_key", "404"]

UNUSUAL_CODES = [
    pytest.param(f"{MARKER} x", id="space_and_marker"),
    pytest.param("a\nb", id="inner_newline"),
    pytest.param("abc\n", id="trailing_newline"),
    pytest.param("a" * 49, id="letters_49"),
    pytest.param("sk" + "-" + "a" * 48, id="dash_shaped"),
    pytest.param("AKIA" + "A" * 16 + "1", id="letters_and_digit"),
    pytest.param(_StrSubclass("NoSuchKey"), id="str_subclass"),
]

NO_CODE_VALUES = [
    pytest.param(None, id="none"),
    pytest.param("", id="empty"),
    pytest.param(429, id="int"),
    pytest.param({"code": MARKER}, id="dict"),
]


@pytest.mark.parametrize("code", TOKEN_CODES)
def test_describe_error_keeps_token_codes(code: str) -> None:
    """A token-shaped code is printed unchanged after the class and status."""
    out = describe_error(_CodedError(code, status_code=429))

    assert out == f"_CodedError status=429 code={code}"
    assert out.endswith(f"code={code}")
    assert MARKER not in out


@pytest.mark.parametrize("code", UNUSUAL_CODES)
def test_describe_error_unusual_code_is_unrecognised(code: str) -> None:
    """Any non-token code string prints as ``code=unrecognised`` and never as itself."""
    out = describe_error(_CodedError(code, status_code=429))

    assert "code=unrecognised" in out, out
    assert str.__str__(code) not in out
    assert out == "_CodedError status=429 code=unrecognised"
    assert MARKER not in out


@pytest.mark.parametrize("code", NO_CODE_VALUES)
def test_describe_error_omits_empty_or_non_string_code(code: Any) -> None:
    """``None``, an empty string or a non-string code leaves the ``code=`` part out."""
    out = describe_error(_CodedError(code, status_code=503))

    assert "code=" not in out
    assert out == "_CodedError status=503"
    assert MARKER not in out


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        *[pytest.param(code, code, id=f"token_{code}") for code in TOKEN_CODES],
        *[pytest.param(p.values[0], "unrecognised", id=f"unusual_{p.id}") for p in UNUSUAL_CODES],
        pytest.param(None, None, id="none"),
        pytest.param("", None, id="empty"),
        pytest.param(429, None, id="int"),
        pytest.param({"code": MARKER}, None, id="dict"),
        pytest.param(b"NoSuchKey", None, id="bytes"),
        pytest.param(True, None, id="bool"),
    ],
)
def test_safe_error_code_contract(value: Any, expected: str | None) -> None:
    """The value when it is a plain ``str`` token, ``unrecognised`` for any other non-empty string, else None."""
    from publisher_v2.utils.logging import safe_error_code

    result = safe_error_code(value)

    assert result == expected
    if expected is not None:
        assert type(result) is str


def test_describe_error_survives_failing_str_and_repr() -> None:
    """An error whose ``__str__`` and ``__repr__`` raise is still described by its class name."""

    class _Unprintable(Exception):
        def __str__(self) -> str:
            raise RuntimeError(MARKER)

        def __repr__(self) -> str:
            raise RuntimeError(MARKER)

    assert describe_error(_Unprintable(MARKER)) == "_Unprintable"


async def test_describe_error_reports_wait_for_timeout_as_timeout_error() -> None:
    """A real ``asyncio.wait_for`` timeout, bare or wrapped in a service error, is described as ``TimeoutError``."""
    timeout_exc: TimeoutError | None = None
    try:
        await asyncio.wait_for(asyncio.sleep(1), timeout=0.01)
    except TimeoutError as exc:
        timeout_exc = exc
    assert timeout_exc is not None

    wrapped: AIServiceError | None = None
    try:
        try:
            raise timeout_exc
        except TimeoutError as exc:
            raise AIServiceError("ai stage timeout") from exc
    except AIServiceError as exc:
        wrapped = exc
    assert wrapped is not None

    assert describe_error(timeout_exc) == "TimeoutError"
    assert describe_error(wrapped) == "TimeoutError"
