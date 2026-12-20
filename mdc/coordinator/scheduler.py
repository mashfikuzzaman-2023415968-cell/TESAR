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

Never let a job hang (spec Phase 5 item 3):

* **error cooldown**: a worker backing off after error results
  (``WorkerRecord.cooldown_until``) is not eligible;
* **trusted fallback**: a task that already had
  ``liveness.max_attempts_per_task`` primary/replica attempts is reserved for
  the trusted local worker: never chunked with other tiles, never offered to
  the policy (``ctx.blocked``); ``task_fallback_local`` and a ``FALLBACK`` line
  once per task. Without a local worker a warning is logged once and the task
  stays with the policy;
* **local takeover**: when no remote worker is ACTIVE (all dead, left or
  quarantined), or every ACTIVE remote worker is below the battery floor or
  out of energy budget (Phase 8), the local worker runs the ready tasks
  itself, even with ``scheduler.allow_local: false``.

Energy (spec Phase 8), enforced here for **every** policy, because protecting
volunteers' batteries is a safety rule, not a preference:

* the battery floor (``workers.min_battery_pct``, unless charging) stays in
  :meth:`Scheduler.eligible` through ``battery_eligible``; while a job runs the
  first refusal is announced (``worker_ineligible_battery`` + an ``ENERGY``
  line), again only after the worker recovered and dropped again;
* each round fixes the job budget of workers seen for the first time
  (``EnergyModel.consider``) and drops remote workers that cannot afford the
  next ready task (one tile; ``energy_budget_exhausted`` + ``ENERGY`` once per
  job);
* every assignment a policy returns is re-checked against the live ledger
  (commitments of the sends just made included) before it is sent.

Replicas (Phase 9) pass the same checks (capacity, another device than every
in-flight copy, live energy ledger; the battery floor already removed
low-battery workers from the context) and one more: a replica is sent only if
its primary was sent, so a dropped primary never leaves an orphan replica.

The trusted local worker is exempt from all three.

Verification (Phase 10): pending checks are dispatched first in every round,
before the policy runs and even when nothing is READY (a job waits for its
last checks), through :meth:`Verifier.dispatch`; a remote verifier passes the
battery floor and the live energy ledger like any work.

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
from mdc.common.netlog import WARN
from mdc.common.timeutil import monotonic, wait_event
from mdc.coordinator.estimators import Estimators
from mdc.coordinator.job import RUNNABLE, Job, TaskNode
from mdc.coordinator.policies.base import (
    Assignment,
    Policy,
    SchedulingContext,
    WorkerView,
)
from mdc.coordinator.registry import Registry, WorkerRecord
from mdc.coordinator.reputation import battery_eligible

log = logging.getLogger(__name__)

SAFETY_TICK_S = 0.5


class Scheduler:
    """Runs the policy whenever something changes."""

    def __init__(
        self,
        config: Config,
        registry: Registry,
        dispatcher: Any,  # the Dispatcher (.send, .events, .netlog; tests pass fakes)
        policy: Policy,
        estimators: Estimators | None = None,
    ) -> None:
        self.cfg = config
        # The dispatcher's estimators unless given: both must see the same models.
        shared = getattr(dispatcher, "estimators", None)
        self.estimators = (
            estimators
            if estimators is not None
            else shared
            if isinstance(shared, Estimators)
            else Estimators.from_config(config)
        )
        self.registry = registry
        self.dispatcher = dispatcher
        self.policy = policy
        self.job: Job | None = None
        self.fallback_logged: set[str] = set()
        self._warned_no_local = False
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
        self.fallback_logged = set()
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
        """ACTIVE workers with free capacity, not in an error cooldown, battery not below
        the floor (R = 0 there, spec Phase 7; the trusted local worker is exempt)."""
        now = monotonic()
        floor = self.cfg.workers.min_battery_pct
        return [
            r
            for r in self.registry.active()
            if self.capacity(r) > 0
            and now >= r.cooldown_until
            and (r.trusted or battery_eligible(r.battery, floor))
        ]

    @staticmethod
    def attempts_used(job: Job, task_id: str) -> int:
        """Primary/replica attempts a task has had (verification attempts do not count)."""
        return sum(
            1
            for a in job.tasks[task_id].attempts
            if job.attempts[a].purpose in {"primary", "replica"}
        )

    def _announce_fallback(
        self, local: WorkerRecord, task_id: str, reason: str, attempts: int
    ) -> None:
        if task_id in self.fallback_logged:
            return
        self.fallback_logged.add(task_id)
        events = getattr(self.dispatcher, "events", None)
        if events is not None:
            events.emit("task_fallback_local", task_id=task_id, reason=reason, attempts=attempts)
        netlog = getattr(self.dispatcher, "netlog", None)
        if netlog is not None:
            netlog.local(
                local.peer(),
                "FALLBACK",
                f"{task_id} -> trusted local worker",
                why=reason,
                attempts=attempts,
            )

    def _send_local(self, job: Job, tasks: list[TaskNode], reason: str) -> int:
        """Send ``tasks`` one tile each to the trusted local worker while it has room."""
        local = next((r for r in self.eligible() if r.trusted), None)
        sent = 0
        for task in tasks:
            if local is None or self.capacity(local) <= 0:
                break  # busy or restarting: the tasks wait for it
            used = self.attempts_used(job, task.task_id)
            if self.dispatcher.send(Assignment((task.task_id,), local.worker_id)) is None:
                break
            sent += 1
            self._announce_fallback(local, task.task_id, reason, used)
        return sent

    def _fallback(self, job: Job, ready: list[TaskNode]) -> tuple[set[str], int]:
        """Reserve exhausted tasks for the local worker; return (reserved ids, sent)."""
        limit = self.cfg.liveness.max_attempts_per_task
        exhausted = [t for t in ready if self.attempts_used(job, t.task_id) >= limit]
        if not exhausted:
            return set(), 0
        if not any(r.trusted for r in self.registry):
            if not self._warned_no_local:
                log.warning(
                    "tasks reached %d attempts but there is no local worker to fall back to; "
                    "they stay with the policy",
                    limit,
                )
                self._warned_no_local = True
            return set(), 0
        return {t.task_id for t in exhausted}, self._send_local(job, exhausted, "max_attempts")

    # ---------------------------------------------------------------- energy

    def _emit(self, event: str, **fields: Any) -> None:
        events = getattr(self.dispatcher, "events", None)
        if events is not None:
            events.emit(event, **fields)

    def _energy_line(self, record: WorkerRecord, text: str, **fields: Any) -> None:
        netlog = getattr(self.dispatcher, "netlog", None)
        if netlog is not None:
            netlog.local(record.peer(), "ENERGY", text, sev=WARN, **fields)

    def _battery_ok(self, record: WorkerRecord) -> bool:
        """Battery floor check; announces the first refusal per job (re-armed on recovery)."""
        floor = self.cfg.workers.min_battery_pct
        if battery_eligible(record.battery, floor):
            record.battery_low_announced = False
            return True
        if not record.battery_low_announced:
            record.battery_low_announced = True
            pct = record.battery.get("pct")
            self._emit("worker_ineligible_battery", worker_id=record.worker_id, pct=pct)
            self._energy_line(
                record,
                "battery below floor; no new tasks",
                pct=f"{pct:.0f}%" if pct is not None else None,
                floor=f"{floor:.0f}%",
            )
        return False

    def _budget_ok(self, job: Job, first: TaskNode, record: WorkerRecord) -> bool:
        """Can ``record`` afford ``first`` as a single tile? Announces exhaustion once per job."""
        energy = self.estimators.energy
        if energy.affordable(record, self.estimators.chunk_energy_j(job, (first.task_id,), record)):
            return True
        if not record.budget_announced:
            record.budget_announced = True
            self._emit(
                "energy_budget_exhausted",
                worker_id=record.worker_id,
                spent_j=round(record.energy_spent_j, 3),
                committed_j=round(record.energy_committed_j, 3),
                budget_j=round(record.budget_j or 0.0, 3),
            )
            self._energy_line(
                record,
                "job energy budget exhausted; no new tasks",
                spent=f"{record.energy_spent_j + record.energy_committed_j:.0f}J",
                budget=f"{record.budget_j or 0.0:.0f}J",
            )
        return False

    def _energy_usable(self, job: Job, first: TaskNode) -> set[str]:
        """Ids of ACTIVE remote workers allowed new work by battery floor and budget.

        Also fixes the budget of workers seen for the first time in this job.
        Every ACTIVE remote worker is checked (not only those with free
        capacity), so the announcements and the takeover decision see all of them.
        """
        usable: set[str] = set()
        for record in self.registry.remote_active():
            self.estimators.energy.consider(record)
            if self._battery_ok(record) and self._budget_ok(job, first, record):
                usable.add(record.worker_id)
        return usable

    def _dispatch_checks(self, job: Job) -> int:
        """Send pending verification checks (Phase 10) through the verifier.

        A remote verifier must pass the same battery floor and energy ledger as
        any work; the trusted local worker is exempt, as everywhere.
        """
        verifier = getattr(self.dispatcher, "verifier", None)
        if verifier is None:
            return 0
        floor = self.cfg.workers.min_battery_pct
        energy = self.estimators.energy

        def usable(record: WorkerRecord, ids: tuple[str, ...]) -> bool:
            return battery_eligible(record.battery, floor) and energy.affordable(
                record, self.estimators.chunk_energy_j(job, ids, record)
            )

        sent: int = verifier.dispatch(self.capacity, usable)
        return sent

    def _local_view(self, now: float) -> WorkerView | None:
        """The trusted local worker's view whatever its state (TESAR's T_loc, Phase 9)."""
        local = next((r for r in self.registry if r.trusted), None)
        return self._view(local, now) if local is not None else None

    def _view(self, record: WorkerRecord, now: float) -> WorkerView:
        p_compute, p_tx = self.estimators.energy.powers(record.device_class)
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
            rtt_s=self.estimators.netest.rtt(record.worker_id),
            bw_bytes_per_s=self.estimators.netest.bw(record.worker_id),
            inflight_remaining_s=self.inflight_remaining_s(record, now),
            failure_rate_per_s=self.estimators.reputation.failure_rate(record.worker_id),
            rep=self.estimators.reputation.rep(record.worker_id),
            p_compute_w=p_compute,
            p_tx_w=p_tx,
            energy_headroom_j=self.estimators.energy.headroom_j(record),
        )

    def schedule_once(self) -> int:
        """One scheduling round; returns the number of attempts sent."""
        job = self.job
        if job is None:
            return 0
        # Phase 10: checks go out before policy work, even when nothing is READY.
        checks = self._dispatch_checks(job)
        ready = job.ready_tasks()
        if not ready or not self.eligible():
            return checks
        self.rounds += 1
        reserved, sent = self._fallback(job, ready)
        sent += checks
        ready = [t for t in ready if t.task_id not in reserved]
        if not ready:
            return sent
        if not self.registry.remote_active():
            # Every remote worker is gone: the local worker finishes the job even
            # with allow_local false. A job must never hang.
            return sent + self._send_local(job, ready, "no_remote_workers")
        usable = self._energy_usable(job, ready[0])
        if not usable:
            # Remote workers exist, but none may take work (battery floor or energy
            # budget): the trusted local worker finishes the job (never hang).
            return sent + self._send_local(job, ready, "no_affordable_workers")
        workers = [r for r in self.eligible() if r.trusted or r.worker_id in usable]
        if not workers:
            return sent
        now = monotonic()
        ctx = SchedulingContext(
            ready=ready,
            workers=[self._view(r, now) for r in workers],
            job=job,
            config=self.cfg,
            now=now,
            blocked=reserved,
            compression=self.estimators.netest.compression_table(),
            local_view=self._local_view(now),
        )
        taken: set[str] = set(reserved)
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
            if assignment.purpose == "replica" and not all(job.work_inflight(t) for t in ids):
                continue  # its primary was not sent (dropped by a check): no orphan replicas
            if any(a.worker_id == record.worker_id for t in ids for a in job.inflight_attempts(t)):
                continue  # a second copy must run on a different device
            if not self.estimators.energy.affordable(
                record, self.estimators.chunk_energy_j(job, ids, record)
            ):
                continue  # the live ledger says no, whatever the policy decided
            if self.dispatcher.send(assignment) is not None:
                taken.update(ids)
                sent += 1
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
