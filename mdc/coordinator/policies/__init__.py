"""Scheduling policy registry.

``make_policy(config)`` returns a fresh policy instance for
``config.scheduler.policy``. Available now: ``local`` and ``round_robin``
(the baselines) and ``fastest`` (Phase 6, adaptive chunking); ``most_reliable``
and ``tesar`` arrive in Phase 9. Config validation accepts all five names (so the default
config, which says ``tesar``, always loads), but asking for one that is not
implemented yet raises :class:`UnknownPolicyError`: the coordinator then exits
with status 2 and lists the available policies, never silently substituting
another one (spec Section 5).
"""

from __future__ import annotations

from mdc.common.config import Config
from mdc.coordinator.policies.base import Policy, PolicyFactory
from mdc.coordinator.policies.fastest import FastestPolicy
from mdc.coordinator.policies.local_only import LocalOnlyPolicy
from mdc.coordinator.policies.round_robin import RoundRobinPolicy

POLICIES: dict[str, PolicyFactory] = {
    "fastest": FastestPolicy,
    "local": LocalOnlyPolicy,
    "round_robin": RoundRobinPolicy,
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
