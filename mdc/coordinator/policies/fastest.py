"""``fastest`` policy: minimum predicted completion time per tile.

Pulled forward from Phase 9 to Phase 6 (spec Phase 6 rules): it is the policy
that uses the network estimates and adaptive chunking, so Phase 6 can show
per-worker chunk sizes.

Repeat while there are ready tasks and free capacity:

1. take the first ready task (stage-2 first, then row-major tiles);
2. for every eligible worker ``d``: size a chunk for ``d`` starting there
   (``chunking.chunk_for``: fast, stable workers get bigger chunks) and
   predict ``queue_wait + transfer + compute``;
3. assign the chunk to the worker with the smallest *per-tile* prediction
   (comparing whole-chunk times would always favour the worker offered the
   smallest chunk), ties broken by worker id;
4. add the prediction to that worker's queue, so later decisions in the same
   round see the extra load.

Energy (Phase 8): a worker that cannot afford its chunk on top of what it
was already given this round is skipped for that task, so the work goes to
the next-best worker in the same round (the scheduler re-checks anyway).

Reliability is ignored entirely; ``most_reliable`` and ``tesar`` (Phase 9)
add it.
"""

from __future__ import annotations

from mdc.common.config import Config
from mdc.coordinator.chunking import chunk_for
from mdc.coordinator.policies.base import Assignment, SchedulingContext, WorkerView


class FastestPolicy:
    """Send each chunk where it is predicted to finish soonest (per tile)."""

    name = "fastest"

    def __init__(self, config: Config) -> None:
        self.allow_local = config.scheduler.allow_local

    def candidates(self, ctx: SchedulingContext) -> list[WorkerView]:
        """Workers this policy may use (the local one only if ``allow_local``)."""
        return [w for w in ctx.workers if self.allow_local or not w.trusted]

    def assign(self, ctx: SchedulingContext) -> list[Assignment]:
        """Greedy minimum-predicted-time-per-tile assignment."""
        workers = self.candidates(ctx)
        free = {w.worker_id: w.free for w in workers}
        given_j = dict.fromkeys(free, 0.0)  # energy handed out this round, per worker
        out: list[Assignment] = []
        taken: set[str] = set(ctx.blocked)
        for task in ctx.ready:
            if task.task_id in taken:
                continue
            options = [w for w in workers if free[w.worker_id] > 0]
            if not options:
                break
            best: tuple[float, str, list[str], float, WorkerView] | None = None
            for worker in options:
                ids = chunk_for(worker, task, ctx, taken)
                if not ctx.affordable(ids, worker, given_j[worker.worker_id]):
                    continue  # protecting the volunteer's battery is not optional
                predicted = ctx.predicted_s(ids, worker)
                key = (predicted / len(ids), worker.worker_id, ids, predicted, worker)
                if best is None or key[:2] < best[:2]:
                    best = key
            if best is None:  # nobody can afford this task; a later (smaller) one may fit
                continue
            _, _, ids, predicted, worker = best
            out.append(Assignment(tuple(ids), worker.worker_id, "primary", predicted))
            taken.update(ids)
            free[worker.worker_id] -= 1
            given_j[worker.worker_id] += ctx.energy_j(ids, worker)
            worker.inflight_remaining_s += predicted
        return out
