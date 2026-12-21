"""Run an experiment matrix and collect ``results.csv`` (spec Phase 13).

An experiment file (``configs/experiments/*.yaml``) names a cluster profile, a
number of repetitions and a *matrix*: every combination of the listed values is
one **point**, and each point runs once per repetition. A matrix key is either a
configuration key (``scheduler.alpha``) or ``cluster.<flag>``, which becomes an
option of every worker (``cluster.drop-prob`` -> ``--drop-prob``).

**One run** is a real headless coordinator process plus the emulated cluster of
``scripts/local_cluster.py``, over TLS on loopback:

* a fresh port and a fresh temporary state directory (certificate, enrolled
  devices), so no reputation or registry leaks from one run into the next. The
  directory lies outside ``runs/`` and is deleted afterwards: secrets never
  reach the results;
* the workers are enrolled *before* the coordinator starts, so it never has to
  notice a changed device registry half-way;
* the coordinator and the cluster both use the seed ``experiment.seed + rep``.

Runs go one after another, never in parallel: they would compete for the same
CPU and spoil each other's timings. The order is repetition-major (every point
once, then every point again), so an interrupted experiment holds balanced data
and slow drift of the laptop is spread over all points. Running the same command
again resumes: runs with a ``report.json`` are skipped, failed ones are retried.

Usage::

    python experiments/run_matrix.py configs/experiments/e1_baselines.yaml
    python experiments/run_matrix.py CONFIG --dry-run      # list the points, start nothing
    python experiments/run_matrix.py CONFIG --only 3       # only point 3 of that list
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import dataclasses
import itertools
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
for _path in (ROOT, ROOT / "scripts"):  # the project is run from a checkout, not installed
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import local_cluster  # noqa: E402

from mdc.common.config import Config, ConfigError, load_config  # noqa: E402

EXIT_OK = 0
EXIT_FAILED_RUNS = 1
EXIT_USAGE = 2
MAX_REPETITIONS = 100
PAUSE_S = 1.0  # between runs: lets sockets and CPU settle
START_TIMEOUT_S = 30.0
WAIT_WORKERS_S = 60.0
KILL_GRACE_S = 90.0  # on top of the job's own timeout: start-up, reference image, shutdown
CLUSTER_PREFIX = "cluster."
CONFIG_KEYS = {
    "name",
    "cluster_profile",
    "repetitions",
    "base_overrides",
    "matrix",
    "timeout_s",
    "local_baseline",
}
REQUIRED_KEYS = {"name", "cluster_profile", "repetitions", "matrix", "timeout_s"}
NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
FLAG_RE = re.compile(r"[a-z][a-z0-9-]{0,40}")
# Owned by the runner: letting a config set them would break the isolation of runs.
RESERVED_KEYS = {
    "network.tcp_port",
    "network.coordinator_bind",
    "network.beacon_modes",
    "security.state_dir",
    "job.output_dir",
}

RUN_COLUMNS = ["experiment", "point_id", "rep", "kind", "status", "wall_s", "error"]
# Spec 11.3, in its order. Lists and per_worker are stored as JSON text.
METRICS = [
    "job_id",
    "policy",
    "alpha",
    "kappa",
    "adaptive_chunking",
    "verification_enabled",
    "replication",
    "seed",
    "image",
    "blur_iterations",
    "n_tiles",
    "n_workers_remote",
    "makespan_s",
    "local_estimate_s",
    "speedup",
    "attempts_total",
    "attempts_ok",
    "attempts_timeout",
    "attempts_lost",
    "attempts_error",
    "attempts_late",
    "attempts_cancelled",
    "wasted_work_s",
    "replicas",
    "verifications",
    "verification_mismatches",
    "verification_overhead_pct",
    "tiebreaks",
    "free_replica_matches",
    "repaired_tasks",
    "quarantined",
    "idle_baseline_w",
    "reliability_target",
    "max_replicas",
    "allow_local",
    "detection_latency_s",
    "wrong_results_reached_final",
    "output_correct",
    "differing_pixels",
    "messages_sent",
    "bytes_sent",
    "bytes_received",
    "avg_chunk_tiles",
    "per_worker",
]
# Not in 11.3. ``wasted_work_s`` only knows the compute time a worker *reported*, and a
# dropped, crashed or cancelled attempt never reports any: it stays 0 in most runs.
MEASURED_COLUMNS = ["unused_attempt_s", "local_measured_s", "speedup_measured"]
END_EVENTS = {"attempt_timeout", "attempt_lost", "attempt_cancelled", "attempt_result"}
USED_STATUS = {"ok", "late_accepted"}


class ExperimentError(ValueError):
    """The experiment file (or its results directory) cannot be used."""


@dataclass(frozen=True)
class Experiment:
    """A parsed experiment file."""

    name: str
    cluster_profile: Path
    repetitions: int
    base_overrides: tuple[str, ...]
    matrix: dict[str, list[Any]]
    timeout_s: float
    local_baseline: bool


@dataclass(frozen=True)
class Point:
    """One combination of matrix values (or the local baseline)."""

    number: int  # as listed by --dry-run, from 1
    point_id: str  # directory name
    params: dict[str, Any]
    overrides: tuple[str, ...]  # --set KEY=VALUE for the coordinator
    worker_args: tuple[str, ...]  # extra options of every worker
    kind: str = "matrix"  # or "baseline"


@dataclass(frozen=True)
class Outcome:
    """What one run produced: a report, or the reason there is none."""

    report: dict[str, Any] | None
    wall_s: float | None
    error: str = ""
    unused_attempt_s: float | None = None


@dataclass
class Plan:
    """Everything needed to execute an experiment."""

    experiment: Experiment
    profile: local_cluster.Profile
    points: list[Point]
    seed: int
    out_dir: Path
    selected: list[Point] = field(default_factory=list)


# ------------------------------------------------------------ parsing


def _scalar_text(value: Any) -> str:
    """A matrix value as ``--set`` text (YAML spelling for booleans and null)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    return str(value)


def _check_matrix(matrix: Any) -> dict[str, list[Any]]:
    if not isinstance(matrix, dict) or not matrix:
        raise ExperimentError("matrix must be a non-empty mapping of key -> list of values")
    for key, values in matrix.items():
        if not isinstance(key, str) or not isinstance(values, list) or not values:
            raise ExperimentError(f"matrix {key!r} must be a non-empty list of values")
        if any(isinstance(v, (dict, list)) for v in values):
            raise ExperimentError(f"matrix {key!r}: values must be plain numbers, text or booleans")
        if len({_scalar_text(v) for v in values}) != len(values):
            raise ExperimentError(f"matrix {key!r} lists a value twice")
        if key.startswith(CLUSTER_PREFIX) and not FLAG_RE.fullmatch(key[len(CLUSTER_PREFIX) :]):
            raise ExperimentError(f"matrix {key!r}: not a worker option name")
    return matrix


def parse_experiment(data: Any) -> Experiment:
    """Validate the YAML content of an experiment file (unknown keys are refused)."""
    if not isinstance(data, dict):
        raise ExperimentError("an experiment file must be a mapping")
    unknown = set(data) - CONFIG_KEYS
    missing = REQUIRED_KEYS - set(data)
    if unknown or missing:
        raise ExperimentError(
            f"unknown keys {sorted(map(str, unknown))}, missing keys {sorted(missing)}"
        )
    name, reps, timeout = data["name"], data["repetitions"], data["timeout_s"]
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise ExperimentError("name must be lower-case letters, digits, '_' or '-'")
    if type(reps) is not int or not 1 <= reps <= MAX_REPETITIONS:
        raise ExperimentError(f"repetitions must be 1..{MAX_REPETITIONS}")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ExperimentError("timeout_s must be a positive number")
    base = data.get("base_overrides") or []
    if not isinstance(base, list) or not all(isinstance(o, str) and "=" in o for o in base):
        raise ExperimentError("base_overrides must be a list of 'key=value' strings")
    baseline = data.get("local_baseline", False)
    if not isinstance(baseline, bool):
        raise ExperimentError("local_baseline must be true or false")
    if not isinstance(data["cluster_profile"], str):
        raise ExperimentError("cluster_profile must be a path")
    return Experiment(
        name=name,
        cluster_profile=ROOT / data["cluster_profile"],
        repetitions=reps,
        base_overrides=tuple(base),
        matrix=_check_matrix(data["matrix"]),
        timeout_s=float(timeout),
        local_baseline=baseline,
    )


def load_experiment(path: Path) -> Experiment:
    """Read and validate one experiment file."""
    try:
        return parse_experiment(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, yaml.YAMLError) as exc:
        raise ExperimentError(f"cannot read {path}: {exc}") from exc


def point_id(params: dict[str, Any]) -> str:
    """Readable directory name, e.g. ``policy-tesar_alpha-0.5``."""
    parts = [f"{key.rsplit('.', 1)[-1]}-{_scalar_text(value)}" for key, value in params.items()]
    return re.sub(r"[^A-Za-z0-9._-]+", "-", "_".join(parts))


def build_points(exp: Experiment) -> list[Point]:
    """The cartesian product of the matrix, plus the local baseline if requested."""
    points: list[Point] = []
    keys = list(exp.matrix)
    for number, values in enumerate(itertools.product(*exp.matrix.values()), 1):
        params = dict(zip(keys, values, strict=True))
        overrides = [
            f"{k}={_scalar_text(v)}" for k, v in params.items() if not k.startswith(CLUSTER_PREFIX)
        ]
        worker_args: list[str] = []
        for key, value in params.items():
            if key.startswith(CLUSTER_PREFIX):
                worker_args += [f"--{key[len(CLUSTER_PREFIX) :]}", _scalar_text(value)]
        points.append(Point(number, point_id(params), params, tuple(overrides), tuple(worker_args)))
    if exp.local_baseline:
        points.append(
            Point(
                len(points) + 1,
                "local_baseline",
                {},
                ("scheduler.policy=local",),
                (),
                kind="baseline",
            )
        )
    if len({p.point_id for p in points}) != len(points):
        raise ExperimentError("two matrix points would share one directory name")
    return points


def resolve_overrides(exp: Experiment, point: Point) -> list[str]:
    """Base overrides, then the point's own (later ones win). The image path becomes absolute."""
    out: list[str] = []
    for item in (*exp.base_overrides, *point.overrides):
        key, _, value = item.partition("=")
        if key in RESERVED_KEYS:
            raise ExperimentError(f"{key} is set by the runner for every run")
        out.append(f"{key}={ROOT / value}" if key == "job.image_path" else item)
    return out


def make_plan(exp: Experiment, runs_dir: Path, only: int | None = None) -> Plan:
    """Check every point (configuration, profile, image) before anything is started."""
    try:
        profile = local_cluster.load_profile(exp.cluster_profile)
    except (OSError, local_cluster.ProfileError, yaml.YAMLError) as exc:
        raise ExperimentError(f"cluster profile {exp.cluster_profile}: {exc}") from exc
    points = build_points(exp)
    seed = 0
    for point in points:
        if point.worker_args and not profile.lab_mode:
            raise ExperimentError("cluster.* matrix keys need a profile with lab_mode: true")
        try:
            cfg: Config = load_config(None, resolve_overrides(exp, point))
        except ConfigError as exc:
            raise ExperimentError(f"point {point.number} ({point.point_id}): {exc}") from exc
        if cfg.job.type == "image" and not Path(cfg.job.image_path).is_file():
            raise ExperimentError(
                f"image {cfg.job.image_path} not found: run python scripts/make_test_images.py"
            )
        seed = cfg.experiment.seed
    selected = points if only is None else [p for p in points if p.number == only]
    if not selected:
        raise ExperimentError(f"--only must be 1..{len(points)}")
    return Plan(exp, profile, points, seed, runs_dir / exp.name, selected)


# ------------------------------------------------------------ one run


def free_port() -> int:
    """A TCP port that is free right now."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def coordinator_argv(plan: Plan, point: Point, port: int, state: Path, run_dir: Path) -> list[str]:
    """Command line of the run's coordinator (``--seed`` is the caller's ``--set``)."""
    n_workers = len(plan.profile.workers)
    settings = [
        # Everything arrives from one address; twice the workers leaves room for a
        # flaky one that reconnects before its old connection is cleaned up.
        f"network.max_connections_per_ip={2 * n_workers + 2}",
        *resolve_overrides(plan.experiment, point),
        "network.beacon_modes=[]",
        f"security.state_dir={state}",
    ]
    return [
        sys.executable,
        "-m",
        "mdc.coordinator",
        "--headless",
        "--no-color",
        "--run-job",
        "--exit-after-job",
        "--wait-workers",
        str(n_workers),
        "--wait-timeout-s",
        str(WAIT_WORKERS_S),
        "--job-timeout-s",
        str(plan.experiment.timeout_s),
        "--bind",
        "127.0.0.1",
        "--port",
        str(port),
        "--output-dir",
        str(run_dir),
        *(arg for item in settings for arg in ("--set", item)),
    ]


def _wait_listening(proc: subprocess.Popen[bytes], console: Path) -> None:
    """Return once the coordinator's banner is out (it is printed after the port is bound)."""
    deadline = time.monotonic() + START_TIMEOUT_S
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise ExperimentError(f"the coordinator exited at start-up (status {proc.returncode})")
        if b"Listening on:" in console.read_bytes():
            return
        time.sleep(0.05)
    raise ExperimentError("the coordinator did not start listening")


def _stop(proc: subprocess.Popen[bytes]) -> None:
    """Terminate one process of ours, then kill it if it does not react."""
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
    proc.wait()


def read_report(run_dir: Path) -> dict[str, Any] | None:
    """The run's ``report.json``, or ``None`` if it is missing or unreadable."""
    try:
        data = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def unused_attempt_s(run_dir: Path) -> float | None:
    """Seconds devices were held by work attempts whose result was not used.

    From ``events.jsonl``: for every primary or replica attempt without an accepted
    result, the time from sending it until it timed out, was lost, was cancelled or
    was answered unusably (or until the job ended). This is wall time including queue
    and transfer, not compute time, and it counts losing replicas.
    """
    sent: dict[str, float] = {}
    ended: dict[str, float] = {}
    used: set[str] = set()
    last = 0.0
    try:
        lines = (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
        for line in lines:
            event = json.loads(line)
            kind, attempt, now = event["type"], event.get("attempt_id"), float(event["t"])
            if kind == "attempt_sent" and event["purpose"] in {"primary", "replica"}:
                sent[attempt] = now
            elif kind in END_EVENTS and attempt in sent:
                ended.setdefault(attempt, now)
                if kind == "attempt_result" and event["status"] in USED_STATUS:
                    used.add(attempt)
            elif kind == "job_finished":
                last = now
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return round(sum(max(0.0, ended.get(a, last) - t) for a, t in sent.items() if a not in used), 4)


def execute_run(plan: Plan, point: Point, rep: int, run_dir: Path) -> Outcome:
    """Start the coordinator and the cluster, wait for the job, stop everything."""
    if run_dir.exists():
        shutil.rmtree(run_dir)  # left by a failed attempt of this very run
    run_dir.mkdir(parents=True)
    console = run_dir / "coordinator-console.log"
    seed = plan.seed + rep
    started = time.monotonic()
    error = ""
    with tempfile.TemporaryDirectory(prefix="mdc-exp-") as tmp_name:
        tmp = Path(tmp_name)
        port = free_port()
        address = f"127.0.0.1:{port}"
        joins = local_cluster.prepare(plan.profile, tmp / "state", tmp, address)
        argv = coordinator_argv(plan, point, port, tmp / "state", run_dir)
        argv += ["--set", f"experiment.seed={seed}"]
        env = {k: v for k, v in os.environ.items() if k != "MDC_JOIN_CODE"}
        env["PYTHONPATH"] = str(ROOT)
        workers: dict[str, subprocess.Popen[bytes]] = {}
        with console.open("wb") as out:
            coordinator = subprocess.Popen(
                argv, cwd=ROOT, env=env, stdout=out, stderr=subprocess.STDOUT
            )
        try:
            _wait_listening(coordinator, console)
            workers = local_cluster.launch(
                plan.profile, joins, tmp, address, seed, point.worker_args
            )
            status = coordinator.wait(WAIT_WORKERS_S + plan.experiment.timeout_s + KILL_GRACE_S)
            if status != 0:
                error = f"coordinator exit status {status}"
        except subprocess.TimeoutExpired:
            error = "the run exceeded its time limit"
        except ExperimentError as exc:
            error = str(exc)
        finally:
            _stop(coordinator)
            local_cluster.stop_all(workers)
            logs = tmp / "cluster_logs"
            if logs.is_dir():  # worker logs hold no secrets; the join files stay behind
                shutil.copytree(logs, run_dir / "cluster_logs", dirs_exist_ok=True)
    report = read_report(run_dir)
    if report is None and not error:
        error = "no report.json"
    wall = round(time.monotonic() - started, 2)
    return Outcome(report, wall, error, unused_attempt_s(run_dir))


# ------------------------------------------------------------ results.csv


def fieldnames(plan: Plan) -> list[str]:
    """Columns: run identity, every matrix key, every 11.3 metric, measured speed-up."""
    return [*RUN_COLUMNS, *plan.experiment.matrix, *METRICS, *MEASURED_COLUMNS]


def _cell(value: Any) -> Any:
    """Lists and dicts as compact JSON; ``None`` as an empty cell."""
    if isinstance(value, (dict, list)):
        return json.dumps(value, separators=(",", ":"))
    return "" if value is None else value


def make_row(plan: Plan, point: Point, rep: int, outcome: Outcome) -> dict[str, Any]:
    """One ``results.csv`` row. A run without a report is ``failed``; a run whose output
    is wrong is still ``ok`` (it finished) with ``output_correct`` = False."""
    report = outcome.report or {}
    row: dict[str, Any] = {
        "experiment": plan.experiment.name,
        "point_id": point.point_id,
        "rep": rep,
        "kind": point.kind,
        "status": "ok" if outcome.report is not None else "failed",
        "wall_s": _cell(outcome.wall_s),
        "error": outcome.error,
    }
    row.update({k: _scalar_text(v) for k, v in point.params.items()})
    row.update({k: _cell(report.get(k)) for k in METRICS})
    row["unused_attempt_s"] = _cell(outcome.unused_attempt_s if report else None)
    return row


def read_rows(path: Path) -> list[dict[str, str]]:
    """The rows of a ``results.csv`` (none if it does not exist yet)."""
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def write_rows(path: Path, columns: Sequence[str], rows: Sequence[dict[str, Any]]) -> None:
    """Replace ``results.csv`` in one step, so an interruption never truncates it."""
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, columns, restval="")
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(path)


def add_measured_speedup(rows: Sequence[dict[str, Any]]) -> None:
    """Fill ``local_measured_s`` and ``speedup_measured`` from the ``policy=local`` run of
    the same repetition (same seed, same laptop, minutes apart)."""
    local = {
        str(r["rep"]): float(r["makespan_s"])
        for r in rows
        if r["policy"] == "local" and r["status"] == "ok" and r["makespan_s"] != ""
    }
    for row in rows:
        base = local.get(str(row["rep"]))
        done = base is not None and row["status"] == "ok" and float(row["makespan_s"] or 0) > 0
        row["local_measured_s"] = base if base is not None else ""
        row["speedup_measured"] = (
            round(base / float(row["makespan_s"]), 4) if done and base is not None else ""
        )


def store_row(plan: Plan, row: dict[str, Any]) -> None:
    """Add one run's row, replacing an earlier (failed) row of the same run."""
    path = plan.out_dir / "results.csv"
    key = (row["point_id"], str(row["rep"]))
    rows: list[dict[str, Any]] = [
        dict(r) for r in read_rows(path) if (r["point_id"], r["rep"]) != key
    ]
    rows.append(row)
    add_measured_speedup(rows)
    write_rows(path, fieldnames(plan), rows)


# ------------------------------------------------------------ whole experiment


def check_same_experiment(plan: Plan) -> None:
    """Refuse to resume into results that another version of the file produced.

    The repetition count may change (more repetitions extend an experiment)."""
    exp = plan.experiment
    definition = dataclasses.asdict(exp) | {"cluster_profile": exp.cluster_profile.name}
    definition.pop("repetitions")
    definition["base_overrides"] = list(exp.base_overrides)
    path = plan.out_dir / "experiment.json"
    if path.exists():
        if json.loads(path.read_text(encoding="utf-8")) != definition:
            raise ExperimentError(
                f"{plan.out_dir} holds results of a different version of this experiment; "
                "move that directory away or use --runs-dir"
            )
        return
    plan.out_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(definition, indent=1), encoding="utf-8")


def schedule(plan: Plan) -> Iterator[tuple[int, Point]]:
    """Repetition-major order; within a repetition the baseline comes first."""
    ordered = sorted(plan.selected, key=lambda p: p.kind != "baseline")
    for rep in range(plan.experiment.repetitions):
        for point in ordered:
            yield rep, point


def _summary(row: dict[str, Any]) -> str:
    if row["status"] != "ok":
        return f"FAILED ({row['error']})"
    failed = sum(int(row[k] or 0) for k in ("attempts_timeout", "attempts_lost", "attempts_error"))
    correct = "correct" if row["output_correct"] is True else "INCORRECT"
    return (
        f"makespan {row['makespan_s']} s, {failed} of {row['attempts_total']} attempts failed, "
        f"output {correct}, wall {row['wall_s']} s"
    )


def run_experiment(
    plan: Plan,
    execute: Callable[[Plan, Point, int, Path], Outcome] = execute_run,
    pause_s: float = PAUSE_S,
) -> int:
    """Run everything that is not done yet; returns the number of failed runs."""
    check_same_experiment(plan)
    total = plan.experiment.repetitions * len(plan.selected)
    known = {(r["point_id"], r["rep"]) for r in read_rows(plan.out_dir / "results.csv")}
    failed = 0
    for index, (rep, point) in enumerate(schedule(plan), 1):
        label = f"[{index}/{total}] {point.point_id} rep{rep}"
        run_dir = plan.out_dir / point.point_id / f"rep{rep}"
        done = read_report(run_dir)
        if done is not None:
            if (point.point_id, str(rep)) not in known:  # interrupted before its row was written
                found = Outcome(done, None, "", unused_attempt_s(run_dir))
                store_row(plan, make_row(plan, point, rep, found))
            print(f"{label}: already done, skipped", flush=True)
            continue
        outcome = execute(plan, point, rep, run_dir)
        row = make_row(plan, point, rep, outcome)
        store_row(plan, row)
        failed += row["status"] != "ok"
        print(f"{label}: {_summary(row)}", flush=True)
        time.sleep(pause_s)
    return failed


def describe(plan: Plan) -> str:
    """The ``--dry-run`` listing."""
    exp = plan.experiment
    runs = exp.repetitions * len(plan.selected)
    lines = [
        f"{exp.name}: {len(plan.selected)} points x {exp.repetitions} repetitions = {runs} runs, "
        f"{len(plan.profile.workers)} workers ({exp.cluster_profile.name}), "
        f"seeds {plan.seed}..{plan.seed + exp.repetitions - 1}",
        f"base: {' '.join(exp.base_overrides) or '(defaults)'}",
    ]
    for p in plan.selected:
        extra = f"  workers: {' '.join(p.worker_args)}" if p.worker_args else ""
        lines.append(f"  {p.number:>3}  {p.point_id}  [{' '.join(p.overrides)}]{extra}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    """Command-line options."""
    p = argparse.ArgumentParser(description="Run an experiment matrix (see docs/EXPERIMENTS.md)")
    p.add_argument("config", type=Path, help="configs/experiments/<name>.yaml")
    p.add_argument("--dry-run", action="store_true", help="check and list the runs, start nothing")
    p.add_argument("--only", type=int, default=None, metavar="N", help="only point N of the list")
    p.add_argument("--repetitions", type=int, default=None, help="override the file's repetitions")
    p.add_argument(
        "--set",
        dest="overrides",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="extra base override (a smaller image for a quick trial; use another --runs-dir)",
    )
    p.add_argument("--runs-dir", type=Path, default=ROOT / "runs")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point; exit status 1 if a run failed, 2 for a bad experiment file."""
    args = build_parser().parse_args(argv)
    try:
        exp = load_experiment(args.config)
        exp = dataclasses.replace(exp, base_overrides=(*exp.base_overrides, *args.overrides))
        if args.repetitions is not None:
            if not 1 <= args.repetitions <= MAX_REPETITIONS:
                raise ExperimentError(f"--repetitions must be 1..{MAX_REPETITIONS}")
            exp = dataclasses.replace(exp, repetitions=args.repetitions)
        plan = make_plan(exp, args.runs_dir.resolve(), args.only)
        print(describe(plan), flush=True)
        if args.dry_run:
            return EXIT_OK
        failed = run_experiment(plan)
    except ExperimentError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except KeyboardInterrupt:
        print("\nInterrupted: run the same command again to continue.", file=sys.stderr)
        return EXIT_FAILED_RUNS
    print(f"results: {plan.out_dir / 'results.csv'} ({failed} failed)")
    return EXIT_FAILED_RUNS if failed else EXIT_OK


if __name__ == "__main__":
    with contextlib.suppress(BrokenPipeError):
        sys.exit(main())
