"""Scheduling policy registry.

``make_policy(config)`` returns a fresh policy instance for
``config.scheduler.policy``: ``local`` and ``round_robin`` (the baselines),
``fastest`` (Phase 6, adaptive chunking), ``most_reliable`` and ``tesar``
(Phase 9, the speedup-reliability trade-off). Config validation accepts
exactly these five names; a name missing from the registry raises
:class:`UnknownPolicyError` (the coordinator exits with status 2 and lists the
available policies, never silently substituting another one, spec Section 5).
"""

from __future__ import annotations

from mdc.common.config import Config
from mdc.coordinator.policies.base import Policy, PolicyFactory
from mdc.coordinator.policies.fastest import FastestPolicy
from mdc.coordinator.policies.local_only import LocalOnlyPolicy
from mdc.coordinator.policies.most_reliable import MostReliablePolicy
from mdc.coordinator.policies.round_robin import RoundRobinPolicy
from mdc.coordinator.policies.tesar import TesarPolicy

POLICIES: dict[str, PolicyFactory] = {
    "fastest": FastestPolicy,
    "local": LocalOnlyPolicy,
    "most_reliable": MostReliablePolicy,
    "round_robin": RoundRobinPolicy,
    "tesar": TesarPolicy,
}


class UnknownPolicyError(ValueError):
    """The configured policy does not exist (yet)."""


def make_policy(config: Config) -> Policy:
    """Instantiate the configured policy."""
    name = config.scheduler.policy
    factory = POLICIES.get(name)
    if factory is None:
        raise UnknownPolicyError(
            f"scheduling policy {name!r} is not available yet; choose one of {sorted(POLICIES)}"
        )
    return factory(config)
