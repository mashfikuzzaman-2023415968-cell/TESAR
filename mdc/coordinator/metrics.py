"""Run summary metrics: ``report.json`` (spec 11.3).

Phase 4 reports what exists so far: attempt counts by final status, timing,
traffic and per-worker task counts. Fields whose model arrives later are added
by that phase, never filled with placeholder values: RTT/bandwidth (Phase 6),
``rep_final``/``lambda_final`` (Phase 7), energy (Phase 8), replication
(Phase 9), verification (Phase 10).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any

from mdc.common.config import Config
from mdc.coordinator.dispatcher import TrafficCounters
from mdc.coordinator.estimators import Estimators
from mdc.coordinator.job import Job
from mdc.coordinator.registry import Registry
from mdc.tasks.base import compute_seconds

FINAL_STAGE = 3  # stage 3 always runs on the coordinator


def local_estimate_s(job: Job, local_ms_per_unit: dict[str, float], fallback: float) -> float:
    """Predicted time to run every schedulable task on the local device, one at a time."""
    return sum(
        compute_seconds(t.work_units, local_ms_per_unit.get(t.kind, fallback))
        for t in job.tasks.values()
        if t.stage < FINAL_STAGE
    )


def wasted_work_s(job: Job) -> float:
    """Compute time of attempts whose results were not used (excluding verification)."""
    total_ms = 0.0
    for attempt in job.attempts.values():
        if attempt.purpose == "verify" or attempt.status in {"ok", "late_accepted"}:
            continue
        if attempt.compute_ms is not None:
            total_ms += attempt.compute_ms
    return total_ms / 1000.0


def busy_seconds(job: Job) -> dict[str, tuple[float, float]]:
    """Per worker: (compute seconds, transfer seconds) of every answered attempt.

    Compute is the worker's clamped ``compute_ms``; transfer is the rest of the
    coordinator-measured round trip minus queueing.
    """
    out: dict[str, tuple[float, float]] = {}
    for a in job.attempts.values():
        if a.status not in {"ok", "late_accepted"} or a.compute_ms is None or a.sent_t is None:
            continue
        compute = a.compute_ms / 1000.0
        total = (a.result_t or a.sent_t) - a.sent_t
        transfer = max(0.0, total - compute - (a.queue_ms or 0.0) / 1000.0)
        c, t = out.get(a.worker_id, (0.0, 0.0))
        out[a.worker_id] = (c + compute, t + transfer)
    return out


@dataclass(frozen=True)
class RunTiming:
    """Measured makespan and the local-only estimate (for the speedup)."""

    makespan_s: float
    local_estimate_s: float


def build_report(
    job: Job,
    cfg: Config,
    registry: Registry,
    traffic: TrafficCounters,
    timing: RunTiming,
    outcome: dict[str, Any],
    seed: int,
    estimators: Estimators | None = None,
) -> dict[str, Any]:
    """All metrics of one run (keys per spec 11.3)."""
    makespan_s, local_estimate = timing.makespan_s, timing.local_estimate_s
    sent = [a for a in job.attempts.values() if a.purpose in {"primary", "replica"}]
    # Count from each attempt's *final* state, so nothing is counted twice.
    statuses = Counter(a.status for a in sent)
    chunk_sizes = [len(a.task_ids) for a in sent]
    busy = busy_seconds(job)
    per_worker: dict[str, Any] = {}
    for record in registry:
        compute_s, transfer_s = busy.get(record.worker_id, (0.0, 0.0))
        per_worker[record.name] = {
            "worker_id": record.worker_id,
            "trusted": record.trusted,
            "device_class": record.device_class,
            "tasks_ok": record.tiles_done,  # accepted task results (tiles and row stats)
            "attempts_ok": record.completed,
            "failed": record.failed,
            "wrong": record.wrong,
            "strikes": record.strikes,
            "state": record.state.value,
            "compute_s": round(compute_s, 4),
            "transfer_s": round(transfer_s, 4),
            "battery_end": record.battery.get("pct") if record.battery else None,
            "charging": record.battery.get("charging") if record.battery else None,
            "ms_per_unit": {k: e.value for k, e in record.speed.items()},
        }
        if estimators is not None:
            netest, reputation = estimators.netest, estimators.reputation
            # Phase 6: the network estimates at the end of the job
            per_worker[record.name]["avg_rtt_ms"] = round(netest.rtt(record.worker_id) * 1000, 3)
            per_worker[record.name]["bw_kbps"] = round(netest.bw(record.worker_id) * 8 / 1000, 1)
            # Phase 7: reliability at the end of the job
            per_worker[record.name]["rep_final"] = round(reputation.rep(record.worker_id), 4)
            per_worker[record.name]["lambda_final"] = reputation.failure_rate(record.worker_id)
    return {
        "job_id": job.job_id,
        "job_type": job.job_type,
        "policy": cfg.scheduler.policy,
        "alpha": cfg.scheduler.alpha,
        "kappa": cfg.scheduler.kappa,
        "adaptive_chunking": cfg.chunking.adaptive,
        "allow_local": cfg.scheduler.allow_local,
        "seed": seed,
        "image": job.image_path,
        "blur_iterations": job.params.get("blur_iterations"),
        "n_tiles": sum(1 for t in job.tasks.values() if t.stage == 1),
        "n_workers_remote": sum(1 for r in registry if not r.trusted),
        "makespan_s": round(makespan_s, 4),
        "local_estimate_s": round(local_estimate, 4),
        "speedup": round(local_estimate / makespan_s, 4) if makespan_s > 0 else None,
        "attempts_total": len(sent),
        "attempts_ok": statuses["ok"] + statuses["late_accepted"],  # results that were used
        "attempts_timeout": sum(1 for a in sent if a.timed_out),
        "attempts_lost": statuses["lost"],
        "attempts_error": statuses["error"] + statuses["rejected"],
        "attempts_late": statuses["late"] + statuses["late_accepted"],
        "attempts_cancelled": statuses["cancelled"],
        "wasted_work_s": round(wasted_work_s(job), 4),
        "wrong_results_reached_final": outcome.get("wrong_results_reached_final"),
        "output_correct": outcome.get("output_correct"),
        "differing_pixels": outcome.get("differing_pixels"),
        "messages_sent": traffic.messages_sent,
        "bytes_sent": traffic.bytes_sent,
        "bytes_received": traffic.bytes_received,
        "avg_chunk_tiles": round(sum(chunk_sizes) / len(chunk_sizes), 3) if chunk_sizes else None,
        "per_worker": per_worker,
    }
