"""Phase 10 end-to-end: malicious workers are caught, quarantined, and their damage repaired.

Real worker processes (``--lab-mode --malicious-prob P`` returns plausible,
correctly framed but wrong results) against an in-process coordinator with
its trusted local worker. Cases (spec Phase 10 tests):

1. one worker always lies, two are honest, ``tesar`` -> it is quarantined and
   the output is correct; restarted, it stays quarantined (S.8 item 6);
2. a 20 % liar with ``verification.base_prob=1.0`` (check everything) ->
   correct output;
3. negative control: an always-lying worker with verification off -> the
   output is **incorrect** (the feature matters);
4. collusion: two liars sharing ``--collude-key`` return identical wrong
   results -> both are struck and quarantined, output correct.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from mdc.coordinator.registry import WorkerState

REPO = Path(__file__).resolve().parents[1]
JOB = (
    f"job.image_path={REPO / 'data/images/test_512.png'}",
    "job.blur_radius=1",
    "job.blur_iterations=2",
    "job.base_tile=64",
)
LIAR = ("--lab-mode", "--malicious-prob", "1.0", "--seed", "3")

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(240)]


def _events(coord, event_type: str) -> list[dict]:  # type: ignore[no-untyped-def, type-arg]
    lines = (coord.output_dir / "events.jsonl").read_text().splitlines()
    return [e for e in map(json.loads, lines) if e["type"] == event_type]


async def _start(coordinator, enrolled, worker_proc, flags, *overrides):  # type: ignore[no-untyped-def]
    coord = await coordinator(*JOB, *overrides, local_worker=True)
    joins = {name: enrolled(name) for name in flags}
    procs = {
        name: worker_proc(joins[name], "--coordinator", f"127.0.0.1:{coord.port}", *extra)
        for name, extra in flags.items()
    }
    ready = await coord.wait_for_workers(len(flags), 60)
    assert ready == len(flags), [p.log_text() for p in procs.values()]
    return coord, joins, procs


async def test_e2e_malicious_worker_quarantined_and_output_correct(
    coordinator, enrolled, worker_proc
) -> None:  # type: ignore[no-untyped-def]
    flags = {"liar": LIAR, "honest-a": (), "honest-b": ()}
    coord, joins, procs = await _start(
        coordinator, enrolled, worker_proc, flags, "scheduler.policy=tesar"
    )
    report = await coord.run_job(timeout_s=150)
    assert report["output_correct"] is True
    assert report["wrong_results_reached_final"] == 0
    liar = report["per_worker"]["liar"]
    assert liar["state"] == "QUARANTINED" and liar["strikes"] >= 2
    assert report["quarantined"] == 1 and report["verifications"] > 0
    assert len(report["detection_latency_s"]) == 1
    for honest in ("honest-a", "honest-b"):
        assert report["per_worker"][honest]["strikes"] == 0
    quarantined = _events(coord, "worker_quarantined")
    assert [e["worker_id"] for e in quarantined] == [liar["worker_id"]]
    # Quarantine survives a reconnect for the coordinator's lifetime (S.8 item 6).
    procs["liar"].kill()
    connected = len(_events(coord, "worker_connected"))
    worker_proc(joins["liar"], "--coordinator", f"127.0.0.1:{coord.port}", *LIAR)
    for _ in range(100):
        if len(_events(coord, "worker_connected")) > connected:
            break
        await asyncio.sleep(0.1)
    assert len(_events(coord, "worker_connected")) > connected
    record = next(r for r in coord.registry if r.name == "liar")
    assert record.state is WorkerState.QUARANTINED


async def test_e2e_occasional_liar_with_full_verification_output_correct(
    coordinator, enrolled, worker_proc
) -> None:  # type: ignore[no-untyped-def]
    flags = {
        "sometimes": ("--lab-mode", "--malicious-prob", "0.2", "--seed", "5"),
        "honest-a": (),
        "honest-b": (),
    }
    coord, _, _ = await _start(
        coordinator,
        enrolled,
        worker_proc,
        flags,
        "scheduler.policy=tesar",
        "verification.base_prob=1.0",
    )
    report = await coord.run_job(timeout_s=150)
    assert report["output_correct"] is True
    assert report["wrong_results_reached_final"] == 0


@pytest.mark.parametrize("prefer_local", ["true", "false"])
async def test_e2e_check_all_leaves_nothing_unchecked(
    coordinator, enrolled, worker_proc, prefer_local
) -> None:  # type: ignore[no-untyped-def]
    flags = {
        "sometimes": ("--lab-mode", "--malicious-prob", "0.2", "--seed", "5"),
        "honest-a": (),
        "honest-b": (),
    }
    coord, _, _ = await _start(
        coordinator,
        enrolled,
        worker_proc,
        flags,
        "scheduler.policy=tesar",
        "verification.check_all=true",
        f"verification.prefer_local_verifier={prefer_local}",
    )
    report = await coord.run_job(timeout_s=150)
    assert report["output_correct"] is True
    assert report["unverified_results"] == 0
    assert report["verifications_skipped"] == 0
    for name in ("honest-a", "honest-b"):
        assert next(r for r in coord.registry if r.name == name).strikes == 0


async def test_e2e_verification_off_lets_wrong_results_through(
    coordinator, enrolled, worker_proc
) -> None:  # type: ignore[no-untyped-def]
    flags = {"liar": LIAR, "honest-a": ()}
    coord, _, _ = await _start(
        coordinator,
        enrolled,
        worker_proc,
        flags,
        "verification.enabled=false",
        "scheduler.replication=false",
        "scheduler.allow_local=false",
    )
    report = await coord.run_job(timeout_s=150)
    assert report["per_worker"]["liar"]["tasks_ok"] > 0
    assert report["output_correct"] is False  # negative control: the feature matters
    assert report["wrong_results_reached_final"] > 0
    assert report["verifications"] == 0 and report["quarantined"] == 0


async def test_e2e_colluding_workers_both_struck(coordinator, enrolled, worker_proc) -> None:  # type: ignore[no-untyped-def]
    collude = ("--lab-mode", "--malicious-prob", "1.0", "--collude-key", "k1")
    flags = {
        "mallory": (*collude, "--seed", "7"),
        "trudy": (*collude, "--seed", "8"),
        "honest": (),
    }
    coord, _, _ = await _start(
        coordinator, enrolled, worker_proc, flags, "scheduler.replication=false"
    )
    report = await coord.run_job(timeout_s=150)
    assert report["output_correct"] is True
    for name in ("mallory", "trudy"):
        worker = report["per_worker"][name]
        assert worker["strikes"] >= 2 and worker["state"] == "QUARANTINED", (name, worker)
    assert report["per_worker"]["honest"]["strikes"] == 0
