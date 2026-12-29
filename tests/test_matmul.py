"""Matrix multiplication jobs: the kernel, the job, and whole runs with honest and lying workers."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from pathlib import Path

import numpy as np
import pytest

from mdc.common.credentials import read_join_file
from mdc.common.validation import MAX_MATRIX_SIZE, ValidationError, validate_task_params
from mdc.coordinator.coordinator import Coordinator
from mdc.coordinator.job_builder import build_matrix_job, execute_inprocess
from mdc.tasks.base import execute
from mdc.tasks.errors import TaskTimeLimitError
from mdc.tasks.matmul import entries, multiply_block, pack, reference_product, unpack
from mdc.worker.faults import FaultSettings
from tests.helpers.worker_harness import running_worker

PARAMS = {"seed": 7, "n": 256, "row": 1, "col": 0}


def by_definition(seed: int, position: int) -> int:
    """SplitMix64's output step in plain Python integers."""
    mask = 2**64 - 1
    z = ((seed + position) * 0x9E3779B97F4A7C15) & mask
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & mask
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & mask
    return (z ^ (z >> 31)) % 100


@pytest.mark.parametrize("seed", [0, 7, 2**63 - 1])
def test_entries_match_the_definition(seed: int) -> None:
    n = 128
    got = entries(seed, n, True, range(3, 5), range(126, 128))
    want = [[by_definition(seed, n * n + i * n + j) for j in (126, 127)] for i in (3, 4)]
    assert got.tolist() == want


def test_a_part_of_a_matrix_equals_the_whole() -> None:
    whole = entries(1, 256, False, range(256), range(256))
    assert np.array_equal(entries(1, 256, False, range(128, 256), range(9)), whole[128:, :9])
    assert not np.array_equal(whole, entries(1, 256, True, range(256), range(256)))


def test_largest_possible_entry_fits_int32() -> None:
    assert MAX_MATRIX_SIZE * 99 * 99 < 2**31
    numbers = np.array([[0, -1, 2**31 - 1]], dtype=np.int32)
    assert np.array_equal(unpack(pack(numbers)), numbers)


def test_distributed_steps_equal_the_reference() -> None:
    output = execute_inprocess(build_matrix_job(384, seed=7))["output"]
    assert output.shape == (384, 384)
    assert np.array_equal(output, reference_product(7, 384))


@pytest.mark.parametrize(
    "change",
    [
        {"n": 100},
        {"n": 200},
        {"n": MAX_MATRIX_SIZE + 128},
        {"row": 2},
        {"col": -1},
        {"seed": -1},
        {"row": True},
        {"extra": 1},
    ],
)
def test_bad_parameters_are_refused(change: dict[str, int]) -> None:
    validate_task_params("matmul", PARAMS)
    with pytest.raises(ValidationError):
        execute("matmul", {**PARAMS, **change})


def test_an_input_array_is_refused() -> None:
    with pytest.raises(ValidationError):
        execute("matmul", PARAMS, np.zeros((2, 2), dtype=np.uint8))


def test_deadline_stops_the_kernel() -> None:
    with pytest.raises(TaskTimeLimitError):
        multiply_block(7, 256, 0, 0, deadline=time.monotonic() - 1)


StartCoordinator = Callable[..., Awaitable[Coordinator]]


@pytest.mark.integration
@pytest.mark.timeout(90)
async def test_matrix_job_over_the_network(
    coordinator: StartCoordinator, enrolled: Callable[..., Path]
) -> None:
    coord = await coordinator("job.type=matrix", "job.matrix_size=512")
    async with running_worker(read_join_file(enrolled("m")), coord.port):
        await coord.wait_for_workers(1, 15)
        report = await coord.run_job(timeout_s=60)
    assert report["output_correct"] is True and report["differing_pixels"] == 0
    assert (report["job_type"], report["matrix_size"], report["n_tiles"]) == ("matrix", 512, 16)
    saved = np.load(coord.output_dir / "product.npy")
    assert np.array_equal(saved, reference_product(coord.cfg.experiment.seed, 512))


@pytest.mark.integration
@pytest.mark.timeout(90)
@pytest.mark.parametrize("verify", [True, False])
async def test_a_liar_is_caught_only_by_verification(
    coordinator: StartCoordinator, enrolled: Callable[..., Path], verify: bool
) -> None:
    coord = await coordinator(
        "job.type=matrix",
        "job.matrix_size=512",
        "scheduler.policy=round_robin",
        f"verification.enabled={str(verify).lower()}",
        local_worker=True,
    )
    liar = running_worker(
        read_join_file(enrolled("liar")),
        coord.port,
        faults=FaultSettings(malicious_prob=1.0),
        lab_mode=True,
    )
    async with liar:
        await coord.wait_for_workers(1, 15)
        report = await coord.run_job(timeout_s=60)
    assert report["output_correct"] is verify
    assert (report["wrong_results_reached_final"] == 0) is verify
    assert report["per_worker"]["liar"]["state"] == ("QUARANTINED" if verify else "ACTIVE")
