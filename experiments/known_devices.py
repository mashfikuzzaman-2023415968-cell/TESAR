"""E9: is TESAR faster with devices it already knows?

In E1 to E8 every job starts a new coordinator, so every device is unknown (reputation 0.5, below
the target of 0.9) and TESAR sends many backup copies. Here one coordinator runs many jobs with the
same connected workers. After two warm-up jobs, five variants take turns, in a rotating order:

- ``known``: ``tesar`` with everything it has learned so far;
- ``restarted``: ``tesar`` as after a restart with the trust history (``mdc/coordinator/trust.py``):
  the reputations are kept, but the first results of every device are checked again;
- ``forgotten``: ``tesar`` with the reputations and check counts wiped, as without the history;
- ``round_robin`` and ``fastest``, for comparison.

What a variant wipes is put back after its job. Speed and network estimates are kept in all of them,
so the first three differ only in what is remembered about trust. Each pair of jobs runs in the same
round, so a slow drift of the laptop hits both.

With ``--restarts N`` it asks instead whether the history helps cheaters, who are checked less once
they are known: N sequences of four coordinator runs, with ``trust.json`` kept or deleted between
them. Only the correctness counts there, not the time, so three sequences run at once.

Usage: ``python experiments/known_devices.py [--sessions 3] [--rounds 3] [--restarts N]``
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import sys
import tempfile
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
for entry in (ROOT, ROOT / "experiments", ROOT / "scripts"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import local_cluster  # noqa: E402
import plots  # noqa: E402
import run_matrix  # noqa: E402

from mdc.common.config import Config, load_config  # noqa: E402
from mdc.coordinator.coordinator import Coordinator  # noqa: E402
from mdc.coordinator.policies import make_policy  # noqa: E402
from mdc.coordinator.trust import TRUST_FILE  # noqa: E402

VARIANTS = ("known", "restarted", "forgotten", "round_robin", "fastest")
WARM_UP_JOBS = 2
JOB_TIMEOUT_S = 300
FAILURES = ("attempts_timeout", "attempts_lost", "attempts_error")
RESTART_RUNS = 4
CHEATER_JOB = (
    f"job.image_path={ROOT / 'data/images/test_1024.png'}",
    "job.blur_iterations=6",
    "job.base_tile=64",
    "chunking.adaptive=false",
    "chunking.fixed_chunk_tiles=1",
)
COLUMNS = ("profile", "session", "round", "variant", "makespan_s", "replicas", "failed_attempts",
           "verifications", "output_correct")  # fmt: skip


async def run_variant(coord: Coordinator, variant: str) -> dict[str, Any]:
    """One job; what the variant wipes is restored afterwards."""
    coord.cfg.scheduler.policy = variant if variant in {"round_robin", "fastest"} else "tesar"
    coord.scheduler.policy = make_policy(coord.cfg)
    reputation, verifier = coord.estimators.reputation, coord.verifier
    kept = (reputation._records, verifier.accepted_seen, verifier.trusted_verified)
    if variant == "forgotten":
        reputation._records = {}
    if variant in {"restarted", "forgotten"}:
        verifier.accepted_seen, verifier.trusted_verified = {}, {}
    try:
        report = await coord.run_job(timeout_s=JOB_TIMEOUT_S)
    finally:
        reputation._records, verifier.accepted_seen, verifier.trusted_verified = kept
    return {
        "variant": variant,
        "failed_attempts": sum(report[key] for key in FAILURES),
        **{k: report[k] for k in ("makespan_s", "replicas", "verifications", "output_correct")},
    }


def make_config(
    profile: local_cluster.Profile, state: Path, port: int, seed: int, extra: Sequence[str]
) -> Config:
    """A quiet coordinator on loopback with its own state directory."""
    settings = [
        f"network.tcp_port={port}",
        "network.coordinator_bind=127.0.0.1",
        "network.beacon_modes=[]",
        f"network.max_connections_per_ip={2 * len(profile.workers) + 2}",
        f"experiment.seed={seed}",
        f"security.state_dir={state}",
        "logging.console_net=quiet",
    ]
    return load_config(None, [*settings, *extra])


async def run_session(
    profile_name: str, session: int, rounds: int, image: Path
) -> list[dict[str, Any]]:
    """One coordinator and one set of workers: the warm-up, then every variant once per round."""
    profile = local_cluster.load_profile(ROOT / f"configs/cluster_profiles/{profile_name}.yaml")
    rows: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="mdc-e9-") as tmp:
        base, port = Path(tmp), run_matrix.free_port()
        extra = [f"job.image_path={image}", "job.blur_iterations=60"]
        cfg = make_config(profile, base / "state", port, 42 + session, extra)
        address = f"127.0.0.1:{port}"
        joins = local_cluster.prepare(profile, base / "state", base, address)
        async with Coordinator(cfg, output_dir=base / "run") as coord:
            procs = local_cluster.launch(profile, joins, base, address, 42 + session)
            try:
                await coord.wait_for_workers(len(profile.workers), 60)
                order = ["known"] * WARM_UP_JOBS
                for r in range(rounds):
                    shift = (r + session) % len(VARIANTS)
                    order += VARIANTS[shift:] + VARIANTS[:shift]
                for i, variant in enumerate(order):
                    row = await run_variant(coord, variant)
                    warm = i < WARM_UP_JOBS
                    row["round"] = 0 if warm else 1 + (i - WARM_UP_JOBS) // len(VARIANTS)
                    row |= {"profile": profile_name, "session": session}
                    if warm:
                        row["variant"] = f"warm_up_{i + 1}"
                    rows.append(row)
                    print({k: row[k] for k in COLUMNS}, flush=True)
            finally:
                await asyncio.to_thread(local_cluster.stop_all, procs)
    return rows


async def run_restarts(rep: int, keep: bool) -> list[dict[str, Any]]:
    """Four coordinator runs of one job each, with two cheaters (as E8's ``_malicious``)."""
    profile = local_cluster.load_profile(ROOT / "configs/cluster_profiles/hetero_malicious6.yaml")
    cheaters = {w.name for w in profile.workers if "--malicious-prob" in w.args}
    rows: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="mdc-e9-") as tmp:
        base = Path(tmp)
        for run in range(1, RESTART_RUNS + 1):
            port = run_matrix.free_port()
            address = f"127.0.0.1:{port}"
            joins = local_cluster.prepare(profile, base / "state", base, address)
            if not keep:
                (base / "state" / TRUST_FILE).unlink(missing_ok=True)
            seed = 1000 * rep + 100 * run
            cfg = make_config(profile, base / "state", port, seed, CHEATER_JOB)
            async with Coordinator(cfg, output_dir=base / "run") as coord:
                procs = local_cluster.launch(profile, joins, base, address, seed)
                try:
                    for _ in range(600):  # quarantined devices connect as well
                        if len(coord.server.live_connections()) > len(profile.workers):
                            break
                        await asyncio.sleep(0.1)
                    report = await coord.run_job(timeout_s=JOB_TIMEOUT_S)
                finally:
                    await asyncio.to_thread(local_cluster.stop_all, procs)
            out = {n for n, w in report["per_worker"].items() if w["state"] == "QUARANTINED"}
            row = {"sequence": rep, "history": "kept" if keep else "deleted", "run": run}
            row |= {k: report[k] for k in ("output_correct", "verifications", "replicas")}
            row |= {"cheaters_out": len(out & cheaters), "honest_out": len(out - cheaters)}
            rows.append(row)
    return rows


def _restarts(args: tuple[int, bool]) -> list[dict[str, Any]]:
    return asyncio.run(run_restarts(*args))


def summarize_restarts(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per variant: the first run, and the runs after a restart taken together."""
    out: list[dict[str, Any]] = []
    for history in ("kept", "deleted"):
        for name, runs in (("first", {1}), ("after_restart", set(range(2, RESTART_RUNS + 1)))):
            jobs = [r for r in rows if r["history"] == history and r["run"] in runs]
            line: dict[str, Any] = {"history": history, "runs": name, "jobs": len(jobs)}
            line["correct"] = sum(bool(r["output_correct"]) for r in jobs)
            line["correct_rate"] = plots.wilson(line["correct"], len(jobs))
            for key in ("verifications", "replicas", "cheaters_out"):
                line[key] = plots.mean_ci([float(r[key]) for r in jobs])
            line["honest_out"] = sum(r["honest_out"] for r in jobs)
            out.append(line)
    return out


def differences(rows: Sequence[dict[str, Any]], a: str, b: str, key: str) -> list[float]:
    """``a - b`` for every round that has both."""
    table = {(r["profile"], r["session"], r["round"], r["variant"]): float(r[key]) for r in rows}
    return [
        value - table[(*where, b)]
        for (*where, variant), value in table.items()
        if variant == a and (*where, b) in table
    ]


def summarize(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Means with 95 % intervals per variant, and the paired difference of ``restarted`` to each."""
    out: list[dict[str, Any]] = []
    for profile in dict.fromkeys(r["profile"] for r in rows):
        mine = [r for r in rows if r["profile"] == profile and r["round"] != 0]
        for variant in VARIANTS:
            jobs = [r for r in mine if r["variant"] == variant]
            line: dict[str, Any] = {
                "profile": profile,
                "variant": variant,
                "jobs": len(jobs),
                "correct": sum(bool(r["output_correct"]) for r in jobs),
            }
            for key in ("makespan_s", "replicas", "failed_attempts"):
                line[key] = plots.mean_ci([float(r[key]) for r in jobs])
            diff = differences(mine, "restarted", variant, "makespan_s")
            line["restarted_minus_this_s"] = plots.mean_ci(diff) if variant != "restarted" else None
            out.append(line)
    return out


def _text(value: Any) -> Any:
    if not isinstance(value, plots.Estimate):
        return "" if value is None else value
    if value.low is None or value.high is None:
        return f"{value.mean:.2f}"
    return f"{value.mean:.2f} [{value.low:.2f}, {value.high:.2f}]"


def write_csv(path: Path, rows: Sequence[dict[str, Any]], columns: Sequence[str]) -> None:
    """Write ``rows``; estimates become ``mean [low, high]``."""
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, columns)
        writer.writeheader()
        writer.writerows({k: _text(row[k]) for k in columns} for row in rows)


def main(argv: Sequence[str] | None = None) -> int:
    """Run every session and write ``results.csv`` and ``summary.csv``."""
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--profile", nargs="+", default=["hetero5", "hetero_faulty6"])
    parser.add_argument("--sessions", type=int, default=3)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--restarts", type=int, default=0, metavar="N")
    parser.add_argument("--image", type=Path, default=ROOT / "data/images/test_2048.png")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "runs/e9_known_devices")
    args = parser.parse_args(argv)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    if args.restarts:
        with ProcessPoolExecutor(3) as pool:
            plan = [(rep, keep) for rep in range(args.restarts) for keep in (True, False)]
            rows = [row for part in pool.map(_restarts, plan) for row in part]
        write_csv(args.out_dir / "restarts.csv", rows, list(rows[0]))
        summary = summarize_restarts(rows)
        write_csv(args.out_dir / "restarts_summary.csv", summary, list(summary[0]))
        print((args.out_dir / "restarts_summary.csv").read_text())
        return 0
    for session in range(args.sessions):
        for profile in args.profile:
            rows += asyncio.run(run_session(profile, session, args.rounds, args.image.resolve()))
            write_csv(args.out_dir / "results.csv", rows, COLUMNS)
    summary = summarize(rows)
    write_csv(args.out_dir / "summary.csv", summary, list(summary[0]))
    print((args.out_dir / "summary.csv").read_text())
    return 0


if __name__ == "__main__":
    sys.exit(main())
