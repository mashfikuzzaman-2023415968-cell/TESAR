"""Phase 10 verifier: what is checked, who checks, judging, strikes, quarantine, repair.

Built on the failure-detection ``Harness`` (registry + dispatcher + fake
channels, no networking) with a real :class:`Verifier` attached. Results are
computed with the real task kernels (``mdc.tasks.base.execute``); a "wrong"
result changes one pixel (or one edge count) so it is well-formed and passes
transport integrity, exactly the kind only re-execution can catch. The real
``SecurityLog.emit`` is spied on, so an unknown security event type raises
and fails the test.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from mdc.common import protocol as P
from mdc.common.config import load_config
from mdc.coordinator.job import Attempt, TaskStatus
from mdc.coordinator.metrics import RunTiming, build_report
from mdc.coordinator.policies.base import Assignment
from mdc.coordinator.policies.round_robin import RoundRobinPolicy
from mdc.coordinator.registry import WorkerState
from mdc.coordinator.scheduler import Scheduler
from mdc.coordinator.verifier import Verifier
from mdc.tasks.base import execute
from tests.test_failure_detection import Harness

A, B, C, D = "s1_r00_c00", "s1_r00_c01", "s1_r00_c02", "s1_r01_c00"
ROW0 = "s2_r00"
BASE = [
    "liveness.task_timeout_min_s=1",
    "liveness.task_timeout_factor=2",
    "liveness.task_timeout_slack_s=0.5",
    "workers.prefetch=0",
]


class VH:
    """Harness + verifier + scheduler, with helpers to send and answer attempts."""

    def __init__(self, n: int = 2, local: bool = True, *overrides: str) -> None:
        self.cfg = load_config(overrides=[*BASE, *overrides])
        self.h = Harness(n, local=local, cfg=self.cfg)
        self.security: list[str] = []
        log = self.h.dispatcher.security_log
        real = log.emit

        def spy(event_type: str, **fields: Any) -> Any:
            self.security.append(event_type)
            return real(event_type, **fields)  # unknown types raise here

        log.emit = spy  # type: ignore[method-assign]
        self.v = Verifier(
            self.cfg, self.h.registry, self.h.events, log, self.h.reputation, netlog=self.h.netlog
        )
        self.h.dispatcher.attach_verifier(self.v)
        self.v.start_job(self.h.job)
        self.sched = Scheduler(
            self.cfg, self.h.registry, self.h.dispatcher, RoundRobinPolicy(self.cfg)
        )
        self.sched.start_job(self.h.job)

    @property
    def job(self) -> Any:
        return self.h.job

    def send(self, wid: str, *tiles: str, purpose: str = "primary") -> Attempt:
        attempt = self.h.dispatcher.send(Assignment(tuple(tiles or (A,)), wid, purpose=purpose))
        assert attempt is not None
        return attempt

    def reply(self, attempt: Attempt, wrong: bool = False) -> None:
        kind, params, data = self.job.task_input(attempt.task_ids)
        out = execute(kind, params, data)
        fields: dict[str, Any] = {}
        payload = b""
        if out.array is not None:
            array = np.array(out.array, copy=True)
            if wrong:
                array[0, 0] = (int(array[0, 0]) + 1) % 256
            fields, payload = P.pack_array(array)
        else:
            result = dict(out.json_result or {})
            if wrong:
                result["edge_pixels"] = (result["edge_pixels"] + 1) % (result["pixels"] + 1)
            fields = {"json_result": result}
        msg = P.make_message(
            P.TASK_RESULT,
            payload,
            task_id=attempt.task_ids[0],
            attempt_id=attempt.attempt_id,
            status="ok",
            error=None,
            compute_ms=1.0,
            queue_ms=0.0,
            t_recv_w=0.0,
            t_send_w=0.0,
            **fields,
        )
        self.h.dispatcher.on_result(self.h.channels[attempt.worker_id], msg)

    def produce(self, wid: str, *tiles: str, wrong: bool = False) -> Attempt:
        attempt = self.send(wid, *tiles)
        self.reply(attempt, wrong)
        return attempt

    def dispatch(self) -> int:
        return self.sched._dispatch_checks(self.job)

    def check_attempt(self) -> Attempt:
        """The verify/tiebreak attempt the last dispatch sent."""
        attempts = [
            a
            for a in self.job.attempts.values()
            if a.purpose in {"verify", "tiebreak"} and a.status == "inflight"
        ]
        assert len(attempts) == 1, attempts
        return attempts[0]

    def boost(self, wid: str, n: int = 40) -> None:
        for _ in range(n):
            self.h.reputation.record_success(wid)


# --------------------------------------------------------- what is checked


async def test_probation_checks_the_first_results_then_probability() -> None:
    vh = VH(1, True, "verification.base_prob=0", "verification.low_rep_boost=0")
    for tile in (A, B, C):
        vh.produce("w0", tile)
    assert vh.v.outstanding() == 3
    assert {c.reason for c in vh.v.checks.values()} == {"probation"}
    assert vh.job.tasks[A].status is TaskStatus.VERIFYING
    vh.produce("w0", "s1_r01_c00")  # 4th result, p = 0: not checked
    assert vh.v.outstanding() == 3
    assert vh.job.tasks["s1_r01_c00"].status is TaskStatus.DONE
    await vh.h.dispatcher.drain()


def test_probability_formula_and_seeded_rng() -> None:
    vh = VH(1, True, "verification.base_prob=0.05", "verification.low_rep_boost=0.5")
    assert vh.v.probability("w0") == 0.05 + 0.5 * 0.5  # new worker: rep 0.5
    vh2 = VH(1, True, "verification.base_prob=0.9", "verification.low_rep_boost=4")
    assert vh2.v.probability("w0") == 1.0  # capped
    a, b = VH(1, True), VH(1, True)
    assert [a.v.rng.random() for _ in range(5)] == [b.v.rng.random() for _ in range(5)]


async def test_trusted_results_never_checked_and_stored_verified() -> None:
    vh = VH(1, True)
    vh.produce("local", A)
    assert vh.v.outstanding() == 0
    assert vh.job.tasks[A].verified is True
    await vh.h.dispatcher.drain()


async def test_disabled_verification_checks_nothing() -> None:
    vh = VH(1, True, "verification.enabled=false")
    vh.produce("w0", A, wrong=True)
    assert vh.v.outstanding() == 0 and vh.dispatch() == 0
    assert vh.job.tasks[A].status is TaskStatus.DONE
    await vh.h.dispatcher.drain()


# --------------------------------------------------------------- who checks


async def test_checks_wait_for_the_busy_local_worker_then_go_first() -> None:
    vh = VH(1, True)
    busy = vh.send("local", C)  # local slot taken
    vh.produce("w0", A)
    assert vh.dispatch() == 0  # waits for the trusted worker, even though w0 is free
    vh.reply(busy)
    assert vh.sched.schedule_once() >= 1  # checks first in the round
    check = vh.check_attempt()
    assert check.worker_id == "local" and check.task_ids == [A]
    started = vh.h.of_type("verify_started")[0]
    assert started["reason"] == "probation" and started["producer"] == "w0"
    assert vh.h.lines("VERIFY")
    await vh.h.dispatcher.drain()


async def test_without_local_the_highest_rep_non_claimant_checks() -> None:
    vh = VH(3, False)
    vh.boost("w2")
    vh.produce("w0", A)
    assert vh.dispatch() == 1
    assert vh.check_attempt().worker_id == "w2"
    await vh.h.dispatcher.drain()


async def test_nobody_can_check_emits_verification_skipped() -> None:
    vh = VH(1, False)
    vh.produce("w0", A)
    assert vh.dispatch() == 0
    skipped = vh.h.of_type("verification_skipped")
    assert skipped and skipped[0]["reason"] == "no_verifier"
    assert vh.v.outstanding() == 0 and vh.job.tasks[A].status is TaskStatus.DONE
    assert vh.job.tasks[A].verified is False
    await vh.h.dispatcher.drain()


async def test_check_waits_while_another_worker_may_come_back() -> None:
    vh = VH(2, False)
    vh.h.registry.set_state(vh.h.registry.get("w1"), WorkerState.SUSPECT)
    vh.produce("w0", A)
    assert vh.dispatch() == 0 and vh.v.outstanding() == 1  # w1 is SUSPECT, not gone
    await vh.h.dispatcher.drain()


# ----------------------------------------------------------------- judging


async def test_trusted_match_marks_verified_and_counts() -> None:
    vh = VH(1, True)
    vh.produce("w0", A)
    vh.dispatch()
    vh.reply(vh.check_attempt())
    assert vh.v.outstanding() == 0
    task = vh.job.tasks[A]
    assert task.status is TaskStatus.DONE and task.verified and task.produced_by == "w0"
    rec = vh.h.registry.get("w0")
    assert rec.verified_ok == 1 and rec.trusted_verified == 1 and rec.strikes == 0
    assert vh.h.of_type("verify_result")[0]["match"] is True
    await vh.h.dispatcher.drain()


async def test_trusted_mismatch_strikes_swaps_result_and_invalidates_dependents() -> None:
    vh = VH(1, True)
    vh.produce("w0", A, wrong=True)
    vh.produce("local", B)
    vh.produce("local", C)
    vh.produce("local", ROW0)  # computed from the wrong tile (optimistic execution)
    assert vh.job.tasks[ROW0].status is TaskStatus.DONE
    vh.dispatch()
    vh.reply(vh.check_attempt())
    rec = vh.h.registry.get("w0")
    assert rec.strikes == 1 and rec.wrong == 1 and "wrong_result" in vh.security
    task = vh.job.tasks[A]
    assert task.produced_by == "local" and task.verified
    honest = execute(*vh.job.task_input([A])).array
    assert np.array_equal(task.result, honest)
    assert vh.job.tasks[ROW0].status in {TaskStatus.READY, TaskStatus.PENDING}
    causes = {e["task_id"]: e["cause"] for e in vh.h.of_type("task_invalidated")}
    assert causes == {A: "repaired", ROW0: "repaired"}
    assert vh.h.lines("REPAIR") and vh.h.lines("STRIKE")
    assert vh.v.mismatches == 1 and vh.v.repaired_tasks == 2
    await vh.h.dispatcher.drain()


async def test_untrusted_mismatch_goes_to_a_trusted_tiebreak() -> None:
    vh = VH(2, True)
    busy = vh.send("local", C)
    vh.produce("w0", A, wrong=True)
    vh.cfg.verification.prefer_local_verifier = False
    assert vh.dispatch() == 1
    check = vh.check_attempt()
    assert check.worker_id == "w1"  # local busy: the other worker checks
    vh.reply(check)  # honest: disagrees with w0
    assert vh.v.mismatches == 0  # decided only by the trusted tiebreak
    vh.reply(busy)
    vh.dispatch()
    tiebreak = vh.check_attempt()
    assert tiebreak.purpose == "tiebreak" and tiebreak.worker_id == "local"
    vh.reply(tiebreak)
    assert vh.h.registry.get("w0").strikes == 1
    assert vh.h.registry.get("w1").strikes == 0
    assert vh.h.registry.get("w1").trusted_verified == 1
    assert vh.v.tiebreaks == 1 and vh.v.mismatches == 1
    await vh.h.dispatcher.drain()


async def test_untrusted_disagreement_without_local_is_skipped() -> None:
    vh = VH(2, False)
    vh.produce("w0", A, wrong=True)
    vh.dispatch()
    vh.reply(vh.check_attempt())
    vh.dispatch()
    skipped = vh.h.of_type("verification_skipped")
    assert skipped and skipped[0]["reason"] == "no_trusted_tiebreak"
    await vh.h.dispatcher.drain()


async def test_colluding_untrusted_verifier_is_struck_too() -> None:
    vh = VH(2, True)
    busy = vh.send("local", C)
    vh.produce("w0", A, wrong=True)
    vh.cfg.verification.prefer_local_verifier = False
    vh.dispatch()
    vh.reply(vh.check_attempt(), wrong=True)  # w1 agrees with the wrong result
    assert vh.v.outstanding() == 1  # agreement of two low-rep workers proves nothing
    vh.reply(busy)
    vh.dispatch()
    vh.reply(vh.check_attempt())
    assert vh.h.registry.get("w0").strikes == 1
    assert vh.h.registry.get("w1").strikes == 1
    await vh.h.dispatcher.drain()


async def test_vouching_untrusted_verifier_confirms_alone() -> None:
    vh = VH(2, False)
    vh.boost("w1")
    vh.v.trusted_verified["w1"] = 10
    vh.produce("w0", A)
    vh.dispatch()
    vh.reply(vh.check_attempt())
    assert vh.v.outstanding() == 0 and vh.job.tasks[A].verified
    await vh.h.dispatcher.drain()


# ------------------------------------------------------- free comparisons


async def test_matching_low_rep_replica_still_needs_a_trusted_check() -> None:
    vh = VH(2, True)
    primary = vh.send("w0", A)
    replica = vh.send("w1", A, purpose="replica")
    vh.reply(primary, wrong=True)  # accepted; the replica is cancelled ...
    assert replica.status == "cancelled"
    vh.reply(replica, wrong=True)  # ... but finishes anyway with the same wrong result
    assert vh.v.free_replica_matches == 0 and vh.v.outstanding() == 1
    vh.dispatch()
    vh.reply(vh.check_attempt())
    assert vh.h.registry.get("w0").strikes == 1 and vh.h.registry.get("w1").strikes == 1
    await vh.h.dispatcher.drain()


async def test_matching_replica_from_a_vouching_worker_counts() -> None:
    vh = VH(2, True)
    vh.boost("w1")
    vh.v.trusted_verified["w1"] = 10
    primary = vh.send("w0", A)
    replica = vh.send("w1", A, purpose="replica")
    vh.reply(primary)
    vh.reply(replica)
    assert vh.v.free_replica_matches == 1 and vh.v.outstanding() == 0
    assert vh.job.tasks[A].verified
    await vh.h.dispatcher.drain()


async def test_disagreeing_copy_forces_a_tiebreak() -> None:
    vh = VH(2, True, "verification.probation_tasks=0", "verification.base_prob=0")
    vh.boost("w0")
    vh.boost("w1")
    primary = vh.send("w0", A)
    replica = vh.send("w1", A, purpose="replica")
    vh.reply(primary)
    assert vh.v.outstanding() == 0  # not sampled
    vh.reply(replica, wrong=True)
    check = next(iter(vh.v.checks.values()))
    assert check.purpose == "tiebreak" and check.need_trusted
    vh.dispatch()
    vh.reply(vh.check_attempt())
    assert vh.h.registry.get("w1").strikes == 1 and vh.h.registry.get("w0").strikes == 0
    assert vh.v.mismatches == 1  # someone was wrong, even though the producer was right
    await vh.h.dispatcher.drain()


async def test_late_copy_differing_from_a_verified_result_is_struck() -> None:
    vh = VH(2, True)
    primary = vh.send("local", A)
    late = vh.send("w0", A, purpose="replica")
    vh.reply(primary)  # trusted: verified on arrival
    vh.reply(late, wrong=True)
    assert vh.h.registry.get("w0").strikes == 1
    late_ok = vh.send("w1", B, purpose="replica")
    vh.produce("local", B)
    vh.reply(late_ok)
    assert vh.h.registry.get("w1").trusted_verified == 1
    await vh.h.dispatcher.drain()


# ----------------------------------------------------- strikes, quarantine


async def test_quarantine_after_two_strikes_cancels_and_requeues() -> None:
    vh = VH(2, True)
    rec = vh.h.registry.get("w0")
    running = vh.send("w0", B)
    vh.v.strike(rec, "test")
    assert rec.state is WorkerState.ACTIVE
    vh.v.strike(rec, "test")
    assert rec.state is WorkerState.QUARANTINED
    assert running.status == "cancelled" and vh.job.tasks[B].status is TaskStatus.READY
    q = vh.h.of_type("worker_quarantined")
    assert q and q[0]["worker_id"] == "w0" and q[0]["strikes"] == 2
    assert "worker_quarantined" in vh.security
    assert any("QUARANTINED" in line.raw for line in vh.h.lines("STATE"))
    await vh.h.dispatcher.drain()


async def test_retroactive_repair_takes_only_unverified_results_of_that_worker() -> None:
    vh = VH(2, True, "verification.probation_tasks=0", "verification.base_prob=0")
    vh.boost("w0")
    vh.boost("w1")
    vh.produce("w0", A)
    vh.produce("w0", B)
    vh.produce("w1", C)
    vh.job.tasks[A].verified = True  # already confirmed: stays
    vh.produce("local", ROW0)
    rec = vh.h.registry.get("w0")
    vh.v.strike(rec, "test")
    vh.v.strike(rec, "test")
    q = vh.h.of_type("worker_quarantined")[0]
    assert q["retro_invalidated"] == 1
    assert vh.job.tasks[A].status is TaskStatus.DONE
    assert vh.job.tasks[B].status is TaskStatus.INVALIDATED
    assert vh.job.tasks[C].status is TaskStatus.DONE
    assert vh.job.tasks[ROW0].status is TaskStatus.PENDING  # cascaded
    causes = {e["task_id"]: e["cause"] for e in vh.h.of_type("task_invalidated")}
    assert causes == {B: "quarantine", ROW0: "quarantine"}
    await vh.h.dispatcher.drain()


async def test_two_wrong_results_quarantine_with_detection_latency() -> None:
    vh = VH(1, True)
    vh.produce("w0", A, wrong=True)
    vh.produce("w0", B, wrong=True)
    for _ in range(2):
        vh.dispatch()
        vh.reply(vh.check_attempt())
    assert vh.h.registry.get("w0").state is WorkerState.QUARANTINED
    fields = vh.v.report_fields()
    assert fields["quarantined"] == 1 and len(fields["detection_latency_s"]) == 1
    assert fields["detection_latency_s"][0] >= 0
    await vh.h.dispatcher.drain()


async def test_result_from_quarantined_worker_is_ignored() -> None:
    vh = VH(1, True)
    attempt = vh.send("w0", A)
    rec = vh.h.registry.get("w0")
    rec.strikes = 1
    vh.v.strike(rec, "test")
    vh.reply(attempt)
    assert "result_from_quarantined" in vh.security
    assert vh.job.tasks[A].result is None
    await vh.h.dispatcher.drain()


async def test_quarantine_is_sticky_across_reconnects() -> None:
    vh = VH(1, True)
    rec = vh.h.registry.get("w0")
    vh.v.quarantine(rec)
    for state in (WorkerState.CONNECTING, WorkerState.PROBING, WorkerState.ACTIVE):
        assert vh.h.registry.set_state(rec, state, "new session") is False
    assert rec.state is WorkerState.QUARANTINED
    assert rec not in vh.sched.eligible()


async def test_local_takes_over_when_every_remote_worker_is_quarantined() -> None:
    vh = VH(2, True, "scheduler.allow_local=false", "verification.enabled=false")
    for wid in ("w0", "w1"):
        vh.v.quarantine(vh.h.registry.get(wid))
    assert vh.sched.schedule_once() >= 1
    fallback = vh.h.of_type("task_fallback_local")
    assert fallback and fallback[0]["reason"] == "no_remote_workers"
    sent = {e["worker_id"] for e in vh.h.of_type("attempt_sent")}
    assert sent == {"local"}
    await vh.h.dispatcher.drain()


async def test_unsolicited_strikes_share_the_quarantine_rule() -> None:
    vh = VH(1, True)
    rec = vh.h.registry.get("w0")
    rec.strikes = 1
    channel = vh.h.channels["w0"]
    for _ in range(4):
        msg = P.make_message(
            P.TASK_RESULT,
            task_id=A,
            attempt_id="att_0000000000000000",
            status="error",
            error="x",
            compute_ms=0.0,
            queue_ms=0.0,
            t_recv_w=0.0,
            t_send_w=0.0,
        )
        vh.h.dispatcher.on_result(channel, msg)
    assert rec.state is WorkerState.QUARANTINED


# ------------------------------------------------------- stale and failed


async def test_stale_check_is_dropped_after_invalidation() -> None:
    vh = VH(1, True)
    vh.produce("w0", A)
    vh.job.invalidate(A)
    assert vh.dispatch() == 0 and vh.v.outstanding() == 0
    await vh.h.dispatcher.drain()


async def test_failed_check_goes_back_to_the_queue() -> None:
    vh = VH(1, True)
    vh.produce("w0", A)
    vh.dispatch()
    first = vh.check_attempt()
    vh.h.dispatcher.sweep_timeouts((first.sent_t or 0) + first.timeout_s + 1)
    assert first.status == "timeout" and vh.v.outstanding() == 1
    assert vh.job.tasks[A].status is TaskStatus.VERIFYING  # never re-run as work
    assert vh.dispatch() == 1 and vh.check_attempt().attempt_id != first.attempt_id
    await vh.h.dispatcher.drain()


async def test_check_result_arriving_after_invalidation_is_dropped() -> None:
    vh = VH(1, True)
    vh.produce("w0", A)
    vh.dispatch()
    check = vh.check_attempt()
    vh.job.tasks[A].produced_by = "someone-else"  # replaced meanwhile
    vh.reply(check)
    assert vh.v.outstanding() == 0 and vh.h.registry.get("w0").strikes == 0
    await vh.h.dispatcher.drain()


async def test_work_attempts_of_a_verified_task_do_not_cancel_its_check() -> None:
    vh = VH(2, True)
    vh.produce("w0", A)
    vh.dispatch()
    check = vh.check_attempt()
    late = vh.send("w1", A, purpose="replica")
    vh.reply(late)
    assert check.status == "inflight"
    await vh.h.dispatcher.drain()


# ------------------------------------------------------------------ report


async def test_report_has_verification_fields() -> None:
    vh = VH(1, True)
    vh.produce("w0", A)
    vh.dispatch()
    vh.reply(vh.check_attempt())
    report = build_report(
        vh.job,
        vh.cfg,
        vh.h.registry,
        vh.h.dispatcher.traffic,
        RunTiming(1.0, 1.0),
        {},
        0,
        vh.h.estimators,
        verifier=vh.v,
    )
    for key in (
        "verification_enabled",
        "verifications",
        "verification_mismatches",
        "verification_overhead_pct",
        "tiebreaks",
        "free_replica_matches",
        "repaired_tasks",
        "quarantined",
        "detection_latency_s",
    ):
        assert key in report, key
    assert report["verifications"] == 1 and report["verification_overhead_pct"] > 0
    assert report["attempts_total"] == 1  # verification attempts are not work attempts
    assert report["per_worker"]["w0"]["verified_ok"] == 1
    await vh.h.dispatcher.drain()


# ------------------------------------------------------- more paths


async def test_wrong_row_stats_json_is_caught() -> None:
    vh = VH(1, True)
    for tile in (A, B, C):
        vh.produce("local", tile)
    vh.produce("w0", ROW0, wrong=True)
    vh.dispatch()
    vh.reply(vh.check_attempt())
    assert vh.h.registry.get("w0").strikes == 1
    assert vh.job.tasks[ROW0].produced_by == "local" and vh.job.tasks[ROW0].verified
    await vh.h.dispatcher.drain()


async def test_partly_wrong_chunk_replaces_only_the_wrong_tile() -> None:
    vh = VH(1, True)
    vh.produce("w0", A, B, wrong=True)  # one pixel of the chunk: tile A only
    vh.dispatch()
    vh.reply(vh.check_attempt())
    assert vh.job.tasks[A].produced_by == "local"
    assert vh.job.tasks[B].produced_by == "w0" and vh.job.tasks[B].verified
    assert vh.job.tasks[B].status is TaskStatus.DONE
    await vh.h.dispatcher.drain()


async def test_random_sampling_after_probation() -> None:
    vh = VH(1, True, "verification.probation_tasks=0", "verification.base_prob=1")
    vh.produce("w0", A)
    assert [c.reason for c in vh.v.checks.values()] == ["random"]
    await vh.h.dispatcher.drain()


async def test_vouching_replica_without_a_pending_check() -> None:
    vh = VH(2, True, "verification.probation_tasks=0", "verification.base_prob=0")
    vh.boost("w1")
    vh.v.trusted_verified["w1"] = 10
    primary = vh.send("w0", A)
    replica = vh.send("w1", A, purpose="replica")
    vh.reply(primary)
    vh.reply(replica)
    assert vh.v.free_replica_matches == 1 and vh.job.tasks[A].verified
    assert vh.v.vouches("local") and not vh.v.vouches("ghost")
    await vh.h.dispatcher.drain()


async def test_free_compare_ignores_what_it_cannot_compare() -> None:
    vh = VH(1, True)
    attempt = vh.send("w0", A)
    honest = execute(*vh.job.task_input([A])).array
    vh.v.free_compare(attempt, honest)  # nobody else has a result for A yet
    vh.v.on_check_result(attempt, None)  # not a check: ignored
    vh.v.on_check_failed(attempt)
    assert vh.v.outstanding() == 0
    off = VH(1, True, "verification.enabled=false")
    off.v.free_compare(attempt, None)
    await vh.h.dispatcher.drain()


async def test_failed_untrusted_verifier_is_not_asked_again() -> None:
    vh = VH(3, False)
    vh.boost("w1", 60)
    vh.boost("w2", 20)
    vh.produce("w0", A)
    vh.dispatch()
    first = vh.check_attempt()
    assert first.worker_id == "w1"
    assert vh.dispatch() == 0  # the running check is not sent twice
    vh.h.dispatcher.sweep_timeouts((first.sent_t or 0) + first.timeout_s + 1)
    vh.dispatch()
    assert vh.check_attempt().worker_id == "w2"
    await vh.h.dispatcher.drain()


async def test_quarantine_closes_the_producers_running_check() -> None:
    vh = VH(1, True)
    vh.produce("w0", A)
    vh.dispatch()
    check = vh.check_attempt()
    vh.v.quarantine(vh.h.registry.get("w0"))
    assert vh.v.outstanding() == 0
    assert vh.job.tasks[A].status is TaskStatus.INVALIDATED
    vh.reply(check)  # arrives after: nothing to judge
    assert vh.h.registry.get("w0").strikes == 0
    clean = VH(1, True)
    clean.v.quarantine(clean.h.registry.get("w0"))  # nothing to repair
    assert clean.v.repaired_tasks == 0
    await vh.h.dispatcher.drain()


async def test_a_copy_of_part_of_a_chunk_is_judged_on_that_part_only() -> None:
    vh = VH(2, True)
    copy = vh.send("w1", A)
    vh.produce("w0", A, B)
    vh.reply(copy)  # late, honest, and only one of the two tiles
    vh.dispatch()
    vh.reply(vh.check_attempt())
    assert vh.h.registry.get("w1").strikes == 0
    assert vh.h.registry.get("w0").strikes == 0
    assert vh.job.tasks[A].verified and vh.job.tasks[B].verified
    await vh.h.dispatcher.drain()


async def test_a_wrong_copy_of_part_of_a_chunk_is_still_struck() -> None:
    vh = VH(2, True)
    copy = vh.send("w1", A)
    vh.produce("w0", A, B)
    vh.reply(copy, wrong=True)
    vh.dispatch()
    vh.reply(vh.check_attempt())
    assert vh.h.registry.get("w1").strikes == 1
    assert vh.h.registry.get("w0").strikes == 0
    await vh.h.dispatcher.drain()


async def test_a_trusted_copy_of_part_of_a_chunk_leaves_the_rest_to_be_checked() -> None:
    vh = VH(1, True)
    copy = vh.send("local", A)
    vh.produce("w0", A, B)
    vh.reply(copy)
    assert not vh.job.tasks[B].verified
    assert vh.v.outstanding() == 1
    await vh.h.dispatcher.drain()


# --------------------------------------------- one lie: everything is checked


async def test_first_strike_checks_what_nobody_checked_and_what_comes_next() -> None:
    vh = VH(2, True, "verification.probation_tasks=1", "verification.base_prob=0")
    vh.boost("w0")
    vh.v.accepted_seen["w0"] = 1  # past probation: nothing is checked by chance
    vh.v.vcfg.low_rep_boost = 0
    vh.produce("w0", A, B, wrong=True)
    vh.v.accepted_seen["w1"] = 1
    vh.produce("w1", C)
    assert vh.v.outstanding() == 0
    rec = vh.h.registry.get("w0")
    vh.v.strike(rec, "test")
    (check,) = vh.v.checks.values()  # one for the chunk, none for the other worker
    assert (check.producer, check.claims, check.reason) == ("w0", (A, B), "strike")
    assert vh.job.tasks[A].status is TaskStatus.VERIFYING
    vh.dispatch()
    vh.reply(vh.check_attempt())
    assert rec.state is WorkerState.QUARANTINED  # the older lie was the second strike
    assert vh.job.tasks[A].produced_by == "local" and vh.job.tasks[A].verified
    vh.v.strike(vh.h.registry.get("w1"), "test")
    vh.dispatch()
    vh.reply(vh.check_attempt())
    vh.produce("w1", D)
    assert [c.reason for c in vh.v.checks.values()] == ["strike"]  # new results as well
    await vh.h.dispatcher.drain()


async def test_recheck_leaves_out_confirmed_replaced_and_finished_results() -> None:
    vh = VH(2, True, "verification.probation_tasks=0", "verification.base_prob=0")
    vh.v.vcfg.low_rep_boost = 0
    vh.produce("w0", A)
    vh.produce("w0", B)
    vh.job.tasks[A].verified = True
    vh.job.invalidate(B)
    vh.produce("w1", B)
    vh.v.strike(vh.h.registry.get("w0"), "test")
    assert vh.v.outstanding() == 0
    vh.job.end_t = 1.0  # the final result is being put together: nothing may change
    vh.v.strike(vh.h.registry.get("w1"), "test")
    vh.v.strike(vh.h.registry.get("w1"), "test")
    assert vh.v.outstanding() == 0
    assert vh.job.tasks[B].status is TaskStatus.DONE
    assert vh.h.registry.get("w1").state is WorkerState.QUARANTINED
    await vh.h.dispatcher.drain()


async def test_a_worker_with_a_strike_does_not_vouch() -> None:
    vh = VH(1, True)
    vh.boost("w0")
    vh.v.trusted_verified["w0"] = 10
    assert vh.v.vouches("w0")
    vh.h.registry.get("w0").strikes = 1
    assert not vh.v.vouches("w0")
    await vh.h.dispatcher.drain()


# ---------------------------------------------------------- check every result


async def test_check_all_checks_everything_and_only_the_laptop_confirms() -> None:
    vh = VH(
        2, True, "verification.check_all=true", "verification.probation_tasks=0",
        "verification.base_prob=0",
    )  # fmt: skip
    vh.boost("w0")
    vh.boost("w1")
    vh.v.trusted_verified = {"w0": 10, "w1": 10}
    assert not vh.v.vouches("w1") and vh.v.vouches("local")
    vh.produce("w0", A)
    assert [c.reason for c in vh.v.checks.values()] == ["all"]
    before = vh.v.report_fields()["unverified_results"]
    vh.dispatch()
    vh.reply(vh.check_attempt())
    assert vh.job.tasks[A].verified
    assert vh.v.report_fields()["unverified_results"] == before - 1
    await vh.h.dispatcher.drain()


async def test_check_all_waits_for_the_laptop_instead_of_skipping() -> None:
    vh = VH(1, False, "verification.check_all=true")
    vh.produce("w0", A)
    assert vh.dispatch() == 0
    assert vh.v.outstanding() == 1 and vh.v.skipped == 0
    await vh.h.dispatcher.drain()


async def test_an_outdated_check_does_not_disturb_the_check_of_the_new_result() -> None:
    vh = VH(1, True, "verification.check_all=true")
    row = [t.task_id for t in vh.job.tasks.values() if t.stage == 1 and t.row == 0]
    for tile in row:
        vh.produce("local", tile)
    vh.produce("w0", ROW0)
    vh.dispatch()
    old = vh.check_attempt()
    vh.job.invalidate(ROW0)
    vh.job.refresh()
    vh.produce("w0", ROW0)  # the same task again, with a check of its own
    vh.reply(old)
    vh.dispatch()
    vh.reply(vh.check_attempt())
    assert vh.job.tasks[ROW0].verified
    await vh.h.dispatcher.drain()


async def test_replacing_one_tile_keeps_the_check_of_the_others() -> None:
    vh = VH(2, True)
    vh.produce("w0", A, B)
    vh.dispatch()
    running = vh.check_attempt()
    vh.job.replace_result(A, vh.job.tasks[A].result, "local")  # settled by another check
    vh.reply(running)
    assert vh.job.tasks[B].verified
    assert vh.v.outstanding() == 0
    await vh.h.dispatcher.drain()
