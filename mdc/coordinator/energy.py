"""Energy model, per-job budgets, the energy ledger and measured energy (spec Phase 8).

Volunteers lend their phones; draining a phone's battery for someone else's
job is the fastest way to lose a volunteer. This module lets the coordinator
predict what each attempt costs a device, cap what one job may take from it,
and measure what it really took where the battery reports a current.

**Model** (per device class, ``phone`` or ``laptop``)::

    E_task [J]  = p_compute_w * compute_s + p_tx_w * transfer_s
    capacity_j  = battery_capacity_wh * 3600
    budget_j    = capacity_j * (battery_pct / 100) * (max_job_energy_pct / 100)

The power and capacity constants in ``configs/default.yaml`` are **rough
placeholders**: real phones differ a lot (screen, radio, SoC, battery age).
The team calibrates them from measurements in Phase 12
(``python -m mdc.cli calibrate-energy``) and records the values in
DECISIONS.md. Unknown device classes use the phone constants: a phone has
the smallest battery, so that is the cautious choice.

**Budget.** Fixed once per job, the first time the worker is seen during the
job discharging with a known level (job start for connected workers, first
sight for late joiners). While a worker is charging it has no limit, and a
worker that reports no battery level has none either. The trusted local
worker (the laptop the user is already running) is exempt from budget and
battery floor.

**Ledger** (spec Phase 8 rules). Sending an attempt *commits* its predicted
energy (``energy_committed_j``). When the attempt ends it is *settled*: a
successful attempt is charged the energy computed from measured times, a
failed one (timeout, lost, error, cancelled) its prediction, because the
device probably did some of the work and over-charging keeps the budget
conservative. Each attempt is settled once, so a late result after a timeout
is never charged twice. ``energy_spent_j + energy_committed_j`` is what the
job has taken or will take from the device.

**Measured energy.** Between two consecutive PONG battery samples the device
drew ``|current_ma| / 1000 * voltage_v`` watts; the trapezoid of the two
samples times ``dt`` (the coordinator's clock, capped at
``3 * sample_interval_s`` so a long silence cannot add a huge made-up chunk)
is added to ``energy_measured_j``. Current is capped at 20 A and voltage at
30 V (a lying or broken battery driver cannot inflate the numbers without
bound); intervals with a charging sample are skipped (the charger, not the
battery, powers the device). Samples taken before a job starts form each
worker's ``idle_baseline_w``, which the report records so analysis can
subtract it; the code itself subtracts nothing.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from mdc.common.config import EnergyConfig
from mdc.coordinator.registry import WorkerRecord

SECONDS_PER_HOUR = 3600.0
PERCENT = 100.0
MAX_CURRENT_A = 20.0  # spec Phase 8: cap on a reported current
MAX_VOLTAGE_V = 30.0  # spec Phase 8: cap on a reported voltage
DT_CAP_SAMPLES = 3.0  # dt between samples is capped at this many sample intervals
IDLE_SAMPLES = 256  # bounded memory for pre-job power samples per worker
LEDGER_EPSILON_J = 1e-9  # float slack so "exactly at budget" is still affordable


def _finite_non_negative(value: object) -> float:
    """``value`` if it is a finite number >= 0, else 0 (hostile or broken inputs)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value) if math.isfinite(value) and value > 0 else 0.0


def powers(cfg: EnergyConfig, device_class: str) -> tuple[float, float]:
    """``(p_compute_w, p_tx_w)`` for a device class (unknown classes count as phones)."""
    if device_class == "laptop":
        return cfg.p_compute_w_laptop, cfg.p_tx_w_laptop
    return cfg.p_compute_w_phone, cfg.p_tx_w_phone


def capacity_j(cfg: EnergyConfig, device_class: str) -> float:
    """Full battery energy of a device class in joules (Wh * 3600)."""
    wh = (
        cfg.battery_capacity_wh_laptop
        if device_class == "laptop"
        else cfg.battery_capacity_wh_phone
    )
    return wh * SECONDS_PER_HOUR


def task_energy_j(
    cfg: EnergyConfig, device_class: str, compute_s: float, transfer_s: float
) -> float:
    """``p_compute * compute_s + p_tx * transfer_s``; negative or non-finite times count as 0."""
    p_compute, p_tx = powers(cfg, device_class)
    return p_compute * _finite_non_negative(compute_s) + p_tx * _finite_non_negative(transfer_s)


def budget_for(cfg: EnergyConfig, device_class: str, battery: dict[str, Any]) -> float | None:
    """The job budget for a battery reading; ``None`` means no limit.

    No limit while charging (the charger pays) or when the level is unknown
    (e.g. a desktop without a battery).
    """
    if battery.get("charging") is True:
        return None
    pct = battery.get("pct")
    if pct is None:
        return None
    level = min(PERCENT, _finite_non_negative(pct))
    return capacity_j(cfg, device_class) * (level / PERCENT) * (cfg.max_job_energy_pct / PERCENT)


def sample_power_w(cfg: EnergyConfig, battery: dict[str, Any]) -> float | None:
    """Power drawn from the battery for one sample, or ``None`` if it cannot count.

    ``None`` while charging or when the current is missing or not a finite
    number. The sign of ``current_ma`` is ignored (``abs``); a missing or
    invalid voltage falls back to ``nominal_voltage_v``.
    """
    if battery.get("charging") is True:
        return None
    current = battery.get("current_ma")
    if isinstance(current, bool) or not isinstance(current, (int, float)):
        return None
    if not math.isfinite(current):
        return None
    amps = min(MAX_CURRENT_A, abs(float(current)) / 1000.0)
    voltage = _finite_non_negative(battery.get("voltage_v"))
    if voltage <= 0:
        voltage = cfg.nominal_voltage_v
    return amps * min(MAX_VOLTAGE_V, voltage)


@dataclass
class _Sample:
    """The previous battery sample of a worker (coordinator clock)."""

    t: float
    power_w: float | None


class EnergyModel:
    """Predictions, budgets, the per-attempt ledger and measured energy.

    The money (joules) lives on each :class:`WorkerRecord`
    (``energy_spent_j``, ``energy_committed_j``, ``energy_measured_j``,
    ``budget_j``, ``battery_start``, spec 7.1); this class holds the
    bookkeeping that is not per worker (which attempt committed how much)
    and the previous battery sample per worker.
    """

    def __init__(self, config: EnergyConfig | None = None) -> None:
        self.cfg = config if config is not None else EnergyConfig()
        self.job_active = False
        self._ledger: dict[str, tuple[str, float]] = {}  # attempt_id -> (worker_id, joules)
        self._last: dict[str, _Sample] = {}
        self._idle: dict[str, deque[float]] = {}
        self._measured_samples: dict[str, int] = {}
        self.idle_baseline_w: dict[str, float | None] = {}

    # ---------------------------------------------------------- predictions

    def predict_j(self, device_class: str, compute_s: float, transfer_s: float) -> float:
        """Predicted energy of an attempt on a device of ``device_class``."""
        return task_energy_j(self.cfg, device_class, compute_s, transfer_s)

    def powers(self, device_class: str) -> tuple[float, float]:
        """``(p_compute_w, p_tx_w)`` for ``device_class``."""
        return powers(self.cfg, device_class)

    # ------------------------------------------------------------ job cycle

    def start_job(self, records: Iterable[WorkerRecord]) -> None:
        """Reset per-job accounts, record idle baselines and fix the first budgets."""
        self._ledger.clear()
        self._measured_samples.clear()
        self.idle_baseline_w = {}
        records = list(records)
        for record in records:
            idle = self._idle.get(record.worker_id)
            self.idle_baseline_w[record.worker_id] = sum(idle) / len(idle) if idle else None
            record.energy_spent_j = 0.0
            record.energy_committed_j = 0.0
            record.energy_measured_j = 0.0
            record.budget_j = None
            record.battery_start = None
            record.battery_low_announced = False
            record.budget_announced = False
        self._idle.clear()
        self.job_active = True
        for record in records:
            self.consider(record)

    def end_job(self) -> None:
        """The job is over: later battery samples count as idle again."""
        self.job_active = False

    def consider(self, record: WorkerRecord) -> None:
        """First sight of ``record`` in this job: remember its battery and fix its budget.

        ``battery_start`` is the level at first sight. The budget is fixed the
        first time the worker is seen discharging with a known level, and
        never moves afterwards in this job.
        """
        if not self.job_active:
            return
        if record.battery_start is None and record.battery:
            record.battery_start = record.battery.get("pct")
        if record.trusted or record.budget_j is not None:
            return
        record.budget_j = budget_for(self.cfg, record.device_class, record.battery)

    # ------------------------------------------------------------- budgets

    def headroom_j(self, record: WorkerRecord) -> float:
        """Energy ``record`` may still be given in this job (``inf`` = no limit)."""
        if record.trusted or not self.cfg.enabled:
            return math.inf
        if record.battery.get("charging") is True or record.budget_j is None:
            return math.inf
        return record.budget_j - record.energy_spent_j - record.energy_committed_j

    def affordable(self, record: WorkerRecord, joules: float) -> bool:
        """``spent + committed + joules <= budget`` (always true for exempt workers)."""
        return joules <= self.headroom_j(record) + LEDGER_EPSILON_J

    # -------------------------------------------------------------- ledger

    def commit(self, record: WorkerRecord, attempt_id: str, joules: float) -> None:
        """An attempt was sent: reserve its predicted energy."""
        amount = _finite_non_negative(joules)
        self._ledger[attempt_id] = (record.worker_id, amount)
        record.energy_committed_j += amount

    def settle(self, record: WorkerRecord | None, attempt_id: str, joules: float) -> bool:
        """An attempt ended: release its commitment and charge ``joules``.

        Returns False (and changes nothing) for an attempt that is unknown or
        already settled, so no attempt is ever charged twice.
        """
        entry = self._ledger.pop(attempt_id, None)
        if entry is None:
            return False
        _, committed = entry
        if record is not None:
            record.energy_committed_j = max(0.0, record.energy_committed_j - committed)
            record.energy_spent_j += _finite_non_negative(joules)
        return True

    def committed_j(self, attempt_id: str) -> float | None:
        """The predicted energy an open attempt committed (``None`` if settled)."""
        entry = self._ledger.get(attempt_id)
        return entry[1] if entry is not None else None

    # ---------------------------------------------------------- measurement

    def on_battery(self, record: WorkerRecord, battery: dict[str, Any], now: float) -> float:
        """Integrate one PONG battery sample; return the joules added (0 if none)."""
        power = sample_power_w(self.cfg, battery)
        previous = self._last.get(record.worker_id)
        self._last[record.worker_id] = _Sample(now, power)
        if previous is None or previous.power_w is None or power is None:
            return 0.0
        dt = now - previous.t
        if not math.isfinite(dt) or dt <= 0:
            return 0.0
        dt = min(dt, DT_CAP_SAMPLES * self.cfg.sample_interval_s)
        mean_w = (previous.power_w + power) / 2.0
        if not self.job_active:
            self._idle.setdefault(record.worker_id, deque(maxlen=IDLE_SAMPLES)).append(mean_w)
            return 0.0
        joules = mean_w * dt
        record.energy_measured_j += joules
        self._measured_samples[record.worker_id] = (
            self._measured_samples.get(record.worker_id, 0) + 1
        )
        return joules

    def measured_j(self, record: WorkerRecord) -> float | None:
        """Measured energy in this job, or ``None`` if no sample could be used."""
        if self._measured_samples.get(record.worker_id, 0) == 0:
            return None
        return record.energy_measured_j
