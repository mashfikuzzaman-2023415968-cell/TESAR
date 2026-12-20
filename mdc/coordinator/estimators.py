"""The coordinator's live models of its workers, shared by every component.

One :class:`Estimators` exists per coordinator run. The server and the
dispatcher feed it (RTT samples, probes, transfers, outcomes), the scheduler
and policies read it, and the report summarizes it. Phase 7 turns the
reputation counters into scores and λ; Phase 8 adds the energy model.
"""

from __future__ import annotations

from dataclasses import dataclass

from mdc.common.config import Config
from mdc.coordinator.netestimator import NetEstimator
from mdc.coordinator.reputation import Reputation


@dataclass
class Estimators:
    """Network (Phase 6) and reputation (Phase 5 counters, Phase 7 scores) models."""

    netest: NetEstimator
    reputation: Reputation

    @classmethod
    def from_config(cls, config: Config) -> Estimators:
        """Fresh models with the configured parameters."""
        return cls(NetEstimator(config.netest), Reputation())
