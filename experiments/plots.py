"""Figures and ``summary.csv`` from an experiment's ``results.csv`` (spec Phase 13).

Every point is drawn as the mean over its repetitions with a 95 % confidence
interval from Student's t distribution: ``mean ± t(0.975, n-1) * s / sqrt(n)``.
The t distribution is used because the spread is estimated from few runs (n = 5).
With one run there is no spread to estimate, so no bar is drawn.

A *rate* (the share of runs with a correct output, E5) uses the Wilson interval
instead: when all runs agree their standard deviation is 0 and the t interval
would claim certainty after ten runs.

Runs that failed (no report) are left out of the means and counted in
``summary.csv``; for the correct-output rate they count as incorrect.

Speed-up is measured against the ``policy=local`` run of the same repetition when
there is one. The report's own estimate is only a fallback, and the axis says so.

Usage: ``python experiments/plots.py runs/e1_baselines`` (figures go to
``runs/e1_baselines/figures/`` as PNG and PDF).
"""

from __future__ import annotations

import argparse
import copy
import csv
import json
import math
import statistics
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")  # files only; must be chosen before pyplot is imported
import matplotlib.pyplot as plt
from scipy import stats

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mdc.coordinator.policies import milp_offline as milp  # noqa: E402

Row = dict[str, str]

# The dashboard's series colours (mdc/dashboard/static/app.js) and light-theme inks.
BLUE, ORANGE, GREEN, PINK, RED = "#0072B2", "#E69F00", "#009E73", "#CC79A7", "#D55E00"
SLATE, TEXT, MUTED, GRID = "#64748B", "#111827", "#566074", "#DFE4EC"
POLICIES = ["local", "round_robin", "fastest", "most_reliable", "tesar"]
# One colour and marker per policy in every figure; the marker survives greyscale printing.
POLICY_STYLE = {
    "local": (SLATE, "s"),
    "round_robin": (ORANGE, "^"),
    "fastest": (GREEN, "D"),
    "most_reliable": (PINK, "v"),
    "tesar": (BLUE, "o"),
}
FAILURES = [
    ("attempts_timeout", "timed out", BLUE, ""),
    ("attempts_lost", "connection lost", ORANGE, "///"),
    ("attempts_error", "error reported", RED, "..."),
]
SUMMARY_METRICS = [
    "makespan_s",
    "speedup_measured",
    "speedup",
    "attempts_total",
    "failed_attempts",
    "failed_fraction",
    "attempts_timeout",
    "attempts_lost",
    "attempts_error",
    "attempts_cancelled",
    "wasted_work_s",
    "unused_attempt_s",
    "replicas",
    "verifications",
    "verification_overhead_pct",
    "quarantined",
    "detection_latency_s",
    "wrong_results_reached_final",
    "messages_sent",
    "bytes_sent",
    "avg_chunk_tiles",
]
CONFIDENCE = 0.95
E7_TASKS = 24  # spec: the first 24 tiles of each snapshot
E7_TIME_LIMIT_S = 20.0


class PlotError(ValueError):
    """The experiment directory has nothing usable to plot."""


@dataclass(frozen=True)
class Estimate:
    """A mean (or rate) with its interval. ``low``/``high`` are ``None`` without one."""

    mean: float
    low: float | None
    high: float | None
    n: int

    @property
    def yerr(self) -> tuple[float, float]:
        """Distances below and above the mean, as matplotlib wants them (0 = no bar)."""
        if self.low is None or self.high is None:
            return 0.0, 0.0
        return self.mean - self.low, self.high - self.mean


# ------------------------------------------------------------ statistics


def mean_ci(values: Sequence[float]) -> Estimate:
    """Mean ± t(0.975, n-1)·s/√n; no interval for a single value."""
    if not values:
        raise PlotError("no value to average")
    n, mean = len(values), statistics.fmean(values)
    if n == 1:
        return Estimate(mean, None, None, 1)
    t = float(stats.t.ppf((1 + CONFIDENCE) / 2, n - 1))
    half = t * statistics.stdev(values) / math.sqrt(n)
    return Estimate(mean, mean - half, mean + half, n)


def wilson(successes: int, n: int) -> Estimate:
    """Share of successes with its 95 % Wilson score interval."""
    if n < 1:
        raise PlotError("no run to count")
    z = float(stats.norm.ppf((1 + CONFIDENCE) / 2))
    p = successes / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    # min/max: at 0 or n successes the bound equals p and rounding may cross it
    return Estimate(p, min(p, max(0.0, centre - half)), max(p, min(1.0, centre + half)), n)


# ------------------------------------------------------------ data


def load_rows(exp_dir: Path) -> list[Row]:
    """All rows of ``results.csv``."""
    try:
        with (exp_dir / "results.csv").open(newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
    except OSError as exc:
        raise PlotError(f"cannot read results: {exc}") from exc
    if not any(r["status"] == "ok" for r in rows):
        raise PlotError(f"{exp_dir}: no finished run in results.csv")
    return rows


def values_of(row: Row, metric: str) -> list[float]:
    """The metric's values in one finished run (a list metric may give none or several)."""
    if row["status"] != "ok":
        return []
    if metric in {"failed_attempts", "failed_fraction"}:
        failed = sum(float(row[k]) for k, *_ in FAILURES)
        total = float(row["attempts_total"])
        if metric == "failed_attempts":
            return [failed]
        return [failed / total] if total > 0 else []
    text = row.get(metric, "")
    if text == "":
        return []
    if text.startswith("["):
        return [float(v) for v in json.loads(text)]
    return [float(text)]


def estimate(rows: Iterable[Row], metric: str) -> Estimate | None:
    """Mean and interval of a metric over finished runs, ``None`` without any value."""
    values = [v for row in rows for v in values_of(row, metric)]
    return mean_ci(values) if values else None


def matrix_rows(rows: Iterable[Row], **params: str) -> list[Row]:
    """Matrix rows (not the baseline) whose columns equal ``params`` (``__`` = ``.``)."""
    wanted = {k.replace("__", "."): v for k, v in params.items()}
    return [r for r in rows if r["kind"] == "matrix" and all(r[k] == v for k, v in wanted.items())]


def levels(rows: Iterable[Row], column: str) -> list[str]:
    """Distinct numeric values of a column, ascending."""
    return sorted({r[column] for r in rows if r["kind"] == "matrix"}, key=float)


def correct_rate(rows: Sequence[Row]) -> Estimate:
    """Share of runs with a correct output; a failed run is not correct."""
    return wilson(
        sum(r["status"] == "ok" and r["output_correct"] == "True" for r in rows), len(rows)
    )


def speedup_metric(rows: Sequence[Row]) -> tuple[str, str]:
    """(column, axis label): the measured speed-up if every finished run has one."""
    done = [r for r in rows if r["status"] == "ok" and r["kind"] == "matrix"]
    if done and all(r.get("speedup_measured") for r in done):
        return "speedup_measured", "measured speed-up over local execution (ratio)"
    return "speedup", "estimated speed-up over local execution (ratio)"


def write_summary(exp_dir: Path, rows: Sequence[Row]) -> Path:
    """``summary.csv``: one line per point and metric with mean, interval and run counts."""
    path = exp_dir / "summary.csv"
    points = list(dict.fromkeys(r["point_id"] for r in rows))
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(
            ["point_id", "metric", "mean", "ci95_low", "ci95_high", "n_values", "runs", "failed"]
        )
        for point in points:
            own = [r for r in rows if r["point_id"] == point]
            failed = sum(r["status"] != "ok" for r in own)
            lines: list[tuple[str, Estimate | None]] = [
                (m, estimate(own, m)) for m in SUMMARY_METRICS
            ]
            lines.append(("output_correct_rate", correct_rate(own)))
            for metric, est in lines:
                if est is not None:
                    numbers = [
                        "" if v is None else f"{v:.6g}" for v in (est.mean, est.low, est.high)
                    ]
                    writer.writerow([point, metric, *numbers, est.n, len(own), failed])
    return path


# ------------------------------------------------------------ drawing helpers


def _style() -> None:
    plt.rcParams.update(
        {
            "font.size": 10,
            "text.color": TEXT,
            "axes.labelcolor": TEXT,
            "axes.edgecolor": MUTED,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.titlesize": 11,
            "axes.titlelocation": "left",
            "axes.grid": True,
            "axes.grid.axis": "y",
            "axes.axisbelow": True,
            "grid.color": GRID,
            "grid.linewidth": 0.8,
            "xtick.color": MUTED,
            "ytick.color": MUTED,
            "legend.frameon": False,
            "hatch.linewidth": 0.6,
            "savefig.dpi": 200,
            "pdf.fonttype": 42,
        }
    )


def _save(fig: Any, fig_dir: Path, name: str) -> list[Path]:
    fig_dir.mkdir(parents=True, exist_ok=True)
    paths = [fig_dir / f"{name}.png", fig_dir / f"{name}.pdf"]
    for path in paths:
        # No creation date: the same data gives the same PDF bytes.
        fig.savefig(
            path,
            bbox_inches="tight",
            metadata={"CreationDate": None} if path.suffix == ".pdf" else None,
        )
    plt.close(fig)
    return paths


def _line(
    ax: Any, xs: Sequence[float], ests: Sequence[Estimate | None], color: str, **kwargs: Any
) -> Any:
    """A line with interval bars; points without data are left out."""
    pairs = [(x, e) for x, e in zip(xs, ests, strict=True) if e is not None]
    return ax.errorbar(
        [x for x, _ in pairs],
        [e.mean for _, e in pairs],
        yerr=list(zip(*(e.yerr for _, e in pairs), strict=True)) if pairs else None,
        color=color,
        linewidth=2,
        markersize=7,
        capsize=4,
        elinewidth=1.2,
        markeredgecolor="white",
        **kwargs,
    )


def _spread_labels(ax: Any, labels: Sequence[tuple[float, float, str]], dx: float) -> None:
    """Label points that lie close together: beside them, at least 14 pt apart, with a
    thin line from each label to its point."""
    scale = 72.0 / ax.figure.dpi  # pixels to points
    placed = -math.inf
    for x, y, text in sorted(labels, key=lambda item: item[1]):
        own = float(ax.transData.transform((x, y))[1]) * scale
        placed = max(own + 6, placed + 14)
        ax.annotate(
            text,
            (x, y),
            xytext=(dx, placed - own),
            textcoords="offset points",
            fontsize=9,
            ha="left" if dx > 0 else "right",
            va="center",
            arrowprops={"arrowstyle": "-", "color": MUTED, "linewidth": 0.6},
        )


def _runs_note(rows: Sequence[Row]) -> str:
    """``mean ± 95 % CI, n = 5 runs per point`` plus the number of failed runs."""
    own = [r for r in rows if r["kind"] == "matrix"]
    counts = sorted({sum(r["point_id"] == p for r in own) for p in {r["point_id"] for r in own}})
    n = str(counts[0]) if len(counts) == 1 else f"{counts[0]}-{counts[-1]}"
    failed = sum(r["status"] != "ok" for r in own)
    return f"n = {n} runs per point, bars: 95 % CI" + (f", {failed} failed runs" if failed else "")


# ------------------------------------------------------------ E1 to E5


def plot_e1(rows: Sequence[Row], fig_dir: Path) -> list[Path]:
    """Makespan per policy, and failed attempts per policy by kind."""
    present = [p for p in POLICIES if matrix_rows(rows, scheduler__policy=p)]
    groups = {p: matrix_rows(rows, scheduler__policy=p) for p in present}
    fig, ax = plt.subplots(figsize=(6.4, 3.8))
    for i, policy in enumerate(present):
        est = estimate(groups[policy], "makespan_s")
        if est is None:
            continue
        low, high = est.yerr
        ax.bar(i, est.mean, width=0.55, color=POLICY_STYLE[policy][0])
        ax.errorbar(i, est.mean, yerr=[[low], [high]], color=TEXT, capsize=4, elinewidth=1.2)
        ax.annotate(
            f"{est.mean:.1f}",
            (i, est.mean + high),
            xytext=(0, 5),
            textcoords="offset points",
            ha="center",
        )
    ax.set_xticks(range(len(present)), present)
    ax.set_ylim(0, ax.get_ylim()[1] * 1.08)  # room for the label on the tallest bar
    ax.set_ylabel("makespan (s)")
    ax.set_xlabel("scheduling policy")
    ax.set_title(f"E1: job time by policy ({_runs_note(rows)})")
    paths = _save(fig, fig_dir, "e1_makespan_by_policy")

    fig, ax = plt.subplots(figsize=(6.4, 3.8))
    bottoms = [0.0] * len(present)
    for metric, label, color, hatch in FAILURES:
        means = [e.mean if (e := estimate(groups[p], metric)) else 0.0 for p in present]
        ax.bar(
            range(len(present)),
            means,
            bottom=bottoms,
            width=0.55,
            color=color,
            hatch=hatch,
            edgecolor="white",
            label=label,
        )
        bottoms = [b + m for b, m in zip(bottoms, means, strict=True)]
    for i, policy in enumerate(present):
        total = estimate(groups[policy], "failed_attempts")
        if total is not None:
            low, high = total.yerr
            ax.errorbar(i, total.mean, yerr=[[low], [high]], color=TEXT, capsize=4, elinewidth=1.2)
    ax.set_ylim(bottom=0)
    ax.set_xticks(range(len(present)), present)
    ax.set_ylabel("failed attempts per job")
    ax.set_xlabel("scheduling policy")
    ax.set_title(f"E1: failed attempts by policy ({_runs_note(rows)}, on the total)")
    ax.legend()
    return paths + _save(fig, fig_dir, "e1_failures_by_policy")


def plot_e2(rows: Sequence[Row], fig_dir: Path) -> list[Path]:
    """The alpha sweep: speed-up against failed attempts, and the Pareto view."""
    alphas = levels(rows, "scheduler.alpha")
    xs = [float(a) for a in alphas]
    metric, label = speedup_metric(rows)
    variants = [
        (value, title)
        for value, title in (("false", "without replication"), ("true", "with replication"))
        if matrix_rows(rows, scheduler__replication=value)
    ]
    fig, axes = plt.subplots(
        1, len(variants), figsize=(4.9 * len(variants), 3.9), squeeze=False, sharey=True
    )
    right_axes = []
    for ax, (value, title) in zip(axes[0], variants, strict=True):
        groups = [
            matrix_rows(rows, scheduler__replication=value, scheduler__alpha=a) for a in alphas
        ]
        right = ax.twinx()  # the spec asks for both measures over alpha in one figure
        right.grid(False)
        right.spines["right"].set_visible(True)
        a = _line(ax, xs, [estimate(g, metric) for g in groups], BLUE, marker="o")
        b = _line(
            right,
            xs,
            [estimate(g, "failed_attempts") for g in groups],
            RED,
            marker="s",
            linestyle="--",
        )
        ax.set_title(title)
        ax.set_xlabel(r"$\alpha$  (0 = pure reliability, 1 = pure speed)")
        ax.set_xticks(xs)
        ax.legend([a, b], ["speed-up (left)", "failed attempts (right)"], fontsize=9)
        right_axes.append(right)
    top = max(ax.get_ylim()[1] for ax in right_axes)
    for right in right_axes:  # same right scale in both panels, or they cannot be compared
        right.set_ylim(0, top * 1.25)
    axes[0][0].set_ylim(0, axes[0][0].get_ylim()[1] * 1.25)
    axes[0][0].set_ylabel(label, color=BLUE)
    right_axes[-1].set_ylabel("failed attempts per job", color=RED)
    fig.suptitle(f"E2: speed against reliability ({_runs_note(rows)})", x=0.02, ha="left")
    fig.tight_layout()
    paths = _save(fig, fig_dir, "e2_tradeoff_curve")

    fig, ax = plt.subplots(figsize=(6.4, 4.6))
    ax.grid(True, axis="both")
    for (value, title), color, marker in zip(variants, (BLUE, ORANGE), ("o", "s"), strict=False):
        labels: list[tuple[float, float, str]] = []
        for i, alpha in enumerate(alphas):
            group = matrix_rows(rows, scheduler__replication=value, scheduler__alpha=alpha)
            speed, failed = estimate(group, metric), estimate(group, "failed_fraction")
            if speed is None or failed is None:
                continue
            low, high = failed.yerr
            ax.errorbar(
                1 - failed.mean,
                speed.mean,
                xerr=[[high], [low]],  # 1 - x swaps the two sides
                yerr=[[speed.yerr[0]], [speed.yerr[1]]],
                color=color,
                marker=marker,
                markersize=9,
                markeredgecolor="white",
                elinewidth=0.8,
                capsize=2,
                linestyle="none",
                label=title if i == 0 else None,
            )
            labels.append((1 - failed.mean, speed.mean, f"$\\alpha$={float(alpha):g}"))
        _spread_labels(ax, labels, 26 if value == "true" else -26)
    ax.set_xlabel("attempts that did not fail (1 - failed / all attempts)")
    ax.set_ylabel(label)
    ax.set_title(f"E2: better is up and to the right ({_runs_note(rows)})")
    ax.legend()
    return paths + _save(fig, fig_dir, "e2_pareto")


def plot_e3(rows: Sequence[Row], fig_dir: Path) -> list[Path]:
    """Makespan and unused attempt time against the drop probability, one line per policy."""
    column = "cluster.drop-prob"
    probs = levels(rows, column)
    paths: list[Path] = []
    for metric, label, name in (
        ("makespan_s", "makespan (s)", "e3_makespan_vs_failures"),
        ("unused_attempt_s", "device time on unused attempts (s)", "e3_wasted_vs_failures"),
    ):
        fig, ax = plt.subplots(figsize=(6.4, 4.0))
        shown = [p for p in POLICIES if matrix_rows(rows, scheduler__policy=p)]
        for i, policy in enumerate(shown):
            shift = (i - (len(shown) - 1) / 2) * 0.006  # side by side, so the bars stay readable
            groups = [
                [r for r in matrix_rows(rows, scheduler__policy=policy) if r[column] == p]
                for p in probs
            ]
            color, marker = POLICY_STYLE[policy]
            _line(
                ax,
                [float(p) + shift for p in probs],
                [estimate(g, metric) for g in groups],
                color,
                marker=marker,
                label=policy,
            )
        ax.set_ylim(bottom=0)
        ax.set_xticks([float(p) for p in probs])
        ax.set_xlabel("probability that a remote worker silently drops a task")
        ax.set_ylabel(label)
        ax.set_title(f"E3: growing failure rate ({_runs_note(rows)})")
        ax.legend()
        paths += _save(fig, fig_dir, name)
    return paths


def plot_e4(rows: Sequence[Row], fig_dir: Path) -> list[Path]:
    """Adaptive against fixed one-tile chunks over the added network delay."""
    column = "cluster.net-delay-ms"
    delays = levels(rows, column)
    fig, axes = plt.subplots(1, 2, figsize=(9.6, 3.9))
    for ax, metric, label in (
        (axes[0], "makespan_s", "makespan (s)"),
        (axes[1], "messages_sent", "messages sent by the coordinator"),
    ):
        for value, name, color, marker in (
            ("true", "adaptive chunks", BLUE, "o"),
            ("false", "fixed: 1 tile", ORANGE, "s"),
        ):
            groups = [
                [r for r in matrix_rows(rows, chunking__adaptive=value) if r[column] == d]
                for d in delays
            ]
            _line(
                ax,
                [float(d) for d in delays],
                [estimate(g, metric) for g in groups],
                color,
                marker=marker,
                label=name,
            )
        ax.set_ylim(bottom=0)
        ax.set_xticks([float(d) for d in delays])
        ax.set_xlabel("added network delay (ms)")
        ax.set_ylabel(label)
        ax.legend()
    fig.suptitle(f"E4: adaptive chunking ({_runs_note(rows)})", x=0.02, ha="left")
    fig.tight_layout()
    return _save(fig, fig_dir, "e4_chunking")


def plot_e5(rows: Sequence[Row], fig_dir: Path) -> list[Path]:
    """Correct-output rate, detection latency and overhead against ``base_prob``."""
    column = "verification.base_prob"
    probs = levels(rows, column)
    xs = [float(p) for p in probs]
    groups = [[r for r in matrix_rows(rows) if r[column] == p] for p in probs]
    fig, axes = plt.subplots(1, 3, figsize=(12.6, 3.9))
    _line(axes[0], xs, [correct_rate(g) for g in groups], BLUE, marker="o")
    axes[0].set_ylabel("share of jobs with a correct output")
    axes[0].set_title("Correct output (95 % Wilson interval)")
    axes[0].set_ylim(0, 1.05)
    latencies = [estimate(g, "detection_latency_s") for g in groups]
    _line(axes[1], xs, latencies, BLUE, marker="o")
    top = max((e.high if e.high is not None else e.mean for e in latencies if e), default=1.0)
    for x, est in zip(xs, latencies, strict=True):  # few detections = little evidence: say so
        axes[1].annotate(f"{est.n if est else 0}", (x, top * 1.12), ha="center", color=MUTED)
    axes[1].set_ylim(0, top * 1.25)
    axes[1].set_ylabel("first wrong result to quarantine (s)")
    axes[1].set_title("Detection latency (top: number caught)")
    _line(axes[2], xs, [estimate(g, "verification_overhead_pct") for g in groups], BLUE, marker="o")
    axes[2].set_ylim(bottom=0)
    axes[2].set_ylabel("share of compute time spent checking (%)")
    axes[2].set_title("Verification overhead")
    for ax in axes:
        ax.set_xlabel("verification.base_prob")
        ax.set_xticks(xs, [f"{x:g}" for x in xs], fontsize=8, rotation=45)
    fig.suptitle(f"E5: malicious workers ({_runs_note(rows)})", x=0.02, ha="left")
    fig.tight_layout()
    return _save(fig, fig_dir, "e5_verification")


# ------------------------------------------------------------ E7


@dataclass(frozen=True)
class Gap:
    """Greedy against the MILP on one snapshot, for one objective and reputation state."""

    run: str
    alpha: float
    speed_ref: str  # "per_task" or "total" (see milp_offline)
    reputation: str  # "job start" or "learned"
    gap_pct: float
    optimal: bool


def with_learned_reputation(snapshot: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    """The same snapshot with each remote worker's ``rep`` and ``λ`` from the end of the run."""
    out = copy.deepcopy(snapshot)
    for worker in out["workers"]:
        final = report["per_worker"].get(worker["name"])
        if final and not worker.get("trusted"):
            worker["rep"], worker["lambda"] = final["rep_final"], final["lambda_final"]
    return out


def solve_gap(snapshot: dict[str, Any], speed_ref: str, pulp: Any) -> tuple[float, float, bool]:
    """(alpha, gap in percent, solved to optimality) with the run's own alpha and kappa."""
    inst = milp.load_instance(snapshot, max_tasks=E7_TASKS, speed_ref=speed_ref)
    greedy = milp.score(inst, milp.greedy_assignment(inst)).objective
    assignment, status = milp.solve_milp(inst, pulp, E7_TIME_LIMIT_S)
    best = milp.score(inst, assignment).objective
    # The solver stops within a small tolerance, so "slightly below 0" means equal.
    gap = max(0.0, (greedy - best) / best * 100) if best > 0 else 0.0
    return inst.alpha, gap, status == milp.OPTIMAL


def collect_gaps(exp_dir: Path, rows: Sequence[Row]) -> list[Gap]:
    """Solve every finished run's snapshot: two objectives, two reputation states."""
    pulp = milp.import_pulp()
    if pulp is None:
        raise PlotError("E7 needs pulp and highspy (requirements.txt)")
    gaps: list[Gap] = []
    for row in rows:
        if row["status"] != "ok" or row["kind"] != "matrix":
            continue
        run_dir = exp_dir / row["point_id"] / f"rep{row['rep']}"
        start = json.loads((run_dir / "snapshot.json").read_text(encoding="utf-8"))
        report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
        states = {"job start": start, "learned": with_learned_reputation(start, report)}
        for reputation, snapshot in states.items():
            for speed_ref in ("per_task", "total"):
                alpha, gap, optimal = solve_gap(snapshot, speed_ref, pulp)
                run = f"{row['point_id']}/rep{row['rep']}"
                gaps.append(Gap(run, alpha, speed_ref, reputation, gap, optimal))
    return gaps


def write_gaps(exp_dir: Path, gaps: Sequence[Gap]) -> None:
    """``gaps.csv``: every solved instance."""
    with (exp_dir / "gaps.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["run", "alpha", "speed_ref", "reputation", "gap_pct", "optimal"])
        for g in gaps:
            writer.writerow(
                [g.run, g.alpha, g.speed_ref, g.reputation, f"{g.gap_pct:.4f}", g.optimal]
            )


def plot_gaps(gaps: Sequence[Gap], fig_dir: Path) -> list[Path]:
    """Box plots of the gap per alpha. Solves stopped by the time limit are not drawn."""
    solved = [g for g in gaps if g.optimal]
    if not solved:
        raise PlotError("no instance was solved to optimality")
    alphas = sorted({g.alpha for g in solved})
    fig, axes = plt.subplots(1, 2, figsize=(10.4, 4.0))
    for ax, speed_ref, title in (
        (axes[0], "per_task", "speed per task, as the online cost (main)"),
        (axes[1], "total", "speed over total local time (spec formula)"),
    ):
        handles = []
        for shift, reputation, color, hatch in (
            (-0.2, "job start", ORANGE, "///"),
            (0.2, "learned", BLUE, ""),
        ):
            data = [
                [
                    g.gap_pct
                    for g in solved
                    if (g.alpha, g.speed_ref, g.reputation) == (a, speed_ref, reputation)
                ]
                for a in alphas
            ]
            box = ax.boxplot(
                data,
                positions=[i + shift for i in range(len(alphas))],
                widths=0.32,
                patch_artist=True,
                manage_ticks=False,
                boxprops={"facecolor": color, "edgecolor": TEXT, "hatch": hatch, "linewidth": 0.8},
                medianprops={"color": TEXT, "linewidth": 1.6},
                flierprops={"marker": "o", "markersize": 4},
            )
            handles.append(box["boxes"][0])
        ax.set_xticks(range(len(alphas)), [f"{a:g}" for a in alphas])
        ax.set_ylim(bottom=0)
        ax.set_xlabel(r"$\alpha$")
        ax.set_ylabel("greedy above the optimum (%)")
        ax.set_title(title)
        ax.legend(handles, ["reputation at job start", "reputation learned in the run"], fontsize=9)
    unsolved = len(gaps) - len(solved)
    note = f"{len({g.run for g in gaps})} jobs, first {E7_TASKS} tiles; the scales differ"
    note += f", {unsolved} left out at the time limit" if unsolved else ""
    fig.suptitle(f"E7: greedy TESAR against the MILP optimum ({note})", x=0.02, ha="left")
    fig.tight_layout()
    return _save(fig, fig_dir, "e7_milp_gap")


# ------------------------------------------------------------ entry point

PLOTS: dict[str, Callable[[Sequence[Row], Path], list[Path]]] = {
    "e1": plot_e1,
    "e2": plot_e2,
    "e3": plot_e3,
    "e4": plot_e4,
    "e5": plot_e5,
}


def make_plots(exp_dir: Path) -> list[Path]:
    """Write ``summary.csv`` and the experiment's figures; returns the files written."""
    rows = load_rows(exp_dir)
    _style()
    written = [write_summary(exp_dir, rows)]
    kind = rows[0]["experiment"].partition("_")[0]
    fig_dir = exp_dir / "figures"
    if kind == "e7":
        gaps = collect_gaps(exp_dir, rows)
        write_gaps(exp_dir, gaps)
        return [*written, exp_dir / "gaps.csv", *plot_gaps(gaps, fig_dir)]
    if kind in PLOTS:
        return written + PLOTS[kind](rows, fig_dir)
    print(f"no figures are defined for {rows[0]['experiment']}: summary.csv only")
    return written


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description="Plot one experiment (see docs/EXPERIMENTS.md)")
    parser.add_argument("experiment_dir", type=Path, help="runs/<experiment>")
    args = parser.parse_args(argv)
    try:
        written = make_plots(args.experiment_dir)
    except (PlotError, milp.MilpError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for path in written:
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
