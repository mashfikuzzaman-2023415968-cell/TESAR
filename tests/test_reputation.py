"""Beta reputation, failure rate λ and task reliability R (spec Phase 7)."""

from __future__ import annotations

import io
import math
import re

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from mdc.common.config import ReputationConfig, load_config
from mdc.common.netlog import NetLog
from mdc.coordinator.metrics import RunTiming, build_report
from mdc.coordinator.policies.round_robin import RoundRobinPolicy
from mdc.coordinator.reputation import (
    FAILURE_KINDS,
    MIN_ATTEMPTS_FOR_RATE,
    TRUSTED_RELIABILITY,
    Reputation,
    battery_eligible,
    task_reliability,
)
from mdc.coordinator.scheduler import Scheduler
from tests.test_failure_detection import CFG, Harness

EVENTS = st.lists(st.sampled_from(["success", *sorted(FAILURE_KINDS)]), max_size=60)


def apply(rep: Reputation, events: list[str], wid: str = "w") -> None:
    for event in events:
        if event == "success":
            rep.record_success(wid)
        else:
            rep.record_failure(wid, event)


def test_new_worker_has_neutral_reputation() -> None:
    rep = Reputation()
    assert rep.rep("new") == pytest.approx(0.5)
    snap = rep.snapshot("new")
    assert snap["s"] == snap["f"] == 1.0
    assert snap["lambda"] == ReputationConfig().default_failure_rate_per_s


def test_successes_raise_reputation() -> None:
    rep = Reputation()
    values = []
    for _ in range(10):
        rep.record_success("w")
        values.append(rep.rep("w"))
    assert values == sorted(values) and values[-1] > 0.85


def test_wrong_result_hurts_much_more_than_timeout() -> None:
    a, b = Reputation(), Reputation()
    for r in (a, b):
        apply(r, ["success"] * 5)
    start = a.rep("w")
    a.record_failure("w", "timeout")
    b.record_failure("w", "wrong_result")
    drop_timeout, drop_wrong = start - a.rep("w"), start - b.rep("w")
    assert drop_timeout > 0 and drop_wrong > 3 * drop_timeout


def test_decay_makes_old_failures_matter_less() -> None:
    no_decay = Reputation(ReputationConfig(decay=1.0))
    decay = Reputation(ReputationConfig(decay=0.8))
    for r in (no_decay, decay):
        apply(r, ["wrong_result", "wrong_result"] + ["success"] * 15)
    assert decay.rep("w") > no_decay.rep("w")


def test_counts_by_type_and_unknown_kind() -> None:
    rep = Reputation()
    apply(rep, ["success", "timeout", "timeout", "disconnect", "error", "wrong_result"])
    snap = rep.snapshot("w")
    assert snap["successes"] == 1
    assert snap["failures"] == {"timeout": 2, "disconnect": 1, "error": 1, "wrong_result": 1}
    with pytest.raises(ValueError, match="unknown failure kind"):
        rep.record_failure("w", "bogus")


def test_failure_rate_default_until_three_attempts() -> None:
    cfg = ReputationConfig()
    rep = Reputation(cfg)
    for _ in range(MIN_ATTEMPTS_FOR_RATE - 1):
        rep.record_attempt("w", True, 0.5)
        assert rep.failure_rate("w") == cfg.default_failure_rate_per_s
    rep.record_attempt("w", True, 0.5)
    assert rep.failure_rate("w") > 1.0  # every attempt failed


def test_failure_rate_increases_with_failures() -> None:
    rates = []
    for n_failed in range(6):
        rep = Reputation()
        for i in range(10):
            rep.record_attempt("w", i < n_failed, 1.0)
        rates.append(rep.failure_rate("w"))
    assert rates == sorted(rates) and rates[0] < rates[-1]
    assert rates[0] == pytest.approx(1e-6)  # never failed: the floor


def test_failure_rate_matches_poisson_model() -> None:
    """With failure fraction p over attempts of length T: exp(-λT) = 1 - p."""
    rep = Reputation(ReputationConfig(failure_rate_ewma_alpha=1.0))  # last sample only
    for _ in range(MIN_ATTEMPTS_FOR_RATE):
        rep.record_attempt("w", True, 2.0)
    lam = rep.failure_rate("w")
    assert math.exp(-lam * 2.0) == pytest.approx(1 - 0.999)


def test_reliability_decreases_with_predicted_time() -> None:
    rep = Reputation()
    for i in range(10):
        rep.record_attempt("w", i % 3 == 0, 1.0)
    values = [rep.reliability("w", t) for t in (0.0, 0.5, 1.0, 5.0, 50.0)]
    assert values == sorted(values, reverse=True)
    assert values[0] == pytest.approx(rep.rep("w"))


def test_reliability_special_cases() -> None:
    rep = Reputation()
    assert rep.reliability("w", 3.0, trusted=True) == TRUSTED_RELIABILITY
    assert rep.reliability("w", 3.0, eligible=False) == 0.0
    assert task_reliability(0.8, 0.0, 100.0, False, True) == pytest.approx(0.8)


def test_battery_eligibility() -> None:
    assert battery_eligible({}, 20)  # desktop without a battery
    assert battery_eligible({"pct": None}, 20)
    assert battery_eligible({"pct": 50.0, "charging": False}, 20)
    assert not battery_eligible({"pct": 15.0, "charging": False}, 20)
    assert battery_eligible({"pct": 15.0, "charging": True}, 20)  # charging bypasses the floor


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1.0, -float("inf")])
def test_hostile_predicted_times_are_harmless(bad: float) -> None:
    rep = Reputation()
    for _ in range(5):
        rep.record_attempt("w", True, bad)
    lam = rep.failure_rate("w")
    assert math.isfinite(lam) and lam > 0
    r = rep.reliability("w", bad if math.isfinite(bad) else 1.0)
    assert 0.0 <= r <= 1.0


def test_reputation_uses_config_weights() -> None:
    cfg = load_config(overrides=["reputation.weight_timeout=0", "reputation.decay=1"])
    rep = Reputation(cfg.reputation)
    for _ in range(5):
        rep.record_failure("w", "timeout")
    assert rep.rep("w") == pytest.approx(0.5)  # weight 0: timeouts are forgiven


@settings(max_examples=200, deadline=None)
@given(EVENTS, st.floats(0.5, 1.0))
def test_prop_rep_always_strictly_between_0_and_1(events: list[str], decay: float) -> None:
    rep = Reputation(ReputationConfig(decay=decay))
    apply(rep, events)
    assert 0.0 < rep.rep("w") < 1.0


@settings(max_examples=200, deadline=None)
@given(EVENTS, st.floats(0.5, 1.0))
def test_prop_success_never_lowers_and_failure_never_raises(
    events: list[str], decay: float
) -> None:
    rep = Reputation(ReputationConfig(decay=decay))
    apply(rep, events)
    before = rep.rep("w")
    rep.record_success("w")
    assert rep.rep("w") >= before - 1e-12
    for kind in sorted(FAILURE_KINDS):
        before = rep.rep("w")
        rep.record_failure("w", kind)
        assert rep.rep("w") <= before + 1e-12


@settings(max_examples=200, deadline=None)
@given(
    st.lists(st.tuples(st.booleans(), st.floats(-10, 1e4, allow_nan=False)), max_size=40),
    st.floats(0, 1e4),
)
def test_prop_lambda_positive_and_reliability_in_unit_interval(
    attempts: list[tuple[bool, float]], predicted: float
) -> None:
    rep = Reputation()
    for failed, duration in attempts:
        rep.record_attempt("w", failed, duration)
    lam = rep.failure_rate("w")
    assert math.isfinite(lam) and lam > 0
    assert 0.0 <= rep.reliability("w", predicted) <= 1.0


# ------------------------------------------------- warning threshold (unit)


def test_low_reputation_crossing_reported_once_and_rearmed() -> None:
    rep = Reputation(ReputationConfig(decay=1.0))
    crossings = [rep.record_failure("w", "error") for _ in range(6)]
    # rep: 1/3, 1/4 (crossed), 1/5, ... -> exactly one crossing
    assert crossings == [False, True, False, False, False, False]
    apply(rep, ["success"] * 10)  # back above 0.3
    assert rep.rep("w") > 0.3
    crossings = [rep.record_failure("w", "wrong_result") for _ in range(4)]
    assert crossings.count(True) == 1


# ------------------------------------------- dispatcher, scheduler, report


def _harness(n: int = 1, local: bool = False) -> Harness:
    return Harness(n, local=local)


async def test_success_and_failures_feed_lambda_once_per_attempt() -> None:
    h = _harness()
    ok = h.send("w0")
    h.dispatcher.on_result(h.channels["w0"], h.result(ok.attempt_id))
    snap = h.reputation.snapshot("w0")
    assert snap["successes"] == 1 and snap["attempts"] == 1 and snap["rep"] > 0.5
    lost = h.send("w0", tile="s1_r00_c01")
    h.dispatcher.mark_lost(lost, "test")
    snap = h.reputation.snapshot("w0")
    assert snap["failures"]["disconnect"] == 1 and snap["attempts"] == 2
    await h.dispatcher.drain()


async def test_late_result_after_timeout_counts_one_attempt_sample() -> None:
    h = _harness()
    attempt = h.send("w0")
    h.expire(attempt)
    h.dispatcher.on_result(h.channels["w0"], h.result(attempt.attempt_id))
    assert attempt.status == "late_accepted"
    snap = h.reputation.snapshot("w0")
    assert snap["failures"]["timeout"] == 1 and snap["successes"] == 1
    assert snap["attempts"] == 1  # the timeout sample; the late success adds none
    await h.dispatcher.drain()


async def test_reputation_warning_printed_once_when_rep_drops_below_0_3() -> None:
    h = _harness()
    for _ in range(6):
        h.dispatcher.mark_lost(h.send("w0"), "test")
    lines = h.lines("REPUTATION")
    assert len(lines) == 1
    assert re.search(r"REPUTATION +rep=0\.[0-2]\d λ=\S+/s$", lines[0].raw)
    events = h.of_type("reputation_low")
    assert len(events) == 1 and events[0]["worker_id"] == "w0" and events[0]["rep"] < 0.3
    await h.dispatcher.drain()


def test_reputation_line_falls_back_to_ascii() -> None:
    stream = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
    log = NetLog("coord", "normal", "never", stream=stream)
    line = log.local("w0", "REPUTATION", "rep=0.28 λ=0.04/s", sev="warn")
    assert line is not None and line.endswith("rep=0.28 lambda=0.04/s")


async def test_attempt_sent_carries_predicted_reliability() -> None:
    h = _harness(local=True)
    attempt = h.send("w0")
    sent = h.of_type("attempt_sent")[-1]
    expected = 0.5 * math.exp(-CFG.reputation.default_failure_rate_per_s * attempt.predicted_s)
    assert sent["predicted_R"] == pytest.approx(expected, abs=1e-6)
    h.send("local", tile="s1_r00_c01")
    assert h.of_type("attempt_sent")[-1]["predicted_R"] == TRUSTED_RELIABILITY
    h.registry.get("w0").battery = {"pct": 5.0, "charging": False}
    h.send("w0", tile="s1_r01_c00")
    assert h.of_type("attempt_sent")[-1]["predicted_R"] == 0.0
    await h.dispatcher.drain()


async def test_scheduler_skips_low_battery_workers_but_not_charging_or_local() -> None:
    h = _harness(3, local=True)
    sched = Scheduler(CFG, h.registry, h.dispatcher, RoundRobinPolicy(CFG))
    sched.start_job(h.job)
    h.registry.get("w0").battery = {"pct": 5.0, "charging": False}
    h.registry.get("w1").battery = {"pct": 5.0, "charging": True}
    h.registry.get("local").battery = {"pct": 1.0, "charging": False}
    names = {r.worker_id for r in sched.eligible()}
    assert names == {"w1", "w2", "local"}


async def test_scheduler_views_carry_measured_rep_and_lambda() -> None:
    h = _harness(2)
    for i in range(MIN_ATTEMPTS_FOR_RATE):
        h.dispatcher.mark_lost(h.send("w0", tile=f"s1_r00_c0{i}"), "test")
    sched = Scheduler(CFG, h.registry, h.dispatcher, RoundRobinPolicy(CFG))
    assert sched.estimators is h.estimators
    views = {r.worker_id: sched._view(r, 0.0) for r in h.registry.active()}
    assert views["w0"].rep < views["w1"].rep == 0.5
    assert views["w0"].failure_rate_per_s > views["w1"].failure_rate_per_s
    assert views["w1"].failure_rate_per_s == CFG.reputation.default_failure_rate_per_s
    await h.dispatcher.drain()


def test_report_has_rep_final_and_lambda_final() -> None:
    h = _harness(2)
    h.reputation.record_failure("w0", "wrong_result")
    report = build_report(
        h.job, CFG, h.registry, h.dispatcher.traffic, RunTiming(1.0, 1.0), {}, 0, h.estimators
    )
    w0, w1 = report["per_worker"]["w0"], report["per_worker"]["w1"]
    assert w0["rep_final"] < w1["rep_final"] == 0.5
    assert w1["lambda_final"] == CFG.reputation.default_failure_rate_per_s
