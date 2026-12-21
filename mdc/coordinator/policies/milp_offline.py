"""Offline MILP optimum for a TESAR snapshot (spec Phase 9 item 4).

The live ``tesar`` policy is a greedy online rule: it decides one chunk at a
time with whatever it knows *now*. This module answers "how far from the
best possible assignment was that?" for small instances, offline, from the
``snapshot.json`` a real run wrote at job start (every worker's speed, RTT,
bandwidth, rep, λ, budget and slots, plus the energy settings).

Model (stage-1 tiles only, chunk size 1, independent tasks)::

    variables  x[t,d] ∈ {0,1}  (task t runs on device d),  M ≥ 0 (makespan)
    Σ_d x[t,d] = 1                         for every task t
    Σ_t x[t,d] * c[t,d] ≤ M * slots[d]     for every device d
    Σ_t x[t,d] * e[t,d] ≤ budget[d]        for every device d with a finite budget
    minimize  alpha * M / M_ref  +  (1 - alpha) * kappa * Σ x[t,d] * (-ln R[t,d]) / N

``c[t,d]`` = predicted time incl. transfer (``rtt + bytes / bw + compute``),
``e[t,d]`` = predicted energy, ``R[t,d] = rep * exp(-λ * c[t,d])``
(0.9999 for the trusted local worker), ``M_ref`` = total local time of all
tasks, ``N`` = number of tasks. Both terms are linear because the
reliability term is a sum of ``-ln R`` (see ``tesar.py`` for why).

**Two units for the speed term** (``--speed-ref``). ``total`` (default) is the
formula above. The online cost, however, measures speed as time per tile over
one tile's local time, so against ``M_ref`` (all tiles) it weighs speed roughly
``N`` times more than this objective does, and "greedy vs optimum" then mostly
measures that mismatch. ``per_task`` divides the makespan by the *mean* local
time of one task, ``M_ref / N``: the online cost's unit. At alpha 0 and 1 both
give the same relative gap. This is this system's own choice, not the paper's.
A difference remains: the greedy rule adds up queue-inclusive times, the MILP
takes the largest device load.

The greedy TESAR assignment is simulated statically on exactly the same
predictions (queue wait = load so far / slots), and both assignments are
scored with the MILP objective, so the optimum is never worse than greedy
(the solver may stop at ``--time-limit-s``; it then reports its best
solution and status). Bytes are raw (compression 1.0) on both sides.

Usage::

    python -m mdc.coordinator.policies.milp_offline --snapshot runs/latest/snapshot.json \
        --alpha 0.5 [--kappa 10] [--max-tasks 60] [--time-limit-s 30] [--speed-ref per_task]

``pulp`` (with the ``highspy`` solver) is optional: without it the CLI says
so and exits with status 3, and the tests that need it skip. pulp 3 and 4
differ (``LpVariable(...)`` vs ``problem.add_variable(...)``; ``solve``
returns an int vs a stats object), so pulp is used as ``Any`` through two
small helpers, ``_new_var`` and ``_status_code``.
"""

from __future__ import annotations

import argparse
import importlib
import math
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mdc.common.config import EnergyConfig
from mdc.common.protocol import ProtocolError, strict_json_loads
from mdc.coordinator.energy import budget_for, task_energy_j
from mdc.coordinator.policies.tesar import tesar_cost
from mdc.coordinator.reputation import battery_eligible, task_reliability

DEFAULT_MAX_TASKS = 60
DEFAULT_TIME_LIMIT_S = 30.0
EXIT_BAD_INPUT = 2
EXIT_NO_PULP = 3
OPTIMAL = 1  # pulp status code for "Optimal" (LpStatusOptimal in pulp 3, LpSolveStatus in 4)
MIN_LOG_R = 1e-6
SPEED_REFS = ("total", "per_task")


class MilpError(ValueError):
    """The snapshot cannot be turned into an instance, or no feasible assignment exists."""


@dataclass(frozen=True)
class Device:
    """One donor device as the snapshot recorded it at job start."""

    worker_id: str
    name: str
    slots: int
    trusted: bool
    device_class: str
    speed: dict[str, float]
    bench_ms_per_unit: float
    rtt_s: float
    bw_bytes_per_s: float
    rep: float
    failure_rate: float
    budget_j: float | None

    def ms_per_unit(self, kind: str) -> float:
        """Measured speed for ``kind``, else the benchmark."""
        return self.speed.get(kind, self.bench_ms_per_unit)


@dataclass(frozen=True)
class Task:
    """One independent stage-1 tile."""

    task_id: str
    kind: str
    work_units: float
    bytes_total: float


@dataclass
class Instance:
    """Devices, tasks, weights and the predictions both solvers share."""

    devices: list[Device]
    tasks: list[Task]
    alpha: float
    kappa: float
    energy: EnergyConfig
    local_speed: dict[str, float] = field(default_factory=dict)
    local_bench_ms_per_unit: float = 1.0
    speed_ref: str = "total"

    def compute_s(self, t: Task, d: Device) -> float:
        """Compute seconds of ``t`` on ``d``."""
        return t.work_units * d.ms_per_unit(t.kind) / 1000.0

    def transfer_s(self, t: Task, d: Device) -> float:
        """``rtt + bytes / bw`` (raw bytes)."""
        return d.rtt_s + t.bytes_total / max(1.0, d.bw_bytes_per_s)

    def c(self, t: Task, d: Device) -> float:
        """Predicted time incl. transfer (no queue: the makespan constraint adds load)."""
        return self.transfer_s(t, d) + self.compute_s(t, d)

    def e(self, t: Task, d: Device) -> float:
        """Predicted energy."""
        return task_energy_j(
            self.energy, d.device_class, self.compute_s(t, d), self.transfer_s(t, d)
        )

    def reliability(self, t: Task, d: Device, predicted_s: float | None = None) -> float:
        """``R = rep * exp(-λ * time)``; 0.9999 for the trusted local worker."""
        time_s = self.c(t, d) if predicted_s is None else predicted_s
        return task_reliability(d.rep, d.failure_rate, time_s, d.trusted, True)

    def neg_log_r(self, t: Task, d: Device) -> float:
        """``-ln max(R, 1e-6)``: the per-task unreliability cost."""
        return -math.log(max(MIN_LOG_R, self.reliability(t, d)))

    def local_s(self, t: Task) -> float:
        """``T_loc``: compute time on the local device (no transfer)."""
        return t.work_units * self.local_speed.get(t.kind, self.local_bench_ms_per_unit) / 1000.0

    def m_ref(self) -> float:
        """Total local time of all tasks (normalizes the makespan term)."""
        return max(1e-9, sum(self.local_s(t) for t in self.tasks))

    def speed_unit_s(self) -> float:
        """What the makespan is divided by: ``M_ref``, or ``M_ref / N`` for ``per_task``."""
        return self.m_ref() / len(self.tasks) if self.speed_ref == "per_task" else self.m_ref()


@dataclass(frozen=True)
class Score:
    """An assignment's MILP objective and its two parts."""

    objective: float
    makespan_s: float
    mean_neg_log_r: float


def _num(value: Any, default: float) -> float:
    """A finite float from snapshot JSON, else ``default`` (hostile or missing values)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return float(value) if math.isfinite(value) else default


def _device(w: dict[str, Any], energy: EnergyConfig) -> Device:
    battery = w.get("battery") or {}
    budget = w.get("budget_j")
    if budget is None and not w.get("trusted"):
        budget = budget_for(energy, str(w.get("device_class", "phone")), battery)
    speed = {
        str(k): _num(v, 0.0) for k, v in (w.get("ms_per_unit") or {}).items() if _num(v, 0.0) > 0
    }
    return Device(
        worker_id=str(w["worker_id"]),
        name=str(w.get("name", w["worker_id"])),
        slots=max(1, int(_num(w.get("slots"), 1))),
        trusted=bool(w.get("trusted")),
        device_class=str(w.get("device_class", "phone")),
        speed=speed,
        bench_ms_per_unit=max(0.01, _num(w.get("bench_ms_per_unit"), 1.0)),
        rtt_s=max(0.0, _num(w.get("rtt_s"), 0.0)),
        bw_bytes_per_s=max(1.0, _num(w.get("bw_bytes_per_s"), 1e6)),
        rep=min(1.0, max(0.0, _num(w.get("rep"), 0.5))),
        failure_rate=max(0.0, _num(w.get("lambda"), 0.0)),
        budget_j=None if w.get("trusted") or budget is None else max(0.0, _num(budget, 0.0)),
    )


def load_instance(
    snapshot: dict[str, Any],
    alpha: float | None = None,
    kappa: float | None = None,
    max_tasks: int = DEFAULT_MAX_TASKS,
    speed_ref: str = "total",
) -> Instance:
    """Build an :class:`Instance` from a ``snapshot.json`` dict.

    Devices: ACTIVE workers that pass the battery floor (the local one only if
    ``allow_local``), exactly what the live scheduler could have used.
    Tasks: the first ``max_tasks`` stage-1 tiles. ``alpha``/``kappa`` default
    to the run's own settings.
    """
    if max_tasks < 1:
        raise MilpError("max_tasks must be >= 1")
    if speed_ref not in SPEED_REFS:
        raise MilpError(f"speed_ref must be one of {SPEED_REFS}")
    scheduler = snapshot.get("scheduler") or {}
    energy_cfg = EnergyConfig(**(snapshot.get("energy") or {}))
    floor = _num(snapshot.get("min_battery_pct"), 0.0)
    allow_local = bool(scheduler.get("allow_local", True))
    devices: list[Device] = []
    local: Device | None = None
    for w in snapshot.get("workers") or []:
        device = _device(w, energy_cfg)
        if device.trusted:
            local = device
        if w.get("state") != "ACTIVE":
            continue
        if not device.trusted and not battery_eligible(w.get("battery") or {}, floor):
            continue
        if device.trusted and not allow_local:
            continue
        devices.append(device)
    tasks = [
        Task(
            str(t["task_id"]),
            str(t.get("kind", "img_tile")),
            max(0.0, _num(t.get("work_units"), 0.0)),
            max(0.0, _num(t.get("input_bytes_est"), 0.0) + _num(t.get("output_bytes_est"), 0.0)),
        )
        for t in snapshot.get("tasks") or []
        if t.get("stage") == 1
    ][:max_tasks]
    if not devices:
        raise MilpError("the snapshot has no usable (ACTIVE, battery-eligible) device")
    if not tasks:
        raise MilpError("the snapshot has no stage-1 task")
    if local is not None:
        local_speed, local_bench = local.speed, local.bench_ms_per_unit
    else:  # no local worker record: the coordinator's own benchmark, else the mean
        local_speed = {}
        mean_bench = sum(d.bench_ms_per_unit for d in devices) / len(devices)
        local_bench = max(0.01, _num(snapshot.get("local_bench_ms_per_unit"), mean_bench))
    a = _num(alpha if alpha is not None else scheduler.get("alpha"), 0.5)
    k = _num(kappa if kappa is not None else scheduler.get("kappa"), 10.0)
    if not 0.0 <= a <= 1.0:
        raise MilpError("alpha must be in [0, 1]")
    return Instance(devices, tasks, a, k, energy_cfg, local_speed, local_bench, speed_ref)


def score(inst: Instance, assignment: dict[str, str]) -> Score:
    """The MILP objective of a complete assignment ``task_id -> worker_id``."""
    by_id = {d.worker_id: d for d in inst.devices}
    load = dict.fromkeys(by_id, 0.0)
    rel = 0.0
    for t in inst.tasks:
        d = by_id[assignment[t.task_id]]
        load[d.worker_id] += inst.c(t, d)
        rel += inst.neg_log_r(t, d)
    makespan = max(load[w] / by_id[w].slots for w in by_id)
    mean_rel = rel / len(inst.tasks)
    speed = makespan / inst.speed_unit_s()
    objective = inst.alpha * speed + (1 - inst.alpha) * inst.kappa * mean_rel
    return Score(objective, makespan, mean_rel)


def greedy_assignment(inst: Instance) -> dict[str, str]:
    """TESAR's greedy rule, simulated statically on the instance's predictions.

    Each task goes to the device with minimum ``tesar_cost`` where the
    predicted time includes the queue built so far (``load / slots``);
    devices that cannot afford the task are skipped.
    """
    load = {d.worker_id: 0.0 for d in inst.devices}
    spent = {d.worker_id: 0.0 for d in inst.devices}
    out: dict[str, str] = {}
    for t in inst.tasks:
        best: tuple[float, str] | None = None
        for d in inst.devices:
            if d.budget_j is not None and spent[d.worker_id] + inst.e(t, d) > d.budget_j + 1e-9:
                continue
            predicted = load[d.worker_id] / d.slots + inst.c(t, d)
            rel = inst.reliability(t, d, predicted)
            key = (
                tesar_cost(inst.alpha, inst.kappa, predicted, 1, inst.local_s(t), rel),
                d.worker_id,
            )
            if best is None or key < best:
                best = key
        if best is None:
            raise MilpError(f"no device can afford task {t.task_id}")
        wid = best[1]
        device = next(d for d in inst.devices if d.worker_id == wid)
        load[wid] += inst.c(t, device)
        spent[wid] += inst.e(t, device)
        out[t.task_id] = wid
    return out


# ------------------------------------------------------------ pulp layer


def import_pulp() -> Any | None:
    """The ``pulp`` module, or ``None`` if it is not installed."""
    try:
        module: Any = importlib.import_module("pulp")
    except ImportError:
        return None
    return module


def _new_var(
    pulp: Any, problem: Any, name: str, low: float | None, up: float | None, cat: str
) -> Any:
    """A variable on pulp 4 (``problem.add_variable``) or pulp 3 (``LpVariable``)."""
    if hasattr(problem, "add_variable"):
        return problem.add_variable(name, lowBound=low, upBound=up, cat=cat)
    return pulp.LpVariable(name, low, up, cat)


def _status_code(result: Any) -> int:
    """pulp 3 ``solve`` returns an int status; pulp 4 a stats object with ``.status``."""
    return int(getattr(result, "status", result))


def solve_milp(
    inst: Instance, pulp: Any, time_limit_s: float = DEFAULT_TIME_LIMIT_S
) -> tuple[dict[str, str], int]:
    """Solve the MILP; returns (assignment, pulp status code)."""
    problem = pulp.LpProblem("tesar_offline", pulp.LpMinimize)
    x: dict[tuple[int, int], Any] = {}
    for i, _t in enumerate(inst.tasks):
        for j, _d in enumerate(inst.devices):
            x[i, j] = _new_var(pulp, problem, f"x_{i}_{j}", 0, 1, "Binary")
    makespan = _new_var(pulp, problem, "M", 0, None, "Continuous")
    n = len(inst.tasks)
    rel_term = pulp.lpSum(
        x[i, j] * inst.neg_log_r(t, d)
        for i, t in enumerate(inst.tasks)
        for j, d in enumerate(inst.devices)
    )
    problem += (
        inst.alpha * makespan * (1.0 / inst.speed_unit_s())
        + (1 - inst.alpha) * inst.kappa * (1.0 / n) * rel_term
    )
    for i, _t in enumerate(inst.tasks):
        problem += pulp.lpSum(x[i, j] for j in range(len(inst.devices))) == 1
    for j, d in enumerate(inst.devices):
        problem += pulp.lpSum(x[i, j] * inst.c(t, d) for i, t in enumerate(inst.tasks)) <= (
            makespan * d.slots
        )
        if d.budget_j is not None:
            problem += (
                pulp.lpSum(x[i, j] * inst.e(t, d) for i, t in enumerate(inst.tasks)) <= d.budget_j
            )
    status = _status_code(problem.solve(pulp.HiGHS(msg=False, timeLimit=time_limit_s)))
    assignment: dict[str, str] = {}
    for i, t in enumerate(inst.tasks):
        values = [pulp.value(x[i, j]) or 0.0 for j in range(len(inst.devices))]
        if max(values) < 0.5:  # noqa: PLR2004 - a binary variable is either ~0 or ~1
            raise MilpError(f"the solver returned no assignment (status {status})")
        assignment[t.task_id] = inst.devices[values.index(max(values))].worker_id
    return assignment, status


# ------------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    """Command-line options."""
    p = argparse.ArgumentParser(
        prog="python -m mdc.coordinator.policies.milp_offline",
        description="Optimal (MILP) vs greedy TESAR objective on a run's snapshot.json",
    )
    p.add_argument("--snapshot", type=Path, required=True)
    p.add_argument("--alpha", type=float, default=None, help="default: the run's scheduler.alpha")
    p.add_argument("--kappa", type=float, default=None, help="default: the run's scheduler.kappa")
    p.add_argument("--max-tasks", type=int, default=DEFAULT_MAX_TASKS)
    p.add_argument("--time-limit-s", type=float, default=DEFAULT_TIME_LIMIT_S)
    p.add_argument(
        "--speed-ref",
        choices=SPEED_REFS,
        default="total",
        help="divide the makespan by all tasks' local time (spec) or by one task's mean",
    )
    return p


def _describe(label: str, s: Score) -> str:
    return (
        f"{label:<24} objective={s.objective:.6f}  makespan={s.makespan_s:.4f}s  "
        f"mean(-lnR)={s.mean_neg_log_r:.6f}"
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Print the greedy and the optimal objective for one snapshot."""
    args = build_parser().parse_args(argv)
    pulp = import_pulp()
    if pulp is None:
        print("pulp is not installed: pip install pulp highspy (optional coordinator extra)")
        return EXIT_NO_PULP
    try:
        snapshot = strict_json_loads(args.snapshot.read_bytes())
        inst = load_instance(snapshot, args.alpha, args.kappa, args.max_tasks, args.speed_ref)
        greedy = score(inst, greedy_assignment(inst))
        optimum, status = solve_milp(inst, pulp, args.time_limit_s)
    except (OSError, ProtocolError, ValueError, KeyError, TypeError) as exc:
        print(f"error: {exc}")
        return EXIT_BAD_INPUT
    best = score(inst, optimum)
    print(
        f"snapshot {args.snapshot}: {len(inst.tasks)} tasks x {len(inst.devices)} devices, "
        f"alpha={inst.alpha} kappa={inst.kappa} speed_ref={inst.speed_ref}"
    )
    print(_describe("greedy TESAR", greedy))
    print(_describe("MILP" + (" (optimal)" if status == OPTIMAL else f" (status {status})"), best))
    gap = (greedy.objective - best.objective) / best.objective * 100 if best.objective > 0 else 0.0
    print(f"greedy is {gap:.2f}% above the MILP objective")
    return 0


if __name__ == "__main__":
    sys.exit(main())
