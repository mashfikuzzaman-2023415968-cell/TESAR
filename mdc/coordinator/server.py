"""TLS server: accept, limit, authenticate, serve (spec Phase 4 item 2, S.6, S.8).

Per connection::

    accept (TLS handshake, bounded by handshake_timeout_s)
      -> banned IP?            close (connection_limit, reason=banned)
      -> too many connections? close (connection_limit)            [S.6.1]
      -> handshake within the remaining handshake_timeout_s:        [S.6.2]
           CHALLENGE -> HELLO (validated) -> lookup -> verify MAC -> trusted-local
           rules -> WELCOME
         any failure: REJECT{reason}, close, count a failure for the IP
         (limit failures in a window -> temporary ban)               [S.6.3]
      -> PROBING: 256 KiB random PROBE sent in a background task; ACTIVE when
         the matching PROBE_ACK arrives (bandwidth sample) or after
         PROBE_TIMEOUT_S (the failure detector; default bandwidth)  [6.4 step 6]
      -> reader loop: PONG / PROBE_ACK / TASK_RESULT / BYE, with an idle timeout;
         >10 unexpected messages or any invalid frame -> close
      -> on close: worker DEAD (or LEFT after BYE), in-flight attempts lost

Trusted local worker (S.8.4): only a connection that uses the ephemeral
local credential *and* comes from a loopback address may claim
``trusted_local``. Any other combination is rejected and security-logged as
``trusted_local_spoof``.

Live revocation (S.4.5): every 2 s the device registry is re-read if its file
changed; sessions of devices that were revoked (or whose secret was rotated)
are closed immediately (``device_revoked_session_closed``).

Shutdown closes every connection explicitly: before Python 3.12,
``Server.wait_closed()`` does not wait for connection handlers.

Timing (spec 4.1 item 4): the handshake (CHALLENGE sent → HELLO received)
gives the worker's first RTT sample; PONGs give the rest. The probe is timed
from our own record of its send time; the echoed ``t_c`` and ``probe_id`` must
match exactly, otherwise there is no bandwidth sample.

Console (R6): ``LISTEN``/``STOP``, ``ACCEPT``/``REFUSE`` (with connection
counts and the reason), ``HELLO``, ``WELCOME``, ``REJECT``, ``AUTH_FAIL``,
``PROBE``/``PROBE_ACK`` (with the measured bandwidth), ``BYE``,
``DISCONNECT`` (session duration and reason), ``INVALID``, and at verbose
level every frame (``SEND``, ``RECV``) and ``PONG``.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import ipaddress
import logging
import os
import ssl
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from mdc.common import auth as A
from mdc.common import protocol as P
from mdc.common.config import Config
from mdc.common.events import EventLogger
from mdc.common.ids import new_id
from mdc.common.netlog import FAIL, VERBOSE, NetLog, format_bytes, format_ms, format_peer
from mdc.common.ratelimit import FailureTracker, SlidingCounter
from mdc.common.safe_names import sanitize_for_log
from mdc.common.timeutil import monotonic
from mdc.common.validation import (
    UnknownMessageType,
    ValidationError,
    clamp_hello,
    validate_message,
)
from mdc.coordinator.dispatcher import Dispatcher
from mdc.coordinator.enrollment import DeviceRegistry, LookupStatus
from mdc.coordinator.estimators import Estimators
from mdc.coordinator.failure_detector import ECHO_TOLERANCE_S, FailureDetector
from mdc.coordinator.job_builder import task_limits
from mdc.coordinator.local_worker import LOCAL_NAME, LocalCredential
from mdc.coordinator.registry import Registry, WorkerRecord, WorkerState
from mdc.coordinator.security_log import SecurityLog

log = logging.getLogger(__name__)

MAX_UNEXPECTED = 10
SERVER_VERSION = "1.0.0"
REVOCATION_CHECK_S = 2.0


def is_loopback(ip: str) -> bool:
    """True for 127.0.0.0/8 and ::1 (including IPv4-mapped IPv6)."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return addr.is_loopback


def trusted_local_decision(
    uses_local_credential: bool, claims_trusted: bool, peer_ip: str
) -> str | None:
    """Apply the trusted-local rules; return a rejection reason or ``None`` if fine.

    * the local credential is only valid from a loopback peer;
    * only the local credential may claim ``trusted_local``;
    * the local credential must claim it (it is never a normal worker).
    """
    if uses_local_credential and not is_loopback(peer_ip):
        return "local credential from non-loopback address"
    if claims_trusted and not uses_local_credential:
        return "trusted_local claimed with an enrolled credential"
    if uses_local_credential and not claims_trusted:
        return "local credential without trusted_local"
    return None


class HandshakeFailed(Exception):
    """The peer failed authentication; ``reason`` is the REJECT reason."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


@dataclass
class Connection:
    """One authenticated worker connection (implements the dispatcher's Channel)."""

    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    peer_ip: str
    peer_port: int | None = None
    netlog: NetLog | None = None
    name: str = ""
    opened_t: float = field(default_factory=monotonic)
    worker_id: str = ""
    session_id: str = ""
    secret: bytes = b""
    trusted: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    unsolicited: SlidingCounter = field(default_factory=lambda: SlidingCounter(60.0))
    unexpected: int = 0
    left: bool = False
    closed: bool = False

    @property
    def peer(self) -> str:
        """``name@ip`` once authenticated, ``ip:port`` before (console lines)."""
        if self.name:
            return format_peer(self.peer_ip, None, self.name)
        return format_peer(self.peer_ip, self.peer_port)

    async def send(self, msg: P.Message) -> int:
        """Send one frame (a SEND line at verbose level); returns bytes written."""
        written = int(await P.write_frame(self.writer, msg, self.lock))
        if self.netlog is not None and self.netlog.enabled(VERBOSE):
            self.netlog.sent(
                self.peer, "SEND", type=msg.type, payload=format_bytes(len(msg.payload))
            )
        return written

    async def read(self, limits: P.FrameLimits) -> P.Message:
        """Read one frame (a RECV line at verbose level)."""
        msg = await P.read_frame(self.reader, limits)
        if self.netlog is not None and self.netlog.enabled(VERBOSE):
            self.netlog.received(
                self.peer, "RECV", type=msg.type, payload=format_bytes(len(msg.payload))
            )
        return msg

    def close(self) -> None:
        """Drop the connection at once (no TLS close_notify wait)."""
        if not self.closed:
            self.closed = True
            self.writer.transport.abort()


@dataclass
class ServerContext:
    """The coordinator components a :class:`Server` works with."""

    config: Config
    fingerprint: str
    ssl_context: ssl.SSLContext | None
    devices: DeviceRegistry
    registry: Registry
    dispatcher: Dispatcher
    detector: FailureDetector
    events: EventLogger
    security_log: SecurityLog
    on_change: Callable[[], None]
    netlog: NetLog | None = None
    estimators: Estimators | None = None


class Server:
    """Accepts and serves worker connections."""

    def __init__(
        self,
        ctx: ServerContext,
        local_credential: LocalCredential | None = None,
        revocation_check_s: float = REVOCATION_CHECK_S,
    ) -> None:
        self.cfg = config = ctx.config
        self.fp = ctx.fingerprint
        self.ssl_context = ctx.ssl_context
        self.devices = ctx.devices
        self.local_credential = local_credential
        self.registry = ctx.registry
        self.dispatcher = ctx.dispatcher
        self.detector = ctx.detector
        self.events = ctx.events
        self.security_log = ctx.security_log
        self.on_change = ctx.on_change
        self.netlog = ctx.netlog
        self.estimators = (
            ctx.estimators if ctx.estimators is not None else Estimators.from_config(config)
        )
        self.netest = self.estimators.netest
        self.revocation_check_s = revocation_check_s
        sec = config.security
        self.failures = FailureTracker(sec.auth_fail_limit, sec.auth_fail_window_s, sec.auth_ban_s)
        self.connections: dict[str, Connection] = {}  # worker_id -> authenticated connection
        self.port = 0
        self._open_total = 0
        self._open_per_ip: dict[str, int] = {}
        self._server: asyncio.Server | None = None
        self._handlers: set[asyncio.Task[Any]] = set()
        self._writers: set[asyncio.StreamWriter] = set()
        self._watcher: asyncio.Task[None] | None = None
        self._aux_tasks: set[asyncio.Task[None]] = set()  # background probe sends

    # ------------------------------------------------------------ lifecycle

    async def start(self, host: str, port: int) -> int:
        """Listen; return the bound port."""
        self._server = await asyncio.start_server(
            self._handle,
            host,
            port,
            ssl=self.ssl_context,
            ssl_handshake_timeout=(
                self.cfg.network.handshake_timeout_s if self.ssl_context is not None else None
            ),
        )
        self.port = int(self._server.sockets[0].getsockname()[1])
        self._watcher = asyncio.create_task(self._revocation_watcher())
        if self.netlog is not None:
            self.netlog.local(
                format_peer(host, self.port),
                "LISTEN",
                tls="on" if self.ssl_context is not None else "off",
                max_conns=self.cfg.network.max_connections,
                per_ip=self.cfg.network.max_connections_per_ip,
            )
        return self.port

    async def stop(self) -> None:
        """Stop listening and close every connection explicitly."""
        if self._watcher is not None:
            self._watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._watcher
        if self._server is not None:
            self._server.close()
        for conn in list(self.connections.values()):
            conn.close()
        for writer in list(self._writers):
            with contextlib.suppress(Exception):
                writer.transport.abort()
        for task in [*self._handlers, *self._aux_tasks]:
            task.cancel()
        for task in [*self._handlers, *self._aux_tasks]:
            with contextlib.suppress(BaseException):
                await task
        if self._server is not None:
            await self._server.wait_closed()
            self._server = None
            if self.netlog is not None:
                self.netlog.local(format_peer("-", self.port), "STOP", "server closed")

    def channel_for(self, worker_id: str) -> Connection | None:
        """The live connection of ``worker_id`` (dispatcher hook)."""
        conn = self.connections.get(worker_id)
        return conn if conn is not None and not conn.closed else None

    def close_connection(self, worker_id: str) -> None:
        """Drop ``worker_id``'s connection (failure detector: worker declared DEAD)."""
        conn = self.connections.get(worker_id)
        if conn is not None:
            conn.close()

    def live_connections(self) -> list[Connection]:
        """All authenticated, open connections (failure detector hook)."""
        return [c for c in self.connections.values() if not c.closed]

    # ------------------------------------------------------------- accept

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._handlers.add(task)
        self._writers.add(writer)
        peer = writer.get_extra_info("peername")
        ip = str(peer[0]) if peer else "?"
        port = int(peer[1]) if peer else None
        shown = format_peer(ip, port)
        counted = False
        try:
            if self._refused(ip, shown):
                return
            net = self.cfg.network
            self._open_total += 1
            self._open_per_ip[ip] = self._open_per_ip.get(ip, 0) + 1
            counted = True
            conn = Connection(reader, writer, ip, port, self.netlog)
            if self.netlog is not None:
                self.netlog.conn(
                    shown,
                    "ACCEPT",
                    conns=f"{self._open_total}/{net.max_connections}",
                    per_ip=f"{self._open_per_ip[ip]}/{net.max_connections_per_ip}",
                    tls="on" if self.ssl_context is not None else "off",
                )
            try:
                async with asyncio.timeout(net.handshake_timeout_s):
                    await self._handshake(conn)
            except HandshakeFailed as exc:
                self._auth_failure(conn, exc.reason, exc.detail)
                if self.netlog is not None:
                    self.netlog.sent(conn.peer, "REJECT", reason=exc.reason)
                with contextlib.suppress(Exception):
                    async with asyncio.timeout(1.0):
                        await conn.send(P.make_message(P.REJECT, reason=exc.reason))
                return
            except TimeoutError:
                self._auth_failure(conn, None, "handshake timeout")
                return
            except (P.WireError, OSError, ssl.SSLError) as exc:
                self._auth_failure(conn, None, f"handshake {type(exc).__name__}")
                return
            self._start_probe(conn)
            await self._serve(conn)
        except Exception:
            log.exception("connection handler failed (peer %s)", ip)
        finally:
            if counted:
                self._open_total -= 1
                remaining = self._open_per_ip.get(ip, 1) - 1
                if remaining <= 0:
                    self._open_per_ip.pop(ip, None)
                else:
                    self._open_per_ip[ip] = remaining
            writer.transport.abort()
            self._writers.discard(writer)
            if task is not None:
                self._handlers.discard(task)

    def _refused(self, ip: str, shown: str) -> bool:
        """Ban and connection limits (checked right after TLS); True means close now."""
        if self.failures.is_banned(ip):
            remaining = round(self.failures.ban_remaining_s(ip))
            self.security_log.emit(
                "connection_limit", peer=ip, reason="banned", ban_remaining_s=remaining
            )
            if self.netlog is not None:
                self.netlog.conn(shown, "REFUSE", reason="ban", remaining=f"{remaining}s")
            return True
        net = self.cfg.network
        from_ip = self._open_per_ip.get(ip, 0)
        per_ip_full = from_ip >= net.max_connections_per_ip
        if self._open_total < net.max_connections and not per_ip_full:
            return False
        if self.netlog is not None:
            self.netlog.conn(
                shown,
                "REFUSE",
                reason="per_ip_limit" if per_ip_full else "limit",
                conns=f"{self._open_total}/{net.max_connections}",
                per_ip=f"{from_ip}/{net.max_connections_per_ip}",
            )
        record = self.security_log.emit(
            "connection_limit", peer=ip, open_total=self._open_total, open_from_ip=from_ip
        )
        if record is not None:  # same rate limit as the security log
            log.warning(
                "refused a connection from %s: %d open from that address "
                "(network.max_connections_per_ip=%d, max_connections=%d). Local "
                "clusters run every worker on one address: raise the limit.",
                ip,
                from_ip,
                net.max_connections_per_ip,
                net.max_connections,
            )
        return True

    def _auth_failure(self, conn: Connection, reason: str | None, detail: str) -> None:
        """Count a failed handshake for the peer IP; ban it if over the limit."""
        self.security_log.emit(
            "auth_failed",
            peer=conn.peer_ip,
            reason=reason or "handshake",
            detail=detail,
            worker_id=conn.worker_id or None,
        )
        self.events.emit(
            "worker_auth_failed", peer=conn.peer_ip, reason=sanitize_for_log(detail, 128)
        )
        banned = self.failures.record_failure(conn.peer_ip)
        if self.netlog is not None:
            self.netlog.local(
                conn.peer,
                "AUTH_FAIL",
                detail,
                reason=reason or "handshake",
                **(
                    {"banned": f"{self.cfg.security.auth_ban_s:g}s"}
                    if banned
                    else {"fails": self.failures.failures(conn.peer_ip)}
                ),
            )
        if banned:
            self.security_log.emit(
                "ip_banned", peer=conn.peer_ip, ban_s=self.cfg.security.auth_ban_s
            )

    # ----------------------------------------------------------- handshake

    async def _handshake(self, conn: Connection) -> None:
        """CHALLENGE/HELLO/WELCOME; registers the worker. Raises HandshakeFailed."""
        nonce_c = A.make_nonce()
        await conn.send(
            P.make_message(P.CHALLENGE, nonce=nonce_c.hex(), server_version=SERVER_VERSION)
        )
        challenge_t = monotonic()
        hello = await conn.read(self._limits())
        handshake_rtt = monotonic() - challenge_t  # one round trip (+ an HMAC on the worker)
        if hello.type != P.HELLO:
            raise HandshakeFailed("protocol", f"first message was {hello.type}")
        try:
            validate_message(hello)
        except ValidationError as exc:
            self.security_log.emit(
                "validation_failed", peer=conn.peer_ip, msg_type="HELLO", detail=str(exc)
            )
            raise HandshakeFailed("protocol", "invalid HELLO") from None
        h = hello.header
        worker_id = h["worker_id"]
        conn.worker_id = worker_id
        if self.netlog is not None:
            clamped = clamp_hello(h)
            battery = clamped["battery"].get("pct")
            self.netlog.received(
                conn.peer,
                "HELLO",
                slots=clamped["slots"],
                cls=h["device_class"],
                bench=f"{clamped['bench_ms_per_unit']:.3g}ms/u",
                battery=f"{battery:.0f}%" if battery is not None else None,
                trusted_local=bool(h["trusted_local"]),
            )
        secret, name, uses_local = self._credential(worker_id)
        nonce_w = A.nonce_from_hex(h["nonce_w"])
        if not A.verify_worker_auth(secret, nonce_c, nonce_w, worker_id, self.fp, h["auth"]):
            # The secret may have been rotated on disk since our last registry read (the
            # 2 s poll): re-read and check once more. Only a real file change allows the
            # second check, so it gives a guesser nothing extra.
            if uses_local or not self.devices.reload_if_changed():
                raise HandshakeFailed("auth", "bad MAC")
            secret, name, uses_local = self._credential(worker_id)
            if not A.verify_worker_auth(secret, nonce_c, nonce_w, worker_id, self.fp, h["auth"]):
                raise HandshakeFailed("auth", "bad MAC")
        spoof = trusted_local_decision(uses_local, bool(h["trusted_local"]), conn.peer_ip)
        if spoof is not None:
            self.security_log.emit(
                "trusted_local_spoof", peer=conn.peer_ip, worker_id=worker_id, detail=spoof
            )
            raise HandshakeFailed("auth", spoof)
        self.failures.record_success(conn.peer_ip)
        conn.secret = secret
        conn.trusted = uses_local
        conn.session_id = new_id("s")
        conn.name = name
        record = self._register(conn, h, name)
        self.netest.on_rtt(worker_id, handshake_rtt)
        await conn.send(
            P.make_message(
                P.WELCOME,
                session_id=conn.session_id,
                ping_interval_s=self.cfg.liveness.ping_interval_s,
                accepted_slots=record.slots,
                proof=A.coordinator_proof(secret, nonce_c, nonce_w, worker_id, self.fp),
                limits=task_limits(self.cfg).to_dict(),
            )
        )
        if self.netlog is not None:
            self.netlog.sent(
                conn.peer,
                "WELCOME",
                session=conn.session_id,
                verified="ok",
                rtt=format_ms(handshake_rtt),
                slots=record.slots,
                trusted=conn.trusted,
            )
        self.events.emit(
            "worker_connected",
            worker_id=worker_id,
            name=record.name,
            platform=record.platform,
            device_class=record.device_class,
            slots=record.slots,
            bench_ms_per_unit=record.bench_ms_per_unit,
            battery=record.battery,
            trusted=record.trusted,
        )
        if not uses_local:
            with contextlib.suppress(Exception):
                self.devices.mark_seen(worker_id)
        self.on_change()

    def _credential(self, worker_id: str) -> tuple[bytes, str, bool]:
        """``(secret, name, uses_local_credential)`` for a HELLO's worker id.

        Raises HandshakeFailed for unknown or revoked devices.
        """
        local = self.local_credential
        if local is not None and hmac.compare_digest(worker_id.encode(), local.worker_id.encode()):
            return local.secret, LOCAL_NAME, True
        status, secret = self.devices.lookup(worker_id)
        if status is LookupStatus.UNKNOWN and self.devices.reload_if_changed():
            # Enrolled after our last registry read: look again (once).
            status, secret = self.devices.lookup(worker_id)
        if status is LookupStatus.REVOKED:
            raise HandshakeFailed("revoked", "revoked device")
        if status is LookupStatus.UNKNOWN or secret is None:
            raise HandshakeFailed("auth", "unknown worker_id")
        device = next((d for d in self.devices.devices() if d.worker_id == worker_id), None)
        return secret, device.name if device is not None else worker_id, False

    def _register(self, conn: Connection, h: dict[str, Any], name: str) -> WorkerRecord:
        """Create/update the WorkerRecord for a fresh session (closing any old one)."""
        old = self.connections.get(conn.worker_id)
        if old is not None:
            log.info("worker %s reconnected; closing its previous session", name)
            old.close()
            self._session_ended(old, "replaced by a new session")
        record = self.registry.upsert(conn.worker_id, name)
        clamped = clamp_hello(h)
        record.platform = h["platform"]
        record.device_class = h["device_class"]
        record.trusted = conn.trusted
        record.slots = (
            min(clamped["slots"], self.cfg.workers.local_slots)
            if conn.trusted
            else clamped["slots"]
        )
        record.bench_ms_per_unit = clamped["bench_ms_per_unit"]
        record.battery = clamped["battery"]
        record.peer_ip = conn.peer_ip
        record.session_id = conn.session_id
        record.last_pong_t = monotonic()
        if record.state is not WorkerState.QUARANTINED:
            self.registry.set_state(record, WorkerState.CONNECTING, "new session")
            self.registry.set_state(record, WorkerState.PROBING, "authenticated")
        self.connections[conn.worker_id] = conn
        return record

    def _limits(self) -> P.FrameLimits:
        net = self.cfg.network
        return P.FrameLimits(net.max_header_bytes, net.max_payload_bytes, net.max_raw_array_bytes)

    # --------------------------------------------------------------- serve

    def _on_message(self, conn: Connection, msg: P.Message) -> str | None:
        """Route one validated message; returns a close reason to end the session."""
        if msg.type == P.PONG:
            rtt = self.detector.on_pong(conn.worker_id, msg.header)
            if rtt is not None:
                self.netest.on_rtt(conn.worker_id, rtt)
            if self.netlog is not None:
                self.netlog.received(
                    conn.peer,
                    "PONG",
                    seq=msg.header["seq"],
                    rtt=format_ms(rtt) if rtt is not None else None,
                )
        elif msg.type == P.TASK_RESULT:
            self.dispatcher.on_result(conn, msg)
        elif msg.type == P.PROBE_ACK:
            self._on_probe_ack(conn, msg.header)
        elif msg.type == P.BYE:
            conn.left = True
            if self.netlog is not None:
                self.netlog.received(conn.peer, "BYE", reason=msg.header["reason"])
            return f"bye: {sanitize_for_log(msg.header['reason'], 64)}"
        else:
            self._unexpected(conn, msg.type)
        return None

    async def _serve(self, conn: Connection) -> None:
        reason = "connection closed"
        try:
            while not conn.closed:
                try:
                    async with asyncio.timeout(self.cfg.network.idle_read_timeout_s):
                        msg = await conn.read(self._limits())
                except TimeoutError:
                    reason = "idle timeout"
                    return
                try:
                    validate_message(msg)
                except UnknownMessageType:
                    self._unexpected(conn, msg.type)
                    continue
                except ValidationError as exc:
                    self.security_log.emit(
                        "validation_failed",
                        worker_id=conn.worker_id,
                        msg_type=msg.type,
                        detail=str(exc),
                    )
                    if self.netlog is not None:
                        self.netlog.received(conn.peer, "INVALID", str(exc), msg=msg.type)
                    reason = "invalid message"
                    return
                stop = self._on_message(conn, msg)
                if stop is not None:
                    reason = stop
                    return
        except P.ConnectionClosed:
            reason = "connection closed"
        except P.ProtocolError as exc:
            self.security_log.emit("frame_rejected", worker_id=conn.worker_id, detail=str(exc))
            if self.netlog is not None:
                self.netlog.received(conn.peer, "INVALID", str(exc), sev=FAIL)
            reason = "protocol error"
        except (OSError, ssl.SSLError, ConnectionError) as exc:
            reason = f"connection error ({type(exc).__name__})"
        finally:
            conn.close()
            self._session_ended(conn, reason)

    # --------------------------------------------------------------- probe

    def _start_probe(self, conn: Connection) -> None:
        """Send the bandwidth PROBE in the background (spec 6.4 step 6).

        A task, so the reader loop runs meanwhile: a big probe on a slow link
        must neither count against the handshake timeout nor starve PONGs.
        """
        record = self.registry.get(conn.worker_id)
        if record is None or record.state is not WorkerState.PROBING:
            return
        size = self.cfg.netest.probe_bytes
        record.probe_id = new_id("p")
        record.probe_sent_t = monotonic()
        msg = P.make_message(
            P.PROBE,
            os.urandom(size),  # random: compression cannot shrink it
            probe_id=record.probe_id,
            t_c=record.probe_sent_t,
        )
        if self.netlog is not None:
            self.netlog.sent(conn.peer, "PROBE", bytes=format_bytes(size))
        task = asyncio.create_task(self._send_quietly(conn, msg))
        self._aux_tasks.add(task)
        task.add_done_callback(self._aux_tasks.discard)

    @staticmethod
    async def _send_quietly(conn: Connection, msg: P.Message) -> None:
        with contextlib.suppress(OSError, ssl.SSLError, P.WireError, ConnectionError):
            await conn.send(msg)

    def _on_probe_ack(self, conn: Connection, header: dict[str, Any]) -> None:
        """Bandwidth sample from the probe; PROBING -> ACTIVE."""
        record = self.registry.get(conn.worker_id)
        if record is None or record.probe_id is None or record.probe_sent_t is None:
            return  # no probe in flight (late ACK after the timeout): ignore
        if not hmac.compare_digest(str(header["probe_id"]).encode(), record.probe_id.encode()):
            return  # not our current probe
        # Timed from *our* send time; the echo must match exactly or there is no sample.
        elapsed = monotonic() - record.probe_sent_t
        size = self.cfg.netest.probe_bytes
        sample = None
        echo_ok = abs(float(header["t_c"]) - record.probe_sent_t) <= ECHO_TOLERANCE_S
        if echo_ok and header["received_bytes"] == size:
            sample = self.netest.on_probe_ack(conn.worker_id, size, elapsed)
        if self.netlog is not None:
            self.netlog.received(
                conn.peer,
                "PROBE_ACK",
                bytes=format_bytes(int(header["received_bytes"])),
                elapsed=format_ms(elapsed),
                bw=f"{format_bytes(sample)}/s" if sample is not None else "rejected",
            )
        self.finish_probe(record, sample, timed_out=False)

    def finish_probe(self, record: WorkerRecord, sample: float | None, timed_out: bool) -> None:
        """End the PROBING phase: the worker becomes ACTIVE (eligible for tasks)."""
        record.probe_id = None
        if record.state is not WorkerState.PROBING:
            return
        self.registry.set_state(
            record, WorkerState.ACTIVE, "probe timeout" if timed_out else "probe done"
        )
        self.events.emit(
            "probe_done",
            worker_id=record.worker_id,
            bw_bytes_per_s=round(self.netest.bw(record.worker_id), 1),
            rtt_s=round(self.netest.rtt(record.worker_id), 5),
            sample_bytes_per_s=None if sample is None else round(sample, 1),
            timed_out=timed_out,
        )
        self.on_change()

    def _unexpected(self, conn: Connection, msg_type: str) -> None:
        conn.unexpected += 1
        log.info("unexpected %s from %s", sanitize_for_log(msg_type, 32), conn.worker_id)
        if conn.unexpected > MAX_UNEXPECTED:
            conn.close()

    def _session_ended(self, conn: Connection, reason: str) -> None:
        """Clean up after a session: state change, lost attempts, scheduler wake-up."""
        if self.connections.get(conn.worker_id) is not conn:
            return  # already replaced by a newer session
        del self.connections[conn.worker_id]
        record = self.registry.get(conn.worker_id)
        if record is None or record.session_id != conn.session_id:
            return
        new_state = WorkerState.LEFT if conn.left else WorkerState.DEAD
        lost = len(record.inflight)
        if self.netlog is not None:
            self.netlog.conn(
                conn.peer,
                "DISCONNECT",
                reason,
                duration=f"{monotonic() - conn.opened_t:.1f}s",
                requeue=lost,
            )
        self.registry.set_state(record, new_state, reason)
        self.dispatcher.on_disconnect(record, reason)
        self.on_change()

    # ---------------------------------------------------------- revocation

    def check_revocations(self) -> int:
        """Close sessions of revoked or re-keyed devices; return how many were closed."""
        with contextlib.suppress(Exception):
            self.devices.reload_if_changed()
        closed = 0
        for conn in list(self.connections.values()):
            if conn.trusted or conn.closed:
                continue
            status, secret = self.devices.lookup(conn.worker_id)
            if (
                status is LookupStatus.OK
                and secret is not None
                and hmac.compare_digest(secret, conn.secret)
            ):
                continue
            self.security_log.emit(
                "device_revoked_session_closed", worker_id=conn.worker_id, status=status.value
            )
            conn.close()
            closed += 1
        return closed

    async def _revocation_watcher(self) -> None:
        while True:
            await asyncio.sleep(self.revocation_check_s)
            self.check_revocations()
