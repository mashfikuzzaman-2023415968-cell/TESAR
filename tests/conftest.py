"""Shared pytest fixtures (spec G.1).

Provided so far (later phases add certificate, registry, worker and
coordinator fixtures as their components appear):

* ``repo_root``      — absolute path of the repository.
* ``tmp_state_dir``  — a fresh private state directory (mode 0700). Phase 1
  adds the coordinator certificate and ``devices.json`` fixtures on top of it.
* ``free_port``      — a TCP port that was free a moment ago.
* ``lan_ip``         — this machine's non-loopback IPv4 address, or ``None``.
* an autouse guard that fails any test during which asyncio reported a
  destroyed pending task or a task exception that was never retrieved.
* a results writer: with ``MDC_GATE_RESULTS`` set, every test id and skip
  reason is written to that JSON file for the gate's skip guard (G.2 step 16).

Every fixture cleans up after itself even when the test fails.
"""

from __future__ import annotations

import contextlib
import gc
import json
import logging
import os
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest

from mdc.common.statedir import ensure_private_dir

REPO_ROOT = Path(__file__).resolve().parent.parent
# Documentation address (TEST-NET-2, RFC 5737): connecting a UDP socket to it
# picks the outgoing interface without sending a single packet.
_ROUTE_PROBE = ("198.51.100.1", 9)


@pytest.fixture
def repo_root() -> Path:
    """Absolute path of the repository root."""
    return REPO_ROOT


@pytest.fixture
def tmp_state_dir(tmp_path: Path) -> Path:
    """A fresh private state directory (0700), like ``~/.mdc`` but per test."""
    return ensure_private_dir(tmp_path / "state")


@pytest.fixture
def free_port() -> int:
    """A TCP port on all interfaces that was free when the fixture ran."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("", 0))
        return int(sock.getsockname()[1])


def detect_test_lan_ip() -> str | None:
    """The machine's primary non-loopback IPv4 address, or ``None`` if offline."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.connect(_ROUTE_PROBE)
        except OSError:
            return None
        address = str(sock.getsockname()[0])
    return None if address.startswith("127.") or address == "0.0.0.0" else address


@pytest.fixture
def lan_ip() -> str | None:
    """Non-loopback IPv4 address for the R2 test, or ``None`` (test then skips
    with the reason "no non-loopback IPv4 interface")."""
    return detect_test_lan_ip()


# ------------------------------------------------------------ asyncio leak guard

_ASYNCIO_LEAK_MESSAGES = (
    "Task was destroyed but it is pending",
    "Task exception was never retrieved",
    "Future exception was never retrieved",
)


class _AsyncioLeakDetector(logging.Handler):
    """Collects asyncio's reports of leaked tasks and unretrieved exceptions.

    asyncio's default exception handler reports both through the ``asyncio``
    logger, so listening there catches them whichever event loop the test used.
    """

    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if any(m in message for m in _ASYNCIO_LEAK_MESSAGES):
            self.messages.append(message.splitlines()[0])


@pytest.fixture(autouse=True)
def _no_asyncio_leaks() -> Iterator[None]:
    """Fail the test if asyncio reported a leaked task or a lost exception.

    These mean a background task was never awaited or cancelled, the kind of
    leak spec Section 12 forbids. ``gc.collect()`` forces the reports of
    objects that died during the test to appear before the check.
    """
    detector = _AsyncioLeakDetector()
    asyncio_log = logging.getLogger("asyncio")
    asyncio_log.addHandler(detector)
    try:
        yield
        gc.collect()
    finally:
        asyncio_log.removeHandler(detector)
    if detector.messages:
        pytest.fail("asyncio reported: " + "; ".join(detector.messages))


# ------------------------------------------------------------ gate results file

_RESULTS_ENV = "MDC_GATE_RESULTS"
_gate_results: dict[str, dict[str, str]] = {}


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    """Record every test id and whether it was skipped (for the phase gate).

    Writing them as JSON lets the skip/regression guard compare runs without
    parsing junit XML.
    """
    if not os.environ.get(_RESULTS_ENV):
        return
    entry = _gate_results.setdefault(report.nodeid, {"outcome": "passed", "reason": ""})
    if report.skipped:
        entry["outcome"] = "skipped"
        longrepr = report.longrepr
        entry["reason"] = str(longrepr[2]) if isinstance(longrepr, tuple) else str(longrepr)
    elif report.failed:
        entry["outcome"] = "failed"


def pytest_sessionfinish(session: pytest.Session) -> None:
    """Write the recorded results to ``$MDC_GATE_RESULTS`` (if set)."""
    target = os.environ.get(_RESULTS_ENV)
    if target:
        with contextlib.suppress(OSError):
            Path(target).parent.mkdir(parents=True, exist_ok=True)
        Path(target).write_text(json.dumps(_gate_results, indent=1, sort_keys=True))
