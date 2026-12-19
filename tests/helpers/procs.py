"""Subprocesses started by tests.

Tests must not depend on ``pip install -e .`` (CI installs only the locked
dependencies), so child processes get the repository root on ``PYTHONPATH``.
Every long-running child is started in its own process group so a test can
kill it together with anything it spawned (the coordinator's local worker).
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def child_env(**overrides: str) -> dict[str, str]:
    """``os.environ`` + repository on PYTHONPATH + overrides (MDC_JOIN_CODE removed)."""
    env = dict(os.environ)
    env.pop("MDC_JOIN_CODE", None)
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(REPO) + (os.pathsep + existing if existing else "")
    env.update(overrides)
    return env


def start_module(module: str, *args: str, cwd: Path) -> subprocess.Popen[str]:
    """``python -m <module> args`` in its own process group, output captured as text."""
    return subprocess.Popen(
        [sys.executable, "-m", module, *args],
        cwd=cwd,
        env=child_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )


def kill_group(proc: subprocess.Popen[str]) -> None:
    """SIGKILL the process group of ``proc`` (no-op if it already exited)."""
    if proc.poll() is None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate(timeout=10)
