"""Sending tasks and receiving results (spec Phase 4 item 7, S.8).

Send path (:meth:`Dispatcher.send`):

1. take the chunk's input from the job (``job.task_input``), pack it,
2. create an :class:`Attempt` (unique ``attempt_id``, ``predicted_s``,
   ``timeout_s``), register it in the job (tasks become RUNNING) and in the
   worker's ``inflight`` map, remember which *session* it was sent to,
3. write the frame in a background task (so a slow link never blocks the
   scheduler); if the write fails the attempt is ``lost`` and requeued.

Result path (:meth:`Dispatcher.on_result`). Every check happens **before**
anything is accepted:

* unknown ``attempt_id`` → *unsolicited*; more than 3 per minute from one
  connection → disconnect and strike (S.8 item 3);
* attempt sent to another session → ``result_from_wrong_worker``, rejected,
  counted as a failure of the sender (S.8 item 2: a worker cannot submit
  results for someone else's work);
* attempt no longer in flight → *late* (Phase 5 item 5): a result for an
  attempt that **timed out or was lost** is still accepted if it is ``ok`` and
  one of its tasks has no result yet (attempt ``late_accepted``, other copies
  cancelled); anything else is logged as ``LATE ignored`` and changes nothing;
* ``status: error`` → attempt ``error``, tasks back to READY, and the worker
  backs off (0.25 s, 0.5 s, ... up to 10 s, ``WorkerRecord.note_error``);
* payload fails its SHA-256 → *transmission* error (not dishonesty):
  ``error``, rescheduled, ``INTEGRITY_FAIL`` on the console;
* wrong output shape / malformed JSON result → ``rejected``, security-logged;
* stale (an input changed since sending, see ``Job.attempt_is_current``) →
  discarded.

Accepted results are split per tile, stored with ``job.mark_done`` (which is
idempotent: the first accepted result wins), the worker's speed estimate is
refined (EWMA, spec 8.6), other in-flight copies of the same tasks are
cancelled, and the scheduler is woken up.

Worker-reported ``compute_ms``/``queue_ms`` are clamped to what the
coordinator measured itself (S.6.8).

Timeouts (Phase 5 item 2): :meth:`Dispatcher.sweep_timeouts` (called by the
failure detector's check loop) ends every attempt older than its
``timeout_s``: status ``timeout``, ``timed_out`` set, ``TASK_CANCEL`` sent, the
tasks requeued unless another copy is still in flight.

Every outcome feeds :class:`~mdc.coordinator.reputation.Reputation` (Phase 7):
a Beta success/failure event and, once per attempt, a λ sample (a late result
accepted after its timeout is a success but not a second sample). When a
worker's rep crosses 0.3 downward a ``REPUTATION`` warning is printed once.
``attempt_sent`` carries ``predicted_R = rep * exp(-λ * predicted_s)``.

Network estimates (Phase 6): every attempt is predicted as
``queue_wait + rtt + wire_bytes / bw + compute`` from the shared
:class:`~mdc.coordinator.netestimator.NetEstimator` (also for ``round_robin``,
``local`` and the fallback, so timeouts account for queueing and transfer).
Each send records the input's compression ratio; each accepted result
records the output's ratio and a passive bandwidth sample.

Energy ledger (Phase 8): every send commits the attempt's predicted energy
(``p_compute * compute + p_tx * transfer`` for the worker's device class,
logged as ``attempt_sent.predicted_energy_j``). Every way an attempt ends goes
through :meth:`Dispatcher._finish`, which settles it exactly once: a result
that arrived (``ok``, or a stale ``late``) is charged the energy computed from
the measured times (worker ``compute_ms``, already clamped to the round trip
we measured, plus the rest of the round trip minus queueing as transfer); a
failed attempt (timeout, lost, error, rejected, cancelled) is charged its
prediction, since the device probably did part of the work. A late result
accepted after a timeout finds its attempt already settled and is not charged
twice.

Console (R6): every ``TASK_ASSIGN``, ``TASK_RESULT`` and ``TASK_CANCEL`` is a
NET line, as are ``INTEGRITY_FAIL``, ``INVALID``, ``TIMEOUT``, ``RETRY``,
``LATE`` and (Phase 9) ``REPLICA``, which gives the reason for every extra
copy (``R=0.71 < target 0.90``); ``TASK_ASSIGN`` shows ``purpose=``. An error
backoff is the ``worker_cooldown`` event; the ``TASK_RESULT status=error``
line before it is what the console shows.

Verification (Phase 10, :mod:`mdc.coordinator.verifier`): every stored work
result goes to :meth:`Verifier.on_accepted`; ``verify``/``tiebreak`` results
pass the same validation and go to :meth:`Verifier.on_check_result` instead of
being stored; a copy that is no longer needed (cancelled, late, or a chunk
partly delivered by another worker) is still decoded and compared for free
(:meth:`Verifier.free_compare`); a result from a QUARANTINED worker is ignored
and security-logged (``result_from_quarantined``). Attempt ids are
shown as their first 12 characters (``att_`` + 8 hex digits): a prefix of the
full id in ``events.jsonl`` and on the worker's console, short enough that the
line's other fields fit in the 160-character limit (see DECISIONS.md).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

import numpy as np

from mdc.common import protocol as P
from mdc.common.config import Config
from mdc.common.events import EventLogger
from mdc.common.ids import new_id
from mdc.common.netlog import FAIL, OK, WARN, NetLog, format_bytes, format_ms
from mdc.common.ratelimit import SlidingCounter
from mdc.common.timeutil import monotonic
from mdc.common.validation import ValidationError, clamp_durations, validate_json_result
from mdc.coordinator.estimators import Estimators
from mdc.coordinator.job import WORK_PURPOSES, Attempt, Job
from mdc.coordinator.policies.base import Assignment, predict_seconds
from mdc.coordinator.registry import Registry, WorkerRecord, WorkerState
from mdc.coordinator.reputation import battery_eligible
from mdc.coordinator.security_log import SecurityLog

if TYPE_CHECKING:
    from mdc.coordinator.verifier import Verifier

log = logging.getLogger(__name__)

CHECK_PURPOSES = frozenset({"verify", "tiebreak"})

UNSOLICITED_PER_MINUTE = 3
MEASURED_STATUSES = frozenset({"ok", "late"})  # a result arrived: charge measured times
SHOWN_ID_CHARS = 12


def shown_id(attempt_id: str) -> str:
    """The console form of an attempt id: a unique-enough, greppable prefix."""
    return attempt_id[:SHOWN_ID_CHARS]


class Channel(Protocol):
    """The part of a server connection the dispatcher uses."""

    session_id: str
    worker_id: str

    @property
    def peer(self) -> str:
        """Console label of the peer."""
        ...

    unsolicited: SlidingCounter

    async def send(self, msg: P.Message) -> int:
        """Write one frame; return bytes written."""
        ...

    def close(self) -> None:
        """Drop the connection."""
        ...


@dataclass
class TrafficCounters:
    """Message/byte counters for the run report."""

    messages_sent: int = 0
    bytes_sent: int = 0
    bytes_received: int = 0


class Dispatcher:
    """Turns assignments into TASK_ASSIGN frames and TASK_RESULT frames into progress."""

    def __init__(
        self,
        config: Config,
        registry: Registry,
        events: EventLogger,
        security_log: SecurityLog,
        channel_for: Callable[[str], Channel | None],
        on_progress: Callable[[], None],
        netlog: NetLog | None = None,
        estimators: Estimators | None = None,
    ) -> None:
        self.cfg = config
        self.registry = registry
        self.events = events
        self.security_log = security_log
        self.channel_for = channel_for
        self.on_progress = on_progress
        self.netlog = netlog
        self.estimators = estimators if estimators is not None else Estimators.from_config(config)
        self.reputation = self.estimators.reputation
        self.netest = self.estimators.netest
        self.energy = self.estimators.energy
        self.job: Job | None = None
        self.traffic = TrafficCounters()
        self._attempt_session: dict[str, str] = {}
        self._send_tasks: set[asyncio.Task[None]] = set()
        self.verifier: Verifier | None = None  # Phase 10, set by attach_verifier

    def attach_verifier(self, verifier: Verifier) -> None:
        """Connect the verifier both ways (it sends checks through this dispatcher)."""
        self.verifier = verifier
        verifier.attach(self)

    def start_job(self, job: Job) -> None:
        """Attach the job whose tasks are dispatched from now on."""
        self.job = job
        self._attempt_session.clear()

    def _peer(self, worker_id: str) -> str:
        record = self.registry.get(worker_id)
        return record.peer() if record is not None else worker_id

    # ------------------------------------------------------------ predictions

    def queue_wait_s(self, record: WorkerRecord, now: float | None = None) -> float:
        """Remaining predicted time of ``record``'s in-flight attempts / its slots."""
        now = monotonic() if now is None else now
        remaining = sum(
            max(0.0, a.predicted_s - (now - (a.sent_t or now))) for a in record.inflight.values()
        )
        return remaining / max(1, record.slots)

    def predict_s(self, task_ids: list[str] | tuple[str, ...], record: WorkerRecord) -> float:
        """``queue_wait + rtt + wire_bytes / bw + compute`` for assignments without one."""
        if self.job is None:
            return 0.0
        return predict_seconds(
            self.job,
            task_ids,
            record.ms_per_unit,
            self.netest.rtt(record.worker_id),
            self.netest.bw(record.worker_id),
            self.queue_wait_s(record),
            self.netest.compression_table(),
        )

    def predict_energy_j(
        self, task_ids: list[str] | tuple[str, ...], record: WorkerRecord
    ) -> float:
        """Predicted energy of a chunk on ``record`` (compute + transfer, no queue wait)."""
        if self.job is None:
            return 0.0
        return self.estimators.chunk_energy_j(self.job, task_ids, record)

    def measured_energy_j(self, attempt: Attempt, record: WorkerRecord) -> float:
        """Energy from the measured times of an answered attempt.

        compute = the worker's ``compute_ms`` (clamped to our measured round trip
        when the result arrived); transfer = round trip - compute - queueing.
        Queueing is excluded because a device waiting for its turn is idle for
        this attempt (same split as ``metrics.busy_seconds``).
        """
        compute_s = (attempt.compute_ms or 0.0) / 1000.0
        total_s = (attempt.result_t or attempt.sent_t or 0.0) - (attempt.sent_t or 0.0)
        queue_s = (attempt.queue_ms or 0.0) / 1000.0
        transfer_s = max(0.0, total_s - compute_s - queue_s)
        return self.energy.predict_j(record.device_class, compute_s, transfer_s)

    def timeout_s(self, predicted_s: float) -> float:
        """``max(min, factor * predicted + slack)`` (spec Phase 5 item 2 enforces it)."""
        lv = self.cfg.liveness
        return max(
            lv.task_timeout_min_s, lv.task_timeout_factor * predicted_s + lv.task_timeout_slack_s
        )

    # ------------------------------------------------------------------ send

    def send(self, assignment: Assignment) -> Attempt | None:
        """Create and send one attempt. Returns ``None`` if it could not be sent."""
        job = self.job
        record = self.registry.get(assignment.worker_id)
        channel = self.channel_for(assignment.worker_id)
        if job is None or record is None or channel is None:
            return None
        task_ids = list(assignment.task_ids)
        kind, params, data = job.task_input(task_ids)
        fields: dict[str, Any] = {}
        payload = b""
        if data is not None:
            fields, payload = P.pack_array(
                np.ascontiguousarray(data),
                self.cfg.network.compression,
                self.cfg.network.zlib_level,
            )
            self.netest.on_compression(kind, "in", int(data.nbytes), len(payload))
        predicted = (
            assignment.predicted_s
            if assignment.predicted_s is not None
            else self.predict_s(task_ids, record)
        )
        attempt = Attempt(
            attempt_id=new_id("att"),
            task_ids=task_ids,
            worker_id=record.worker_id,
            purpose=assignment.purpose,
            predicted_s=predicted,
            timeout_s=self.timeout_s(predicted),
            bytes_in=len(payload),
        )
        energy_j = self.predict_energy_j(task_ids, record)
        job.start_attempt(attempt)
        self.energy.commit(record, attempt.attempt_id, energy_j)
        record.inflight[attempt.attempt_id] = attempt
        record.attempts_sent += 1
        record.chunk_tiles_sent += len(task_ids)
        self._attempt_session[attempt.attempt_id] = channel.session_id
        msg = P.make_message(
            P.TASK_ASSIGN,
            payload,
            task_id=task_ids[0],
            attempt_id=attempt.attempt_id,
            kind=kind,
            params=params,
            **fields,
        )
        self.events.emit(
            "attempt_sent",
            attempt_id=attempt.attempt_id,
            task_ids=task_ids,
            n_tiles=len(task_ids),
            worker_id=record.worker_id,
            purpose=attempt.purpose,
            predicted_s=round(predicted, 4),
            timeout_s=round(attempt.timeout_s, 4),
            bytes_in=len(payload),
            est_rtt_s=round(self.netest.rtt(record.worker_id), 5),
            est_bw_bytes_per_s=round(self.netest.bw(record.worker_id), 1),
            predicted_R=round(
                self.reputation.reliability(
                    record.worker_id,
                    predicted,
                    trusted=record.trusted,
                    eligible=battery_eligible(record.battery, self.cfg.workers.min_battery_pct),
                ),
                6,
            ),
            predicted_energy_j=round(energy_j, 4),
            # Phase 9: the policy's score (tesar); None for policies without a cost model.
            cost=None if assignment.cost is None else round(assignment.cost, 6),
        )
        if self.netlog is not None:
            self.netlog.sent(
                channel.peer,
                "TASK_ASSIGN",
                attempt=shown_id(attempt.attempt_id),
                tiles=len(task_ids),
                bytes=format_bytes(len(payload)),
                purpose=attempt.purpose,
                timeout=f"{attempt.timeout_s:.1f}s",
            )
            if attempt.purpose == "replica":
                self._replica_line(channel.peer, attempt, assignment.group_reliability)
        task = asyncio.create_task(self._write(channel, msg, attempt))
        self._send_tasks.add(task)
        task.add_done_callback(self._send_tasks.discard)
        return attempt

    def _replica_line(self, peer: str, attempt: Attempt, group: float | None) -> None:
        """``REPLICA`` NET line: why an extra copy was sent (spec Phase 9 rules)."""
        if self.netlog is None:
            return
        target = self.cfg.scheduler.reliability_target
        why = f"R={group:.2f} < target {target:.2f}" if group is not None else "extra copy"
        copies = 0
        if self.job is not None:
            copies = len(self.job.work_inflight(attempt.task_ids[0]))
        self.netlog.local(peer, "REPLICA", why, attempt=shown_id(attempt.attempt_id), copies=copies)

    async def _write(self, channel: Channel, msg: P.Message, attempt: Attempt) -> None:
        try:
            sent = await channel.send(msg)
        except (OSError, P.WireError, ConnectionError) as exc:
            log.info("sending %s failed: %s", attempt.attempt_id, type(exc).__name__)
            self.mark_lost(attempt, "send_failed")
            self.on_progress()
            return
        self.traffic.messages_sent += 1
        self.traffic.bytes_sent += sent

    # -------------------------------------------------------------- failures

    def _finish(self, attempt: Attempt, status: str) -> WorkerRecord | None:
        """Close an attempt: status, inflight bookkeeping, energy settlement (once)."""
        attempt.status = status
        if attempt.result_t is None:
            attempt.result_t = monotonic()
        record = self.registry.get(attempt.worker_id)
        if record is not None:
            record.inflight.pop(attempt.attempt_id, None)
        predicted = self.energy.committed_j(attempt.attempt_id)
        if predicted is not None:  # None: already settled (e.g. late result after a timeout)
            charged = (
                self.measured_energy_j(attempt, record)
                if record is not None and status in MEASURED_STATUSES
                else predicted
            )
            self.energy.settle(record, attempt.attempt_id, charged)
        return record

    def mark_lost(self, attempt: Attempt, reason: str) -> None:
        """The worker went away (or the send failed): requeue the attempt's tasks."""
        if attempt.status != "inflight":
            return
        record = self._finish(attempt, "lost")
        if record is not None:
            record.failed += 1
        self._record_failure(attempt, "disconnect")
        self.events.emit(
            "attempt_lost",
            attempt_id=attempt.attempt_id,
            worker_id=attempt.worker_id,
            reason=reason,
        )
        self._requeue_and_announce(attempt)

    def on_disconnect(self, record: WorkerRecord, reason: str) -> int:
        """Mark every in-flight attempt of ``record`` lost; return how many."""
        attempts = list(record.inflight.values())
        for attempt in attempts:
            self.mark_lost(attempt, reason)
        if attempts:
            self.on_progress()
        return len(attempts)

    def _record_failure(self, attempt: Attempt, kind: str) -> None:
        """Reputation + λ sample for a failed attempt; warn once when rep drops below 0.3."""
        wid = attempt.worker_id
        self.reputation.record_attempt(wid, True, attempt.predicted_s)
        if not self.reputation.record_failure(wid, kind):
            return
        rep, lam = self.reputation.rep(wid), self.reputation.failure_rate(wid)
        self.events.emit("reputation_low", worker_id=wid, rep=round(rep, 4), **{"lambda": lam})
        if self.netlog is not None:
            self.netlog.local(
                self._peer(wid), "REPUTATION", f"rep={rep:.2f} λ={lam:.2g}/s", sev="warn"
            )

    def _requeue_and_announce(self, attempt: Attempt) -> None:
        """Requeue a failed attempt's tasks; a RETRY line for each one that is runnable again.

        A failed check attempt instead goes back to the verifier's queue.
        """
        job = self.job
        if job is None:
            return
        if attempt.purpose in CHECK_PURPOSES:
            if self.verifier is not None:
                self.verifier.on_check_failed(attempt)
            return
        for tid in attempt.task_ids:
            if job.requeue(tid) and self.netlog is not None:
                self.netlog.local(
                    self._peer(attempt.worker_id),
                    "RETRY",
                    f"{tid} back in the queue",
                    attempt=len(job.tasks[tid].attempts) + 1,
                    after=attempt.status,
                )

    def sweep_timeouts(self, now: float | None = None) -> int:
        """Time out every in-flight attempt older than its ``timeout_s``; return how many.

        The tasks are requeued only if no other copy of them is still in flight
        (``Job.requeue`` checks that). The attempt stays known: a result that
        arrives later may still be accepted (see :meth:`on_result`).
        """
        job = self.job
        if job is None:
            return 0
        now = monotonic() if now is None else now
        expired = [
            a
            for a in job.attempts.values()
            if a.status == "inflight" and a.sent_t is not None and now - a.sent_t > a.timeout_s
        ]
        for attempt in expired:
            record = self._finish(attempt, "timeout")
            attempt.timed_out = True
            if record is not None:
                record.failed += 1
            self._record_failure(attempt, "timeout")
            waited = now - (attempt.sent_t or now)
            self.events.emit(
                "attempt_timeout",
                attempt_id=attempt.attempt_id,
                worker_id=attempt.worker_id,
                task_ids=attempt.task_ids,
                timeout_s=round(attempt.timeout_s, 4),
                waited_s=round(waited, 4),
            )
            if self.netlog is not None:
                self.netlog.local(
                    self._peer(attempt.worker_id),
                    "TIMEOUT",
                    "no result in time",
                    sev=WARN,
                    attempt=shown_id(attempt.attempt_id),
                    waited=format_ms(waited),
                    limit=f"{attempt.timeout_s:.1f}s",
                )
            self._send_cancel(attempt, "timeout")
            self._requeue_and_announce(attempt)
        if expired:
            self.on_progress()
        return len(expired)

    def _send_cancel(self, attempt: Attempt, reason: str) -> None:
        """Tell the worker to drop an attempt (only on the session it was sent to)."""
        channel = self.channel_for(attempt.worker_id)
        if channel is None or self._attempt_session.get(attempt.attempt_id) != channel.session_id:
            return
        if self.netlog is not None:
            self.netlog.sent(
                channel.peer, "TASK_CANCEL", reason, attempt=shown_id(attempt.attempt_id)
            )
        task = asyncio.create_task(
            self._quiet_send(channel, P.make_message(P.TASK_CANCEL, attempt_id=attempt.attempt_id))
        )
        self._send_tasks.add(task)
        task.add_done_callback(self._send_tasks.discard)

    def cancel(self, attempt: Attempt, reason: str) -> None:
        """Cancel an in-flight attempt (its result is no longer needed)."""
        if attempt.status != "inflight":
            return
        self._finish(attempt, "cancelled")
        self.events.emit(
            "attempt_cancelled",
            attempt_id=attempt.attempt_id,
            worker_id=attempt.worker_id,
            reason=reason,
        )
        self._send_cancel(attempt, reason)
        if attempt.purpose in CHECK_PURPOSES and self.verifier is not None:
            self.verifier.on_check_failed(attempt)

    def cancel_and_requeue(self, attempt: Attempt, reason: str) -> None:
        """Cancel an in-flight attempt whose worker may not finish it (quarantine)."""
        if attempt.status != "inflight":
            return
        self.cancel(attempt, reason)
        if attempt.purpose in WORK_PURPOSES:
            self._requeue_and_announce(attempt)

    async def _quiet_send(self, channel: Channel, msg: P.Message) -> None:
        with contextlib.suppress(OSError, P.WireError, ConnectionError):
            self.traffic.bytes_sent += await channel.send(msg)
            self.traffic.messages_sent += 1

    # --------------------------------------------------------------- results

    def on_result(self, channel: Channel, msg: P.Message) -> None:
        """Handle one (schema-validated) TASK_RESULT from ``channel``.

        Three steps, each of which may reject the result: who sent it
        (:meth:`_owned_attempt`), is it still wanted and well-formed
        (:meth:`_decode`), then acceptance (:meth:`_accept`).
        """
        self.traffic.bytes_received += len(msg.payload)
        job = self.job
        attempt = self._owned_attempt(channel, msg.header["attempt_id"])
        if job is None or attempt is None:
            return
        record = self.registry.get(attempt.worker_id)
        if record is not None and record.state is WorkerState.QUARANTINED:
            # Its results are never used again (S.8 item 6); its attempts were cancelled.
            self.security_log.emit(
                "result_from_quarantined",
                worker_id=attempt.worker_id,
                attempt_id=attempt.attempt_id,
            )
            self._emit_late(attempt, accepted=False)
            return
        if attempt.status != "inflight":
            if attempt.purpose in WORK_PURPOSES and self._late_result_wanted(job, attempt, msg):
                output = self._decode(job, attempt, msg)
                if output is not None:
                    self._accept(job, attempt, output, late=True)
                    return
            self._emit_late(attempt, accepted=False)
            if attempt.purpose in WORK_PURPOSES and self.verifier is not None:
                late_output = self._decode_unused(job, attempt, msg)
                if late_output is not None:
                    self.verifier.free_compare(attempt, late_output)
            return
        output = self._decode(job, attempt, msg)
        if output is None:
            return
        if attempt.purpose in CHECK_PURPOSES:
            self._accept_check(job, attempt, output)
        else:
            self._accept(job, attempt, output)

    @staticmethod
    def _late_result_wanted(job: Job, attempt: Attempt, msg: P.Message) -> bool:
        """Phase 5 item 5: only an ``ok`` result of a timed-out/lost attempt, still needed.

        The session check already happened in :meth:`_owned_attempt`.
        """
        return (
            attempt.status in {"timeout", "lost"}
            and msg.header["status"] == "ok"
            and any(job.tasks[t].result is None for t in attempt.task_ids)
        )

    def _owned_attempt(self, channel: Channel, attempt_id: str) -> Attempt | None:
        """The attempt if ``channel`` may report it; otherwise handle the abuse, return None.

        Unknown ids are *unsolicited* (rate-limited, S.8 item 3); an attempt sent to a
        different worker or session is a ``result_from_wrong_worker`` (S.8 item 2).
        """
        job = self.job
        attempt = job.attempts.get(attempt_id) if job is not None else None
        if attempt is None:
            self._unsolicited(channel, attempt_id)
            return None
        sent_session = self._attempt_session.get(attempt.attempt_id)
        if attempt.worker_id != channel.worker_id or sent_session != channel.session_id:
            self.security_log.emit(
                "result_from_wrong_worker",
                attempt_id=attempt.attempt_id,
                sender=channel.worker_id,
                owner=attempt.worker_id,
            )
            if self.netlog is not None:
                self.netlog.received(
                    channel.peer,
                    "INVALID",
                    "result for another worker's attempt",
                    attempt=shown_id(attempt.attempt_id),
                )
            sender = self.registry.get(channel.worker_id)
            if sender is not None:
                sender.failed += 1
            return None
        return attempt

    def _decode(self, job: Job, attempt: Attempt, msg: P.Message) -> Any:
        """Record timings, then validate and decode the output; ``None`` if rejected."""
        h = msg.header
        now = monotonic()
        attempt.result_t = now
        attempt.bytes_out = len(msg.payload)
        total_s = now - (attempt.sent_t or now)
        attempt.compute_ms, attempt.queue_ms = clamp_durations(
            h["compute_ms"], h["queue_ms"], total_s
        )
        if h["status"] == "error":
            self._fail(attempt, "error", detail=str(h.get("error")))
            self._backoff(attempt.worker_id)
            return None
        try:
            output = self._extract_output(job, attempt, msg)
        except P.IntegrityError:
            if self.netlog is not None:
                self.netlog.received(
                    self._peer(attempt.worker_id),
                    "INTEGRITY_FAIL",
                    "payload SHA-256 mismatch; rescheduling",
                    attempt=shown_id(attempt.attempt_id),
                )
            self._fail(attempt, "error", "integrity")
            return None
        except ValidationError as exc:
            self.security_log.emit(
                "validation_failed",
                worker_id=attempt.worker_id,
                attempt_id=attempt.attempt_id,
                detail=str(exc),
            )
            if self.netlog is not None:
                self.netlog.received(
                    self._peer(attempt.worker_id),
                    "INVALID",
                    str(exc),
                    attempt=shown_id(attempt.attempt_id),
                )
            self._fail(attempt, "rejected", str(exc))
            return None
        if not job.attempt_is_current(attempt):
            # An input of this chunk was invalidated after sending: stale result.
            self._finish(attempt, "late")
            self._emit_result(attempt, "late", total_s)
            if attempt.purpose in CHECK_PURPOSES and self.verifier is not None:
                self.verifier.on_check_failed(attempt)
            self.on_progress()
            return None
        return output

    def _decode_unused(self, job: Job, attempt: Attempt, msg: P.Message) -> Any:
        """Decode a result nobody waits for any more (free comparison, Phase 10).

        Touches neither the attempt's status nor its energy settlement: it ended
        already. Anything malformed or stale is simply not compared.
        """
        if msg.header["status"] != "ok" or not job.attempt_is_current(attempt):
            return None
        try:
            return self._extract_output(job, attempt, msg)
        except (P.IntegrityError, ValidationError):
            return None

    def _accept_check(self, job: Job, attempt: Attempt, output: Any) -> None:
        """A verify/tiebreak result: bookkeeping like any answered attempt, then judging."""
        self._finish(attempt, "ok")
        self.reputation.record_success(attempt.worker_id)
        self.reputation.record_attempt(attempt.worker_id, False, attempt.predicted_s)
        record = self.registry.get(attempt.worker_id)
        if record is not None:
            record.note_success()
            work = sum(job.tasks[t].work_units for t in attempt.task_ids)
            record.observe_speed(
                job.tasks[attempt.task_ids[0]].kind, attempt.compute_ms or 0.0, work
            )
        self._emit_result(attempt, "ok", (attempt.result_t or 0.0) - (attempt.sent_t or 0.0))
        if self.verifier is not None:
            self.verifier.on_check_result(attempt, output)
        self.on_progress()

    def _accept(self, job: Job, attempt: Attempt, output: Any, late: bool = False) -> None:
        """Store the result (first result wins), update estimates, cancel duplicates."""
        producer = self.registry.get(attempt.worker_id)
        # The trusted local worker is the ground truth: its results count as verified.
        trusted = producer is not None and producer.trusted
        if isinstance(output, np.ndarray):
            accepted = job.apply_chunk_output(attempt.task_ids, output, attempt.worker_id, trusted)
        else:
            first = attempt.task_ids[0]
            accepted = [first] if job.mark_done(first, output, attempt.worker_id, trusted) else []
        self._finish(attempt, "late_accepted" if late else "ok")
        self.reputation.record_success(attempt.worker_id)
        if not late:  # a late attempt already counted once, as a timeout
            self.reputation.record_attempt(attempt.worker_id, False, attempt.predicted_s)
        record = self.registry.get(attempt.worker_id)
        if record is not None:
            record.note_success()
            record.completed += 1
            record.tiles_done += len(accepted)
            work = sum(job.tasks[t].work_units for t in attempt.task_ids)
            record.observe_speed(
                job.tasks[attempt.task_ids[0]].kind, attempt.compute_ms or 0.0, work
            )
        total_s = (attempt.result_t or 0.0) - (attempt.sent_t or 0.0)
        if isinstance(output, np.ndarray):
            kind = job.tasks[attempt.task_ids[0]].kind
            self.netest.on_compression(kind, "out", int(output.nbytes), attempt.bytes_out)
        if not late:  # a late result's round trip says nothing about the link
            self.netest.on_transfer(
                attempt.worker_id,
                total_s,
                attempt.compute_ms,
                attempt.queue_ms,
                attempt.bytes_in,
                attempt.bytes_out,
            )
        if late:
            self._emit_late(attempt, accepted=True)
        self._emit_result(attempt, "ok", total_s)
        for tid in accepted:
            self.events.emit(
                "task_done",
                task_id=tid,
                worker_id=attempt.worker_id,
                verified=job.tasks[tid].verified,
            )
        for tid in attempt.task_ids:
            for other in job.work_inflight(tid):  # checks of these tasks keep running
                self.cancel(other, "task already done")
        if self.verifier is not None:
            self.verifier.on_accepted(attempt, accepted)
            if len(accepted) < len(attempt.task_ids):
                self.verifier.free_compare(attempt, output)
        self.on_progress()

    def _extract_output(self, job: Job, attempt: Attempt, msg: P.Message) -> Any:
        """Validate and decode a successful result (raises on anything wrong)."""
        h = msg.header
        first = job.tasks[attempt.task_ids[0]]
        expected_shape = job.expected_output_shape(attempt.task_ids)
        if expected_shape is not None:
            if "shape" not in h:
                raise ValidationError("image result without an array")
            if h["dtype"] != "uint8" or tuple(h["shape"]) != expected_shape:
                raise ValidationError(
                    f"result shape {h['shape']} ({h['dtype']}) != expected {expected_shape}"
                )
            return P.unpack_array(h, msg.payload, self.cfg.network.max_raw_array_bytes)
        if "shape" in h:
            raise ValidationError(f"{first.kind} result must be JSON, not an array")
        result = validate_json_result(first.kind, h.get("json_result"))
        if first.kind == "row_stats" and job.grid is not None and first.row is not None:
            expected_pixels = job.grid.chunk_rect(first.row, 0, job.grid.cols - 1).pixels
            if result["pixels"] != expected_pixels:
                raise ValidationError("row_stats pixel count does not match the row")
        return result

    def _emit_late(self, attempt: Attempt, accepted: bool) -> None:
        self.events.emit(
            "attempt_late",
            attempt_id=attempt.attempt_id,
            worker_id=attempt.worker_id,
            accepted=accepted,
        )
        if self.netlog is not None:
            self.netlog.local(
                self._peer(attempt.worker_id),
                "LATE",
                "accepted" if accepted else "ignored",
                sev=OK if accepted else None,
                attempt=shown_id(attempt.attempt_id),
                was="timeout" if attempt.timed_out else attempt.status,
            )

    def _backoff(self, worker_id: str) -> None:
        """Error backoff (Phase 5): the worker is not scheduled until its cooldown ends."""
        record = self.registry.get(worker_id)
        if record is None:
            return
        delay = record.note_error(monotonic())
        self.events.emit(
            "worker_cooldown",
            worker_id=worker_id,
            cooldown_s=delay,
            error_streak=record.error_streak,
        )

    def _fail(self, attempt: Attempt, status: str, detail: str) -> None:
        if attempt.status != "inflight":
            return  # a late result that turned out bad: the attempt already failed
        record = self._finish(attempt, status)
        if record is not None:
            record.failed += 1
        self._record_failure(attempt, "error")
        self._emit_result(
            attempt, status, (attempt.result_t or 0) - (attempt.sent_t or 0), error=detail
        )
        self._requeue_and_announce(attempt)
        self.on_progress()

    def _emit_result(
        self, attempt: Attempt, status: str, total_s: float, error: str | None = None
    ) -> None:
        self.events.emit(
            "attempt_result",
            attempt_id=attempt.attempt_id,
            worker_id=attempt.worker_id,
            status=status,
            compute_ms=attempt.compute_ms,
            queue_ms=attempt.queue_ms,
            total_s=round(total_s, 4),
            bytes_out=attempt.bytes_out,
            error=error,
        )
        if self.netlog is not None:
            self.netlog.received(
                self._peer(attempt.worker_id),
                "TASK_RESULT",
                sev=OK if status == "ok" else WARN,
                attempt=shown_id(attempt.attempt_id),
                status=status,
                **({"error": error} if error else {}),
                bytes=format_bytes(attempt.bytes_out),
                total=format_ms(total_s),
                # Worker compute time only means something for a result that was used.
                **(
                    {"compute": format_ms((attempt.compute_ms or 0.0) / 1000.0)}
                    if status == "ok"
                    else {}
                ),
            )

    def _unsolicited(self, channel: Channel, attempt_id: str) -> None:
        count = channel.unsolicited.add()
        self.security_log.emit(
            "unsolicited_result",
            worker_id=channel.worker_id,
            attempt_id=attempt_id,
            count_last_minute=count,
        )
        if self.netlog is not None:
            self.netlog.received(
                channel.peer,
                "INVALID",
                "unsolicited result",
                attempt=shown_id(attempt_id),
                count=count,
            )
        if count > UNSOLICITED_PER_MINUTE:
            record = self.registry.get(channel.worker_id)
            if record is not None and self.verifier is not None:
                # One strike rule for every cause (quarantine at the threshold).
                self.verifier.strike(record, "too many unsolicited results; disconnecting")
            elif record is not None:
                record.strikes += 1
                self.events.emit(
                    "worker_strike", worker_id=record.worker_id, strikes=record.strikes
                )
                if self.netlog is not None:
                    self.netlog.local(
                        channel.peer,
                        "STRIKE",
                        "too many unsolicited results; disconnecting",
                        sev=FAIL,
                        strikes=record.strikes,
                    )
            channel.close()

    async def drain(self) -> None:
        """Wait for background sends to finish (shutdown)."""
        if self._send_tasks:
            await asyncio.gather(*list(self._send_tasks), return_exceptions=True)
