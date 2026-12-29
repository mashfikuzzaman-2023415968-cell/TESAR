"""THE phase gate (spec Section G.2). Run after every phase.

Usage::

    python scripts/phase_gate.py --phase N [--repeat-e2e K] [--offline] [--keep-going] [--soak]

Steps, in order: environment, compile, format, lint, types, SAST, forbidden
patterns, worker isolation, lab-requirements check, dependency audit,
unit/property/integration/compliance/ui tests with coverage, the security
suite, e2e tests (phase >= 4, three times at milestones), perf smoke
(phase >= 9) and soak (phase 14), per-module coverage of security-critical
modules, the skip/regression guard (with the per-phase minimum number of new
test functions) and the phase-specific checks of every phase <= N. It stops at
the first failure unless ``--keep-going`` is given, always prints a summary
table, writes ``runs/gates/phase-N.json``, records the run in ``PROGRESS.md``
and finally prints ``PHASE N GATE: PASS`` or ``PHASE N GATE: FAIL (step X)``.

Every external tool is invoked as ``sys.executable -m <tool>`` with an
argument list (never a shell) and a timeout, so the gate uses exactly the
tools installed in the current virtual environment.
"""

from __future__ import annotations

import argparse
import ast
import csv
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
GATES_DIR = ROOT / "runs" / "gates"
# Committed with every phase so the guard survives fresh clones and the
# hand-over between developers (spec G.2 step 16). CI only reads it.
BASELINE = ROOT / "tests" / "gate_baseline.json"

# Per-module line coverage >= 95 % for these, from the phase each is introduced.
SECURITY_CRITICAL_COVERAGE: dict[str, int] = {
    "mdc/common/protocol.py": 1,
    "mdc/common/auth.py": 1,
    "mdc/common/tls.py": 1,
    "mdc/common/validation.py": 1,
    "mdc/common/credentials.py": 1,
    "mdc/coordinator/enrollment.py": 1,
    "mdc/common/ratelimit.py": 4,
    "mdc/coordinator/verifier.py": 10,
    "mdc/dashboard/auth.py": 11,
    "mdc/dashboard/httpserver.py": 11,
    "mdc/dashboard/websocket.py": 11,
}
CRITICAL_THRESHOLD = 95.0
MILESTONE_PHASES = {5, 10, 14}
TOOL_TIMEOUT_S = 1800
# Coverage thresholds T(N) (spec G.2): (last phase of band, percent).
COVERAGE_BANDS = ((3, 70), (7, 80), (14, 85))
# Minimum number of test functions each phase adds (spec G.3; parametrized
# cases count once). Floors, not targets.
MIN_NEW_TESTS = {
    0: 80,
    1: 160,
    2: 80,
    3: 70,
    4: 60,
    5: 30,
    6: 22,
    7: 16,
    8: 16,
    9: 20,
    10: 22,
    11: 70,
    12: 10,
    13: 11,
    14: 3,
}
E2E_FROM_PHASE = 4
PERF_FROM_PHASE = 9
SOAK_PHASE = 14
LAST_PHASE = 14
PYTEST_NO_TESTS = 5  # pytest exit code: no tests collected
# Skip reasons that may appear without failing the guard, if DECISIONS.md
# records them (spec G.2 step 16): optional dependency, no LAN interface.
ALLOWED_SKIP_MARKERS = ("pulp", "no non-loopback ipv4")
TEST_IMAGES = ("test_512.png", "test_1024.png", "test_2048.png", "test_1000x1300.png")
# Built by concatenation so this file does not list itself as a suppression.
NOSEC_MARKER = "# " + "nosec"
NET_LINE_RE = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3}  NET  ")


def coverage_threshold(phase: int) -> int:
    """T(N): 70 % for phases 0-3, 80 % for 4-7, 85 % for 8-14."""
    for last_phase, percent in COVERAGE_BANDS:
        if phase <= last_phase:
            return percent
    return COVERAGE_BANDS[-1][1]


@dataclass
class StepResult:
    """Outcome of one gate step."""

    name: str
    status: str  # PASS | FAIL | SKIP
    duration_s: float
    notes: str = ""


@dataclass
class Gate:
    """Gate state shared by all steps."""

    phase: int
    repeat_e2e: int
    offline: bool
    keep_going: bool
    soak: bool
    results: list[StepResult] = field(default_factory=list)
    exemptions: list[str] = field(default_factory=list)
    result_files: list[Path] = field(default_factory=list)
    coverage_json: Path = GATES_DIR / "coverage.json"
    coverage_total: float | None = None
    test_ids: set[str] = field(default_factory=set)
    skipped: dict[str, str] = field(default_factory=dict)
    test_functions: int = 0
    new_test_functions: int = 0
    branch: str = "unknown"


class StepFailed(Exception):
    """Raised inside a step to mark it FAIL with a note."""


class StepSkipped(Exception):
    """Raised inside a step to mark it SKIP with a note."""


def run(
    cmd: list[str],
    timeout: float = TOOL_TIMEOUT_S,
    env: dict[str, str] | None = None,
    cwd: Path = ROOT,
) -> subprocess.CompletedProcess[str]:
    """Run a command (argument list, no shell), echoing the tail of its output."""
    print(f"  $ {' '.join(cmd)}", flush=True)
    proc = subprocess.run(  # fixed argv of our own tools, no shell
        cmd,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        check=False,
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    if output.strip():
        print("    " + "\n    ".join(output.rstrip().splitlines()[-60:]), flush=True)
    return proc


def py(*args: str) -> list[str]:
    """``[sys.executable, *args]``."""
    return [sys.executable, *args]


def expect_ok(proc: subprocess.CompletedProcess[str], what: str) -> None:
    """Fail the step if the process exited non-zero."""
    if proc.returncode != 0:
        raise StepFailed(f"{what} exited with {proc.returncode}")


def in_ci() -> bool:
    """True inside GitHub Actions (or any CI that sets ``CI=true``)."""
    return os.environ.get("CI", "").lower() == "true"


# ----------------------------------------------------------------------- steps


def step_environment(gate: Gate) -> str:
    """Python version, tools present, no stray secret files, git branch."""
    missing = []
    for module in ("ruff", "mypy", "bandit", "pytest"):
        proc = run(py("-m", module, "--version"), timeout=120)
        if proc.returncode != 0:
            missing.append(module)
    if missing:
        raise StepFailed(f"missing tools: {missing} (pip install -r requirements-dev.txt)")
    stray: list[str] = []
    skip = {".git", ".venv", "venv", "runs", "dist", "__pycache__", "node_modules"}
    for path in ROOT.rglob("*"):
        if any(part in skip for part in path.relative_to(ROOT).parts):
            continue
        rel = path.relative_to(ROOT).as_posix()
        secret_like = path.suffix in {".join", ".pem", ".key"}
        if path.is_file() and secret_like and not rel.startswith("tests/fixtures/"):
            stray.append(rel)
    if stray:
        raise StepFailed(f"secret-like files in the working tree: {stray}")
    git = shutil.which("git")
    if git and (ROOT / ".git").exists():
        proc = run([git, "rev-parse", "--abbrev-ref", "HEAD"], timeout=60)
        gate.branch = proc.stdout.strip() or "unknown"
    return f"Python {sys.version.split()[0]}; tools ok; branch {gate.branch}"


def step_compile(gate: Gate) -> str:
    """Byte-compile every Python file (catches syntax errors everywhere)."""
    targets = [d for d in ("mdc", "scripts", "experiments", "tests") if (ROOT / d).exists()]
    expect_ok(run(py("-m", "compileall", "-q", *targets)), "compileall")
    return ", ".join(targets)


def step_format(gate: Gate) -> str:
    """``ruff format --check .``"""
    expect_ok(run(py("-m", "ruff", "format", "--check", ".")), "ruff format")
    return "formatted"


def step_lint(gate: Gate) -> str:
    """``ruff check .`` with the rule sets configured in pyproject.toml."""
    expect_ok(run(py("-m", "ruff", "check", ".")), "ruff check")
    return "E,F,W,I,B,UP,S,SIM,C4,RUF,ASYNC,PL clean"


def step_types(gate: Gate) -> str:
    """``mypy mdc`` (strict for security-critical packages)."""
    expect_ok(run(py("-m", "mypy", "mdc")), "mypy")
    return "mypy clean"


def step_sast(gate: Gate) -> str:
    """``bandit -r mdc scripts -c pyproject.toml -ll`` (medium/high fail)."""
    expect_ok(
        run(py("-m", "bandit", "-q", "-r", "mdc", "scripts", "-c", "pyproject.toml", "-ll")),
        "bandit",
    )
    return "no medium/high findings"


def step_forbidden(gate: Gate) -> str:
    """Forbidden-pattern scanner (G.4); exemptions are listed for review."""
    proc = run(py("scripts/check_forbidden.py", "--json"))
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise StepFailed("check_forbidden produced no JSON") from exc
    gate.exemptions = [
        f"forbidden-ok {e['path']}:{e['line']} {e['rule']}" for e in data.get("exemptions", [])
    ]
    gate.exemptions += _nosec_lines()
    if data.get("violations"):
        raise StepFailed(f"{len(data['violations'])} violation(s)")
    return f"clean; {len(gate.exemptions)} reviewed exemption(s)"


def _nosec_lines() -> list[str]:
    """Every bandit "nosec" suppression, so reviewers see them in the report."""
    found = []
    for top in ("mdc", "scripts", "experiments"):
        for path in sorted((ROOT / top).rglob("*.py")) if (ROOT / top).exists() else []:
            for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                if NOSEC_MARKER in line:
                    found.append(f"nosec {path.relative_to(ROOT).as_posix()}:{i}")
    return found


def step_isolation(gate: Gate) -> str:
    """Worker-side code imports nothing from coordinator/dashboard/third party."""
    expect_ok(run(py("scripts/check_worker_isolation.py")), "check_worker_isolation")
    return "worker side = stdlib + numpy"


def step_requirements(gate: Gate) -> str:
    """Lab requirements R1/R2/R6 static check (G.7)."""
    proc = run(py("scripts/check_requirements.py", "--phase", str(gate.phase)))
    expect_ok(proc, "check_requirements")
    return "R1 R2 R6 PASS (R3-R5 by tests)"


def step_audit(gate: Gate) -> str:
    """``pip-audit`` against the lock files (needs network)."""
    if gate.offline:
        raise StepSkipped("offline: dependency audit skipped — run later without --offline")
    lock_files = ("requirements.lock", "requirements-worker.lock")
    locks = [p for p in lock_files if (ROOT / p).exists()]
    if len(locks) < len(lock_files):
        raise StepFailed("requirements.lock and requirements-worker.lock must both exist")
    args = ["-m", "pip_audit", "--progress-spinner", "off", "--disable-pip", "--require-hashes"]
    # Pillow's expression evaluator can crash; TESAR never uses it (test_sec_static.py checks)
    # and no fixed release exists yet. Remove once one does: DECISIONS.md, 2026-12-23.
    args += ["--ignore-vuln", "CVE-2026-137940"]
    for lock in locks:
        args += ["-r", lock]
    expect_ok(run(py(*args), timeout=900), "pip-audit")
    return "no known vulnerabilities (CVE-2026-137940 ignored, see DECISIONS.md)"


def _pytest(
    gate: Gate, label: str, marker: str, extra: list[str]
) -> subprocess.CompletedProcess[str]:
    """Run pytest for one marker expression, recording outcomes as JSON.

    ``tests/conftest.py`` writes every test id and skip reason to the file named
    by ``MDC_GATE_RESULTS``; the skip guard reads those files.
    """
    GATES_DIR.mkdir(parents=True, exist_ok=True)
    results = GATES_DIR / f"results-{label}.json"
    results.unlink(missing_ok=True)
    gate.result_files.append(results)
    env = dict(os.environ, MDC_GATE_RESULTS=str(results))
    cmd = py("-m", "pytest", "-q", "-m", marker, *extra)
    return run(cmd, timeout=7200, env=env)


def step_unit(gate: Gate) -> str:
    """Unit + property + integration + compliance + ui tests, coverage >= T(N)."""
    threshold = coverage_threshold(gate.phase)
    proc = _pytest(
        gate,
        "unit",
        "not e2e and not soak and not perf",
        [
            "--cov=mdc",
            "--cov-branch",
            "--cov-report=term-missing:skip-covered",
            f"--cov-report=json:{gate.coverage_json}",
            f"--cov-fail-under={threshold}",
        ],
    )
    expect_ok(proc, "pytest (unit/property/integration/compliance/ui)")
    total = float(json.loads(gate.coverage_json.read_text())["totals"]["percent_covered"])
    gate.coverage_total = total
    return f"coverage {total:.1f}% (threshold {threshold}%)"


def step_security(gate: Gate) -> str:
    """The security suite (``pytest -m security``)."""
    proc = _pytest(gate, "security", "security", [])
    if proc.returncode == PYTEST_NO_TESTS:
        raise StepFailed("no security tests collected")
    expect_ok(proc, "pytest -m security")
    return "security suite green"


def step_e2e(gate: Gate) -> str:
    """End-to-end tests, repeated K times (K forced to 3 at milestones)."""
    if gate.phase < E2E_FROM_PHASE:
        raise StepSkipped("e2e tests start at Phase 4")
    repeat = max(gate.repeat_e2e, 3 if gate.phase in MILESTONE_PHASES else 1)
    for i in range(repeat):
        proc = _pytest(gate, f"e2e-{i + 1}", "e2e", [])
        if proc.returncode == PYTEST_NO_TESTS:
            raise StepFailed("no e2e tests collected")
        expect_ok(proc, f"pytest -m e2e (run {i + 1}/{repeat})")
    return f"e2e green x{repeat}"


def step_perf_soak(gate: Gate) -> str:
    """Perf smoke (phase >= 9) and soak (phase 14 or --soak)."""
    notes = []
    if gate.phase >= PERF_FROM_PHASE:
        expect_ok(_pytest(gate, "perf", "perf", []), "pytest -m perf")
        notes.append("perf ok")
    if gate.phase >= SOAK_PHASE or gate.soak:
        # The soak test sets @pytest.mark.timeout(0) itself; -p no:timeout would
        # unregister that marker and break --strict-markers collection.
        expect_ok(_pytest(gate, "soak", "soak", []), "pytest -m soak")
        notes.append("soak ok")
    if not notes:
        raise StepSkipped("perf from Phase 9, soak at Phase 14")
    return ", ".join(notes)


def step_critical_coverage(gate: Gate) -> str:
    """Per-module line coverage >= 95 % for security-critical modules."""
    due = {m: p for m, p in SECURITY_CRITICAL_COVERAGE.items() if p <= gate.phase}
    if not due:
        raise StepSkipped("no security-critical module due yet")
    if not gate.coverage_json.exists():
        raise StepFailed("coverage.json missing (unit step did not run)")
    files = json.loads(gate.coverage_json.read_text())["files"]
    low = []
    notes = []
    for module in sorted(due):
        summary = files.get(module, {}).get("summary")
        if summary is None:
            low.append(f"{module}: not measured")
            continue
        statements = summary["num_statements"]
        covered = summary["covered_lines"]
        pct = 100.0 if statements == 0 else 100.0 * covered / statements
        notes.append(f"{Path(module).name} {pct:.0f}%")
        if pct < CRITICAL_THRESHOLD:
            low.append(f"{module}: {pct:.1f}%")
    if low:
        raise StepFailed("below 95%: " + "; ".join(low))
    return ", ".join(notes)


def _collect_results(files: list[Path]) -> tuple[set[str], dict[str, str]]:
    """Return (all test ids, skipped test id -> reason) from the gate's result files."""
    tests: set[str] = set()
    skipped: dict[str, str] = {}
    for path in files:
        if not path.exists():
            continue
        data = json.loads(path.read_text())
        for test_id, entry in data.items():
            tests.add(test_id)
            if entry.get("outcome") == "skipped":
                skipped[test_id] = entry.get("reason", "")
    return tests, skipped


def count_test_functions(tests_dir: Path) -> int:
    """Number of ``test_*`` functions under ``tests/`` (parametrized = once)."""
    total = 0
    for path in sorted(tests_dir.rglob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        total += sum(
            1
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name.startswith("test_")
        )
    return total


def load_baseline() -> dict[str, Any]:
    """The committed baseline (empty before the first PASS)."""
    if BASELINE.exists():
        data = json.loads(BASELINE.read_text())
        if isinstance(data, dict):
            return data
    return {}


def step_skip_guard(gate: Gate) -> str:
    """Vanished tests, new skips or too few new tests fail the gate."""
    tests, skipped = _collect_results(gate.result_files)
    gate.test_ids, gate.skipped = tests, skipped
    baseline = load_baseline()
    base_tests = set(baseline.get("tests", []))
    base_skips = set(baseline.get("skipped", []))
    decisions_path = ROOT / "DECISIONS.md"
    decisions = (
        decisions_path.read_text(encoding="utf-8").lower() if decisions_path.exists() else ""
    )
    problems = []
    vanished = sorted(base_tests - tests)
    if vanished:
        problems.append(f"{len(vanished)} test(s) from earlier gates are missing: {vanished[:5]}")
    for test_id, reason in sorted(skipped.items()):
        if test_id in base_skips:
            continue
        allowed = any(m in reason.lower() and m in decisions for m in ALLOWED_SKIP_MARKERS)
        if not allowed:
            problems.append(f"new skip {test_id}: {reason}")
    gate.test_functions = count_test_functions(ROOT / "tests")
    per_phase: dict[str, int] = baseline.get("test_functions", {})
    previous = per_phase.get(str(gate.phase - 1), 0) if gate.phase > 0 else 0
    gate.new_test_functions = gate.test_functions - previous
    floor = MIN_NEW_TESTS[gate.phase]
    if gate.new_test_functions < floor:
        problems.append(
            f"phase {gate.phase} added {gate.new_test_functions} test functions; "
            f"the minimum is {floor} (spec G.3)"
        )
    if problems:
        raise StepFailed("; ".join(problems))
    return (
        f"{len(tests)} test cases, {len(skipped)} skipped (all known); "
        f"{gate.test_functions} test functions, +{gate.new_test_functions} this phase "
        f"(min {floor})"
    )


def write_baseline(gate: Gate) -> None:
    """Record the passing state (only after a full PASS, never in CI)."""
    baseline = load_baseline()
    per_phase = dict(baseline.get("test_functions", {}))
    per_phase[str(gate.phase)] = gate.test_functions
    data = {
        "phase": gate.phase,
        "tests": sorted(gate.test_ids | set(baseline.get("tests", []))),
        "skipped": sorted(gate.skipped),
        "test_functions": per_phase,
    }
    BASELINE.write_text(json.dumps(data, indent=1) + "\n")


# ------------------------------------------------------- phase-specific checks


def _import_repo() -> None:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))


def check_p0(gate: Gate) -> str:
    """P0: config validates; test images exist; private state dir; NetLog line format."""
    _import_repo()
    from mdc.common.config import load_config  # noqa: PLC0415 - imported after sys.path fix
    from mdc.common.netlog import NetLog  # noqa: PLC0415
    from mdc.common.statedir import (  # noqa: PLC0415
        ensure_private_dir,
        posix_permissions_supported,
        write_private_file,
    )

    load_config(ROOT / "configs" / "default.yaml")
    missing = [i for i in TEST_IMAGES if not (ROOT / "data" / "images" / i).exists()]
    if missing:
        expect_ok(run(py("scripts/make_test_images.py")), "make_test_images")
        missing = [i for i in TEST_IMAGES if not (ROOT / "data" / "images" / i).exists()]
        if missing:
            raise StepFailed(f"test images still missing: {missing}")
    with tempfile.TemporaryDirectory() as tmp:
        state = ensure_private_dir(Path(tmp) / "state")
        secret = write_private_file(state / "probe", b"x")
        if posix_permissions_supported():
            dmode = state.stat().st_mode & 0o777
            fmode = secret.stat().st_mode & 0o777
            if dmode != 0o700 or fmode != 0o600:  # noqa: PLR2004
                raise StepFailed(f"state dir mode {dmode:o} / file mode {fmode:o}")
    stream = io.StringIO()
    with NetLog("coord", "normal", "never", stream=stream) as netlog:
        netlog.local("0.0.0.0:50010", "LISTEN", tls="on")
    line = stream.getvalue().strip()
    if not NET_LINE_RE.match(line) or "LISTEN" not in line:
        raise StepFailed(f"NetLog line has the wrong format: {line!r}")
    return "config ok; 4 images; state dir 0700 / files 0600; NetLog format ok"


def check_p1(gate: Gate) -> str:
    """P1: temp cert; enroll a device; join-code round trip; TLS pin ok / wrong pin fails.

    The test server records every byte it receives, so the wrong-pin case proves that
    no application byte left the client (spec S.3.4)."""
    import asyncio  # noqa: PLC0415

    _import_repo()
    from mdc.common import tls  # noqa: PLC0415
    from mdc.common.credentials import (  # noqa: PLC0415
        decode_join_code,
        encode_join_code,
        read_join_file,
        write_join_file,
    )
    from mdc.coordinator.certs import generate_certificate  # noqa: PLC0415
    from mdc.coordinator.enrollment import DeviceRegistry  # noqa: PLC0415

    probe = b"gate-probe"

    async def handshake(cert_path: Path, key_path: Path, pin: str) -> tuple[bool, bytes]:
        received = bytearray()
        done = asyncio.Event()

        async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                async with asyncio.timeout(5):
                    received.extend(await reader.read(len(probe)))
            except (OSError, TimeoutError):
                pass
            finally:
                writer.close()
                done.set()

        server = await asyncio.start_server(
            handle, "127.0.0.1", 0, ssl=tls.server_context(cert_path, key_path)
        )
        port = server.sockets[0].getsockname()[1]
        try:
            try:
                _, writer = await tls.connect_pinned("127.0.0.1", port, pin, 5)
            except tls.PinMismatchError:
                pinned = False
            else:
                pinned = True
                writer.write(probe)
                await writer.drain()
                writer.close()
            async with asyncio.timeout(5):
                await done.wait()
        finally:
            server.close()
            await server.wait_closed()
        return pinned, bytes(received)

    with tempfile.TemporaryDirectory() as tmp:
        state = Path(tmp) / "state"
        cert = generate_certificate(state, 30)
        code = DeviceRegistry(state).enroll("gate-check", "127.0.0.1", 50010, cert.fingerprint)
        if decode_join_code(encode_join_code(code)) != code:
            raise StepFailed("join code round trip changed the code")
        if read_join_file(write_join_file(Path(tmp) / "gate.join", code)) != code:
            raise StepFailed("join file round trip changed the code")
        ok, data = asyncio.run(handshake(cert.cert_path, cert.key_path, cert.fingerprint))
        if not ok or data != probe:
            raise StepFailed("TLS handshake with the correct pin did not carry data")
        ok, data = asyncio.run(handshake(cert.cert_path, cert.key_path, "sha256:" + "0" * 64))
        if ok:
            raise StepFailed("TLS handshake with a WRONG pin succeeded")
        if data:
            raise StepFailed(f"wrong pin: server received {len(data)} application byte(s)")
    return "cert ok; enroll ok; join code round trip; pin ok / wrong pin refused, 0 bytes sent"


def check_p2(gate: Gate) -> str:
    """P2: ``cli reference`` on test_1000x1300.png equals the tiled in-process assembly,
    and ``cli reference --check-hash`` reproduces the pinned reference hash."""
    _import_repo()
    import numpy as np  # noqa: PLC0415

    from mdc.coordinator.job_builder import (  # noqa: PLC0415
        build_image_job_from_array,
        execute_inprocess,
        load_image,
    )

    image_path = ROOT / "data" / "images" / "test_1000x1300.png"
    with tempfile.TemporaryDirectory() as tmp:
        ref_path = Path(tmp) / "ref.png"
        args = ["--image", str(image_path), "--r", "2", "--iters", "8", "--out", str(ref_path)]
        expect_ok(run(py("-m", "mdc.cli", "reference", *args), timeout=600), "mdc.cli reference")
        expected = load_image(ref_path)
        job = build_image_job_from_array(load_image(image_path), 128, 2, 8, 64)
        tiled = execute_inprocess(job, [1, 3, 8, 2])["output"]
    if not np.array_equal(tiled, expected):
        differing = int(np.count_nonzero(tiled != expected))
        raise StepFailed(f"tiled output differs from reference in {differing} pixels")
    check = run(py("-m", "mdc.cli", "reference", "--check-hash"), timeout=300)
    expect_ok(check, "mdc.cli reference --check-hash")
    if not check.stdout.startswith("MATCH"):
        raise StepFailed(f"reference hash check: {check.stdout.strip()}")
    return (
        f"reference {expected.shape[1]}x{expected.shape[0]} == tiled ({len(job.tasks)} tasks); "
        "pinned hash MATCH"
    )


def check_p3(gate: Gate) -> str:
    """P3: worker ``--diag`` runs and prints no secret (output scanned for the join secret)."""
    import base64  # noqa: PLC0415

    _import_repo()
    from mdc.common.credentials import encode_join_code, write_join_file  # noqa: PLC0415
    from mdc.coordinator.certs import generate_certificate  # noqa: PLC0415
    from mdc.coordinator.enrollment import DeviceRegistry  # noqa: PLC0415

    with tempfile.TemporaryDirectory() as tmp:
        state = Path(tmp) / "state"
        cert = generate_certificate(state, 30)
        code = DeviceRegistry(state).enroll("gate-diag", "127.0.0.1", 50010, cert.fingerprint)
        join = write_join_file(Path(tmp) / "gate.join", code)
        proc = run(
            py(
                "-m",
                "mdc.worker",
                "--diag",
                "--join-file",
                str(join),
                "--battery",
                "mock",
                "--diag-listen-s",
                "0.5",
                "--discovery-port",
                "0",
            ),
            timeout=300,
            env={**os.environ, "HOME": tmp},
        )
        expect_ok(proc, "mdc.worker --diag")
        output = proc.stdout + proc.stderr
        secret_forms = [
            code.secret.hex(),
            base64.urlsafe_b64encode(code.secret).decode().rstrip("="),
            base64.b64encode(code.secret).decode(),
            encode_join_code(code),
            "MDC1.",
        ]
        leaked = [f for f in secret_forms if f in output]
        if leaked:
            raise StepFailed("worker --diag output contains secret material")
        if "benchmark" not in output:
            raise StepFailed("worker --diag output incomplete")
    return "worker --diag ok, no secret in output"


P4_COORD_EVENTS = ("ACCEPT", "HELLO", "WELCOME", "TASK_ASSIGN", "TASK_RESULT")
P4_WORKER_EVENTS = ("CONNECT", "TLS", "WELCOME", "TASK_ASSIGN", "TASK_RESULT")


def _net_events(text: str) -> list[str]:
    """EVENT column of every well-formed NET line (timestamp regex checked)."""
    found = []
    for line in text.splitlines():
        if NET_LINE_RE.match(line):
            parts = line.split()
            # date time NET role arrow peer EVENT ...
            if len(parts) >= 7:  # noqa: PLR2004 - the NET line layout
                found.append(parts[6])
    return found


def _require_net(text: str, events: tuple[str, ...], who: str) -> None:
    seen = set(_net_events(text))
    missing = [e for e in events if e not in seen]
    if missing:
        raise StepFailed(f"{who} console lacks NET lines {missing}")


@dataclass
class CliRun:
    """Outcome of :func:`_cli_job`: the report, events and every console."""

    report: dict[str, Any]
    events: list[dict[str, Any]]
    coord_out: str
    worker_outs: list[str]


def _cli_job(
    worker_flags: list[list[str]],
    sets: list[str],
    chaos: tuple[str, ...] = (),
    timeout_s: float = 300,
) -> CliRun:
    """Run a real headless coordinator plus one enrolled worker per entry of
    ``worker_flags`` (each its own process, loopback, TLS) until the job ends.

    ``chaos``: arguments for ``scripts/chaos.py`` (workers are named ``gate-w1``,
    ``gate-w2``, ...; its clock starts at the coordinator's ``job_started``)."""
    import socket  # noqa: PLC0415

    _import_repo()
    from mdc.common.credentials import write_join_file  # noqa: PLC0415
    from mdc.coordinator.certs import generate_certificate  # noqa: PLC0415
    from mdc.coordinator.enrollment import DeviceRegistry  # noqa: PLC0415

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp = Path(tmp_dir)
        state = tmp / "state"
        cert = generate_certificate(state, 30)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])
        registry = DeviceRegistry(state)
        joins = [
            write_join_file(
                tmp / f"w{i}.join",
                registry.enroll(f"gate-w{i}", "127.0.0.1", port, cert.fingerprint),
            )
            for i in range(1, len(worker_flags) + 1)
        ]
        env = {**os.environ, "HOME": tmp_dir, "PYTHONPATH": str(ROOT)}
        env.pop("MDC_JOIN_CODE", None)
        out = tmp / "run"
        settings = [
            f"security.state_dir={state}",
            "network.beacon_modes=[]",
            f"job.image_path={ROOT / 'data' / 'images' / 'test_512.png'}",
            "job.blur_radius=1",
            "job.blur_iterations=2",
            *sets,
        ]
        coord_cmd = py(
            "-m",
            "mdc.coordinator",
            "--headless",
            "--no-color",
            "--run-job",
            "--exit-after-job",
            "--wait-workers",
            str(len(worker_flags)),
            "--wait-timeout-s",
            "60",
            "--job-timeout-s",
            "240",
            "--bind",
            "127.0.0.1",
            "--port",
            str(port),
            "--output-dir",
            str(out),
            *(arg for item in settings for arg in ("--set", item)),
        )
        print(f"  $ {' '.join(coord_cmd)}", flush=True)
        procs: list[subprocess.Popen[str]] = []
        try:
            coord = subprocess.Popen(  # fixed argv of our own tool, no shell
                coord_cmd,
                cwd=tmp,
                env=env,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            procs.append(coord)
            for join, flags in zip(joins, worker_flags, strict=True):
                procs.append(
                    subprocess.Popen(  # fixed argv of our own tool, no shell
                        py(
                            "-m",
                            "mdc.worker",
                            "--join-file",
                            str(join),
                            "--battery",
                            "mock",
                            "--no-color",
                            "--coordinator",
                            f"127.0.0.1:{port}",
                            "--log-dir",
                            str(tmp / f"logs-{join.stem}"),
                            *flags,
                        ),
                        cwd=tmp,
                        env=env,
                        text=True,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                    )
                )
            chaos_proc = None
            if chaos:
                pids = tmp / "pids.json"
                pids.write_text(
                    json.dumps({f"gate-w{i}": p.pid for i, p in enumerate(procs[1:], 1)})
                )
                chaos_proc = subprocess.Popen(  # fixed argv of our own tool, no shell
                    py(
                        str(ROOT / "scripts" / "chaos.py"),
                        "--pids",
                        str(pids),
                        "--events",
                        str(out / "events.jsonl"),
                        *chaos,
                    ),
                    cwd=tmp,
                    env=env,
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                )
                procs.append(chaos_proc)
            coord_out, _ = coord.communicate(timeout=timeout_s)
        finally:
            for proc in procs:
                if proc.poll() is None:
                    proc.kill()
        worker_outs = [proc.communicate(timeout=30)[0] for proc in procs[1:]]
        if chaos:
            chaos_out = worker_outs.pop()
            print("  chaos: " + chaos_out.strip().replace("\n", "; "), flush=True)
            if "-> ok" not in chaos_out:
                raise StepFailed(f"chaos.py did not act: {chaos_out.strip()[-300:]}")
        if coord.returncode != 0:
            print(coord_out[-3000:])
            raise StepFailed(f"coordinator exited with {coord.returncode}")
        report = json.loads((out / "report.json").read_text())
        events = [
            json.loads(line)
            for line in (out / "events.jsonl").read_text().splitlines()
            if line.strip()
        ]
    if report.get("output_correct") is not True:
        raise StepFailed(f"output_correct={report.get('output_correct')}")
    return CliRun(report, events, coord_out, worker_outs)


def check_p4(gate: Gate) -> str:
    """P4: headless 512x512 job with 2 enrolled workers (round_robin) -> output_correct;
    both consoles show the Phase 4 NET lines with valid timestamps."""
    run = _cli_job([[], []], ["scheduler.policy=round_robin"])
    remote = [w for w in run.report["per_worker"].values() if not w["trusted"]]
    if len(remote) != 2 or any(w["tasks_ok"] < 1 for w in remote):  # noqa: PLR2004
        raise StepFailed("not every remote worker completed a task")
    _require_net(run.coord_out, P4_COORD_EVENTS, "coordinator")
    for i, text in enumerate(run.worker_outs, 1):
        _require_net(text, P4_WORKER_EVENTS, f"worker {i}")
    return (
        f"512x512 round_robin, 2 workers: output_correct, {run.report['attempts_ok']} "
        "attempts ok; coordinator + worker NET lines present"
    )


P5_LIVENESS = [
    "liveness.ping_interval_s=0.25",
    "liveness.suspect_after_s=1.0",
    "liveness.dead_after_s=2.0",
    "liveness.task_timeout_min_s=1.0",
    "liveness.task_timeout_factor=3.0",
    "liveness.task_timeout_slack_s=0.5",
]
P5_COORD_EVENTS = ("TIMEOUT", "RETRY", "STATE", "DISCONNECT")


def check_p5(gate: Gate) -> str:
    """P5: a real CLI run (64 tiles, remote workers only, local fallback) where
    ``scripts/chaos.py`` SIGKILLs worker 1 one second into the job and worker 2
    drops every result -> output_correct, no duplicate DONE, lost *and* timed-out
    attempts recovered, TIMEOUT/RETRY/STATE/DISCONNECT NET lines."""
    slow = ["--lab-mode", "--net-delay-ms", "400"]
    run = _cli_job(
        [slow, [*slow, "--drop-prob", "1.0"], slow],
        [
            *P5_LIVENESS,
            "scheduler.policy=round_robin",
            "scheduler.allow_local=false",
            "job.base_tile=64",
        ],
        chaos=("--kill", "gate-w1@1"),
    )
    done: dict[str, int] = {}
    for event in run.events:
        if event["type"] == "task_done":
            done[event["task_id"]] = done.get(event["task_id"], 0) + 1
    duplicated = sorted(t for t, n in done.items() if n > 1)
    if duplicated:
        raise StepFailed(f"tasks completed twice: {duplicated[:5]}")
    report = run.report
    if report["attempts_lost"] < 1 or report["attempts_timeout"] < 1:
        raise StepFailed(
            f"faults did not hit the job: lost={report['attempts_lost']}, "
            f"timeout={report['attempts_timeout']}"
        )
    if report["per_worker"]["gate-w2"]["tasks_ok"] != 0:
        raise StepFailed("the dropping worker had results accepted")
    _require_net(run.coord_out, P5_COORD_EVENTS, "coordinator")
    return (
        f"kill (chaos.py) + drop workers: output_correct, {len(done)} tasks done once each, "
        f"{report['attempts_lost']} lost / {report['attempts_timeout']} timed out recovered"
    )


P6_SENT_FIELDS = ("n_tiles", "est_rtt_s", "est_bw_bytes_per_s")


def check_p6(gate: Gate) -> str:
    """P6: the ``hetero5`` profile (its exact worker flags) runs a small job with the
    ``fastest`` policy through the real CLI -> output_correct; every worker was probed;
    ``attempt_sent`` events carry ``n_tiles``, ``est_rtt_s`` and ``est_bw_bytes_per_s``;
    the coordinator console shows PROBE/PROBE_ACK."""
    _import_repo()
    sys.path.insert(0, str(ROOT / "scripts"))
    import local_cluster  # noqa: PLC0415

    profile = local_cluster.load_profile(ROOT / "configs" / "cluster_profiles" / "hetero5.yaml")
    # Seeded like local_cluster.py (seed 1 + index): unseeded, a lucky dropper could end near 0.9.
    flags = [
        [
            *(["--lab-mode"] if profile.lab_mode else []),
            *("--slots", str(w.slots), "--seed", str(i), *w.args),
        ]
        for i, w in enumerate(profile.workers, 1)
    ]
    run = _cli_job(flags, ["scheduler.policy=fastest", "job.base_tile=64"])
    probed = {e["worker_id"] for e in run.events if e["type"] == "probe_done"}
    remote = {w["worker_id"] for w in run.report["per_worker"].values() if not w["trusted"]}
    if not remote <= probed:
        raise StepFailed(f"{len(remote - probed)} worker(s) never finished a probe")
    sent = [e for e in run.events if e["type"] == "attempt_sent"]
    lacking = [e["attempt_id"] for e in sent if any(f not in e for f in P6_SENT_FIELDS)]
    if not sent or lacking:
        raise StepFailed(f"attempt_sent events without {P6_SENT_FIELDS}: {lacking[:3]}")
    _require_net(run.coord_out, ("PROBE", "PROBE_ACK"), "coordinator")
    sizes = sorted({e["n_tiles"] for e in sent if e["task_ids"][0].startswith("s1_")})
    return (
        f"hetero5 + fastest: output_correct, {len(probed)} probed, "
        f"{len(sent)} attempts with estimates, tile chunk sizes {sizes}"
    )


P7_PROFILE_ORDER = (
    "fast-phone",
    "slow-phone",
    "flaky-phone",
    "dropper-phone",
    "crasher-phone",
    "laptop-b",
)  # hetero_faulty6 worker order -> gate-w1..gate-w6
P7_STABLE = ("fast-phone", "laptop-b")
P7_FAULTY = ("dropper-phone",)  # drops 20 % of tasks: enough history in any run


def check_p7(gate: Gate) -> str:
    """P7: ``hetero_faulty6`` (its exact worker flags), ``round_robin`` with single-tile
    chunks on a 1024x1024 image so every worker builds a history -> output_correct;
    every ``attempt_sent`` has ``predicted_R``; ``report.json`` has ``rep_final`` and
    ``lambda_final`` per worker and the dropper ends clearly below the stable workers."""
    _import_repo()
    sys.path.insert(0, str(ROOT / "scripts"))
    import local_cluster  # noqa: PLC0415

    profile = local_cluster.load_profile(
        ROOT / "configs" / "cluster_profiles" / "hetero_faulty6.yaml"
    )
    if tuple(w.name for w in profile.workers) != P7_PROFILE_ORDER:
        raise StepFailed("hetero_faulty6 worker order changed; update P7_PROFILE_ORDER")
    # Seeded like local_cluster.py (seed 1 + index): unseeded, a lucky dropper could end near 0.9.
    flags = [
        [
            *(["--lab-mode"] if profile.lab_mode else []),
            *("--slots", str(w.slots), "--seed", str(i), *w.args),
        ]
        for i, w in enumerate(profile.workers, 1)
    ]
    run = _cli_job(
        flags,
        [
            "scheduler.policy=round_robin",
            "chunking.adaptive=false",
            "chunking.fixed_chunk_tiles=1",
            "job.base_tile=64",
            f"job.image_path={ROOT / 'data' / 'images' / 'test_1024.png'}",
        ],
    )
    sent = [e for e in run.events if e["type"] == "attempt_sent"]
    lacking = [e["attempt_id"] for e in sent if "predicted_R" not in e]
    if not sent or lacking:
        raise StepFailed(f"attempt_sent events without predicted_R: {lacking[:3]}")
    per_worker = run.report["per_worker"]
    rep = {name: per_worker[f"gate-w{i}"] for i, name in enumerate(P7_PROFILE_ORDER, 1)}
    missing = [n for n, w in rep.items() if "rep_final" not in w or "lambda_final" not in w]
    if missing:
        raise StepFailed(f"report.json lacks rep_final/lambda_final for {missing}")
    stable = min(rep[n]["rep_final"] for n in P7_STABLE)
    faulty = max(rep[n]["rep_final"] for n in P7_FAULTY)
    if faulty > stable - 0.1:
        raise StepFailed(f"dropper rep {faulty:.2f} not clearly below stable {stable:.2f}")
    shown = " ".join(f"{n.split('-')[0]}={w['rep_final']:.2f}" for n, w in rep.items())
    return f"hetero_faulty6 + round_robin x1 tile: output_correct, rep_final {shown}"


P8_EXTRA_WORKERS = (
    ["--battery", "mock", "--mock-battery-pct", "15"],  # below the 20 % floor: no tasks
    ["--battery", "mock", "--mock-battery-pct", "15", "--mock-charging"],  # charging: allowed
)
P8_REPORT_FIELDS = ("energy_pred_j", "energy_meas_j", "battery_start", "budget_j")


def check_p8(gate: Gate) -> str:
    """P8: the ``hetero5`` profile (its exact worker flags) plus a 15 % worker and a 15 %
    charging worker run a small job with ``fastest`` through the real CLI ->
    output_correct; every ``attempt_sent`` has ``predicted_energy_j``; the 15 % worker
    gets no attempt and one ``worker_ineligible_battery`` event; the coordinator console
    shows ``ENERGY``; ``report.json`` has the energy fields for every worker."""
    _import_repo()
    sys.path.insert(0, str(ROOT / "scripts"))
    import local_cluster  # noqa: PLC0415

    profile = local_cluster.load_profile(ROOT / "configs" / "cluster_profiles" / "hetero5.yaml")
    # Seeded like local_cluster.py (seed 1 + index): unseeded, a lucky dropper could end near 0.9.
    flags = [
        [
            *(["--lab-mode"] if profile.lab_mode else []),
            *("--slots", str(w.slots), "--seed", str(i), *w.args),
        ]
        for i, w in enumerate(profile.workers, 1)
    ]
    flags.extend(list(extra) for extra in P8_EXTRA_WORKERS)
    low_name, plugged_name = f"gate-w{len(flags) - 1}", f"gate-w{len(flags)}"
    run = _cli_job(
        flags,
        ["scheduler.policy=fastest", "job.base_tile=64", "network.max_connections_per_ip=16"],
    )
    sent = [e for e in run.events if e["type"] == "attempt_sent"]
    lacking = [e["attempt_id"] for e in sent if "predicted_energy_j" not in e]
    if not sent or lacking:
        raise StepFailed(f"attempt_sent events without predicted_energy_j: {lacking[:3]}")
    per_worker = run.report["per_worker"]
    low_id = per_worker[low_name]["worker_id"]
    if any(e["worker_id"] == low_id for e in sent):
        raise StepFailed("the 15 % (not charging) worker was sent an attempt")
    announced = [e for e in run.events if e["type"] == "worker_ineligible_battery"]
    if [e["worker_id"] for e in announced] != [low_id]:
        raise StepFailed(f"expected one worker_ineligible_battery for {low_name}: {announced}")
    _require_net(run.coord_out, ("ENERGY",), "coordinator")
    missing = [n for n, w in per_worker.items() if any(f not in w for f in P8_REPORT_FIELDS)]
    if missing:
        raise StepFailed(f"report.json lacks energy fields for {missing}")
    if per_worker[plugged_name]["budget_j"] is not None:
        raise StepFailed("the charging worker must have no energy budget")
    spent = sum(w["energy_pred_j"] for w in per_worker.values())
    return (
        f"hetero5 + 15% + 15% charging, fastest: output_correct, {len(sent)} attempts with "
        f"predicted_energy_j, 15% worker 0 attempts + 1 worker_ineligible_battery, "
        f"model energy {spent:.1f} J"
    )


P9_REPORT_FIELDS = ("replication", "replicas", "reliability_target", "max_replicas")


def check_p9(gate: Gate) -> str:
    """P9: the ``hetero5`` profile (its exact worker flags) runs a small job with
    ``tesar`` through the real CLI -> output_correct; every ``attempt_sent`` has
    ``cost`` and ``purpose``, at least one with a numeric cost; ``report.json`` has
    ``replication``, ``replicas``, ``reliability_target`` and ``max_replicas``."""
    _import_repo()
    sys.path.insert(0, str(ROOT / "scripts"))
    import local_cluster  # noqa: PLC0415

    profile = local_cluster.load_profile(ROOT / "configs" / "cluster_profiles" / "hetero5.yaml")
    # Seeded like local_cluster.py (seed 1 + index): unseeded, a lucky dropper could end near 0.9.
    flags = [
        [
            *(["--lab-mode"] if profile.lab_mode else []),
            *("--slots", str(w.slots), "--seed", str(i), *w.args),
        ]
        for i, w in enumerate(profile.workers, 1)
    ]
    run = _cli_job(flags, ["scheduler.policy=tesar", "job.base_tile=64"])
    sent = [e for e in run.events if e["type"] == "attempt_sent"]
    lacking = [e["attempt_id"] for e in sent if "cost" not in e or "purpose" not in e]
    if not sent or lacking:
        raise StepFailed(f"attempt_sent events without cost/purpose: {lacking[:3]}")
    costed = [e for e in sent if isinstance(e["cost"], (int, float))]
    if not costed:
        raise StepFailed("no attempt_sent carries a numeric tesar cost")
    missing = [f for f in P9_REPORT_FIELDS if f not in run.report]
    if missing:
        raise StepFailed(f"report.json lacks {missing}")
    if run.report.get("policy") != "tesar":
        raise StepFailed(f"report.json policy is {run.report.get('policy')!r}, not tesar")
    return (
        f"hetero5, tesar: output_correct, {len(sent)} attempts with cost+purpose "
        f"({len(costed)} costed), {run.report['replicas']} replicas"
    )


P10_REPORT_FIELDS = (
    "verification_enabled",
    "verifications",
    "verification_mismatches",
    "verification_overhead_pct",
    "tiebreaks",
    "free_replica_matches",
    "repaired_tasks",
    "quarantined",
    "detection_latency_s",
)


def check_p10(gate: Gate) -> str:
    """P10: the ``hetero_malicious6`` profile (its exact worker flags) with
    ``verification.base_prob=1.0`` runs a job through the real CLI -> output_correct,
    at least one ``worker_quarantined`` event, and the verification report fields.

    A 1024x1024 image in 1-tile chunks (about 270 attempts) gives the 30 % liar
    enough results that two of them are caught with near certainty."""
    _import_repo()
    sys.path.insert(0, str(ROOT / "scripts"))
    import local_cluster  # noqa: PLC0415

    path = ROOT / "configs" / "cluster_profiles" / "hetero_malicious6.yaml"
    profile = local_cluster.load_profile(path)
    # Seeded like local_cluster.py (seed 1 + index): unseeded, a lucky dropper could end near 0.9.
    flags = [
        [
            *(["--lab-mode"] if profile.lab_mode else []),
            *("--slots", str(w.slots), "--seed", str(i), *w.args),
        ]
        for i, w in enumerate(profile.workers, 1)
    ]
    run = _cli_job(
        flags,
        [
            "scheduler.policy=tesar",
            "verification.base_prob=1.0",
            f"job.image_path={ROOT / 'data' / 'images' / 'test_1024.png'}",
            "job.base_tile=64",
            "chunking.adaptive=false",
            "chunking.fixed_chunk_tiles=1",
            "network.max_connections_per_ip=16",
        ],
    )
    quarantined = [e for e in run.events if e["type"] == "worker_quarantined"]
    if not quarantined:
        raise StepFailed("no worker_quarantined event although every result was verified")
    missing = [f for f in P10_REPORT_FIELDS if f not in run.report]
    if missing:
        raise StepFailed(f"report.json lacks {missing}")
    names = {w["worker_id"]: n for n, w in run.report["per_worker"].items()}
    caught = sorted(names.get(e["worker_id"], e["worker_id"]) for e in quarantined)
    return (
        f"hetero_malicious6, base_prob=1.0: output_correct, quarantined {caught}, "
        f"{run.report['verifications']} checks, {run.report['repaired_tasks']} repaired"
    )


def check_p11(gate: Gate) -> str:
    """P11: start the dashboard on a free port (fake backend) and check it with the
    raw-socket client from ``tests/helpers/http_client.py`` (never http.client/urllib):
    security headers present, 401 without a session, 403 without the CSRF header,
    403 on a foreign Origin, 400 on a foreign Host, websocket upgrade refused without
    a session and accepted with session + Origin, first message a snapshot."""
    import asyncio  # noqa: PLC0415

    _import_repo()
    from tests.helpers.dashboard import (  # noqa: PLC0415
        login,
        post_json,
        running_dashboard,
    )
    from tests.helpers.http_client import WsClient, request  # noqa: PLC0415

    job = {
        "policy": "tesar",
        "alpha": 0.5,
        "image": "test_512.png",
        "blur_iterations": 4,
        "verification": True,
        "check_all": False,
        "adaptive": True,
    }
    header_names = (
        "content-security-policy",
        "x-content-type-options",
        "x-frame-options",
        "referrer-policy",
        "cross-origin-opener-policy",
    )

    async def probe(state: Path) -> list[str]:
        notes: list[str] = []
        async with running_dashboard(state) as fx:
            login_page = await request(fx.port, "GET", "/login")
            missing = [h for h in header_names if login_page.header(h) is None]
            if missing:
                raise StepFailed(f"security headers missing: {missing}")
            csp = login_page.header("content-security-policy") or ""
            if "unsafe-inline" in csp:
                raise StepFailed("CSP allows unsafe-inline")
            notes.append("headers ok")
            if (await request(fx.port, "GET", "/api/state")).status != 401:  # noqa: PLR2004
                raise StepFailed("/api/state without a session was not 401")
            notes.append("401 without session")
            cookie, csrf = await login(fx)
            no_csrf = await post_json(fx, "/api/job/start", job, cookie, None)
            if no_csrf.status != 403:  # noqa: PLR2004
                raise StepFailed(f"job start without CSRF header -> {no_csrf.status}, not 403")
            notes.append("403 without CSRF")
            foreign = await request(
                fx.port,
                "POST",
                "/api/job/start",
                headers={
                    "Cookie": f"mdc_session={cookie}",
                    "X-MDC-CSRF": csrf,
                    "Origin": "http://evil.example",
                    "Content-Type": "application/json",
                },
                body=json.dumps(job).encode(),
            )
            if foreign.status != 403:  # noqa: PLR2004
                raise StepFailed(f"foreign Origin -> {foreign.status}, not 403")
            notes.append("403 foreign Origin")
            host = await request(fx.port, "GET", "/healthz", host="evil.example")
            if host.status != 400:  # noqa: PLR2004
                raise StepFailed(f"foreign Host -> {host.status}, not 400")
            notes.append("400 foreign Host")
            refused, ws = await WsClient.connect(fx.port, cookie=None)
            if refused.status == 101 or ws is not None:  # noqa: PLR2004
                raise StepFailed("websocket upgrade accepted without a session")
            accepted, ws = await WsClient.connect(fx.port, cookie=cookie)
            if accepted.status != 101 or ws is None:  # noqa: PLR2004
                raise StepFailed(f"websocket with session + Origin -> {accepted.status}")
            try:
                first = await ws.recv_json()
            finally:
                await ws.close()
            if first.get("kind") != "snapshot":
                raise StepFailed(f"first websocket message is {first.get('kind')!r}")
            notes.append("ws refused without session, snapshot first with session")
            if fx.backend.jobs:
                raise StepFailed("a refused request started a job")
        return notes

    with tempfile.TemporaryDirectory() as tmp:
        state = Path(tmp) / "state"
        state.mkdir(mode=0o700)
        notes = asyncio.run(probe(state))
    return "dashboard on a free port: " + "; ".join(notes)


def check_p12(gate: Gate) -> str:
    """P12: build the worker zip twice: byte-identical, nothing from the coordinator or the
    dashboard, and no join code, private key or ``devices.json`` inside (G.6 P12)."""
    import importlib.util  # noqa: PLC0415
    import zipfile  # noqa: PLC0415

    spec = importlib.util.spec_from_file_location(
        "package_worker", ROOT / "scripts" / "package_worker.py"
    )
    if spec is None or spec.loader is None:
        raise StepFailed("cannot load scripts/package_worker.py")
    pw = importlib.util.module_from_spec(spec)
    sys.modules["package_worker"] = pw
    spec.loader.exec_module(pw)
    with tempfile.TemporaryDirectory() as tmp:
        first = pw.build_zip(pw.collect_files(ROOT), Path(tmp) / "a" / pw.ZIP_NAME)
        second = pw.build_zip(pw.collect_files(ROOT), Path(tmp) / "b" / pw.ZIP_NAME)
        if first.read_bytes() != second.read_bytes():
            raise StepFailed("worker zip differs between two builds (not deterministic)")
        digest = pw.sha256_file(first)
        size = first.stat().st_size
        with zipfile.ZipFile(first) as zf:
            names = zf.namelist()
            found = []
            for name in names:
                data = zf.read(name)
                if name.startswith(("mdc/coordinator/", "mdc/dashboard/")) or name.endswith(
                    "config.py"
                ):
                    found.append(f"{name}: laptop-only file")
                if name.rsplit("/", 1)[-1] == "devices.json":
                    found.append(f"{name}: devices.json")
                if pw.JOIN_CODE_RE.search(data):
                    found.append(f"{name}: join code")
                if pw.PEM_KEY_RE.search(data):
                    found.append(f"{name}: private key")
    if found:
        raise StepFailed("worker zip: " + "; ".join(found))
    if "mdc/worker/__main__.py" not in names:
        raise StepFailed("worker zip has no mdc/worker/__main__.py")
    return (
        f"worker zip {len(names)} files, {size} bytes, identical twice, "
        f"sha256 {digest[:16]}..., no secrets"
    )


def check_p13(gate: Gate) -> str:
    """P13: ``run_matrix.py --dry-run`` on every experiment file; E1 for real with one
    repetition on a tiny image; ``plots.py`` writes its figures (G.6 P13)."""
    runner = str(ROOT / "experiments" / "run_matrix.py")
    configs = sorted((ROOT / "configs" / "experiments").glob("*.yaml"))
    kinds = {p.stem.partition("_")[0] for p in configs}
    missing = {"e1", "e2", "e3", "e4", "e5", "e7"} - kinds
    if missing:
        raise StepFailed(f"no experiment file for {sorted(missing)}")
    for path in configs:
        expect_ok(run(py(runner, str(path), "--dry-run"), timeout=60), f"dry run of {path.name}")
    with tempfile.TemporaryDirectory() as tmp:
        tiny = run(
            py(
                runner,
                str(ROOT / "configs" / "experiments" / "e1_baselines.yaml"),
                "--repetitions",
                "1",
                "--set",
                "job.image_path=data/images/test_512.png",
                "--set",
                "job.blur_iterations=2",
                "--runs-dir",
                tmp,
            ),
            timeout=600,
        )
        expect_ok(tiny, "E1 on a tiny image")
        exp_dir = Path(tmp) / "e1_baselines"
        with (exp_dir / "results.csv").open(newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        bad = [r["point_id"] for r in rows if (r["status"], r["output_correct"]) != ("ok", "True")]
        if len(rows) != 5 or bad:  # noqa: PLR2004 - the five policies
            raise StepFailed(f"E1: {len(rows)} rows, not correct: {bad}")
        plots = run(py(str(ROOT / "experiments" / "plots.py"), str(exp_dir)), timeout=120)
        expect_ok(plots, "plots.py")
        figures = sorted(p.name for p in (exp_dir / "figures").iterdir())
    if len(figures) != 4:  # noqa: PLR2004 - two figures, PNG and PDF each
        raise StepFailed(f"plots.py wrote {figures}")
    return f"{len(configs)} dry runs, E1 with 5 policies correct, {len(figures)} figure files"


def _copy_shipped_files(target: Path) -> int:
    """Copy what git would ship (tracked and new, never ignored files); return the count."""
    listing = run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], timeout=60)
    expect_ok(listing, "git ls-files")
    names = [n for n in listing.stdout.splitlines() if (ROOT / n).is_file()]
    for name in names:
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, target / name)
    return len(names)


def _wait_for_text(path: Path, text: str, proc: subprocess.Popen[bytes], timeout_s: float) -> None:
    """Block until ``path`` contains ``text``; fail if ``proc`` exits first."""
    deadline = time.monotonic() + timeout_s
    while text not in path.read_text(encoding="utf-8", errors="replace"):
        if proc.poll() is not None or time.monotonic() > deadline:
            print(path.read_text(encoding="utf-8", errors="replace")[-3000:])
            raise StepFailed(f"quick start: the coordinator never printed {text!r}")
        time.sleep(0.1)


def _run_quick_start(commands: list[list[str]], tmp: Path) -> dict[str, Any]:
    """Run the README's three commands in ``tmp/repo`` like a new user; return the report.

    Only what a script needs is added: a free port, no dashboard, exit after the job."""
    import socket  # noqa: PLC0415

    repo, home = tmp / "repo", tmp / "home"
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "MDC_JOIN_CODE")}
    env["HOME"] = str(home)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = str(sock.getsockname()[1])
    images, coordinator, cluster = (py(*command[1:]) for command in commands)
    coordinator += ["--headless", "--exit-after-job", "--port", port]
    cluster += ["--coordinator", f"127.0.0.1:{port}"]
    expect_ok(run(images, cwd=repo, env=env, timeout=120), "quick start: test images")
    log = tmp / "coordinator.txt"
    procs: list[subprocess.Popen[bytes]] = []
    try:
        with log.open("wb") as out, (tmp / "cluster.txt").open("wb") as cluster_out:
            coord = subprocess.Popen(  # our own tool with the README's arguments, no shell
                coordinator, cwd=repo, env=env, stdout=out, stderr=subprocess.STDOUT
            )
            procs.append(coord)
            _wait_for_text(log, "Workers can connect", coord, 60)
            procs.append(
                subprocess.Popen(  # our own tool with the README's arguments, no shell
                    cluster, cwd=repo, env=env, stdout=cluster_out, stderr=subprocess.STDOUT
                )
            )
            code = coord.wait(timeout=300)
    finally:
        for proc in reversed(procs):
            if proc.poll() is None:
                proc.terminate()  # the cluster script stops its workers on SIGTERM
                try:
                    proc.wait(30)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
    if code != 0:
        print(log.read_text(errors="replace")[-3000:])
        raise StepFailed(f"quick start: the coordinator exited with {code}")
    report: dict[str, Any] = json.loads((repo / "runs" / "latest" / "report.json").read_text())
    return report


def check_p14(gate: Gate) -> str:
    """P14: the README's own quick-start commands work in a temporary copy of the shipped
    files with a fresh ``HOME``; every reference and excerpt in the final documents is valid."""
    _import_repo()
    from scripts import check_docs  # noqa: PLC0415

    problems = check_docs.check_all(ROOT)
    if problems:
        raise StepFailed("documents: " + "; ".join(problems[:5]))
    commands = check_docs.quick_start((ROOT / "README.md").read_text(encoding="utf-8"))
    if len(commands) != 3:  # noqa: PLR2004 - images, coordinator, cluster
        raise StepFailed(f"the quick start has {len(commands)} commands, expected 3")
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp = Path(tmp_dir)
        copied = _copy_shipped_files(tmp / "repo")
        report = _run_quick_start(commands, tmp)
    if report.get("output_correct") is not True or report.get("n_workers_remote") != 5:  # noqa: PLR2004
        raise StepFailed(
            f"quick start: output_correct={report.get('output_correct')}, "
            f"remote workers={report.get('n_workers_remote')}"
        )
    return (
        f"README quick start in a clean copy ({copied} files): 5 workers, output correct in "
        f"{report['makespan_s']:.1f} s; document references and excerpts valid"
    )


PHASE_CHECKS: dict[int, Callable[[Gate], str]] = {
    0: check_p0,
    1: check_p1,
    2: check_p2,
    3: check_p3,
    4: check_p4,
    5: check_p5,
    6: check_p6,
    7: check_p7,
    8: check_p8,
    9: check_p9,
    10: check_p10,
    11: check_p11,
    12: check_p12,
    13: check_p13,
    14: check_p14,
}


def step_phase_checks(gate: Gate) -> str:
    """Run PHASE_CHECKS for every phase <= N (earlier ones as regression)."""
    missing = [p for p in range(gate.phase + 1) if p not in PHASE_CHECKS]
    if missing:
        raise StepFailed(f"PHASE_CHECKS missing for phase(s) {missing}")
    notes = [f"P{p}: {PHASE_CHECKS[p](gate)}" for p in range(gate.phase + 1)]
    return " | ".join(notes)


STEPS: list[tuple[str, Callable[[Gate], str]]] = [
    ("1 environment", step_environment),
    ("2 compile", step_compile),
    ("3 format", step_format),
    ("4 lint", step_lint),
    ("5 types", step_types),
    ("6 sast", step_sast),
    ("7 forbidden", step_forbidden),
    ("8 isolation", step_isolation),
    ("9 requirements", step_requirements),
    ("10 dep-audit", step_audit),
    ("11 unit+prop+integ", step_unit),
    ("12 security", step_security),
    ("13 e2e", step_e2e),
    ("14 perf/soak", step_perf_soak),
    ("15 critical-cov", step_critical_coverage),
    ("16 skip-guard", step_skip_guard),
    ("17 phase-checks", step_phase_checks),
]


# ----------------------------------------------------------------------- report


def _progress_block(gate: Gate, verdict: str, stamp: str) -> str:
    """Markdown summary of this gate run for PROGRESS.md."""
    lines = [
        f"<!-- gate:phase-{gate.phase} -->",
        f"#### Gate run — Phase {gate.phase}",
        "",
        f"**{verdict}** — {stamp} — branch `{gate.branch}` — Python {sys.version.split()[0]}",
        "",
        "| Step | Status | Time | Notes |",
        "|---|---|---|---|",
    ]
    lines += [
        f"| {r.name} | {r.status} | {r.duration_s:.1f}s | {r.notes.replace('|', '/')} |"
        for r in gate.results
    ]
    lines.append("")
    if gate.coverage_total is not None:
        lines.append(f"- Coverage: {gate.coverage_total:.1f}%")
    if gate.test_functions:
        lines.append(
            f"- Test functions: {gate.test_functions} (+{gate.new_test_functions} this phase); "
            f"test cases run: {len(gate.test_ids)}"
        )
    if gate.offline:
        lines.append("- NOTE: run with --offline; pip-audit must be run later.")
    lines.append(f"<!-- /gate:phase-{gate.phase} -->")
    return "\n".join(lines)


def record_progress(gate: Gate, verdict: str, stamp: str) -> None:
    """Insert or replace this phase's gate block in PROGRESS.md (no duplicates)."""
    progress = ROOT / "PROGRESS.md"
    if not progress.exists():
        return
    text = progress.read_text(encoding="utf-8")
    block = _progress_block(gate, verdict, stamp)
    pattern = re.compile(
        rf"<!-- gate:phase-{gate.phase} -->.*?<!-- /gate:phase-{gate.phase} -->", re.DOTALL
    )
    if pattern.search(text):
        text = pattern.sub(lambda _m: block, text)
    else:
        text = text.rstrip("\n") + "\n\n" + block + "\n"
    progress.write_text(text, encoding="utf-8")


def report(gate: Gate, failed_step: str | None) -> None:
    """Print the summary table, write the JSON report, record PROGRESS.md."""
    width = max(len(r.name) for r in gate.results) if gate.results else 10
    print("\n" + "=" * 100)
    print(f"{'step':<{width}}  {'status':<6}  {'time':>7}  notes")
    print("-" * 100)
    for r in gate.results:
        print(f"{r.name:<{width}}  {r.status:<6}  {r.duration_s:6.1f}s  {r.notes}")
    if gate.exemptions:
        print("\nReviewed exemptions (forbidden-ok / nosec):")
        for e in gate.exemptions:
            print(f"  - {e}")
    print("=" * 100)
    verdict = (
        f"PHASE {gate.phase} GATE: PASS"
        if failed_step is None
        else f"PHASE {gate.phase} GATE: FAIL (step {failed_step})"
    )
    stamp = datetime.now(UTC).isoformat(timespec="seconds")
    GATES_DIR.mkdir(parents=True, exist_ok=True)
    (GATES_DIR / f"phase-{gate.phase}.json").write_text(
        json.dumps(
            {
                "phase": gate.phase,
                "time": stamp,
                "branch": gate.branch,
                "python": sys.version.split()[0],
                "verdict": verdict,
                "offline": gate.offline,
                "coverage": gate.coverage_total,
                "test_functions": gate.test_functions,
                "new_test_functions": gate.new_test_functions,
                "steps": [r.__dict__ for r in gate.results],
                "exemptions": gate.exemptions,
            },
            indent=2,
        )
    )
    if failed_step is None and not in_ci():
        write_baseline(gate)
    if not in_ci():
        record_progress(gate, verdict, stamp)
    print(verdict)


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and run the gate."""
    parser = argparse.ArgumentParser(description="TESAR-Live phase gate (spec G.2)")
    parser.add_argument("--phase", type=int, required=True)
    parser.add_argument("--repeat-e2e", type=int, default=1)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--keep-going", action="store_true")
    parser.add_argument("--soak", action="store_true", help="also run the soak test")
    args = parser.parse_args(argv)
    if not 0 <= args.phase <= LAST_PHASE:
        parser.error("--phase must be in 0..14")

    os.chdir(ROOT)
    gate = Gate(args.phase, max(1, args.repeat_e2e), args.offline, args.keep_going, args.soak)
    failed: str | None = None
    for name, func in STEPS:
        print(f"\n--- step {name} ---", flush=True)
        t0 = time.monotonic()
        try:
            notes = func(gate)
            status = "PASS"
        except StepSkipped as exc:
            status, notes = "SKIP", str(exc)
        except StepFailed as exc:
            status, notes = "FAIL", str(exc)
        except subprocess.TimeoutExpired as exc:
            status, notes = "FAIL", f"timed out after {exc.timeout}s"
        except Exception as exc:  # any crash = failed step
            status, notes = "FAIL", f"{type(exc).__name__}: {exc}"
        gate.results.append(StepResult(name, status, time.monotonic() - t0, notes))
        if status == "FAIL":
            failed = failed or name.split()[0]
            if not gate.keep_going:
                break
    report(gate, failed)
    return 0 if failed is None else 1


if __name__ == "__main__":
    sys.exit(main())
