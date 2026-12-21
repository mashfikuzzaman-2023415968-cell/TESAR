"""Listen for coordinator UDP beacons (spec Phase 3 item 1, S.3.7, S.6.6).

The coordinator broadcasts (and multicasts) a small JSON datagram every second::

    {"type": "MDC_BEACON", "v": 1, "host": "192.168.0.10", "port": 50010,
     "coord_id": "...", "name": "...", "fp": "sha256:..."}

Discovery is a **convenience, not a trust decision**: a beacon only tells the
worker where to try connecting, and only if its ``fp`` equals the fingerprint
pinned in the worker's join code. Anyone can forge a beacon (the fingerprint
is public), but the TLS pin check is what authenticates the coordinator — a
forged beacon can at worst cause one failed, logged connection attempt.

Defensive limits: datagrams larger than 1024 bytes are ignored, at most 10
beacons per second are processed, and parsing is strict.

If broadcast/multicast is blocked (common on campus WiFi), nothing arrives;
the caller then prints guidance to use ``--coordinator HOST:PORT``.

Every accepted beacon, and each distinct ignored sender/reason (``fp_mismatch``,
``oversize``, ``bad_json``, ``invalid``, ``rate``), is printed once as a BEACON NET
line (lab requirement R6).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import socket
import struct
from dataclasses import dataclass, field
from typing import Any

from mdc.common.netlog import NetLog
from mdc.common.protocol import ProtocolError, strict_json_loads
from mdc.common.tls import fingerprints_equal, is_valid_fingerprint

log = logging.getLogger(__name__)

MAX_DATAGRAM = 1024
MAX_BEACONS_PER_S = 10
BEACON_TYPE = "MDC_BEACON"
MAX_PORT = 65535
_HOST_RE = re.compile(r"^[A-Za-z0-9.:-]{1,253}$")
_LABEL_RE = re.compile(r"^[A-Za-z0-9_.:-]{0,64}$")


@dataclass(frozen=True)
class Beacon:
    """A validated beacon."""

    host: str
    port: int
    coord_id: str
    name: str
    # The announced fingerprint; shown by --diag without a join file. Not part of equality:
    # with a pinned fingerprint it is always equal to the pin anyway.
    fp: str = field(default="", compare=False)


def _beacon_fields_ok(obj: dict[str, Any]) -> bool:
    """Type/format checks of every beacon field (the fingerprint is compared separately)."""
    host, port, fp = obj.get("host"), obj.get("port"), obj.get("fp")
    coord_id, name = obj.get("coord_id", ""), obj.get("name", "")
    return (
        obj.get("type") == BEACON_TYPE
        and type(obj.get("v")) is int
        and obj.get("v") == 1
        and isinstance(host, str)
        and _HOST_RE.fullmatch(host) is not None
        and type(port) is int
        and 1 <= port <= MAX_PORT
        and isinstance(coord_id, str)
        and _LABEL_RE.fullmatch(coord_id) is not None
        and isinstance(name, str)
        and _LABEL_RE.fullmatch(name) is not None
        and is_valid_fingerprint(fp)
    )


def classify_beacon(data: bytes, expected_fp: str | None) -> tuple[Beacon | None, str]:
    """``(beacon, "ok")`` for a valid beacon of our pinned coordinator, else
    ``(None, reason)`` with reason ``oversize``, ``bad_json``, ``invalid`` or
    ``fp_mismatch``. ``expected_fp=None`` (``--diag`` without a join file) accepts any
    well-formed beacon; the worker itself always passes its pin. Never raises."""
    if len(data) > MAX_DATAGRAM:
        return None, "oversize"
    try:
        obj = strict_json_loads(data)
    except ProtocolError:
        return None, "bad_json"
    if not isinstance(obj, dict) or not _beacon_fields_ok(obj):
        return None, "invalid"
    if expected_fp is not None and not fingerprints_equal(str(obj["fp"]), expected_fp):
        return None, "fp_mismatch"
    beacon = Beacon(
        obj["host"], obj["port"], obj.get("coord_id", ""), obj.get("name", ""), str(obj["fp"])
    )
    return beacon, "ok"


def parse_beacon(data: bytes, expected_fp: str) -> Beacon | None:
    """The beacon if ``data`` is a valid beacon for our pinned coordinator, else ``None``."""
    return classify_beacon(data, expected_fp)[0]


class _BeaconProtocol(asyncio.DatagramProtocol):
    """Collects the first valid beacon; rate-limits processing."""

    def __init__(
        self,
        expected_fp: str | None,
        found: asyncio.Future[Beacon],
        netlog: NetLog | None = None,
    ) -> None:
        self.expected_fp = expected_fp
        self.found = found
        self.netlog = netlog
        self._reported: set[tuple[str, str]] = set()
        self._window_start = 0.0
        self._count = 0
        self.ignored = 0

    def datagram_received(self, data: bytes, addr: tuple[str | Any, int]) -> None:
        loop_time = asyncio.get_running_loop().time()
        if loop_time - self._window_start >= 1.0:
            self._window_start, self._count = loop_time, 0
        self._count += 1
        if self.found.done():
            return
        sender = f"{addr[0]}:{addr[1]}"
        if self._count > MAX_BEACONS_PER_S:
            self._ignore(sender, "rate")
            return
        beacon, reason = classify_beacon(data, self.expected_fp)
        if beacon is None:
            self._ignore(sender, reason)
            return
        if self.netlog is not None:
            self.netlog.received(
                sender,
                "BEACON",
                coord=beacon.name or "-",
                fp="ok" if self.expected_fp is not None else "unchecked",
                at=f"{beacon.host}:{beacon.port}",
            )
        self.found.set_result(beacon)

    def _ignore(self, sender: str, reason: str) -> None:
        self.ignored += 1
        log.debug("ignored datagram from %s: %s", sender, reason)
        key = (sender.rsplit(":", 1)[0], reason)
        if self.netlog is not None and key not in self._reported:
            self._reported.add(key)  # once per sender and reason: a flood stays one line
            self.netlog.received(sender, "BEACON", "ignored", reason=reason)


def make_listen_socket(port: int, multicast_group: str | None) -> socket.socket:
    """UDP socket bound to ``("", port)`` with address reuse and multicast membership.

    ``SO_REUSEADDR``/``SO_REUSEPORT`` let several workers on one machine share
    the beacon port. Joining the multicast group may fail on some Android
    builds; that is logged and broadcast still works.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            with contextlib.suppress(OSError):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        sock.bind(("", port))
        if multicast_group:
            try:
                # ip_mreq: group address + local interface (INADDR_ANY = let the OS choose).
                membership = socket.inet_aton(multicast_group) + struct.pack(
                    "!I", socket.INADDR_ANY
                )
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
            except OSError as exc:
                log.warning(
                    "could not join multicast group %s (%s); broadcast only", multicast_group, exc
                )
        sock.setblocking(False)
    except BaseException:
        sock.close()
        raise
    return sock


async def listen_for_beacon(
    expected_fp: str | None,
    port: int = 50000,
    multicast_group: str | None = "239.255.77.77",
    timeout_s: float = 10.0,
    netlog: NetLog | None = None,
) -> Beacon | None:
    """Wait up to ``timeout_s`` for the first valid beacon; ``None`` if none came.

    ``expected_fp=None`` accepts any coordinator's beacon (diagnostics only).
    """
    loop = asyncio.get_running_loop()
    found: asyncio.Future[Beacon] = loop.create_future()
    sock = make_listen_socket(port, multicast_group)
    transport, _protocol = await loop.create_datagram_endpoint(
        lambda: _BeaconProtocol(expected_fp, found, netlog), sock=sock
    )
    try:
        async with asyncio.timeout(timeout_s):
            return await found
    except TimeoutError:
        return None
    finally:
        transport.close()


NO_BEACON_HELP = (
    "No beacon heard. Broadcast may be blocked on this network. Using the address from "
    "the join code; start the worker with --coordinator HOST:PORT to choose another."
)
