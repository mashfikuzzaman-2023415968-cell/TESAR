"""Energy calibration: ``python -m mdc.cli calibrate-energy --runs DIR`` (spec Phase 12).

The energy model (Phase 8) predicts ``E = p_compute_w·compute_s + p_tx_w·transfer_s`` per
device class with rough placeholder constants. Real runs record, per worker in ``report.json``,
the measured energy (integrated battery current, ``energy_meas_j``), the idle baseline
(``idle_baseline_w``) and the measured busy times (``compute_s``: the worker's own compute time;
``transfer_s``: the rest of each round trip, measured by the coordinator). Per device class this
module fits::

    measured - idle_W·makespan ≈ p_compute·compute_s + p_tx·transfer_s

by non-negative least squares. With two unknowns NNLS is solved exactly by enumerating the
active sets: the unconstrained solution if both coefficients are ≥ 0, otherwise the best of the
two one-variable non-negative fits and (0, 0).

It prints suggestions only and never edits configuration: the team decides and records chosen
values in DECISIONS.md. Samples are skipped (and counted) when no energy was measured, the
device was charging at the end, or the worker is the trusted local worker (the laptop's battery
also powers the coordinator, so its drain says nothing about the worker). A class needs at least
:data:`MIN_SAMPLES` samples. Standard library only.
"""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MIN_SAMPLES = 2
REPORT_NAME = "report.json"
_SINGULAR_EPS = 1e-12


@dataclass(frozen=True)
class Sample:
    """One worker in one run: what the fit needs."""

    device_class: str
    compute_s: float
    transfer_s: float
    target_j: float  # measured - idle_W·makespan
    source: str  # "report path: worker name", for the printout


@dataclass
class Fit:
    """Suggested coefficients for one device class."""

    device_class: str
    n: int
    p_compute_w: float | None = None
    p_tx_w: float | None = None
    rms_j: float | None = None
    note: str = ""


@dataclass
class Collected:
    """Every usable sample, plus why the others were skipped."""

    samples: list[Sample] = field(default_factory=list)
    skipped: Counter[str] = field(default_factory=Counter)
    reports: int = 0
    no_idle: int = 0  # samples whose idle baseline was unknown (taken as 0 W)


def _number(value: Any) -> float | None:
    """A finite float, or None (bools and strings are not numbers here)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


def find_reports(runs: Path) -> list[Path]:
    """Every ``report.json`` under ``runs`` (or ``runs`` itself if it is one), sorted."""
    if runs.is_file():
        return [runs]
    return sorted(runs.rglob(REPORT_NAME))


def samples_from_report(report: Mapping[str, Any], source: str, into: Collected) -> None:
    """Add the usable workers of one report to ``into``."""
    makespan = _number(report.get("makespan_s"))
    workers = report.get("per_worker")
    if makespan is None or not isinstance(workers, Mapping):
        into.skipped["report without makespan_s/per_worker"] += 1
        return
    for name, w in workers.items():
        if not isinstance(w, Mapping):
            into.skipped["malformed worker entry"] += 1
            continue
        if w.get("trusted"):
            into.skipped["trusted local worker"] += 1
            continue
        measured = _number(w.get("energy_meas_j"))
        if measured is None:
            into.skipped["no measured energy"] += 1
            continue
        if w.get("charging"):
            into.skipped["charging"] += 1
            continue
        compute, transfer = _number(w.get("compute_s")), _number(w.get("transfer_s"))
        cls = w.get("device_class")
        if compute is None or transfer is None or not isinstance(cls, str):
            into.skipped["missing compute_s/transfer_s/device_class"] += 1
            continue
        idle = _number(w.get("idle_baseline_w"))
        if idle is None:
            into.no_idle += 1
            idle = 0.0
        into.samples.append(
            Sample(cls, compute, transfer, measured - idle * makespan, f"{source}: {name}")
        )


def collect(runs: Path) -> Collected:
    """Read every report under ``runs``; unreadable files are counted, never fatal."""
    out = Collected()
    for path in find_reports(runs):
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            out.skipped["unreadable report"] += 1
            continue
        if not isinstance(report, Mapping):
            out.skipped["unreadable report"] += 1
            continue
        out.reports += 1
        samples_from_report(report, str(path), out)
    return out


def _sse(rows: list[tuple[float, float, float]], a: float, b: float) -> float:
    return sum((y - a * x1 - b * x2) ** 2 for x1, x2, y in rows)


def _one_variable(xs: list[float], ys: list[float]) -> float:
    """Non-negative least squares for ``y ≈ c·x``: ``max(0, Σxy / Σx²)`` (0 if Σx² = 0)."""
    sxx = sum(x * x for x in xs)
    if sxx <= _SINGULAR_EPS:
        return 0.0
    return max(0.0, sum(x * y for x, y in zip(xs, ys, strict=True)) / sxx)


def nnls2(rows: Iterable[tuple[float, float, float]]) -> tuple[float, float]:
    """Exact NNLS for ``y ≈ a·x1 + b·x2`` with ``a, b ≥ 0``. ``rows`` are ``(x1, x2, y)``."""
    data = list(rows)
    x1 = [r[0] for r in data]
    x2 = [r[1] for r in data]
    y = [r[2] for r in data]
    s11 = sum(v * v for v in x1)
    s22 = sum(v * v for v in x2)
    s12 = sum(u * v for u, v in zip(x1, x2, strict=True))
    s1y = sum(u * v for u, v in zip(x1, y, strict=True))
    s2y = sum(u * v for u, v in zip(x2, y, strict=True))
    det = s11 * s22 - s12 * s12
    if det > _SINGULAR_EPS * max(1.0, s11 * s22):
        a = (s1y * s22 - s2y * s12) / det
        b = (s2y * s11 - s1y * s12) / det
        if a >= 0 and b >= 0:
            return a, b  # interior optimum: the constraints are inactive
    # A constraint is active (or the columns are collinear): the optimum lies on a face.
    candidates = [(_one_variable(x1, y), 0.0), (0.0, _one_variable(x2, y)), (0.0, 0.0)]
    return min(candidates, key=lambda ab: _sse(data, *ab))


def fit_classes(samples: Iterable[Sample]) -> list[Fit]:
    """One :class:`Fit` per device class, sorted by class name."""
    by_class: dict[str, list[Sample]] = defaultdict(list)
    for s in samples:
        by_class[s.device_class].append(s)
    fits = []
    for cls in sorted(by_class):
        group = by_class[cls]
        if len(group) < MIN_SAMPLES:
            fits.append(Fit(cls, len(group), note=f"not enough samples (need {MIN_SAMPLES})"))
            continue
        rows = [(s.compute_s, s.transfer_s, s.target_j) for s in group]
        a, b = nnls2(rows)
        rms = math.sqrt(_sse(rows, a, b) / len(rows))
        note = ""
        if a == 0.0 or b == 0.0:
            note = "a coefficient is at its bound 0: the data cannot separate compute from transfer"
        fits.append(Fit(cls, len(group), a, b, rms, note))
    return fits


def format_report(collected: Collected, fits: list[Fit], current: Mapping[str, float]) -> str:
    """The printout: per class the suggestion next to the current value, then the caveats."""
    lines = [
        f"Energy calibration from {collected.reports} report(s), "
        f"{len(collected.samples)} usable sample(s)"
    ]
    for reason, count in sorted(collected.skipped.items()):
        lines.append(f"  skipped {count}: {reason}")
    if collected.no_idle:
        lines.append(f"  {collected.no_idle} sample(s) without an idle baseline (taken as 0 W)")
    for fit in fits:
        lines.append(f"{fit.device_class} (n={fit.n}):")
        if fit.p_compute_w is None or fit.p_tx_w is None:
            lines.append(f"  {fit.note}")
            continue
        for key, value in (("p_compute_w", fit.p_compute_w), ("p_tx_w", fit.p_tx_w)):
            name = f"energy.{key}_{fit.device_class}"
            now = current.get(name)
            shown = f"{now:g}" if now is not None else "-"
            lines.append(f"  {name}: suggested {value:.3f} (current {shown})")
        lines.append(f"  RMS residual: {fit.rms_j:.3f} J")
        if fit.note:
            lines.append(f"  note: {fit.note}")
    if not fits:
        lines.append("No usable samples: runs need real batteries (unplugged) and measured energy.")
    lines.append(
        "Suggestions only: nothing was changed. Record the values you choose in DECISIONS.md."
    )
    return "\n".join(lines)


def calibrate(runs: Path, current: Mapping[str, float]) -> str:
    """Collect, fit and format (what the CLI prints)."""
    collected = collect(runs)
    return format_report(collected, fit_classes(collected.samples), current)
