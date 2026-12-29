"""Top-level orchestration of the coordinator (spec Phase 4, Section 4).

::

    Coordinator.start()
        state dir (0700) -> TLS certificate -> device registry -> security log
        output dir: events.jsonl, config_effective.yaml
        Server (TLS :tcp_port) + FailureDetector (pings) + Scheduler (policy)
        trusted local worker subprocess (ephemeral credential)
        UDP beacons
    Coordinator.run_job()
        build the job (thread) -> start the reference (thread) -> snapshot.json
        scheduler + dispatcher run it -> stage 3 in-process (thread)
        output.png / reference.png / report.json -> job_finished event
    Coordinator.stop()
        beacons, scheduler, pings, server (every connection closed), local
        worker, trust history, event log, in that order, so nothing writes after its
        dependency is gone.

All blocking work (image loading, reference, PNG encoding, benchmark) runs in
threads; the event loop only does networking and bookkeeping (spec Section 12).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
from pathlib import Path
from typing import Any

from mdc.common import protocol as P
from mdc.common.config import Config, apply_override, config_from_dict, dump_effective
from mdc.common.events import EventLogger, to_jsonable
from mdc.common.ids import new_id
from mdc.common.netlog import NetLog
from mdc.common.redact import redact
from mdc.common.statedir import ensure_private_dir, ensure_private_subdir
from mdc.common.timeutil import monotonic, wait_event
from mdc.common.tls import server_context
from mdc.coordinator.assembler import Assembler
from mdc.coordinator.beacon import (
    BeaconSender,
    beacon_destinations,
    beacon_name,
    beacon_payload,
    detect_lan_ip,
)
from mdc.coordinator.certs import CertInfo, ensure_certificate
from mdc.coordinator.dispatcher import Dispatcher
from mdc.coordinator.enrollment import DeviceRegistry
from mdc.coordinator.estimators import Estimators
from mdc.coordinator.failure_detector import FailureDetector
from mdc.coordinator.job import Job
from mdc.coordinator.job_builder import build_job
from mdc.coordinator.local_worker import LocalCredential, LocalWorker
from mdc.coordinator.metrics import RunTiming, build_report, local_estimate_s
from mdc.coordinator.policies import make_policy
from mdc.coordinator.registry import Registry
from mdc.coordinator.scheduler import Scheduler
from mdc.coordinator.security_log import SecurityLog
from mdc.coordinator.server import REVOCATION_CHECK_S, Server, ServerContext
from mdc.coordinator.trust import TrustError, TrustHistory
from mdc.coordinator.verifier import Verifier
from mdc.tasks.benchmark import run_benchmark

log = logging.getLogger(__name__)

WAIT_POLL_S = 0.1
DEFAULT_CACHE_DIR = "runs/.cache"


class JobFailed(RuntimeError):
    """The job could not complete (e.g. it timed out)."""


class Coordinator:
    """The coordinator process. ``await start()``, ``await run_job()``, ``await stop()``."""

    def __init__(
        self,
        config: Config,
        insecure_dev: bool = False,
        output_dir: str | Path | None = None,
        cache_dir: str | Path | None = DEFAULT_CACHE_DIR,
        revocation_check_s: float = REVOCATION_CHECK_S,
        netlog: NetLog | None = None,
    ) -> None:
        self.cfg = config
        self.insecure_dev = insecure_dev
        self.output_dir = Path(output_dir or config.job.output_dir)
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        self.revocation_check_s = revocation_check_s
        self._own_netlog = netlog is None
        self.netlog = netlog or NetLog(
            "coord", level=config.logging.console_net, color=config.logging.color
        )
        self.coord_id = new_id("coord")
        self.port = 0
        self.advertise_ip = ""
        self.job: Job | None = None
        self.last_job: Job | None = None
        self.last_report: dict[str, Any] | None = None
        # Phase 11 (dashboard): what the dashboard shows. ``display_job`` is the
        # running job, else the last one (also a failed one).
        self.job_status = "idle"  # idle | running | finished | failed
        self.display_job: Job | None = None
        self._dashboard_task: asyncio.Task[None] | None = None
        self.local_bench_ms_per_unit = 1.0
        self._job_done = asyncio.Event()
        self._started = False
        # Components (created in start()).
        self.cert: CertInfo
        self.security_log: SecurityLog
        self.devices: DeviceRegistry
        self.events: EventLogger
        self.registry: Registry
        self.dispatcher: Dispatcher
        self.detector: FailureDetector
        self.scheduler: Scheduler
        self.verifier: Verifier
        self.server: Server
        self.assembler: Assembler
        self.local_credential: LocalCredential | None = None
        self.local_worker: LocalWorker | None = None
        self.trust: TrustHistory
        self.ssl_context: Any = None
        self.beacon: BeaconSender | None = None

    # ------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        """Bring every component up; returns once the server is listening.

        Raises :class:`~mdc.coordinator.policies.UnknownPolicyError` before
        anything is started if the configured policy is not implemented yet.
        """
        cfg = self.cfg
        policy = make_policy(cfg)  # fail early, before any file or socket exists
        state = ensure_private_dir(cfg.security.state_dir)
        self.security_log = SecurityLog.for_state_dir(state, cfg.security.security_log)
        if not cfg.security.tls:
            self.security_log.emit("insecure_mode_enabled", bind=cfg.network.coordinator_bind)
        loop = asyncio.get_running_loop()
        self.cert = await loop.run_in_executor(
            None, ensure_certificate, state, cfg.security.cert_days
        )
        self.devices = DeviceRegistry(state, self.security_log)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        if self.cache_dir is not None:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.events = EventLogger(self.output_dir / cfg.logging.events_file)
        (self.output_dir / "config_effective.yaml").write_text(dump_effective(cfg))
        self.registry = Registry(self.events, self.netlog)
        self.local_bench_ms_per_unit = await loop.run_in_executor(None, run_benchmark)
        self.estimators = Estimators.from_config(cfg)
        # Read before a port is open: a damaged history must not let anybody back in.
        try:
            self.trust = TrustHistory(self.devices, self.estimators.reputation, self.registry)
        except TrustError:
            self.events.close()
            self.security_log.close()
            raise
        self.dispatcher = Dispatcher(
            cfg,
            self.registry,
            self.events,
            self.security_log,
            channel_for=lambda wid: self.server.channel_for(wid),  # noqa: PLW0108 - late binding
            on_progress=self._on_change,
            netlog=self.netlog,
            estimators=self.estimators,
        )
        self.detector = FailureDetector(
            cfg,
            self.registry,
            lambda: self.server.live_connections(),  # noqa: PLW0108 - late binding
            netlog=self.netlog,
            dispatcher=self.dispatcher,
            close_connection=lambda wid: self.server.close_connection(wid),  # noqa: PLW0108
            on_change=self._on_change,
            finish_probe=lambda rec, sample, timed_out: self.server.finish_probe(  # noqa: PLW0108
                rec, sample, timed_out
            ),
            estimators=self.estimators,
        )
        self.verifier = Verifier(
            cfg,
            self.registry,
            self.events,
            self.security_log,
            self.estimators.reputation,
            netlog=self.netlog,
        )
        self.dispatcher.attach_verifier(self.verifier)
        self.scheduler = Scheduler(cfg, self.registry, self.dispatcher, policy, self.estimators)
        self.assembler = Assembler(self.output_dir, self.cache_dir)
        ssl_ctx = (
            server_context(self.cert.cert_path, self.cert.key_path) if cfg.security.tls else None
        )
        self.ssl_context = ssl_ctx  # the dashboard serves HTTPS with it off loopback
        self.server = Server(
            ServerContext(
                config=cfg,
                fingerprint=self.cert.fingerprint,
                ssl_context=ssl_ctx,
                devices=self.devices,
                registry=self.registry,
                dispatcher=self.dispatcher,
                detector=self.detector,
                events=self.events,
                security_log=self.security_log,
                on_change=self._on_change,
                netlog=self.netlog,
                estimators=self.estimators,
            ),
            revocation_check_s=self.revocation_check_s,
        )
        self.port = await self.server.start(cfg.network.coordinator_bind, cfg.network.tcp_port)
        if cfg.workers.local_worker:
            # The credential needs the real port, so it is created after binding and
            # before the local worker (the only one who may use it) exists.
            self.local_credential = LocalCredential(self.cert.fingerprint, self.port)
            self.server.local_credential = self.local_credential
            self.local_worker = LocalWorker(
                self.local_credential,
                self.port,
                cfg.workers.local_slots,
                ensure_private_subdir(state, cfg.logging.log_dir),
                self.events,
                insecure_dev=self.insecure_dev,
            )
            self.local_worker.start()
        self.advertise_ip = cfg.network.advertise_host or detect_lan_ip(self.netlog)
        self.beacon = BeaconSender(
            beacon_payload(
                self.advertise_ip, self.port, self.coord_id, beacon_name(), self.cert.fingerprint
            ),
            beacon_destinations(
                cfg.network.beacon_modes,
                self.advertise_ip,
                cfg.network.discovery_port,
                cfg.network.multicast_group,
            ),
            cfg.network.beacon_interval_s,
            netlog=self.netlog,
        )
        self.beacon.start()
        self.detector.start()
        self.scheduler.start()
        self.trust.open()
        self.events.subscribe(self._on_event)
        self._started = True
        self.events.emit(
            "coordinator_started",
            ip=self.advertise_ip,
            tcp_port=self.port,
            policy=cfg.scheduler.policy,
            config_hash=cfg.config_hash(),
            fingerprint=self.cert.fingerprint,
        )
        log.info("coordinator listening on %s:%d", self.advertise_ip, self.port)

    async def stop(self) -> None:
        """Shut everything down in dependency order."""
        if not self._started:
            if self._own_netlog:
                self.netlog.close()
            return
        self._started = False
        # A job started from the dashboard runs in our own task. Without this it would wait
        # for results that can no longer arrive once the server is closed.
        if self._dashboard_task is not None:
            self._dashboard_task.cancel()
            await asyncio.wait({self._dashboard_task})
        if self.beacon is not None:
            await self.beacon.stop()
        await self.scheduler.stop()
        await self.detector.stop()
        await self.dispatcher.drain()
        await self.server.stop()
        if self.local_worker is not None:
            await self.local_worker.stop()
        self.trust.close()
        self.events.close()
        self.security_log.close()
        self.netlog.flush()
        if self._own_netlog:
            self.netlog.close()

    async def __aenter__(self) -> Coordinator:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.stop()

    # ----------------------------------------------------------- workers

    def _on_event(self, event: dict[str, Any]) -> None:
        # At once, not at the end of the job: a crash must not forget who was caught.
        if event["type"] in {"worker_strike", "worker_quarantined"}:
            self.trust.save()

    def _on_change(self) -> None:
        self.scheduler.trigger()
        # Optimistic execution, verified completion (Phase 10): final may run only
        # when no verification check is outstanding.
        if self.job is not None and self._complete(self.job):
            self._job_done.set()

    def _complete(self, job: Job) -> bool:
        return job.final_ready() and self.verifier.outstanding() == 0

    def local_active(self) -> bool:
        """True once the trusted local worker is ACTIVE."""
        return any(r.trusted for r in self.registry.active())

    async def wait_for_workers(self, n_remote: int, timeout_s: float) -> int:
        """Wait until ``n_remote`` remote workers (and the local one, if enabled) are ACTIVE.

        Returns the number of ACTIVE remote workers when the wait ended (it
        also ends at ``timeout_s``; the job then runs with whoever is there).
        """
        deadline = monotonic() + timeout_s
        while monotonic() < deadline:
            remote = len(self.registry.remote_active())
            local_ok = self.local_worker is None or self.local_active()
            if remote >= n_remote and local_ok:
                return remote
            await asyncio.sleep(WAIT_POLL_S)
        return len(self.registry.remote_active())

    # --------------------------------------------------------------- jobs

    def _write_json(self, name: str, data: Any) -> None:
        (self.output_dir / name).write_text(
            json.dumps(to_jsonable(redact(data)), indent=2, sort_keys=False) + "\n"
        )

    def snapshot(self, job: Job) -> dict[str, Any]:
        """Estimator state at job start (spec 11.2; later phases add their models)."""
        return {
            "job_id": job.job_id,
            "policy": self.cfg.scheduler.policy,
            "local_bench_ms_per_unit": self.local_bench_ms_per_unit,
            "scheduler": dataclasses.asdict(self.cfg.scheduler),
            # Phase 8: what the energy check used (the offline MILP needs the same numbers)
            "energy": dataclasses.asdict(self.cfg.energy),
            "min_battery_pct": self.cfg.workers.min_battery_pct,
            "workers": [
                {
                    **r.snapshot(),
                    **self.estimators.netest.snapshot(r.worker_id),
                    "rep": self.estimators.reputation.rep(r.worker_id),
                    "lambda": self.estimators.reputation.failure_rate(r.worker_id),
                }
                for r in self.registry
            ],
            "tasks": [
                {
                    "task_id": t.task_id,
                    "stage": t.stage,
                    "kind": t.kind,
                    "deps": t.deps,
                    "work_units": t.work_units,
                    "input_bytes_est": t.input_bytes_est,
                    "output_bytes_est": t.output_bytes_est,
                }
                for t in job.tasks.values()
            ],
        }

    def local_speeds(self) -> tuple[dict[str, float], float]:
        """The local worker's measured ms per work unit by task kind, and its benchmark value.

        Without a local worker: no measurements, and the coordinator's own benchmark.
        """
        local = next((r for r in self.registry if r.trusted), None)
        if local is None:
            return {}, self.local_bench_ms_per_unit
        speeds = {k: e.value for k, e in local.speed.items() if e.value is not None}
        return speeds, local.bench_ms_per_unit

    async def run_job(
        self, job: Job | None = None, timeout_s: float | None = None
    ) -> dict[str, Any]:
        """Run one job to completion and return its report (also written to disk)."""
        if self.job is not None or self.job_status == "running":
            raise JobFailed("a job is already running")
        # Claimed before the first await, so two callers (CLI and dashboard)
        # can never both build a job.
        self.job_status = "running"
        try:
            report = await self._run_job(job, timeout_s)
        except BaseException:
            self.job_status = "failed"
            raise
        self.job_status = "finished"
        return report

    async def _run_job(self, job: Job | None, timeout_s: float | None) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        if job is None:
            job = await loop.run_in_executor(None, build_job, self.cfg)
        self.display_job = job
        self.job = job
        job.policy = self.cfg.scheduler.policy
        job.policy_params = {"alpha": self.cfg.scheduler.alpha, "kappa": self.cfg.scheduler.kappa}
        self._job_done = asyncio.Event()
        self.events.reset_clock()
        self.assembler.start_reference(job)
        # Phase 8: fix the first budgets and the idle baselines before the snapshot,
        # so snapshot.json shows exactly what the scheduler will enforce.
        self.estimators.energy.start_job(self.registry)
        self._write_json("snapshot.json", self.snapshot(job))
        grid = job.grid
        self.events.emit(
            "job_started",
            job_id=job.job_id,
            job_type=job.job_type,
            policy=self.cfg.scheduler.policy,
            alpha=self.cfg.scheduler.alpha,
            n_tasks=len(job.tasks),
            rows=grid.rows if grid else None,
            cols=grid.cols if grid else None,
            halo=grid.halo if grid else None,
        )
        t0 = monotonic()
        job.start_t = t0
        self.dispatcher.start_job(job)
        self.verifier.start_job(job)
        self.scheduler.start_job(job)
        try:
            limit = timeout_s if timeout_s is not None else 1e9
            while True:
                if not await wait_event(self._job_done, t0 + limit - monotonic()):
                    raise JobFailed(f"job did not finish within {timeout_s} s")
                if self._complete(job):
                    break
                self._job_done.clear()  # a strike came in just before we woke up
            makespan = monotonic() - t0
            job.end_t = monotonic()
            self.scheduler.stop_job()
            for record in self.registry:  # nothing more is needed from in-flight copies
                for attempt in list(record.inflight.values()):
                    self.dispatcher.cancel(attempt, "job finished")
            outcome = await self.assembler.finish(job)
        finally:
            self.scheduler.stop_job()
            self.estimators.energy.end_job()
            self.job = None
            self.trust.save(job)
        speeds, fallback = self.local_speeds()
        report = build_report(
            job,
            self.cfg,
            self.registry,
            self.dispatcher.traffic,
            RunTiming(makespan, local_estimate_s(job, speeds, fallback)),
            outcome,
            self.cfg.experiment.seed,
            self.estimators,
            verifier=self.verifier,
        )
        self._write_json("report.json", report)
        self.last_job, self.last_report = job, report
        self.events.emit(
            "job_finished",
            job_id=job.job_id,
            makespan_s=round(makespan, 4),
            output_correct=outcome.get("output_correct"),
        )
        return report

    # ------------------------------------------------------- dashboard hooks

    # Job settings the dashboard may change between jobs (P11.3 job form).
    DASHBOARD_JOB_KEYS = (
        "scheduler.policy",
        "scheduler.alpha",
        "job.type",
        "job.image_path",
        "job.matrix_size",
        "job.blur_iterations",
        "verification.enabled",
        "verification.check_all",
        "chunking.adaptive",
    )

    def start_dashboard_job(self, overrides: dict[str, object]) -> None:
        """Start a job from the dashboard with a few settings changed.

        The overrides are validated by building a complete new configuration
        (same rules as ``--set``), then copied into the live config *in
        place*: every component holds a reference to its config section, so
        they all see the new values. The policy object is rebuilt because it
        copies its parameters when created.

        Raises:
            JobFailed: a job is already running.
            ConfigError: an override is invalid.
            ValueError: a key outside :data:`DASHBOARD_JOB_KEYS`.
        """
        if self.job is not None or self.job_status == "running":
            raise JobFailed("a job is already running")
        unknown = set(overrides) - set(self.DASHBOARD_JOB_KEYS)
        if unknown:
            raise ValueError(f"not a dashboard job setting: {sorted(unknown)}")
        data = dataclasses.asdict(self.cfg)
        for dotted, value in overrides.items():
            apply_override(data, dotted.split("."), value)
        checked = config_from_dict(data, insecure_dev=self.insecure_dev)
        for dotted in overrides:
            section, key = dotted.split(".")
            setattr(getattr(self.cfg, section), key, getattr(getattr(checked, section), key))
        self.scheduler.policy = make_policy(self.cfg)
        self.job_status = "running"  # claimed now; run_job re-checks under its own rule
        self._dashboard_task = asyncio.create_task(self._run_dashboard_job())

    async def _run_dashboard_job(self) -> None:
        self.job_status = "idle"  # let run_job claim it (nothing awaited in between)
        try:
            await self.run_job()
        except JobFailed as exc:
            log.warning("dashboard job failed: %s", exc)
        except Exception:
            log.exception("dashboard job failed")

    async def send_control(self, worker_id: str, action: str, value: float | None) -> bool:
        """Send a lab-mode CONTROL to a remote worker (dashboard demo controls).

        Returns False when the worker is not connected. The caller has
        already checked ``security.lab_mode`` and ``dashboard.demo_controls``;
        the worker applies it only with ``--lab-mode --allow-demo-control``.

        Raises:
            PermissionError: for the trusted local worker (never controllable).
        """
        record = self.registry.get(worker_id)
        if record is None or not record.connected:
            return False
        if record.trusted:
            raise PermissionError("the trusted local worker ignores demo controls")
        conn = self.server.channel_for(worker_id)
        if conn is None:
            return False
        msg = (
            P.make_message(P.CONTROL, action=action)
            if value is None
            else P.make_message(P.CONTROL, action=action, value=value)
        )
        await conn.send(msg)
        self.netlog.sent(record.peer(), "CONTROL", "demo control", action=action, value=value)
        return True


async def run_until_stopped(stop: asyncio.Event) -> None:
    """Keep serving until ``stop`` is set (Ctrl+C in the CLI)."""
    with contextlib.suppress(asyncio.CancelledError):
        await stop.wait()
