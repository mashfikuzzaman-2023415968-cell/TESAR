"""The worker's console network log (lab requirement R6, spec 6.5 and Phase 3):
every network step prints a timestamped NET line; frames only at verbose level;
beacon ignore reasons; jittered reconnect backoff; banner and CLI flags."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import numpy as np
import pytest

from mdc.common import protocol as P
from mdc.common.credentials import JoinCode, read_join_file
from mdc.common.netlog import NetLog
from mdc.coordinator.certs import CertInfo
from mdc.coordinator.enrollment import DeviceRegistry
from mdc.worker import __main__ as worker_cli
from mdc.worker import discovery_listener as D
from mdc.worker import worker as W
from mdc.worker.battery import MockBattery
from mdc.worker.faults import FaultInjector, FaultSettings
from tests.helpers.netlog_capture import NetLine, find, parse_output, require_non_decreasing
from tests.helpers.stub_coordinator import StubCoordinator, StubSession
from tests.helpers.worker_harness import running_worker

pytestmark = [pytest.mark.integration, pytest.mark.timeout(60)]


@pytest.fixture
async def stub(tls_cert: CertInfo, registry: DeviceRegistry) -> AsyncIterator[StubCoordinator]:
    async with StubCoordinator(tls_cert, registry) as s:
        yield s


@pytest.fixture
def join(stub: StubCoordinator, enrolled: Callable[..., Path]) -> JoinCode:
    return read_join_file(enrolled("phone-a", port=stub.port))


def _netlog(level: str = "normal") -> tuple[NetLog, io.StringIO]:
    stream = io.StringIO()
    return NetLog("worker:phone-a", level, "never", stream=stream), stream


def _lines(stream: io.StringIO) -> list[NetLine]:
    lines = parse_output(stream.getvalue())
    require_non_decreasing(lines)
    return lines


async def _ping(session: StubSession, seq: int) -> None:
    await session.send(P.make_message(P.PING, seq=seq, t_c=0.5))
    await session.recv(P.PONG)


async def _wait_for(stream: io.StringIO, event: str, timeout: float = 10.0) -> list[NetLine]:
    """Poll the captured console until an ``event`` line appears (a NetLog has no hook)."""
    for _ in range(int(timeout / 0.02)):
        lines = find(parse_output(stream.getvalue()), event)
        if lines:
            return lines
        await asyncio.sleep(0.02)
    raise AssertionError(f"no {event} line within {timeout} s:\n{stream.getvalue()}")


def _secret_forms(join: JoinCode) -> list[str]:
    return [join.secret.hex(), base64.b64encode(join.secret).decode().rstrip("=")]


# ------------------------------------------------------------------ a whole session


async def test_session_prints_every_step(stub: StubCoordinator, join: JoinCode) -> None:
    netlog, stream = _netlog()
    async with running_worker(join, stub.port, netlog=netlog):
        session = await stub.next_session()
        data = np.zeros((12, 12), dtype=np.uint8)
        fields, payload = P.pack_array(data)
        await session.send(
            P.make_message(
                P.TASK_ASSIGN,
                payload,
                task_id="s1_r00_c00",
                attempt_id="a_71",
                kind="img_tile",
                params={"r": 1, "iters": 1},
                **fields,
            )
        )
        await session.recv(P.TASK_RESULT)
        await session.send(P.make_message(P.PROBE, b"x" * 2048, probe_id="p1", t_c=1.0))
        await session.recv(P.PROBE_ACK)
        await _ping(session, 1)
        await _wait_for(stream, "PROBE_ACK")
    lines = _lines(stream)
    peer = f"127.0.0.1:{stub.port}"
    (connect,) = find(lines, "CONNECT")
    assert connect.arrow == "↔" and connect.peer == peer and connect.fields["attempt"] == "1"
    (tls_line,) = find(lines, "TLS", pin="ok")
    assert tls_line.fields["version"].startswith("TLSv1.")
    (hello,) = find(lines, "HELLO")
    assert hello.arrow == "→" and hello.fields["slots"] == "1" and hello.fields["class"]
    assert hello.fields["battery"] == "90%"
    (welcome,) = find(lines, "WELCOME", verified="ok")
    assert welcome.arrow == "←" and welcome.fields["session"].startswith("s_")
    (task,) = find(lines, "TASK_ASSIGN", attempt="a_71")
    assert task.fields["task"] == "s1_r00_c00" and task.fields["kind"] == "img_tile"
    (result,) = find(lines, "TASK_RESULT", attempt="a_71")
    assert result.arrow == "→" and result.fields["status"] == "ok"
    assert result.fields["compute"].endswith("ms") and result.fields["bytes"].endswith("B")
    assert find(lines, "PROBE", bytes="2.0KB") and find(lines, "PROBE_ACK", bytes="2.0KB")
    assert not find(lines, "PING") and not find(lines, "SEND")  # verbose only
    assert all(line.role == "worker:phone-a" for line in lines)
    for secret in _secret_forms(join):
        assert secret not in stream.getvalue()


async def test_verbose_adds_frames_and_heartbeats(stub: StubCoordinator, join: JoinCode) -> None:
    netlog, stream = _netlog("verbose")
    async with running_worker(join, stub.port, netlog=netlog):
        session = await stub.next_session()
        await _ping(session, 7)
        await _wait_for(stream, "PONG")
    lines = _lines(stream)
    assert find(lines, "PING", seq="7") and find(lines, "PONG", seq="7")
    assert find(lines, "SEND", type="HELLO") and find(lines, "RECV", type="WELCOME")
    assert find(lines, "RECV", type="CHALLENGE")


async def test_quiet_prints_only_warnings(stub: StubCoordinator, join: JoinCode) -> None:
    netlog, stream = _netlog("quiet")
    async with running_worker(join, stub.port, netlog=netlog):
        session = await stub.next_session()
        await session.send(P.make_message(P.CONTROL, action="crash", value=None))
        await _wait_for(stream, "CONTROL")
    events = {line.event for line in _lines(stream)}
    assert events == {"CONTROL"}  # CONNECT/HELLO/WELCOME are hidden at quiet


async def test_cancel_control_and_error_result_lines(stub: StubCoordinator, join: JoinCode) -> None:
    netlog, stream = _netlog()
    async with running_worker(join, stub.port, netlog=netlog):
        session = await stub.next_session()
        await session.send(
            P.make_message(
                P.TASK_ASSIGN,
                task_id="syn_0",
                attempt_id="a_bad",
                kind="synthetic",
                params={"seed": 1, "chain_len": 10_000_000},  # above the worker's limit
            )
        )
        reply = await session.recv(P.TASK_RESULT)
        assert reply.header["error"].startswith("invalid_task: ")
        await session.send(P.make_message(P.TASK_CANCEL, attempt_id="a_none"))
        await session.send(P.make_message(P.CONTROL, action="set_slowdown", value=2.0))
        await _wait_for(stream, "CONTROL")
    lines = _lines(stream)
    (bad,) = find(lines, "TASK_RESULT", attempt="a_bad")
    assert bad.fields["status"] == "error" and bad.fields["error"].startswith("invalid_task")
    (control,) = find(lines, "CONTROL", action="set_slowdown")
    assert "ignored" in control.text  # not in lab mode


async def test_known_attempt_cancel_line(stub: StubCoordinator, join: JoinCode) -> None:
    netlog, stream = _netlog()
    async with running_worker(join, stub.port, netlog=netlog):
        session = await stub.next_session()
        for attempt in ("a_run", "a_queued"):
            await session.send(
                P.make_message(
                    P.TASK_ASSIGN,
                    task_id=attempt,
                    attempt_id=attempt,
                    kind="synthetic",
                    params={"seed": 3, "chain_len": 2_000_000},
                )
            )
        await _wait_for(stream, "TASK_ASSIGN")
        await asyncio.sleep(0.2)
        await session.send(P.make_message(P.TASK_CANCEL, attempt_id="a_queued"))
        await _wait_for(stream, "TASK_CANCEL")
    (cancel,) = find(_lines(stream), "TASK_CANCEL")
    assert cancel.fields == {"attempt": "a_queued", "state": "queued"}


async def test_reject_line_and_exit_code(
    stub: StubCoordinator, join: JoinCode, registry: DeviceRegistry
) -> None:
    registry.revoke("phone-a")
    netlog, stream = _netlog()
    async with running_worker(join, stub.port, netlog=netlog) as (_w, task, _r):
        assert await asyncio.wait_for(task, 10) == W.EXIT_REJECTED
    (reject,) = find(_lines(stream), "REJECT")
    assert reject.arrow == "←" and reject.fields["reason"] == "revoked"


async def test_pin_failure_then_reconnect(
    stub: StubCoordinator, join: JoinCode, tmp_path: Path
) -> None:
    from dataclasses import replace  # noqa: PLC0415

    wrong = replace(join, fp="sha256:" + "ab" * 32)
    netlog, stream = _netlog()
    async with running_worker(wrong, stub.port, netlog=netlog):
        await _wait_for(stream, "RECONNECT")
    lines = _lines(stream)
    assert find(lines, "PIN_FAIL") and not find(lines, "HELLO")
    (again,) = find(lines, "RECONNECT")[:1]
    assert again.fields["reason"] == "pin_mismatch" and again.fields["attempt"] == "2"
    assert stub.first_messages == []  # nothing was sent to the wrong certificate


async def test_disconnect_and_reconnect_lines(stub: StubCoordinator, join: JoinCode) -> None:
    netlog, stream = _netlog()
    async with running_worker(join, stub.port, netlog=netlog):
        session = await stub.next_session()
        await session.close()  # coordinator drops the connection
        await _wait_for(stream, "RECONNECT")
        await stub.next_session()  # and the worker comes back
    lines = _lines(stream)
    assert find(lines, "DISCONNECT")
    (reconnect,) = find(lines, "RECONNECT")[:1]
    assert float(reconnect.fields["in"].rstrip("s")) <= 1.2  # first backoff: 1 s +-20 %
    assert len(find(lines, "WELCOME")) == 2


async def test_no_beacon_falls_back_to_join_address(
    stub: StubCoordinator, join: JoinCode, free_port: int
) -> None:
    netlog, stream = _netlog()
    opts = W.WorkerOptions(
        coordinator=None, discovery_port=free_port, discovery_timeout_s=0.3, multicast_group=None
    )
    worker = W.Worker(
        join,
        opts,
        MockBattery(90.0, 0.0),
        FaultInjector(FaultSettings(), 1),
        netlog=netlog,
        bench_ms_per_unit=1.0,
    )
    task = asyncio.create_task(worker.run())
    try:
        await stub.next_session()
    finally:
        worker.stop()
        with contextlib.suppress(BaseException):
            await asyncio.wait_for(task, 10)
    lines = _lines(stream)
    (fallback,) = find(lines, "BEACON")
    assert fallback.peer == f"127.0.0.1:{stub.port}" and "join-code" in fallback.text
    assert find(lines, "CONNECT")


# ------------------------------------------------------------------ beacons


FP = "sha256:" + "11" * 32
OTHER = "sha256:" + "22" * 32


def _beacon(**changes: object) -> bytes:
    body = {"type": "MDC_BEACON", "v": 1, "host": "192.168.0.10", "port": 50010}
    body |= {"coord_id": "c1", "name": "lab", "fp": FP}
    body.update(changes)
    return json.dumps(body).encode()


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (_beacon(), "ok"),
        (_beacon(fp=OTHER), "fp_mismatch"),
        (b"{" + b" " * 1100 + b"}", "oversize"),
        (b"not json", "bad_json"),
        (b'{"a": 1, "a": 2}', "bad_json"),
        (_beacon(port=0), "invalid"),
        (_beacon(type="OTHER"), "invalid"),
        (_beacon(fp="md5:abc"), "invalid"),
        (b"[1, 2]", "invalid"),
    ],
)
def test_classify_beacon(data: bytes, reason: str) -> None:
    beacon, why = D.classify_beacon(data, FP)
    assert why == reason
    assert (beacon is not None) == (reason == "ok")
    assert D.parse_beacon(data, FP) == beacon


async def test_beacon_lines_accepted_and_ignored_once() -> None:
    netlog, stream = _netlog()
    found: asyncio.Future[D.Beacon] = asyncio.get_running_loop().create_future()
    proto = D._BeaconProtocol(FP, found, netlog)
    for _ in range(3):
        proto.datagram_received(_beacon(fp=OTHER), ("192.168.0.99", 50000))
    proto.datagram_received(b"junk", ("192.168.0.99", 50000))
    proto.datagram_received(_beacon(), ("192.168.0.10", 50000))
    assert found.done() and found.result().host == "192.168.0.10"
    lines = _lines(stream)
    assert len(find(lines, "BEACON", reason="fp_mismatch")) == 1  # a flood stays one line
    assert len(find(lines, "BEACON", reason="bad_json")) == 1
    (accepted,) = find(lines, "BEACON", fp="ok")
    assert accepted.fields == {"coord": "lab", "fp": "ok", "at": "192.168.0.10:50010"}
    assert accepted.arrow == "←"
    assert proto.ignored == 4


async def test_beacon_rate_limit_reported() -> None:
    netlog, stream = _netlog()
    found: asyncio.Future[D.Beacon] = asyncio.get_running_loop().create_future()
    proto = D._BeaconProtocol(FP, found, netlog)
    for _ in range(D.MAX_BEACONS_PER_S + 5):
        proto.datagram_received(_beacon(fp=OTHER), ("10.0.0.9", 50000))
    assert find(_lines(stream), "BEACON", reason="rate")
    assert not found.done()


def test_no_beacon_guidance_matches_spec() -> None:
    assert D.NO_BEACON_HELP == (
        "No beacon heard. Broadcast may be blocked on this network. Using the address from "
        "the join code; start the worker with --coordinator HOST:PORT to choose another."
    )


# ------------------------------------------------------------------ backoff


def _worker(join: JoinCode, seed: int | None = 5, max_backoff: float = 15.0) -> W.Worker:
    opts = W.WorkerOptions(seed=seed, max_backoff_s=max_backoff)
    return W.Worker(join, opts, MockBattery(90.0, 0.0), netlog=_netlog()[0], bench_ms_per_unit=1.0)


def test_backoff_jitter_bounds_and_cap(join: JoinCode) -> None:
    worker = _worker(join)
    for base in (1.0, 2.0, 4.0, 8.0):
        delays = [worker.backoff_delay(base) for _ in range(200)]
        assert min(delays) >= base * 0.8 and max(delays) <= base * 1.2
        assert len(set(delays)) > 1  # really jittered
    assert all(worker.backoff_delay(16.0) <= 15.0 for _ in range(50))


def test_backoff_jitter_reproducible_with_seed(join: JoinCode) -> None:
    a = [_worker(join, seed=9).backoff_delay(4.0) for _ in range(1)]
    b = [_worker(join, seed=9).backoff_delay(4.0) for _ in range(1)]
    assert a == b
    assert _worker(join, seed=9).backoff_delay(4.0) != _worker(join, seed=10).backoff_delay(4.0)


def test_backoff_policy_constants() -> None:
    assert W.BACKOFF_JITTER == 0.2 and W.BACKOFF_RESET_AFTER_S == 30.0
    assert W.WorkerOptions().max_backoff_s == 15.0


# ------------------------------------------------------------------ CLI


def test_cli_has_net_log_flags_and_local_has_no_battery_floor() -> None:
    parser = worker_cli.build_parser()
    args = parser.parse_args(
        ["--local", "--coordinator", "127.0.0.1:50010", "--net-log", "verbose", "--no-color"]
    )
    assert args.net_log == "verbose" and args.no_color
    assert worker_cli.build_options(args).min_battery_pct == 0.0
    plain = parser.parse_args(["--coordinator", "10.0.0.5:50010", "--min-battery", "20"])
    assert worker_cli.build_options(plain).min_battery_pct == 20.0
    assert worker_cli.build_options(plain).seed is None
    with pytest.raises(SystemExit):
        parser.parse_args(["--net-log", "loud"])


def test_banner_shows_identity_but_no_secret(join: JoinCode) -> None:
    worker = _worker(join)
    text = worker_cli.banner(worker, lab_mode=False)
    assert join.worker_id in text and "phone-a" in text
    assert join.fp.removeprefix("sha256:")[:16] in text
    assert join.fp.removeprefix("sha256:")[16:] not in text  # only the first 16 hex
    assert "lab mode: off" in text and "slots: 1" in text
    for secret in _secret_forms(join):
        assert secret not in text
    assert "\033[1;31mON" in worker_cli.banner(worker, lab_mode=True)


# ------------------------------------------------------------------ real process console


@pytest.mark.timeout(60)
async def test_real_worker_console_shows_banner_and_net_lines(
    stub: StubCoordinator,
    enrolled: Callable[..., Path],
    tmp_path: Path,
    worker_proc: Callable[..., object],
) -> None:
    join_file = enrolled("phone-a", port=stub.port)
    code = read_join_file(join_file)
    worker = worker_proc(join_file, "--coordinator", f"127.0.0.1:{stub.port}", "--no-color")
    session = await stub.next_session(timeout=30)
    await session.send(
        P.make_message(
            P.TASK_ASSIGN,
            task_id="syn_0",
            attempt_id="a_real",
            kind="synthetic",
            params={"seed": 1, "chain_len": 5},
        )
    )
    await session.recv(P.TASK_RESULT)
    assert worker.stop() == 0  # type: ignore[attr-defined]
    text = worker.log_text()  # type: ignore[attr-defined]
    assert f"TESAR-Live worker phone-a ({code.worker_id})" in text
    lines = parse_output(text)
    require_non_decreasing(lines)
    for event in ("CONNECT", "TLS", "HELLO", "WELCOME", "TASK_ASSIGN", "TASK_RESULT"):
        assert find(lines, event), f"missing {event} line:\n{text}"
    assert "\033[" not in text  # --no-color
    for secret in _secret_forms(code):
        assert secret not in text
    net_log = tmp_path / "home-0" / ".mdc-worker" / "logs" / "worker-net.log"
    assert find(parse_output(net_log.read_text()), "TASK_RESULT", attempt="a_real")
