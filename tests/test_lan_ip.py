"""LAN address detection (spec Phase 1 item 5): route trick, host-name fallback,
loopback last resort, and the ``LAN_IP`` NET line (R6)."""

from __future__ import annotations

import io
import ipaddress
import logging
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from mdc import cli
from mdc.common.netlog import NetLog
from mdc.coordinator import beacon
from tests.helpers.netlog_capture import parse_output


class FakeUdpSocket:
    """Stands in for ``socket.socket``: records calls, returns a chosen address."""

    instances: list[FakeUdpSocket] = []  # noqa: RUF012 - test-local registry

    def __init__(self, address: str | None, *_args: Any) -> None:
        self.address = address
        self.connected_to: tuple[str, int] | None = None
        self.closed = False
        self.sent = 0
        FakeUdpSocket.instances.append(self)

    def connect(self, target: tuple[str, int]) -> None:
        if self.address is None:
            raise OSError("Network is unreachable")
        self.connected_to = target

    def getsockname(self) -> tuple[str, int]:
        assert self.address is not None
        return (self.address, 40000)

    def send(self, data: bytes) -> int:  # pragma: no cover - must never be called
        self.sent += len(data)
        return len(data)

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def fake_route(monkeypatch: pytest.MonkeyPatch) -> Callable[[str | None], None]:
    """``fake_route("192.168.1.5")`` makes the UDP trick report that address
    (``None``: no route, connect raises ``OSError``)."""
    FakeUdpSocket.instances = []

    def install(address: str | None) -> None:
        monkeypatch.setattr(
            beacon.socket, "socket", lambda *a: FakeUdpSocket(address, *a), raising=True
        )

    return install


@pytest.fixture
def fake_hostname(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """``fake_hostname("127.0.1.1", "10.0.0.7")`` sets what ``getaddrinfo`` returns
    (``error=True``: it raises ``OSError``)."""

    def install(*addresses: str, error: bool = False) -> None:
        def getaddrinfo(host: str, port: object, family: int = 0, *_a: object) -> list[Any]:
            assert family == socket.AF_INET
            if error:
                raise socket.gaierror("Name or service not known")
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, 0)) for a in addresses]

        monkeypatch.setattr(beacon.socket, "getaddrinfo", getaddrinfo)
        monkeypatch.setattr(beacon.socket, "gethostname", lambda: "lab-laptop")

    return install


def _netlog() -> tuple[NetLog, io.StringIO]:
    stream = io.StringIO()
    return NetLog("coord", "normal", "never", stream=stream), stream


# ------------------------------------------------------------------ detection order


def test_route_trick_preferred(fake_route: Callable, fake_hostname: Callable) -> None:
    fake_route("192.168.0.10")
    fake_hostname("10.9.9.9")
    assert beacon.detect_lan_ip_with_method() == ("192.168.0.10", beacon.METHOD_ROUTE)
    sock = FakeUdpSocket.instances[0]
    assert sock.connected_to == beacon.PROBE_ADDRESS
    assert sock.closed and sock.sent == 0  # connect only; no datagram sent


def test_route_socket_closed_even_when_connect_fails(
    fake_route: Callable, fake_hostname: Callable
) -> None:
    fake_route(None)
    fake_hostname("10.0.0.7")
    assert beacon.detect_lan_ip() == "10.0.0.7"
    assert FakeUdpSocket.instances[0].closed


@pytest.mark.parametrize("route_address", ["0.0.0.0", "127.0.0.1", "169.254.3.4", "garbage"])
def test_unusable_route_address_falls_back_to_hostname(
    fake_route: Callable, fake_hostname: Callable, route_address: str
) -> None:
    fake_route(route_address)
    fake_hostname("127.0.1.1", "172.16.4.2")  # loopback alias first, as Debian does
    assert beacon.detect_lan_ip_with_method() == ("172.16.4.2", beacon.METHOD_HOSTNAME)


def test_custom_probe_target_is_used(fake_route: Callable, fake_hostname: Callable) -> None:
    fake_route("192.168.7.7")
    fake_hostname()
    assert beacon.detect_lan_ip(probe=("192.0.2.1", 9)) == "192.168.7.7"
    assert FakeUdpSocket.instances[0].connected_to == ("192.0.2.1", 9)


@pytest.mark.parametrize(
    ("addresses", "error"),
    [((), False), (("127.0.1.1", "127.0.0.1"), False), (("169.254.0.9",), False), ((), True)],
)
def test_loopback_last_resort_warns(
    fake_route: Callable,
    fake_hostname: Callable,
    caplog: pytest.LogCaptureFixture,
    addresses: tuple[str, ...],
    error: bool,
) -> None:
    fake_route(None)
    fake_hostname(*addresses, error=error)
    with caplog.at_level(logging.WARNING, logger="mdc.coordinator.beacon"):
        address, method = beacon.detect_lan_ip_with_method()
        assert beacon.detect_lan_ip() == beacon.FALLBACK_IP
    assert (address, method) == (beacon.FALLBACK_IP, beacon.METHOD_FALLBACK)
    assert "advertise_host" in caplog.text


@pytest.mark.parametrize(
    ("address", "usable"),
    [
        ("192.168.1.20", True),
        ("10.0.0.1", True),
        ("100.64.0.1", True),
        ("8.8.8.8", True),
        ("127.0.0.1", False),
        ("127.5.5.5", False),
        ("0.0.0.0", False),
        ("224.0.0.1", False),
        ("169.254.1.1", False),
        ("::1", False),
        ("fe80::1", False),
        ("", False),
        ("999.1.1.1", False),
    ],
)
def test_usable_address_rules(address: str, usable: bool) -> None:
    assert beacon._usable(address) is usable


def test_real_detection_returns_ipv4() -> None:
    """No mocks: whatever this machine has, the answer is a valid IPv4 address."""
    address, method = beacon.detect_lan_ip_with_method()
    assert isinstance(ipaddress.ip_address(address), ipaddress.IPv4Address)
    assert method in {beacon.METHOD_ROUTE, beacon.METHOD_HOSTNAME, beacon.METHOD_FALLBACK}
    assert (method == beacon.METHOD_FALLBACK) == (address == beacon.FALLBACK_IP)


# ------------------------------------------------------------------ LAN_IP NET line


def test_lan_ip_net_line(fake_route: Callable, fake_hostname: Callable) -> None:
    fake_route("192.168.0.10")
    fake_hostname()
    netlog, stream = _netlog()
    with netlog:
        assert beacon.detect_lan_ip(netlog) == "192.168.0.10"
    (line,) = parse_output(stream.getvalue())
    assert (line.role, line.arrow, line.event) == ("coord", "·", "LAN_IP")
    assert line.peer == "192.168.0.10"
    assert line.fields == {"method": "route"}


def test_lan_ip_fallback_line_is_a_warning(fake_route: Callable, fake_hostname: Callable) -> None:
    fake_route(None)
    fake_hostname(error=True)
    stream = io.StringIO()
    # quiet prints only warnings, so the fallback line must still appear.
    with NetLog("coord", "quiet", "never", stream=stream) as netlog:
        beacon.detect_lan_ip(netlog)
    (line,) = parse_output(stream.getvalue())
    assert line.event == "LAN_IP" and line.peer == beacon.FALLBACK_IP
    assert line.fields["method"] == beacon.METHOD_FALLBACK
    assert "advertise_host" in line.text


def test_lan_ip_success_hidden_at_quiet(fake_route: Callable, fake_hostname: Callable) -> None:
    fake_route("192.168.0.10")
    fake_hostname()
    stream = io.StringIO()
    with NetLog("coord", "quiet", "never", stream=stream) as netlog:
        beacon.detect_lan_ip(netlog)
    assert stream.getvalue() == ""


def test_no_netlog_prints_nothing(
    fake_route: Callable, fake_hostname: Callable, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_route("192.168.0.10")
    fake_hostname()
    beacon.detect_lan_ip()
    assert capsys.readouterr() == ("", "")


# ------------------------------------------------------------------ CLI endpoint choice


def _enroll_host(tmp_path: Path, tmp_state_dir: Path, *extra: str) -> str:
    out = tmp_path / "dev.join"
    args = ["enroll", "--name", "dev", "--out", str(out), "--set"]
    args += [f"security.state_dir={tmp_state_dir}", *extra]
    assert cli.main(args) == 0
    from mdc.common.credentials import read_join_file  # noqa: PLC0415

    return read_join_file(out).host


def test_enroll_uses_detected_address(
    fake_route: Callable, fake_hostname: Callable, tmp_path: Path, tmp_state_dir: Path
) -> None:
    fake_route("192.168.0.42")
    fake_hostname()
    assert _enroll_host(tmp_path, tmp_state_dir) == "192.168.0.42"


def test_enroll_prefers_advertise_host_then_flag(
    fake_route: Callable, fake_hostname: Callable, tmp_path: Path, tmp_state_dir: Path
) -> None:
    fake_route("192.168.0.42")
    fake_hostname()
    configured = _enroll_host(tmp_path, tmp_state_dir, "--set", "network.advertise_host=10.1.2.3")
    assert configured == "10.1.2.3"
    assert FakeUdpSocket.instances == []  # detection not even attempted
    out = tmp_path / "flag.join"
    args = ["enroll", "--name", "flag", "--host", "10.9.8.7", "--out", str(out)]
    assert cli.main([*args, "--set", f"security.state_dir={tmp_state_dir}"]) == 0
    from mdc.common.credentials import read_join_file  # noqa: PLC0415

    assert read_join_file(out).host == "10.9.8.7"


def test_fallback_line_fits_without_truncation(
    fake_route: Callable, fake_hostname: Callable
) -> None:
    fake_route(None)
    fake_hostname(error=True)
    netlog, stream = _netlog()
    with netlog:
        beacon.detect_lan_ip(netlog)
    raw = stream.getvalue().rstrip("\n")
    assert "..." not in raw and len(raw) <= 160
