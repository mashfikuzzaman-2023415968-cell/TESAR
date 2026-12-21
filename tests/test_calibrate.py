"""Energy calibration (Phase 12): exact two-variable NNLS per device class, sample selection
from ``report.json`` files, the printout, and that configuration is never changed."""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

import pytest

from mdc import calibrate as K
from mdc.cli import main as cli_main


def _worker(
    cls: str,
    compute: float,
    transfer: float,
    measured: float | None,
    idle: float | None = 0.0,
    **extra: Any,
) -> dict[str, Any]:
    return {
        "device_class": cls,
        "compute_s": compute,
        "transfer_s": transfer,
        "energy_meas_j": measured,
        "idle_baseline_w": idle,
        "trusted": False,
        "charging": False,
        **extra,
    }


def _report(path: Path, makespan: float, workers: dict[str, dict[str, Any]]) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    out = path / "report.json"
    out.write_text(json.dumps({"makespan_s": makespan, "per_worker": workers}))
    return out


# ------------------------------------------------------------------ the fit


def test_exact_coefficients_are_recovered() -> None:
    rows = [(c, t, 2.5 * c + 1.25 * t) for c, t in [(1, 0.5), (3, 1), (2, 4), (5, 2)]]
    a, b = K.nnls2(rows)
    assert a == pytest.approx(2.5) and b == pytest.approx(1.25)


def test_noisy_fit_is_close() -> None:
    rng = random.Random(7)  # noqa: S311 - reproducible test data, not security
    rows = []
    for _ in range(40):
        c, t = rng.uniform(1, 20), rng.uniform(0.5, 10)
        rows.append((c, t, 3.0 * c + 0.8 * t + rng.gauss(0, 0.2)))
    a, b = K.nnls2(rows)
    assert a == pytest.approx(3.0, abs=0.05) and b == pytest.approx(0.8, abs=0.1)


def test_negative_coefficient_is_clamped_to_the_best_face() -> None:
    # Unconstrained least squares gives b < 0 here; NNLS must return b = 0 and refit a.
    rows = [(1.0, 1.0, 1.0), (2.0, 1.0, 3.0), (3.0, 1.0, 5.0), (4.0, 3.0, 5.0)]
    a, b = K.nnls2(rows)
    assert b == 0.0 and a > 0
    xs, ys = [r[0] for r in rows], [r[2] for r in rows]
    assert a == pytest.approx(
        sum(x * y for x, y in zip(xs, ys, strict=True)) / sum(x * x for x in xs)
    )


def test_brute_force_agrees_with_nnls() -> None:
    # Over a fine grid of non-negative pairs, nothing beats the NNLS answer.
    rng = random.Random(3)  # noqa: S311 - reproducible test data, not security
    rows = [(rng.uniform(0, 5), rng.uniform(0, 5), rng.uniform(-2, 10)) for _ in range(6)]
    a, b = K.nnls2(rows)
    best = K._sse(rows, a, b)
    grid = [i * 0.05 for i in range(81)]
    assert all(K._sse(rows, x, y) >= best - 1e-9 for x in grid for y in grid)


def test_collinear_columns_do_not_crash() -> None:
    rows = [(1.0, 2.0, 3.0), (2.0, 4.0, 6.0), (3.0, 6.0, 9.0)]
    a, b = K.nnls2(rows)
    assert a >= 0 and b >= 0
    assert K._sse(rows, a, b) == pytest.approx(0.0, abs=1e-9)


def test_all_zero_inputs_give_zero() -> None:
    assert K.nnls2([(0.0, 0.0, 5.0), (0.0, 0.0, 1.0)]) == (0.0, 0.0)


def test_a_class_needs_two_samples() -> None:
    fits = K.fit_classes(
        [
            K.Sample("phone", 1, 1, 3, "a"),
            K.Sample("laptop", 1, 1, 3, "b"),
            K.Sample("laptop", 2, 1, 5, "c"),
        ]
    )
    by_cls = {f.device_class: f for f in fits}
    assert by_cls["phone"].p_compute_w is None and "not enough samples" in by_cls["phone"].note
    assert by_cls["laptop"].p_compute_w == pytest.approx(2.0)
    assert by_cls["laptop"].p_tx_w == pytest.approx(1.0)
    assert [f.device_class for f in fits] == ["laptop", "phone"]


# ------------------------------------------------------------------ samples from reports


def test_idle_energy_is_subtracted(tmp_path: Path) -> None:
    _report(tmp_path / "r1", 10.0, {"p": _worker("phone", 2.0, 1.0, 25.0, idle=0.5)})
    got = K.collect(tmp_path)
    assert got.samples[0].target_j == pytest.approx(25.0 - 0.5 * 10.0)


def test_unusable_workers_are_skipped_and_counted(tmp_path: Path) -> None:
    _report(
        tmp_path / "run",
        5.0,
        {
            "ok": _worker("phone", 1, 1, 4.0),
            "nomeas": _worker("phone", 1, 1, None),
            "plugged": _worker("phone", 1, 1, 4.0, charging=True),
            "local": _worker("laptop", 1, 1, 4.0, trusted=True),
            "broken": _worker("phone", "x", 1, 4.0),  # type: ignore[arg-type]
            "noidle": _worker("phone", 2, 1, 6.0, idle=None),
            "bad": "nonsense",
        },
    )
    got = K.collect(tmp_path)
    assert [s.source.rsplit(": ", 1)[1] for s in got.samples] == ["ok", "noidle"]
    assert got.skipped == {
        "no measured energy": 1,
        "charging": 1,
        "trusted local worker": 1,
        "missing compute_s/transfer_s/device_class": 1,
        "malformed worker entry": 1,
    }
    assert got.no_idle == 1


def test_reports_are_found_recursively_and_bad_files_counted(tmp_path: Path) -> None:
    _report(tmp_path / "a" / "rep1", 1.0, {"w": _worker("phone", 1, 1, 3.0)})
    _report(tmp_path / "b", 1.0, {"w": _worker("phone", 2, 1, 5.0)})
    (tmp_path / "c").mkdir()
    (tmp_path / "c" / "report.json").write_text("{not json")
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "report.json").write_text("[1, 2]")
    _report(tmp_path / "e", 1.0, {}).write_text(json.dumps({"per_worker": {}}))
    got = K.collect(tmp_path)
    assert got.reports == 3 and len(got.samples) == 2
    assert got.skipped["unreadable report"] == 2
    assert got.skipped["report without makespan_s/per_worker"] == 1
    assert K.find_reports(tmp_path / "b" / "report.json") == [tmp_path / "b" / "report.json"]


# ------------------------------------------------------------------ output and CLI


def test_report_shows_suggestion_next_to_current_value(tmp_path: Path) -> None:
    for i, (c, t) in enumerate([(1, 1), (2, 1), (3, 2)]):
        _report(tmp_path / f"r{i}", 1.0, {"w": _worker("phone", c, t, 4.0 * c + 1.5 * t)})
    text = K.calibrate(tmp_path, {"energy.p_compute_w_phone": 2.0, "energy.p_tx_w_phone": 1.2})
    assert "energy.p_compute_w_phone: suggested 4.000 (current 2)" in text
    assert "energy.p_tx_w_phone: suggested 1.500 (current 1.2)" in text
    assert "RMS residual: 0.000 J" in text
    assert "Suggestions only: nothing was changed" in text


def test_report_without_samples_explains_why(tmp_path: Path) -> None:
    text = K.calibrate(tmp_path, {})
    assert "0 usable sample(s)" in text and "No usable samples" in text


def test_cli_prints_suggestions_and_never_edits_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "cfg.yaml"
    config.write_text(
        f"security:\n  state_dir: {tmp_path / 'state'}\nenergy:\n  p_compute_w_phone: 2.0\n"
    )
    before = config.read_bytes()
    runs = tmp_path / "runs"
    for i, (c, t) in enumerate([(1, 1), (2, 1), (3, 2)]):
        _report(runs / f"r{i}", 1.0, {"w": _worker("phone", c, t, 3.0 * c + 1.0 * t)})
    assert cli_main(["calibrate-energy", "--runs", str(runs), "--config", str(config)]) == 0
    out = capsys.readouterr().out
    assert "energy.p_compute_w_phone: suggested 3.000 (current 2)" in out
    assert config.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["cfg.yaml", "runs"]  # nothing written


def test_cli_missing_runs_dir(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli_main(
        [
            "calibrate-energy",
            "--runs",
            str(tmp_path / "nope"),
            "--set",
            f"security.state_dir={tmp_path}",
        ]
    )
    assert rc == 1
    assert "does not exist" in capsys.readouterr().err
