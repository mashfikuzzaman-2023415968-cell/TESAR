"""Trust history: what the coordinator remembers about its devices after a restart.

``state_dir/trust.json`` (0600, written atomically) holds per enrolled ``worker_id``:

* the evidence behind its reputation and failure rate (:meth:`Reputation.export`);
* its strikes and, if it was caught, when it was quarantined;
* its reputation after each of its last :data:`MAX_POINTS` jobs (dashboard).

It is saved after every job, at every strike and at shutdown. Devices that are no longer enrolled
are dropped, so revoking and enrolling again gives a clean slate under a new ``worker_id``.

**What is not remembered, on purpose:** how many results were already checked. After a restart the
first ``probation_tasks`` results of every device are verified again, and its agreement with another
device counts for nothing until re-earned. A good past saves copies, never the first checks.

**A damaged file stops the coordinator** (:class:`TrustError`). Starting without it would silently
let a quarantined device back in.

While a coordinator runs it holds ``trust.json.lock``. ``mdc.cli forget`` needs the same lock, so it
cannot be overwritten by a running coordinator; a second coordinator on the same state directory
reads the history but does not save.
"""

from __future__ import annotations

import json
import logging
import math
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mdc.common.safe_names import is_valid_id
from mdc.common.statedir import read_private_file, write_private_file
from mdc.coordinator.enrollment import MAX_DEVICES, DeviceRegistry, file_lock
from mdc.coordinator.job import Job
from mdc.coordinator.registry import Registry, WorkerState
from mdc.coordinator.reputation import FAILURE_KINDS, Reputation

log = logging.getLogger(__name__)

TRUST_FILE = "trust.json"
TRUST_VERSION = 1
MAX_POINTS = 30
_EVIDENCE = frozenset({"s", "f", "successes", "failures", "attempts", "fail_fraction", "attempt_s"})
_ENTRY = frozenset({"evidence", "strikes", "quarantined_at", "points"})


class TrustError(ValueError):
    """The trust history cannot be used (damaged, unreadable or in use)."""


@dataclass
class Past:
    """What is remembered about one device."""

    evidence: dict[str, Any]
    strikes: int = 0
    quarantined_at: str | None = None
    points: list[tuple[str, float]] = field(default_factory=list)  # (when, rep) after a job


def _number(value: object, low: float, high: float = math.inf) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and low <= value <= high
    )


def _count(value: object) -> bool:
    return type(value) is int and value >= 0


def _time(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def _evidence_ok(e: object) -> bool:
    if not isinstance(e, dict) or set(e) != _EVIDENCE:
        return False
    failures, p, t = e["failures"], e["fail_fraction"], e["attempt_s"]
    return (
        _number(e["s"], 0)
        and _number(e["f"], 0)
        and e["s"] + e["f"] > 0
        and _count(e["successes"])
        and _count(e["attempts"])
        and isinstance(failures, dict)
        and set(failures) == set(FAILURE_KINDS)
        and all(_count(n) for n in failures.values())
        and ((p is None and t is None) or (_number(p, 0, 1) and _number(t, 0)))
    )


def _point(value: object) -> bool:
    match value:
        case [when, rep]:
            return _time(when) and _number(rep, 0, 1)
    return False


def _parse_entry(entry: object) -> Past:
    if not isinstance(entry, dict) or set(entry) != _ENTRY:
        raise TrustError("malformed device entry")
    points, since = entry["points"], entry["quarantined_at"]
    if not (
        _evidence_ok(entry["evidence"])
        and _count(entry["strikes"])
        and (since is None or _time(since))
        and isinstance(points, list)
        and len(points) <= MAX_POINTS
        and all(_point(q) for q in points)
    ):
        raise TrustError("invalid value in a device entry")
    return Past(entry["evidence"], entry["strikes"], since, [(q[0], float(q[1])) for q in points])


def read_trust(path: Path) -> dict[str, Past]:
    """Strictly parse the file; a missing one means nothing is remembered."""
    try:
        data = json.loads(read_private_file(path))
        if not isinstance(data, dict) or data.get("v") != TRUST_VERSION:
            raise TrustError("unsupported format version")
        devices = data.get("devices")
        if not isinstance(devices, dict) or len(devices) > MAX_DEVICES:
            raise TrustError(f"'devices' must hold at most {MAX_DEVICES} entries")
        if not all(is_valid_id(wid) for wid in devices):
            raise TrustError("invalid worker_id")
        return {wid: _parse_entry(entry) for wid, entry in devices.items()}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as exc:
        raise TrustError(
            f"trust history {path} cannot be used: {exc}. Repair it, or delete it to forget "
            "every device, including quarantined ones."
        ) from None


def _dump(past: dict[str, Past]) -> str:
    entries = {
        wid: {
            "evidence": p.evidence,
            "strikes": p.strikes,
            "quarantined_at": p.quarantined_at,
            "points": p.points,
        }
        for wid, p in past.items()
    }
    return json.dumps({"v": TRUST_VERSION, "devices": entries}, allow_nan=False) + "\n"


def _lock(state_dir: Path) -> AbstractContextManager[None]:
    return file_lock(state_dir / f"{TRUST_FILE}.lock", wait=False)


def forget(devices: DeviceRegistry, name: str) -> bool:
    """Erase what is remembered about the enrolled device ``name``; False if there was nothing."""
    device = devices.find_active(name)
    if device is None:
        raise TrustError(f"no active device named {name!r}")
    path = devices.state_dir / TRUST_FILE
    try:
        with _lock(devices.state_dir):
            past = read_trust(path)
            if past.pop(device.worker_id, None) is None:
                return False
            write_private_file(path, _dump(past))
            return True
    except BlockingIOError:
        raise TrustError(
            "a coordinator is running and would write it back; stop it first"
        ) from None


class TrustHistory:
    """Loads the history into the live models at start and saves them back."""

    def __init__(self, devices: DeviceRegistry, reputation: Reputation, registry: Registry) -> None:
        """Read the file and restore every remembered device. Raises :class:`TrustError`."""
        self.path = devices.state_dir / TRUST_FILE
        self.devices = devices
        self.reputation = reputation
        self.registry = registry
        self.revision = 0  # changes with every save (the dashboard sends the history only then)
        self.past = read_trust(self.path)
        self._held: AbstractContextManager[None] | None = None
        self._writer: ThreadPoolExecutor | None = None
        self._drop_unknown()
        for wid, past in self.past.items():
            reputation.restore(wid, past.evidence)
            registry.remember(wid, past.strikes, past.quarantined_at is not None)

    def _drop_unknown(self) -> None:
        enrolled = {d.worker_id for d in self.devices.devices() if not d.revoked}
        self.past = {wid: p for wid, p in self.past.items() if wid in enrolled}

    def open(self) -> None:
        """Take the lock; from now on :meth:`save` writes."""
        held = _lock(self.path.parent)
        try:
            held.__enter__()
        except BlockingIOError:
            log.warning("another coordinator uses %s; trust history is not saved", self.path.parent)
            return
        self._held = held
        self._writer = ThreadPoolExecutor(1, "trust")  # one thread: writes keep their order

    def save(self, job: Job | None = None) -> None:
        """Collect the live values now and write them in the background.

        With ``job`` (just ended), every device that worked on it gets a new point.
        """
        now = datetime.now(UTC).isoformat(timespec="seconds")
        worked = {a.worker_id for a in job.attempts.values()} if job is not None else set()
        for record in self.registry:
            if record.trusted:
                continue  # the local worker has a new identity at every start
            wid = record.worker_id
            evidence = self.reputation.export(wid)
            past = self.past.setdefault(wid, Past(evidence))
            past.evidence, past.strikes = evidence, record.strikes
            if record.state is WorkerState.QUARANTINED and past.quarantined_at is None:
                past.quarantined_at = now
            if wid in worked:
                past.points.append((now, round(self.reputation.rep(wid), 4)))
                del past.points[:-MAX_POINTS]
        self._drop_unknown()
        self.revision += 1
        if self._writer is not None:
            self._writer.submit(self._write, _dump(self.past))

    def _write(self, text: str) -> None:
        try:
            write_private_file(self.path, text)
        except OSError as exc:
            log.warning("could not save the trust history: %s", exc)

    def view(self) -> list[dict[str, Any]]:
        """What the dashboard shows, as of the last save (never secrets)."""
        names = {d.worker_id: d.name for d in self.devices.devices()}
        return [
            {
                "id": wid,
                "name": names.get(wid, wid),
                "rep": round(self.reputation.rep(wid), 4),
                "successes": p.evidence["successes"],
                "wrong": p.evidence["failures"]["wrong_result"],
                "failed": sum(n for k, n in p.evidence["failures"].items() if k != "wrong_result"),
                "strikes": p.strikes,
                "quarantined_at": p.quarantined_at,
                "points": [list(point) for point in p.points],
            }
            for wid, p in self.past.items()
        ]

    def close(self) -> None:
        """Save, wait for the file and release the lock (blocks briefly)."""
        if self._writer is None or self._held is None:
            return
        self.save()
        self._writer.shutdown()
        self._held.__exit__(None, None, None)
        self._writer = self._held = None
