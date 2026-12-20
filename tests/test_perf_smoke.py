"""Performance smoke tests (spec section 10, from Phase 9; gate step 14, ``-m perf``).

* one ``tesar`` scheduling decision for 20 workers x 200 ready tasks < 20 ms;
* protocol encode + decode of a 10 MB array (compression ``none``) < 200 ms.

Calibration (rule 18): a fixed pure-Python reference loop is timed first. On
the development machine it takes about ``REFERENCE_S``; on a slower machine
(a busy CI runner) the limits are multiplied by how much slower it is. The
factor is never below 1, so a fast machine is held to the spec's numbers
exactly, never to looser ones. Each measurement is the median of 5 runs, so
one scheduler hiccup does not fail the gate.
"""

from __future__ import annotations

import statistics
import time
from collections.abc import Callable

import numpy as np
import pytest

from mdc.common import protocol as P
from mdc.common.config import load_config
from mdc.coordinator.job_builder import build_image_job_from_array
from mdc.coordinator.policies.base import SchedulingContext, WorkerView
from mdc.coordinator.policies.tesar import TesarPolicy

pytestmark = pytest.mark.perf

RUNS = 5
REFERENCE_S = 0.020  # the reference loop on the development machine (measured: ~0.018 s)
TESAR_ROUND_LIMIT_S = 0.020
PROTOCOL_LIMIT_S = 0.200
N_WORKERS = 20
TILES = 64


def _median_s(fn: Callable[[], object]) -> float:
    times = []
    for _ in range(RUNS):
        start = time.perf_counter()
        fn()
        times.append(time.perf_counter() - start)
    return statistics.median(times)


def _reference() -> int:
    acc = 0
    for i in range(200_000):
        acc += i * i % 7
    return acc


@pytest.fixture(scope="module")
def slowdown() -> float:
    """How much slower than the development machine this one is (never below 1)."""
    return max(1.0, _median_s(_reference) / REFERENCE_S)


def _workers() -> list[WorkerView]:
    """20 different donors (speed, RTT, rep, λ), each with 2 free slots."""
    return [
        WorkerView(
            f"w{i:02d}",
            f"w{i:02d}",
            False,
            "phone",
            1,
            2,
            bench_ms_per_unit=5.0 + i,
            rtt_s=0.002 * i,
            bw_bytes_per_s=5e6,
            rep=0.5 + 0.02 * i,
            failure_rate_per_s=0.001,
        )
        for i in range(N_WORKERS)
    ]


def test_tesar_round_20_workers_200_ready_tasks(slowdown: float) -> None:
    cfg = load_config()
    image = np.zeros((10 * TILES, 20 * TILES), dtype=np.uint8)
    job = build_image_job_from_array(image, TILES, 1, 2, TILES)
    ready = job.ready_tasks()
    assert len(ready) == 200
    policy = TesarPolicy(cfg)

    def one_round() -> None:
        # A fresh context per round, as schedule_once builds it (wire cache included).
        out = policy.assign(SchedulingContext(ready, _workers(), job, cfg, 0.0))
        assert len(out) == 2 * N_WORKERS  # every free slot filled (primaries + replicas)

    elapsed = _median_s(one_round)
    assert elapsed < TESAR_ROUND_LIMIT_S * slowdown, (elapsed, slowdown)


def test_protocol_encode_decode_10_mb(slowdown: float) -> None:
    array = np.random.default_rng(0).integers(0, 256, size=(2560, 4096), dtype=np.uint8)
    assert array.nbytes == 10 * 1024 * 1024

    def round_trip() -> None:
        fields, payload = P.pack_array(array, P.COMPRESSION_NONE)
        frame = P.encode_frame(P.make_message(P.TASK_RESULT, payload, **fields))
        msg = P.decode_frame(frame)
        back = P.unpack_array(msg.header, msg.payload)
        assert back.shape == array.shape

    elapsed = _median_s(round_trip)
    assert elapsed < PROTOCOL_LIMIT_S * slowdown, (elapsed, slowdown)
