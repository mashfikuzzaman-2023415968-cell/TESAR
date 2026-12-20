"""Scheduling context and the policy interface (spec Phase 4 items 4-5).

A policy answers one question: *given the READY tasks and the workers with
free capacity right now, which tasks go to which worker?* It returns a list
of :class:`Assignment` and performs **no I/O**: no sockets, no clocks of its
own, no randomness without a seed. That makes every policy a pure function
of its :class:`SchedulingContext`, so it can be unit-tested with hand-built
contexts and compared fairly in experiments.

The scheduler (``scheduler.py``) builds the context, calls ``assign``, checks
each assignment again (the worker may have disconnected meanwhile) and hands
them to the dispatcher.

Task order in ``ctx.ready``: stage-2 tasks first, then stage-1 tiles in
row-major order. Finishing rows early keeps the DAG flowing (a row's
statistics can start while other rows are still computing).

Prediction (spec 8.6, Phase 6 item 2)::

    predicted_s = queue_wait_s + rtt + wire_bytes / bw + compute_s

``rtt`` and ``bw`` are the network estimator's values for the worker (copied
into :class:`WorkerView`), ``wire_bytes`` is the chunk's exact raw size (one
shared halo) times the observed compression ratio of its task kind and
direction, and ``queue_wait_s`` is the remaining predicted time of the
worker's in-flight attempts divided by its slots.

Energy (spec Phase 8)::

    energy_j = p_compute_w * compute_s + p_tx_w * transfer_s

Queue wait is not in it: a device waiting for its turn is not computing or
transmitting for this chunk. ``WorkerView.energy_headroom_j`` is what the
device may still spend in this job (``inf`` for the trusted local worker,
for charging devices and when budgets are off); a policy must never hand a
worker a chunk it cannot afford (:meth:`SchedulingContext.affordable`), and
the scheduler re-checks every assignment against the live ledger anyway.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from mdc.common.config import Config
from mdc.coordinator.job import RUNNABLE, Job, TaskNode
from mdc.coordinator.reputation import task_reliability
from mdc.tasks.base import compute_seconds


@dataclass(frozen=True)
class Assignment:
    """Send ``task_ids`` (one chunk) to ``worker_id``.

    ``cost`` is the policy's score for this choice when it has a cost model
    (``tesar``, Phase 9); ``None`` otherwise, never a made-up number. For a
    replica, ``group_reliability`` is the combined reliability of the copies planned
    before it (the reason it was added: it is below ``reliability_target``).
    """

    task_ids: tuple[str, ...]
    worker_id: str
    purpose: str = "primary"
    predicted_s: float | None = None
    cost: float | None = None
    group_reliability: float | None = None


@dataclass
class WorkerView:
    """What a policy may know about one eligible worker (read-only by convention)."""

    worker_id: str
    name: str
    trusted: bool
    device_class: str
    slots: int
    free: int  # how many more attempts it can take now (slots + prefetch - inflight)
    ms_per_unit: dict[str, float] = field(default_factory=dict)
    bench_ms_per_unit: float = 1.0
    battery: dict[str, Any] = field(default_factory=dict)
    rtt_s: float = 0.0
    bw_bytes_per_s: float = 1_000_000.0
    inflight_remaining_s: float = 0.0  # sum of remaining predicted time of in-flight attempts
    failure_rate_per_s: float = 0.0  # λ, failures per second of assigned work (Phase 7)
    rep: float = 0.5  # Beta reputation, expected P(success) (Phase 7)
    p_compute_w: float = 0.0  # power while computing (Phase 8 energy model)
    p_tx_w: float = 0.0  # power while transferring
    energy_headroom_j: float = math.inf  # budget - spent - committed (inf = no limit)

    def speed(self, kind: str) -> float:
        """ms per work unit for ``kind`` (measured, else benchmark)."""
        return self.ms_per_unit.get(kind, self.bench_ms_per_unit)


@dataclass
class SchedulingContext:
    """Everything a policy may read when deciding (spec Phase 4 item 5)."""

    ready: list[TaskNode]
    workers: list[WorkerView]
    job: Job
    config: Config
    now: float
    # Tasks reserved by the scheduler: never put them into another assignment's chunk.
    blocked: set[str] = field(default_factory=set)
    # kind -> (wire/raw ratio of inputs, of outputs), from the network estimator.
    compression: dict[str, tuple[float, float]] = field(default_factory=dict)
    # The trusted local worker's view even when it is busy or restarting (Phase 9:
    # TESAR normalizes time by the local execution time, T_loc). None without one.
    local_view: WorkerView | None = None
    _wire_cache: dict[tuple[str, ...], tuple[float, float]] = field(
        default_factory=dict, repr=False
    )

    def worker(self, worker_id: str) -> WorkerView:
        """Look up an eligible worker by id."""
        for view in self.workers:
            if view.worker_id == worker_id:
                return view
        raise KeyError(worker_id)

    def local_worker(self) -> WorkerView | None:
        """The trusted local worker, if eligible."""
        return next((w for w in self.workers if w.trusted), None)

    def contiguous_ready(self, first: TaskNode, max_tiles: int, taken: set[str]) -> list[str]:
        """``first`` plus following runnable tiles of the same row, up to ``max_tiles``.

        Non-image tasks are never chunked. ``taken`` holds task ids already
        assigned in this round (so two assignments never share a tile).
        """
        ids = [first.task_id]
        grid = self.job.grid
        if first.kind != "img_tile" or grid is None or first.row is None or first.col is None:
            return ids
        col = first.col + 1
        while len(ids) < max_tiles and col < grid.cols:
            tid = self.job.tile_id(first.row, col)
            task = self.job.tasks[tid]
            if tid in taken or tid in self.blocked or task.status not in RUNNABLE:
                break
            ids.append(tid)
            col += 1
        return ids

    def compute_s(self, task_ids: list[str] | tuple[str, ...], worker: WorkerView) -> float:
        """Predicted compute time of a chunk on ``worker`` (spec 8.6)."""
        return chunk_compute_s(self.job, task_ids, worker.speed)

    def wire_bytes(self, task_ids: list[str] | tuple[str, ...]) -> tuple[float, float]:
        """Estimated (input, output) bytes on the wire for a chunk.

        Memoized for the round: the same chunk is costed on every worker.
        """
        key = tuple(task_ids)
        cached = self._wire_cache.get(key)
        if cached is None:
            cached = chunk_wire_bytes(self.job, task_ids, self.compression)
            self._wire_cache[key] = cached
        return cached

    def transfer_s(self, task_ids: list[str] | tuple[str, ...], worker: WorkerView) -> float:
        """``rtt + (bytes_in + bytes_out) / bw`` with wire (compressed) sizes."""
        bytes_in, bytes_out = self.wire_bytes(task_ids)
        return worker.rtt_s + (bytes_in + bytes_out) / max(1.0, worker.bw_bytes_per_s)

    @staticmethod
    def queue_wait_s(worker: WorkerView) -> float:
        """Remaining predicted time of the worker's in-flight attempts / its slots."""
        return worker.inflight_remaining_s / max(1, worker.slots)

    def predicted_s(self, task_ids: list[str] | tuple[str, ...], worker: WorkerView) -> float:
        """``queue_wait + transfer + compute``."""
        return (
            self.queue_wait_s(worker)
            + self.transfer_s(task_ids, worker)
            + self.compute_s(task_ids, worker)
        )

    def reliability(
        self, task_ids: list[str] | tuple[str, ...], worker: WorkerView, predicted_s: float
    ) -> float:
        """``R(chunk, d) = rep * exp(-λ * predicted_s)`` (0.9999 for the trusted local worker).

        Battery eligibility is not checked here: the scheduler only puts eligible
        workers into the context (R = 0 means "never offered", spec Phase 7).
        """
        del task_ids  # R depends on the chunk only through its predicted time
        return task_reliability(
            worker.rep, worker.failure_rate_per_s, predicted_s, worker.trusted, True
        )

    def local_compute_s(self, task_ids: list[str] | tuple[str, ...]) -> float:
        """Compute time of a chunk on the local device, no transfer (TESAR's ``T_loc``).

        Uses the trusted local worker's measured speed even when it is busy; without
        a local worker, the mean benchmark of the eligible workers stands in (only
        ratios of times matter in the TESAR cost).
        """
        if self.local_view is not None:
            return self.compute_s(task_ids, self.local_view)
        benches = [w.bench_ms_per_unit for w in self.workers] or [1.0]
        mean = sum(benches) / len(benches)
        return chunk_compute_s(self.job, task_ids, lambda _kind: mean)

    def energy_j(self, task_ids: list[str] | tuple[str, ...], worker: WorkerView) -> float:
        """Predicted energy of a chunk on ``worker``: ``p_compute*compute + p_tx*transfer``."""
        return worker.p_compute_w * self.compute_s(
            task_ids, worker
        ) + worker.p_tx_w * self.transfer_s(task_ids, worker)

    def affordable(
        self,
        task_ids: list[str] | tuple[str, ...],
        worker: WorkerView,
        already_j: float = 0.0,
    ) -> bool:
        """Can ``worker`` pay for this chunk on top of ``already_j`` given out this round?"""
        if math.isinf(worker.energy_headroom_j):
            return True
        return already_j + self.energy_j(task_ids, worker) <= worker.energy_headroom_j + 1e-9


@dataclass
class RoundLedger:
    """Per-round bookkeeping a greedy policy keeps while it decides.

    ``free`` slots and ``given_j`` energy per worker shrink as the round hands
    out work, and each decision adds its predicted time to the worker's queue
    (``WorkerView.inflight_remaining_s``), so later decisions in the same round
    see the extra load. The scheduler re-checks everything anyway; this only
    keeps the policy's own choices consistent.
    """

    free: dict[str, int]
    given_j: dict[str, float]

    @classmethod
    def for_workers(cls, workers: list[WorkerView]) -> RoundLedger:
        """Start a round with each worker's free capacity and no energy given yet."""
        return cls({w.worker_id: w.free for w in workers}, {w.worker_id: 0.0 for w in workers})

    def can_take(
        self, ctx: SchedulingContext, worker: WorkerView, task_ids: list[str] | tuple[str, ...]
    ) -> bool:
        """Free capacity left and the chunk is affordable on top of this round's energy."""
        return self.free[worker.worker_id] > 0 and ctx.affordable(
            task_ids, worker, self.given_j[worker.worker_id]
        )

    def take(
        self,
        ctx: SchedulingContext,
        worker: WorkerView,
        task_ids: list[str] | tuple[str, ...],
        predicted_s: float,
    ) -> None:
        """Record a decision: one slot, its energy and its predicted time."""
        self.free[worker.worker_id] -= 1
        self.given_j[worker.worker_id] += ctx.energy_j(task_ids, worker)
        worker.inflight_remaining_s += predicted_s


def chunk_compute_s(
    job: Job, task_ids: list[str] | tuple[str, ...], speed: Callable[[str], float]
) -> float:
    """Sum of ``work_units * ms_per_unit / 1000`` over the chunk's tasks."""
    return sum(compute_seconds(job.tasks[t].work_units, speed(job.tasks[t].kind)) for t in task_ids)


def chunk_raw_bytes(job: Job, task_ids: list[str] | tuple[str, ...]) -> tuple[int, int]:
    """Uncompressed (input, output) bytes of a chunk.

    An image chunk's input is one rectangle (core + halo on every side). The
    halo is shared between neighbouring tiles, so this is less than the sum of
    the tiles' individual inputs; that is part of why bigger chunks are cheaper.
    """
    first = job.tasks[task_ids[0]]
    if first.kind == "img_tile" and job.grid is not None and len(task_ids) > 1:
        row, c0, c1 = job.chunk_columns(list(task_ids))
        rect = job.grid.chunk_rect(row, c0, c1)
        halo2 = 2 * job.grid.halo
        return (rect.y1 - rect.y0 + halo2) * (rect.x1 - rect.x0 + halo2), rect.pixels
    return (
        sum(job.tasks[t].input_bytes_est for t in task_ids),
        sum(job.tasks[t].output_bytes_est for t in task_ids),
    )


def chunk_wire_bytes(
    job: Job,
    task_ids: list[str] | tuple[str, ...],
    compression: dict[str, tuple[float, float]],
) -> tuple[float, float]:
    """Raw bytes times the observed compression ratio of the task kind (1.0 if unknown)."""
    raw_in, raw_out = chunk_raw_bytes(job, task_ids)
    ratio_in, ratio_out = compression.get(job.tasks[task_ids[0]].kind, (1.0, 1.0))
    return raw_in * ratio_in, raw_out * ratio_out


def predict_seconds(
    job: Job,
    task_ids: list[str] | tuple[str, ...],
    speed: Callable[[str], float],
    rtt_s: float,
    bw_bytes_per_s: float,
    queue_wait_s: float,
    compression: dict[str, tuple[float, float]],
) -> float:
    """The prediction of :meth:`SchedulingContext.predicted_s` from plain values
    (used by the dispatcher for assignments that come without a prediction)."""
    bytes_in, bytes_out = chunk_wire_bytes(job, task_ids, compression)
    transfer = rtt_s + (bytes_in + bytes_out) / max(1.0, bw_bytes_per_s)
    return queue_wait_s + transfer + chunk_compute_s(job, task_ids, speed)


def predict_energy_j(
    job: Job,
    task_ids: list[str] | tuple[str, ...],
    speed: Callable[[str], float],
    rtt_s: float,
    bw_bytes_per_s: float,
    compression: dict[str, tuple[float, float]],
    power_w: tuple[float, float],
) -> float:
    """The energy of :meth:`SchedulingContext.energy_j` from plain values (dispatcher).

    ``power_w`` is ``(p_compute_w, p_tx_w)`` of the device's class.
    """
    bytes_in, bytes_out = chunk_wire_bytes(job, task_ids, compression)
    transfer = rtt_s + (bytes_in + bytes_out) / max(1.0, bw_bytes_per_s)
    p_compute, p_tx = power_w
    return p_compute * chunk_compute_s(job, task_ids, speed) + p_tx * transfer


class Policy(Protocol):
    """A scheduling policy."""

    name: str

    def assign(self, ctx: SchedulingContext) -> list[Assignment]:
        """Decide assignments for this scheduling round."""
        ...


PolicyFactory = Callable[[Config], Policy]
