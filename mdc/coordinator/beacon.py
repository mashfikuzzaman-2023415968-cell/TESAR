"""LAN address detection (spec Phase 1 item 5); UDP discovery beacons follow in Phase 4.

``detect_lan_ip`` finds the address other devices on the LAN can reach this
machine at. ``python -m mdc.cli enroll`` writes it into join codes, and from
Phase 4 the coordinator advertises it in its beacons.

Detection order:

1. **UDP connect trick**: ``connect()`` on a UDP socket sends nothing; it only
   asks the OS which local address it *would* use to reach ``8.8.8.8:80``.
   That is the primary LAN address whenever a default route exists.
2. **Host name lookup**: the first non-loopback IPv4 address returned by
   ``socket.getaddrinfo(socket.gethostname())`` (works on a LAN without a
   default route).
3. **Loopback** ``127.0.0.1`` with a loud warning: only this machine can reach
   it, so the operator must set ``network.advertise_host`` (or ``--host``).

The result is printed as a local ``LAN_IP`` NET line when a ``NetLog`` is given
(warning severity when it fell back to loopback).
"""

from __future__ import annotations

import ipaddress
import logging
import socket

from mdc.common.netlog import WARN, NetLog

log = logging.getLogger(__name__)

FALLBACK_IP = "127.0.0.1"
PROBE_ADDRESS = ("8.8.8.8", 80)

METHOD_ROUTE = "route"
METHOD_HOSTNAME = "hostname"
METHOD_FALLBACK = "loopback"


def _usable(address: str) -> bool:
    """True for a unicast IPv4 address other devices could reach."""
    try:
        ip = ipaddress.IPv4Address(address)
    except ValueError:
        return False
    return not (ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_link_local)


def _via_route(probe: tuple[str, int]) -> str | None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(probe)  # no packet is sent for UDP
        address = str(sock.getsockname()[0])
    except OSError:
        return None
    finally:
        sock.close()
    return address if _usable(address) else None


def _via_hostname() -> str | None:
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return None
    for info in infos:
        address = str(info[4][0])
        if _usable(address):
            return address
    return None


def detect_lan_ip_with_method(probe: tuple[str, int] = PROBE_ADDRESS) -> tuple[str, str]:
    """``(address, method)``: see the module docstring for the order."""
    address = _via_route(probe)
    if address is not None:
        return address, METHOD_ROUTE
    address = _via_hostname()
    if address is not None:
        return address, METHOD_HOSTNAME
    return FALLBACK_IP, METHOD_FALLBACK


def detect_lan_ip(netlog: NetLog | None = None, probe: tuple[str, int] = PROBE_ADDRESS) -> str:
    """Best guess of this machine's LAN IPv4 address; logs a ``LAN_IP`` line if asked."""
    address, method = detect_lan_ip_with_method(probe)
    fell_back = method == METHOD_FALLBACK
    if fell_back:
        log.warning(
            "could not detect a LAN address; using %s, which other devices cannot reach. "
            "Set network.advertise_host (or --host) to this machine's LAN IP.",
            FALLBACK_IP,
        )
    if netlog is not None:
        netlog.local(
            address,
            "LAN_IP",
            "unreachable from LAN; set network.advertise_host" if fell_back else "",
            sev=WARN if fell_back else None,
            method=method,
        )
    return address
