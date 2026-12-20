"""Coordinator ``--diag``: certificate, interfaces, ports, firewall hints, test beacon (Phase 12).

``python -m mdc.coordinator --diag`` answers "why can my phone not reach the laptop?" before
any worker is involved:

* the certificate (created now if it does not exist yet) and the fingerprint workers pin;
* the detected LAN address (and how it was found), every usable IPv4 address and the
  advertised address;
* whether the coordinator's TCP port, the dashboard port and the UDP discovery port are free;
* firewall hints for this OS, and for WSL an explanation of its NAT address;
* one test beacon to every configured destination, with the result per destination.

It runs instead of the coordinator (nothing is listening while it checks the ports) and never
reads join codes, device secrets or the dashboard token: it only touches the certificate.
"""

from __future__ import annotations

import platform
import socket
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

import mdc
from mdc.common.config import Config
from mdc.common.statedir import ensure_private_dir
from mdc.coordinator.beacon import (
    METHOD_FALLBACK,
    beacon_destinations,
    beacon_name,
    beacon_payload,
    detect_lan_ip_with_method,
    local_addresses,
)
from mdc.coordinator.certs import ensure_certificate, tls_paths

PROC_VERSION = Path("/proc/version")
FREE = "free"


@dataclass
class DiagEnv:
    """What the diagnostics read from the machine (injectable so tests never depend on it)."""

    system: str = field(default_factory=platform.system)
    wsl: bool = False
    lan: Callable[[], tuple[str, str]] = detect_lan_ip_with_method
    addresses: Callable[[], list[str]] = local_addresses


def is_wsl(proc_version: Path = PROC_VERSION) -> bool:
    """True inside Windows Subsystem for Linux (its kernel names Microsoft)."""
    try:
        return "microsoft" in proc_version.read_text(encoding="ascii", errors="replace").lower()
    except OSError:
        return False


def port_status(host: str, port: int, kind: int = socket.SOCK_STREAM) -> str:
    """``"free"``, or why the port cannot be bound (``in use ...`` / the OS error)."""
    with socket.socket(socket.AF_INET, kind) as sock:
        try:
            sock.bind((host, port))
        except OSError as exc:
            if exc.errno in {98, 48, 10048}:  # EADDRINUSE on Linux, macOS, Windows
                return "in use (is a coordinator already running?)"
            return f"cannot bind: {exc.strerror or exc}"
    return FREE


def firewall_hints(system: str, tcp_port: int, udp_port: int, wsl: bool) -> list[str]:
    """What to allow in this OS's firewall so phones can connect and hear beacons."""
    hints = {
        "Windows": [
            "Windows Defender Firewall: allow Python on Private networks "
            "(the prompt on first start, or Settings > Firewall > Allow an app).",
            "Set the Wi-Fi network profile to Private, not Public.",
        ],
        "Darwin": [
            "macOS: System Settings > Network > Firewall > Options: allow incoming "
            "connections for Python.",
        ],
        "Linux": [
            f"Linux (ufw): sudo ufw allow {tcp_port}/tcp",
            f"Workers that use discovery need UDP {udp_port} open on their side "
            f"(ufw allow {udp_port}/udp on a Linux worker).",
        ],
    }.get(system, [f"Allow inbound TCP {tcp_port} for Python in this system's firewall."])
    if wsl:
        hints += [
            "WSL: the address above is WSL's virtual NAT address (often 172.x), which phones "
            "cannot reach. Use mirrored networking (Windows 11 22H2+: add "
            "'[wsl2]' + 'networkingMode=mirrored' to %USERPROFILE%\\.wslconfig, then "
            "'wsl --shutdown'), or forward the port on Windows: "
            f"netsh interface portproxy add v4tov4 listenport={tcp_port} "
            f"connectaddress=<WSL address> connectport={tcp_port}.",
            "With NAT, beacons do not reach the Wi-Fi: start workers with "
            "--coordinator <Windows Wi-Fi address>:" + str(tcp_port) + ".",
        ]
    return hints


def send_test_beacon(payload: bytes, destinations: Sequence[tuple[str, int]]) -> list[str]:
    """Send the beacon once to each destination; one result line per destination."""
    lines = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)  # stay on the LAN
        for host, port in destinations:
            try:
                sock.sendto(payload, (host, port))
            except OSError as exc:
                lines.append(f"{host}:{port} failed: {exc.strerror or exc}")
            else:
                lines.append(f"{host}:{port} sent ({len(payload)} bytes)")
    return lines


def run_diag(
    cfg: Config,
    out: TextIO = sys.stdout,
    env: DiagEnv | None = None,
    destinations: Sequence[tuple[str, int]] | None = None,
) -> int:
    """Print the diagnostics; always exit 0 (it reports problems, it does not fail on them)."""
    env = env or DiagEnv(wsl=is_wsl())
    net = cfg.network

    def say(text: str) -> None:
        print(text, file=out)

    say("TESAR-Live coordinator diagnostics")
    say(f"  version:     mdc {mdc.__version__}, Python {platform.python_version()}")
    say(f"  platform:    {env.system} ({platform.platform()}){' [WSL]' if env.wsl else ''}")

    state = ensure_private_dir(cfg.security.state_dir)
    existed = tls_paths(state)[0].exists()
    cert = ensure_certificate(state, cfg.security.cert_days)
    say(f"  certificate: {cert.cert_path} ({'existing' if existed else 'created now'})")
    say(f"  fingerprint: {cert.fingerprint}   <- workers pin this")
    say(f"  valid until: {cert.not_after}")

    lan, method = env.lan()
    advertise = net.advertise_host or lan
    say(f"  LAN address: {lan} (method={method})")
    if method == METHOD_FALLBACK:
        say("               no LAN address found: set network.advertise_host (--advertise)")
    say(f"  addresses:   {', '.join(env.addresses()) or '(none besides loopback)'}")
    say(
        f"  advertised:  {advertise}:{net.tcp_port}"
        f"{' (network.advertise_host)' if net.advertise_host else ''}"
    )

    say("  ports:")
    bind = net.coordinator_bind
    say(f"    TCP {bind}:{net.tcp_port} (workers): {port_status(bind, net.tcp_port)}")
    dash = cfg.dashboard
    if dash.enabled:
        say(f"    TCP {dash.host}:{dash.port} (dashboard): {port_status(dash.host, dash.port)}")
    # Bound like the worker's listener (any interface), then closed at once.
    udp = port_status("", net.discovery_port, socket.SOCK_DGRAM)
    say(f"    UDP {net.discovery_port} (discovery, what workers listen on): {udp}")

    say("  firewall:")
    for hint in firewall_hints(env.system, net.tcp_port, net.discovery_port, env.wsl):
        say(f"    - {hint}")

    if destinations is None:
        destinations = beacon_destinations(
            net.beacon_modes, advertise, net.discovery_port, net.multicast_group
        )
    payload = beacon_payload(advertise, net.tcp_port, "coord_diag", beacon_name(), cert.fingerprint)
    say("  test beacon:")
    if not destinations:
        say("    none: network.beacon_modes is empty (workers need --coordinator)")
    for line in send_test_beacon(payload, destinations):
        say(f"    {line}")
    say(
        f"  worker command: python -m mdc.worker --join-file <name>.join "
        f"--coordinator {advertise}:{net.tcp_port}"
    )
    return 0
