"""Result verification and malicious-worker detection (spec Phase 10, new feature B).

**Two different checks, kept apart on purpose:**

* *Transport integrity* (Phase 1, ``protocol.unpack_array``): the payload's
  SHA-256 matches the header. A failure is a transmission error (the attempt
  is an ``error`` and the tasks are rescheduled), never evidence of dishonesty.
* *Computational correctness* (this module): does a well-formed result equal
  what an honest device computes? A worker can return a perfectly framed,
  correctly hashed but wrong image; only **re-execution** finds that.

**What is checked.** Every accepted result of an untrusted worker: its first
``probation_tasks`` accepted results always (probation), every result of a
worker with a strike, and with ``check_all`` simply every result; otherwise with
probability ``p = min(1, base_prob + (1 - rep) * low_rep_boost)`` from a
seeded RNG (reproducible experiments). The trusted local worker's results are
never checked (they are the ground truth). A check re-executes the producing
attempt's whole chunk, but only the tiles that attempt actually stored (its
*claims*) are judged, and a caught check is one strike, not one per tile.

**Optimistic execution, verified completion.** While a check is pending its
tiles are VERIFYING, which already satisfies their dependents, so row tasks
proceed on unverified tiles and speed is not lost waiting for checks. If a
check proves a tile wrong, the trusted result replaces it and every dependent
is invalidated and recomputed (taint propagation, ``Job.replace_result``).
The job only finishes when ``final`` can run **and** no check is outstanding
(:meth:`Verifier.outstanding`).

**Who checks.** With ``prefer_local_verifier`` and a local worker, checks wait
for the trusted local worker even when it is busy; the scheduler dispatches
checks before policy work every round. Otherwise the highest-reputation live
worker that has not returned a result for these tiles checks. An untrusted
verifier's disagreement goes to a trusted ``tiebreak``; every worker whose
result differs from the trusted one gets the strike, so colluders who agree
on the same wrong result are all caught. If no worker can ever run a check,
``verification_skipped`` is emitted instead of hanging (a residual risk).

**Collusion rule (spec S.8 item 5).** Two matching results from untrusted
workers (a replica, a late copy, an untrusted verifier) count as verification
only if one of the two is trusted, or has ``rep >= 0.9`` and at least 10
trusted-verified results, and no strike; otherwise a trusted check is still forced.
With ``check_all`` only the trusted local worker counts, and a check that nobody can
run yet waits for it instead of being skipped.

**One lie, everything is checked.** At the first strike all results of that worker
in this job that nobody checked yet get a check as well, and so does everything it
sends from then on (strikes are kept over restarts, see ``trust.py``).

**Quarantine.** At ``strikes >= strikes_to_quarantine`` a worker becomes
QUARANTINED (sticky, also across reconnects and restarts, see ``trust.py``),
its in-flight attempts are cancelled and requeued, and every result it
produced that is not yet verified is thrown away and recomputed by others
(retroactive repair, cascading to dependents).
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np

from mdc.common.config import Config
from mdc.common.events import EventLogger
from mdc.common.ids import new_id
from mdc.common.netlog import WARN, NetLog
from mdc.common.timeutil import monotonic
from mdc.coordinator.job import SATISFIED, Attempt, Job, TaskStatus, result_hash
from mdc.coordinator.policies.base import Assignment
from mdc.coordinator.registry import Registry, WorkerRecord, WorkerState
from mdc.coordinator.reputation import Reputation
from mdc.coordinator.security_log import SecurityLog

CHECK_PURPOSES = frozenset({"verify", "tiebreak"})
# Collusion rule thresholds (spec S.8 item 5).
COLLUSION_MIN_REP = 0.9
COLLUSION_MIN_TRUSTED_VERIFIED = 10
# Workers that may still come back (a check waits for them instead of being skipped).
LIVE_STATES = frozenset(
    {WorkerState.CONNECTING, WorkerState.PROBING, WorkerState.ACTIVE, WorkerState.SUSPECT}
)


class CheckSender(Protocol):
    """What the verifier needs from the dispatcher."""

    def send(self, assignment: Assignment) -> Attempt | None:
        """Create and send one attempt."""

    def cancel_and_requeue(self, attempt: Attempt, reason: str) -> None:
        """Cancel an in-flight attempt and make its tasks runnable again."""

    def on_progress(self) -> None:
        """Something changed: schedule again / re-check job completion."""


@dataclass
class Check:
    """One outstanding verification of a producer's claimed tiles."""

    check_id: str
    task_ids: tuple[str, ...]  # the chunk re-executed
    claims: tuple[str, ...]  # the tiles judged (stored by the producer)
    producer: str
    reason: str  # probation | strike | all | random | replica | tiebreak
    epochs: dict[str, int]
    produced_t: float  # when the producer's result arrived (detection latency)
    hashes: dict[str, dict[str, str]] = field(default_factory=dict)  # worker -> claim -> sha
    purpose: str = "verify"  # the next attempt's purpose (verify | tiebreak)
    need_trusted: bool = False  # only the trusted local worker may run it
    attempt_id: str | None = None  # the check attempt in flight
    excluded: set[str] = field(default_factory=set)  # never verifier: claimants, failures


def _claim_hashes(job: Job, task_ids: list[str] | tuple[str, ...], output: Any) -> dict[str, Any]:
    """Per task: the value a result assigns to it (tiles split from a chunk)."""
    if isinstance(output, np.ndarray):
        if job.grid is None:
            return {}
        return dict(job.split_output(list(task_ids), output))
    return {task_ids[0]: output}


class Verifier:
    """Decides what to check, dispatches checks, judges results, strikes and repairs."""

    def __init__(
        self,
        config: Config,
        registry: Registry,
        events: EventLogger,
        security_log: SecurityLog,
        reputation: Reputation,
        netlog: NetLog | None = None,
    ) -> None:
        self.cfg = config
        self.vcfg = config.verification
        self.registry = registry
        self.events = events
        self.security_log = security_log
        self.reputation = reputation
        self.netlog = netlog
        # Experiment randomness (reproducible with the seed), not a security decision:
        # the probation rule and the boost for low reputation do the protecting.
        self.rng = random.Random(config.experiment.seed)  # noqa: S311
        self.sender: CheckSender | None = None
        self.job: Job | None = None
        self.checks: dict[str, Check] = {}
        self._by_attempt: dict[str, str] = {}
        # Lifetime (not per job): probation is for *new* workers.
        self.accepted_seen: dict[str, int] = {}
        self.trusted_verified: dict[str, int] = {}
        # This job's results that no check was created for, by worker (see _recheck).
        self.unchecked: dict[str, list[tuple[Attempt, tuple[str, ...]]]] = {}
        self._reset_counters()

    def _reset_counters(self) -> None:
        self.verifications = 0
        self.mismatches = 0
        self.tiebreaks = 0
        self.free_replica_matches = 0
        self.repaired_tasks = 0
        self.skipped = 0
        self.quarantined: list[str] = []
        self.first_wrong_t: dict[str, float] = {}
        self.detection_latency_s: dict[str, float] = {}

    @property
    def enabled(self) -> bool:
        """``verification.enabled`` (strikes and quarantine work either way)."""
        return self.vcfg.enabled

    def attach(self, sender: CheckSender) -> None:
        """Connect the dispatcher (sends and cancels check attempts)."""
        self.sender = sender

    def start_job(self, job: Job) -> None:
        """Forget the previous job's checks and per-run counters."""
        self.job = job
        self.checks = {}
        self._by_attempt = {}
        self.unchecked = {}
        self._reset_counters()

    def outstanding(self) -> int:
        """Checks not yet decided (pending or running): the job waits for them."""
        return len(self.checks)

    # ------------------------------------------------------------ helpers

    def _peer(self, worker_id: str) -> str:
        record = self.registry.get(worker_id)
        return record.peer() if record is not None else worker_id

    def _name(self, worker_id: str) -> str:
        record = self.registry.get(worker_id)
        return record.name if record is not None else worker_id

    def _local(self) -> WorkerRecord | None:
        return next((r for r in self.registry if r.trusted), None)

    def _is_trusted(self, worker_id: str) -> bool:
        record = self.registry.get(worker_id)
        return record is not None and record.trusted

    def _strikes(self, worker_id: str) -> int:
        record = self.registry.get(worker_id)
        return record.strikes if record is not None else 0

    def probability(self, worker_id: str) -> float:
        """``min(1, base_prob + (1 - rep) * low_rep_boost)``."""
        rep = self.reputation.rep(worker_id)
        return min(1.0, max(0.0, self.vcfg.base_prob + (1.0 - rep) * self.vcfg.low_rep_boost))

    def vouches(self, worker_id: str) -> bool:
        """May this worker's agreement count as verification (collusion rule)?"""
        record = self.registry.get(worker_id)
        if record is None:
            return False
        if record.trusted:
            return True
        if record.strikes or self.vcfg.check_all:
            return False
        return (
            self.reputation.rep(worker_id) >= COLLUSION_MIN_REP
            and self.trusted_verified.get(worker_id, 0) >= COLLUSION_MIN_TRUSTED_VERIFIED
        )

    def _changed(self) -> None:
        if self.sender is not None:
            self.sender.on_progress()

    def _new_check(
        self,
        job: Job,
        task_ids: tuple[str, ...],
        claims: tuple[str, ...],
        producer: str,
        reason: str,
        produced_t: float,
    ) -> Check:
        check = Check(
            check_id=new_id("chk"),
            task_ids=task_ids,
            claims=claims,
            producer=producer,
            reason=reason,
            epochs={t: job.tasks[t].epoch for t in claims},
            produced_t=produced_t,
            hashes={producer: {t: str(job.tasks[t].result_sha256) for t in claims}},
            excluded={producer},
        )
        for tid in claims:
            if job.tasks[tid].status is TaskStatus.DONE:
                job.tasks[tid].status = TaskStatus.VERIFYING
        self.checks[check.check_id] = check
        return check

    def _current(self, job: Job, check: Check, task_id: str) -> bool:
        """The producer's claim is still the stored result (not invalidated or replaced)."""
        task = job.tasks[task_id]
        return (
            task.epoch == check.epochs[task_id]
            and task.produced_by == check.producer
            and task.status in SATISFIED
        )

    def _stale(self, job: Job, check: Check) -> bool:
        """Drop outdated claims from the check; forget it (True) if none is left."""
        left = tuple(t for t in check.claims if self._current(job, check, t))
        if not left:
            self._close(job, check, verified=False)
            return True
        check.claims = left
        kept = {w: {t: h[t] for t in left if t in h} for w, h in check.hashes.items()}
        check.hashes = {w: h for w, h in kept.items() if h}
        return False

    def _close(self, job: Job, check: Check, verified: bool) -> None:
        """Forget a check; its claims stop being VERIFYING (verified or not)."""
        self.checks.pop(check.check_id, None)
        if check.attempt_id is not None:
            self._by_attempt.pop(check.attempt_id, None)
        for tid in check.claims:
            if self._current(job, check, tid):
                job.tasks[tid].status = TaskStatus.DONE
                job.tasks[tid].verified |= verified

    # ------------------------------------------------------ deciding checks

    def on_accepted(self, attempt: Attempt, claims: list[str]) -> None:
        """A work result was stored for ``claims``: decide whether to check it."""
        job = self.job
        if not self.enabled or job is None or not claims or self._is_trusted(attempt.worker_id):
            return
        wid = attempt.worker_id
        seen = self.accepted_seen.get(wid, 0) + 1
        self.accepted_seen[wid] = seen
        if seen <= self.vcfg.probation_tasks:
            reason = "probation"
        elif self._strikes(wid):
            reason = "strike"
        elif self.vcfg.check_all:
            reason = "all"
        elif self.rng.random() < self.probability(wid):
            reason = "random"
        else:
            self.unchecked.setdefault(wid, []).append((attempt, tuple(claims)))
            return
        self._new_check(
            job,
            tuple(attempt.task_ids),
            tuple(claims),
            wid,
            reason,
            attempt.result_t or monotonic(),
        )

    def free_compare(self, attempt: Attempt, output: Any) -> None:
        """Compare a work result that was not used with the stored one (no extra work).

        A late or cancelled copy that finished anyway, or the part of a chunk
        another worker had already delivered. Agreement counts as verification
        only under the collusion rule; disagreement forces a trusted check.
        """
        job = self.job
        if not self.enabled or job is None:
            return
        mine = _claim_hashes(job, attempt.task_ids, output)
        theirs = [
            tid
            for tid in mine
            if job.tasks[tid].status in SATISFIED
            and job.tasks[tid].produced_by not in {None, attempt.worker_id}
        ]
        if not theirs:
            return
        producer = str(job.tasks[theirs[0]].produced_by)
        claims = tuple(t for t in theirs if job.tasks[t].produced_by == producer)
        my_hashes = {t: result_hash(mine[t]) for t in claims}
        agree = all(my_hashes[t] == job.tasks[t].result_sha256 for t in claims)
        if all(job.tasks[t].verified for t in claims):
            # The stored result is already confirmed: a differing copy is simply wrong.
            if not agree:
                self._strike_wrong([attempt.worker_id], claims, "late copy differs", job)
            elif not self._is_trusted(attempt.worker_id):
                self._count_trusted_verified(attempt.worker_id)
            return
        check = next(
            (
                c
                for c in self.checks.values()
                if c.producer == producer
                and set(claims) <= set(c.claims)
                and all(self._current(job, c, t) for t in claims)
            ),
            None,
        )
        if agree and (self.vouches(attempt.worker_id) or self.vouches(producer)):
            self.free_replica_matches += 1
            self._emit_result(claims, producer, attempt.worker_id, True, "replica")
            if check is not None:
                # A copy of only some of its tiles does not settle the others.
                if check.attempt_id is None and set(claims) == set(check.claims):
                    self._close(job, check, verified=True)
            else:
                for tid in claims:
                    job.tasks[tid].verified = True
            self._changed()
            return
        if check is None:
            check = self._new_check(
                job, tuple(attempt.task_ids), claims, producer, "replica", attempt.result_t or 0.0
            )
        check.hashes[attempt.worker_id] = my_hashes
        check.excluded.add(attempt.worker_id)
        check.need_trusted = True
        if not agree:
            check.purpose, check.reason = "tiebreak", "tiebreak"
        self._changed()

    # -------------------------------------------------------- dispatching

    def dispatch(
        self,
        capacity: Callable[[WorkerRecord], int],
        usable: Callable[[WorkerRecord, tuple[str, ...]], bool],
    ) -> int:
        """Send pending checks (before policy work). Returns how many were sent."""
        job, sender = self.job, self.sender
        if job is None or sender is None or not self.checks:
            return 0
        sent = 0
        for check in list(self.checks.values()):
            if check.attempt_id is not None:
                continue
            if self._stale(job, check):
                continue
            target = self._choose(check, capacity, usable)
            if target is None:
                continue
            if target == "":
                self._skip(job, check)
                continue
            attempt = sender.send(Assignment(check.task_ids, target, check.purpose))
            if attempt is None:
                continue
            check.attempt_id = attempt.attempt_id
            self._by_attempt[attempt.attempt_id] = check.check_id
            self.verifications += 1
            if check.purpose == "tiebreak":
                self.tiebreaks += 1
            self.events.emit(
                "verify_started",
                task_ids=list(check.task_ids),
                producer=check.producer,
                verifier=target,
                reason=check.reason,
                attempt_id=attempt.attempt_id,
            )
            if self.netlog is not None:
                self.netlog.local(
                    self._peer(target),
                    "VERIFY",
                    "started",
                    reason=check.reason,
                    producer=self._name(check.producer),
                    tasks=len(check.claims),
                )
            sent += 1
        return sent

    def _choose(
        self,
        check: Check,
        capacity: Callable[[WorkerRecord], int],
        usable: Callable[[WorkerRecord, tuple[str, ...]], bool],
    ) -> str | None:
        """Verifier id, ``None`` to wait, ``""`` when nobody can ever run it."""
        local = self._local()
        if local is not None and (check.need_trusted or self.vcfg.prefer_local_verifier):
            # Wait for the trusted worker even when it is busy or restarting.
            if local.state is WorkerState.ACTIVE and capacity(local) > 0:
                return local.worker_id
            return None
        if check.need_trusted:
            # no trusted worker exists to settle it
            return None if self.vcfg.check_all else ""
        candidates = [
            r
            for r in self.registry.active()
            if r.worker_id not in check.excluded
            and capacity(r) > 0
            and (r.trusted or usable(r, check.task_ids))
        ]
        if candidates:
            best = max(
                candidates,
                key=lambda r: (r.trusted, self.reputation.rep(r.worker_id), r.worker_id),
            )
            return best.worker_id
        could_later = any(
            r.state in LIVE_STATES and r.worker_id not in check.excluded for r in self.registry
        )
        return None if could_later or self.vcfg.check_all else ""

    def _skip(self, job: Job, check: Check) -> None:
        reason = "no_trusted_tiebreak" if check.need_trusted else "no_verifier"
        self.skipped += 1
        self.events.emit("verification_skipped", task_ids=list(check.claims), reason=reason)
        if self.netlog is not None:
            self.netlog.local(
                self._peer(check.producer),
                "VERIFY",
                "skipped: nobody can check",
                sev=WARN,
                reason=reason,
                tasks=len(check.claims),
            )
        self._close(job, check, verified=False)
        self._changed()

    # ------------------------------------------------------------ results

    def on_check_failed(self, attempt: Attempt) -> None:
        """A check attempt timed out, was lost, errored, went stale or was cancelled."""
        check_id = self._by_attempt.pop(attempt.attempt_id, None)
        check = self.checks.get(check_id) if check_id is not None else None
        if check is None:
            return
        check.attempt_id = None
        if not self._is_trusted(attempt.worker_id):
            check.excluded.add(attempt.worker_id)  # let someone else try
        self._changed()

    def on_check_result(self, attempt: Attempt, output: Any) -> None:
        """Judge a verify/tiebreak result against the claims."""
        job = self.job
        check_id = self._by_attempt.pop(attempt.attempt_id, None)
        check = self.checks.get(check_id) if check_id is not None else None
        if job is None or check is None:
            return
        check.attempt_id = None
        if self._stale(job, check):
            self._changed()
            return
        values = _claim_hashes(job, attempt.task_ids, output)
        hashes = {t: result_hash(values[t]) for t in check.claims}
        verifier = attempt.worker_id
        if self._is_trusted(verifier):
            self._judge(job, check, verifier, hashes, values)
        else:
            self._untrusted(job, check, verifier, hashes)
        self._changed()

    def _untrusted(self, job: Job, check: Check, verifier: str, hashes: dict[str, str]) -> None:
        agree = hashes == check.hashes[check.producer]
        check.hashes[verifier] = hashes
        check.excluded.add(verifier)
        if agree and (self.vouches(verifier) or self.vouches(check.producer)):
            self._emit_result(check.claims, check.producer, verifier, True, check.reason)
            if self.vouches(verifier):
                self._count_trusted_verified(check.producer)
            self._close(job, check, verified=True)
            return
        # Two untrusted workers that agree may be colluding; a disagreement needs a
        # trusted tiebreak. Either way the trusted local worker settles it.
        self._emit_result(check.claims, check.producer, verifier, agree, check.reason)
        check.need_trusted = True
        if not agree:
            check.purpose, check.reason = "tiebreak", "tiebreak"

    def _judge(
        self,
        job: Job,
        check: Check,
        verifier: str,
        hashes: dict[str, str],
        values: dict[str, Any],
    ) -> None:
        """A trusted result decides: who agreed is right, who differed gets a strike."""
        producer_ok = check.hashes[check.producer] == hashes
        self._emit_result(check.claims, check.producer, verifier, producer_ok, check.reason)
        # A copy may cover only some of the tiles: it is judged on those.
        wrong = [w for w, h in check.hashes.items() if any(hashes[t] != h[t] for t in h)]
        right = [w for w in check.hashes if w not in wrong]
        if wrong:
            self.mismatches += 1  # once per decided check in which someone was wrong
        for wid in right:
            self._count_trusted_verified(wid)
        if producer_ok:
            record = self.registry.get(check.producer)
            if record is not None:
                record.verified_ok += 1
            self._close(job, check, verified=True)
            # A copy (replica, untrusted verifier) that differed is wrong all the same.
            self._strike_wrong(wrong, check.claims, "wrong result", job)
            return
        self.checks.pop(check.check_id, None)
        bad = [t for t in check.claims if check.hashes[check.producer][t] != hashes[t]]
        repaired: list[str] = []
        for tid in check.claims:
            if tid in bad:
                repaired.append(tid)
                repaired.extend(job.replace_result(tid, values[tid], verifier))
            else:
                job.tasks[tid].status = TaskStatus.DONE
                job.tasks[tid].verified = True
        self._announce_repair(job, repaired, "repaired", check.producer)
        self.first_wrong_t.setdefault(check.producer, check.produced_t)
        self._strike_wrong(wrong, check.claims, "wrong result", job)

    def _count_trusted_verified(self, worker_id: str) -> None:
        if self._is_trusted(worker_id):
            return
        self.trusted_verified[worker_id] = self.trusted_verified.get(worker_id, 0) + 1
        record = self.registry.get(worker_id)
        if record is not None:
            record.trusted_verified = self.trusted_verified[worker_id]

    def _emit_result(
        self, claims: tuple[str, ...], producer: str, verifier: str, match: bool, reason: str
    ) -> None:
        self.events.emit(
            "verify_result",
            task_ids=list(claims),
            producer=producer,
            verifier=verifier,
            match=match,
            reason=reason,
        )
        if self.netlog is not None:
            self.netlog.local(
                self._peer(verifier),
                "VERIFY",
                "match" if match else "mismatch",
                sev=None if match else WARN,
                producer=self._name(producer),
                tasks=len(claims),
            )

    def _announce_repair(self, job: Job, task_ids: list[str], cause: str, worker: str) -> None:
        """Count, log and announce tasks whose results were replaced or thrown away."""
        del job
        if not task_ids:
            return
        self.repaired_tasks += len(task_ids)
        for tid in task_ids:
            self.events.emit("task_invalidated", task_id=tid, cause=cause)
        if self.netlog is not None:
            self.netlog.local(self._peer(worker), "REPAIR", cause, tasks=len(task_ids))

    # ------------------------------------------------------ strikes, quarantine

    def _strike_wrong(
        self, worker_ids: list[str], claims: tuple[str, ...], cause: str, job: Job
    ) -> None:
        """Every worker that returned the judged wrong result: one strike each."""
        del job
        now = monotonic()
        for wid in worker_ids:
            record = self.registry.get(wid)
            if record is None or record.trusted:
                continue
            record.wrong += 1
            self.first_wrong_t.setdefault(wid, now)
            self.reputation.record_failure(wid, "wrong_result")
            self.security_log.emit(
                "wrong_result", worker_id=wid, task_ids=list(claims), detail=cause
            )
            self.strike(record, cause)

    def strike(self, record: WorkerRecord, cause: str) -> None:
        """One strike: recheck its results; quarantine at ``strikes_to_quarantine`` (any cause)."""
        record.strikes += 1
        self.events.emit(
            "worker_strike", worker_id=record.worker_id, strikes=record.strikes, cause=cause
        )
        if self.netlog is not None:
            self.netlog.local(record.peer(), "STRIKE", cause, strikes=record.strikes)
        if (
            record.strikes >= self.vcfg.strikes_to_quarantine
            and record.state is not WorkerState.QUARANTINED
            and not record.trusted
        ):
            self.quarantine(record)
        else:
            self._recheck(record.worker_id)

    def _recheck(self, worker_id: str) -> None:
        """Check everything of this worker that the job uses and nobody has checked."""
        job = self.job
        if job is None or job.end_t is not None:
            return
        for attempt, claims in self.unchecked.pop(worker_id, []):
            left = tuple(
                t
                for t in claims
                if job.tasks[t].produced_by == worker_id
                and job.tasks[t].status is TaskStatus.DONE
                and not job.tasks[t].verified
            )
            if left:
                produced_t = attempt.result_t or monotonic()
                self._new_check(job, tuple(attempt.task_ids), left, worker_id, "strike", produced_t)
        self._changed()

    def quarantine(self, record: WorkerRecord) -> None:
        """QUARANTINED for good, in-flight work back to the queue, retroactive repair."""
        wid = record.worker_id
        self.registry.set_state(record, WorkerState.QUARANTINED, "strikes")
        self.quarantined.append(wid)
        if self.sender is not None:
            for attempt in list(record.inflight.values()):
                self.sender.cancel_and_requeue(attempt, "quarantined")
        retro: list[str] = []
        affected: list[str] = []
        job = self.job
        if job is not None and job.end_t is None:  # not while the final result is put together
            for check in [c for c in self.checks.values() if c.producer == wid]:
                self._close(job, check, verified=False)
            for task in list(job.tasks.values()):
                if task.produced_by == wid and not task.verified and task.status in SATISFIED:
                    retro.append(task.task_id)
                    affected.extend(job.invalidate(task.task_id))
            self._announce_repair(job, affected, "quarantine", wid)
        first = self.first_wrong_t.get(wid)
        if first is not None:
            self.detection_latency_s[wid] = max(0.0, monotonic() - first)
        self.events.emit(
            "worker_quarantined",
            worker_id=wid,
            strikes=record.strikes,
            retro_invalidated=len(retro),
        )
        self.security_log.emit(
            "worker_quarantined", worker_id=wid, strikes=record.strikes, retro=len(retro)
        )
        self._changed()

    # ------------------------------------------------------------- report

    def report_fields(self) -> dict[str, Any]:
        """Per-run verification metrics for ``report.json`` (spec 11.3)."""
        return {
            "verifications": self.verifications,
            "verification_mismatches": self.mismatches,
            "tiebreaks": self.tiebreaks,
            "free_replica_matches": self.free_replica_matches,
            "repaired_tasks": self.repaired_tasks,
            "verifications_skipped": self.skipped,
            "unverified_results": sum(
                not t.verified for t in self.job.tasks.values() if t.kind != "final"
            )
            if self.job is not None
            else 0,
            "quarantined": len(self.quarantined),
            "detection_latency_s": [
                round(v, 4) for v in self.detection_latency_s.values() if math.isfinite(v)
            ],
        }
