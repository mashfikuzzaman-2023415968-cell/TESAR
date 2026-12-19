"""Lab requirement R3: many simultaneous clients, and one stalled client never
blocks the others (spec Phase 4 "R3 test", G.3 row 4).

(a) six worker processes connect at the same moment and all complete tasks of
    one job;
(b) a raw client authenticates, sends half a frame and stalls; meanwhile every
    other worker's PONG gap stays below 2 x ``ping_interval_s`` and results
    keep arriving;
(c) a loop-lag probe (``asyncio.sleep(0.01)`` in a loop, measuring the
    overshoot) never exceeds 100 ms during the job;
(d) the stalled client is closed after ``idle_read_timeout_s``.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import struct
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from mdc.common import protocol as P
from mdc.common.credentials import read_join_file
from mdc.coordinator.coordinator import Coordinator
from tests.conftest import WorkerProcess
from tests.helpers.procs import REPO
from tests.helpers.raw_worker import connect_raw

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(180)]

StartCoordinator = Callable[..., Awaitable[Coordinator]]
StartWorker = Callable[..., WorkerProcess]

PING_S = 0.25
IDLE_S = 4.0
MAX_LOOP_LAG_S = 0.1
JOB = [
    f"job.image_path={REPO / 'data/images/test_512.png'}",
    "job.blur_radius=2",
    "job.blur_iterations=8",
    "job.base_tile=64",  # 64 tiles + 8 rows
]


async def test_six_workers_connect_at_once_and_all_work(
    coordinator: StartCoordinator, enrolled: Callable[..., Path], worker_proc: StartWorker
) -> None:
    """R3 (a)."""
    coord = await coordinator(*JOB)
    joins = [enrolled(f"burst-{i}") for i in range(6)]
    workers = [worker_proc(j, "--coordinator", f"127.0.0.1:{coord.port}") for j in joins]
    assert await coord.wait_for_workers(6, 60) == 6, [w.log_text() for w in workers]
    report = await coord.run_job(timeout_s=120)
    assert report["output_correct"] is True
    done = {name: w["tasks_ok"] for name, w in report["per_worker"].items()}
    assert len(done) == 6 and all(n >= 1 for n in done.values()), done


class Monitor:
    """Samples PONG times, completed attempts and event-loop lag in the background."""

    def __init__(self, coord: Coordinator) -> None:
        self.coord = coord
        self.pongs: dict[str, list[float]] = {}
        self.completed: list[tuple[float, int]] = []
        self.max_lag = 0.0

    async def watch_pongs(self) -> None:
        last: dict[str, float] = {}
        while True:
            for record in self.coord.registry.connected():
                if record.last_pong_t != last.get(record.worker_id):
                    last[record.worker_id] = record.last_pong_t
                    self.pongs.setdefault(record.name, []).append(record.last_pong_t)
            self.completed.append((time.monotonic(), sum(r.completed for r in self.coord.registry)))
            await asyncio.sleep(0.01)

    async def probe_lag(self) -> None:
        while True:
            start = time.monotonic()
            await asyncio.sleep(0.01)
            self.max_lag = max(self.max_lag, time.monotonic() - start - 0.01)

    def max_pong_gap(self, name: str, start: float, end: float) -> float:
        times = [t for t in self.pongs.get(name, []) if start <= t <= end]
        return max((b - a for a, b in itertools.pairwise(times)), default=0.0)

    def completed_between(self, start: float, end: float) -> int:
        inside = [n for t, n in self.completed if start <= t <= end]
        return inside[-1] - inside[0] if inside else 0


async def test_stalled_client_does_not_block_others(
    coordinator: StartCoordinator, enrolled: Callable[..., Path], worker_proc: StartWorker
) -> None:
    """R3 (b), (c) and (d)."""
    coord = await coordinator(
        *JOB, f"liveness.ping_interval_s={PING_S}", f"network.idle_read_timeout_s={IDLE_S}"
    )
    names = ["steady-0", "steady-1", "steady-2"]
    workers = [worker_proc(enrolled(n), "--coordinator", f"127.0.0.1:{coord.port}") for n in names]
    assert await coord.wait_for_workers(3, 60) == 3, [w.log_text() for w in workers]

    monitor = Monitor(coord)
    background = [
        asyncio.create_task(monitor.watch_pongs()),
        asyncio.create_task(monitor.probe_lag()),
    ]
    try:
        staller = await connect_raw(read_join_file(enrolled("staller")), coord.port)
        assert staller.welcomed
        # A frame header announcing 40 header bytes, then only 8 of them: the server
        # now waits for the rest of this frame on this one connection.
        staller.writer.write(struct.pack("!4sII", P.MAGIC, 40, 0) + b'{"type":')
        await staller.writer.drain()
        stall_start = time.monotonic()

        job = asyncio.create_task(coord.run_job(timeout_s=120))
        closed = await staller.closed(IDLE_S * 3)
        stall_end = time.monotonic()
        report = await job
    finally:
        for task in background:
            task.cancel()
        for task in background:
            with contextlib.suppress(asyncio.CancelledError):
                await task

    # (d) closed by the idle timeout, not earlier and not much later.
    assert closed
    assert IDLE_S * 0.9 <= stall_end - stall_start <= IDLE_S * 2.5
    # (b) everyone else kept answering pings and delivering results while it stalled.
    for name in names:
        gap = monitor.max_pong_gap(name, stall_start, stall_end)
        assert 0 < gap < 2 * PING_S, (name, gap)
    assert monitor.completed_between(stall_start, stall_end) >= 3
    assert report["output_correct"] is True
    # (c) the event loop never blocked.
    assert monitor.max_lag < MAX_LOOP_LAG_S, monitor.max_lag


def test_production_code_never_uses_wait_for() -> None:
    """Spec Sections 12/15: ``asyncio.wait_for`` can swallow a cancellation on
    Python 3.11 (CPython gh-86296); production code uses ``asyncio.timeout`` or
    ``wait_event``."""
    offenders = [
        f"{path.relative_to(REPO)}:{n}"
        for path in sorted((REPO / "mdc").rglob("*.py"))
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if "wait_for(" in line and not line.lstrip().startswith(("#", "Use this"))
    ]
    assert offenders == []
