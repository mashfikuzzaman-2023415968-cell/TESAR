"""The ``fastest`` policy (spec Phase 6 rules: pulled forward, per-tile comparison)."""

from __future__ import annotations

import numpy as np

from mdc.common.config import load_config
from mdc.coordinator.job_builder import build_image_job_from_array
from mdc.coordinator.policies import make_policy
from mdc.coordinator.policies.base import SchedulingContext, WorkerView
from mdc.coordinator.policies.fastest import FastestPolicy

# 2 rows x 12 tiles of 64x64, r=1, iters=2.
IMAGE = np.zeros((128, 12 * 64), dtype=np.uint8)


def view(wid: str, ms: float = 10.0, free: int = 1, trusted: bool = False, **kw) -> WorkerView:  # type: ignore[no-untyped-def]
    return WorkerView(
        wid, wid, trusted, "phone", 1, free, bench_ms_per_unit=ms, bw_bytes_per_s=1e8, **kw
    )


def context(workers: list[WorkerView], *overrides: str) -> SchedulingContext:
    cfg = load_config(overrides=["chunking.max_chunk_tiles=8", *overrides])
    job = build_image_job_from_array(IMAGE, 64, 1, 2, 64)
    return SchedulingContext(job.ready_tasks(), workers, job, cfg, 0.0)


def policy(*overrides: str) -> FastestPolicy:
    return FastestPolicy(load_config(overrides=list(overrides)))


def test_registered_under_its_name() -> None:
    assert isinstance(
        make_policy(load_config(overrides=["scheduler.policy=fastest"])), FastestPolicy
    )


def test_fast_worker_wins_and_gets_a_bigger_chunk() -> None:
    fast, slow = view("fast", ms=10.0), view("slow", ms=40_000.0)
    ctx = context([fast, slow], "chunking.target_task_s=2.0")
    out = policy().assign(ctx)
    first = out[0]
    assert first.worker_id == "fast" and first.task_ids[0] == ctx.ready[0].task_id
    assert len(first.task_ids) == 8  # fast and stable: the maximum chunk
    slow_chunk = next(a for a in out if a.worker_id == "slow")
    assert len(slow_chunk.task_ids) < len(first.task_ids)


def test_compares_per_tile_not_per_chunk() -> None:
    """A worker offered a smaller chunk must not win just because its chunk is smaller."""
    big = view("big", ms=1000.0)  # gets a large chunk, cheaper per tile
    small = view("small", ms=1500.0, rtt_s=1.5)  # high RTT: tiny chunk, cheap in total
    ctx = context([big, small], "chunking.target_task_s=2.0")
    out = policy().assign(ctx)
    first = out[0]
    per_tile = {
        w.worker_id: ctx.predicted_s(ctx.contiguous_ready(ctx.ready[0], 8, set())[:n], w) / n
        for w, n in ((big, len(first.task_ids)), (small, 1))
    }
    assert first.worker_id == min(per_tile, key=lambda k: per_tile[k])


def test_predictions_and_queue_load_spread_the_work() -> None:
    a, b = view("a", free=2), view("b", free=2)
    out = policy().assign(context([a, b]))
    assert len(out) == 4
    assert [x.worker_id for x in out].count("a") == 2 and [x.worker_id for x in out].count("b") == 2
    assert all(x.predicted_s is not None and x.predicted_s > 0 for x in out)
    taken = [t for x in out for t in x.task_ids]
    assert len(taken) == len(set(taken))  # never the same tile twice


def test_local_worker_only_when_allowed() -> None:
    remote, local = view("remote", ms=1e5), view("local", ms=1.0, trusted=True)
    assert {x.worker_id for x in policy().assign(context([remote, local]))} >= {"local"}
    out = policy("scheduler.allow_local=false").assign(context([remote, local]))
    assert {x.worker_id for x in out} == {"remote"}


def test_blocked_tasks_are_skipped_and_no_capacity_means_nothing() -> None:
    w = view("w", ms=1e-6)
    ctx = context([w])
    ctx.blocked = {ctx.ready[0].task_id}
    out = policy().assign(ctx)
    assert all(ctx.ready[0].task_id not in a.task_ids for a in out)
    assert policy().assign(context([view("busy", free=0)])) == []


def test_fixed_chunking_when_adaptive_is_off() -> None:
    out = policy().assign(
        context([view("w", ms=1e-6)], "chunking.adaptive=false", "chunking.fixed_chunk_tiles=3")
    )
    assert len(out[0].task_ids) == 3
