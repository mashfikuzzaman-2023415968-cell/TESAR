"""Coordinator command line: ``python -m mdc.coordinator`` (spec Phase 4).

::

    python -m mdc.coordinator [--config FILE] [--set key=value ...]
        [--bind HOST] [--port N] [--advertise HOST] [--dashboard-port N]
        [--net-log quiet|normal|verbose] [--no-color] [--log-level LEVEL]
        [--headless] [--run-job] [--exit-after-job] [--wait-workers N]
        [--wait-timeout-s 30] [--job-timeout-s S] [--output-dir DIR] [--insecure-dev]
    python -m mdc.coordinator --diag [--config FILE] [--set key=value ...]

* ``--bind/--port/--advertise/--dashboard-port`` map onto
  ``network.coordinator_bind``, ``network.tcp_port``, ``network.advertise_host``
  and ``dashboard.port``; they are applied after ``--config`` and before
  ``--set`` (so ``--set`` wins).
* ``--run-job``: start the job once ``--wait-workers`` remote workers (the
  local worker is not counted) are ACTIVE, or when ``--wait-timeout-s`` expires.
* ``--exit-after-job``: shut down after the job (workers see the connection
  close and keep retrying, which is fine for experiments).
* ``--headless``: no dashboard. Without it (and with ``dashboard.enabled``)
  the dashboard is served on ``dashboard.host:dashboard.port`` (Phase 11).
* ``--insecure-dev``: allow ``security.tls: false``; only with a loopback bind.
* ``--diag`` (Phase 12): print certificate (created if missing), interfaces, port
  availability, firewall hints and a test beacon instead of starting
  (:mod:`mdc.coordinator.diag`); never prints join codes, secrets or the dashboard token.

Exit status: 0 = job finished with correct output (or served until Ctrl+C),
1 = job incorrect, failed, timed out or interrupted, 2 = configuration error
(including a scheduling policy that is not available yet).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import signal
import sys
from collections.abc import Sequence
from pathlib import Path

from mdc.common.config import LOOPBACK_HOSTS, Config, ConfigError, load_config
from mdc.common.logging_setup import setup_logging
from mdc.common.netlog import add_netlog_args, color_enabled, netlog_from_args
from mdc.coordinator.beacon import beacon_name, local_addresses
from mdc.coordinator.coordinator import Coordinator, JobFailed, run_until_stopped
from mdc.coordinator.policies import UnknownPolicyError
from mdc.coordinator.trust import TrustError
from mdc.dashboard import Dashboard
from mdc.dashboard.backend import CoordinatorBackend

EXIT_OK, EXIT_JOB_FAILED, EXIT_USAGE = 0, 1, 2
IMAGES_DIR = "data/images"  # images the dashboard's job form may choose from (S.9 item 7)
RED, BOLD, RESET = "\033[1;31m", "\033[1m", "\033[0m"


def build_parser() -> argparse.ArgumentParser:
    """The coordinator's argument parser."""
    p = argparse.ArgumentParser(
        prog="python -m mdc.coordinator", description="TESAR-Live coordinator"
    )
    p.add_argument("--config", default=None, help="YAML file merged over the defaults")
    p.add_argument("--set", dest="overrides", action="append", default=[], metavar="KEY=VALUE")
    net = p.add_argument_group("network (lab requirement R2)")
    net.add_argument("--bind", default=None, help="listen address (network.coordinator_bind)")
    net.add_argument("--port", type=int, default=None, help="TCP port (network.tcp_port)")
    net.add_argument(
        "--advertise", default=None, help="address announced to workers (network.advertise_host)"
    )
    net.add_argument("--dashboard-port", type=int, default=None, help="dashboard.port")
    add_netlog_args(p)
    p.add_argument("--log-level", default=None, help="general log level (logging.level)")
    p.add_argument("--headless", action="store_true", help="no dashboard")
    p.add_argument("--run-job", action="store_true", help="run the configured job")
    p.add_argument("--exit-after-job", action="store_true")
    p.add_argument("--wait-workers", type=int, default=0, metavar="N")
    p.add_argument("--wait-timeout-s", type=float, default=30.0)
    p.add_argument("--job-timeout-s", type=float, default=None)
    p.add_argument("--output-dir", default=None)
    p.add_argument("--insecure-dev", action="store_true", help="allow tls=false on loopback")
    p.add_argument(
        "--diag", action="store_true", help="print network/certificate diagnostics and exit"
    )
    return p


def cli_overrides(args: argparse.Namespace) -> dict[str, object]:
    """Convenience flags as ``{"dotted.key": value}`` (``None``: not given)."""
    return {
        "network.coordinator_bind": args.bind,
        "network.tcp_port": args.port,
        "network.advertise_host": args.advertise,
        "dashboard.port": args.dashboard_port,
        "logging.level": args.log_level,
    }


def banner(coordinator: Coordinator, cfg: Config, color: bool = False) -> str:
    """How workers connect: bind, LAN addresses, worker command, fingerprint, policy."""
    bold, red, reset = (BOLD, RED, RESET) if color else ("", "", "")
    port = coordinator.port
    lan = local_addresses() or ["(none detected)"]
    lines = [
        f"{bold}TESAR-Live coordinator{reset}",
        f"  Listening on:            {cfg.network.coordinator_bind}:{port} "
        f"(TLS {'on' if cfg.security.tls else 'OFF'})",
        f"  LAN addresses:           {', '.join(lan)}",
        f"  Advertised address:      {coordinator.advertise_ip}:{port}",
        f"  Workers can connect with: --coordinator {coordinator.advertise_ip}:{port}",
        f"  Worker command:          python -m mdc.worker --join-file <name>.join "
        f"--coordinator {coordinator.advertise_ip}:{port}",
        f"  Certificate fingerprint: {coordinator.cert.fingerprint}",
        f"  Policy:                  {cfg.scheduler.policy} (alpha={cfg.scheduler.alpha})",
        f"  Output directory:        {coordinator.output_dir}",
    ]
    if not cfg.security.tls:
        lines.append(f"{red}*** INSECURE DEV MODE: TLS DISABLED (loopback only) ***{reset}")
    return "\n".join(lines)


async def start_dashboard(coordinator: Coordinator, cfg: Config) -> Dashboard:
    """Start the dashboard and print where to open it (the token's *file*, never the token)."""
    backend = CoordinatorBackend(coordinator, Path(IMAGES_DIR), name=beacon_name())
    dashboard = Dashboard(
        cfg,
        backend,
        ssl_ctx=coordinator.ssl_context if cfg.dashboard.host not in LOOPBACK_HOSTS else None,
        netlog=coordinator.netlog,
        security_log=coordinator.security_log,
        events=coordinator.events,
    )
    await dashboard.start()
    print(f"  Dashboard:               {dashboard.url}", flush=True)
    login_file = dashboard.token_path
    print(f"  Dashboard login token:   in {login_file} (readable only by you)", flush=True)
    return dashboard


async def amain(args: argparse.Namespace, cfg: Config, coordinator: Coordinator) -> int:
    """Async entry point."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, stop.set)
    await coordinator.start()
    dashboard: Dashboard | None = None
    try:
        color = not args.no_color and color_enabled(cfg.logging.color, sys.stdout)
        print(banner(coordinator, cfg, color), flush=True)
        if not args.headless and cfg.dashboard.enabled:
            dashboard = await start_dashboard(coordinator, cfg)
        if not args.run_job:
            await run_until_stopped(stop)
            return EXIT_OK
        remote = await coordinator.wait_for_workers(args.wait_workers, args.wait_timeout_s)
        print(
            f"  Starting job with {remote} remote worker(s) "
            f"(+ local: {coordinator.local_active()})",
            flush=True,
        )
        job_task = asyncio.create_task(coordinator.run_job(timeout_s=args.job_timeout_s))
        stop_task = asyncio.create_task(stop.wait())
        done, _ = await asyncio.wait({job_task, stop_task}, return_when=asyncio.FIRST_COMPLETED)
        stop_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await stop_task
        if job_task not in done:
            job_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, JobFailed):
                await job_task
            print("Interrupted.", flush=True)
            return EXIT_JOB_FAILED
        try:
            report = job_task.result()
        except JobFailed as exc:
            print(f"Job failed: {exc}", flush=True)
            return EXIT_JOB_FAILED
        mark = "correct" if report["output_correct"] else "INCORRECT"
        print(
            f"  Job {report['job_id']} finished in {report['makespan_s']:.2f} s "
            f"(speedup {report['speedup']}): output {mark}",
            flush=True,
        )
        print(f"  Report: {Path(coordinator.output_dir) / 'report.json'}", flush=True)
        if not args.exit_after_job:
            await run_until_stopped(stop)
        return EXIT_OK if report["output_correct"] else EXIT_JOB_FAILED
    finally:
        if dashboard is not None:
            await dashboard.stop()
        await coordinator.stop()


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point; returns the exit status."""
    args = build_parser().parse_args(argv)
    try:
        cfg = load_config(
            args.config, args.overrides, cli=cli_overrides(args), insecure_dev=args.insecure_dev
        )
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if args.diag:
        # Before anything binds a port or creates the output directory.
        from mdc.coordinator.diag import run_diag  # noqa: PLC0415

        return run_diag(cfg)
    output_dir = Path(args.output_dir or cfg.job.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    setup_logging(cfg.logging.level, output_dir / "coordinator.log")
    netlog = netlog_from_args(
        args, "coord", default_level=cfg.logging.console_net, default_color=cfg.logging.color
    )
    netlog.add_file(output_dir / "coordinator-net.log")
    try:
        coordinator = Coordinator(
            cfg, insecure_dev=args.insecure_dev, output_dir=output_dir, netlog=netlog
        )
        return asyncio.run(amain(args, cfg, coordinator))
    except TrustError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except UnknownPolicyError as exc:
        print(
            f"error: {exc} (set scheduler.policy, e.g. --set scheduler.policy=round_robin)",
            file=sys.stderr,
        )
        return EXIT_USAGE
    finally:
        netlog.close()


if __name__ == "__main__":
    sys.exit(main())
