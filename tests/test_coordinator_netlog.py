"""The coordinator's console network log (lab requirement R6, spec 6.5 and
Phase 4): handshake, refusal, task, failure, state and shutdown lines; frames
and pings only at verbose level; beacon first-line/summary rules; keepalive and
local-worker details that the console depends on."""

from __future__ import annotations

import asyncio
import io
import struct
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from mdc.common import protocol as P
from mdc.common.config import load_config
from mdc.common.credentials import decode_join_code, read_join_file
from mdc.common.events import EventLogger
from mdc.common.netlog import MAX_LINE, NetLog
from mdc.common.ratelimit import SlidingCounter
from mdc.coordinator import beacon as B
from mdc.coordinator import local_worker as LW
from mdc.coordinator.coordinator import Coordinator
from mdc.coordinator.dispatcher import Dispatcher, shown_id
from mdc.coordinator.failure_detector import FailureDetector
from mdc.coordinator.job_builder import build_image_job_from_array
from mdc.coordinator.policies.base import Assignment
from mdc.coordinator.registry import Registry, WorkerState
from mdc.coordinator.security_log import SecurityLog
from tests.helpers.netlog_capture import NetLine, find, parse_output, require_non_decreasing
from tests.helpers.raw_worker import connect_raw

pytestmark = [pytest.mark.integration, pytest.mark.timeout(60)]

StartCoordinator = Callable[..., Awaitable[Coordinator]]


def console(level: str = "normal") -> tuple[NetLog, io.StringIO]:
    stream = io.StringIO()
    return NetLog("coord", level, "never", stream=stream), stream


def lines_of(stream: io.StringIO) -> list[NetLine]:
    lines = parse_output(stream.getvalue())
    require_non_decreasing(lines)
    assert all(len(line.raw) <= MAX_LINE for line in lines)
    return lines


async def wait_for_line(stream: io.StringIO, event: str, timeout: float = 10.0) -> list[NetLine]:
    for _ in range(int(timeout / 0.02)):
        found = find(parse_output(stream.getvalue()), event)
        if found:
            return found
        await asyncio.sleep(0.02)
    raise AssertionError(f"no {event} line within {timeout} s:\n{stream.getvalue()}")


# ------------------------------------------------------------- live coordinator


async def test_handshake_and_disconnect_lines(
    coordinator: StartCoordinator, enrolled: Callable[..., Path]
) -> None:
    netlog, stream = console()
    coord = await coordinator(netlog=netlog)
    raw = await connect_raw(read_join_file(enrolled("phone-a")), coord.port)
    assert raw.welcomed
    await raw.send(P.make_message(P.BYE, reason="user quit"))
    await wait_for_line(stream, "DISCONNECT")
    lines = lines_of(stream)
    listen = find(lines, "LISTEN", tls="on")
    assert listen and listen[0].peer == f"127.0.0.1:{coord.port}"
    accept = find(lines, "ACCEPT")[0]
    assert accept.fields["conns"] == "1/64" and accept.fields["per_ip"] == "1/8"
    hello = find(lines, "HELLO")[0]
    assert hello.arrow in {"←", "<-"} and hello.fields["slots"] == "1"
    assert "battery" in hello.fields and "bench" in hello.fields
    welcome = find(lines, "WELCOME", verified="ok")[0]
    assert welcome.peer == "phone-a@127.0.0.1" and welcome.arrow in {"→", "->"}
    assert find(lines, "STATE") and "PROBING" in find(lines, "STATE")[0].text
    assert find(lines, "BYE", reason="user_quit")
    gone = find(lines, "DISCONNECT")[0]
    assert gone.fields["duration"].endswith("s") and "bye" in gone.text
    assert any(line.event == "STATE" and "LEFT" in line.text for line in lines)
    await raw.close()


async def test_auth_failure_reject_and_ban_lines(
    coordinator: StartCoordinator, enrolled: Callable[..., Path]
) -> None:
    netlog, stream = console()
    coord = await coordinator("security.auth_fail_limit=2", "security.auth_ban_s=30", netlog=netlog)
    code = read_join_file(enrolled("victim"))
    forged = code.__class__(code.host, code.port, code.worker_id, code.name, b"\0" * 32, code.fp)
    for _ in range(2):
        raw = await connect_raw(forged, coord.port)
        assert raw.reply.type == P.REJECT
        await raw.close()
    with pytest.raises((ConnectionError, OSError, P.WireError, TimeoutError)):
        await connect_raw(code, coord.port)  # banned now, even with the right secret
    await wait_for_line(stream, "REFUSE")
    lines = lines_of(stream)
    assert [line.fields["reason"] for line in find(lines, "REJECT")] == ["auth", "auth"]
    fails = find(lines, "AUTH_FAIL")
    assert fails[0].fields["fails"] == "1" and fails[1].fields["banned"] == "30s"
    assert "bad MAC" in fails[0].text
    assert find(lines, "REFUSE", reason="ban")
    assert all(code.secret.hex() not in line.raw for line in lines)


async def test_limit_refusals_name_the_reason(
    coordinator: StartCoordinator, enrolled: Callable[..., Path]
) -> None:
    netlog, stream = console()
    coord = await coordinator(
        "network.max_connections_per_ip=1", "network.handshake_timeout_s=5", netlog=netlog
    )
    first = await connect_raw(read_join_file(enrolled("one")), coord.port)
    with pytest.raises((ConnectionError, OSError, P.WireError, TimeoutError)):
        await connect_raw(read_join_file(enrolled("two")), coord.port)
    refuse = (await wait_for_line(stream, "REFUSE"))[0]
    assert refuse.fields == {"reason": "per_ip_limit", "conns": "1/64", "per_ip": "1/1"}
    await first.close()


async def test_invalid_frame_and_verbose_frames(
    coordinator: StartCoordinator, enrolled: Callable[..., Path]
) -> None:
    netlog, stream = console("verbose")
    coord = await coordinator("liveness.ping_interval_s=0.1", netlog=netlog)
    raw = await connect_raw(read_join_file(enrolled("noisy")), coord.port)
    with pytest.raises(TimeoutError):
        await raw.recv("NEVER", timeout=0.6)  # answers PINGs meanwhile
    raw.writer.write(struct.pack("!4sII", b"XXXX", 10, 0))  # bad magic
    await raw.writer.drain()
    assert await raw.closed(5)
    lines = lines_of(stream)
    assert find(lines, "PING") and find(lines, "PONG")
    # Every frame has its SEND or RECV line, from the first message on (spec 6.5).
    frames = [(ln.event, ln.fields["type"]) for ln in lines if ln.event in ("SEND", "RECV")]
    assert frames[:5] == [
        ("SEND", "CHALLENGE"),
        ("RECV", "HELLO"),
        ("SEND", "WELCOME"),
        ("SEND", "PROBE"),
        ("RECV", "PROBE_ACK"),
    ]
    assert frames.count(("SEND", "PING")) == len(find(lines, "PING"))
    assert frames.count(("RECV", "PONG")) == len(find(lines, "PONG"))
    assert any(line.event == "INVALID" for line in lines)
    assert find(lines, "DISCONNECT")


async def test_quiet_level_prints_only_warnings(
    coordinator: StartCoordinator, enrolled: Callable[..., Path]
) -> None:
    netlog, stream = console("quiet")
    coord = await coordinator(netlog=netlog)
    raw = await connect_raw(read_join_file(enrolled("calm")), coord.port)
    await raw.close()
    await wait_for_line(stream, "STATE")  # ACTIVE -> DEAD is a warning
    events = {line.event for line in lines_of(stream)}
    assert events == {"STATE"}


async def test_heartbeat_summary_line(
    coordinator: StartCoordinator, enrolled: Callable[..., Path]
) -> None:
    netlog, stream = console()
    coord = await coordinator(
        "liveness.ping_interval_s=0.1", "logging.heartbeat_summary_s=0.5", netlog=netlog
    )
    raw = await connect_raw(read_join_file(enrolled("beat")), coord.port)
    with pytest.raises(TimeoutError):
        await raw.recv("NEVER", timeout=1.2)
    beat = (await wait_for_line(stream, "HEARTBEAT"))[0]
    assert beat.peer == "beat@127.0.0.1" and beat.fields["state"] == "ACTIVE"
    assert int(beat.fields["pings"]) >= 2 and int(beat.fields["pongs"]) >= 2
    low, avg, high = beat.fields["rtt"].removesuffix("ms").split("/")
    assert float(low) <= float(avg) <= float(high)
    assert not find(lines_of(stream), "PING")  # frames only at verbose
    await raw.close()


async def test_task_lines_with_integrity_failure_and_late_result(
    coordinator: StartCoordinator, enrolled: Callable[..., Path]
) -> None:
    netlog, stream = console()
    coord = await coordinator(netlog=netlog)
    raw = await connect_raw(read_join_file(enrolled("tiler")), coord.port)
    image = np.random.default_rng(3).integers(0, 256, size=(40, 40), dtype=np.uint8)
    job_task = asyncio.create_task(
        coord.run_job(build_image_job_from_array(image, 40, 1, 1, 64), timeout_s=20)
    )
    assign = await raw.recv(P.TASK_ASSIGN)
    fields, payload = P.pack_array(np.zeros((40, 40), dtype=np.uint8), "none")
    fields["sha256"] = "0" * 64
    result = {
        "task_id": assign.header["task_id"],
        "attempt_id": assign.header["attempt_id"],
        "status": "ok",
        "error": None,
        "compute_ms": 1.0,
        "queue_ms": 0.0,
        "t_recv_w": 0.0,
        "t_send_w": 0.0,
    }
    await raw.send(P.make_message(P.TASK_RESULT, payload, **result, **fields))
    retry = await raw.recv(P.TASK_ASSIGN)
    # The first attempt already ended: sending it again is "late" and ignored.
    await raw.send(P.make_message(P.TASK_RESULT, payload, **result, **fields))
    await wait_for_line(stream, "LATE")
    job_task.cancel()
    with pytest.raises((asyncio.CancelledError, Exception)):
        await job_task
    lines = lines_of(stream)
    assigns = find(lines, "TASK_ASSIGN")
    assert {a.fields["attempt"] for a in assigns} >= {
        shown_id(assign.header["attempt_id"]),
        shown_id(retry.header["attempt_id"]),
    }
    assert {"tiles", "bytes", "timeout"} <= set(assigns[0].fields)
    # Phase 9: TASK_ASSIGN always shows purpose=primary|replica (was: only when not primary)
    assert assigns[0].fields["purpose"] == "primary"
    assert find(lines, "INTEGRITY_FAIL", attempt=shown_id(assign.header["attempt_id"]))
    bad = find(lines, "TASK_RESULT", attempt=shown_id(assign.header["attempt_id"]))[0]
    assert bad.fields["status"] == "error" and bad.fields["error"] == "integrity"
    assert find(lines, "LATE", attempt=shown_id(assign.header["attempt_id"]))
    await raw.close()


# ------------------------------------------------------------------- dispatcher


class FakeChannel:
    def __init__(self, worker_id: str = "w1", session_id: str = "s1") -> None:
        self.worker_id = worker_id
        self.session_id = session_id
        self.unsolicited = SlidingCounter(60.0)
        self.sent: list[P.Message] = []
        self.closed = False

    @property
    def peer(self) -> str:
        return f"{self.worker_id}@127.0.0.1"

    async def send(self, msg: P.Message) -> int:
        self.sent.append(msg)
        return 10

    def close(self) -> None:
        self.closed = True


def _dispatcher(netlog: NetLog, channel: FakeChannel) -> tuple[Dispatcher, Registry]:
    reg = Registry(EventLogger(), netlog)
    record = reg.upsert(channel.worker_id, channel.worker_id)
    record.peer_ip = "127.0.0.1"
    disp = Dispatcher(
        load_config(),
        reg,
        EventLogger(),
        SecurityLog(None),
        lambda _w: channel,
        lambda: None,
        netlog,
    )
    return disp, reg


def _result_msg(attempt_id: str) -> P.Message:
    return P.make_message(
        P.TASK_RESULT,
        task_id="t",
        attempt_id=attempt_id,
        status="error",
        error="x",
        compute_ms=0.0,
        queue_ms=0.0,
        t_recv_w=0.0,
        t_send_w=0.0,
    )


async def test_cancel_unsolicited_and_strike_lines() -> None:
    netlog, stream = console()
    channel = FakeChannel()
    disp, reg = _dispatcher(netlog, channel)
    image = np.zeros((40, 80), dtype=np.uint8)
    job = build_image_job_from_array(image, 40, 1, 1, 64)
    disp.start_job(job)
    attempt = disp.send(Assignment(("s1_r00_c00",), "w1"))
    assert attempt is not None
    disp.cancel(attempt, "job finished")
    for i in range(4):
        disp.on_result(channel, _result_msg(f"att_fake{i}"))
    await disp.drain()
    assert channel.closed and reg.get("w1").strikes == 1  # type: ignore[union-attr]
    assert [m.type for m in channel.sent] == [P.TASK_ASSIGN, P.TASK_CANCEL]
    lines = lines_of(stream)
    assert find(lines, "TASK_CANCEL", attempt=shown_id(attempt.attempt_id))
    assert "job finished" in find(lines, "TASK_CANCEL")[0].text
    assert len(find(lines, "INVALID")) == 4
    assert find(lines, "STRIKE", strikes="1")


async def test_task_result_line_keeps_its_main_fields_within_the_line_limit() -> None:
    """A long peer and 4-digit timings: the line is capped at 160 characters but the
    attempt, status, size and total time always survive (compute comes last)."""
    netlog, stream = console()
    channel = FakeChannel("phone-with-a-long-name")
    disp, reg = _dispatcher(netlog, channel)
    reg.get(channel.worker_id).peer_ip = "192.168.100.200"  # type: ignore[union-attr]
    job = build_image_job_from_array(np.zeros((40, 40), dtype=np.uint8), 40, 1, 1, 64)
    disp.start_job(job)
    attempt = disp.send(Assignment(("s1_r00_c00",), channel.worker_id))
    assert attempt is not None
    attempt.compute_ms, attempt.bytes_out = 9876.0, 1_234_567
    disp._emit_result(attempt, "ok", 12.345)
    await disp.drain()
    line = find(lines_of(stream), "TASK_RESULT")[0]
    assert line.fields["attempt"] == shown_id(attempt.attempt_id)
    assert attempt.attempt_id.startswith(line.fields["attempt"])
    assert line.fields["status"] == "ok"
    assert line.fields["bytes"] == "1.2MB"
    assert line.fields["total"].startswith("12345ms")  # only "compute" may be cut


def test_state_lines_warn_for_dead_suspect_quarantined() -> None:
    netlog, stream = console("quiet")
    reg = Registry(EventLogger(), netlog)
    rec = reg.upsert("w", "phone")
    reg.set_state(rec, WorkerState.PROBING, "auth")  # info: hidden at quiet
    reg.set_state(rec, WorkerState.ACTIVE)
    reg.set_state(rec, WorkerState.SUSPECT, "no pong")
    reg.set_state(rec, WorkerState.DEAD, "no pong")
    texts = [line.text for line in lines_of(stream)]
    assert texts == ["ACTIVE→SUSPECT", "SUSPECT→DEAD"]
    assert parse_output(stream.getvalue())[0].fields == {"reason": "no_pong"}


# -------------------------------------------------------------------- keepalive


class SlowTarget:
    """A connection whose send never completes (a peer that stopped reading)."""

    def __init__(self, worker_id: str, block: bool) -> None:
        self.worker_id = worker_id
        self.block = block
        self.sent: list[P.Message] = []

    @property
    def peer(self) -> str:
        return self.worker_id

    async def send(self, msg: P.Message) -> int:
        if self.block:
            await asyncio.sleep(3600)
        self.sent.append(msg)
        return 1


async def test_one_stuck_connection_does_not_delay_other_pings() -> None:
    cfg = load_config(overrides=["liveness.ping_interval_s=0.2"])
    stuck, fine = SlowTarget("stuck", True), SlowTarget("fine", False)
    detector = FailureDetector(cfg, Registry(EventLogger()), lambda: [stuck, fine])
    loop = asyncio.get_running_loop()
    start = loop.time()
    await detector.ping_all()
    assert loop.time() - start < 0.5  # bounded by one ping interval, not forever
    assert len(fine.sent) == 1 and fine.sent[0].type == P.PING


def test_pong_rtt_uses_our_clock_and_rejects_fake_echoes() -> None:
    now = [100.0]
    reg = Registry(EventLogger())
    reg.upsert("w", "w")
    detector = FailureDetector(load_config(), reg, list, clock=lambda: now[0])
    ping = detector.next_ping()
    now[0] = 100.25
    pong: dict[str, Any] = {"seq": ping.header["seq"], "t_c": ping.header["t_c"]}
    pong["battery"] = {"pct": 150.0, "charging": True}
    assert detector.on_pong("w", pong) == pytest.approx(0.25)
    record = reg.get("w")
    assert record is not None and record.last_pong_t == 100.25
    assert record.battery["pct"] == 100.0  # clamped
    assert detector.on_pong("w", {**pong, "t_c": 1.0}) is None  # falsified echo
    assert detector.on_pong("w", {**pong, "seq": 999}) is None  # unknown seq
    assert detector.on_pong("ghost", pong) is None
    for _ in range(100):
        detector.next_ping()
    assert len(detector._ping_sent) <= 64  # bounded memory


# ----------------------------------------------------------------------- beacon


def test_beacon_lines_first_round_then_verbose_and_summaries() -> None:
    now = [0.0]
    netlog, stream = console()
    sender = B.BeaconSender(b"{}", [("127.0.0.1", 9)], 1.0, netlog, clock=lambda: now[0])
    for t in (0.0, 1.0, 2.0, 31.0, 32.0):
        now[0] = t
        sender.send_once()
    sender._sock.close()  # type: ignore[union-attr]
    beacons = find(lines_of(stream), "BEACON")
    assert len(beacons) == 2  # the first datagram, then one 30 s summary
    assert beacons[0].peer == "127.0.0.1:9" and beacons[0].fields["every"] == "1s"
    assert beacons[1].text == "summary" and beacons[1].fields["sent"] == "3"


def test_beacon_send_failure_is_reported_once() -> None:
    netlog, stream = console()
    sender = B.BeaconSender(b"{}", [("256.1.1.1", 9)], 1.0, netlog)
    assert sender.send_once() == 0 and sender.send_once() == 0
    sender._sock.close()  # type: ignore[union-attr]
    failed = find(lines_of(stream), "BEACON")
    assert len(failed) == 1 and "send failed" in failed[0].text


def test_beacon_name_and_local_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(B.socket, "gethostname", lambda: "lab laptop/ü")
    assert B.beacon_name() == "lablaptop"
    monkeypatch.setattr(B.socket, "gethostname", lambda: "!!!")
    assert B.beacon_name() == "coordinator"
    monkeypatch.setattr(B, "_via_route", lambda _probe: "192.168.0.10")
    monkeypatch.setattr(
        B.socket,
        "getaddrinfo",
        lambda *_a: [(0, 0, 0, "", ("192.168.0.10", 0)), (0, 0, 0, "", ("10.0.0.7", 0))],
    )
    assert B.local_addresses() == ["192.168.0.10", "10.0.0.7"]

    def fail(*_a: object) -> list[object]:
        raise OSError("no resolver")

    monkeypatch.setattr(B.socket, "getaddrinfo", fail)
    monkeypatch.setattr(B, "_via_route", lambda _probe: None)
    assert B.local_addresses() == []


# ------------------------------------------------------------------ local worker


def test_local_worker_credential_goes_through_the_environment(tmp_path: Path) -> None:
    cred = LW.LocalCredential("sha256:" + "ab" * 32, 50999)
    worker = LW.LocalWorker(cred, 50999, 2, tmp_path, EventLogger())
    argv, env = worker._argv(), worker._env()
    assert argv[:3] == [sys.executable, "-m", "mdc.worker"]
    assert "--local" in argv and argv[argv.index("--min-battery") + 1] == "0"
    assert argv[argv.index("--slots") + 1] == "2"
    assert not any("MDC1." in a for a in argv)  # never on the command line
    join = decode_join_code(env["MDC_JOIN_CODE"])
    assert join.worker_id == cred.worker_id and join.host == "127.0.0.1"
    assert env["PYTHONPATH"].split(":")[0] == str(Path(LW.__file__).resolve().parents[2])
    assert cred.secret.hex() not in repr(cred)
    assert (
        "--insecure-dev"
        in LW.LocalWorker(cred, 1, 1, tmp_path, EventLogger(), insecure_dev=True)._argv()
    )
