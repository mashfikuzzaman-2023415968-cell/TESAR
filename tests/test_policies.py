"""Phase 9 policies: ``most_reliable``, ``tesar`` (+ replication) and the offline MILP.

Hand-built contexts (no networking) check each rule of spec Phase 9; the
``Harness`` (registry + dispatcher + fake channels) checks the wiring: the
scheduler's eligibility filters and re-checks, ``attempt_sent.cost`` and
``purpose``, the ``REPLICA`` line, and the report fields. MILP tests need
``pulp`` and skip with the reason "pulp not installed" without it.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest

from mdc.common.config import load_config
from mdc.coordinator.metrics import RunTiming, build_report
from mdc.coordinator.policies import POLICIES, make_policy
from mdc.coordinator.policies import milp_offline as milp
from mdc.coordinator.policies.base import Assignment, SchedulingContext, WorkerView
from mdc.coordinator.policies.fastest import FastestPolicy
from mdc.coordinator.policies.most_reliable import MostReliablePolicy
from mdc.coordinator.policies.tesar import TesarPolicy, combined_reliability, tesar_cost
from mdc.coordinator.registry import WorkerState
from mdc.coordinator.scheduler import Scheduler
from tests.test_energy import _harness, _sent_to
from tests.test_policy_fastest import context, view

ONE_TILE = ("chunking.adaptive=false", "chunking.fixed_chunk_tiles=1")
NO_REPLICAS = ("scheduler.replication=false",)
PULP = milp.import_pulp()
needs_pulp = pytest.mark.skipif(PULP is None, reason="pulp not installed")


def tesar(*overrides: str) -> TesarPolicy:
    return TesarPolicy(load_config(overrides=list(overrides)))


def most_reliable(*overrides: str) -> MostReliablePolicy:
    return MostReliablePolicy(load_config(overrides=list(overrides)))


def fastest(*overrides: str) -> FastestPolicy:
    return FastestPolicy(load_config(overrides=list(overrides)))


def first(out: list[Assignment]) -> Assignment:
    return out[0]


def by_purpose(out: list[Assignment], purpose: str) -> list[Assignment]:
    return [a for a in out if a.purpose == purpose]


# ------------------------------------------------------------- registry


def test_policies_registered_under_their_names() -> None:
    assert {"fastest", "local", "most_reliable", "round_robin", "tesar"} <= set(POLICIES)
    for name, cls in (("tesar", TesarPolicy), ("most_reliable", MostReliablePolicy)):
        assert isinstance(make_policy(load_config(overrides=[f"scheduler.policy={name}"])), cls)


# ------------------------------------------------- choice: speed vs reliability


def _fast_and_reliable() -> list[WorkerView]:
    return [view("fast", ms=10.0, rep=0.3), view("safe", ms=200.0, rep=0.95)]


def test_most_reliable_and_fastest_disagree_when_they_should() -> None:
    assert first(most_reliable().assign(context(_fast_and_reliable()))).worker_id == "safe"
    assert first(fastest().assign(context(_fast_and_reliable()))).worker_id == "fast"


def test_tesar_alpha_one_is_fastest_and_alpha_zero_is_most_reliable() -> None:
    """With fixed 1-tile chunks the extremes reproduce the single-criterion policies."""
    for alpha, other in (("1.0", fastest), ("0.0", most_reliable)):
        ctx_t = context(_fast_and_reliable(), *ONE_TILE)
        ctx_o = context(_fast_and_reliable(), *ONE_TILE)
        got = tesar(f"scheduler.alpha={alpha}", *NO_REPLICAS, *ONE_TILE).assign(ctx_t)
        want = other(*ONE_TILE).assign(ctx_o)
        assert [(a.task_ids, a.worker_id) for a in got] == [
            (a.task_ids, a.worker_id) for a in want
        ], alpha


def test_tesar_alpha_half_picks_the_balanced_device() -> None:
    """Fast-but-flaky and safe-but-slow both lose to a device that is good at both."""
    workers = [
        view("flaky", ms=10.0, rep=0.2),
        view("middle", ms=40.0, rep=0.9),
        view("slow", ms=4000.0, rep=0.99),
    ]
    out = tesar("scheduler.alpha=0.5", "scheduler.kappa=1", *NO_REPLICAS, *ONE_TILE).assign(
        context(workers, *ONE_TILE)
    )
    assert first(out).worker_id == "middle"
    # The extremes go the other way on the same devices.
    for alpha, winner in (("1.0", "flaky"), ("0.0", "slow")):
        p = tesar(f"scheduler.alpha={alpha}", *NO_REPLICAS, *ONE_TILE)
        fresh = [view(w.worker_id, ms=w.bench_ms_per_unit, rep=w.rep) for w in workers]
        assert first(p.assign(context(fresh, *ONE_TILE))).worker_id == winner


def test_tesar_cost_recorded_on_every_assignment() -> None:
    out = tesar().assign(context([view("a"), view("b", ms=20.0)]))
    assert out and all(a.cost is not None and math.isfinite(a.cost) for a in out)


def test_most_reliable_ties_broken_by_predicted_time_then_id() -> None:
    slow, quick = view("a_slow", ms=50.0, rep=0.8), view("b_quick", ms=10.0, rep=0.8)
    assert first(most_reliable(*ONE_TILE).assign(context([slow, quick], *ONE_TILE))).worker_id == (
        "b_quick"
    )
    twin_b, twin_a = view("b", rep=0.8), view("a", rep=0.8)
    assert first(
        most_reliable(*ONE_TILE).assign(context([twin_b, twin_a], *ONE_TILE))
    ).worker_id == ("a")


def test_failure_rate_lowers_reliability_with_time() -> None:
    """λ makes a long prediction less reliable, so most_reliable prefers the quick device."""
    long_ = view("long", ms=5000.0, rep=0.9, failure_rate_per_s=5.0)
    short = view("short", ms=10.0, rep=0.85, failure_rate_per_s=5.0)
    assert first(most_reliable(*ONE_TILE).assign(context([long_, short], *ONE_TILE))).worker_id == (
        "short"
    )


# ------------------------------------------------------------- energy


def _broke(wid: str, **kw: Any) -> WorkerView:
    return view(wid, energy_headroom_j=0.0, p_compute_w=5.0, p_tx_w=1.0, **kw)


def test_unaffordable_device_never_chosen_even_if_best() -> None:
    best, ok = _broke("best", ms=1.0, rep=0.99), view("ok", ms=50.0, rep=0.5)
    for policy in (tesar(*NO_REPLICAS), most_reliable(), tesar()):
        out = policy.assign(context([best, ok]))
        assert out and {a.worker_id for a in out} == {"ok"}, policy.name


def test_replicas_never_on_unaffordable_devices() -> None:
    primary = view("p", ms=10.0, rep=0.5, free=4)
    out = tesar().assign(context([primary, _broke("x", rep=0.99), view("y", rep=0.6)]))
    assert by_purpose(out, "replica") and "x" not in {a.worker_id for a in out}


def test_round_headroom_shared_between_primaries_and_replicas() -> None:
    """A device that can afford one chunk gets one, primary or replica, never two."""
    ctx = context([view("p", rep=0.5, free=4)])
    one = ctx.energy_j((ctx.ready[0].task_id,), view("q", p_compute_w=5.0, p_tx_w=1.0))
    tight = view("q", rep=0.6, free=4, p_compute_w=5.0, p_tx_w=1.0, energy_headroom_j=one * 1.5)
    out = tesar(*ONE_TILE).assign(context([view("p", rep=0.5, free=4), tight], *ONE_TILE))
    assert len([a for a in out if a.worker_id == "q"]) == 1


# --------------------------------------------------------- replication


def test_replication_adds_copies_in_cost_order_until_target() -> None:
    # alpha 0.9: the fast primary wins although it is the least reliable.
    workers = [
        view("p", ms=1.0, rep=0.5),
        view("r_good", ms=100.0, rep=0.85),
        view("r_ok", ms=100.0, rep=0.6),
    ]
    out = tesar("scheduler.alpha=0.9", *ONE_TILE).assign(context(workers, *ONE_TILE))
    primary, replicas = by_purpose(out, "primary")[0], by_purpose(out, "replica")
    assert primary.worker_id == "p"
    # 1 - 0.5 * 0.15 = 0.925 >= 0.9 after the cheapest replica: the second is not needed.
    assert [r.worker_id for r in replicas] == ["r_good"]
    assert replicas[0].task_ids == primary.task_ids
    assert replicas[0].group_reliability == pytest.approx(0.5)
    assert replicas[0].cost is not None and replicas[0].cost >= (primary.cost or 0.0)


def test_replication_stops_at_max_replicas() -> None:
    workers = [view(f"w{i}", ms=10.0 + i, rep=0.3) for i in range(5)]
    out = tesar("scheduler.max_replicas=2", *ONE_TILE).assign(context(workers, *ONE_TILE))
    primary = by_purpose(out, "primary")[0]
    group = [a for a in out if a.task_ids == primary.task_ids]
    assert len(group) == 3  # primary + 2 replicas although 1 - 0.7^3 < 0.9
    assert len({a.worker_id for a in group}) == 3  # never the primary's device


def test_no_replica_for_trusted_primary_reliable_primary_or_when_off() -> None:
    local = view("local", ms=1.0, trusted=True)
    assert not by_purpose(tesar().assign(context([local, view("r", rep=0.5)])), "replica")
    reliable = [view("good", rep=0.95), view("r", rep=0.5)]
    assert not by_purpose(tesar(*ONE_TILE).assign(context(reliable, *ONE_TILE)), "replica")
    flaky = [view("a", rep=0.3), view("b", rep=0.3)]
    assert not by_purpose(tesar(*NO_REPLICAS).assign(context(flaky)), "replica")


def test_combined_reliability() -> None:
    assert combined_reliability([]) == 0.0
    assert combined_reliability([0.5, 0.5]) == pytest.approx(0.75)
    assert combined_reliability([2.0, -1.0]) == 1.0  # clamped, never above 1


# ---------------------------------------------------------- T_loc


def test_t_loc_uses_the_busy_local_worker() -> None:
    ctx = context([view("r", ms=10.0)])
    tid = (ctx.ready[0].task_id,)
    mean = ctx.local_compute_s(tid)  # no local worker: the mean benchmark (10 ms)
    assert mean == pytest.approx(ctx.compute_s(tid, view("x", ms=10.0)))
    ctx.local_view = view("local", ms=2.0, trusted=True, free=0)  # busy, not in workers
    assert ctx.local_compute_s(tid) == pytest.approx(mean / 5)
    # A faster local device makes every remote device look relatively slower.
    p = tesar("scheduler.alpha=1.0", *NO_REPLICAS)
    assert p.option(ctx, ctx.workers[0], tid, ctx.local_compute_s(tid)).cost == pytest.approx(
        5 * p.option(ctx, ctx.workers[0], tid, mean).cost
    )


def test_scheduler_builds_local_view_even_when_local_is_busy() -> None:
    h = _harness(1, True)
    sched = Scheduler(h.cfg, h.registry, h.dispatcher, tesar())
    sched.start_job(h.job)
    view_ = sched._local_view(0.0)
    assert view_ is not None and view_.trusted and view_.worker_id == "local"


# ------------------------------------------------------- hostile values


@pytest.mark.parametrize(
    "kw",
    [
        {"rep": 0.0},
        {"failure_rate_per_s": math.inf},
        {"failure_rate_per_s": 1e300},
        {"rtt_s": math.inf},
        {"ms_per_unit": {"img_tile": math.nan}},
    ],
)
def test_hostile_values_never_crash_and_never_win(kw: dict[str, Any]) -> None:
    bad, good = view("bad", **kw), view("good", ms=50.0, rep=0.6)
    out = tesar(*NO_REPLICAS).assign(context([bad, good]))
    assert out and first(out).worker_id == "good"
    assert all(a.cost is not None and not math.isnan(a.cost) for a in out)


def test_tesar_cost_guards() -> None:
    assert tesar_cost(0.5, 10, math.inf, 1, 1.0, 0.9) == math.inf
    assert tesar_cost(0.5, 10, -1.0, 1, 1.0, 0.9) == math.inf
    assert math.isfinite(tesar_cost(0.5, 10, 1.0, 1, 0.0, 0.0))  # T_loc 0 and R 0 guarded
    assert math.isfinite(tesar_cost(0.5, 10, 1.0, 0, 1.0, math.nan))


def test_reliability_term_is_additive_and_monotone() -> None:
    """-ln R turns a product of reliabilities into a sum (what makes the MILP linear)."""

    def rel_cost(r: float) -> float:
        return tesar_cost(0.0, 1.0, 1.0, 1, 1.0, r)

    assert rel_cost(0.8 * 0.5) == pytest.approx(rel_cost(0.8) + rel_cost(0.5))
    costs = [rel_cost(r) for r in (0.1, 0.5, 0.9, 0.999)]
    assert costs == sorted(costs, reverse=True)
    assert tesar_cost(0.0, 1.0, 1.0, 4, 1.0, 0.5) == pytest.approx(rel_cost(0.5) / 4)  # per tile


def test_wire_cache_lives_for_one_round_only() -> None:
    a, b = context([view("w")]), context([view("w")])
    tid = (a.ready[0].task_id,)
    assert a.wire_bytes(tid) is a.wire_bytes(tid)  # memoized within the round
    assert tid in a._wire_cache and tid not in b._wire_cache
    assert a._wire_cache is not b._wire_cache


# ------------------------------------------------------------ wired (Harness)


def _scheduler(h: Any, policy: object) -> Scheduler:
    sched = Scheduler(h.cfg, h.registry, h.dispatcher, policy)  # type: ignore[arg-type]
    sched.start_job(h.job)
    return sched


async def test_scheduler_never_gives_tesar_work_to_ineligible_workers() -> None:
    h = _harness(4)
    h.registry.get("w0").battery = {"pct": 10.0, "charging": False}
    h.registry.set_state(h.registry.get("w1"), WorkerState.SUSPECT)
    h.registry.set_state(h.registry.get("w2"), WorkerState.QUARANTINED)
    _scheduler(h, TesarPolicy(h.cfg)).schedule_once()
    sent = h.of_type("attempt_sent")
    assert sent and {e["worker_id"] for e in sent} == {"w3"}
    await h.dispatcher.drain()


async def test_attempt_sent_has_cost_and_purpose_and_replica_is_announced() -> None:
    h = _harness(3)  # every new worker has rep 0.5 < 0.9: replicas follow
    _scheduler(h, TesarPolicy(h.cfg)).schedule_once()
    sent = h.of_type("attempt_sent")
    assert sent and all("cost" in e and "purpose" in e for e in sent)
    assert all(isinstance(e["cost"], float) for e in sent)
    replicas = [e for e in sent if e["purpose"] == "replica"]
    assert replicas
    for rep_event in replicas:
        same = [e for e in sent if e["task_ids"] == rep_event["task_ids"]]
        assert len({e["worker_id"] for e in same}) == len(same)  # distinct devices
    assert h.lines("TASK_ASSIGN", purpose="replica") and h.lines("TASK_ASSIGN", purpose="primary")
    line = h.lines("REPLICA")[0]
    assert "< target 0.90" in line.raw and line.fields.get("copies") == "2"
    await h.dispatcher.drain()


async def test_policies_without_a_cost_model_send_null_cost() -> None:
    h = _harness(2)
    _scheduler(h, FastestPolicy(h.cfg)).schedule_once()
    sent = h.of_type("attempt_sent")
    assert sent and all(e["cost"] is None and e["purpose"] == "primary" for e in sent)
    await h.dispatcher.drain()


class _Scripted:
    """A policy returning a fixed list of assignments (to test the scheduler's checks)."""

    name = "scripted"

    def __init__(self, out: list[Assignment]) -> None:
        self.out = out

    def assign(self, ctx: SchedulingContext) -> list[Assignment]:
        del ctx
        return self.out


async def test_orphan_or_same_device_replica_is_dropped() -> None:
    h = _harness(2)
    tid = (h.job.ready_tasks()[0].task_id,)
    orphan = [Assignment(tid, "w1", "replica")]
    assert _scheduler(h, _Scripted(orphan)).schedule_once() == 0
    same = [Assignment(tid, "w0", "primary"), Assignment(tid, "w0", "replica")]
    assert _scheduler(h, _Scripted(same)).schedule_once() == 1
    assert [e["purpose"] for e in _sent_to(h, "w0")] == ["primary"]
    await h.dispatcher.drain()


async def test_report_has_replication_fields() -> None:
    h = _harness(3)
    _scheduler(h, TesarPolicy(h.cfg)).schedule_once()
    report = build_report(
        h.job, h.cfg, h.registry, h.dispatcher.traffic, RunTiming(1, 1), {}, 0, h.estimators
    )
    assert report["replication"] is True and report["reliability_target"] == 0.9
    assert report["max_replicas"] == 2
    n = len([e for e in h.of_type("attempt_sent") if e["purpose"] == "replica"])
    assert report["replicas"] == n > 0
    await h.dispatcher.drain()


# ---------------------------------------------------------------- MILP


def _worker(wid: str, ms: float, rep: float, **kw: Any) -> dict[str, Any]:
    base = {
        "worker_id": wid,
        "name": wid,
        "device_class": "phone",
        "trusted": False,
        "slots": 1,
        "state": "ACTIVE",
        "bench_ms_per_unit": ms,
        "ms_per_unit": {},
        "battery": {"pct": 90.0, "charging": True},
        "rtt_s": 0.002,
        "bw_bytes_per_s": 5e6,
        "rep": rep,
        "lambda": 0.01,
        "budget_j": None,
    }
    return base | kw


def _snapshot(n_tasks: int = 8, **extra: Any) -> dict[str, Any]:
    tasks = [
        {
            "task_id": f"t{i}",
            "stage": 1,
            "kind": "img_tile",
            "work_units": 50.0,
            "input_bytes_est": 20000,
            "output_bytes_est": 16000,
        }
        for i in range(n_tasks)
    ]
    tasks.append({"task_id": "row0", "stage": 2, "kind": "img_row", "work_units": 1.0})
    workers = [
        _worker("local", 10.0, 0.5, trusted=True, device_class="laptop"),
        _worker("fast", 5.0, 0.4),
        _worker("safe", 30.0, 0.97),
        _worker("mid", 12.0, 0.8),
    ]
    snap = {
        "local_bench_ms_per_unit": 10.0,
        "scheduler": {"alpha": 0.5, "kappa": 10.0, "allow_local": True},
        "energy": {},
        "min_battery_pct": 20.0,
        "workers": workers,
        "tasks": tasks,
    }
    return snap | extra


def test_load_instance_filters_devices_and_tasks() -> None:
    snap = _snapshot(10)
    snap["workers"] += [
        _worker("gone", 1.0, 0.99, state="DEAD"),
        _worker("low", 1.0, 0.99, battery={"pct": 5.0, "charging": False}),
    ]
    inst = milp.load_instance(snap, max_tasks=6)
    assert [d.worker_id for d in inst.devices] == ["local", "fast", "safe", "mid"]
    assert len(inst.tasks) == 6 and all(t.task_id.startswith("t") for t in inst.tasks)
    assert inst.alpha == 0.5 and inst.kappa == 10.0
    snap["scheduler"]["allow_local"] = False
    assert "local" not in [d.worker_id for d in milp.load_instance(snap).devices]
    # The local device still defines T_loc when it is not allowed to compute.
    assert milp.load_instance(snap).local_bench_ms_per_unit == 10.0


def test_load_instance_budget_from_the_energy_model_when_missing() -> None:
    snap = _snapshot(2)
    snap["workers"][1]["battery"] = {"pct": 80.0, "charging": False}
    inst = milp.load_instance(snap)
    fast = next(d for d in inst.devices if d.worker_id == "fast")
    assert fast.budget_j is not None and fast.budget_j > 0
    assert next(d for d in inst.devices if d.trusted).budget_j is None


@pytest.mark.parametrize(
    "change",
    [
        {"workers": []},
        {"tasks": []},
        {"scheduler": {"alpha": 2.0}},
    ],
)
def test_load_instance_rejects_unusable_snapshots(change: dict[str, Any]) -> None:
    with pytest.raises(milp.MilpError):
        milp.load_instance(_snapshot() | change)


def test_greedy_follows_tesar_and_respects_budgets() -> None:
    inst = milp.load_instance(_snapshot(6))
    greedy = milp.greedy_assignment(inst)
    assert set(greedy) == {t.task_id for t in inst.tasks}
    for d in inst.devices:
        if not d.trusted:
            object.__setattr__(d, "budget_j", 0.0)
    assert set(milp.greedy_assignment(inst).values()) == {"local"}
    object.__setattr__(next(d for d in inst.devices if d.trusted), "budget_j", 0.0)
    with pytest.raises(milp.MilpError, match="afford"):
        milp.greedy_assignment(inst)


def test_score_combines_makespan_and_reliability() -> None:
    inst = milp.load_instance(_snapshot(4), alpha=1.0)
    all_local = {t.task_id: "local" for t in inst.tasks}
    s = milp.score(inst, all_local)
    assert s.makespan_s == pytest.approx(sum(inst.c(t, inst.devices[0]) for t in inst.tasks))
    assert s.objective == pytest.approx(s.makespan_s / inst.m_ref())


class _FakeProblem3:
    """pulp-3 style: no ``add_variable``."""


class _FakeProblem4:
    def add_variable(self, name: str, lowBound: Any, upBound: Any, cat: str) -> tuple:
        return ("v4", name, lowBound, upBound, cat)


class _FakePulp:
    @staticmethod
    def LpVariable(name: str, lo: Any, up: Any, cat: str) -> tuple:
        return ("v3", name, lo, up, cat)


class _Stats:
    status = 1


def test_pulp_version_shim() -> None:
    assert milp._new_var(_FakePulp, _FakeProblem3(), "x", 0, 1, "Binary") == (
        "v3",
        "x",
        0,
        1,
        "Binary",
    )
    assert milp._new_var(_FakePulp, _FakeProblem4(), "x", 0, 1, "Binary")[0] == "v4"
    assert milp._status_code(1) == 1 and milp._status_code(_Stats()) == 1


@needs_pulp
@pytest.mark.parametrize("alpha", [0.0, 0.5, 1.0])
def test_milp_never_worse_than_greedy(alpha: float) -> None:
    inst = milp.load_instance(_snapshot(8), alpha=alpha)
    greedy = milp.score(inst, milp.greedy_assignment(inst))
    optimum, status = milp.solve_milp(inst, PULP, 30.0)
    assert status == milp.OPTIMAL
    assert milp.score(inst, optimum).objective <= greedy.objective + 1e-6


@needs_pulp
def test_milp_respects_energy_budgets() -> None:
    snap = _snapshot(8, scheduler={"alpha": 0.0, "kappa": 10.0, "allow_local": False})
    inst = milp.load_instance(snap)
    safe = next(d for d in inst.devices if d.worker_id == "safe")
    one = inst.e(inst.tasks[0], safe)
    object.__setattr__(safe, "budget_j", one * 2.5)  # room for two tiles only
    optimum, _ = milp.solve_milp(inst, PULP, 30.0)
    on_safe = [t for t in inst.tasks if optimum[t.task_id] == "safe"]
    assert len(on_safe) == 2  # the most reliable device, filled up to its budget
    assert sum(inst.e(t, safe) for t in on_safe) <= safe.budget_j + 1e-9  # type: ignore[operator]


def test_milp_speed_ref_scales_only_the_speed_term() -> None:
    n = 8
    total = milp.load_instance(_snapshot(n))
    per_task = milp.load_instance(_snapshot(n), speed_ref="per_task")
    assert total.speed_ref == "total"  # the spec's formula stays the default
    assignment = milp.greedy_assignment(total)
    assert milp.greedy_assignment(per_task) == assignment  # the online rule is untouched
    a, b = milp.score(total, assignment), milp.score(per_task, assignment)
    speed = total.alpha * a.makespan_s / total.m_ref()
    assert b.objective - a.objective == pytest.approx((n - 1) * speed)
    assert (a.makespan_s, a.mean_neg_log_r) == (b.makespan_s, b.mean_neg_log_r)
    with pytest.raises(milp.MilpError, match="speed_ref"):
        milp.load_instance(_snapshot(n), speed_ref="nonsense")


@needs_pulp
@pytest.mark.parametrize("alpha", [0.0, 0.5, 1.0])
def test_milp_per_task_never_worse_than_greedy(alpha: float) -> None:
    inst = milp.load_instance(_snapshot(8), alpha=alpha, speed_ref="per_task")
    greedy = milp.score(inst, milp.greedy_assignment(inst))
    optimum, status = milp.solve_milp(inst, PULP, 30.0)
    assert status == milp.OPTIMAL
    assert milp.score(inst, optimum).objective <= greedy.objective + 1e-6


@needs_pulp
def test_milp_cli_on_a_snapshot(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(_snapshot(6)))
    assert milp.main(["--snapshot", str(path), "--alpha", "0.5", "--max-tasks", "6"]) == 0
    out = capsys.readouterr().out
    assert "greedy TESAR" in out and "MILP (optimal)" in out and "6 tasks x 4 devices" in out


def test_milp_cli_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(milp, "import_pulp", lambda: None)
    assert milp.main(["--snapshot", str(tmp_path / "x.json")]) == milp.EXIT_NO_PULP
    assert "pulp is not installed" in capsys.readouterr().out
    monkeypatch.setattr(milp, "import_pulp", object)
    assert milp.main(["--snapshot", str(tmp_path / "missing.json")]) == milp.EXIT_BAD_INPUT
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert milp.main(["--snapshot", str(bad)]) == milp.EXIT_BAD_INPUT
