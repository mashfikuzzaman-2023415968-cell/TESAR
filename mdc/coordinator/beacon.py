"""LAN address detection (spec Phase 1 item 5) and UDP discovery beacons (Phase 4 item 1).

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

**Beacons.** Every ``network.beacon_interval_s`` the coordinator sends a small
JSON datagram over a raw UDP socket to ``network.discovery_port``::

    {"type": "MDC_BEACON", "v": 1, "host": "192.168.0.10", "port": 50010,
     "coord_id": "...", "name": "lab-laptop", "fp": "sha256:..."}

to the destinations of ``network.beacon_modes``:

* ``broadcast``: ``255.255.255.255`` *and* the subnet broadcast address
  (computed assuming a /24 netmask: reading the real netmask portably needs
  platform-specific code; see DECISIONS.md);
* ``multicast``: ``network.multicast_group`` with TTL 1 (never leaves the LAN).

The beacon carries the certificate fingerprint so workers ignore beacons of
*other* coordinators. It is not authenticated: a forged beacon can at most
cause a failed connection attempt, because the TLS pin check authenticates the
coordinator (spec S.3.7).

Console (R6): the first round prints one ``BEACON`` line per destination at
normal level, every single datagram is a verbose line, and every
``BEACON_SUMMARY_S`` a summary line (``sent=N``) is printed at normal level.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import logging
import re
import socket
from collections.abc import Callable, Sequence

from mdc.common.netlog import VERBOSE, WARN, NetLog, format_peer
from mdc.common.timeutil import monotonic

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


# ------------------------------------------------------------------ beacons

BEACON_SUMMARY_S = 30.0
_NAME_STRIP_RE = re.compile(r"[^A-Za-z0-9_.-]")


def beacon_name() -> str:
    """This machine's host name, reduced to the characters a beacon label allows."""
    return _NAME_STRIP_RE.sub("", socket.gethostname())[:64] or "coordinator"


def subnet_broadcast(ip: str) -> str | None:
    """Broadcast address of ``ip`` assuming a /24 network (``None`` for loopback/invalid)."""
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        return None
    if addr.is_loopback or addr.is_unspecified:
        return None
    return str(ipaddress.IPv4Network(f"{ip}/24", strict=False).broadcast_address)


def beacon_payload(host: str, port: int, coord_id: str, name: str, fp: str) -> bytes:
    """The beacon datagram (compact JSON, always well under 1024 bytes)."""
    return json.dumps(
        {
            "type": "MDC_BEACON",
            "v": 1,
            "host": host,
            "port": port,
            "coord_id": coord_id,
            "name": name,
            "fp": fp,
        },
        separators=(",", ":"),
    ).encode("ascii")


def beacon_destinations(
    modes: Sequence[str], advertise_ip: str, discovery_port: int, multicast_group: str
) -> list[tuple[str, int]]:
    """Where to send each beacon for the configured modes."""
    targets: list[tuple[str, int]] = []
    if "broadcast" in modes:
        targets.append(("255.255.255.255", discovery_port))
        subnet = subnet_broadcast(advertise_ip)
        if subnet is not None:
            targets.append((subnet, discovery_port))
    if "multicast" in modes:
        targets.append((multicast_group, discovery_port))
    return targets


class BeaconSender:
    """Periodically sends the beacon to every destination."""

    def __init__(
        self,
        payload: bytes,
        destinations: list[tuple[str, int]],
        interval_s: float,
        netlog: NetLog | None = None,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self.payload = payload
        self.destinations = destinations
        self.interval_s = interval_s
        self.netlog = netlog
        self.clock = clock
        self.sent = 0  # rounds
        self.datagrams = 0  # successful sends
        self._failed: set[tuple[str, int]] = set()
        self._sock: socket.socket | None = None
        self._task: asyncio.Task[None] | None = None
        self._last_summary = 0.0
        self._since_summary = 0

    def _open(self) -> socket.socket:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)  # stay on the LAN
        sock.setblocking(False)
        return sock

    def send_once(self) -> int:
        """Send one beacon to each destination; return how many sends succeeded."""
        if self._sock is None:
            self._sock = self._open()
        first = self.sent == 0
        ok = 0
        for dest in self.destinations:
            try:
                self._sock.sendto(self.payload, dest)
            except OSError as exc:
                if dest not in self._failed:  # report each failing destination once
                    self._failed.add(dest)
                    log.warning("beacon to %s:%d failed: %s", dest[0], dest[1], exc)
                    if self.netlog is not None:
                        self.netlog.sent(
                            format_peer(*dest),
                            "BEACON",
                            "send failed",
                            sev=WARN,
                            error=type(exc).__name__,
                        )
                continue
            ok += 1
            if self.netlog is not None:
                self.netlog.sent(
                    format_peer(*dest),
                    "BEACON",
                    sev=None if first else VERBOSE,
                    bytes=len(self.payload),
                    every=f"{self.interval_s:g}s",
                )
        self.sent += 1
        self.datagrams += ok
        self._since_summary += ok
        self._maybe_summary()
        return ok

    def _maybe_summary(self) -> None:
        now = self.clock()
        if self.sent == 1:
            self._last_summary, self._since_summary = now, 0
            return
        if now - self._last_summary >= BEACON_SUMMARY_S:
            if self.netlog is not None:
                self.netlog.local(
                    "-",
                    "BEACON",
                    "summary",
                    sent=self._since_summary,
                    destinations=len(self.destinations),
                    window=f"{now - self._last_summary:.0f}s",
                )
            self._last_summary, self._since_summary = now, 0

    async def run(self) -> None:
        """Beacon loop."""
        while True:
            self.send_once()
            await asyncio.sleep(self.interval_s)

    def start(self) -> None:
        """Start beaconing (no-op without destinations)."""
        if self._task is None and self.destinations:
            self._task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        """Stop beaconing and close the socket."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self._sock is not None:
            self._sock.close()
            self._sock = None


def local_addresses(probe: tuple[str, int] = PROBE_ADDRESS) -> list[str]:
    """Every LAN-usable IPv4 address of this machine the standard library can see
    (primary route address first, then host-name addresses), for the banner."""
    found: list[str] = []
    primary = _via_route(probe)
    if primary is not None:
        found.append(primary)
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        infos = []
    for info in infos:
        address = str(info[4][0])
        if _usable(address) and address not in found:
            found.append(address)
    return found
