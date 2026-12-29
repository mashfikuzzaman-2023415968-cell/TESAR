"""What the dashboard needs from the coordinator, and the real implementation (P11.3).

``web.py`` talks to the coordinator only through the :class:`Backend`
protocol, so the HTTP layer can be tested against a fake
(``tests/helpers/dashboard.py``) and the coordinator knows nothing about HTTP.

:class:`CoordinatorBackend` builds the state schema of spec P11.3 from the
live objects (job DAG, registry, estimators, verifier, event log). Building it
only reads coordinator state; it runs on the event loop and never blocks
(image files are read in a thread).

Tile codes: ``p`` pending, ``r`` running, ``d`` done, ``y`` verifying, ``v``
verified, ``w`` wrong (caught: shown for :data:`WRONG_FLASH_S` after the
verifier repaired it), ``i`` invalidated. A tile is ``[code, colour index,
verified (0/1), attempts]``; the attempt count is an addition for the tooltip
(DECISIONS.md, Phase 11).
"""

from __future__ import annotations

import asyncio
import io
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from mdc import __version__
from mdc.coordinator.job import TaskStatus
from mdc.coordinator.registry import WorkerState

if TYPE_CHECKING:
    from mdc.coordinator.coordinator import Coordinator
    from mdc.coordinator.job import Job, TaskNode

IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg"})
MAX_IMAGE_SIDE = 8192
WRONG_FLASH_S = 1.0
STATE_EVENTS = 50
FINGERPRINT_SHORT = 16
KIB = 1024.0
ATTEMPT_STATUSES = ("ok", "timeout", "lost", "error", "late")


class JobRunningError(RuntimeError):
    """A job is already running (409)."""


class Backend(Protocol):
    """The coordinator as the dashboard sees it (spec P11.3's eight methods, plus
    ``subscribe``/``unsubscribe`` for the push loop; DECISIONS.md)."""

    def state(self) -> dict[str, Any]:
        """The full state (``/api/state`` and the websocket snapshot), without ``csrf``."""

    def state_update(self) -> dict[str, Any]:
        """The compact push: job, workers, metrics, tiles_changed (+ grid/tiles on a new job)."""

    async def images(self) -> list[dict[str, Any]]:
        """``[{"name", "width", "height"}]`` of the selectable images."""

    async def start_job(self, params: dict[str, Any]) -> None:
        """Start a job with validated params; raises :class:`JobRunningError`."""

    async def control(self, worker_id: str, action: str, value: float | None) -> bool:
        """Send a demo control; False if the worker is not connected."""

    async def output_png(self) -> bytes | None:
        """The latest output image."""

    async def input_png(self) -> bytes | None:
        """The current/last job's input image."""

    async def report(self) -> dict[str, Any] | None:
        """The latest ``report.json``."""

    def subscribe(self, callback: Callable[[dict[str, Any]], None]) -> None:
        """Call ``callback(event)`` for every new event (any thread)."""

    def unsubscribe(self, callback: Callable[[dict[str, Any]], None]) -> None:
        """Stop calling ``callback``."""


def tile_code(task: TaskNode, running: bool, wrong_until: float, now: float) -> str:
    """The tile code of one stage-1 task (see module docstring)."""
    if now < wrong_until:
        return "w"
    status = task.status
    if status == TaskStatus.INVALIDATED:
        return "i"
    if status == TaskStatus.VERIFYING:
        return "y"
    if status == TaskStatus.DONE:
        return "v" if task.verified else "d"
    return "r" if running else "p"


def image_size(path: Path) -> tuple[int, int] | None:
    """(width, height) of an image file, or None if it is unreadable or too big (S.9.8)."""
    from PIL import Image  # coordinator-only dependency; imported lazily  # noqa: PLC0415

    from mdc.coordinator import job_builder  # sets Image.MAX_IMAGE_PIXELS  # noqa: F401, PLC0415

    try:
        with Image.open(path) as img:
            width, height = img.size
    except (OSError, SyntaxError, Image.DecompressionBombError):
        return None
    if width > MAX_IMAGE_SIDE or height > MAX_IMAGE_SIDE:
        return None
    return int(width), int(height)


def list_images(images_dir: Path) -> list[dict[str, Any]]:
    """Selectable images: files directly in ``images_dir`` with an allowed suffix (S.9.7)."""
    root = images_dir.resolve()
    out: list[dict[str, Any]] = []
    if not root.is_dir():
        return out
    for path in sorted(root.iterdir()):
        resolved = path.resolve()
        if resolved.parent != root or resolved.suffix.lower() not in IMAGE_SUFFIXES:
            continue
        if not resolved.is_file():
            continue
        size = image_size(resolved)
        if size is not None:
            out.append({"name": path.name, "width": size[0], "height": size[1]})
    return out


def resolve_image(images_dir: Path, name: str) -> Path | None:
    """The path of image ``name`` if it is a selectable image, else None (S.9.7)."""
    root = images_dir.resolve()
    if not name or "/" in name or "\\" in name or name in {".", ".."}:
        return None
    candidate = (root / name).resolve()
    if candidate.parent != root or candidate.suffix.lower() not in IMAGE_SUFFIXES:
        return None
    return candidate if candidate.is_file() else None


def encode_png(array: Any) -> bytes:
    """PNG bytes of a 2-D uint8 array (blocking; run in a thread)."""
    from PIL import Image  # noqa: PLC0415

    buf = io.BytesIO()
    Image.fromarray(array).save(buf, format="PNG")
    return buf.getvalue()


class CoordinatorBackend:
    """:class:`Backend` for the real :class:`~mdc.coordinator.coordinator.Coordinator`.

    Args:
        coord: a started coordinator.
        images_dir: directory of selectable images (``data/images``).
        name: coordinator name shown in the app bar.
    """

    def __init__(self, coord: Coordinator, images_dir: Path, name: str = "coordinator") -> None:
        self.coord = coord
        self.images_dir = images_dir
        self.name = name
        self._colors: dict[str, int] = {}
        self._wrong_until: dict[str, float] = {}
        self._last_tiles: list[list[Any]] = []
        self._last_job_id: str | None = None
        self._last_trust = -1
        self._images: list[dict[str, Any]] | None = None
        self._input_png: tuple[str, bytes] | None = None
        coord.events.subscribe(self._on_event)

    # -------------------------------------------------------------- events

    def _on_event(self, event: dict[str, Any]) -> None:
        # A tile the verifier caught and repaired flashes as "wrong" for a moment.
        if event.get("type") == "task_invalidated" and event.get("cause") == "repaired":
            self._wrong_until[str(event.get("task_id"))] = time.monotonic() + WRONG_FLASH_S

    # -------------------------------------------------------------- pieces

    def _color(self, worker_id: str | None) -> int:
        if worker_id is None:
            return -1
        if worker_id not in self._colors:
            self._colors[worker_id] = len(self._colors)
        return self._colors[worker_id]

    def _assign_colors(self) -> None:
        # Order of first connection = registry insertion order (stable for the session).
        for record in self.coord.registry:
            self._color(record.worker_id)

    def _coordinator_block(self) -> dict[str, Any]:
        c = self.coord
        return {
            "name": self.name,
            "address": f"{c.advertise_ip}:{c.port}",
            "fingerprint_short": c.cert.fingerprint.removeprefix("sha256:")[:FINGERPRINT_SHORT],
            "version": __version__,
            "lab_mode": c.cfg.security.lab_mode,
            "demo_controls": c.cfg.dashboard.demo_controls and c.cfg.security.lab_mode,
        }

    def _job(self) -> Job | None:
        return self.coord.job or self.coord.display_job

    def _job_block(self, job: Job | None) -> dict[str, Any]:
        c = self.coord
        report = c.last_report if job is not None and job is c.last_job else None
        if job is None:
            return {
                "status": c.job_status,
                "job_id": None,
                "policy": c.cfg.scheduler.policy,
                "alpha": c.cfg.scheduler.alpha,
                "check_all": c.cfg.verification.check_all,
                "type": c.cfg.job.type,
                "image": Path(c.cfg.job.image_path).name,
                "elapsed_s": 0.0,
                "tiles_total": 0,
                "tiles_done": 0,
                "tiles_verified": 0,
                "output_correct": None,
                "differing_pixels": None,
                "makespan_s": None,
            }
        tiles = [t for t in job.tasks.values() if t.stage == 1]
        done = [t for t in tiles if t.status in (TaskStatus.DONE, TaskStatus.VERIFYING)]
        elapsed = 0.0
        if job.start_t is not None:
            elapsed = (job.end_t or time.monotonic()) - job.start_t
        return {
            "status": c.job_status,
            "job_id": job.job_id,
            "policy": job.policy or c.cfg.scheduler.policy,
            "alpha": job.policy_params.get("alpha", c.cfg.scheduler.alpha),
            "check_all": c.cfg.verification.check_all,
            "type": job.job_type,
            "image": Path(c.cfg.job.image_path).name,
            "elapsed_s": round(elapsed, 2),
            "tiles_total": len(tiles),
            "tiles_done": len(done),
            "tiles_verified": sum(1 for t in tiles if t.verified),
            "output_correct": report.get("output_correct") if report else None,
            "differing_pixels": report.get("differing_pixels") if report else None,
            "makespan_s": report.get("makespan_s") if report else None,
            "speedup": report.get("speedup") if report else None,
            "repaired_tasks": report.get("repaired_tasks") if report else None,
            "unverified_results": report.get("unverified_results") if report else None,
        }

    @staticmethod
    def _grid_block(job: Job | None) -> dict[str, Any] | None:
        if job is None or job.grid is None:
            return None
        g = job.grid
        return {
            "rows": g.rows,
            "cols": g.cols,
            "base_tile": g.tile,
            "width": g.width,
            "height": g.height,
        }

    def _tiles(self, job: Job | None) -> list[list[Any]]:
        if job is None or job.grid is None:
            return []
        cols = job.grid.cols
        tiles: list[list[Any]] = [["p", -1, 0, 0] for _ in range(job.grid.rows * cols)]
        now = time.monotonic()
        for task in job.tasks.values():
            if task.stage != 1 or task.row is None or task.col is None:
                continue
            inflight = job.work_inflight(task.task_id)
            code = tile_code(task, bool(inflight), self._wrong_until.get(task.task_id, 0.0), now)
            if code == "r":
                color = self._color(inflight[0].worker_id)
            elif code in ("d", "y", "v"):
                color = self._color(task.produced_by)
            else:
                color = -1
            verified = int(task.verified)
            tiles[task.row * cols + task.col] = [code, color, verified, len(task.attempts)]
        return tiles

    def _workers(self) -> list[dict[str, Any]]:
        c = self.coord
        est = c.estimators
        out = []
        for r in c.registry:
            net = est.netest.snapshot(r.worker_id)
            rtt, bw = net.get("rtt_s"), net.get("bw_bytes_per_s")
            battery = r.battery or {}
            out.append(
                {
                    "id": r.worker_id,
                    "name": r.name,
                    "device_class": r.device_class,
                    "platform": r.platform,
                    "state": r.state.value,
                    "trusted": r.trusted,
                    "color": self._color(r.worker_id),
                    "rep": round(est.reputation.rep(r.worker_id), 4),
                    "lambda": round(est.reputation.failure_rate(r.worker_id), 5),
                    "rtt_ms": round(rtt * 1000, 1) if rtt is not None else None,
                    "bw_kbps": round(bw / KIB, 1) if bw is not None else None,
                    "battery": {
                        "pct": battery.get("pct"),
                        "charging": battery.get("charging"),
                    },
                    "slots": r.slots,
                    "inflight": len(r.inflight),
                    "tasks_ok": r.tiles_done,
                    "failed": r.failed,
                    "wrong": r.wrong,
                    "energy_pred_j": round(r.energy_spent_j, 2),
                    "energy_meas_j": round(r.energy_measured_j, 2) if r.energy_measured_j else None,
                    "avg_chunk": (
                        round(r.chunk_tiles_sent / r.attempts_sent, 2) if r.attempts_sent else None
                    ),
                    "strikes": r.strikes,
                }
            )
        return out

    def _metrics(self, job: Job | None) -> dict[str, Any]:
        c = self.coord
        attempts = dict.fromkeys(ATTEMPT_STATUSES, 0)
        replicas = 0
        speedup = None
        if job is not None:
            for a in job.attempts.values():
                status = "late" if a.status.startswith("late") else a.status
                if status in attempts:
                    attempts[status] += 1
                replicas += a.purpose == "replica"
            report = c.last_report if job is c.last_job else None
            if report is not None:
                speedup = report.get("speedup")
            elif job.start_t is not None:
                from mdc.coordinator.metrics import local_estimate_s  # noqa: PLC0415

                speeds, fallback = c.local_speeds()
                elapsed = time.monotonic() - job.start_t
                done = sum(1 for t in job.tasks.values() if t.stage == 1 and t.result is not None)
                total = sum(1 for t in job.tasks.values() if t.stage == 1) or 1
                if elapsed > 0 and done:
                    # Estimated speed-up so far: local time for the finished part / elapsed.
                    local_s = local_estimate_s(job, speeds, fallback)
                    speedup = round(local_s * done / total / elapsed, 2)
        fields = c.verifier.report_fields()
        return {
            "speedup_est": speedup,
            "attempts": attempts,
            "verifications": fields.get("verifications", 0),
            "mismatches": fields.get("verification_mismatches", 0),
            "replicas": replicas,
            "quarantined": sum(1 for r in c.registry if r.state == WorkerState.QUARANTINED),
            "energy_pred_j": round(sum(r.energy_spent_j for r in c.registry), 2),
            "energy_meas_j": round(sum(r.energy_measured_j for r in c.registry), 2) or None,
        }

    # -------------------------------------------------------------- Backend

    def subscribe(self, callback: Callable[[dict[str, Any]], None]) -> None:
        """Forward to the coordinator's event log."""
        self.coord.events.subscribe(callback)

    def unsubscribe(self, callback: Callable[[dict[str, Any]], None]) -> None:
        """Forward to the coordinator's event log."""
        self.coord.events.unsubscribe(callback)

    def state(self) -> dict[str, Any]:
        """Full state (spec P11.3 schema; ``web.py`` adds ``csrf``)."""
        self._assign_colors()
        job = self._job()
        tiles = self._tiles(job)
        self._last_tiles = tiles
        self._last_job_id = job.job_id if job else None
        return {
            "coordinator": self._coordinator_block(),
            "job": self._job_block(job),
            "grid": self._grid_block(job),
            "tiles": tiles,
            "workers": self._workers(),
            "metrics": self._metrics(job),
            "events": self.coord.events.recent(STATE_EVENTS),
            "trust": self.coord.trust.view(),
        }

    def state_update(self) -> dict[str, Any]:
        """Compact push; carries the whole grid again when a new job started."""
        self._assign_colors()
        job = self._job()
        tiles = self._tiles(job)
        update: dict[str, Any] = {
            "job": self._job_block(job),
            "workers": self._workers(),
            "metrics": self._metrics(job),
        }
        job_id = job.job_id if job else None
        if job_id != self._last_job_id or len(tiles) != len(self._last_tiles):
            update["grid"] = self._grid_block(job)
            update["tiles"] = tiles
            update["tiles_changed"] = []
        else:
            update["tiles_changed"] = [
                [i, *tile] for i, tile in enumerate(tiles) if tile != self._last_tiles[i]
            ]
        if self.coord.trust.revision != self._last_trust:  # after a job or a strike
            update["trust"] = self.coord.trust.view()
            self._last_trust = self.coord.trust.revision
        self._last_tiles, self._last_job_id = tiles, job_id
        return update

    async def images(self) -> list[dict[str, Any]]:
        """Image list (read once, in a thread)."""
        if self._images is None:
            loop = asyncio.get_running_loop()
            self._images = await loop.run_in_executor(None, list_images, self.images_dir)
        return self._images

    async def start_job(self, params: dict[str, Any]) -> None:
        """Map the validated job form onto config keys and start the job."""
        from mdc.coordinator.coordinator import JobFailed  # noqa: PLC0415

        overrides: dict[str, object] = {
            "scheduler.policy": params["policy"],
            "scheduler.alpha": float(params["alpha"]),
            "verification.enabled": bool(params["verification"]),
            "verification.check_all": bool(params["check_all"]),
            "chunking.adaptive": bool(params["adaptive"]),
        }
        if "matrix_size" in params:
            overrides["job.type"] = "matrix"
            overrides["job.matrix_size"] = int(params["matrix_size"])
        else:
            path = resolve_image(self.images_dir, str(params["image"]))
            if path is None:
                raise ValueError("unknown image")
            overrides["job.type"] = "image"
            overrides["job.image_path"] = str(path)
            overrides["job.blur_iterations"] = int(params["blur_iterations"])
        try:
            self.coord.start_dashboard_job(overrides)
        except JobFailed as exc:
            raise JobRunningError(str(exc)) from exc

    async def control(self, worker_id: str, action: str, value: float | None) -> bool:
        """Forward a demo control to the coordinator."""
        return await self.coord.send_control(worker_id, action, value)

    async def output_png(self) -> bytes | None:
        """``output.png`` of the last finished job."""
        if self.coord.last_job is None:
            return None
        path = self.coord.output_dir / "output.png"
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, _read_or_none, path)

    async def input_png(self) -> bytes | None:
        """The current/last job's input image as PNG (cached per job)."""
        job = self._job()
        if job is None or job.padded is None or job.grid is None:
            return None
        if self._input_png is not None and self._input_png[0] == job.job_id:
            return self._input_png[1]
        from mdc.coordinator.assembler import original_image  # noqa: PLC0415

        loop = asyncio.get_running_loop()
        data = await loop.run_in_executor(None, encode_png, original_image(job))
        self._input_png = (job.job_id, data)
        return data

    async def report(self) -> dict[str, Any] | None:
        """The last report (as written to ``report.json``)."""
        path = self.coord.output_dir / "report.json"
        if self.coord.last_report is None:
            return None
        loop = asyncio.get_running_loop()
        raw = await loop.run_in_executor(None, _read_or_none, path)
        if raw is None:
            return None
        parsed: dict[str, Any] = json.loads(raw)
        return parsed


def _read_or_none(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None
