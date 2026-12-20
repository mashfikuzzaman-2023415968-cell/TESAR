"""Lab requirements R1-R6 (spec Section 0.4), static parts.

* The real repository passes ``scripts/check_requirements.py`` for the
  current phase.
* Every rule of the checker actually fires on a deliberately bad sample tree
  (a checker that silently passes everything would prove nothing).

Behavioural parts (R3 many clients, R4 protocol, R5 reliability, R6 console
lines of real runs) are added by the phases that build them; this file grows
with the project.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

from mdc.common.config import LOOPBACK_HOSTS, Config

pytestmark = pytest.mark.compliance

REPO = Path(__file__).resolve().parents[1]


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cr = _load("check_requirements")


def _current_phase() -> int:
    try:
        return int((REPO / ".phase").read_text().strip())
    except (OSError, ValueError):
        return 0


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _minimal_tree(root: Path) -> None:
    """A tree that passes R1/R2/R6 at phase 0."""
    _write(root, "configs/default.yaml", 'network:\n  coordinator_bind: "0.0.0.0"\n')
    _write(root, "mdc/common/netlog.py", "class NetLog:\n    pass\n")


def _status(results: list[object], req: str) -> tuple[str, list[str]]:
    for r in results:
        if r.req == req:  # type: ignore[attr-defined]
            return r.status, r.problems  # type: ignore[attr-defined]
    raise AssertionError(req)


# ----------------------------------------------------------- real repository


def test_repository_passes_requirements_check() -> None:
    results = cr.run_checks(REPO, _current_phase())
    failures = {r.req: r.problems for r in results if r.status == "FAIL"}
    assert failures == {}


def test_check_requirements_cli(tmp_path: Path) -> None:
    proc = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "check_requirements.py"), "--phase", "0"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    for req in ("R1 PASS", "R2 PASS", "R3 INFO", "R4 INFO", "R5 INFO", "R6 PASS"):
        assert req in proc.stdout
    _write(tmp_path, "mdc/x.py", "import flask\n")
    bad = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "check_requirements.py"), "--root",
         str(tmp_path), "--json"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )  # fmt: skip
    assert bad.returncode == 1
    data = json.loads(bad.stdout)
    assert {d["req"]: d["status"] for d in data}["R1"] == "FAIL"


def test_runtime_requirements_contain_no_networking_package() -> None:
    for name in cr.REQUIREMENT_FILES:
        text = (REPO / name).read_text().lower()
        for package in ("aiohttp", "flask", "django", "fastapi", "requests", "websockets"):
            assert f"\n{package}==" not in text and not text.startswith(f"{package}=="), name


def test_default_bind_is_not_loopback() -> None:
    """R2: the coordinator listens on the LAN by default."""
    assert Config().network.coordinator_bind not in LOOPBACK_HOSTS


def test_default_dashboard_is_loopback_only() -> None:
    """The dashboard is local by default (S.9 item 1); exposing it needs HTTPS."""
    assert Config().dashboard.host in LOOPBACK_HOSTS


# ----------------------------------------------------------- R1 rules


@pytest.mark.parametrize(
    "source",
    [
        "import aiohttp\n",
        "from flask import Flask\n",
        "import requests\n",
        "import http.server\n",
        "from http import server\n",
        "from http.server import BaseHTTPRequestHandler\n",
        "import urllib.request\n",
        "import socketserver\n",
        "import websockets.client\n",
        "import zmq\n",
        "from http.client import HTTPConnection\n",
        "import xmlrpc.client\n",
    ],
)
def test_r1_forbidden_imports_detected(tmp_path: Path, source: str) -> None:
    _minimal_tree(tmp_path)
    _write(tmp_path, "scripts/tool.py", source)
    status, problems = _status(cr.run_checks(tmp_path, 0), "R1")
    assert status == "FAIL"
    assert "forbidden networking module" in problems[0]


def test_r1_stdlib_networking_is_allowed(tmp_path: Path) -> None:
    _minimal_tree(tmp_path)
    _write(
        tmp_path,
        "mdc/common/x.py",
        "import socket, ssl, asyncio\nfrom http import HTTPStatus\nimport urllib.parse\n",
    )
    assert _status(cr.run_checks(tmp_path, 0), "R1")[0] == "PASS"


@pytest.mark.parametrize("fname", ["requirements.txt", "requirements.lock"])
def test_r1_forbidden_package_in_requirements_detected(tmp_path: Path, fname: str) -> None:
    _minimal_tree(tmp_path)
    _write(tmp_path, fname, "# a comment mentioning flask is fine\nnumpy\nFlask==3.0 ; extra\n")
    status, problems = _status(cr.run_checks(tmp_path, 0), "R1")
    assert status == "FAIL"
    assert problems == [f"{fname}:3: forbidden package 'Flask'"]


def test_r1_existence_checks_are_phase_aware(tmp_path: Path) -> None:
    _minimal_tree(tmp_path)
    assert _status(cr.run_checks(tmp_path, 0), "R1")[0] == "PASS"
    status, problems = _status(cr.run_checks(tmp_path, 1), "R1")
    assert status == "FAIL"
    assert any("socket.socket() for LAN address detection" in p for p in problems)
    _write(
        tmp_path,
        "mdc/coordinator/beacon.py",
        "import socket\nfrom mdc.common.netlog import NetLog\n"
        "def detect():\n    return socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n",
    )
    _write(
        tmp_path,
        "mdc/common/tls.py",
        "import asyncio\nasync def c():\n    return await asyncio.open_connection('h', 1)\n",
    )
    assert _status(cr.run_checks(tmp_path, 1), "R1")[0] == "PASS"
    status, problems = _status(cr.run_checks(tmp_path, 4), "R1")
    assert any("asyncio.start_server() TCP/TLS server" in p for p in problems)


# ----------------------------------------------------------- R2 rules


@pytest.mark.parametrize("literal", ["127.0.0.1", "localhost", "::1"])
def test_r2_loopback_literal_outside_allow_list_detected(tmp_path: Path, literal: str) -> None:
    _minimal_tree(tmp_path)
    _write(tmp_path, "mdc/coordinator/scheduler.py", f"HOST = {literal!r}\n")
    status, problems = _status(cr.run_checks(tmp_path, 0), "R2")
    assert status == "FAIL"
    assert "mdc/coordinator/scheduler.py:1: hard-coded loopback address" in problems[0]


def test_r2_allow_list_and_docstrings_are_fine(tmp_path: Path) -> None:
    _minimal_tree(tmp_path)
    _write(tmp_path, "mdc/coordinator/local_worker.py", "HOST = '127.0.0.1'\n")
    _write(
        tmp_path,
        "mdc/coordinator/scheduler.py",
        '"""Never use 127.0.0.1 here."""\n\ndef f():\n    """Not localhost either."""\n',
    )
    assert _status(cr.run_checks(tmp_path, 0), "R2")[0] == "PASS"


def test_r2_loopback_default_bind_detected(tmp_path: Path) -> None:
    _minimal_tree(tmp_path)
    _write(tmp_path, "configs/default.yaml", 'network:\n  coordinator_bind: "127.0.0.1"  # x\n')
    status, problems = _status(cr.run_checks(tmp_path, 0), "R2")
    assert status == "FAIL"
    assert "coordinator_bind default is loopback" in problems[0]


def test_r2_cli_flags_required_from_their_phase(tmp_path: Path) -> None:
    _minimal_tree(tmp_path)
    assert _status(cr.run_checks(tmp_path, 2), "R2")[0] == "PASS"
    status, problems = _status(cr.run_checks(tmp_path, 4), "R2")
    assert status == "FAIL"
    joined = " ".join(problems)
    assert "--coordinator" in joined and "--bind" in joined and "--port" in joined
    _write(tmp_path, "mdc/worker/__main__.py", "FLAG = '--coordinator'\n")
    _write(tmp_path, "mdc/coordinator/__main__.py", "A = ['--bind', '--port']\n")
    assert _status(cr.run_checks(tmp_path, 4), "R2")[0] == "PASS"


# ----------------------------------------------------------- R6 rules


@pytest.mark.parametrize(
    "call",
    [
        "asyncio.start_server(h, '', 1)",
        "asyncio.open_connection('h', 1)",
        "loop.create_datagram_endpoint(p)",
        "socket.socket()",
        "read_frame(reader)",
        "write_frame(writer, msg, lock)",
    ],
)
def test_r6_network_module_without_netlog_detected(tmp_path: Path, call: str) -> None:
    _minimal_tree(tmp_path)
    _write(tmp_path, "mdc/coordinator/server.py", f"async def f():\n    {call}\n")
    status, problems = _status(cr.run_checks(tmp_path, 0), "R6")
    assert status == "FAIL"
    assert "never uses NetLog" in problems[0]


def test_r6_network_module_with_netlog_passes(tmp_path: Path) -> None:
    _minimal_tree(tmp_path)
    _write(
        tmp_path,
        "mdc/coordinator/server.py",
        "from mdc.common.netlog import NetLog\nasync def f(netlog: NetLog):\n"
        "    netlog.local('-', 'LISTEN')\n    await asyncio.start_server(h, '', 1)\n",
    )
    status, _ = _status(cr.run_checks(tmp_path, 0), "R6")
    assert status == "PASS"


def test_r6_exempt_helpers(tmp_path: Path) -> None:
    _minimal_tree(tmp_path)
    _write(tmp_path, "mdc/common/protocol.py", "async def f(r):\n    return await read_frame(r)\n")
    _write(tmp_path, "mdc/common/tls.py", "async def f():\n    await asyncio.open_connection()\n")
    _write(tmp_path, "mdc/coordinator/diag.py", "import socket\ns = socket.socket()\n")
    assert _status(cr.run_checks(tmp_path, 0), "R6")[0] == "PASS"


def test_r6_missing_netlog_module_detected(tmp_path: Path) -> None:
    _write(tmp_path, "configs/default.yaml", 'network:\n  coordinator_bind: "0.0.0.0"\n')
    status, problems = _status(cr.run_checks(tmp_path, 0), "R6")
    assert status == "FAIL"
    assert "netlog.py" in problems[0]


# ----------------------------------------------------------- Phase 11 dashboard


def test_dashboard_imports_no_forbidden_package() -> None:
    """R1: the dashboard's HTTP/WebSocket server is ours (no web framework, no http.server)."""
    import ast  # noqa: PLC0415

    found = []
    for path in sorted((REPO / "mdc" / "dashboard").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for lineno, name in cr._imports(tree):
            if cr.is_forbidden_import(name):
                found.append(f"{path.name}:{lineno} {name}")
    assert found == []


def test_http_server_listens_with_asyncio_start_server() -> None:
    """R1: ``HttpServer.start`` calls ``asyncio.start_server`` (plain stdlib sockets)."""
    import ast  # noqa: PLC0415

    tree = ast.parse((REPO / "mdc" / "dashboard" / "httpserver.py").read_text(encoding="utf-8"))
    server = next(
        n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "HttpServer"
    )
    start = next(
        n for n in server.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "start"
    )
    calls = [ast.unparse(n.func) for n in ast.walk(start) if isinstance(n, ast.Call)]
    assert "asyncio.start_server" in calls
