"""End-to-end: coordinator + real worker processes run a real image job (spec Phase 4).

512 x 512 test image, r = 1, iters = 2, base tile 128 (16 tiles + 4 row tasks).
Besides the result, these tests check what the examiner sees: both consoles
show the Phase 4 NET lines with valid, non-decreasing timestamps (R6), and a
worker can reach the coordinator on the machine's LAN address (R2).
"""

from __future__ import annotations

import io
import json
import subprocess
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from mdc.common.config import load_config
from mdc.common.netlog import NetLog
from mdc.coordinator.coordinator import Coordinator
from mdc.coordinator.security_log import read_security_log
from tests.conftest import WorkerProcess
from tests.helpers.netlog_capture import find, parse_output, require_events, require_non_decreasing
from tests.helpers.procs import REPO, kill_group, start_module

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(180)]

StartCoordinator = Callable[..., Awaitable[Coordinator]]
StartWorker = Callable[..., WorkerProcess]

JOB = [
    f"job.image_path={REPO / 'data/images/test_512.png'}",
    "job.blur_radius=1",
    "job.blur_iterations=2",
    "job.base_tile=128",
]
N_TASKS = 20  # 16 tiles + 4 rows
COORD_EVENTS = ("LISTEN", "ACCEPT", "HELLO", "WELCOME", "STATE", "TASK_ASSIGN", "TASK_RESULT")
WORKER_EVENTS = ("CONNECT", "TLS", "HELLO", "WELCOME", "TASK_ASSIGN", "TASK_RESULT")


async def run_with_workers(
    coordinator: StartCoordinator,
    enrolled: Callable[..., Path],
    worker_proc: StartWorker,
    policy: str,
    console: io.StringIO,
) -> tuple[dict, list[tuple[str, WorkerProcess]]]:
    netlog = NetLog("coord", stream=console, color="never")
    coord = await coordinator(f"scheduler.policy={policy}", *JOB, local_worker=True, netlog=netlog)
    workers = []
    for i in range(3):
        name = f"e2e-{policy.replace('_', '-')}-{i}"
        workers.append(
            (name, worker_proc(enrolled(name), "--coordinator", f"127.0.0.1:{coord.port}"))
        )
    assert await coord.wait_for_workers(3, 60) == 3, [w.log_text() for _, w in workers]
    assert coord.local_active()
    report = await coord.run_job(timeout_s=120)
    for _, w in workers:
        assert w.proc.poll() is None, w.log_text()  # no worker crashed
    return report, workers


async def test_e2e_round_robin(
    coordinator: StartCoordinator, enrolled: Callable[..., Path], worker_proc: StartWorker
) -> None:
    console = io.StringIO()
    report, workers = await run_with_workers(
        coordinator, enrolled, worker_proc, "round_robin", console
    )
    assert report["output_correct"] is True and report["differing_pixels"] == 0
    remote = {n: w for n, w in report["per_worker"].items() if not w["trusted"]}
    assert len(remote) == 3
    assert all(w["tasks_ok"] >= 1 for w in remote.values()), remote
    assert report["attempts_ok"] == report["attempts_total"] == N_TASKS

    # R6, coordinator console: every step, and task traffic with every remote worker.
    coord_lines = require_events(console.getvalue(), COORD_EVENTS)
    require_non_decreasing(coord_lines)
    # HELLO comes before authentication, so its peer is still ip:port (an
    # unverified name is never shown); from WELCOME on the peer is name@ip.
    assert len(find(coord_lines, "HELLO")) >= len(workers) + 1  # + the local worker
    for name, _ in workers:
        assert find_peer(coord_lines, "WELCOME", name), name
        assert find_peer(coord_lines, "TASK_ASSIGN", name), name
        assert find_peer(coord_lines, "TASK_RESULT", name), name
    assert all(line.role == "coord" for line in coord_lines)

    # R6, worker consoles.
    for name, worker in workers:
        lines = require_events(worker.log_text(), WORKER_EVENTS)
        require_non_decreasing(lines)
        assert all(line.role == f"worker:{name}" for line in lines)
        assert find(lines, "TLS", pin="ok")
        assert find(lines, "WELCOME", verified="ok")


def find_peer(lines: list, event: str, name: str) -> list:
    """Lines of ``event`` whose peer column names worker ``name``."""
    return [line for line in lines if line.event == event and line.peer.startswith(f"{name}@")]


async def test_e2e_local(
    coordinator: StartCoordinator, enrolled: Callable[..., Path], worker_proc: StartWorker
) -> None:
    console = io.StringIO()
    report, _ = await run_with_workers(coordinator, enrolled, worker_proc, "local", console)
    assert report["output_correct"] is True
    remote = [w for w in report["per_worker"].values() if not w["trusted"]]
    assert all(w["tasks_ok"] == 0 for w in remote)
    assert report["per_worker"]["local"]["tasks_ok"] == N_TASKS
    lines = parse_output(console.getvalue())
    assigned_to = {line.peer.split("@")[0] for line in lines if line.event == "TASK_ASSIGN"}
    assert assigned_to == {"local"}


async def test_r2_worker_connects_over_the_lan_address(
    coordinator: StartCoordinator,
    enrolled: Callable[..., Path],
    worker_proc: StartWorker,
    lan_ip: str | None,
) -> None:
    """R2: the coordinator binds ``--bind <lan_ip>`` and a worker connects to that address."""
    if lan_ip is None:
        pytest.skip("no non-loopback IPv4 interface")
    console = io.StringIO()
    coord = await coordinator(
        f"network.coordinator_bind={lan_ip}",
        *JOB,
        netlog=NetLog("coord", stream=console, color="never"),
    )
    join = enrolled("lan-worker", host=lan_ip, port=coord.port)
    worker = worker_proc(join, "--coordinator", f"{lan_ip}:{coord.port}")
    assert await coord.wait_for_workers(1, 60) == 1, worker.log_text()
    record = next(r for r in coord.registry if r.name == "lan-worker")
    assert record.peer_ip == lan_ip  # it really came in over the LAN interface
    report = await coord.run_job(timeout_s=120)
    assert report["output_correct"] is True
    listen = find(parse_output(console.getvalue()), "LISTEN")
    assert listen and listen[0].peer == f"{lan_ip}:{coord.port}"


def _coordinator_cmd(tmp_state_dir: Path, *extra: str) -> list[str]:
    return [
        "--headless",
        "--no-color",
        "--set",
        f"security.state_dir={tmp_state_dir}",
        "--set",
        "network.beacon_modes=[]",
        *extra,
    ]


def test_e2e_coordinator_cli(
    enrolled: Callable[..., Path],
    worker_proc: StartWorker,
    tmp_path: Path,
    tmp_state_dir: Path,
    free_port: int,
) -> None:
    """``python -m mdc.coordinator --headless --run-job --exit-after-job --wait-workers 2``."""
    joins = [enrolled(f"cli-{i}", port=free_port) for i in range(2)]
    out = tmp_path / "run"
    coord = start_module(
        "mdc.coordinator",
        *_coordinator_cmd(
            tmp_state_dir,
            "--run-job",
            "--exit-after-job",
            "--wait-workers",
            "2",
            "--wait-timeout-s",
            "60",
            "--output-dir",
            str(out),
            "--bind",
            "127.0.0.1",
            "--port",
            str(free_port),
            "--set",
            "scheduler.policy=round_robin",
            *[a for j in JOB for a in ("--set", j)],
        ),
        cwd=tmp_path,
    )
    try:
        for join in joins:
            worker_proc(join, "--coordinator", f"127.0.0.1:{free_port}")
        output, _ = coord.communicate(timeout=150)
    finally:
        kill_group(coord)
    assert coord.returncode == 0, output
    for text in (
        "Workers can connect with",
        f"Listening on:            127.0.0.1:{free_port}",
        "LAN addresses:",
        "python -m mdc.worker --join-file <name>.join --coordinator",
        "Certificate fingerprint: sha256:",
        "Policy:                  round_robin (alpha=0.5)",
        "output correct",
    ):
        assert text in output, (text, output)
    lines = require_events(output, (*COORD_EVENTS, "STOP"))
    require_non_decreasing(lines)
    report = json.loads((out / "report.json").read_text())
    assert report["output_correct"] is True and report["n_workers_remote"] == 2
    for name in ("coordinator.log", "coordinator-net.log", "events.jsonl", "snapshot.json"):
        assert (out / name).exists(), name
    assert "ACCEPT" in (out / "coordinator-net.log").read_text()
    assert "\x1b[" not in output  # --no-color


def _run_cli(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    proc = start_module("mdc.coordinator", *args, cwd=tmp_path)
    try:
        output, _ = proc.communicate(timeout=60)
    finally:
        kill_group(proc)
    return subprocess.CompletedProcess(proc.args, proc.returncode, output, "")


def test_coordinator_cli_refuses_the_default_policy_until_it_exists(
    tmp_path: Path, tmp_state_dir: Path
) -> None:
    """The default config (policy ``tesar``) loads and runs a job to completion.

    Until Phase 9 the coordinator refused it (exit 2, "'tesar' is not available
    yet"); the case is kept and now asserts the built policy (spec G.2 step 16,
    DECISIONS.md Phase 9): the local worker alone runs a small job, exit 0.
    """
    out = tmp_path / "o"
    proc = _run_cli(
        tmp_path,
        *_coordinator_cmd(
            tmp_state_dir,
            "--run-job",
            "--exit-after-job",
            "--wait-workers",
            "0",
            "--output-dir",
            str(out),
            "--bind",
            "127.0.0.1",
            "--port",
            "0",
            *[a for j in JOB for a in ("--set", j)],
        ),
    )
    assert proc.returncode == 0, proc.stdout
    assert "not available yet" not in proc.stdout
    assert "Policy:                  tesar (alpha=0.5)" in proc.stdout
    assert "output correct" in proc.stdout
    report = json.loads((out / "report.json").read_text())
    assert report["policy"] == "tesar" and report["output_correct"] is True


def test_coordinator_cli_insecure_combination(tmp_path: Path) -> None:
    proc = _run_cli(tmp_path, "--set", "security.tls=false")
    assert proc.returncode == 2 and "--insecure-dev" in proc.stdout


def test_coordinator_cli_config_error(tmp_path: Path) -> None:
    proc = _run_cli(tmp_path, "--set", "scheduler.alpha=7")
    assert proc.returncode == 2 and "alpha" in proc.stdout


async def test_e2e_insecure_dev_mode_on_loopback(tmp_path: Path, tmp_state_dir: Path) -> None:
    """``security.tls: false`` works only with --insecure-dev on loopback, and is logged."""
    cfg = load_config(
        overrides=[
            f"security.state_dir={tmp_state_dir}",
            "security.tls=false",
            "network.coordinator_bind=127.0.0.1",
            "network.tcp_port=0",
            "network.beacon_modes=[]",
            "scheduler.policy=local",
            *JOB,
        ],
        insecure_dev=True,
    )
    console = io.StringIO()
    async with Coordinator(
        cfg,
        insecure_dev=True,
        output_dir=tmp_path / "out",
        cache_dir=tmp_path / "cache",
        netlog=NetLog("coord", stream=console, color="never"),
    ) as coord:
        await coord.wait_for_workers(0, 60)
        assert coord.local_active()
        report = await coord.run_job(timeout_s=120)
    assert report["output_correct"] is True
    log = read_security_log(tmp_state_dir / "logs" / "security.jsonl")
    assert any(r["type"] == "insecure_mode_enabled" for r in log)
    assert find(parse_output(console.getvalue()), "LISTEN", tls="off")
