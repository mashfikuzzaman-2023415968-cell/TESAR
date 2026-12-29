"""Trust history (``mdc/coordinator/trust.py``): what is known about devices survives a restart."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from mdc import cli
from mdc.common.events import EventLogger, read_events
from mdc.coordinator import __main__ as coordinator_main
from mdc.coordinator.enrollment import DeviceRegistry
from mdc.coordinator.job import Attempt, Job
from mdc.coordinator.registry import Registry, WorkerState
from mdc.coordinator.reputation import Reputation
from mdc.coordinator.trust import MAX_POINTS, TRUST_FILE, TrustError, TrustHistory, forget
from mdc.dashboard.backend import CoordinatorBackend

REPO = Path(__file__).resolve().parents[1]
JOB = (
    f"job.image_path={REPO / 'data/images/test_512.png'}",
    "job.blur_radius=1",
    "job.blur_iterations=2",
    "job.base_tile=64",
)


class Run:
    """The parts of one coordinator run that the history touches."""

    def __init__(self, devices: DeviceRegistry) -> None:
        self.reputation = Reputation()
        self.registry = Registry(EventLogger())
        self.trust = TrustHistory(devices, self.reputation, self.registry)
        self.trust.open()


@pytest.fixture
def phone(registry: DeviceRegistry, enrolled: Any) -> str:
    """The worker id of the enrolled device ``phone``."""
    enrolled("phone")
    registry.reload()
    device = registry.find_active("phone")
    assert device is not None
    return device.worker_id


def _job(*worker_ids: str) -> Job:
    job = Job("j_test", "synthetic", {}, {})
    for i, wid in enumerate(worker_ids):
        job.attempts[f"a{i}"] = Attempt(f"a{i}", ["t"], wid)
    return job


# ------------------------------------------------------------------ round trip


def test_everything_learned_survives_a_restart(registry: DeviceRegistry, phone: str) -> None:
    first = Run(registry)
    first.registry.upsert(phone, "phone").strikes = 1
    for i in range(20):
        first.reputation.record_success(phone)
        first.reputation.record_attempt(phone, i % 5 == 0, 0.4)
    first.reputation.record_failure(phone, "timeout")
    first.trust.save(_job(phone))
    before = first.reputation.snapshot(phone)
    first.trust.close()

    second = Run(registry)
    assert second.reputation.snapshot(phone) == before
    assert second.registry.upsert(phone, "phone").strikes == 1
    assert second.trust.past[phone].points == first.trust.past[phone].points
    # ... and the estimates go on from there instead of starting over
    for r in (first.reputation, second.reputation):
        r.record_failure(phone, "timeout")
        r.record_attempt(phone, True, 0.7)
    assert second.reputation.snapshot(phone) == first.reputation.snapshot(phone)
    second.trust.close()


def test_the_low_reputation_warning_is_not_repeated(registry: DeviceRegistry, phone: str) -> None:
    first = Run(registry)
    first.registry.upsert(phone, "phone")
    assert first.reputation.record_failure(phone, "wrong_result") is True
    first.trust.close()
    second = Run(registry)
    assert second.reputation.record_failure(phone, "timeout") is False
    second.trust.close()


def test_quarantine_is_sticky_and_keeps_its_first_date(
    registry: DeviceRegistry, phone: str
) -> None:
    first = Run(registry)
    first.registry.set_state(first.registry.upsert(phone, "phone"), WorkerState.QUARANTINED)
    first.trust.save()
    first.trust.past[phone].quarantined_at = "2026-01-02T03:04:05+00:00"
    first.trust.close()
    second = Run(registry)
    record = second.registry.upsert(phone, "phone")
    assert record.state is WorkerState.QUARANTINED
    assert not second.registry.set_state(record, WorkerState.CONNECTING)
    second.trust.close()
    third = Run(registry)  # it did not even connect this time
    third.trust.close()
    assert third.trust.view()[0]["quarantined_at"] == "2026-01-02T03:04:05+00:00"


def test_points_only_for_devices_that_worked_and_at_most_30(
    registry: DeviceRegistry, enrolled: Any, phone: str
) -> None:
    enrolled("idle")
    registry.reload()
    idle = registry.find_active("idle")
    assert idle is not None
    run = Run(registry)
    run.registry.upsert(phone, "phone")
    run.registry.upsert(idle.worker_id, "idle")
    for _ in range(MAX_POINTS + 5):
        run.trust.save(_job(phone, phone))
    run.trust.save()  # a strike or the shutdown adds no point
    points = {row["name"]: len(row["points"]) for row in run.trust.view()}
    assert points == {"phone": MAX_POINTS, "idle": 0}
    run.trust.close()


def test_the_trusted_local_worker_is_not_remembered(registry: DeviceRegistry) -> None:
    run = Run(registry)
    run.registry.upsert("w_local", "local").trusted = True
    run.trust.close()
    assert json.loads(run.trust.path.read_text())["devices"] == {}


def test_revoked_devices_are_dropped_and_start_clean(
    registry: DeviceRegistry, enrolled: Any, phone: str
) -> None:
    run = Run(registry)
    run.registry.upsert(phone, "phone").strikes = 2
    run.trust.close()
    registry.revoke("phone")
    enrolled("phone")
    registry.reload()
    again = Run(registry)
    again.trust.close()
    assert again.trust.view() == []


# --------------------------------------------------------------- the file itself


def _saved(registry: DeviceRegistry, phone: str) -> tuple[Path, dict[str, Any]]:
    run = Run(registry)
    run.registry.upsert(phone, "phone")
    run.trust.save(_job(phone))
    run.trust.close()
    return run.trust.path, json.loads(run.trust.path.read_text())


def test_file_is_private_and_holds_no_secret(registry: DeviceRegistry, phone: str) -> None:
    path, _ = _saved(registry, phone)
    assert path.stat().st_mode & 0o777 == 0o600
    device = registry.find_active("phone")
    assert device is not None
    assert device.secret.hex() not in path.read_text() and "secret" not in path.read_text()


EVIDENCE_FAULTS: list[tuple[str, Any]] = [
    ("s", -1),
    ("s", True),
    ("s", "1"),
    ("f", None),
    ("successes", -1),
    ("successes", 1.5),
    ("attempts", True),
    ("failures", {"timeout": 1}),
    ("failures", []),
    ("fail_fraction", 1.5),
    ("fail_fraction", 0.5),  # without attempt_s
]
ENTRY_FAULTS: list[tuple[str, Any]] = [
    ("strikes", -1),
    ("strikes", "2"),
    ("quarantined_at", True),
    ("quarantined_at", "yesterday"),
    ("points", "x"),
    ("points", [["2026-01-01T00:00:00+00:00"]]),
    ("points", [["2026-01-01T00:00:00+00:00", 1.5]]),
    ("points", [["soon", 0.5]]),
    ("points", [["2026-01-01T00:00:00+00:00", 0.5]] * (MAX_POINTS + 1)),
    ("extra", 1),
]


def test_damaged_values_are_refused(registry: DeviceRegistry, phone: str) -> None:
    path, good = _saved(registry, phone)
    texts = ["", "{", "[]", "null", '{"v": 2, "devices": {}}', '{"v": 1}', "[" * 100_000]
    texts.append(json.dumps({"v": 1, "devices": {"../x": good["devices"][phone]}}))
    texts.append(json.dumps({"v": 1, "devices": {f"w_{i}": {} for i in range(300)}}))
    texts.append(json.dumps(good).replace('"s": 1.0', '"s": NaN'))
    texts.append(json.dumps(good).replace('"s": 1.0', '"s": Infinity'))
    for key, value in ENTRY_FAULTS:
        bad = json.loads(json.dumps(good))
        bad["devices"][phone][key] = value
        texts.append(json.dumps(bad))
    for key, value in EVIDENCE_FAULTS:
        bad = json.loads(json.dumps(good))
        bad["devices"][phone]["evidence"][key] = value
        texts.append(json.dumps(bad))
    for text in texts:
        assert text != json.dumps(good)
        path.write_text(text)
        with pytest.raises(TrustError, match="cannot be used"):
            Run(registry)
        assert path.read_text() == text  # left for the operator to look at


def test_loose_permissions_are_refused(registry: DeviceRegistry, phone: str) -> None:
    path, _ = _saved(registry, phone)
    path.chmod(0o644)
    with pytest.raises(TrustError, match="chmod 600"):
        Run(registry)


def test_a_failed_write_does_not_stop_the_coordinator(
    registry: DeviceRegistry, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def full(*_: object) -> None:
        raise OSError("no space left")

    run = Run(registry)
    monkeypatch.setattr("mdc.coordinator.trust.write_private_file", full)
    run.trust.close()
    assert "could not save the trust history" in caplog.text


def test_damaged_file_stops_the_cli_with_one_line(
    tmp_state_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_state_dir / TRUST_FILE
    path.write_text("{")
    path.chmod(0o600)
    args = [
        "--headless",
        "--output-dir",
        str(tmp_path / "out"),
        "--port",
        "0",
        "--net-log",
        "quiet",
    ]
    status = coordinator_main.main([*args, "--set", f"security.state_dir={tmp_state_dir}"])
    err = capsys.readouterr().err
    assert status != 0 and "trust history" in err and "Traceback" not in err


# ----------------------------------------------------------------- lock, forget


def test_second_coordinator_reads_but_does_not_save(registry: DeviceRegistry, phone: str) -> None:
    first, second = Run(registry), Run(registry)
    second.registry.upsert(phone, "phone").strikes = 2
    second.trust.close()
    first.registry.upsert(phone, "phone").strikes = 1
    first.trust.close()
    third = Run(registry)
    assert third.registry.upsert(phone, "phone").strikes == 1
    third.trust.close()


def test_forget(
    registry: DeviceRegistry, phone: str, tmp_state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    command = ["forget", "--name", "phone", "--set", f"security.state_dir={tmp_state_dir}"]
    assert cli.main(command) == 0
    assert "Nothing is remembered" in capsys.readouterr().out
    run = Run(registry)
    run.registry.set_state(run.registry.upsert(phone, "phone"), WorkerState.QUARANTINED)
    assert cli.main(command) == 1  # refused while a coordinator runs
    assert "stop it first" in capsys.readouterr().err
    run.trust.close()
    assert cli.main(command) == 0
    assert "Forgot phone" in capsys.readouterr().out
    assert "device_forgotten" in (tmp_state_dir / "logs" / "security.jsonl").read_text()
    after = Run(registry)
    assert after.registry.upsert(phone, "phone").state is WorkerState.CONNECTING
    after.trust.close()
    with pytest.raises(TrustError, match="no active device"):
        forget(registry, "nobody")


# ------------------------------------------------------ real coordinator, workers


@pytest.mark.e2e
@pytest.mark.timeout(240)
async def test_e2e_restart_keeps_trust_and_quarantine_but_checks_again(
    coordinator: Any, enrolled: Any, worker_proc: Any
) -> None:
    liar_flags = ("--lab-mode", "--malicious-prob", "1.0", "--seed", "3")
    flags = {"liar": liar_flags, "honest-a": (), "honest-b": ()}
    joins = {name: enrolled(name) for name in flags}
    settings = (*JOB, "scheduler.policy=tesar")

    async def start(active: int) -> tuple[Any, list[Any]]:
        coord = await coordinator(*settings, local_worker=True)
        address = f"127.0.0.1:{coord.port}"
        procs = [worker_proc(joins[n], "--coordinator", address, *flags[n]) for n in flags]
        assert await coord.wait_for_workers(active, 60) == active
        return coord, procs

    first, procs = await start(3)
    backend = CoordinatorBackend(first, REPO / "data/images")
    assert "trust" in backend.state_update() and "trust" not in backend.state_update()
    report = await first.run_job(timeout_s=150)
    assert report["output_correct"] is True
    assert report["per_worker"]["liar"]["state"] == "QUARANTINED"
    # Already on disk, before any orderly shutdown.
    first.trust._writer.submit(lambda: None).result()
    on_disk = json.loads(first.trust.path.read_text())["devices"]
    assert on_disk[report["per_worker"]["liar"]["worker_id"]]["quarantined_at"]
    shown = {row["name"]: row for row in backend.state_update()["trust"]}
    assert shown["liar"]["wrong"] >= 2 and len(shown["honest-a"]["points"]) == 1
    rep = {n: report["per_worker"][n]["rep_final"] for n in ("honest-a", "honest-b")}
    for proc in procs:
        proc.kill()
    await first.stop()

    second, _ = await start(2)
    for record in second.registry:
        if record.name in rep:
            # an attempt lost by killing the worker may still have counted
            assert second.estimators.reputation.rep(record.worker_id) > 0.8 * rep[record.name]
    report = await second.run_job(timeout_s=150)
    assert report["output_correct"] is True
    workers = report["per_worker"]
    assert "liar" not in workers or workers["liar"]["tasks_ok"] == 0
    # A good past does not replace the first checks after a restart. The laptop settles each one: it
    # recomputes the result, or compares it with its own copy of the same tiles.
    log = read_events(second.output_dir / "events.jsonl")
    laptop = workers["local"]["worker_id"]
    for name in rep:
        me = workers[name]
        settled = [
            e for e in log if e["type"] == "verify_result" and e["producer"] == me["worker_id"]
        ]
        by_laptop = sum(e["match"] and e["verifier"] == laptop for e in settled)
        assert by_laptop >= min(3, me["attempts_ok"])
