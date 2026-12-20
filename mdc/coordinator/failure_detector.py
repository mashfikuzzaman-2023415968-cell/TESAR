"""Liveness: PING keepalive, the SUSPECT/DEAD state machine and attempt
timeouts (spec Phase 5 items 1-2; the keepalive part arrived in Phase 4).

Every ``liveness.ping_interval_s`` a ``PING{seq, t_c}`` goes to every
connected worker. Without it an idle worker's connection would hit the
coordinator's ``idle_read_timeout_s`` (and the worker's own read timeout) and
drop. Each ``PONG`` updates the worker's ``last_pong_t`` and battery reading,
and feeds the battery sample to the energy model (measured energy, Phase 8).

RTT samples are timed on the coordinator's own clock: the send time of each
``seq`` is remembered and compared with the PONG's arrival. The echoed ``t_c``
must match what we sent; it is a consistency check only, never trusted for
timing (a worker could otherwise fake a low RTT to attract work).

Sends run concurrently, each bounded by one ping interval, so one worker that
stops reading cannot delay the pings of every other worker (lab requirement
R3).

Console (R6): each PING and PONG is a verbose NET line; once per
``logging.heartbeat_summary_s`` every connected worker gets one ``HEARTBEAT``
line with ping/pong counts, RTT min/avg/max and its state.

State machine (spec 7.1), applied by :meth:`FailureDetector.check` every
``CHECK_INTERVAL_S``:

* ACTIVE silent for more than ``suspect_after_s`` → SUSPECT (warn). Only
  a warning: its work is not reassigned yet;
* SUSPECT answering a PING again → ACTIVE (in :meth:`on_pong`);
* silent for more than ``dead_after_s`` → DEAD (:meth:`declare_dead`): its TCP
  connection is closed (a frozen-then-resumed worker must reconnect with a
  fresh session instead of delivering stale state on the old one), every
  in-flight attempt is marked ``lost`` (a ``disconnect`` failure for
  reputation), the tasks go back to READY and the scheduler is woken.

The same check loop calls :meth:`Dispatcher.sweep_timeouts` (one periodic
sweep instead of a timer per attempt, spec Phase 5 item 2) and ends the
PROBING phase of a worker whose bandwidth probe got no answer within
``PROBE_TIMEOUT_S`` (it becomes ACTIVE with the default bandwidth, spec 6.4
step 6).

Since Phase 6 the HEARTBEAT line also shows the network estimator's smoothed
RTT (``est``) and bandwidth (``bw``).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from mdc.common import protocol as P
from mdc.common.config import Config
from mdc.common.netlog import NetLog, format_bytes
from mdc.common.timeutil import monotonic
from mdc.common.validation import clamp_battery
from mdc.coordinator.estimators import Estimators
from mdc.coordinator.registry import Registry, WorkerRecord, WorkerState

log = logging.getLogger(__name__)

MAX_SANE_RTT_S = 600.0
MAX_PINGS_REMEMBERED = 64  # bounded memory for seq -> send time
ECHO_TOLERANCE_S = 1e-6  # echoed t_c must equal what we sent (JSON float round trip)
CHECK_INTERVAL_S = 0.25  # state machine + timeout sweep period (spec Phase 5 item 2)
PROBE_TIMEOUT_S = 3.0  # spec 6.4 step 6
WATCHED = frozenset({WorkerState.ACTIVE, WorkerState.SUSPECT})


class PingTarget(Protocol):
    """The part of a server connection the keepalive uses."""

    worker_id: str

    @property
    def peer(self) -> str:
        """Console label of the peer."""
        ...

    async def send(self, msg: P.Message) -> int:
        """Write one frame; return bytes written."""
        ...


@dataclass
class _Window:
    """Ping/pong counts and RTT samples since the last HEARTBEAT line."""

    pings: int = 0
    pongs: int = 0
    rtts: list[float] = field(default_factory=list)


class FailureDetector:
    """Sends PINGs, records PONGs, detects silent workers, sweeps attempt timeouts."""

    def __init__(  # noqa: PLR0913 - collaborators are injected so tests can fake them
        self,
        config: Config,
        registry: Registry,
        connections: Callable[[], list[Any]],
        *,
        netlog: NetLog | None = None,
        clock: Callable[[], float] = monotonic,
        dispatcher: Any = None,
        close_connection: Callable[[str], None] | None = None,
        on_change: Callable[[], None] | None = None,
        finish_probe: Callable[[WorkerRecord, float | None, bool], None] | None = None,
        estimators: Estimators | None = None,
    ) -> None:
        self.cfg = config
        self.registry = registry
        self.connections = connections  # -> PingTarget objects
        self.netlog = netlog
        self.clock = clock
        self.dispatcher = dispatcher  # sweep_timeouts / on_disconnect
        self.close_connection = close_connection
        self.on_change = on_change
        self.finish_probe = finish_probe
        self.estimators = estimators
        self._seq = 0
        self._ping_sent: dict[int, float] = {}
        self._windows: dict[str, _Window] = {}
        self._tasks: list[asyncio.Task[None]] = []

    # ---------------------------------------------------------------- pongs

    def on_pong(self, worker_id: str, header: dict[str, Any]) -> float | None:
        """Record a PONG; return the RTT sample in seconds (``None`` if implausible)."""
        now = self.clock()
        record = self.registry.get(worker_id)
        if record is None:
            return None
        record.last_pong_t = now
        record.battery = clamp_battery(header["battery"])
        if self.estimators is not None:
            # Measured energy (Phase 8): integrate battery current between PONGs on our clock.
            self.estimators.energy.on_battery(record, record.battery, now)
        record.reported_active = int(header.get("active_tasks", 0))
        record.reported_queued = int(header.get("queued_tasks", 0))
        if record.state is WorkerState.SUSPECT:
            self.registry.set_state(record, WorkerState.ACTIVE, "pong")
            if self.on_change is not None:
                self.on_change()
        window = self._windows.setdefault(worker_id, _Window())
        window.pongs += 1
        sent = self._ping_sent.get(int(header["seq"]))
        if sent is None or abs(float(header["t_c"]) - sent) > ECHO_TOLERANCE_S:
            return None  # unknown seq or a falsified echo: no RTT sample
        rtt = now - sent
        if not 0.0 <= rtt <= MAX_SANE_RTT_S:
            return None
        window.rtts.append(rtt)
        return rtt

    # ------------------------------------------------------------- liveness

    def check(self, now: float | None = None) -> list[str]:
        """Apply the state machine once; return the ids of workers declared DEAD."""
        now = self.clock() if now is None else now
        lv = self.cfg.liveness
        dead: list[str] = []
        for record in list(self.registry):
            if (
                record.state is WorkerState.PROBING
                and record.probe_sent_t is not None
                and now - record.probe_sent_t > PROBE_TIMEOUT_S
                and self.finish_probe is not None
            ):
                self.finish_probe(record, None, True)
                continue
            if record.state not in WATCHED:
                continue
            silent = now - record.last_pong_t
            if silent > lv.dead_after_s:
                self.declare_dead(record, silent)
                dead.append(record.worker_id)
            elif silent > lv.suspect_after_s and record.state is not WorkerState.SUSPECT:
                self.registry.set_state(record, WorkerState.SUSPECT, f"silent_{silent:.1f}s")
        if self.dispatcher is not None:
            self.dispatcher.sweep_timeouts()
        return dead

    def declare_dead(self, record: WorkerRecord, silent_s: float) -> None:
        """No PONG for ``dead_after_s``: close it, reassign its work, wake the scheduler."""
        self.registry.set_state(record, WorkerState.DEAD, f"silent_{silent_s:.1f}s")
        if self.close_connection is not None:
            self.close_connection(record.worker_id)
        if self.dispatcher is not None:
            self.dispatcher.on_disconnect(record, "dead")
        if self.on_change is not None:
            self.on_change()

    # ---------------------------------------------------------------- pings

    def next_ping(self) -> P.Message:
        """A new PING; its send time is remembered for RTT (bounded history)."""
        self._seq += 1
        sent = self.clock()
        self._ping_sent[self._seq] = sent
        while len(self._ping_sent) > MAX_PINGS_REMEMBERED:
            self._ping_sent.pop(next(iter(self._ping_sent)))
        return P.make_message(P.PING, seq=self._seq, t_c=sent)

    async def _ping_one(self, conn: PingTarget, msg: P.Message) -> None:
        with contextlib.suppress(OSError, P.WireError, ConnectionError, TimeoutError):
            async with asyncio.timeout(self.cfg.liveness.ping_interval_s):
                await conn.send(msg)
            self._windows.setdefault(conn.worker_id, _Window()).pings += 1
            if self.netlog is not None:
                self.netlog.sent(conn.peer, "PING", seq=msg.header["seq"])

    async def ping_all(self) -> None:
        """One PING to every connected worker, concurrently."""
        conns = list(self.connections())
        if conns:
            msg = self.next_ping()
            await asyncio.gather(*(self._ping_one(c, msg) for c in conns))

    def heartbeat_summary(self) -> int:
        """One HEARTBEAT line per connected worker; returns how many were printed."""
        printed = 0
        for record in self.registry.connected():
            window = self._windows.pop(record.worker_id, _Window())
            if self.netlog is None:
                continue
            rtts = window.rtts
            rtt = (
                f"{min(rtts) * 1000:.0f}/{sum(rtts) / len(rtts) * 1000:.0f}/"
                f"{max(rtts) * 1000:.0f}ms"
                if rtts
                else None
            )
            netest = self.estimators.netest if self.estimators is not None else None
            self.netlog.local(
                record.peer(),
                "HEARTBEAT",
                pings=window.pings,
                pongs=window.pongs,
                rtt=rtt,
                est=f"{netest.rtt(record.worker_id) * 1000:.0f}ms" if netest else None,
                bw=f"{format_bytes(netest.bw(record.worker_id))}/s" if netest else None,
                state=record.state.value,
            )
            printed += 1
        return printed

    # ---------------------------------------------------------------- loops

    async def _ping_loop(self) -> None:
        while True:
            await asyncio.sleep(self.cfg.liveness.ping_interval_s)
            await self.ping_all()

    async def _check_loop(self) -> None:
        while True:
            await asyncio.sleep(CHECK_INTERVAL_S)
            try:
                self.check()
            except Exception:  # one bad pass must not end failure detection for good
                log.exception("failure check failed")

    async def _summary_loop(self) -> None:
        while True:
            await asyncio.sleep(self.cfg.logging.heartbeat_summary_s)
            self.heartbeat_summary()

    def start(self) -> None:
        """Start the loops."""
        if not self._tasks:
            self._tasks = [
                asyncio.create_task(self._ping_loop()),
                asyncio.create_task(self._check_loop()),
                asyncio.create_task(self._summary_loop()),
            ]

    async def stop(self) -> None:
        """Stop the loops."""
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._tasks = []
