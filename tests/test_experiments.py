"""Tests for experiments/run_matrix.py and experiments/plots.py (spec Phase 13)."""

from __future__ import annotations

import builtins
import contextlib
import csv
import importlib.util
import itertools
import json
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests.test_policies import _snapshot

REPO = Path(__file__).resolve().parents[1]
CONFIGS = sorted((REPO / "configs" / "experiments").glob("*.yaml"))


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, REPO / "experiments" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


RM = _load("run_matrix")
PL = _load("plots")
PF = _load("paper_formula")
KD = _load("known_devices")


def _definition(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "name": "e1_test",
        "cluster_profile": "configs/cluster_profiles/hetero5.yaml",
        "repetitions": 2,
        "base_overrides": ["job.type=synthetic"],
        "matrix": {"scheduler.policy": ["local", "tesar"], "scheduler.alpha": [0.0, 1.0]},
        "timeout_s": 60,
    }
    return data | changes


def _plan(tmp_path: Path, only: int | None = None, **changes: Any) -> Any:
    return RM.make_plan(RM.parse_experiment(_definition(**changes)), tmp_path, only)


def _report(policy: str = "tesar", makespan: float = 2.0, **changes: Any) -> dict[str, Any]:
    report: dict[str, Any] = dict.fromkeys(RM.METRICS, 0)
    report |= {"policy": policy, "makespan_s": makespan, "speedup": 1.5, "attempts_total": 10}
    report |= {"output_correct": True, "detection_latency_s": [], "per_worker": {}}
    return report | changes


class FakeRuns:
    """Stands in for real processes; writes ``report.json`` like a run would."""

    def __init__(self, fail: set[tuple[str, int]] | None = None) -> None:
        self.fail = fail or set()
        self.calls: list[tuple[int, str]] = []

    def __call__(self, plan: Any, point: Any, rep: int, run_dir: Path) -> Any:
        self.calls.append((rep, point.point_id))
        if (point.point_id, rep) in self.fail:
            return RM.Outcome(None, 1.0, "boom")
        policy = "local" if point.kind == "baseline" else point.params["scheduler.policy"]
        report = _report(policy, 6.0 if policy == "local" else 2.0)
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "report.json").write_text(json.dumps(report))
        return RM.Outcome(report, 1.0, "", 0.5)


# ---------------------------------------------------------- experiment files


@pytest.mark.parametrize("path", CONFIGS, ids=lambda p: p.stem)
def test_shipped_experiments_are_valid(path: Path) -> None:
    exp = RM.load_experiment(path)
    assert exp.name == path.stem  # the results directory is found from the file name
    assert exp.repetitions >= 5
    points = RM.build_points(exp)
    assert len({p.point_id for p in points}) == len(points)


def test_all_required_experiments_ship() -> None:
    assert {p.stem.split("_")[0] for p in CONFIGS} == {
        *("e1", "e2", "e3", "e4", "e5", "e7", "e8", "e10")
    }


@pytest.mark.parametrize(
    "change",
    [
        {"surprise": 1},
        {"name": "../escape"},
        {"repetitions": 0},
        {"repetitions": True},
        {"timeout_s": -1},
        {"base_overrides": ["no-equals-sign"]},
        {"matrix": {}},
        {"matrix": {"scheduler.alpha": 0.5}},
        {"matrix": {"scheduler.alpha": [0.5, 0.5]}},
        {"matrix": {"cluster.--drop prob": [0.1]}},
        {"local_baseline": "yes"},
    ],
    ids=str,
)
def test_bad_experiment_files_are_refused(change: dict[str, Any]) -> None:
    with pytest.raises(RM.ExperimentError):
        RM.parse_experiment(_definition(**change))


def test_missing_key_is_refused() -> None:
    data = _definition()
    del data["matrix"]
    with pytest.raises(RM.ExperimentError, match="matrix"):
        RM.parse_experiment(data)


def test_points_are_the_cartesian_product_plus_baseline() -> None:
    points = RM.build_points(RM.parse_experiment(_definition(local_baseline=True)))
    assert [p.point_id for p in points] == [
        "policy-local_alpha-0.0",
        "policy-local_alpha-1.0",
        "policy-tesar_alpha-0.0",
        "policy-tesar_alpha-1.0",
        "local_baseline",
    ]
    assert points[3].overrides == ("scheduler.policy=tesar", "scheduler.alpha=1.0")
    assert (points[4].kind, points[4].overrides) == ("baseline", ("scheduler.policy=local",))


def test_cluster_keys_become_worker_options_only(tmp_path: Path) -> None:
    matrix = {"cluster.drop-prob": [0.2], "chunking.adaptive": [False]}
    (point,) = _plan(tmp_path, matrix=matrix).points
    assert point.worker_args == ("--drop-prob", "0.2")
    assert point.overrides == ("chunking.adaptive=false",)


def test_cluster_keys_need_a_lab_mode_profile(tmp_path: Path) -> None:
    with pytest.raises(RM.ExperimentError, match="lab_mode"):
        _plan(
            tmp_path,
            matrix={"cluster.drop-prob": [0.2]},
            cluster_profile="configs/cluster_profiles/homogeneous4.yaml",
        )


@pytest.mark.parametrize(
    "change",
    [
        {"matrix": {"scheduler.alpha": [2.0]}},
        {"matrix": {"scheduler.no_such_key": [1]}},
        {"base_overrides": ["security.state_dir=/somewhere"]},
        {"base_overrides": ["job.image_path=data/images/missing.png"]},
        {"cluster_profile": "configs/cluster_profiles/missing.yaml"},
    ],
    ids=str,
)
def test_every_point_is_checked_before_anything_starts(
    tmp_path: Path, change: dict[str, Any]
) -> None:
    with pytest.raises(RM.ExperimentError):
        _plan(tmp_path, **change)
    assert list(tmp_path.iterdir()) == []


def test_only_selects_one_listed_point(tmp_path: Path) -> None:
    assert [p.number for p in _plan(tmp_path, only=3).selected] == [3]
    with pytest.raises(RM.ExperimentError, match=r"1\.\.4"):
        _plan(tmp_path, only=5)


def test_dry_run_starts_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a dry run must not start a process")

    monkeypatch.setattr(RM.subprocess, "Popen", forbidden)
    config = tmp_path / "e.yaml"
    config.write_text(json.dumps(_definition()))  # JSON is YAML
    runs = tmp_path / "runs"
    assert RM.main([str(config), "--dry-run", "--runs-dir", str(runs)]) == 0
    out = capsys.readouterr().out
    assert "4 points x 2 repetitions = 8 runs" in out and "policy-tesar_alpha-1.0" in out
    assert not runs.exists()


def test_cli_reports_a_bad_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert RM.main([str(tmp_path / "none.yaml")]) == RM.EXIT_USAGE
    assert "cannot read" in capsys.readouterr().err


# ---------------------------------------------------------- running and resuming


def _csv(plan: Any) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = RM.read_rows(plan.out_dir / "results.csv")
    return rows


def test_runs_are_repetition_major_with_the_baseline_first(tmp_path: Path) -> None:
    fake = FakeRuns()
    plan = _plan(tmp_path, matrix={"scheduler.policy": ["tesar", "fastest"]}, local_baseline=True)
    assert RM.run_experiment(plan, fake, 0) == 0
    one_rep = ["local_baseline", "policy-tesar", "policy-fastest"]
    assert fake.calls == [(rep, name) for rep in (0, 1) for name in one_rep]


def test_results_csv_schema_and_measured_speedup(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    RM.run_experiment(plan, FakeRuns(), 0)
    rows = _csv(plan)
    assert len(rows) == 8  # one row per run
    assert set(rows[0]) == {
        *RM.RUN_COLUMNS,
        "scheduler.policy",
        "scheduler.alpha",
        *RM.METRICS,
        *RM.MEASURED_COLUMNS,
    }
    tesar = next(r for r in rows if r["policy"] == "tesar")
    assert (tesar["local_measured_s"], tesar["speedup_measured"]) == ("6.0", "3.0")
    assert (tesar["detection_latency_s"], tesar["per_worker"]) == ("[]", "{}")


def test_resume_skips_finished_runs_and_replaces_failed_rows(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    broken = ("policy-tesar_alpha-0.0", 1)
    assert RM.run_experiment(plan, FakeRuns({broken}), 0) == 1
    failed = [r for r in _csv(plan) if r["status"] == "failed"]
    assert [(r["point_id"], r["rep"], r["error"]) for r in failed] == [(broken[0], "1", "boom")]
    again = FakeRuns()
    assert RM.run_experiment(plan, again, 0) == 0
    assert again.calls == [(1, broken[0])]
    rows = _csv(plan)
    assert len(rows) == 8 and all(r["status"] == "ok" for r in rows)


def test_resume_restores_a_row_lost_by_an_interruption(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    RM.run_experiment(plan, FakeRuns(), 0)
    (plan.out_dir / "results.csv").unlink()
    idle = FakeRuns()
    RM.run_experiment(plan, idle, 0)
    assert idle.calls == [] and len(_csv(plan)) == 8


def test_changed_experiment_does_not_mix_with_old_results(tmp_path: Path) -> None:
    RM.run_experiment(_plan(tmp_path), FakeRuns(), 0)
    more = _plan(tmp_path, repetitions=3)
    RM.run_experiment(more, FakeRuns(), 0)  # extending is allowed
    assert len(_csv(more)) == 12
    with pytest.raises(RM.ExperimentError, match="different version"):
        RM.run_experiment(_plan(tmp_path, timeout_s=61), FakeRuns(), 0)


def test_wrong_output_is_a_finished_run(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    row = RM.make_row(
        plan, plan.points[0], 0, RM.Outcome(_report(output_correct=False), 1.0, "exit status 1")
    )
    assert (row["status"], row["output_correct"]) == ("ok", False)


def test_unused_attempt_time_from_events(tmp_path: Path) -> None:
    def sent(t: float, attempt: str, purpose: str) -> dict[str, Any]:
        return {"t": t, "type": "attempt_sent", "attempt_id": attempt, "purpose": purpose}

    events = [
        sent(0.0, "used", "primary"),
        sent(0.0, "slow", "replica"),
        sent(1.0, "dropped", "primary"),
        sent(1.0, "check", "verify"),  # verification has its own metric
        sent(5.0, "open", "primary"),
        {"t": 2.0, "type": "attempt_result", "attempt_id": "used", "status": "ok"},
        {"t": 2.5, "type": "attempt_cancelled", "attempt_id": "slow"},
        {"t": 3.0, "type": "attempt_late", "attempt_id": "slow"},
        {"t": 4.0, "type": "attempt_timeout", "attempt_id": "dropped"},
        {"t": 6.0, "type": "job_finished"},
    ]
    (tmp_path / "events.jsonl").write_text("\n".join(map(json.dumps, events)))
    assert RM.unused_attempt_s(tmp_path) == pytest.approx(2.5 + 3.0 + 1.0)
    assert RM.unused_attempt_s(tmp_path / "missing") is None


@pytest.mark.e2e
def test_e2e_real_run_leaves_no_secret_behind(tmp_path: Path) -> None:
    plan = _plan(
        tmp_path,
        repetitions=1,
        base_overrides=["job.type=synthetic", "job.synthetic_tasks=12"],
        matrix={"scheduler.policy": ["fastest"], "cluster.net-delay-ms": [1]},
    )
    assert RM.run_experiment(plan, pause_s=0) == 0
    (row,) = _csv(plan)
    assert (row["status"], row["output_correct"], row["seed"]) == ("ok", "True", str(plan.seed))
    assert row["n_workers_remote"] == "5"
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert not [p for p in files if p.suffix in {".join", ".pem", ".key"}]
    join_code = re.compile(rb"MDC1\.[A-Za-z0-9_-]{32,}")
    assert not [p for p in files if join_code.search(p.read_bytes())]
    assert not [p for p in files if p.name in {"devices.json", "admin_token"}]


# ---------------------------------------------------------- statistics


def test_mean_ci_matches_a_hand_computed_example() -> None:
    # 2,4,4,4,6: mean 4, s = sqrt(8/4) = 1.41421, t(0.975, 4) = 2.77645
    est = PL.mean_ci([2.0, 4.0, 4.0, 4.0, 6.0])
    assert est.mean == 4.0 and est.n == 5
    assert est.high - est.mean == pytest.approx(1.75598, abs=1e-4)
    assert est.mean - est.low == pytest.approx(1.75598, abs=1e-4)


def test_single_run_has_no_interval() -> None:
    est = PL.mean_ci([3.0])
    assert (est.mean, est.low, est.high, est.yerr) == (3.0, None, None, (0.0, 0.0))


def test_wilson_interval_is_honest_when_all_runs_agree() -> None:
    est = PL.wilson(10, 10)
    assert est.mean == est.high == 1.0
    assert est.low == pytest.approx(0.7225, abs=1e-3)  # 10 / (10 + 1.96^2)
    half = PL.wilson(5, 10)
    assert (half.low, half.high) == (
        pytest.approx(0.2366, abs=1e-3),
        pytest.approx(0.7634, abs=1e-3),
    )


# ---------------------------------------------------------- figures


FIGURES = {
    "e1": ["e1_failures_by_policy", "e1_makespan_by_policy"],
    "e2": ["e2_pareto", "e2_tradeoff_curve"],
    "e3": ["e3_makespan_vs_failures", "e3_wasted_vs_failures"],
    "e4": ["e4_chunking"],
    "e5": ["e5_verification"],
}


def _fill(plan: Any, fail_first: bool = False) -> None:
    """Synthetic results for every run of a plan, through the real CSV writer."""
    plan.out_dir.mkdir(parents=True)
    for i, (rep, point) in enumerate(RM.schedule(plan)):
        report = _report(
            "local" if point.kind == "baseline" else "tesar",
            2.0 + rep + i % 3,
            attempts_timeout=i % 3,
            detection_latency_s=[0.5 + rep],
            messages_sent=100 + i,
        )
        failed = fail_first and i == 0
        outcome = RM.Outcome(None, 1.0, "boom") if failed else RM.Outcome(report, 1.0, "", 0.5)
        RM.store_row(plan, RM.make_row(plan, point, rep, outcome))


@pytest.mark.parametrize("kind", sorted(FIGURES))
def test_figures_of_each_experiment(tmp_path: Path, kind: str) -> None:
    (config,) = [p for p in CONFIGS if p.stem.startswith(f"{kind}_")]
    exp = RM.load_experiment(config)
    points = RM.build_points(exp)
    profile = RM.local_cluster.load_profile(exp.cluster_profile)
    exp = RM.dataclasses.replace(exp, repetitions=2)
    plan = RM.Plan(exp, profile, points, 42, tmp_path / exp.name, points)
    _fill(plan)
    assert PL.main([str(plan.out_dir)]) == 0
    fig_dir = plan.out_dir / "figures"
    assert sorted(p.name for p in fig_dir.iterdir()) == sorted(
        f"{name}.{ext}" for name in FIGURES[kind] for ext in ("png", "pdf")
    )
    assert all(p.stat().st_size > 2000 for p in fig_dir.iterdir())


def test_summary_counts_failed_runs_but_does_not_average_them(tmp_path: Path) -> None:
    plan = _plan(tmp_path, repetitions=3)
    _fill(plan, fail_first=True)
    rows = PL.load_rows(plan.out_dir)
    with PL.write_summary(plan.out_dir, rows).open(newline="") as fh:
        lines = [r for r in csv.DictReader(fh) if r["point_id"] == plan.points[0].point_id]
    by_metric = {r["metric"]: r for r in lines}
    makespan = by_metric["makespan_s"]
    assert (makespan["n_values"], makespan["runs"], makespan["failed"]) == ("2", "3", "1")
    rate = by_metric["output_correct_rate"]  # the failed run counts as not correct
    assert float(rate["mean"]) == pytest.approx(2 / 3, abs=1e-4) and rate["n_values"] == "3"


def test_estimated_speedup_is_labelled_as_such() -> None:
    row = {"status": "ok", "kind": "matrix", "speedup_measured": ""}
    assert "estimated" in PL.speedup_metric([row])[1]
    assert "measured" in PL.speedup_metric([row | {"speedup_measured": "2"}])[1]


def test_plots_without_results_fail_cleanly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert PL.main([str(tmp_path)]) == 2
    assert "cannot read results" in capsys.readouterr().err


# ---------------------------------------------------------- E7


def test_learned_reputation_replaces_only_remote_workers() -> None:
    start = _snapshot(4)
    final = {w["name"]: {"rep_final": 0.11, "lambda_final": 0.22} for w in start["workers"]}
    learned = PL.with_learned_reputation(start, {"per_worker": final})
    assert {w["rep"] for w in learned["workers"] if not w.get("trusted")} == {0.11}
    assert [w["rep"] for w in learned["workers"] if w.get("trusted")] == [0.5]
    assert 0.11 not in {w["rep"] for w in start["workers"]}  # the input is not modified


@pytest.mark.skipif(PL.milp.import_pulp() is None, reason="pulp is optional")
def test_e7_gaps_and_figure(tmp_path: Path) -> None:
    plan = _plan(tmp_path, name="e7_test", repetitions=1, matrix={"scheduler.alpha": [0.5]})
    _fill(plan)
    run_dir = plan.out_dir / "alpha-0.5" / "rep0"
    run_dir.mkdir(parents=True)
    (run_dir / "snapshot.json").write_text(json.dumps(_snapshot(6)))
    (run_dir / "report.json").write_text(json.dumps(_report()))
    assert PL.main([str(plan.out_dir)]) == 0
    with (plan.out_dir / "gaps.csv").open(newline="") as fh:
        gaps = list(csv.DictReader(fh))
    assert {(g["speed_ref"], g["reputation"]) for g in gaps} == {
        (s, r) for s in ("per_task", "total") for r in ("job start", "learned")
    }
    assert all(float(g["gap_pct"]) >= 0 and g["optimal"] == "True" for g in gaps)
    assert (plan.out_dir / "figures" / "e7_milp_gap.png").is_file()


# ---------------------------------------------------------- the paper's objective


@pytest.mark.parametrize("alpha", [0.0, 0.6, 0.9, 1.0])
def test_paper_objective_matches_brute_force(alpha: float) -> None:
    """Equation (15) with its limit (17), against every possible assignment."""
    pulp = pytest.importorskip("pulp")
    inst = PF.milp.load_instance(_snapshot(4), alpha)
    rep = {d.worker_id: d.rep for d in inst.devices}

    def value(assignment: dict[str, str]) -> float:
        saved = 1 - PF.milp.score(inst, assignment).makespan_s / inst.m_ref()
        if saved <= 0:
            return float("-inf")
        return float(alpha * saved + (1 - alpha) * sum(rep[w] for w in assignment.values()))

    tasks = [t.task_id for t in inst.tasks]
    options = itertools.product(rep, repeat=len(tasks))
    best = max(value(dict(zip(tasks, choice, strict=True))) for choice in options)
    assert value(PF.solve_paper(inst, pulp)) == pytest.approx(best, abs=1e-4)


def test_paper_comparison_from_saved_jobs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("pulp")
    monkeypatch.setattr(PF, "ALPHAS", [0.0, 1.0])
    monkeypatch.setattr(PF, "ProcessPoolExecutor", lambda _n: contextlib.nullcontext(builtins))
    assert PF.main([str(tmp_path)]) == 2
    for rep in range(2):
        run_dir = tmp_path / f"rep{rep}"
        run_dir.mkdir()
        (run_dir / "snapshot.json").write_text(json.dumps(_snapshot(4)))
        (run_dir / "report.json").write_text(json.dumps({"per_worker": {}}))
    assert PF.main([str(tmp_path)]) == 0
    rows = list(csv.DictReader((tmp_path / "paper_formula.csv").read_text().splitlines()))
    defaults = [r for r in rows if r["compared_at"].startswith("default")]
    assert len(defaults) == 6 and all(r["jobs"] == "2" for r in defaults)


def test_judge_uses_the_configured_faults_not_the_reputation() -> None:
    snap = _snapshot(1)
    snap["workers"][1]["name"] = "dropper-phone"
    inst = PF.milp.load_instance(snap)
    _speedup, all_ok = PF.judge(inst, {"t0": snap["workers"][1]["worker_id"]})
    assert all_ok == pytest.approx(0.8)


# ----------------------------------------------------------------- E9: known devices


def test_known_devices_pairs_jobs_of_the_same_round() -> None:
    times = {"known": 2.0, "restarted": 3.0, "forgotten": 5.0, "round_robin": 4.0, "fastest": 4.5}
    rows = [
        {
            "profile": "p",
            "session": 0,
            "round": r,
            "variant": v,
            "makespan_s": t + 10 * r,  # the laptop gets slower: pairs must not notice
            "replicas": 0,
            "failed_attempts": 0,
            "output_correct": r != 2,
        }
        for r in (1, 2)
        for v, t in times.items()
    ]
    rows.append({**rows[0], "round": 0, "variant": "warm_up_1", "makespan_s": 999.0})
    table = {line["variant"]: line for line in KD.summarize(rows)}
    assert table["forgotten"]["restarted_minus_this_s"].mean == pytest.approx(-2.0)
    assert table["known"]["restarted_minus_this_s"].high == pytest.approx(1.0)
    assert table["restarted"]["restarted_minus_this_s"] is None
    assert table["restarted"]["makespan_s"].mean == pytest.approx(18.0)
    assert (table["fastest"]["jobs"], table["fastest"]["correct"]) == (2, 1)
