"""``tesar`` policy: the TESAR speedup-reliability trade-off (spec Phase 9 item 3).

**The idea.** Saha et al. (2019) choose the *donor device* for each offloaded
code partition by trading **execution speedup** against **reliability**
(donor reputation) while keeping device energy within a range. In this
system's vocabulary (spec Section 4): the coordinator is the offloader,
workers are donors, a chunk of tiles is a code partition, this policy's
choice is the donor selection, ``rep`` is the donor's reputation, ``R`` its
reliability for the chunk, and the job energy budget is the energy range.
No equation here is copied from the paper (spec Section 0.2); the formulas
are this system's, and every weight is configurable
(``docs/TESAR_ALIGNMENT.md`` maps them to the paper once it is available).

**The rule.** For the first READY task ``t`` (stage-2 first, then row-major
tiles)::

    T_loc(t)   = compute time of t on the trusted local worker (no transfer)
    for each eligible, energy-feasible device d (the local one if allow_local):
        n          = adaptive chunk size for d starting at t
        Ts         = predicted_s(chunk, d)   (queue wait + transfer + compute)
        Rd         = R(chunk, d) = rep(d) * exp(-λ(d) * Ts)
        speed_cost = (Ts / n) / T_loc(t)     (time per tile, 1.0 = as slow as local)
        rel_cost   = -ln(max(Rd, 1e-6)) / n  (unreliability per tile)
        cost(d)    = alpha * speed_cost + (1 - alpha) * kappa * rel_cost
    send the chunk to d* = argmin cost (ties: worker id), purpose "primary"

and repeat while there are READY tasks and free, affordable capacity.

**Why -ln R.** A job succeeds only if all its chunks succeed, with
probability Π R_i. Maximizing a product is awkward; maximizing its logarithm
is the same and turns it into a sum: minimizing Σ -ln R_i maximizes the
job's overall reliability. The reliability term is therefore additive, just
like time, so the two can be weighted against each other with ``alpha`` (and
``kappa`` scales unreliability into "time-like" units). Additivity is also
what makes the offline MILP (``milp_offline.py``) linear. ``alpha = 1`` is
pure speed (≈ ``fastest``), ``alpha = 0`` pure reliability
(≈ ``most_reliable``); the alpha sweep is experiment E2.

**Replication.** If ``scheduler.replication`` is on and the primary is not
the trusted local worker and ``R(chunk, d*) < reliability_target``, the same
chunk is also sent to the next-cheapest devices (never d*, each affordable
and with free capacity), one by one, until the combined reliability
``1 - Π(1 - R_i)`` reaches the target or ``max_replicas`` extra copies exist
(``purpose="replica"``). The first accepted result wins; the dispatcher
cancels the other copies.

**What is the paper's idea and what is this system's extension.** The
paper's core idea: per-partition donor selection that trades execution
speedup against reliability (reputation) under an energy constraint, with an
exact optimization model and an online heuristic. This system adds:
adaptive chunks (several tiles per decision, sized per device), replication
below a reliability target, reputation and failure rate *measured* online
from observed outcomes (Phase 7), network-aware time predictions (measured
RTT, bandwidth and compression, Phase 6), and per-job energy budgets with a
live ledger (Phase 8).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from mdc.common.config import Config
from mdc.coordinator.chunking import chunk_for
from mdc.coordinator.job import TaskNode
from mdc.coordinator.policies.base import Assignment, RoundLedger, SchedulingContext, WorkerView

MIN_RELIABILITY = 1e-6  # -ln(1e-6) ≈ 13.8: a hopeless device costs a lot but stays finite
MIN_T_LOC_S = 1e-9  # T_loc divides; a task with no work must not divide by zero


@dataclass(frozen=True)
class Option:
    """One device's offer for the current task: its chunk, prediction, R and cost."""

    worker: WorkerView
    task_ids: tuple[str, ...]
    predicted_s: float
    reliability: float
    cost: float


def tesar_cost(
    alpha: float, kappa: float, predicted_s: float, n_tiles: int, t_loc_s: float, rel: float
) -> float:
    """``alpha * (Ts/n)/T_loc + (1 - alpha) * kappa * (-ln max(R, 1e-6))/n``.

    Non-finite predictions (a hostile or broken estimate) give an infinite cost,
    so such a device is never preferred, but the comparison never crashes.
    """
    n = max(1, n_tiles)
    if not math.isfinite(predicted_s) or predicted_s < 0:
        return math.inf
    r = rel if math.isfinite(rel) else 0.0
    speed_cost = (predicted_s / n) / max(MIN_T_LOC_S, t_loc_s)
    rel_cost = -math.log(max(r, MIN_RELIABILITY)) / n
    return alpha * speed_cost + (1.0 - alpha) * kappa * rel_cost


def combined_reliability(reliabilities: list[float]) -> float:
    """``1 - Π(1 - R_i)``: the chance that at least one copy succeeds (independent failures)."""
    all_fail = 1.0
    for r in reliabilities:
        all_fail *= 1.0 - min(1.0, max(0.0, r))
    return 1.0 - all_fail


class TesarPolicy:
    """Minimum ``alpha * speed + (1 - alpha) * kappa * unreliability`` per tile, with replicas."""

    name = "tesar"

    def __init__(self, config: Config) -> None:
        sc = config.scheduler
        self.alpha = sc.alpha
        self.kappa = sc.kappa
        self.allow_local = sc.allow_local
        self.replication = sc.replication
        self.reliability_target = sc.reliability_target
        self.max_replicas = sc.max_replicas

    def candidates(self, ctx: SchedulingContext) -> list[WorkerView]:
        """Workers this policy may use (the local one only if ``allow_local``)."""
        return [w for w in ctx.workers if self.allow_local or not w.trusted]

    def option(
        self,
        ctx: SchedulingContext,
        worker: WorkerView,
        task_ids: tuple[str, ...],
        t_loc_s: float,
    ) -> Option:
        """Cost one device for one chunk."""
        predicted = ctx.predicted_s(task_ids, worker)
        rel = ctx.reliability(task_ids, worker, predicted)
        cost = tesar_cost(self.alpha, self.kappa, predicted, len(task_ids), t_loc_s, rel)
        return Option(worker, task_ids, predicted, rel, cost)

    def best_primary(
        self, ctx: SchedulingContext, task: TaskNode, ledger: RoundLedger, taken: set[str]
    ) -> Option | None:
        """The cheapest affordable device for ``task`` (with its own adaptive chunk)."""
        t_loc = ctx.local_compute_s((task.task_id,))
        best: Option | None = None
        for worker in self.candidates(ctx):
            if ledger.free[worker.worker_id] <= 0:
                continue
            ids = tuple(chunk_for(worker, task, ctx, taken))
            if not ledger.can_take(ctx, worker, ids):
                continue  # protecting the volunteer's battery is not optional
            offer = self.option(ctx, worker, ids, t_loc)
            if best is None or (offer.cost, worker.worker_id) < (best.cost, best.worker.worker_id):
                best = offer
        return best

    def replicas(
        self, ctx: SchedulingContext, primary: Option, ledger: RoundLedger
    ) -> list[Assignment]:
        """Extra copies of the primary's chunk while the combined R is below target."""
        if (
            not self.replication
            or primary.worker.trusted
            or primary.reliability >= self.reliability_target
        ):
            return []
        ids = primary.task_ids
        t_loc = ctx.local_compute_s(ids[:1])
        offers = sorted(
            (
                self.option(ctx, w, ids, t_loc)
                for w in self.candidates(ctx)
                if w.worker_id != primary.worker.worker_id and ledger.can_take(ctx, w, ids)
            ),
            key=lambda o: (o.cost, o.worker.worker_id),
        )
        planned = [primary.reliability]
        out: list[Assignment] = []
        for offer in offers:
            group = combined_reliability(planned)
            if group >= self.reliability_target or len(out) >= self.max_replicas:
                break
            out.append(
                Assignment(
                    ids, offer.worker.worker_id, "replica", offer.predicted_s, offer.cost, group
                )
            )
            ledger.take(ctx, offer.worker, ids, offer.predicted_s)
            planned.append(offer.reliability)
        return out

    def assign(self, ctx: SchedulingContext) -> list[Assignment]:
        """Greedy TESAR assignment for one scheduling round."""
        ledger = RoundLedger.for_workers(self.candidates(ctx))
        taken: set[str] = set(ctx.blocked)
        out: list[Assignment] = []
        for task in ctx.ready:
            if task.task_id in taken:
                continue
            if not any(f > 0 for f in ledger.free.values()):
                break
            best = self.best_primary(ctx, task, ledger, taken)
            if best is None:
                continue  # nobody can afford this task now; a later, smaller one may fit
            out.append(
                Assignment(
                    best.task_ids, best.worker.worker_id, "primary", best.predicted_s, best.cost
                )
            )
            ledger.take(ctx, best.worker, best.task_ids, best.predicted_s)
            taken.update(best.task_ids)
            out.extend(self.replicas(ctx, best, ledger))
        return out
