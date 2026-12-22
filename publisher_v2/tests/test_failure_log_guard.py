"""Failure logs describe a caught error through ``describe_error``, never through its text.

``scan_source`` is a static check over Python source (stdlib ``ast`` only). It returns
``(path, line, event)`` for every log call that receives the text of an exception:

- a *log call* is ``log_json``, ``log_publisher_publish``, a logger method (``debug``, ``info``,
  ``warning``, ``warn``, ``error``, ``exception``, ``critical``, ``log`` called on an attribute),
  or any function or method whose name starts with ``log_`` or ``_log``;
- an *exception name* is bound by an enclosing ``except ... as <name>`` (also inside a function or
  class defined anywhere in that ``except`` body), or is a parameter of the enclosing function
  annotated with ``BaseException``, ``Exception`` or a class whose name ends in
  ``Error`` or ``Exception``. A local assigned from an exception name, from ``<name>.__cause__`` /
  ``<name>.__context__``, or from a conditional expression of these, is an exception name too;
- an argument (positional, keyword, ``**mapping``, or a value nested in a literal), other than the
  ``exc_info`` keyword, carries *exception text* when it contains an exception name or a tainted
  local anywhere except inside ``describe_error(...)``, ``safe_error_code(...)``,
  ``type(<x>).__name__``, ``isinstance(<x>, ...)``, or a read of ``status_code``, ``category`` or
  ``backoff`` (``sanitize_publisher_error(...)`` keeps the message, so it carries text);
- a *tainted local* is a name assigned anywhere in the same function from exception text;
- ``logger.exception(...)``, and ``traceback.format_*()`` or ``sys.exc_info()`` inside a log
  argument, are always reported, including through ``import traceback as <alias>`` and
  ``from traceback import format_exc`` (or any ``format_*``, under any name);
- class bodies are scanned like function bodies;
- the bare exception name may be passed to a log helper when every function of that name in the
  same module has a parameter annotated as an exception type (those bodies are checked too).

The application package and the repository's ``scripts/`` are both scanned. ``line`` is the
``Call`` node's line; ``event`` is the first string-literal positional argument,
or ``None``.
"""

from __future__ import annotations

import ast
import textwrap
from pathlib import Path

import pytest

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"
PACKAGE_ROOT = SRC_ROOT / "publisher_v2"
REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_ROOT = REPO_ROOT / "scripts"

_LOG_FUNCTIONS = frozenset({"log_json", "log_publisher_publish"})
_LOGGER_METHODS = frozenset({"debug", "info", "warning", "warn", "error", "exception", "critical", "log"})
_DESCRIBING_CALLS = frozenset({"describe_error", "safe_error_code"})
_ALLOWED_ATTRIBUTES = frozenset({"status_code", "category", "backoff"})
_ALIAS_ATTRIBUTES = frozenset({"__cause__", "__context__"})
_EXCEPTION_BASES = frozenset({"BaseException", "Exception"})

Finding = tuple[str, int, str | None]


def _callee_name(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _is_log_call(call: ast.Call) -> bool:
    name = _callee_name(call)
    if name is None:
        return False
    if name in _LOG_FUNCTIONS or name.startswith(("log_", "_log")):
        return True
    # A logger method always takes a message; ``future.exception()`` with no argument is not a log call.
    return isinstance(call.func, ast.Attribute) and name in _LOGGER_METHODS and bool(call.args)


def _annotation_is_exception(node: ast.expr | None) -> bool:
    """True when an annotation names an exception type (also inside ``X | None`` or ``Optional[X]``)."""
    if node is None:
        return False
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            return _annotation_is_exception(ast.parse(node.value, mode="eval").body)
        except SyntaxError:
            return False
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _annotation_is_exception(node.left) or _annotation_is_exception(node.right)
    if isinstance(node, ast.Subscript):
        inner = node.slice
        parts = inner.elts if isinstance(inner, ast.Tuple) else [inner]
        return any(_annotation_is_exception(p) for p in parts)
    name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else None
    if name is None:
        return False
    return name in _EXCEPTION_BASES or name.endswith(("Error", "Exception"))


_FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef


def _all_params(fn: _FunctionNode) -> list[ast.arg]:
    a = fn.args
    params = [*a.posonlyargs, *a.args, *a.kwonlyargs]
    if a.vararg is not None:
        params.append(a.vararg)
    if a.kwarg is not None:
        params.append(a.kwarg)
    return params


def _exception_params(fn: _FunctionNode) -> set[str]:
    return {p.arg for p in _all_params(fn) if _annotation_is_exception(p.annotation)}


def _target_names(target: ast.expr) -> set[str]:
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, ast.Tuple | ast.List):
        out: set[str] = set()
        for elt in target.elts:
            out |= _target_names(elt)
        return out
    if isinstance(target, ast.Starred):
        return _target_names(target.value)
    return set()


class _ScopeWalk:
    """Collect one function's assignments and log calls, each with the ``except`` names bound at that point."""

    def __init__(self) -> None:
        self.assignments: list[tuple[set[str], ast.expr, frozenset[str]]] = []
        self.log_calls: list[tuple[ast.Call, frozenset[str]]] = []

    def walk(self, node: ast.AST, bound: frozenset[str]) -> None:
        if isinstance(node, ast.ExceptHandler):
            inner = bound | {node.name} if node.name else bound
            for child in node.body:
                self.walk(child, inner)
            return
        if isinstance(node, ast.Assign):
            names: set[str] = set()
            for target in node.targets:
                names |= _target_names(target)
            self.assignments.append((names, node.value, bound))
        elif (
            isinstance(node, ast.AnnAssign | ast.AugAssign)
            and node.value is not None
            or isinstance(node, ast.NamedExpr)
        ):
            self.assignments.append((_target_names(node.target), node.value, bound))
        elif isinstance(node, ast.For | ast.AsyncFor):
            self.assignments.append((_target_names(node.target), node.iter, bound))
        elif isinstance(node, ast.Call) and _is_log_call(node):
            self.log_calls.append((node, bound))
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) and not bound:
                continue  # scanned as its own scope; inside an ``except`` body it also sees the bound names
            self.walk(child, bound)


def _is_alias_expr(node: ast.expr, names: set[str]) -> bool:
    if isinstance(node, ast.Name):
        return node.id in names
    if isinstance(node, ast.Attribute) and node.attr in _ALIAS_ATTRIBUTES:
        return _is_alias_expr(node.value, names)
    if isinstance(node, ast.IfExp):
        return _is_alias_expr(node.body, names) and _is_alias_expr(node.orelse, names)
    return False


def _carries_text(node: ast.AST, names: set[str]) -> bool:
    """True when ``node`` uses one of ``names`` outside every describing wrapper."""
    if isinstance(node, ast.Call):
        callee = _callee_name(node)
        if callee in _DESCRIBING_CALLS:
            return False
        if isinstance(node.func, ast.Name) and node.func.id == "isinstance":
            return False
    if isinstance(node, ast.Attribute):
        if node.attr in _ALLOWED_ATTRIBUTES:
            return False
        if (
            node.attr == "__name__"
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id == "type"
        ):
            return False
    if isinstance(node, ast.Name):
        return node.id in names
    return any(_carries_text(child, names) for child in ast.iter_child_nodes(node))


class _Imports:
    """Names a module binds to ``traceback`` / ``sys`` and to their text-producing functions."""

    def __init__(self, tree: ast.Module) -> None:
        self.traceback_modules = {"traceback"}
        self.sys_modules = {"sys"}
        self.text_functions: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "traceback":
                        self.traceback_modules.add(alias.asname or alias.name)
                    elif alias.name == "sys":
                        self.sys_modules.add(alias.asname or alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module in {"traceback", "sys"}:
                for alias in node.names:
                    if (node.module == "traceback" and alias.name.startswith("format_")) or (
                        node.module == "sys" and alias.name == "exc_info"
                    ):
                        self.text_functions.add(alias.asname or alias.name)


def _has_traceback_call(node: ast.AST, imports: _Imports) -> bool:
    for sub in ast.walk(node):
        if not isinstance(sub, ast.Call):
            continue
        if isinstance(sub.func, ast.Name):
            if sub.func.id in imports.text_functions:
                return True
            continue
        if not isinstance(sub.func, ast.Attribute):
            continue
        owner = sub.func.value
        if not isinstance(owner, ast.Name):
            continue
        if owner.id in imports.traceback_modules and sub.func.attr.startswith("format_"):
            return True
        if owner.id in imports.sys_modules and sub.func.attr == "exc_info":
            return True
    return False


def _event_of(call: ast.Call) -> str | None:
    for arg in call.args:
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            return arg.value
    return None


def _exception_helpers(tree: ast.Module) -> dict[str, bool]:
    """Name -> True when every function of that name in the module has an exception-annotated parameter."""
    helpers: dict[str, bool] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            ok = bool(_exception_params(node))
            helpers[node.name] = helpers.get(node.name, True) and ok
    return helpers


def _scan_scope(
    body_owner: ast.AST,
    params: set[str],
    helpers: dict[str, bool],
    imports: _Imports,
    path: str,
) -> list[Finding]:
    walker = _ScopeWalk()
    statements = (
        body_owner.body
        if isinstance(body_owner, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
        else []
    )
    for stmt in statements:
        if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            continue
        walker.walk(stmt, frozenset())

    aliases: set[str] = set()
    tainted: set[str] = set()
    changed = True
    while changed:
        changed = False
        for targets, value, bound in walker.assignments:
            exception_names = params | bound | aliases
            if _is_alias_expr(value, exception_names):
                new = targets - aliases
                if new:
                    aliases |= new
                    changed = True
            elif _carries_text(value, exception_names | tainted):
                new = targets - tainted
                if new:
                    tainted |= new
                    changed = True

    findings: list[Finding] = []
    for call, bound in walker.log_calls:
        exception_names = params | bound | aliases
        text_names = exception_names | tainted
        callee = _callee_name(call)
        flagged = isinstance(call.func, ast.Attribute) and callee == "exception"
        arguments: list[ast.expr] = [a.value if isinstance(a, ast.Starred) else a for a in call.args]
        arguments += [kw.value for kw in call.keywords if kw.arg != "exc_info"]
        for arg in arguments:
            if flagged:
                break
            if _has_traceback_call(arg, imports):
                flagged = True
            elif isinstance(arg, ast.Name) and arg.id in exception_names and helpers.get(callee or "", False):
                continue  # bare exception to a same-module helper that only takes it as an exception
            elif _carries_text(arg, text_names):
                flagged = True
        if flagged:
            findings.append((path, call.lineno, _event_of(call)))
    return findings


def scan_source(source: str, path: str) -> list[Finding]:
    """Return ``(path, line, event)`` for every log call in ``source`` that receives exception text."""
    tree = ast.parse(source, filename=path)
    helpers = _exception_helpers(tree)
    imports = _Imports(tree)
    findings = _scan_scope(tree, set(), helpers, imports, path)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            findings += _scan_scope(node, _exception_params(node), helpers, imports, path)
        elif isinstance(node, ast.ClassDef):
            findings += _scan_scope(node, set(), helpers, imports, path)
    return sorted(set(findings), key=lambda f: (f[0], f[1], f[2] or ""))


# ---------------------------------------------------------------------------------------------
# Scanner self-tests: each snippet's expected (line, event); line 1 is the snippet's first line.
# ---------------------------------------------------------------------------------------------

_HANDLER = """\
def f():
    try:
        work()
    except Exception as exc:
        {call}
"""


def _in_handler(call: str) -> str:
    return _HANDLER.format(call=call)


FLAGGED = [
    pytest.param(_in_handler('log_json(logger, logging.ERROR, "ev", error=str(exc))'), [(5, "ev")], id="str"),
    pytest.param(_in_handler('log_json(logger, logging.ERROR, "ev", error=repr(exc))'), [(5, "ev")], id="repr"),
    pytest.param(
        _in_handler('log_json(logger, logging.ERROR, "ev", error=f"failed: {exc}")'), [(5, "ev")], id="fstring"
    ),
    pytest.param(_in_handler('log_json(logger, logging.ERROR, "ev", error="%s" % exc)'), [(5, "ev")], id="percent"),
    pytest.param(
        _in_handler('log_json(logger, logging.ERROR, "ev", error="{}".format(exc))'), [(5, "ev")], id="format"
    ),
    pytest.param(_in_handler('logger.warning("x %s", exc)'), [(5, "x %s")], id="logger_positional"),
    pytest.param(_in_handler('log_json(logger, logging.ERROR, "ev", error=exc)'), [(5, "ev")], id="bare_to_log_json"),
    pytest.param(_in_handler('log_json(logger, logging.ERROR, "ev", error=exc.args)'), [(5, "ev")], id="args"),
    pytest.param(
        _in_handler('log_json(logger, logging.ERROR, "ev", error=exc.response)'), [(5, "ev")], id="response_attr"
    ),
    pytest.param(_in_handler('log_json(logger, logging.ERROR, "ev", code=exc.code)'), [(5, "ev")], id="code_attr"),
    pytest.param(
        _in_handler('log_json(logger, logging.ERROR, "ev", error=exc.description)'), [(5, "ev")], id="description"
    ),
    pytest.param(
        _in_handler('log_json(logger, logging.ERROR, "ev", error=str(exc.__cause__))'), [(5, "ev")], id="cause_inline"
    ),
    pytest.param(
        """\
def f():
    try:
        work()
    except Exception as exc:
        msg = str(exc)
        log_json(logger, logging.ERROR, "ev", error=msg)
""",
        [(6, "ev")],
        id="local",
    ),
    pytest.param(
        """\
def f():
    msg = None
    try:
        work()
    except Exception as exc:
        msg = str(exc)
    log_json(logger, logging.ERROR, "ev", error=msg)
""",
        [(7, "ev")],
        id="local_logged_after_block",
    ),
    pytest.param(
        """\
def f():
    try:
        work()
    except Exception as exc:
        payload = {"error": str(exc)}
        log_json(logger, logging.ERROR, "ev", **payload)
""",
        [(6, "ev")],
        id="mapping_unpack",
    ),
    pytest.param(_in_handler("self._log_x(error=str(exc))"), [(5, None)], id="underscore_log_helper"),
    pytest.param(
        """\
def f(exc: Exception) -> None:
    log_json(logger, logging.ERROR, "ev", error=str(exc))
""",
        [(2, "ev")],
        id="annotated_parameter",
    ),
    pytest.param(
        """\
def f():
    try:
        work()
    except Exception as exc:
        cause = exc.__cause__
        log_json(logger, logging.ERROR, "ev", error=str(cause))
""",
        [(6, "ev")],
        id="alias",
    ),
    pytest.param(
        _in_handler('logger.warning("failed", extra={"error": str(exc)})'), [(5, "failed")], id="extra_mapping"
    ),
    pytest.param(
        """\
def f():
    logger.exception("boom")
""",
        [(2, "boom")],
        id="logger_exception",
    ),
    pytest.param(
        """\
def f():
    log_json(logger, logging.ERROR, "ev", trace=traceback.format_exc())
""",
        [(2, "ev")],
        id="traceback_format",
    ),
    pytest.param(
        """\
def f():
    log_json(logger, logging.ERROR, "ev", info=sys.exc_info())
""",
        [(2, "ev")],
        id="sys_exc_info",
    ),
    pytest.param(
        """\
def _log_other(op, exc):
    log_json(logger, logging.ERROR, "other", op=op)


def f():
    try:
        work()
    except Exception as exc:
        _log_other("read", exc)
""",
        [(9, "read")],
        id="bare_to_helper_without_exception_parameter",
    ),
    pytest.param(
        """\
def f():
    try:
        work()
    except Exception as exc:
        err = sanitize_publisher_error(exc)
        log_json(logger, logging.ERROR, "ev", error=err)
""",
        [(6, "ev")],
        id="sanitize_publisher_error_in_log_call",
    ),
    pytest.param(
        """\
def f():
    try:
        work()
    except Exception as exc:
        if retry:

            def report():
                log_json(logger, logging.ERROR, "ev", error=str(exc))

            report()
""",
        [(8, "ev")],
        id="closure_in_handler",
    ),
    pytest.param(
        """\
def f():
    try:
        work()
    except Exception as exc:
        if retry:

            class Report:
                logger.error("ev %s", exc)
""",
        [(8, "ev %s")],
        id="class_body_in_handler",
    ),
    pytest.param(
        """\
from traceback import format_exc


def f():
    log_json(logger, logging.ERROR, "ev", trace=format_exc())
""",
        [(5, "ev")],
        id="from_traceback_import_format_exc",
    ),
    pytest.param(
        """\
import traceback as tb


def f():
    log_json(logger, logging.ERROR, "ev", trace=tb.format_exc())
""",
        [(5, "ev")],
        id="traceback_module_alias",
    ),
]

ALLOWED = [
    pytest.param(_in_handler('log_json(logger, logging.ERROR, "ev", error=describe_error(exc))'), id="describe_error"),
    pytest.param(_in_handler('log_json(logger, logging.ERROR, "ev", error_type=type(exc).__name__)'), id="type_name"),
    pytest.param(
        """\
def f():
    try:
        work()
    except Exception as exc:
        code = str(exc.code)
        log_json(logger, logging.ERROR, "ev", code=safe_error_code(code))
""",
        id="safe_error_code_on_tainted_local",
    ),
    pytest.param(_in_handler('log_json(logger, logging.ERROR, "ev", category=exc.category)'), id="category"),
    pytest.param(_in_handler('log_json(logger, logging.ERROR, "ev", status=exc.status_code)'), id="status_code"),
    pytest.param(
        """\
def _log_failure(op: str, exc: BaseException) -> None:
    log_json(logger, logging.WARNING, "failure", op=op, error=describe_error(exc))


def f():
    try:
        work()
    except Exception as exc:
        _log_failure("read", exc)
""",
        id="bare_to_helper_with_exception_parameter",
    ),
    pytest.param(
        """\
def f(item):
    log_json(logger, logging.INFO, "ok", value=str(item))
""",
        id="no_exception_in_scope",
    ),
    pytest.param(
        """\
def f(retry_state):
    exc = retry_state.outcome.exception()
    return exc
""",
        id="future_exception_method_is_not_a_log_call",
    ),
]


@pytest.mark.parametrize(("source", "expected"), FLAGGED)
def test_scanner_flags_exception_text_shapes(source: str, expected: list[tuple[int, str | None]]) -> None:
    """Each shape that hands an exception's text to a log call is reported at its call line."""
    findings = scan_source(textwrap.dedent(source), "snippet.py")

    assert [(line, event) for _path, line, event in findings] == expected
    assert all(path == "snippet.py" for path, _line, _event in findings)


@pytest.mark.parametrize("source", ALLOWED)
def test_scanner_allows_described_exceptions(source: str) -> None:
    """Describing an exception (class, status, code helpers, allowed attributes) is not reported."""
    assert scan_source(textwrap.dedent(source), "snippet.py") == []


def test_log_calls_in_handlers_use_describe_error() -> None:
    """No log call in the application package receives the text of an exception."""
    modules = sorted(PACKAGE_ROOT.rglob("*.py"))
    assert modules, f"no modules found under {PACKAGE_ROOT}"

    findings: list[Finding] = []
    for module in modules:
        rel = module.relative_to(SRC_ROOT).as_posix()
        findings += scan_source(module.read_text(encoding="utf-8"), rel)

    report = "\n".join(f"{path}:{line} {event}" for path, line, event in findings)
    assert findings == [], f"{len(findings)} log call(s) receive exception text:\n{report}"


def test_log_calls_in_scripts_use_describe_error() -> None:
    """No log call in the repository's ``scripts/`` receives the text of an exception."""
    modules = sorted(SCRIPTS_ROOT.glob("*.py"))
    assert modules, f"no scripts found under {SCRIPTS_ROOT}"

    findings: list[Finding] = []
    for module in modules:
        rel = module.relative_to(REPO_ROOT).as_posix()
        findings += scan_source(module.read_text(encoding="utf-8"), rel)

    report = "\n".join(f"{path}:{line} {event}" for path, line, event in findings)
    assert findings == [], f"{len(findings)} log call(s) receive exception text:\n{report}"
