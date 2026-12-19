"""Job building from the configuration, task limits from ``security.max_task_params``,
and whole jobs run in-process on the real test images (spec 7.2, 8.4-8.6, Phase 2)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from mdc.common.config import ConfigError, load_config
from mdc.common.protocol import ValidationError
from mdc.common.validation import TaskLimits, validate_json_result
from mdc.coordinator import job_builder as JB
from mdc.coordinator.job import FINAL, TaskStatus
from mdc.tasks import base
from mdc.tasks.image_pipeline import halo, reference
from mdc.tasks.synthetic import hash_chain, xor_digests

IMAGES = Path(__file__).resolve().parent.parent / "data" / "images"


def _cfg(*overrides: str):  # type: ignore[no-untyped-def]
    return load_config(None, list(overrides))


# ------------------------------------------------------------------ task limits


def test_task_limits_mirror_config() -> None:
    cfg = _cfg(
        "security.max_task_params.blur_radius=3",
        "security.max_task_params.blur_iterations=9",
        "security.max_task_params.chain_len=1000",
        "security.max_task_params.max_tile_pixels=4096",
        "job.blur_radius=2",
        "job.blur_iterations=8",
        "job.synthetic_chain_len=1000",
    )
    assert JB.task_limits(cfg) == TaskLimits(3, 9, 1000, 4096)


def test_default_task_limits_match_validation_defaults() -> None:
    assert JB.task_limits(_cfg()) == TaskLimits()


@pytest.mark.parametrize(
    "overrides",
    [
        ("job.blur_radius=4", "security.max_task_params.blur_radius=3"),
        ("job.blur_iterations=10", "security.max_task_params.blur_iterations=9"),
        ("job.synthetic_chain_len=2000", "security.max_task_params.chain_len=1000"),
    ],
)
def test_job_beyond_task_limits_refused_by_config(overrides: tuple[str, ...]) -> None:
    """A job the workers would refuse never gets built: the config refuses it."""
    with pytest.raises(ConfigError, match="max_task_params"):
        _cfg(*overrides)


# ------------------------------------------------------------------ image job structure


def test_image_job_from_config_structure() -> None:
    cfg = _cfg(f"job.image_path={IMAGES / 'test_512.png'}", "job.base_tile=128")
    job = JB.build_job(cfg, job_id="j1")
    assert job.job_id == "j1" and job.job_type == "image"
    assert job.image_path == str(IMAGES / "test_512.png")
    stage1 = [t for t in job.tasks.values() if t.stage == 1]
    stage2 = [t for t in job.tasks.values() if t.stage == 2]
    assert len(stage1) == 16 and len(stage2) == 4
    assert {t.task_id for t in stage1} == {
        f"s1_r{r:02d}_c{c:02d}" for r in range(4) for c in range(4)
    }
    for s2 in stage2:
        assert s2.task_id == f"s2_r{s2.row:02d}"
        assert s2.deps == [f"s1_r{s2.row:02d}_c{c:02d}" for c in range(4)]
        assert s2.params == {"edge_threshold": 64}
    final = job.tasks[FINAL]
    assert final.stage == 3 and sorted(final.deps) == sorted(t.task_id for t in stage2)
    assert job.params["halo"] == halo(2, 8) == 17


def test_image_job_cost_model_matches_spec() -> None:
    image = np.zeros((300, 260), dtype=np.uint8)  # edge tiles 44 x 4 with base tile 128
    job = JB.build_image_job_from_array(image, 128, 2, 4, 64)
    h = halo(2, 4)
    for task in job.tasks.values():
        if task.stage == 1:
            rect = job.grid.tile_rect(task.row, task.col)  # type: ignore[union-attr]
            core_h, core_w = rect.shape
            assert task.work_units == pytest.approx(core_h * core_w / 1e6 * 4 * 5)
            assert task.input_bytes_est == (core_h + 2 * h) * (core_w + 2 * h)
            assert task.output_bytes_est == core_h * core_w
            assert task.params == {"r": 2, "iters": 4}
        elif task.stage == 2:
            strip_h = job.grid.tile_rect(task.row, 0).shape[0]  # type: ignore[union-attr]
            assert task.work_units == pytest.approx(strip_h * 260 / 1e7)
    assert sum(t.output_bytes_est for t in job.tasks.values() if t.stage == 1) == image.size


def test_new_job_has_only_stage1_ready() -> None:
    job = JB.build_image_job_from_array(np.zeros((40, 40), dtype=np.uint8), 16, 1, 1, 10)
    ready = job.ready_tasks()
    assert ready and all(t.stage == 1 for t in ready)
    assert all(t.status is TaskStatus.PENDING for t in job.tasks.values() if t.stage > 1)
    assert not job.is_complete()


@pytest.mark.parametrize("bad", [np.zeros((4, 4, 3), np.uint8), np.zeros((8, 8), np.int32)])
def test_image_job_rejects_non_grayscale_uint8(bad: np.ndarray) -> None:
    with pytest.raises(ValueError, match="2-D uint8"):
        JB.build_image_job_from_array(bad, 16, 1, 1, 10)


# ------------------------------------------------------------------ in-process runs


@pytest.mark.parametrize(
    ("image_name", "tile", "chunks"),
    [
        ("test_512.png", 128, [1]),
        ("test_512.png", 96, [3, 1, 2]),
        ("test_1000x1300.png", 128, [1, 3, 8, 2]),
        ("test_1000x1300.png", 200, [7]),
    ],
)
def test_inprocess_run_equals_reference(image_name: str, tile: int, chunks: list[int]) -> None:
    image = JB.load_image(IMAGES / image_name)
    job = JB.build_image_job_from_array(image, tile, 2, 3, 64)
    summary = JB.execute_inprocess(job, chunks)
    expected = reference(image, 2, 3)
    np.testing.assert_array_equal(summary["output"], expected)
    assert summary["pixels"] == image.size
    assert summary["edge_pixels"] == int(np.count_nonzero(expected >= 64))
    assert summary["edge_density"] == pytest.approx(summary["edge_pixels"] / image.size)
    assert job.is_complete()


def test_synthetic_job_seeds_and_final_xor() -> None:
    cfg = _cfg(
        "job.type=synthetic",
        "job.synthetic_tasks=5",
        "job.synthetic_chain_len=50",
        "experiment.seed=7",
    )
    job = JB.build_job(cfg)
    seeds = [job.tasks[f"syn_{i:04d}"].params["seed"] for i in range(5)]
    assert seeds == [7 * 1_000_003 + i for i in range(5)]
    assert all(job.tasks[f"syn_{i:04d}"].work_units == pytest.approx(0.05) for i in range(5))
    summary = JB.execute_inprocess(job)
    assert summary["digest"] == xor_digests([hash_chain(s, 50) for s in seeds])
    assert not any(t.stage == 2 for t in job.tasks.values())


def test_synthetic_job_needs_a_task() -> None:
    with pytest.raises(ValueError, match="at least one"):
        JB.build_synthetic_job(0, 10, 1)


# ------------------------------------------------------------------ kernel outputs are valid


@pytest.mark.parametrize("seed", range(6))
def test_kernel_json_results_pass_validators(seed: int) -> None:
    rng = np.random.default_rng(seed)
    strip = rng.integers(
        0, 256, size=(int(rng.integers(1, 40)), int(rng.integers(1, 60))), dtype=np.uint8
    )
    out = base.execute("row_stats", {"edge_threshold": int(rng.integers(0, 256))}, strip)
    checked = validate_json_result("row_stats", out.json_result)
    assert checked["pixels"] == strip.size and sum(checked["hist"]) == strip.size
    syn = base.execute("synthetic", {"seed": seed, "chain_len": 10}, None)
    assert validate_json_result("synthetic", syn.json_result)["digest"] == hash_chain(seed, 10)


@pytest.mark.parametrize("threshold", [True, 64.0, np.int64(64), "64", -1, 256])
def test_row_stats_threshold_exact_int(threshold: object) -> None:
    from mdc.tasks.row_stats import row_stats  # noqa: PLC0415

    with pytest.raises(ValidationError):
        row_stats(np.zeros((2, 2), dtype=np.uint8), threshold)  # type: ignore[arg-type]
