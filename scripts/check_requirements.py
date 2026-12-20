"""Static check of the six lab requirements (spec Section 0.4 and G.7).

Run in every phase gate and by pre-commit. Prints one line per requirement
(``R1 PASS ...``) and exits non-zero if any statically checkable requirement
fails:

* **R1 — real sockets, no networking frameworks.** No import of a web
  framework or networking library anywhere in ``mdc/``, ``scripts/`` or
  ``experiments/``; none of those packages in ``requirements*.txt`` or the lock
  files; and, from the phase that builds them, the raw socket code really
  exists (``socket.socket`` for LAN detection and UDP, ``asyncio`` TCP
  servers/clients).
* **R2 — real network, configurable address.** The loopback literals
  ``"127.0.0.1"``, ``"localhost"`` and ``"::1"`` appear in ``mdc/`` only in an
  explicit allow-list of files; the default bind address is not loopback; the
  CLIs expose ``--coordinator`` (worker) and ``--bind``/``--port`` (coordinator).
* **R6 — timestamped console network logs.** Every module that opens,
  accepts, reads or writes a socket also uses ``NetLog``.
* **R3, R4, R5** are behavioural; the script names the tests that verify them.

Usage: ``python scripts/check_requirements.py [--phase N] [--root DIR] [--json]``
(``--phase`` defaults to the number in ``.phase``, or 0).
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

PY_DIRS = ("mdc", "scripts", "experiments")
SKIP_DIRS = {"__pycache__", ".venv", "venv", "runs", "dist", ".git"}

# R1: import names (top-level or dotted prefixes) that are never allowed.
FORBIDDEN_IMPORTS = {
    "aiohttp",
    "flask",
    "django",
    "fastapi",
    "starlette",
    "tornado",
    "twisted",
    "websockets",
    "websocket",
    "requests",
    "httpx",
    "urllib3",
    "httplib2",
    "pycurl",
    "zmq",
    "grpc",
    "socketio",
    "engineio",
    "paramiko",
    "sanic",
    "bottle",
    "cherrypy",
    "falcon",
    "quart",
    "uvicorn",
    "gunicorn",
    "hypercorn",
    "gevent",
    "eventlet",
    "http.server",
    "http.client",
    "socketserver",
    "urllib.request",
    "xmlrpc",
    "asyncore",
    "asynchat",
    "smtplib",
    "ftplib",
}
# R1: distribution names (as written in requirements/lock files).
FORBIDDEN_PACKAGES = {
    "aiohttp",
    "flask",
    "django",
    "fastapi",
    "starlette",
    "tornado",
    "twisted",
    "websockets",
    "websocket-client",
    "requests",
    "httpx",
    "urllib3",
    "httplib2",
    "pycurl",
    "pyzmq",
    "grpcio",
    "python-socketio",
    "python-engineio",
    "paramiko",
    "sanic",
    "bottle",
    "cherrypy",
    "falcon",
    "quart",
    "uvicorn",
    "gunicorn",
    "hypercorn",
    "gevent",
    "eventlet",
}
REQUIREMENT_FILES = (
    "requirements.txt",
    "requirements-worker.txt",
    "requirements.lock",
    "requirements-worker.lock",
)
# requirements-dev.txt is not checked: dev tools such as pip-audit talk to PyPI
# with their own dependencies, are never imported by project code and never ship.

# R2: files allowed to contain loopback literals, with the reason.
LOOPBACK_LITERALS = {"127.0.0.1", "localhost", "::1"}
LOOPBACK_ALLOWED = {
    "mdc/coordinator/local_worker.py": "trusted local worker connects over loopback",
    "mdc/common/config.py": "dashboard binds to localhost by default; loopback checks",
    "mdc/coordinator/server.py": "loopback check for the trusted local worker",
    "mdc/worker/__main__.py": "--local / --insecure-dev loopback handling",
    "mdc/worker/worker.py": "--local / --insecure-dev loopback handling",
    "mdc/dashboard/auth.py": "allowed Host header values (DNS-rebinding guard)",
    "mdc/coordinator/beacon.py": "last-resort fallback when no LAN address exists",
}

# R6: calls that mean "this module does network I/O".
NETWORK_CALLS = {
    "start_server",
    "open_connection",
    "create_datagram_endpoint",
    "read_frame",
    "write_frame",
}
R6_EXEMPT = {
    "mdc/common/protocol.py": "pure framing helpers; callers log",
    "mdc/common/tls.py": "pure TLS helpers; callers log",
    "mdc/coordinator/diag.py": "prints its own diagnostic report",
}

# R1 existence checks: (from phase, file, description, predicate name).
EXISTENCE_CHECKS: list[tuple[int, str, str, str]] = [
    (1, "mdc/coordinator/beacon.py", "socket.socket() for LAN address detection", "socket"),
    (1, "mdc/common/tls.py", "asyncio.open_connection() TLS client", "open_connection"),
    (3, "mdc/worker/discovery_listener.py", "UDP beacon listener socket", "udp"),
    (4, "mdc/coordinator/server.py", "asyncio.start_server() TCP/TLS server", "start_server"),
    (4, "mdc/coordinator/beacon.py", "UDP beacon sender socket", "udp"),
    (11, "mdc/dashboard/httpserver.py", "asyncio.start_server() HTTP server", "start_server"),
]
CLI_CHECKS: list[tuple[int, str, tuple[str, ...]]] = [
    (3, "mdc/worker/__main__.py", ("--coordinator",)),
    (4, "mdc/coordinator/__main__.py", ("--bind", "--port")),
]
BEHAVIOURAL = {
    "R3": "tests/test_concurrency.py (6 clients at once, stalled client, loop lag) from Phase 4; "
    "browser clients alongside workers: tests/test_dashboard.py from Phase 11",
    "R4": "tests/test_protocol.py, property/test_fuzz_*.py, security/test_sec_validation.py "
    "from Phase 1; dashboard HTTP/WS: test_httpserver.py, test_websocket.py from Phase 11",
    "R5": "tests/test_e2e_failures.py, test_e2e_malicious.py, security tests from Phases 1-10",
}
_PKG_LINE_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


@dataclass
class Result:
    """Outcome for one requirement."""

    req: str
    status: str  # PASS | FAIL | INFO
    detail: str
    problems: list[str] = field(default_factory=list)


# ------------------------------------------------------------------ helpers


def _py_files(root: Path, tops: tuple[str, ...]) -> list[tuple[Path, str]]:
    out: list[tuple[Path, str]] = []
    for top in tops:
        base = root / top
        if not base.exists():
            continue
        for path in sorted(base.rglob("*.py")):
            if any(part in SKIP_DIRS for part in path.parts):
                continue
            out.append((path, path.relative_to(root).as_posix()))
    return out


def _parse(path: Path) -> ast.Module | None:
    try:
        return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError:
        return None  # the compile/lint gate steps report syntax errors


def _dotted(node: ast.AST) -> str:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _call_names(tree: ast.AST) -> list[tuple[int, str]]:
    """(line, dotted name) of every call in ``tree``."""
    return [
        (node.lineno, _dotted(node.func)) for node in ast.walk(tree) if isinstance(node, ast.Call)
    ]


def _docstring_nodes(tree: ast.AST) -> set[int]:
    """ids of string constants that are docstrings (not real code literals)."""
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                ids.add(id(body[0].value))
    return ids


def _string_constants(tree: ast.AST) -> list[tuple[int, str]]:
    docs = _docstring_nodes(tree)
    return [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs
    ]


def _imports(tree: ast.AST) -> list[tuple[int, str]]:
    names: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [(node.lineno, alias.name) for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.append((node.lineno, node.module))
            # "from http import server" imports http.server
            names += [(node.lineno, f"{node.module}.{alias.name}") for alias in node.names]
    return names


def is_forbidden_import(name: str) -> bool:
    """True if ``name`` is (or is inside) a forbidden networking package."""
    return any(name == f or name.startswith(f + ".") for f in FORBIDDEN_IMPORTS)


# ------------------------------------------------------------------ R1


def _uses_udp(tree: ast.AST) -> bool:
    calls = {name for _, name in _call_names(tree)}
    dgram = any(
        isinstance(n, ast.Attribute) and n.attr == "SOCK_DGRAM" for n in ast.walk(tree)
    ) or any(isinstance(n, ast.Name) and n.id == "SOCK_DGRAM" for n in ast.walk(tree))
    has_socket = any(c == "socket.socket" or c.endswith(".socket") for c in calls)
    return dgram and (has_socket or any(c.endswith("create_datagram_endpoint") for c in calls))


def _has_call(tree: ast.AST, suffix: str) -> bool:
    return any(name == suffix or name.endswith("." + suffix) for _, name in _call_names(tree))


def check_r1(root: Path, phase: int) -> Result:
    """No forbidden imports or packages; raw socket code exists where due."""
    problems: list[str] = []
    for path, rel in _py_files(root, PY_DIRS):
        tree = _parse(path)
        if tree is None:
            continue
        for lineno, name in _imports(tree):
            if is_forbidden_import(name):
                problems.append(f"{rel}:{lineno}: imports forbidden networking module '{name}'")
    for fname in REQUIREMENT_FILES:
        req = root / fname
        if not req.exists():
            continue
        for lineno, line in enumerate(req.read_text(encoding="utf-8").splitlines(), start=1):
            if line.lstrip().startswith(("#", "-")):
                continue
            match = _PKG_LINE_RE.match(line)
            if match and match.group(1).lower().replace("_", "-") in FORBIDDEN_PACKAGES:
                problems.append(f"{fname}:{lineno}: forbidden package '{match.group(1)}'")
    predicates = {
        "socket": lambda t: _has_call(t, "socket.socket"),
        "open_connection": lambda t: _has_call(t, "open_connection"),
        "start_server": lambda t: _has_call(t, "start_server"),
        "udp": _uses_udp,
    }
    checked = []
    for from_phase, rel, what, pred in EXISTENCE_CHECKS:
        if phase < from_phase:
            continue
        path = root / rel
        tree = _parse(path) if path.exists() else None
        if tree is None or not predicates[pred](tree):
            problems.append(f"{rel}: expected {what} (due from Phase {from_phase})")
        else:
            checked.append(what)
    detail = "no frameworks or networking libraries"
    if checked:
        detail += "; raw socket code present: " + ", ".join(checked)
    return Result("R1", "FAIL" if problems else "PASS", detail, problems)


# ------------------------------------------------------------------ R2


def check_r2(root: Path, phase: int) -> Result:
    """Loopback literals only in the allow-list; configurable bind and CLIs."""
    problems: list[str] = []
    for path, rel in _py_files(root, ("mdc",)):
        if rel in LOOPBACK_ALLOWED:
            continue
        tree = _parse(path)
        if tree is None:
            continue
        for lineno, value in _string_constants(tree):
            if value.strip() in LOOPBACK_LITERALS:
                problems.append(
                    f"{rel}:{lineno}: hard-coded loopback address {value!r} "
                    "(make it configurable or add the file to the R2 allow-list with a reason)"
                )
    default_cfg = root / "configs" / "default.yaml"
    if default_cfg.exists():
        bind = None
        for line in default_cfg.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped.startswith("coordinator_bind:"):
                bind = stripped.split(":", 1)[1].split("#", 1)[0].strip().strip("\"'")
                break
        if bind is None:
            problems.append("configs/default.yaml: network.coordinator_bind missing")
        elif bind in LOOPBACK_LITERALS:
            problems.append(f"configs/default.yaml: coordinator_bind default is loopback {bind!r}")
    else:
        problems.append("configs/default.yaml missing")
    for from_phase, rel, flags in CLI_CHECKS:
        if phase < from_phase:
            continue
        path = root / rel
        tree = _parse(path) if path.exists() else None
        constants = {v for _, v in _string_constants(tree)} if tree else set()
        problems += [
            f"{rel}: CLI flag {flag} missing (due from Phase {from_phase})"
            for flag in flags
            if flag not in constants
        ]
    return Result(
        "R2",
        "FAIL" if problems else "PASS",
        "addresses configurable; loopback literals only in the allow-list",
        problems,
    )


# ------------------------------------------------------------------ R6


def _references_netlog(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and "netlog" in node.id.lower():
            return True
        if isinstance(node, ast.Attribute) and "netlog" in node.attr.lower():
            return True
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names]
            module = getattr(node, "module", None) or ""
            if any("netlog" in n.lower() for n in [*names, module]):
                return True
    return False


def network_calls(tree: ast.AST) -> list[tuple[int, str]]:
    """Calls in ``tree`` that open, accept, read or write a socket."""
    found = []
    for lineno, name in _call_names(tree):
        last = name.rsplit(".", 1)[-1]
        if last in NETWORK_CALLS or name == "socket.socket":
            found.append((lineno, name))
    return found


def check_r6(root: Path) -> Result:
    """Every module doing network I/O also logs through NetLog."""
    problems: list[str] = []
    netlog = root / "mdc" / "common" / "netlog.py"
    tree = _parse(netlog) if netlog.exists() else None
    if tree is None or not any(
        isinstance(n, ast.ClassDef) and n.name == "NetLog" for n in ast.walk(tree)
    ):
        problems.append("mdc/common/netlog.py with class NetLog is missing")
    covered = 0
    for path, rel in _py_files(root, ("mdc",)):
        if rel in R6_EXEMPT or rel == "mdc/common/netlog.py":
            continue
        module = _parse(path)
        if module is None:
            continue
        calls = network_calls(module)
        if not calls:
            continue
        covered += 1
        if not _references_netlog(module):
            lineno, name = calls[0]
            problems.append(
                f"{rel}:{lineno}: calls {name}() but never uses NetLog "
                "(every network action needs a timestamped console line, spec 6.5)"
            )
    return Result(
        "R6",
        "FAIL" if problems else "PASS",
        f"NetLog present; {covered} networking module(s) log through it",
        problems,
    )


# ------------------------------------------------------------------ main


def run_checks(root: Path, phase: int) -> list[Result]:
    """All requirement results, in order R1..R6."""
    results = [check_r1(root, phase), check_r2(root, phase)]
    results += [
        Result(req, "INFO", f"behavioural, verified by {where}")
        for req, where in BEHAVIOURAL.items()
    ]
    results.append(check_r6(root))
    return results


def _default_phase(root: Path) -> int:
    marker = root / ".phase"
    try:
        return int(marker.read_text().strip())
    except (OSError, ValueError):
        return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entry point; exit 1 if any requirement fails."""
    parser = argparse.ArgumentParser(description="Lab requirements check (spec G.7)")
    parser.add_argument("--root", default=str(Path(__file__).resolve().parent.parent))
    parser.add_argument("--phase", type=int, default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    phase = _default_phase(root) if args.phase is None else args.phase
    results = run_checks(root, phase)
    if args.json:
        print(json.dumps([asdict(r) for r in results], indent=2))
    else:
        for r in results:
            print(f"{r.req} {r.status:<4} {r.detail}")
            for problem in r.problems:
                print(f"     - {problem}")
        failed = [r.req for r in results if r.status == "FAIL"]
        print(f"check_requirements (phase {phase}): " + (f"FAIL {failed}" if failed else "PASS"))
    return 1 if any(r.status == "FAIL" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
