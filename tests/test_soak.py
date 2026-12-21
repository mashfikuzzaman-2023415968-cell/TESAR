"""Soak test: many chaos jobs in a row on one coordinator (spec G.1, Phase 14).

One coordinator with real TLS and its trusted local worker runs
``MDC_SOAK_ROUNDS`` (default 40) jobs while its remote workers misbehave: one
drops results, one keeps losing its connection, one crashes (and is restarted
here, like a phone whose app is reopened) and one returns wrong results. The
policy alternates between ``tesar`` and ``round_robin``: ``tesar`` learns to
avoid bad devices, ``round_robin`` keeps giving them work, so faults go on
happening until the last round.

Every job must finish in time with correct output and leave nothing behind.
``verification.base_prob=1.0`` because the test demands *every* output correct;
the default samples only some results and can miss a wrong one (experiment E5,
DECISIONS.md).
"""

from __future__ import annotations

import asyncio
import gc
import os
import re
import time
from collections import Counter
from pathlib import Path

import pytest

from mdc.common.events import read_events
from mdc.coordinator.coordinator import Coordinator
from mdc.coordinator.policies import make_policy
from mdc.coordinator.registry import WorkerState

pytestmark = [pytest.mark.soak, pytest.mark.timeout(0)]

REPO = Path(__file__).resolve().parents[1]
ROUNDS = int(os.environ.get("MDC_SOAK_ROUNDS", "40"))
WARMUP_ROUNDS = 3  # caches, thread pools and numpy buffers reach their normal size
JOB_LIMIT_S = 90.0
MAX_GROWTH_MB = 150.0
CONFIG = (
    f"job.image_path={REPO / 'data/images/test_512.png'}",
    "job.blur_radius=1",
    "job.blur_iterations=2",
    "job.base_tile=64",
    "liveness.ping_interval_s=0.25",
    "liveness.suspect_after_s=1.0",
    "liveness.dead_after_s=2.0",
    "liveness.task_timeout_min_s=1.0",
    "liveness.task_timeout_slack_s=0.5",
    "verification.base_prob=1.0",
)
LAB = ("--lab-mode", "--net-delay-ms", "400")  # jobs long enough for faults to land in them
WORKERS: dict[str, tuple[str, ...]] = {
    "honest": LAB,
    "dropper": (*LAB, "--drop-prob", "0.2", "--seed", "2"),
    "flaky": (*LAB, "--flaky-mean-s", "4", "--seed", "3"),
    "crasher": (*LAB, "--crash-after-s", "4", "--seed", "4"),
    "liar": (*LAB, "--malicious-prob", "0.5", "--seed", "5"),
}


def rss_mb() -> float:
    """Resident memory of this process (the coordinator runs inside it)."""
    status = Path("/proc/self/status").read_text()
    match = re.search(r"VmRSS:\s+(\d+) kB", status)
    assert match is not None
    return int(match.group(1)) / 1024


def open_files() -> int:
    """Open file descriptors of this process, sockets included."""
    return len(os.listdir("/proc/self/fd"))


def is_running(pid: int) -> bool:
    """True while ``pid`` exists."""
    return Path(f"/proc/{pid}").exists()


def assert_job_left_nothing(coord: Coordinator) -> None:
    """No attempt, check or half-finished job survives the end of a job."""
    assert coord.job is None and coord.job_status == "finished"
    assert {r.name: len(r.inflight) for r in coord.registry if r.inflight} == {}
    assert coord.verifier.outstanding() == 0


@pytest.mark.skipif(not Path("/proc/self/fd").exists(), reason="needs Linux /proc")
async def test_soak_chaos_jobs(coordinator, enrolled, worker_proc) -> None:  # type: ignore[no-untyped-def]
    files_before, tasks_before = open_files(), len(asyncio.all_tasks())
    coord: Coordinator = await coordinator(*CONFIG, local_worker=True)
    joins = {name: enrolled(name) for name in WORKERS}

    def start(name: str):  # type: ignore[no-untyped-def]
        return worker_proc(joins[name], "--coordinator", f"127.0.0.1:{coord.port}", *WORKERS[name])

    procs = {name: start(name) for name in WORKERS}
    assert await coord.wait_for_workers(len(WORKERS), 60) == len(WORKERS)
    local_pid = coord.local_worker.pid if coord.local_worker else None
    assert local_pid is not None

    totals: Counter[str] = Counter()
    memory: list[float] = []
    began = time.monotonic()
    for number in range(ROUNDS):
        if procs["crasher"].proc.poll() is not None:
            procs["crasher"] = start("crasher")
            totals["restarts"] += 1
        coord.cfg.scheduler.policy = ("tesar", "round_robin")[number % 2]
        coord.scheduler.policy = make_policy(coord.cfg)
        report = await coord.run_job(timeout_s=JOB_LIMIT_S)  # raises JobFailed on a hang
        assert report["output_correct"] is True, (number, report)
        assert report["wrong_results_reached_final"] == 0
        assert_job_left_nothing(coord)
        for key in ("attempts_timeout", "attempts_lost", "verification_mismatches"):
            totals[key] += report[key]
        gc.collect()
        memory.append(rss_mb())

    kinds = Counter(e["type"] for e in read_events(coord.output_dir / "events.jsonl"))
    assert kinds["job_finished"] == ROUNDS
    print(
        f"\nsoak: {ROUNDS} jobs in {time.monotonic() - began:.0f} s, {dict(totals)}, "
        f"{kinds['task_done']} tasks done, memory {memory[0]:.0f} -> {memory[-1]:.0f} MB"
    )
    liar = next(r for r in coord.registry if r.name == "liar")
    assert liar.state is WorkerState.QUARANTINED
    if ROUNDS > WARMUP_ROUNDS:
        assert memory[-1] - memory[WARMUP_ROUNDS - 1] < MAX_GROWTH_MB, memory
        # The chaos was real: without these the test would prove nothing.
        for kind in ("restarts", "attempts_timeout", "attempts_lost", "verification_mismatches"):
            assert totals[kind] > 0, (kind, totals)

    for proc in procs.values():
        proc.stop()
    await coord.stop()
    await asyncio.sleep(0.2)  # let the closed transports run their last callbacks
    gc.collect()
    assert not is_running(local_pid)
    assert len(asyncio.all_tasks()) <= tasks_before
    assert open_files() <= files_before
