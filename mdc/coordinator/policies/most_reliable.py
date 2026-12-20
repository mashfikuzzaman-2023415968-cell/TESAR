"""``most_reliable`` policy: maximum task reliability R (spec Phase 9 item 2).

For each READY task (stage-2 first, then row-major tiles), every eligible,
energy-feasible worker is offered its own adaptive chunk starting there (as
in ``fastest``), and the chunk goes to the worker with the highest::

    R(chunk, d) = rep(d) * exp(-λ(d) * predicted_s(chunk, d))

ties broken by lower predicted time, then by worker id (spec Phase 9 rules).
The trusted local worker has R = 0.9999, so with ``allow_local`` it wins
whenever it has room. Speed only breaks ties; this is the reliability
extreme that ``tesar`` approaches with ``alpha = 0``.

Note: the spec compares R of each worker's *own* chunk; a worker offered a
smaller chunk (a slow or flaky device) has a shorter predicted time and so a
slightly higher R for that chunk. ``tesar`` compares per tile instead.
"""

from __future__ import annotations

from mdc.common.config import Config
from mdc.coordinator.chunking import chunk_for
from mdc.coordinator.policies.base import Assignment, RoundLedger, SchedulingContext, WorkerView


class MostReliablePolicy:
    """Send each chunk where it is most likely to succeed."""

    name = "most_reliable"

    def __init__(self, config: Config) -> None:
        self.allow_local = config.scheduler.allow_local

    def candidates(self, ctx: SchedulingContext) -> list[WorkerView]:
        """Workers this policy may use (the local one only if ``allow_local``)."""
        return [w for w in ctx.workers if self.allow_local or not w.trusted]

    def assign(self, ctx: SchedulingContext) -> list[Assignment]:
        """Greedy maximum-R assignment."""
        workers = self.candidates(ctx)
        ledger = RoundLedger.for_workers(workers)
        taken: set[str] = set(ctx.blocked)
        out: list[Assignment] = []
        for task in ctx.ready:
            if task.task_id in taken:
                continue
            best: tuple[float, float, str] | None = None
            choice: tuple[WorkerView, tuple[str, ...], float] | None = None
            for worker in workers:
                if ledger.free[worker.worker_id] <= 0:
                    continue
                ids = tuple(chunk_for(worker, task, ctx, taken))
                if not ledger.can_take(ctx, worker, ids):
                    continue
                predicted = ctx.predicted_s(ids, worker)
                key = (-ctx.reliability(ids, worker, predicted), predicted, worker.worker_id)
                if best is None or key < best:
                    best, choice = key, (worker, ids, predicted)
            if choice is None:
                if not any(f > 0 for f in ledger.free.values()):
                    break
                continue
            worker, ids, predicted = choice
            out.append(Assignment(ids, worker.worker_id, "primary", predicted))
            ledger.take(ctx, worker, ids, predicted)
            taken.update(ids)
        return out
