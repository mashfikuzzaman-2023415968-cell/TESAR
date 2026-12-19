"""Tests for the compute commands of ``python -m mdc.cli`` (reference, compare, bench)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from mdc import cli
from mdc.coordinator.job_builder import load_image
from mdc.tasks.image_pipeline import reference


@pytest.fixture
def image(tmp_path: Path) -> Path:
    data = np.random.default_rng(4).integers(0, 256, size=(37, 45), dtype=np.uint8)
    path = tmp_path / "in.png"
    Image.fromarray(data).save(path)
    return path


def test_reference_command(image: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "ref.png"
    assert (
        cli.main(
            ["reference", "--image", str(image), "--r", "1", "--iters", "3", "--out", str(out)]
        )
        == 0
    )
    assert "written to" in capsys.readouterr().out
    np.testing.assert_array_equal(load_image(out), reference(load_image(image), 1, 3))


def test_reference_command_enforces_limits(
    image: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        cli.main(["reference", "--image", str(image), "--r", "9", "--out", str(tmp_path / "x.png")])
        == 1
    )
    assert "radius" in capsys.readouterr().err
    assert (
        cli.main(
            [
                "reference",
                "--image",
                str(tmp_path / "missing.png"),
                "--out",
                str(tmp_path / "x.png"),
            ]
        )
        == 1
    )


def test_compare_command(image: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["compare", str(image), str(image)]) == 0
    assert capsys.readouterr().out.strip() == "identical"
    data = load_image(image)
    data[0, :3] ^= 1
    Image.fromarray(data).save(tmp_path / "changed.png")
    assert cli.main(["compare", str(image), str(tmp_path / "changed.png")]) == 1
    assert capsys.readouterr().out.startswith("3 differing pixels")
    Image.fromarray(np.zeros((5, 5), dtype=np.uint8)).save(tmp_path / "small.png")
    assert cli.main(["compare", str(image), str(tmp_path / "small.png")]) == 1
    assert "different shapes" in capsys.readouterr().out


def test_bench_command(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["bench", "--runs", "1"]) == 0
    value = float(capsys.readouterr().out.split()[0])
    assert value > 0


# ------------------------------------------------------------------ pinned reference hash


def test_check_hash_match(capsys: pytest.CaptureFixture[str]) -> None:
    from mdc.tasks.image_pipeline import REFERENCE_CHECK_SHA256  # noqa: PLC0415

    assert cli.main(["reference", "--check-hash"]) == 0
    assert capsys.readouterr().out.strip() == f"MATCH {REFERENCE_CHECK_SHA256}"


def test_check_hash_mismatch(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from mdc.tasks import image_pipeline  # noqa: PLC0415

    monkeypatch.setattr(image_pipeline, "REFERENCE_CHECK_SHA256", "0" * 64)
    assert cli.main(["reference", "--check-hash"]) == 1
    out = capsys.readouterr().out
    assert out.startswith("MISMATCH expected " + "0" * 64)


def test_check_hash_does_not_load_config(monkeypatch: pytest.MonkeyPatch) -> None:
    from mdc.common import config  # noqa: PLC0415

    def boom(*_a: object, **_k: object) -> None:
        raise AssertionError("config must not be loaded")

    monkeypatch.setattr(config, "load_config", boom)
    assert cli.main(["reference", "--check-hash"]) == 0


def test_check_hash_and_bench_run_without_coordinator_packages(repo_root: Path) -> None:
    """A phone has only numpy: block PyYAML, Pillow and cryptography and run both commands."""
    import subprocess  # noqa: PLC0415
    import sys  # noqa: PLC0415

    from tests.helpers.procs import child_env  # noqa: PLC0415

    code = (
        "import sys\n"
        "for name in ('yaml', 'PIL', 'cryptography'):\n"
        "    sys.modules[name] = None\n"
        "from mdc import cli\n"
        "assert cli.main(['reference', '--check-hash']) == 0\n"
        "assert cli.main(['bench', '--runs', '1']) == 0\n"
        "assert 'yaml' not in sys.modules or sys.modules['yaml'] is None\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=repo_root,
        env=child_env(),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith("MATCH ")
    assert "ms per work unit" in proc.stdout


def test_reference_without_image_or_check_hash(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["reference", "--out", "x.png"]) == 2
    assert "--check-hash" in capsys.readouterr().err


def test_bad_parameter_is_one_line_error(
    image: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["reference", "--image", str(image), "--r", "1", "--iters", "0"]
    assert cli.main([*args, "--out", str(tmp_path / "x.png")]) == 1
    err = capsys.readouterr().err
    assert err.startswith("error: ") and "Traceback" not in err and err.count("\n") == 1


def test_reference_respects_configured_limits(
    image: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["reference", "--image", str(image), "--r", "3", "--out", str(tmp_path / "x.png")]
    assert cli.main([*args, "--set", "security.max_task_params.blur_radius=2"]) == 1
    assert "radius" in capsys.readouterr().err
    assert cli.main(args) == 0  # default limit 5 allows r=3
