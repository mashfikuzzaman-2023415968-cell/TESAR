"""The objective of Saha et al. (2019) against ours, on the snapshots of experiment E7.

Both formulas plan the same tiles on the same donor devices with the same predictions:

- ``paper``: equation (15) with (16), (17) and the energy limit, solved exactly:
  maximize ``alpha * (1 - T(r)/T(l)) + (1 - alpha) * sum of reputations``.
- ``ours_exact``: our offline MILP (``milp_offline.py``).
- ``ours_live``: the greedy rule of the ``tesar`` policy.

A plan is judged by the fault rates *configured* for the emulated devices: the chance
that every tile succeeds at the first attempt. Neither formula's own score is used, because each
would favour itself. The two alpha scales differ, so plans are also compared at equal speed: per
job, the best plan over a wide range of alpha that reaches a given speed-up.

Reputation is either ``learned`` (end of that one job) or ``known`` (equal to the true rates).
Not covered: replicas, retries, dependencies, and the paper's signal and range limits (18), (20).

Usage: ``python experiments/paper_formula.py runs/e7_milp_small`` (after running E7).
"""

from __future__ import annotations

import argparse
import copy
import csv
import json
import math
import statistics
import sys
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
for entry in (ROOT, ROOT / "experiments"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import plots  # noqa: E402

from mdc.coordinator.policies import milp_offline as milp  # noqa: E402

# (silent drop probability, failures per second) from configs/cluster_profiles/hetero_faulty6.yaml.
# shortcut: a crash after 15 s is treated as a constant rate; fine while tiles take milliseconds.
FAULTS = {
    "flaky-phone": (0.05, 1 / 20),
    "dropper-phone": (0.2, 0.0),
    "crasher-phone": (0.0, 1 / 15),
}
DEFAULT_ALPHA = {"paper": 0.6, "ours_exact": 0.5, "ours_live": 0.5}
ALPHAS = [0.0, *(o / (1 + o) for o in (10 ** (e / 4) for e in range(-8, 17))), 1.0]
SPEEDUPS = (2, 3, 4)
REPUTATIONS = ("learned", "known")


@dataclass(frozen=True)
class Plan:
    """One formula's plan for one job, judged by the configured fault rates."""

    run: str
    reputation: str
    formula: str
    alpha: float
    speedup: float
    all_ok: float


def solve_paper(inst: milp.Instance, pulp: Any) -> dict[str, str]:
    """The paper's objective (15) under (16), (17) and our energy budgets."""
    problem = pulp.LpProblem("paper", pulp.LpMaximize)
    pairs = [(t, d) for t in range(len(inst.tasks)) for d in range(len(inst.devices))]
    x = {(t, d): milp._new_var(pulp, problem, f"x_{t}_{d}", 0, 1, "Binary") for t, d in pairs}
    limit = inst.m_ref() * (1 - 1e-6)  # (17): strictly faster than the donee alone
    makespan = milp._new_var(pulp, problem, "M", 0, limit, "Continuous")
    reputation = pulp.lpSum(x[t, d] * inst.devices[d].rep for t, d in pairs)
    problem += inst.alpha * (1 - makespan * (1 / inst.m_ref())) + (1 - inst.alpha) * reputation
    for t in range(len(inst.tasks)):
        problem += pulp.lpSum(x[t, d] for d in range(len(inst.devices))) == 1
    for d, device in enumerate(inst.devices):
        load = pulp.lpSum(x[t, d] * inst.c(task, device) for t, task in enumerate(inst.tasks))
        problem += load <= makespan * device.slots
        if device.budget_j is not None:
            energy = pulp.lpSum(x[t, d] * inst.e(task, device) for t, task in enumerate(inst.tasks))
            problem += energy <= device.budget_j
    # The reputation sum is large next to the speed term, so the default gap would blur the speed.
    status = milp._status_code(problem.solve(pulp.HiGHS(msg=False, gapRel=1e-6)))
    if status != milp.OPTIMAL:
        raise milp.MilpError(f"the paper's model was not solved (status {status})")
    return {
        task.task_id: max(
            (pulp.value(x[t, d]), device.worker_id) for d, device in enumerate(inst.devices)
        )[1]
        for t, task in enumerate(inst.tasks)
    }


def with_known_reputation(snapshot: dict[str, Any]) -> dict[str, Any]:
    """The same snapshot with each remote worker's true success rate and failure rate."""
    out = copy.deepcopy(snapshot)
    for worker in out["workers"]:
        if not worker.get("trusted"):
            drop, rate = FAULTS.get(worker["name"], (0.0, 0.0))
            worker["rep"], worker["lambda"] = min(0.99, 1 - drop), max(1e-6, rate)
    return out


def judge(inst: milp.Instance, assignment: dict[str, str]) -> tuple[float, float]:
    """(predicted speed-up, chance that every tile succeeds at the first attempt)."""
    devices = {d.worker_id: d for d in inst.devices}
    all_ok = 1.0
    for task in inst.tasks:
        device = devices[assignment[task.task_id]]
        drop, rate = FAULTS.get(device.name, (0.0, 0.0))
        all_ok *= (1 - drop) * math.exp(-rate * inst.c(task, device))
    return inst.m_ref() / milp.score(inst, assignment).makespan_s, all_ok


def plans_for(run_dir: Path) -> list[Plan]:
    """Every formula, alpha and reputation state on one saved job (donor devices only)."""
    pulp = milp.import_pulp()
    if pulp is None:
        raise milp.MilpError("pulp and highspy are needed (requirements.txt)")
    start = json.loads((run_dir / "snapshot.json").read_text(encoding="utf-8"))
    report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    start["scheduler"]["allow_local"] = False
    states = (plots.with_learned_reputation(start, report), with_known_reputation(start))
    out = []
    for state, snapshot in zip(REPUTATIONS, states, strict=True):
        for alpha in sorted({*ALPHAS, *DEFAULT_ALPHA.values()}):
            inst = milp.load_instance(snapshot, alpha, max_tasks=plots.E7_TASKS)
            exact, status = milp.solve_milp(inst, pulp)
            if status != milp.OPTIMAL:
                raise milp.MilpError(f"our model was not solved (status {status})")
            for formula, assignment in (
                ("paper", solve_paper(inst, pulp)),
                ("ours_exact", exact),
                ("ours_live", milp.greedy_assignment(inst)),
            ):
                out.append(Plan(str(run_dir), state, formula, alpha, *judge(inst, assignment)))
    return out


def summarize(plans: Sequence[Plan]) -> list[dict[str, Any]]:
    """Means at the default settings, then the best plan per job at equal speed."""
    runs = sorted({p.run for p in plans})
    rows: list[dict[str, Any]] = []
    for state in REPUTATIONS:
        for formula, alpha in DEFAULT_ALPHA.items():
            chosen = [
                p for p in plans if (p.reputation, p.formula, p.alpha) == (state, formula, alpha)
            ]
            rows.append(
                _row(state, f"default (alpha {alpha})", formula, [p.all_ok for p in chosen])
                | {"speedup": round(statistics.fmean(p.speedup for p in chosen), 3)}
            )
        for target in SPEEDUPS:
            best: dict[tuple[str, str], float] = {}
            for p in plans:
                if p.reputation == state and p.speedup >= target:
                    best[p.formula, p.run] = max(p.all_ok, best.get((p.formula, p.run), 0.0))
            usable = [r for r in runs if all((f, r) in best for f in DEFAULT_ALPHA)]
            for formula in DEFAULT_ALPHA if len(usable) > 1 else ():
                values = [best[formula, r] for r in usable]
                diff = plots.mean_ci([best[formula, r] - best["paper", r] for r in usable])
                rows.append(
                    _row(state, f"speed-up >= {target}", formula, values)
                    | {"minus_paper": round(diff.mean, 4)}
                    | {"ci_low": round(diff.low or 0.0, 4), "ci_high": round(diff.high or 0.0, 4)}
                )
    return rows


def _row(state: str, compared_at: str, formula: str, values: Sequence[float]) -> dict[str, Any]:
    return {
        "reputation": state,
        "compared_at": compared_at,
        "formula": formula,
        "jobs": len(values),
        "all_ok": round(statistics.fmean(values), 4),
    }


def main(argv: Sequence[str] | None = None) -> int:
    """Write ``paper_formula.csv`` next to the E7 results and print it."""
    parser = argparse.ArgumentParser(description="The paper's objective against ours, on E7's jobs")
    parser.add_argument("experiment_dir", type=Path, help="runs/e7_milp_small")
    args = parser.parse_args(argv)
    runs = sorted(p.parent for p in args.experiment_dir.rglob("snapshot.json"))
    runs = [r for r in runs if (r / "report.json").is_file()]
    if not runs:
        print(f"error: no finished run in {args.experiment_dir}", file=sys.stderr)
        return 2
    with ProcessPoolExecutor(8) as pool:
        plans = [p for job in pool.map(plans_for, runs) for p in job]
    out = args.experiment_dir / "paper_formula.csv"
    fields = ["reputation", "compared_at", "formula", "jobs", "all_ok", "speedup"]
    with out.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, [*fields, "minus_paper", "ci_low", "ci_high"])
        writer.writeheader()
        writer.writerows(summarize(plans))
    print(out.read_text(encoding="utf-8"), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
