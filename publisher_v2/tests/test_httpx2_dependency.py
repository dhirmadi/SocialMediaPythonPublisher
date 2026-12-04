"""authlib and starlette's TestClient run on httpx2, not the deprecated httpx fallback.

authlib 1.9.10 imports ``httpx2`` and, when it is missing, falls back to ``httpx``
with a deprecation warning; that fallback is due to be removed, which would break
the Auth0 admin login. starlette's TestClient does the same.
"""

from __future__ import annotations

import importlib
import sys
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from types import ModuleType


@contextmanager
def _fresh_import(module: str) -> Iterator[tuple[ModuleType, list[warnings.WarningMessage]]]:
    """Re-import ``module`` so its import-time warnings fire again; restore sys.modules after."""
    saved = {m: mod for m, mod in sys.modules.items() if m == module or m.startswith(module + ".")}
    for name in saved:
        del sys.modules[name]
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            yield importlib.import_module(module), caught
    finally:
        for name in [m for m in sys.modules if m == module or m.startswith(module + ".")]:
            del sys.modules[name]
        sys.modules.update(saved)


def test_authlib_uses_httpx2_without_deprecation_warning() -> None:
    with _fresh_import("authlib.integrations.httpx_client._compat") as (compat, caught):
        assert compat.httpx2.__name__ == "httpx2"
        assert not [w for w in caught if "httpx2" in str(w.message)]


def test_starlette_testclient_uses_httpx2_without_deprecation_warning() -> None:
    with _fresh_import("starlette.testclient") as (testclient, caught):
        assert testclient.httpx.__name__ == "httpx2"
        assert not [w for w in caught if "httpx2" in str(w.message)]
