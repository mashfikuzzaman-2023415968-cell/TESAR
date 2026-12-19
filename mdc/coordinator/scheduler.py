"""Event-driven scheduling loop (spec Phase 4 item 4).

The loop sleeps until something could change the plan (a job starts, a task
becomes READY, an attempt finishes or fails, a worker becomes ACTIVE or
leaves) or at most 0.5 s (a safety net, so a missed trigger can only delay
scheduling, never stall it). Each round:

1. collect *eligible* workers: ACTIVE (not SUSPECT, not QUARANTINED) with
   ``len(inflight) < slots + prefetch``; prefetch keeps one extra task queued
   on the worker to hide network latency between tasks;
2. build a read-only :class:`SchedulingContext` and ask the policy;
3. re-check every returned assignment (capacity, tasks still runnable, no
   task assigned twice in one round, never two copies on one worker) and pass
   it to the dispatcher.

Policies decide; the scheduler enforces. A buggy policy can therefore never
overload a worker or send the same tile twice as primary.

The loop is stopped with a flag plus a wake-up plus cancellation, never
cancellation alone, and waits with :func:`wait_event` (``asyncio.wait_for``
can swallow a cancellation on Python 3.11, CPython gh-86296).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from mdc.common.config import Config
from mdc.common.timeutil import monotonic, wait_event
from mdc.coordinator.job import RUNNABLE, Job
from mdc.coordinator.policies.base import Policy, SchedulingContext, WorkerView
from mdc.coordinator.registry import Registry, WorkerRecord

log = logging.getLogger(__name__)

SAFETY_TICK_S = 0.5


class Scheduler:
    """Runs the policy whenever something changes."""

    def __init__(
        self,
        config: Config,
        registry: Registry,
        dispatcher: Any,  # the Dispatcher (only .send is used; tests pass fakes)
        policy: Policy,
    ) -> None:
        self.cfg = config
        self.registry = registry
        self.dispatcher = dispatcher
        self.policy = policy
        self.job: Job | None = None
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._stopping = False
        self.rounds = 0

    def trigger(self) -> None:
        """Ask for a scheduling round soon (cheap; safe to call often)."""
        self._wake.set()

    def start_job(self, job: Job) -> None:
        """Schedule ``job`` from now on."""
        self.job = job
        self.trigger()

    def stop_job(self) -> None:
        """Stop scheduling (the job finished or was aborted)."""
        self.job = None

    def capacity(self, record: WorkerRecord) -> int:
        """How many more attempts ``record`` may take right now."""
        return record.slots + self.cfg.workers.prefetch - len(record.inflight)

    @staticmethod
    def inflight_remaining_s(record: WorkerRecord, now: float) -> float:
        """Sum over in-flight attempts of ``max(0, predicted_s - elapsed)``."""
        return sum(
            max(0.0, a.predicted_s - (now - (a.sent_t or now))) for a in record.inflight.values()
        )

    def eligible(self) -> list[WorkerRecord]:
        """ACTIVE workers with free capacity."""
        return [r for r in self.registry.active() if self.capacity(r) > 0]

    def _view(self, record: WorkerRecord, now: float) -> WorkerView:
        return WorkerView(
            worker_id=record.worker_id,
            name=record.name,
            trusted=record.trusted,
            device_class=record.device_class,
            slots=record.slots,
            free=self.capacity(record),
            ms_per_unit={k: e.value for k, e in record.speed.items() if e.value is not None},
            bench_ms_per_unit=record.bench_ms_per_unit,
            battery=dict(record.battery),
            bw_bytes_per_s=self.cfg.netest.default_bw_bytes_per_s,
            inflight_remaining_s=self.inflight_remaining_s(record, now),
        )

    def schedule_once(self) -> int:
        """One scheduling round; returns the number of attempts sent."""
        job = self.job
        if job is None:
            return 0
        workers = self.eligible()
        ready = job.ready_tasks()
        if not workers or not ready:
            return 0
        now = monotonic()
        ctx = SchedulingContext(
            ready=ready,
            workers=[self._view(r, now) for r in workers],
            job=job,
            config=self.cfg,
            now=now,
        )
        taken: set[str] = set()
        sent = 0
        for assignment in self.policy.assign(ctx):
            record = self.registry.get(assignment.worker_id)
            if record is None or record not in workers or self.capacity(record) <= 0:
                continue
            ids = assignment.task_ids
            if not ids or any(t not in job.tasks for t in ids):
                continue
            if assignment.purpose == "primary" and (
                any(t in taken for t in ids)
                or any(job.tasks[t].status not in RUNNABLE for t in ids)
            ):
                continue
            if any(a.worker_id == record.worker_id for t in ids for a in job.inflight_attempts(t)):
                continue  # a second copy must run on a different device
            if self.dispatcher.send(assignment) is not None:
                taken.update(ids)
                sent += 1
        self.rounds += 1
        return sent

    async def run(self) -> None:
        """The loop (run as a background task)."""
        while not self._stopping:
            await wait_event(self._wake, SAFETY_TICK_S)
            self._wake.clear()
            if self._stopping:
                break
            try:
                self.schedule_once()
            except Exception:
                # A scheduling bug must be visible but must not kill the coordinator.
                log.exception("scheduling round failed")

    def start(self) -> None:
        """Start the background loop."""
        if self._task is None:
            self._stopping = False
            self._task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        """Stop the background loop (flag + wake-up + cancel: never relies on one alone)."""
        if self._task is not None:
            self._stopping = True
            self._wake.set()
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
