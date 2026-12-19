"""Per-device outcome counters; the Beta reputation and failure rate λ arrive in Phase 7.

Phase 5 needs a place to record what happened to each attempt (spec Phase 5
item 1: "record a ``disconnect`` failure in reputation, Phase 7 hooks; for now
a stub"). :class:`Reputation` counts successes and failures by kind per
``worker_id``; the dispatcher already calls it at every outcome, so Phase 7
only has to turn these counts into ``rep`` and ``λ``.

Failure kinds (spec Section 5 ``reputation.weight_*``): ``timeout``,
``disconnect``, ``error``, ``wrong_result``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

FAILURE_KINDS = ("timeout", "disconnect", "error", "wrong_result")


@dataclass
class _Counts:
    successes: int = 0
    failures: dict[str, int] = field(default_factory=lambda: dict.fromkeys(FAILURE_KINDS, 0))


class Reputation:
    """Outcome counters keyed by ``worker_id`` (records survive reconnects)."""

    def __init__(self) -> None:
        self._counts: dict[str, _Counts] = {}

    def _get(self, worker_id: str) -> _Counts:
        return self._counts.setdefault(worker_id, _Counts())

    def record_success(self, worker_id: str) -> None:
        """An accepted result."""
        self._get(worker_id).successes += 1

    def record_failure(self, worker_id: str, kind: str) -> None:
        """A failed attempt of ``kind`` (one of :data:`FAILURE_KINDS`)."""
        if kind not in FAILURE_KINDS:
            raise ValueError(f"unknown failure kind {kind!r}")
        self._get(worker_id).failures[kind] += 1

    def snapshot(self, worker_id: str) -> dict[str, Any]:
        """``{"successes": n, "failures": {kind: n}}`` (zeros for unknown workers)."""
        counts = self._counts.get(worker_id, _Counts())
        return {"successes": counts.successes, "failures": dict(counts.failures)}
