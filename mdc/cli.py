"""Helper command line: ``python -m mdc.cli <command>``.

Enrollment and certificate commands (Phase 1, spec S.4.4):

* ``enroll --name NAME [--out FILE] [--qr] [--host H] [--port P]`` — enroll a
  device and write its join file (mode 0600). ``--qr`` prints an ASCII QR code
  of the join code instead (for phones). The code itself is never echoed.
* ``revoke --name NAME`` — the device's secret stops working immediately.
* ``rotate-secret --name NAME --out FILE`` — new secret, same worker id.
* ``forget --name NAME`` — erase the device's trust history (reputation, strikes,
  quarantine), e.g. after repairing it. The coordinator must be stopped.
* ``list-devices`` — table of devices; never prints secrets.
* ``show-fingerprint`` — the pinned certificate fingerprint.
* ``rotate-cert --yes [--reissue-dir DIR]`` — new certificate; all join codes
  must be re-issued (written to DIR if given).

Compute commands (Phase 2):

* ``reference --image IMG --r 2 --iters 8 --out ref.png`` — whole-image ground truth.
* ``reference --check-hash`` — recompute the pinned reference output and print
  ``MATCH`` or ``MISMATCH`` (exit status 0 / 1). Needs only numpy, so it runs on
  a phone and proves the phone computes exactly what the laptop computes.
* ``compare a.png b.png`` — "identical" or the number of differing pixels
  (exit status 0 if identical, 1 otherwise).
* ``bench`` — this machine's milliseconds per work unit.

Calibration (Phase 12):

* ``calibrate-energy --runs DIR`` — fit ``p_compute_w``/``p_tx_w`` per device class
  from the measured energy in every ``report.json`` under DIR and print suggestions
  next to the current values. Never edits configuration (:mod:`mdc.calibrate`).

Coordinator-only packages (PyYAML, cryptography, Pillow) are imported inside
the commands that need them, so ``reference --check-hash`` and ``bench`` work
on a worker device that has only numpy.

Common options: ``--config FILE``, ``--set key=value`` (repeatable). The
state directory is ``security.state_dir`` from the configuration.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from mdc.common.protocol import ValidationError
from mdc.tasks.errors import TaskError

if TYPE_CHECKING:
    from mdc.common.config import Config
    from mdc.common.credentials import JoinCode
    from mdc.coordinator.certs import CertInfo
    from mdc.coordinator.enrollment import DeviceRegistry
    from mdc.coordinator.security_log import SecurityLog

# Errors a command reports as one line (EnrollmentError, ConfigError and ImageLoadError
# are ValueErrors; CertificateError is added lazily, it needs cryptography).
_REPORTED: tuple[type[Exception], ...] = (ValueError, OSError, ValidationError, TaskError)


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", default=None, help="YAML config file")
    parser.add_argument("--set", dest="overrides", action="append", default=[], metavar="KEY=VALUE")


def _endpoint(cfg: Config, args: argparse.Namespace) -> tuple[str, int]:
    from mdc.coordinator.beacon import detect_lan_ip

    host = args.host or cfg.network.advertise_host or detect_lan_ip()
    port = args.port or cfg.network.tcp_port
    return host, port


class _Resources:
    """Lazily opened registry + security log, closed when the command ends."""

    def __init__(self, cfg: Config | None) -> None:
        self._cfg = cfg
        self._sec_log: SecurityLog | None = None
        self._registry: DeviceRegistry | None = None

    @property
    def cfg(self) -> Config:
        if self._cfg is None:
            raise RuntimeError("this command needs a configuration")
        return self._cfg

    @property
    def security_log(self) -> SecurityLog:
        from mdc.coordinator.security_log import SecurityLog

        if self._sec_log is None:
            self._sec_log = SecurityLog.for_state_dir(
                self.cfg.security.state_dir, self.cfg.security.security_log
            )
        return self._sec_log

    @property
    def registry(self) -> DeviceRegistry:
        from mdc.coordinator.enrollment import DeviceRegistry

        if self._registry is None:
            self._registry = DeviceRegistry(self.cfg.security.state_dir, self.security_log)
        return self._registry

    def close(self) -> None:
        if self._sec_log is not None:
            self._sec_log.close()


def _certificate(cfg: Config) -> CertInfo:
    from mdc.coordinator.certs import ensure_certificate

    return ensure_certificate(cfg.security.state_dir, cfg.security.cert_days)


def _print_qr(code: JoinCode) -> None:
    from mdc.common.credentials import encode_join_code

    try:
        import qrcode  # optional dependency
    except ImportError:
        raise SystemExit("--qr needs the optional 'qrcode' package (pip install qrcode)") from None
    qr = qrcode.QRCode(border=1)
    qr.add_data(encode_join_code(code))
    qr.print_ascii(invert=True)


def _write_or_show(code: JoinCode, out: str | None, qr: bool) -> None:
    from mdc.common.credentials import write_join_file

    if qr:
        _print_qr(code)
        print("Scan this QR code on the phone; keep it private (it contains a secret).")
    if out or not qr:
        path = write_join_file(out or f"{code.name}.join", code)
        print(f"Join file written: {path} (mode 0600). Transfer it privately (QR/USB).")


def cmd_enroll(res: _Resources, args: argparse.Namespace) -> int:
    """Enroll a new device."""
    cfg = res.cfg
    cert = _certificate(cfg)
    host, port = _endpoint(cfg, args)
    registry = res.registry
    code = registry.enroll(args.name, host, port, cert.fingerprint)
    print(f"Enrolled {code.name} as {code.worker_id} -> {host}:{port}")
    _write_or_show(code, args.out, args.qr)
    return 0


def cmd_revoke(res: _Resources, args: argparse.Namespace) -> int:
    """Revoke a device."""
    registry = res.registry
    device = registry.revoke(args.name)
    print(
        f"Revoked {device.name} ({device.worker_id}). A running coordinator closes its "
        "session within 2 s."
    )
    return 0


def cmd_rotate_secret(res: _Resources, args: argparse.Namespace) -> int:
    """Give a device a new secret."""
    cfg = res.cfg
    cert = _certificate(cfg)
    host, port = _endpoint(cfg, args)
    registry = res.registry
    code = registry.rotate_secret(args.name, host, port, cert.fingerprint)
    print(f"New secret for {code.name}; the old join code no longer works.")
    _write_or_show(code, args.out, args.qr)
    return 0


def cmd_forget(res: _Resources, args: argparse.Namespace) -> int:
    """Erase what the coordinator remembers about a device."""
    from mdc.coordinator.trust import forget

    if not forget(res.registry, args.name):
        print(f"Nothing is remembered about {args.name}.")
        return 0
    res.security_log.emit("device_forgotten", name=args.name)
    print(f"Forgot {args.name}: it starts again as an unknown device, not quarantined.")
    return 0


def cmd_list_devices(res: _Resources, args: argparse.Namespace) -> int:
    """Print enrolled devices (no secrets)."""
    registry = res.registry
    rows = registry.list_devices()
    if not rows:
        print("No devices enrolled.")
        return 0
    print(f"{'name':<20} {'worker_id':<20} {'status':<8} {'created':<26} last_seen")
    for row in rows:
        status = "revoked" if row["revoked"] else "active"
        print(
            f"{row['name']:<20} {row['worker_id']:<20} {status:<8} {row['created']:<26} "
            f"{row['last_seen'] or '-'}"
        )
    return 0


def cmd_show_fingerprint(res: _Resources, args: argparse.Namespace) -> int:
    """Print the coordinator certificate fingerprint."""
    cfg = res.cfg
    cert = _certificate(cfg)
    print(cert.fingerprint)
    return 0


def cmd_rotate_cert(res: _Resources, args: argparse.Namespace) -> int:
    """Replace the certificate (all join codes must be re-issued)."""
    cfg = res.cfg
    if not args.yes:
        print(
            "rotate-cert replaces the coordinator certificate: EVERY join code stops "
            "working and must be re-issued. Re-run with --yes to proceed."
        )
        return 2
    from mdc.common.credentials import write_join_file
    from mdc.coordinator.certs import rotate_certificate

    cert = rotate_certificate(cfg.security.state_dir, cfg.security.cert_days)
    registry = res.registry
    res.security_log.emit("certificate_rotated", fingerprint=cert.fingerprint)
    print(f"New certificate fingerprint: {cert.fingerprint}")
    if args.reissue_dir:
        host, port = _endpoint(cfg, args)
        out_dir = Path(args.reissue_dir)
        for code in registry.join_codes(host, port, cert.fingerprint):
            path = write_join_file(out_dir / f"{code.name}.join", code)
            print(f"Re-issued {path}")
    else:
        print("Re-issue join codes with: python -m mdc.cli rotate-cert ... --reissue-dir DIR")
    return 0


def cmd_reference(res: _Resources, args: argparse.Namespace) -> int:
    """Render the whole-image reference, or check the pinned reference hash."""
    from mdc.tasks import image_pipeline as ip

    if args.check_hash:
        matches, actual = ip.reference_check()
        if matches:
            print(f"MATCH {actual}")
            return 0
        print(f"MISMATCH expected {ip.REFERENCE_CHECK_SHA256} got {actual}")
        return 1
    if not args.image or not args.out:
        print("error: reference needs --image and --out (or --check-hash)", file=sys.stderr)
        return 2
    from mdc.coordinator.job_builder import load_image, save_image, task_limits

    image = load_image(args.image)
    out = ip.reference(image, args.r, args.iters, task_limits(res.cfg))
    path = save_image(args.out, out)
    print(
        f"Reference {image.shape[1]}x{image.shape[0]} (r={args.r}, iters={args.iters}) "
        f"written to {path}"
    )
    return 0


def cmd_compare(res: _Resources, args: argparse.Namespace) -> int:
    """Compare two images pixel by pixel."""
    import numpy as np

    from mdc.coordinator.job_builder import load_image

    a, b = load_image(args.a), load_image(args.b)
    if a.shape != b.shape:
        print(f"different shapes: {a.shape[1]}x{a.shape[0]} vs {b.shape[1]}x{b.shape[0]}")
        return 1
    differing = int(np.count_nonzero(a != b))
    if differing == 0:
        print("identical")
        return 0
    print(f"{differing} differing pixels ({100.0 * differing / a.size:.4f} %)")
    return 1


def cmd_bench(res: _Resources, args: argparse.Namespace) -> int:
    """Print this machine's speed score."""
    from mdc.tasks.benchmark import run_benchmark

    print(f"{run_benchmark(args.runs):.4f} ms per work unit")
    return 0


def cmd_calibrate_energy(res: _Resources, args: argparse.Namespace) -> int:
    """Print suggested energy constants from measured runs (never edits configuration)."""
    from dataclasses import asdict

    from mdc.calibrate import calibrate

    runs = Path(args.runs)
    if not runs.exists():
        print(f"error: {runs} does not exist", file=sys.stderr)
        return 1
    current = {f"energy.{k}": v for k, v in asdict(res.cfg.energy).items() if k.startswith("p_")}
    print(calibrate(runs, current))
    return 0


def build_parser() -> argparse.ArgumentParser:
    """The argument parser (exposed for tests)."""
    parser = argparse.ArgumentParser(prog="python -m mdc.cli", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name: str, help_text: str, endpoint: bool = False) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text)
        _common(p)
        if endpoint:
            p.add_argument("--host", default=None, help="coordinator address for the join code")
            p.add_argument("--port", type=int, default=None)
        return p

    p = add("enroll", "enroll a new worker device", endpoint=True)
    p.add_argument("--name", required=True)
    p.add_argument("--out", default=None, help="join file to write (default NAME.join)")
    p.add_argument("--qr", action="store_true", help="print an ASCII QR code")
    p = add("revoke", "revoke a device")
    p.add_argument("--name", required=True)
    p = add("forget", "erase a device's reputation, strikes and quarantine")
    p.add_argument("--name", required=True)
    p = add("rotate-secret", "issue a new secret for a device", endpoint=True)
    p.add_argument("--name", required=True)
    p.add_argument("--out", default=None)
    p.add_argument("--qr", action="store_true")
    add("list-devices", "list enrolled devices (no secrets)")
    add("show-fingerprint", "print the certificate fingerprint")
    p = add("rotate-cert", "replace the TLS certificate", endpoint=True)
    p.add_argument("--yes", action="store_true", help="confirm")
    p.add_argument("--reissue-dir", default=None, help="write new join files here")
    p = add("reference", "render the whole-image reference")
    p.add_argument("--image", default=None)
    p.add_argument("--r", type=int, default=2, help="blur radius")
    p.add_argument("--iters", type=int, default=8, help="blur iterations")
    p.add_argument("--out", default=None)
    p.add_argument(
        "--check-hash", action="store_true", help="verify the pinned reference output (numpy only)"
    )
    p = add("compare", "compare two images pixel by pixel")
    p.add_argument("a")
    p.add_argument("b")
    p = add("bench", "measure this machine's ms per work unit")
    p.add_argument("--runs", type=int, default=5)
    p = add("calibrate-energy", "suggest energy constants from measured runs (prints only)")
    p.add_argument("--runs", required=True, help="a run directory, or a folder of them")
    return parser


COMMANDS: dict[str, Callable[[_Resources, argparse.Namespace], int]] = {
    "enroll": cmd_enroll,
    "revoke": cmd_revoke,
    "forget": cmd_forget,
    "rotate-secret": cmd_rotate_secret,
    "list-devices": cmd_list_devices,
    "show-fingerprint": cmd_show_fingerprint,
    "rotate-cert": cmd_rotate_cert,
    "reference": cmd_reference,
    "compare": cmd_compare,
    "bench": cmd_bench,
    "calibrate-energy": cmd_calibrate_energy,
}
# Commands that run without loading the YAML configuration (no PyYAML needed).
NO_CONFIG = frozenset({"bench"})


def _needs_config(args: argparse.Namespace) -> bool:
    if args.command in NO_CONFIG:
        return bool(args.config or args.overrides)
    return not (args.command == "reference" and args.check_hash)


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point. Errors are reported as one line, without tracebacks."""
    args = build_parser().parse_args(argv)
    cfg: Config | None = None
    if _needs_config(args):
        from mdc.common.config import ConfigError, load_config

        try:
            cfg = load_config(args.config, args.overrides)
        except ConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    reported = _REPORTED + _lazy_errors()
    resources = _Resources(cfg)
    try:
        return COMMANDS[args.command](resources, args)
    except reported as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        resources.close()


def _lazy_errors() -> tuple[type[Exception], ...]:
    """Error types from modules that may be missing on a worker device."""
    try:
        from mdc.coordinator.certs import CertificateError
    except ImportError:  # no cryptography: certificate commands cannot run anyway
        return ()
    return (CertificateError,)


if __name__ == "__main__":
    sys.exit(main())
