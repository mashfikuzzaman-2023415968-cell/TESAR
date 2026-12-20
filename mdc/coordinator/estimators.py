"""The coordinator's live models of its workers, shared by every component.

One :class:`Estimators` exists per coordinator run. The server and the
dispatcher feed it (RTT samples, probes, transfers, outcomes), the scheduler
and policies read it, and the report summarizes it. Phase 7 added the Beta
reputation and failure rate λ; Phase 8 added the energy model (predictions,
budgets, the ledger and measured energy).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from mdc.common.config import Config
from mdc.coordinator.energy import EnergyModel
from mdc.coordinator.netestimator import NetEstimator
from mdc.coordinator.policies.base import predict_energy_j
from mdc.coordinator.reputation import Reputation

if TYPE_CHECKING:
    from mdc.coordinator.job import Job
    from mdc.coordinator.registry import WorkerRecord


@dataclass
class Estimators:
    """Network (Phase 6), reputation/λ (Phase 7) and energy (Phase 8) models."""

    netest: NetEstimator
    reputation: Reputation
    energy: EnergyModel

    @classmethod
    def from_config(cls, config: Config) -> Estimators:
        """Fresh models with the configured parameters."""
        return cls(
            NetEstimator(config.netest),
            Reputation(config.reputation),
            EnergyModel(config.energy),
        )

    def chunk_energy_j(
        self, job: Job, task_ids: list[str] | tuple[str, ...], record: WorkerRecord
    ) -> float:
        """Predicted energy of a chunk on ``record``: compute + transfer, no queue wait.

        The one place that combines the network estimates with the energy model;
        the dispatcher (ledger commit) and the scheduler (feasibility checks) both
        use it, so they can never disagree about what a chunk costs.
        """
        return predict_energy_j(
            job,
            task_ids,
            record.ms_per_unit,
            self.netest.rtt(record.worker_id),
            self.netest.bw(record.worker_id),
            self.netest.compression_table(),
            self.energy.powers(record.device_class),
        )
