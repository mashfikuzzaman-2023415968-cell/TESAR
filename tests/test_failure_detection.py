"""Failure detection and recovery without real sockets (spec Phase 5).

A fake clock drives the SUSPECT/DEAD state machine; attempt timeouts are swept
with explicit times; late results, the trusted fallback and the error backoff
are checked against a small real image job.
"""

from __future__ import annotations

import asyncio
import io
import logging

import numpy as np
import pytest

from mdc.common import protocol as P
from mdc.common.config import load_config
from mdc.common.events import EventLogger
from mdc.common.netlog import NetLog
from mdc.common.ratelimit import SlidingCounter
from mdc.coordinator.dispatcher import Dispatcher
from mdc.coordinator.estimators import Estimators
from mdc.coordinator.failure_detector import FailureDetector
from mdc.coordinator.job import TaskStatus
from mdc.coordinator.job_builder import build_image_job_from_array
from mdc.coordinator.policies.base import Assignment
from mdc.coordinator.policies.round_robin import RoundRobinPolicy
from mdc.coordinator.registry import (
    MAX_ERROR_COOLDOWN_S,
    Registry,
    WorkerRecord,
    WorkerState,
)
from mdc.coordinator.reputation import FAILURE_KINDS, Reputation
from mdc.coordinator.scheduler import Scheduler
from mdc.coordinator.security_log import SecurityLog
from mdc.tasks.image_pipeline import pipeline_valid
from tests.helpers.netlog_capture import NetLine, find, parse_output

CFG = load_config(
    overrides=[
        "liveness.suspect_after_s=3",
        "liveness.dead_after_s=6",
        "liveness.task_timeout_min_s=1",
        "liveness.task_timeout_factor=2",
        "liveness.task_timeout_slack_s=0.5",
        "liveness.max_attempts_per_task=3",
        "workers.prefetch=0",
    ]
)
TILE = "s1_r00_c00"


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class FakeChannel:
    """Stands in for a server connection."""

    def __init__(self, worker_id: str, session_id: str = "s1") -> None:
        self.worker_id = worker_id
        self.session_id = session_id
        self.unsolicited = SlidingCounter(60.0)
        self.sent: list[P.Message] = []
        self.closed = False

    @property
    def peer(self) -> str:
        return self.worker_id

    async def send(self, msg: P.Message) -> int:
        self.sent.append(msg)
        return 1

    def close(self) -> None:
        self.closed = True


class Harness:
    """Registry + dispatcher + detector around a small image job, with a console."""

    def __init__(self, n_workers: int = 2, local: bool = False, cfg=CFG) -> None:  # type: ignore[no-untyped-def]
        self.cfg = cfg
        self.events = EventLogger()
        self.stream = io.StringIO()
        self.netlog = NetLog("coord", "normal", "never", stream=self.stream)
        self.registry = Registry(self.events, self.netlog)
        self.channels: dict[str, FakeChannel] = {}
        self.closed: list[str] = []
        self.changes = 0
        self.estimators = Estimators.from_config(cfg)
        self.reputation = self.estimators.reputation
        self.dispatcher = Dispatcher(
            cfg,
            self.registry,
            self.events,
            SecurityLog(None),
            self.channels.get,
            self._changed,
            netlog=self.netlog,
            estimators=self.estimators,
        )
        self.clock = Clock()
        self.detector = FailureDetector(
            cfg,
            self.registry,
            lambda: list(self.channels.values()),
            netlog=self.netlog,
            clock=self.clock,
            dispatcher=self.dispatcher,
            close_connection=self.closed.append,
            on_change=self._changed,
        )
        for i in range(n_workers):
            self.add_worker(f"w{i}")
        if local:
            self.add_worker("local", trusted=True)
        image = np.random.default_rng(0).integers(0, 256, size=(20, 30), dtype=np.uint8)
        self.job = build_image_job_from_array(image, 10, 1, 1, 64, job_id="j")
        self.dispatcher.start_job(self.job)

    def _changed(self) -> None:
        self.changes += 1

    def add_worker(self, wid: str, trusted: bool = False) -> WorkerRecord:
        record = self.registry.upsert(wid, wid)
        record.trusted = trusted
        record.last_pong_t = self.clock.now
        self.registry.set_state(record, WorkerState.PROBING)
        self.registry.set_state(record, WorkerState.ACTIVE)
        self.channels[wid] = FakeChannel(wid)
        return record

    def types(self) -> list[str]:
        return [e["type"] for e in self.events.recent()]

    def of_type(self, event_type: str) -> list[dict]:  # type: ignore[type-arg]
        return [e for e in self.events.recent() if e["type"] == event_type]

    def lines(self, event: str, **fields: str) -> list[NetLine]:
        return find(parse_output(self.stream.getvalue()), event, **fields)

    def pong(self, wid: str) -> float | None:
        ping = self.detector.next_ping()
        return self.detector.on_pong(
            wid,
            {
                "seq": ping.header["seq"],
                "t_c": ping.header["t_c"],
                "active_tasks": 1,
                "queued_tasks": 2,
                "battery": {"pct": 50.0},
            },
        )

    def send(self, wid: str, tile: str = TILE, purpose: str = "primary"):  # type: ignore[no-untyped-def]
        attempt = self.dispatcher.send(Assignment((tile,), wid, purpose=purpose))
        assert attempt is not None
        return attempt

    def expire(self, attempt) -> int:  # type: ignore[no-untyped-def]
        return self.dispatcher.sweep_timeouts(attempt.sent_t + attempt.timeout_s + 1)

    def result(self, attempt_id: str, tile: str = TILE) -> P.Message:
        task = self.job.tasks[tile]
        rect = self.job.grid.chunk_rect(task.row, task.col, task.col)  # type: ignore[union-attr]
        padded = self.job.task_input([tile])[2]
        out = pipeline_valid(padded, 1, 1)  # type: ignore[arg-type]
        assert out.shape == rect.shape
        fields, payload = P.pack_array(out)
        return P.make_message(
            P.TASK_RESULT,
            payload,
            task_id=tile,
            attempt_id=attempt_id,
            status="ok",
            error=None,
            compute_ms=1.0,
            queue_ms=0.0,
            t_recv_w=0.0,
            t_send_w=0.0,
            **fields,
        )

    @staticmethod
    def error(attempt_id: str, error: str = "boom") -> P.Message:
        return P.make_message(
            P.TASK_RESULT,
            task_id=TILE,
            attempt_id=attempt_id,
            status="error",
            error=error,
            compute_ms=0.0,
            queue_ms=0.0,
            t_recv_w=0.0,
            t_send_w=0.0,
        )


# --------------------------------------------------------------- liveness


async def test_suspect_then_back_to_active_on_pong() -> None:
    h = Harness(1)
    rec = h.registry.get("w0")
    h.clock.now += 3.5
    assert h.detector.check() == []
    assert rec.state is WorkerState.SUSPECT
    h.pong("w0")
    assert rec.state is WorkerState.ACTIVE
    assert rec.battery["pct"] == 50.0
    assert (rec.reported_active, rec.reported_queued) == (1, 2)
    states = [line.text for line in h.lines("STATE")]
    assert any("ACTIVE\u2192SUSPECT" in t for t in states)
    assert any("SUSPECT\u2192ACTIVE" in t for t in states)


async def test_suspect_is_reported_once_not_every_check() -> None:
    h = Harness(1)
    h.clock.now += 3.5
    h.detector.check()
    h.clock.now += 0.25
    h.detector.check()
    assert len(h.of_type("worker_state")) == 3  # PROBING, ACTIVE, SUSPECT


async def test_dead_after_silence_reassigns_and_closes() -> None:
    h = Harness(1)
    attempt = h.send("w0")
    assert h.job.tasks[TILE].status is TaskStatus.RUNNING
    h.clock.now += 3.1
    h.detector.check()
    assert attempt.status == "inflight"  # SUSPECT does not reassign yet
    h.clock.now += 3.0  # 6.1 s silent
    changes = h.changes
    assert h.detector.check() == ["w0"]
    rec = h.registry.get("w0")
    assert rec.state is WorkerState.DEAD and h.closed == ["w0"]
    assert attempt.status == "lost" and not rec.inflight
    assert h.job.tasks[TILE].status is TaskStatus.READY
    assert h.reputation.snapshot("w0")["failures"]["disconnect"] == 1
    assert "attempt_lost" in h.types()
    assert h.changes > changes  # the scheduler was woken
    assert h.lines("RETRY")  # the tile went back to the queue
    await h.dispatcher.drain()


async def test_detector_ignores_non_active_states_and_boundaries() -> None:
    h = Harness(2)
    quiet, other = h.registry.get("w0"), h.registry.get("w1")
    h.registry.set_state(other, WorkerState.LEFT)
    h.clock.now += 3.0  # exactly the threshold: not yet suspect
    h.detector.check()
    assert quiet.state is WorkerState.ACTIVE
    h.clock.now += 100
    h.detector.check()
    assert other.state is WorkerState.LEFT  # not touched
    assert h.closed == ["w0"]


async def test_dead_worker_is_not_declared_dead_twice() -> None:
    h = Harness(1)
    h.clock.now += 10
    assert h.detector.check() == ["w0"]
    assert h.detector.check() == []
    assert h.closed == ["w0"]


async def test_check_without_dispatcher_or_hooks() -> None:
    h = Harness(1)
    bare = FailureDetector(CFG, h.registry, list, clock=h.clock)
    h.clock.now += 10
    assert bare.check() == ["w0"]
    assert h.registry.get("w0").state is WorkerState.DEAD


def test_pong_rtt_sanity_and_unknown_worker() -> None:
    """RTT is timed on our own clock; falsified echoes and unknown seqs/workers give no sample."""
    h = Harness(1)
    ping = h.detector.next_ping()
    seq, t_c = ping.header["seq"], ping.header["t_c"]
    h.clock.now += 0.2
    assert h.detector.on_pong("w0", {"seq": seq, "t_c": t_c, "battery": {}}) == pytest.approx(0.2)
    assert h.detector.on_pong("w0", {"seq": seq, "t_c": t_c + 0.19, "battery": {}}) is None
    assert h.detector.on_pong("w0", {"seq": 9999, "t_c": t_c, "battery": {}}) is None
    assert h.detector.on_pong("nobody", {"seq": seq, "t_c": t_c, "battery": {}}) is None
    assert h.registry.get("w0").last_pong_t == h.clock.now


async def test_detector_loops_start_and_stop() -> None:
    h = Harness(1)
    h.detector.clock = asyncio.get_running_loop().time
    h.registry.get("w0").last_pong_t = h.detector.clock()
    h.detector.cfg = load_config(overrides=["liveness.ping_interval_s=0.05"])
    swept = []
    h.dispatcher.sweep_timeouts = lambda now=None: swept.append(now) or 0  # type: ignore[method-assign]
    h.detector.start()
    await asyncio.sleep(0.6)
    await h.detector.stop()
    assert any(m.type == P.PING for m in h.channels["w0"].sent)
    assert swept  # the check loop also sweeps attempt timeouts


async def test_check_loop_survives_an_exception(caplog: pytest.LogCaptureFixture) -> None:
    h = Harness(1)
    calls = []

    def boom(now: float | None = None) -> list[str]:
        calls.append(now)
        raise RuntimeError("bug")

    h.detector.check = boom  # type: ignore[method-assign]
    h.detector.start()
    await asyncio.sleep(0.6)
    await h.detector.stop()
    assert len(calls) >= 2 and "failure check failed" in caplog.text


# --------------------------------------------------------------- timeouts


async def test_timeout_sweep_requeues_and_cancels() -> None:
    h = Harness(1)
    attempt = h.send("w0")
    assert attempt.timeout_s == pytest.approx(max(1.0, 2 * attempt.predicted_s + 0.5))
    assert h.dispatcher.sweep_timeouts(attempt.sent_t + attempt.timeout_s - 0.01) == 0
    assert h.dispatcher.sweep_timeouts(attempt.sent_t + attempt.timeout_s + 0.01) == 1
    assert attempt.status == "timeout" and attempt.timed_out
    assert h.job.tasks[TILE].status is TaskStatus.READY
    assert h.registry.get("w0").failed == 1
    assert h.reputation.snapshot("w0")["failures"]["timeout"] == 1
    await h.dispatcher.drain()
    assert [m.type for m in h.channels["w0"].sent] == [P.TASK_ASSIGN, P.TASK_CANCEL]
    event = h.of_type("attempt_timeout")[0]
    assert event["task_ids"] == [TILE] and event["waited_s"] > event["timeout_s"]
    timeout = h.lines("TIMEOUT")
    assert timeout[0].fields["attempt"] == attempt.attempt_id[:12]
    assert timeout[0].fields["limit"] == f"{attempt.timeout_s:.1f}s"
    retry = h.lines("RETRY")
    assert retry and retry[0].fields["attempt"] == "2" and retry[0].fields["after"] == "timeout"


async def test_prediction_is_compute_plus_half_a_second() -> None:
    """Name kept from Phase 5 (spec G.2 step 16). Since Phase 6 the flat 0.5 s network
    allowance is replaced by the estimates: queue + rtt + wire bytes / bw + compute."""
    h = Harness(1)
    rec = h.registry.get("w0")
    rec.bench_ms_per_unit = 2.0
    h.estimators.netest.on_rtt("w0", 0.05)
    h.estimators.netest.on_probe_ack("w0", 100_000, 0.15)  # 100 kB in 0.1 s -> 1 MB/s
    task = h.job.tasks[TILE]
    moved = task.input_bytes_est + task.output_bytes_est
    expected = 0.05 + moved / 1_000_000 + task.work_units * 2.0 / 1000
    assert h.dispatcher.predict_s([TILE], rec) == pytest.approx(expected)
    attempt = h.send("w0")
    sent = h.of_type("attempt_sent")[-1]
    assert sent["est_rtt_s"] == 0.05 and sent["est_bw_bytes_per_s"] == pytest.approx(1e6)
    assert attempt.timeout_s == pytest.approx(max(1.0, 2 * attempt.predicted_s + 0.5))
    await h.dispatcher.drain()


async def test_timeout_waits_for_other_inflight_copy() -> None:
    h = Harness(2)
    first = h.send("w0")
    second = h.send("w1", purpose="replica")
    second.sent_t = first.sent_t + 100  # the replica is young
    h.expire(first)
    assert first.status == "timeout" and second.status == "inflight"
    assert h.job.tasks[TILE].status is TaskStatus.RUNNING  # still waiting for w1
    assert not h.lines("RETRY")
    await h.dispatcher.drain()


def test_sweep_without_job_does_nothing() -> None:
    h = Harness(1)
    h.dispatcher.job = None
    assert h.dispatcher.sweep_timeouts() == 0


async def test_late_result_accepted_when_task_still_needed() -> None:
    h = Harness(1)
    attempt = h.send("w0")
    h.expire(attempt)
    h.dispatcher.on_result(h.channels["w0"], h.result(attempt.attempt_id))
    assert attempt.status == "late_accepted" and attempt.timed_out
    assert h.job.tasks[TILE].status is TaskStatus.DONE
    assert h.of_type("attempt_late")[-1]["accepted"] is True
    late = h.lines("LATE")
    assert late and late[-1].text.startswith("accepted") and late[-1].fields["was"] == "timeout"
    assert h.reputation.snapshot("w0")["successes"] == 1
    await h.dispatcher.drain()


async def test_late_result_of_a_lost_attempt_is_accepted() -> None:
    h = Harness(1)
    attempt = h.send("w0")
    h.dispatcher.mark_lost(attempt, "test")
    h.dispatcher.on_result(h.channels["w0"], h.result(attempt.attempt_id))
    assert attempt.status == "late_accepted"
    await h.dispatcher.drain()


async def test_late_result_ignored_when_task_done_meanwhile() -> None:
    h = Harness(2)
    slow = h.send("w0")
    h.expire(slow)
    retry = h.send("w1")
    h.dispatcher.on_result(h.channels["w1"], h.result(retry.attempt_id))
    done_by = h.job.tasks[TILE].produced_by
    h.dispatcher.on_result(h.channels["w0"], h.result(slow.attempt_id))
    assert slow.status == "timeout"  # unchanged
    assert h.job.tasks[TILE].produced_by == done_by == "w1"  # no duplicate DONE
    assert [e["accepted"] for e in h.of_type("attempt_late")] == [False]
    assert len(h.of_type("task_done")) == 1
    assert h.lines("LATE")[-1].text.startswith("ignored")
    await h.dispatcher.drain()


async def test_late_accepted_result_cancels_the_retry() -> None:
    h = Harness(2)
    slow = h.send("w0")
    h.expire(slow)
    retry = h.send("w1")
    h.dispatcher.on_result(h.channels["w0"], h.result(slow.attempt_id))
    assert slow.status == "late_accepted" and retry.status == "cancelled"
    await h.dispatcher.drain()
    assert h.channels["w1"].sent[-1].type == P.TASK_CANCEL


async def test_late_error_report_changes_nothing() -> None:
    h = Harness(1)
    attempt = h.send("w0")
    h.expire(attempt)
    h.dispatcher.on_result(h.channels["w0"], h.error(attempt.attempt_id))
    assert attempt.status == "timeout" and h.registry.get("w0").failed == 1
    assert h.registry.get("w0").error_streak == 0  # a late error is not a fresh error
    assert h.of_type("attempt_late")[-1]["accepted"] is False
    await h.dispatcher.drain()


async def test_late_invalid_result_changes_nothing() -> None:
    h = Harness(1)
    attempt = h.send("w0")
    h.expire(attempt)
    bad = h.result(attempt.attempt_id)
    bad.header["shape"] = [1, 1]
    h.dispatcher.on_result(h.channels["w0"], bad)
    assert attempt.status == "timeout"
    assert h.job.tasks[TILE].result is None
    assert h.of_type("attempt_late")[-1]["accepted"] is False
    await h.dispatcher.drain()


async def test_late_result_from_a_new_session_is_refused() -> None:
    h = Harness(1)
    attempt = h.send("w0")
    h.expire(attempt)
    h.channels["w0"] = FakeChannel("w0", session_id="s2")  # the worker reconnected
    h.dispatcher.on_result(h.channels["w0"], h.result(attempt.attempt_id))
    assert attempt.status == "timeout" and h.job.tasks[TILE].result is None
    await h.dispatcher.drain()


async def test_cancelled_attempt_result_is_not_accepted_late() -> None:
    h = Harness(1)
    attempt = h.send("w0")
    h.dispatcher.cancel(attempt, "test")
    h.dispatcher.on_result(h.channels["w0"], h.result(attempt.attempt_id))
    assert attempt.status == "cancelled" and h.job.tasks[TILE].result is None
    await h.dispatcher.drain()


# --------------------------------------------------- fallback and backoff


def scheduler(h: Harness, cfg=CFG) -> Scheduler:  # type: ignore[no-untyped-def]
    sched = Scheduler(
        cfg,
        h.registry,
        h.dispatcher,
        RoundRobinPolicy(load_config(overrides=["scheduler.allow_local=false"])),
    )
    sched.start_job(h.job)
    return sched


async def test_exhausted_task_falls_back_to_local() -> None:
    h = Harness(1, local=True)
    sched = scheduler(h)
    for _ in range(3):  # three failed attempts on the remote worker
        h.expire(h.send("w0"))
    sched.schedule_once()
    task = h.job.tasks[TILE]
    last = h.job.attempts[task.attempts[-1]]
    assert last.worker_id == "local" and last.task_ids == [TILE]  # never chunked
    fallback = h.of_type("task_fallback_local")
    assert fallback == [fallback[0]]
    assert fallback[0]["task_id"] == TILE and fallback[0]["attempts"] == 3
    assert fallback[0]["reason"] == "max_attempts"
    assert h.lines("FALLBACK")
    remote = [a for a in h.job.attempts.values() if a.worker_id == "w0" and a.status == "inflight"]
    assert remote and all(TILE not in a.task_ids for a in remote)  # never offered to the policy
    await h.dispatcher.drain()


async def test_fallback_is_announced_once_per_task() -> None:
    h = Harness(1, local=True)
    sched = scheduler(h)
    for _ in range(3):
        h.expire(h.send("w0"))
    sched.schedule_once()
    local_attempt = h.job.attempts[h.job.tasks[TILE].attempts[-1]]
    h.expire(local_attempt)  # even the local attempt failed once
    sched.schedule_once()
    assert len([e for e in h.of_type("task_fallback_local") if e["task_id"] == TILE]) == 1
    await h.dispatcher.drain()


async def test_replica_attempts_count_but_verification_does_not() -> None:
    h = Harness(2)
    h.send("w0")
    h.send("w1", purpose="replica")
    assert Scheduler.attempts_used(h.job, TILE) == 2
    h.job.attempts[h.job.tasks[TILE].attempts[-1]].purpose = "verify"
    assert Scheduler.attempts_used(h.job, TILE) == 1
    await h.dispatcher.drain()


async def test_no_fallback_without_local_worker(caplog: pytest.LogCaptureFixture) -> None:
    cfg = load_config(overrides=["liveness.max_attempts_per_task=1", "workers.prefetch=0"])
    h = Harness(1)
    sched = scheduler(h, cfg)
    h.expire(h.send("w0"))
    with caplog.at_level(logging.WARNING):
        sched.schedule_once()
        h.expire(h.job.attempts[h.job.tasks[TILE].attempts[-1]])
        sched.schedule_once()
    assert caplog.text.count("no local worker") == 1  # warned once
    assert h.job.tasks[TILE].status is TaskStatus.RUNNING  # retried remotely
    assert not h.of_type("task_fallback_local")
    await h.dispatcher.drain()


async def test_local_takes_over_when_no_remote_worker_is_left() -> None:
    h = Harness(1, local=True)
    sched = scheduler(h)
    h.registry.set_state(h.registry.get("w0"), WorkerState.DEAD)
    assert sched.schedule_once() >= 1
    sent = [a for a in h.job.attempts.values() if a.status == "inflight"]
    assert sent and all(a.worker_id == "local" for a in sent)
    assert {e["reason"] for e in h.of_type("task_fallback_local")} == {"no_remote_workers"}
    await h.dispatcher.drain()


async def test_busy_local_worker_makes_fallback_wait() -> None:
    h = Harness(1, local=True)
    sched = scheduler(h)
    for _ in range(3):
        h.expire(h.send("w0"))
    h.send("local", tile="s1_r00_c01")  # the local worker's only slot is taken
    sched.schedule_once()
    assert h.job.tasks[TILE].status is TaskStatus.READY  # reserved, waiting for local
    assert not h.of_type("task_fallback_local")
    await h.dispatcher.drain()


async def test_error_backoff_makes_worker_temporarily_ineligible() -> None:
    h = Harness(1)
    sched = scheduler(h)
    rec = h.registry.get("w0")
    a = h.send("w0")
    h.dispatcher.on_result(h.channels["w0"], h.error(a.attempt_id, "battery_low"))
    assert rec.error_streak == 1 and rec.cooldown_until > 0
    assert h.reputation.snapshot("w0")["failures"]["error"] == 1
    cooldown = h.of_type("worker_cooldown")[-1]
    assert cooldown["cooldown_s"] == 0.25 and cooldown["error_streak"] == 1
    assert sched.eligible() == []  # backing off
    assert sched.schedule_once() == 0
    rec.cooldown_until = 0.0
    assert sched.eligible() == [rec]
    await h.dispatcher.drain()


async def test_success_ends_the_backoff() -> None:
    h = Harness(1)
    rec = h.registry.get("w0")
    a = h.send("w0")
    h.dispatcher.on_result(h.channels["w0"], h.error(a.attempt_id))
    b = h.send("w0")
    h.dispatcher.on_result(h.channels["w0"], h.result(b.attempt_id))
    assert rec.error_streak == 0 and rec.cooldown_until == 0.0
    await h.dispatcher.drain()


def test_cooldown_grows_and_resets() -> None:
    rec = WorkerRecord("w", "w")
    delays = [rec.note_error(0.0) for _ in range(8)]
    assert delays[:4] == [0.25, 0.5, 1.0, 2.0]
    assert delays[-1] == MAX_ERROR_COOLDOWN_S == 10.0  # capped
    for _ in range(200):
        rec.note_error(0.0)  # no overflow with many errors
    assert rec.cooldown_until == 10.0
    rec.note_success()
    assert rec.error_streak == 0 and rec.cooldown_until == 0.0


def test_backoff_bounds_attempts_of_an_always_failing_worker() -> None:
    """Spec Phase 5: without backoff, a refusing worker hot-loops. With it: < 50 in 10 s."""
    rec = WorkerRecord("w", "w")
    now, attempts = 0.0, 0
    while now < 10.0:
        if now >= rec.cooldown_until:
            attempts += 1
            rec.note_error(now)  # the worker refuses instantly
        now += 0.001  # the scheduler would ask every millisecond
    assert attempts < 50


def test_reputation_stub() -> None:
    rep = Reputation()
    rep.record_success("w")
    rep.record_failure("w", "timeout")
    snap = rep.snapshot("w")
    assert snap["successes"] == 1
    assert snap["failures"] == {"timeout": 1, "disconnect": 0, "error": 0, "wrong_result": 0}
    assert set(snap["failures"]) == set(FAILURE_KINDS)
    # Phase 7 added rep/λ/s/f/attempts to the snapshot; the counters stay as they were.
    new = rep.snapshot("new")
    assert new["successes"] == 0
    assert new["failures"] == dict.fromkeys(FAILURE_KINDS, 0)
    assert new["rep"] == 0.5
    with pytest.raises(ValueError):
        rep.record_failure("w", "sneezed")
