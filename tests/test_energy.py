"""Energy model, budgets, ledger and measured energy (spec Phase 8)."""

from __future__ import annotations

import io
import math
from pathlib import Path

import pytest

from mdc.common.config import EnergyConfig, load_config
from mdc.common.netlog import NetLog
from mdc.coordinator.energy import (
    MAX_CURRENT_A,
    MAX_VOLTAGE_V,
    EnergyModel,
    budget_for,
    capacity_j,
    powers,
    sample_power_w,
    task_energy_j,
)
from mdc.coordinator.metrics import RunTiming, build_report
from mdc.coordinator.policies.base import Assignment, SchedulingContext, WorkerView
from mdc.coordinator.policies.fastest import FastestPolicy
from mdc.coordinator.policies.round_robin import RoundRobinPolicy
from mdc.coordinator.registry import WorkerRecord
from mdc.coordinator.scheduler import Scheduler
from mdc.worker import __main__ as worker_main
from mdc.worker.battery import MockBattery, make_battery
from tests.test_failure_detection import CFG, Harness
from tests.test_policy_fastest import context, view

ECFG = EnergyConfig()
REPO = Path(__file__).resolve().parents[1]
PHONE_FULL_J = 15.0 * 3600


def record(wid: str = "w", cls: str = "phone", **battery: object) -> WorkerRecord:
    rec = WorkerRecord(wid, wid, device_class=cls)
    rec.battery = dict(battery)
    return rec


# ------------------------------------------------------------------ model


def test_task_energy_formula_per_device_class() -> None:
    assert task_energy_j(ECFG, "phone", 2.0, 1.0) == pytest.approx(2.0 * 2.0 + 1.2 * 1.0)
    assert task_energy_j(ECFG, "laptop", 2.0, 1.0) == pytest.approx(15.0 * 2.0 + 2.0 * 1.0)
    # Unknown classes use the phone constants (smallest battery: the cautious choice).
    assert powers(ECFG, "toaster") == powers(ECFG, "phone")


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf, -3.0])
def test_hostile_times_count_as_zero(bad: float) -> None:
    assert task_energy_j(ECFG, "phone", bad, 1.0) == pytest.approx(1.2)
    assert task_energy_j(ECFG, "phone", 1.0, bad) == pytest.approx(2.0)


def test_capacity_and_budget() -> None:
    assert capacity_j(ECFG, "phone") == PHONE_FULL_J
    assert capacity_j(ECFG, "laptop") == 50.0 * 3600
    # 15 Wh * 3600 * 80 % * 5 % = 2160 J
    assert budget_for(ECFG, "phone", {"pct": 80.0, "charging": False}) == pytest.approx(2160.0)
    assert budget_for(ECFG, "phone", {"pct": 0.0, "charging": False}) == 0.0


def test_charging_or_unknown_level_means_no_budget() -> None:
    assert budget_for(ECFG, "phone", {"pct": 10.0, "charging": True}) is None
    assert budget_for(ECFG, "phone", {"pct": None, "charging": False}) is None
    assert budget_for(ECFG, "phone", {}) is None


def test_budget_fixed_at_first_sight() -> None:
    model = EnergyModel(ECFG)
    rec = record(pct=80.0, charging=False)
    model.start_job([rec])
    assert rec.budget_j == pytest.approx(2160.0) and rec.battery_start == 80.0
    rec.battery = {"pct": 30.0, "charging": False}
    model.consider(rec)
    assert rec.budget_j == pytest.approx(2160.0)  # does not move during the job


def test_late_joiner_gets_budget_when_first_considered() -> None:
    model = EnergyModel(ECFG)
    model.start_job([])
    rec = record(pct=40.0, charging=False)
    model.consider(rec)
    assert rec.budget_j == pytest.approx(1080.0) and rec.battery_start == 40.0


def test_budget_set_when_a_charging_worker_unplugs() -> None:
    model = EnergyModel(ECFG)
    rec = record(pct=50.0, charging=True)
    model.start_job([rec])
    assert rec.budget_j is None and model.headroom_j(rec) == math.inf
    rec.battery = {"pct": 40.0, "charging": False}
    model.consider(rec)
    assert rec.budget_j == pytest.approx(1080.0)
    assert rec.battery_start == 50.0  # the level when first seen, not when unplugged


def test_new_job_resets_accounts() -> None:
    model = EnergyModel(ECFG)
    rec = record(pct=80.0, charging=False)
    model.start_job([rec])
    model.commit(rec, "a1", 5.0)
    model.settle(rec, "a1", 4.0)
    rec.battery = {"pct": 40.0, "charging": False}
    model.start_job([rec])
    assert rec.energy_spent_j == 0.0 and rec.energy_committed_j == 0.0
    assert rec.budget_j == pytest.approx(1080.0)


def test_consider_outside_a_job_does_nothing() -> None:
    model = EnergyModel(ECFG)
    rec = record(pct=80.0, charging=False)
    model.consider(rec)
    assert rec.budget_j is None and rec.battery_start is None


# ----------------------------------------------------------------- ledger


def test_ledger_commit_then_settle_with_measured_energy() -> None:
    model = EnergyModel(ECFG)
    rec = record(pct=80.0, charging=False)
    model.start_job([rec])
    model.commit(rec, "a1", 10.0)
    assert rec.energy_committed_j == 10.0 and model.committed_j("a1") == 10.0
    assert model.settle(rec, "a1", 7.5)
    assert rec.energy_committed_j == 0.0 and rec.energy_spent_j == 7.5


def test_settling_twice_charges_once() -> None:
    model = EnergyModel(ECFG)
    rec = record()
    model.commit(rec, "a1", 3.0)
    assert model.settle(rec, "a1", 3.0)
    assert not model.settle(rec, "a1", 3.0)
    assert not model.settle(rec, "unknown", 99.0)
    assert rec.energy_spent_j == 3.0


@pytest.mark.parametrize("bad", [math.nan, math.inf, -5.0])
def test_ledger_ignores_hostile_amounts(bad: float) -> None:
    model = EnergyModel(ECFG)
    rec = record()
    model.commit(rec, "a1", bad)
    model.settle(rec, "a1", bad)
    assert rec.energy_committed_j == 0.0 and rec.energy_spent_j == 0.0


def test_affordability_boundary_and_exemptions() -> None:
    model = EnergyModel(ECFG)
    rec = record(pct=80.0, charging=False)
    model.start_job([rec])
    rec.budget_j = 10.0
    model.commit(rec, "a1", 4.0)
    rec.energy_spent_j = 2.0
    assert model.headroom_j(rec) == pytest.approx(4.0)
    assert model.affordable(rec, 4.0)  # exactly at the budget is allowed
    assert not model.affordable(rec, 4.01)
    local = record("local", cls="laptop", pct=1.0, charging=False)
    local.trusted = True
    local.budget_j = 0.0
    assert model.affordable(local, 1e9)  # the trusted local worker is exempt
    rec.battery = {"pct": 80.0, "charging": True}
    assert model.affordable(rec, 1e9)  # charging: no limit


def test_disabled_energy_never_denies() -> None:
    model = EnergyModel(EnergyConfig(enabled=False))
    rec = record(pct=80.0, charging=False)
    model.start_job([rec])
    rec.budget_j = 0.0
    assert model.affordable(rec, 1e6)


# ------------------------------------------------------------ measurement


def test_sample_power_caps_and_rejections() -> None:
    assert sample_power_w(ECFG, {"current_ma": -500.0, "voltage_v": 4.0}) == pytest.approx(2.0)
    assert sample_power_w(ECFG, {"current_ma": 500.0, "voltage_v": None}) == pytest.approx(
        0.5 * ECFG.nominal_voltage_v
    )
    huge = sample_power_w(ECFG, {"current_ma": 1e6, "voltage_v": 100.0})
    assert huge == pytest.approx(MAX_CURRENT_A * MAX_VOLTAGE_V)
    assert sample_power_w(ECFG, {"current_ma": -500.0, "charging": True}) is None
    assert sample_power_w(ECFG, {"current_ma": None}) is None
    assert sample_power_w(ECFG, {"current_ma": math.nan}) is None
    assert sample_power_w(ECFG, {"current_ma": True}) is None
    assert sample_power_w(ECFG, {"current_ma": "-500"}) is None


def test_measured_energy_trapezoid_between_pongs() -> None:
    model = EnergyModel(ECFG)
    rec = record(pct=80.0, charging=False)
    model.start_job([rec])
    model.on_battery(rec, {"current_ma": -1000.0, "voltage_v": 4.0}, 10.0)  # 4 W
    added = model.on_battery(rec, {"current_ma": -500.0, "voltage_v": 4.0}, 12.0)  # 2 W
    assert added == pytest.approx(3.0 * 2.0)  # mean 3 W over 2 s
    assert model.measured_j(rec) == pytest.approx(6.0)


def test_measured_dt_is_capped() -> None:
    model = EnergyModel(ECFG)
    rec = record()
    model.start_job([rec])
    model.on_battery(rec, {"current_ma": -1000.0, "voltage_v": 1.0}, 0.0)
    added = model.on_battery(rec, {"current_ma": -1000.0, "voltage_v": 1.0}, 600.0)
    assert added == pytest.approx(1.0 * 3 * ECFG.sample_interval_s)


@pytest.mark.parametrize(
    "second",
    [
        {"current_ma": -1000.0, "charging": True},
        {"current_ma": None},
        {"current_ma": math.inf},
    ],
)
def test_unusable_samples_add_nothing(second: dict) -> None:  # type: ignore[type-arg]
    model = EnergyModel(ECFG)
    rec = record()
    model.start_job([rec])
    model.on_battery(rec, {"current_ma": -1000.0, "voltage_v": 4.0}, 0.0)
    assert model.on_battery(rec, second, 2.0) == 0.0
    assert model.measured_j(rec) is None


@pytest.mark.parametrize("t2", [5.0, 4.0, math.nan])
def test_non_positive_or_broken_dt_adds_nothing(t2: float) -> None:
    model = EnergyModel(ECFG)
    rec = record()
    model.start_job([rec])
    model.on_battery(rec, {"current_ma": -1000.0, "voltage_v": 4.0}, 5.0)
    assert model.on_battery(rec, {"current_ma": -1000.0, "voltage_v": 4.0}, t2) == 0.0


def test_pre_job_samples_form_idle_baseline_not_measured() -> None:
    model = EnergyModel(ECFG)
    rec = record()
    for i in range(4):
        model.on_battery(rec, {"current_ma": -250.0, "voltage_v": 4.0}, float(i))  # 1 W
    model.start_job([rec])
    assert model.idle_baseline_w[rec.worker_id] == pytest.approx(1.0)
    assert rec.energy_measured_j == 0.0 and model.measured_j(rec) is None
    assert model.idle_baseline_w.get("nobody") is None


# ---------------------------------------------- wired: dispatcher + detector


def _harness(n: int = 1, local: bool = False, *overrides: str) -> Harness:
    cfg = load_config(overrides=[*CFG_OVERRIDES, *overrides]) if overrides else CFG
    h = Harness(n, local=local, cfg=cfg)
    for rec in h.registry:
        if not rec.trusted:
            rec.device_class = "phone"
            rec.battery = {"pct": 80.0, "charging": False}
    h.estimators.energy.start_job(h.registry)
    return h


CFG_OVERRIDES = [
    "liveness.ping_interval_s=0.25",
    "liveness.suspect_after_s=1.0",
    "liveness.dead_after_s=2.0",
]


async def test_attempt_sent_carries_predicted_energy_and_commits_it() -> None:
    h = _harness()
    rec = h.registry.get("w0")
    attempt = h.send("w0")
    sent = h.of_type("attempt_sent")[-1]
    expected = h.dispatcher.predict_energy_j(attempt.task_ids, rec)
    assert expected > 0
    assert sent["predicted_energy_j"] == pytest.approx(expected, abs=1e-4)
    assert rec.energy_committed_j == pytest.approx(expected)
    await h.dispatcher.drain()


async def test_successful_attempt_charged_measured_energy() -> None:
    h = _harness()
    rec = h.registry.get("w0")
    attempt = h.send("w0")
    h.dispatcher.on_result(h.channels["w0"], h.result(attempt.attempt_id))
    assert attempt.status == "ok"
    assert rec.energy_committed_j == 0.0
    assert rec.energy_spent_j == pytest.approx(h.dispatcher.measured_energy_j(attempt, rec))
    await h.dispatcher.drain()


async def test_failed_attempt_charged_prediction_and_late_result_not_twice() -> None:
    h = _harness()
    rec = h.registry.get("w0")
    attempt = h.send("w0")
    predicted = rec.energy_committed_j
    h.expire(attempt)
    assert rec.energy_spent_j == pytest.approx(predicted) and rec.energy_committed_j == 0.0
    h.dispatcher.on_result(h.channels["w0"], h.result(attempt.attempt_id))
    assert attempt.status == "late_accepted"
    assert rec.energy_spent_j == pytest.approx(predicted)  # not charged a second time
    lost = h.send("w0", tile="s1_r00_c01")
    lost_pred = rec.energy_committed_j
    h.dispatcher.mark_lost(lost, "test")
    assert rec.energy_spent_j == pytest.approx(predicted + lost_pred)
    await h.dispatcher.drain()


async def test_error_result_charged_prediction() -> None:
    h = _harness()
    rec = h.registry.get("w0")
    attempt = h.send("w0")
    predicted = rec.energy_committed_j
    h.dispatcher.on_result(h.channels["w0"], h.error(attempt.attempt_id))
    assert attempt.status == "error"
    assert rec.energy_spent_j == pytest.approx(predicted)
    await h.dispatcher.drain()


def test_pong_battery_feeds_measured_energy() -> None:
    h = _harness()
    h.detector.estimators = h.estimators  # the coordinator passes the bundle
    rec = h.registry.get("w0")
    ping = h.detector.next_ping()
    pong = {"seq": ping.header["seq"], "t_c": ping.header["t_c"], "active_tasks": 0}
    battery = {"pct": 80.0, "charging": False, "current_ma": -1000.0, "voltage_v": 4.0}
    h.detector.on_pong("w0", {**pong, "battery": battery})
    h.clock.now += 1.0
    h.detector.on_pong("w0", {**pong, "battery": battery})
    assert rec.energy_measured_j == pytest.approx(4.0)  # 4 W for 1 s on our clock


# ----------------------------------------------------- wired: scheduler


def _scheduler(h: Harness, policy: object | None = None) -> Scheduler:
    sched = Scheduler(h.cfg, h.registry, h.dispatcher, policy or RoundRobinPolicy(h.cfg))  # type: ignore[arg-type]
    sched.start_job(h.job)
    return sched


def _sent_to(h: Harness, wid: str) -> list[dict]:  # type: ignore[type-arg]
    return [e for e in h.of_type("attempt_sent") if e["worker_id"] == wid]


async def test_low_battery_worker_skipped_and_announced_once() -> None:
    h = _harness(3)
    h.registry.get("w0").battery = {"pct": 15.0, "charging": False}
    h.registry.get("w1").battery = {"pct": 15.0, "charging": True}
    sched = _scheduler(h)
    sched.schedule_once()
    sched.schedule_once()
    assert not _sent_to(h, "w0") and _sent_to(h, "w1") and _sent_to(h, "w2")
    events = h.of_type("worker_ineligible_battery")
    assert events == [events[0]] and events[0]["worker_id"] == "w0" and events[0]["pct"] == 15.0
    lines = h.lines("ENERGY")
    assert len(lines) == 1 and lines[0].fields.get("pct") == "15%"
    # Recovery re-arms the announcement; a second drop is announced again.
    w0 = h.registry.get("w0")
    w0.battery = {"pct": 50.0, "charging": False}
    assert sched._battery_ok(w0)
    w0.battery = {"pct": 10.0, "charging": False}
    assert not sched._battery_ok(w0) and not sched._battery_ok(w0)
    assert len(h.of_type("worker_ineligible_battery")) == 2
    await h.dispatcher.drain()


async def test_budget_exhaustion_announced_once_and_work_goes_elsewhere() -> None:
    h = _harness(2)
    h.registry.get("w0").budget_j = 0.0
    sched = _scheduler(h)
    sched.schedule_once()
    sched.schedule_once()
    assert not _sent_to(h, "w0") and _sent_to(h, "w1")
    exhausted = h.of_type("energy_budget_exhausted")
    assert len(exhausted) == 1 and exhausted[0]["worker_id"] == "w0"
    assert exhausted[0]["budget_j"] == 0.0
    assert any("budget" in line.raw for line in h.lines("ENERGY"))
    await h.dispatcher.drain()


class _IgnoresEnergy:
    """A buggy policy: everything to w0, whatever its budget."""

    name = "buggy"

    def assign(self, ctx: SchedulingContext) -> list[Assignment]:
        return [Assignment((t.task_id,), "w0") for t in ctx.ready[:3]]


async def test_scheduler_rechecks_every_assignment_against_the_ledger() -> None:
    h = _harness(2)
    rec = h.registry.get("w0")
    one_tile = h.dispatcher.predict_energy_j(("s1_r00_c00",), rec)
    rec.budget_j = one_tile * 1.5  # affordable for the first tile only
    sched = _scheduler(h, _IgnoresEnergy())
    sent = sched.schedule_once()
    assert sent == 1 and len(_sent_to(h, "w0")) == 1
    assert rec.energy_spent_j + rec.energy_committed_j <= rec.budget_j
    await h.dispatcher.drain()


async def test_no_affordable_remote_worker_local_takes_over() -> None:
    h = _harness(2, True, "scheduler.allow_local=false")
    for wid in ("w0", "w1"):
        h.registry.get(wid).budget_j = 0.0
    sched = _scheduler(h)
    assert sched.schedule_once() >= 1
    assert _sent_to(h, "local") and not _sent_to(h, "w0") and not _sent_to(h, "w1")
    fallback = h.of_type("task_fallback_local")
    assert fallback and fallback[0]["reason"] == "no_affordable_workers"
    await h.dispatcher.drain()


async def test_local_worker_never_gated_or_announced() -> None:
    h = _harness(1, True)
    local = h.registry.get("local")
    local.battery = {"pct": 1.0, "charging": False}
    local.budget_j = 0.0
    sched = _scheduler(h)
    sched.schedule_once()
    assert _sent_to(h, "local")
    assert not h.of_type("worker_ineligible_battery") and not h.of_type("energy_budget_exhausted")
    view_ = sched._view(local, 0.0)
    assert view_.energy_headroom_j == math.inf
    await h.dispatcher.drain()


# ------------------------------------------------------ policies (pure)


def _poor(wid: str, ms: float = 10.0) -> WorkerView:
    return view(wid, ms=ms, p_compute_w=2.0, p_tx_w=1.2, energy_headroom_j=0.0)


def test_fastest_routes_around_unaffordable_worker() -> None:
    ctx = context([_poor("fast", ms=1.0), view("slow", ms=50.0, p_compute_w=2.0, p_tx_w=1.2)])
    out = FastestPolicy(ctx.config).assign(ctx)
    assert out and all(a.worker_id == "slow" for a in out)


def test_fastest_respects_headroom_within_one_round() -> None:
    rich = view("rich", ms=10.0, free=5, p_compute_w=2.0, p_tx_w=1.2)
    ctx = context([rich])
    one = ctx.energy_j(ctx.contiguous_ready(ctx.ready[0], 8, set()), rich)
    rich.energy_headroom_j = one * 1.5  # room for one full chunk, not two
    out = FastestPolicy(ctx.config).assign(ctx)
    given = sum(ctx.energy_j(a.task_ids, rich) for a in out)
    assert given <= rich.energy_headroom_j
    assigned = sum(len(a.task_ids) for a in out)
    assert 8 <= assigned < 2 * 8  # the first full chunk, then only what still fits


def test_round_robin_skips_unaffordable_worker() -> None:
    ctx = context([_poor("a"), view("b", p_compute_w=2.0, p_tx_w=1.2, free=4)])
    out = RoundRobinPolicy(ctx.config).assign(ctx)
    assert out and {a.worker_id for a in out} == {"b"}


def test_context_energy_matches_model() -> None:
    w = view("w", ms=10.0, p_compute_w=2.0, p_tx_w=1.2)
    ctx = context([w])
    ids = (ctx.ready[0].task_id,)
    expected = task_energy_j(ECFG, "phone", ctx.compute_s(ids, w), ctx.transfer_s(ids, w))
    assert ctx.energy_j(ids, w) == pytest.approx(expected)
    assert ctx.affordable(ids, view("free_energy"))  # default headroom: no limit


# --------------------------------------------------------- report, worker


def test_report_and_snapshot_have_energy_fields() -> None:
    h = _harness(1, True)
    rec = h.registry.get("w0")
    model = h.estimators.energy
    model.end_job()
    for t in range(3):  # pre-job idle samples -> baseline
        model.on_battery(rec, {"current_ma": -250.0, "voltage_v": 4.0}, float(t))
    model.start_job(h.registry)
    model.commit(rec, "a1", 2.0)
    model.settle(rec, "a1", 1.5)
    report = build_report(
        h.job, h.cfg, h.registry, h.dispatcher.traffic, RunTiming(1, 1), {}, 0, h.estimators
    )
    w0 = report["per_worker"]["w0"]
    assert w0["energy_pred_j"] == 1.5 and w0["energy_meas_j"] is None
    assert w0["battery_start"] == 80.0 and w0["budget_j"] == pytest.approx(2160.0)
    assert w0["idle_baseline_w"] == pytest.approx(1.0)
    assert report["idle_baseline_w"] == pytest.approx(1.0)
    assert report["per_worker"]["local"]["budget_j"] is None
    snap = rec.snapshot()
    assert snap["budget_j"] == pytest.approx(2160.0) and snap["battery_start"] == 80.0
    assert "energy_committed_j" in snap
    # Before Phase 8's model is passed in, no energy field appears (never a placeholder).
    bare = build_report(h.job, h.cfg, h.registry, h.dispatcher.traffic, RunTiming(1, 1), {}, 0)
    assert "energy_pred_j" not in bare["per_worker"]["w0"] and "idle_baseline_w" not in bare


def test_mock_charging_flag() -> None:
    args = worker_main.build_parser().parse_args(["--mock-charging", "--mock-battery-pct", "15"])
    assert args.mock_charging is True
    assert worker_main.build_parser().parse_args([]).mock_charging is False
    reading = make_battery("mock", 15.0, 0.5, mock_charging=True).read()
    assert reading["charging"] is True and reading["current_ma"] > 0
    assert MockBattery(15.0).read()["current_ma"] < 0


# ---------------------------------------------------------------- e2e


@pytest.mark.e2e
@pytest.mark.timeout(180)
async def test_e2e_low_battery_worker_gets_no_tasks(coordinator, enrolled, worker_proc) -> None:  # type: ignore[no-untyped-def]
    """Spec Phase 8 acceptance: the 15 % worker gets nothing unless it is charging."""
    stream = io.StringIO()
    coord = await coordinator(
        f"job.image_path={REPO / 'data/images/test_512.png'}",
        "job.blur_radius=1",
        "job.blur_iterations=2",
        "job.base_tile=128",
        "scheduler.allow_local=false",
        local_worker=True,
        netlog=NetLog("coord", "normal", "never", stream=stream),
    )
    flags = {
        "full": ["--battery", "mock", "--mock-battery-pct", "80"],
        "low": ["--battery", "mock", "--mock-battery-pct", "15"],
        "plugged": ["--battery", "mock", "--mock-battery-pct", "15", "--mock-charging"],
    }
    procs = [
        worker_proc(enrolled(name), "--coordinator", f"127.0.0.1:{coord.port}", *extra)
        for name, extra in flags.items()
    ]
    assert await coord.wait_for_workers(3, 60) == 3, [p.log_text() for p in procs]
    report = await coord.run_job(timeout_s=120)
    assert report["output_correct"] is True
    ids = {r.name: r.worker_id for r in coord.registry}
    events = [
        e
        for e in (coord.output_dir / "events.jsonl").read_text().splitlines()
        if '"attempt_sent"' in e or '"worker_ineligible_battery"' in e
    ]
    to_low = [e for e in events if '"attempt_sent"' in e and ids["low"] in e]
    to_plugged = [e for e in events if '"attempt_sent"' in e and ids["plugged"] in e]
    announced = [e for e in events if '"worker_ineligible_battery"' in e]
    assert not to_low and to_plugged
    assert len(announced) == 1 and ids["low"] in announced[0]
    assert report["per_worker"]["low"]["tasks_ok"] == 0
    assert report["per_worker"]["plugged"]["budget_j"] is None
    assert "ENERGY" in stream.getvalue()
