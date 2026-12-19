"""The bandwidth probe and RTT sampling on the coordinator (spec 6.4 step 6, Phase 6).

A raw protocol client plays the worker so each test decides exactly how the
PROBE is answered: correctly, with a falsified echo, with the wrong size, with
someone else's probe id, or not at all.
"""

from __future__ import annotations

import asyncio
import io
import zlib
from collections.abc import Awaitable, Callable

import pytest

from mdc.common import protocol as P
from mdc.common.config import load_config
from mdc.common.credentials import read_join_file
from mdc.common.events import EventLogger
from mdc.common.netlog import NetLog
from mdc.coordinator.coordinator import Coordinator
from mdc.coordinator.estimators import Estimators
from mdc.coordinator.failure_detector import PROBE_TIMEOUT_S, FailureDetector
from mdc.coordinator.registry import Registry, WorkerState
from tests.helpers.netlog_capture import find, parse_output
from tests.helpers.raw_worker import RawWorker, connect_raw

pytestmark = [pytest.mark.integration, pytest.mark.timeout(60)]

Start = Callable[..., Awaitable[Coordinator]]


async def joined(
    coordinator: Start, enrolled: Callable[..., object], name: str = "probe-w"
) -> tuple[Coordinator, RawWorker, P.Message, io.StringIO]:
    stream = io.StringIO()
    coord = await coordinator(netlog=NetLog("coord", "normal", "never", stream=stream))
    raw = await connect_raw(read_join_file(enrolled(name)), coord.port)  # type: ignore[arg-type]
    assert raw.welcomed
    probe = await raw.recv(P.PROBE)
    return coord, raw, probe, stream


def ack(probe: P.Message, **overrides: object) -> P.Message:
    fields = {
        "probe_id": probe.header["probe_id"],
        "t_c": probe.header["t_c"],
        "received_bytes": len(probe.payload),
        **overrides,
    }
    return P.make_message(P.PROBE_ACK, **fields)


def record_of(coord: Coordinator, name: str = "probe-w"):  # type: ignore[no-untyped-def]
    return next(r for r in coord.registry if r.name == name)


async def wait_state(coord: Coordinator, state: WorkerState, timeout: float = 10.0) -> None:
    for _ in range(int(timeout / 0.02)):
        if record_of(coord).state is state:
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"worker never became {state}: {record_of(coord).state}")


def probe_done(coord: Coordinator) -> list[dict]:  # type: ignore[type-arg]
    return [e for e in coord.events.recent() if e["type"] == "probe_done"]


async def test_probe_is_random_and_answered_ack_activates(coordinator: Start, enrolled) -> None:  # type: ignore[no-untyped-def]
    coord, raw, probe, stream = await joined(coordinator, enrolled)
    try:
        size = coord.cfg.netest.probe_bytes
        assert len(probe.payload) == size == 256 * 1024
        assert len(zlib.compress(probe.payload)) > 0.99 * size  # incompressible
        rec = record_of(coord)
        assert rec.state is WorkerState.PROBING  # not eligible before the ACK
        assert coord.scheduler.eligible() == [] or rec not in coord.scheduler.eligible()
        await raw.send(ack(probe))
        await wait_state(coord, WorkerState.ACTIVE)
        done = probe_done(coord)[-1]
        assert done["timed_out"] is False and done["sample_bytes_per_s"] > 0
        netest = coord.estimators.netest
        assert netest.snapshot(rec.worker_id)["probe_samples"] == 1
        assert netest.rtt(rec.worker_id) > 0  # the handshake gave the first RTT sample
        lines = parse_output(stream.getvalue())
        assert find(lines, "PROBE") and find(lines, "PROBE_ACK")
        assert find(lines, "PROBE_ACK")[0].fields["bw"].endswith("/s")
        assert any("reason=probe_done" in line.raw for line in find(lines, "STATE"))
    finally:
        await raw.close()


@pytest.mark.parametrize(
    "bad",
    [
        {"t_c": 12345.0},  # falsified echo: a worker trying to look fast
        {"received_bytes": 10},  # did not receive the whole probe
    ],
)
async def test_bad_ack_activates_without_a_sample(coordinator: Start, enrolled, bad) -> None:  # type: ignore[no-untyped-def]
    coord, raw, probe, stream = await joined(coordinator, enrolled)
    try:
        await raw.send(ack(probe, **bad))
        await wait_state(coord, WorkerState.ACTIVE)
        rec = record_of(coord)
        assert probe_done(coord)[-1]["sample_bytes_per_s"] is None
        assert coord.estimators.netest.bw(rec.worker_id) == coord.cfg.netest.default_bw_bytes_per_s
        assert find(parse_output(stream.getvalue()), "PROBE_ACK")[0].fields["bw"] == "rejected"
    finally:
        await raw.close()


async def test_foreign_probe_id_is_ignored_then_timeout(coordinator: Start, enrolled) -> None:  # type: ignore[no-untyped-def]
    coord, raw, probe, _ = await joined(coordinator, enrolled)
    try:
        await raw.send(ack(probe, probe_id="p_not_ours"))
        await asyncio.sleep(0.3)
        assert record_of(coord).state is WorkerState.PROBING  # ignored
        await wait_state(coord, WorkerState.ACTIVE, timeout=PROBE_TIMEOUT_S + 3)
        done = probe_done(coord)[-1]
        assert done["timed_out"] is True and done["sample_bytes_per_s"] is None
        # A late ACK of the real probe after the timeout changes nothing.
        await raw.send(ack(probe))
        await asyncio.sleep(0.2)
        assert len(probe_done(coord)) == 1
    finally:
        await raw.close()


async def test_pongs_feed_the_rtt_estimate(coordinator: Start, enrolled) -> None:  # type: ignore[no-untyped-def]
    coord, raw, probe, _ = await joined(coordinator, enrolled)
    try:
        await raw.send(ack(probe))
        await wait_state(coord, WorkerState.ACTIVE)
        rec = record_of(coord)
        before = coord.estimators.netest.links[rec.worker_id].rtt.count
        with pytest.raises(TimeoutError):
            await raw.recv("NEVER", timeout=coord.cfg.liveness.ping_interval_s * 3)
        assert coord.estimators.netest.links[rec.worker_id].rtt.count > before
    finally:
        await raw.close()


def test_heartbeat_shows_the_estimates() -> None:
    stream = io.StringIO()
    netlog = NetLog("coord", "normal", "never", stream=stream)
    registry = Registry(EventLogger(), netlog)
    rec = registry.upsert("w1", "w1")
    registry.set_state(rec, WorkerState.PROBING)
    rec.session_id = "s1"
    estimators = Estimators.from_config(load_config())
    estimators.netest.on_rtt("w1", 0.042)
    estimators.netest.on_probe_ack("w1", 2 * 1024 * 1024, 1.042)  # 2 MiB in 1 s
    detector = FailureDetector(load_config(), registry, list, netlog=netlog, estimators=estimators)
    assert detector.heartbeat_summary() == 1
    line = find(parse_output(stream.getvalue()), "HEARTBEAT")[0]
    assert line.fields["est"] == "42ms" and line.fields["bw"] == "2.0MB/s"


def test_probe_timeout_in_the_check_loop() -> None:
    registry = Registry(EventLogger())
    rec = registry.upsert("w1", "w1")
    registry.set_state(rec, WorkerState.PROBING)
    finished: list[tuple[str, object, bool]] = []
    now = [100.0]
    detector = FailureDetector(
        load_config(),
        registry,
        list,
        clock=lambda: now[0],
        finish_probe=lambda r, sample, timed_out: finished.append((r.worker_id, sample, timed_out)),
    )
    rec.probe_sent_t = 100.0
    now[0] = 100.0 + PROBE_TIMEOUT_S
    detector.check()
    assert finished == []  # exactly at the limit: not yet
    now[0] += 0.01
    detector.check()
    assert finished == [("w1", None, True)]
