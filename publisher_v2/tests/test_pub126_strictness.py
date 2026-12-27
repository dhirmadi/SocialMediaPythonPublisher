"""PUB-126: the suite must not pass silently.

A test that has to fail cannot be asserted from inside itself, so the network guard and the
warning rule run against probe files in a nested pytest. A probe lives in ``tmp_path`` and does
not pick up our ``conftest.py`` by itself; ``-p conftest`` loads it explicitly.

Outside hosts are the reserved ``192.0.2.1`` and ``blocked.invalid`` only, so a broken guard
cannot reach a real machine.
"""

from __future__ import annotations

import contextlib
import os
import re
import socket
import subprocess
import sys
import textwrap
import tomllib
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

TESTS_ROOT = Path(__file__).resolve().parent
REPO_ROOT = TESTS_ROOT.parents[1]

OUTSIDE_IP = "192.0.2.1"
OUTSIDE_NAME = "blocked.invalid"

#: The whole warning policy. Adding an entry here is a decision: it needs a reason in pyproject.toml.
EXPECTED_FILTERWARNINGS = [
    "error",
    r"ignore:_pytest\.python\.CallSpec2 has been renamed to CallSpec:pytest.PytestRemovedIn10Warning",
]

# Settings of the outer run that would change what the nested run proves.
_OUTER_RUN_SETTINGS = ("PYTEST_ADDOPTS", "PYTEST_TIMEOUT", "PYTHONWARNINGS")

# Python raises an audit event inside the real socket functions, so an outside host in this file
# means that a call was let through instead of blocked.
_LEAK_RECORDER = f"""
import sys
from pathlib import Path

_LEAKS = Path(__file__).with_name("leaks.txt")


def _record_leaks(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname"):
        if {OUTSIDE_IP!r} in repr(args) or {OUTSIDE_NAME!r} in repr(args):
            with _LEAKS.open("a") as fh:
                fh.write(event + "\\n")


sys.addaudithook(_record_leaks)
"""


@dataclass
class ProbeRun:
    returncode: int
    output: str
    #: Test name -> failure and error text; empty when the test passed cleanly.
    problems: dict[str, str]
    #: Real socket calls that an outside host reached.
    leaks: str


def _run_probe(tmp_path: Path, source: str, *args: str) -> ProbeRun:
    probe = tmp_path / "test_probe.py"
    probe.write_text(_LEAK_RECORDER + textwrap.dedent(source))
    report = tmp_path / "report.xml"
    env = {k: v for k, v in os.environ.items() if k not in _OUTER_RUN_SETTINGS}
    env["PYTHONPATH"] = str(TESTS_ROOT)
    result = subprocess.run(  # noqa: S603 — fixed argv, no shell, no external input
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            str(REPO_ROOT / "pyproject.toml"),
            "--rootdir",
            str(REPO_ROOT),
            # Without this pytest lists every parent of the probe, and the system temp dir can be huge.
            f"--confcutdir={tmp_path}",
            "-p",
            "conftest",
            "-p",
            "no:cacheprovider",
            "-p",
            "no:randomly",
            f"--junitxml={report}",
            *args,
            str(probe),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        env=env,
        timeout=15,  # three runs must fit in the 60 seconds that one test gets
    )
    problems: dict[str, str] = {}
    if report.exists():
        for case in ET.parse(report).iter("testcase"):  # noqa: S314 — written by the run above
            texts = [f"{n.get('message', '')}\n{n.text or ''}" for n in case if n.tag in ("failure", "error")]
            # pytest may write a second <testcase> for a teardown error; keep both.
            name = case.get("name", "")
            problems[name] = problems.get(name, "") + "\n".join(texts)
    leaks = tmp_path / "leaks.txt"
    return ProbeRun(
        result.returncode,
        result.stdout + result.stderr,
        problems,
        leaks.read_text() if leaks.exists() else "",
    )


def _assert_guard_failed(run: ProbeRun, hosts: dict[str, str]) -> None:
    """Every named test failed with its host in the message; no real socket call was made."""
    assert set(hosts) <= set(run.problems), run.output[-3000:]
    silent = [name for name, host in hosts.items() if host not in run.problems[name]]
    assert not silent, f"outside attempts that did not fail their test: {silent}\n{run.output[-3000:]}"
    assert run.returncode == 1, run.output[-3000:]
    assert run.leaks == "", f"attempts were reported but not blocked:\n{run.leaks}"


# --- AC1: network guard ------------------------------------------------------------------------


def test_pub126_outside_connection_fails_the_test_even_when_caught(tmp_path: Path) -> None:
    """AC1: each guarded call fails its test, though the code under test swallows the error."""
    run = _run_probe(
        tmp_path,
        """
        import socket


        def _swallow(call):
            try:
                call()
            except Exception:
                pass


        def _tcp(method, host):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.settimeout(0.2)
                _swallow(lambda: getattr(sock, method)((host, 9)))


        def test_connect_str():
            _tcp("connect", "192.0.2.1")


        def test_connect_bytes():
            _tcp("connect", b"192.0.2.1")


        def test_connect_ex_str():
            _tcp("connect_ex", "192.0.2.1")


        def test_connect_ex_bytes():
            _tcp("connect_ex", b"192.0.2.1")


        def test_getaddrinfo_str():
            _swallow(lambda: socket.getaddrinfo("blocked.invalid", 443))


        def test_getaddrinfo_bytes():
            _swallow(lambda: socket.getaddrinfo(b"blocked.invalid", 443))


        def test_gethostbyname_str():
            _swallow(lambda: socket.gethostbyname("blocked.invalid"))


        def test_gethostbyname_bytes():
            _swallow(lambda: socket.gethostbyname(b"blocked.invalid"))


        def test_without_network():
            pass
        """,
    )

    _assert_guard_failed(
        run,
        {
            "test_connect_str": OUTSIDE_IP,
            "test_connect_bytes": OUTSIDE_IP,
            "test_connect_ex_str": OUTSIDE_IP,
            "test_connect_ex_bytes": OUTSIDE_IP,
            "test_getaddrinfo_str": OUTSIDE_NAME,
            "test_getaddrinfo_bytes": OUTSIDE_NAME,
            "test_gethostbyname_str": OUTSIDE_NAME,
            "test_gethostbyname_bytes": OUTSIDE_NAME,
        },
    )
    assert run.problems["test_without_network"] == "", "an attempt was blamed on a later test"


def test_pub126_name_lookup_in_a_worker_thread_fails_the_test(tmp_path: Path) -> None:
    """AC1: asyncio resolves names in a worker thread; the record must be shared between threads."""
    run = _run_probe(
        tmp_path,
        """
        import asyncio
        import contextlib
        import socket
        import threading


        async def test_event_loop_lookup():
            with contextlib.suppress(OSError):
                await asyncio.get_running_loop().getaddrinfo("blocked.invalid", 443)


        async def test_open_connection():
            with contextlib.suppress(OSError):
                await asyncio.open_connection("blocked.invalid", 443)


        def test_plain_thread():
            def lookup():
                with contextlib.suppress(OSError):
                    socket.gethostbyname("blocked.invalid")

            thread = threading.Thread(target=lookup)
            thread.start()
            thread.join()


        def test_without_network():
            pass
        """,
    )

    _assert_guard_failed(
        run,
        {
            "test_event_loop_lookup": OUTSIDE_NAME,
            "test_open_connection": OUTSIDE_NAME,
            "test_plain_thread": OUTSIDE_NAME,
        },
    )
    assert run.problems["test_without_network"] == "", "an attempt was blamed on a later test"


def test_pub126_attempt_during_import_fails_the_run(tmp_path: Path) -> None:
    """AC1: attempts outside a test body count too: at import, and in a shared fixture's setup or teardown."""
    before_tests = tmp_path / "before"
    before_tests.mkdir()
    run = _run_probe(
        before_tests,
        """
        import contextlib
        import socket

        import pytest

        with contextlib.suppress(OSError):
            socket.getaddrinfo("blocked.invalid", 443)


        @pytest.fixture(scope="module")
        def shared():
            with contextlib.suppress(OSError):
                socket.gethostbyname("blocked.invalid")


        def test_first_after_import():
            pass


        def test_with_shared_fixture(shared):
            pass


        def test_without_network():
            pass
        """,
    )
    _assert_guard_failed(run, {"test_first_after_import": OUTSIDE_NAME, "test_with_shared_fixture": OUTSIDE_NAME})
    assert run.problems["test_without_network"] == "", "an attempt was blamed on a later test"

    # The guard's check must come after the teardown of every other conftest fixture. The probe makes
    # the outermost of those, _bust_static_config_cache, attempt a lookup in its teardown, once.
    other_fixture = tmp_path / "other"
    other_fixture.mkdir()
    run = _run_probe(
        other_fixture,
        """
        import contextlib
        import socket
        from types import SimpleNamespace

        import conftest


        def test_with_attempt_in_conftest_teardown():
            real = conftest.get_static_config

            def cache_clear():
                conftest.get_static_config = real
                real.cache_clear()
                with contextlib.suppress(OSError):
                    socket.gethostbyname("blocked.invalid")

            conftest.get_static_config = SimpleNamespace(cache_clear=cache_clear)


        def test_without_network():
            pass
        """,
    )
    _assert_guard_failed(run, {"test_with_attempt_in_conftest_teardown": OUTSIDE_NAME})
    assert run.problems["test_without_network"] == "", "an attempt was blamed on a later test"

    # No later test exists to report this one, so only the end of the run can.
    after_tests = tmp_path / "after"
    after_tests.mkdir()
    run = _run_probe(
        after_tests,
        """
        import contextlib
        import socket

        import pytest


        @pytest.fixture(scope="session")
        def shared():
            yield
            with contextlib.suppress(OSError):
                socket.gethostbyname("blocked.invalid")


        def test_last(shared):
            pass
        """,
    )
    assert run.returncode != 0, f"an attempt in the last fixture teardown passed\n{run.output[-3000:]}"
    assert OUTSIDE_NAME in run.output
    assert run.leaks == "", f"attempts were reported but not blocked:\n{run.leaks}"


@contextlib.contextmanager
def _listener(family: socket.AddressFamily, address: tuple[str, int] | str) -> Iterator[socket.socket]:
    with socket.socket(family, socket.SOCK_STREAM) as server:
        server.bind(address)
        server.listen(16)
        yield server


def test_pub126_loopback_stays_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC1: with the guard installed, local servers work under every spelling of the local host.

    Runs in this process: were one of these recorded as outside, the guard fails this test.
    """
    guarded = {
        "getaddrinfo": socket.getaddrinfo,
        "gethostbyname": socket.gethostbyname,
        "connect": socket.socket.connect,
        "connect_ex": socket.socket.connect_ex,
    }
    unguarded = [name for name, func in guarded.items() if getattr(func, "__module__", None) != "conftest"]
    assert not unguarded, f"the network guard in conftest.py does not replace: {unguarded}"
    assert socket.getfqdn.__module__ == "socket", "smtplib needs the real getfqdn"

    with _listener(socket.AF_INET, ("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        for host in ("127.0.0.1", b"127.0.0.1", "localhost", b"localhost", ""):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
                client.settimeout(5)
                client.connect((host, port))
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
                client.settimeout(5)
                assert client.connect_ex((host, port)) == 0, host
        with socket.create_connection(("localhost", port), timeout=5):
            pass

    for host in ("localhost", b"localhost", "127.0.0.1", b"127.0.0.1", "127.0.0.2", b"127.0.0.2", "::1", b"::1", None):
        assert socket.getaddrinfo(host, 80, type=socket.SOCK_STREAM), host
    for name in ("localhost", b"localhost", "127.0.0.2", b"127.0.0.2"):
        assert socket.gethostbyname(name).startswith("127."), name
    for empty in ("", b""):
        assert socket.gethostbyname(empty) == "0.0.0.0"  # noqa: S104 — the lookup's answer, nothing binds

    # The machine's own name need not resolve everywhere; the guard must just not record it.
    with contextlib.suppress(socket.gaierror):
        socket.gethostbyname(socket.gethostname())

    with contextlib.suppress(OSError), _listener(socket.AF_INET6, ("::1", 0)) as server:
        for host in ("::1", b"::1"):
            with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as client:
                client.settimeout(5)
                client.connect((host, server.getsockname()[1]))

    monkeypatch.chdir(tmp_path)  # a Unix socket path is limited to about 100 characters
    with _listener(socket.AF_UNIX, "local.sock"):
        for path in ("local.sock", b"local.sock"):
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.connect(path)


# --- AC4, AC6: warnings ------------------------------------------------------------------------


def test_pub126_a_new_warning_fails_the_run(tmp_path: Path) -> None:
    """AC4: any unlisted warning fails its test, also one of the excepted category or from a destructor."""
    run = _run_probe(
        tmp_path,
        """
        import gc
        import socket
        import warnings

        import pytest


        def test_user_warning():
            warnings.warn("pub126 user probe", UserWarning)


        def test_deprecation_warning():
            warnings.warn("pub126 deprecation probe", DeprecationWarning)


        def test_other_message_in_the_excepted_category():
            warnings.warn("pub126 category probe", pytest.PytestRemovedIn10Warning)


        def test_unclosed_socket():
            sock = socket.socket()
            del sock
            gc.collect()


        def test_without_warning():
            pass
        """,
    )

    expected = {
        "test_user_warning": "pub126 user probe",
        "test_deprecation_warning": "pub126 deprecation probe",
        "test_other_message_in_the_excepted_category": "pub126 category probe",
        "test_unclosed_socket": "unclosed <socket.socket",
    }
    assert set(expected) <= set(run.problems), run.output[-3000:]
    ignored = [name for name, text in expected.items() if text not in run.problems[name]]
    assert not ignored, f"warnings that did not fail their test: {ignored}\n{run.output[-3000:]}"
    assert run.returncode == 1, run.output[-3000:]
    assert run.problems["test_without_warning"] == ""


def test_pub126_warning_exceptions_are_pinned() -> None:
    """AC4, AC6: the exception list is exactly this one, each entry with a reason in a comment."""
    text = (REPO_ROOT / "pyproject.toml").read_text()
    options = tomllib.loads(text)["tool"]["pytest"]["ini_options"]

    assert options.get("filterwarnings", []) == EXPECTED_FILTERWARNINGS
    # The command line overrides the list, so addopts must not carry an exception of its own.
    addopts = options["addopts"]
    assert not [a for a in addopts if re.match(r"-W|--pythonwarnings|--disable-warnings|(-p ?)?no:warnings", a)]

    lines = [line.strip() for line in text.splitlines()]
    start = lines.index("filterwarnings = [")
    entries = lines[start + 1 : lines.index("]", start)]
    for index, entry in enumerate(entries):
        if "ignore:" in entry:
            assert entries[index - 1].startswith("#"), f"no reason in a comment above: {entry}"


# --- AC9: strict settings ----------------------------------------------------------------------


def test_pub126_strict_settings_and_timeout_are_on(tmp_path: Path) -> None:
    """AC9: an unknown marker and an unknown setting stop the run; every test gets 60 seconds."""
    # Without the strict options these are only warnings, which the "error" filter would turn into
    # failures as well. "-W default" switches that filter off, so only the strict options can fail.
    unknown_marker = tmp_path / "marker"
    unknown_marker.mkdir()
    run = _run_probe(
        unknown_marker,
        """
        import pytest


        @pytest.mark.pub126_unknown
        def test_marked():
            pass
        """,
        "-W",
        "default",
    )
    assert run.returncode != 0, f"an unknown marker was accepted\n{run.output[-3000:]}"
    assert "'pub126_unknown' not found in `markers` configuration option" in run.output, run.output[-3000:]
    assert "timeout: 60.0s" in run.output, run.output[-3000:]

    unknown_setting = tmp_path / "setting"
    unknown_setting.mkdir()
    run = _run_probe(
        unknown_setting, "def test_plain():\n    pass\n", "-W", "default", "-o", "pub126_unknown_setting=1"
    )
    assert run.returncode != 0, f"an unknown setting was accepted\n{run.output[-3000:]}"
    assert "Unknown config option: pub126_unknown_setting" in run.output, run.output[-3000:]
