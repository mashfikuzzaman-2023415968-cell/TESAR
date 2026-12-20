"""``python -m mdc.coordinator --diag`` (Phase 12): certificate, interfaces, ports, firewall
hints and a test beacon. Nothing here depends on this machine's real interfaces."""

from __future__ import annotations

import io
import json
import socket
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from mdc.common.config import Config, load_config
from mdc.coordinator.beacon import METHOD_FALLBACK
from mdc.coordinator.certs import load_certificate
from mdc.coordinator.diag import DiagEnv, firewall_hints, is_wsl, port_status, run_diag

REPO = Path(__file__).resolve().parents[1]


def _free_port(kind: int = socket.SOCK_STREAM) -> int:
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _cfg(state: Path, *extra: str) -> Config:
    return load_config(
        None,
        [
            f"security.state_dir={state}",
            "network.coordinator_bind=127.0.0.1",
            f"network.tcp_port={_free_port()}",
            f"dashboard.port={_free_port()}",
            f"network.discovery_port={_free_port(socket.SOCK_DGRAM)}",
            *extra,
        ],
    )


ENV = DiagEnv(
    system="Linux",
    wsl=False,
    lan=lambda: ("192.0.2.10", "route"),
    addresses=lambda: ["192.0.2.10", "198.51.100.7"],
)


@pytest.fixture
def udp_listener() -> Iterator[socket.socket]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    sock.settimeout(2.0)
    try:
        yield sock
    finally:
        sock.close()


def _diag(cfg: Config, env: DiagEnv = ENV, dests: list[tuple[str, int]] | None = None) -> str:
    out = io.StringIO()
    assert run_diag(cfg, out, env, destinations=dests if dests is not None else []) == 0
    return out.getvalue()


def test_creates_the_certificate_and_prints_its_fingerprint(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path / "state")
    text = _diag(cfg)
    fp = load_certificate(tmp_path / "state").fingerprint
    assert "(created now)" in text
    assert f"fingerprint: {fp}" in text
    again = _diag(cfg)
    assert "(existing)" in again and fp in again  # the same certificate, not a new one


def test_interfaces_and_advertised_address(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path / "s")
    text = _diag(cfg)
    assert "LAN address: 192.0.2.10 (method=route)" in text
    assert "192.0.2.10, 198.51.100.7" in text
    assert f"advertised:  192.0.2.10:{cfg.network.tcp_port}" in text
    explicit = _cfg(tmp_path / "s", "network.advertise_host=203.0.113.5")
    assert "advertised:  203.0.113.5:" in _diag(explicit)


def test_loopback_fallback_is_flagged(tmp_path: Path) -> None:
    env = DiagEnv(system="Linux", lan=lambda: ("127.0.0.1", METHOD_FALLBACK), addresses=list)
    text = _diag(_cfg(tmp_path / "s"), env)
    assert "set network.advertise_host" in text
    assert "(none besides loopback)" in text


def test_ports_free_and_in_use(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path / "s")
    assert port_status("127.0.0.1", cfg.network.tcp_port) == "free"
    text = _diag(cfg)
    assert f"TCP 127.0.0.1:{cfg.network.tcp_port} (workers): free" in text
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", cfg.network.tcp_port))
        busy.listen()
        assert "in use" in port_status("127.0.0.1", cfg.network.tcp_port)
        assert f"{cfg.network.tcp_port} (workers): in use" in _diag(cfg)


def test_udp_port_in_use() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as busy:
        busy.bind(("0.0.0.0", 0))
        port = busy.getsockname()[1]
        assert "in use" in port_status("0.0.0.0", port, socket.SOCK_DGRAM)


def test_unbindable_address_reports_the_error() -> None:
    assert port_status("192.0.2.1", 0).startswith("cannot bind")


def test_dashboard_port_is_skipped_when_disabled(tmp_path: Path) -> None:
    text = _diag(_cfg(tmp_path / "s", "dashboard.enabled=false"))
    assert "(dashboard)" not in text


@pytest.mark.parametrize(
    ("system", "needle"),
    [
        ("Windows", "Windows Defender Firewall: allow Python on Private networks"),
        ("Linux", "ufw allow 50010/tcp"),
        ("Darwin", "macOS"),
        ("Plan9", "Allow inbound TCP 50010"),
    ],
)
def test_firewall_hints_per_os(system: str, needle: str) -> None:
    assert any(needle in h for h in firewall_hints(system, 50010, 50000, wsl=False))


def test_wsl_hint_explains_nat_and_mirrored_networking(tmp_path: Path) -> None:
    hints = " ".join(firewall_hints("Linux", 50010, 50000, wsl=True))
    assert "networkingMode=mirrored" in hints and "portproxy" in hints and "172.x" in hints
    env = DiagEnv(system="Linux", wsl=True, lan=ENV.lan, addresses=ENV.addresses)
    text = _diag(_cfg(tmp_path / "s"), env)
    assert "[WSL]" in text and "networkingMode=mirrored" in text


def test_is_wsl_reads_the_kernel_version(tmp_path: Path) -> None:
    proc = tmp_path / "version"
    proc.write_text("Linux version 6.6.0-microsoft-standard-WSL2 (gcc)\n")
    assert is_wsl(proc)
    proc.write_text("Linux version 6.8.0-45-generic (buildd@lcy02)\n")
    assert not is_wsl(proc)
    assert not is_wsl(tmp_path / "missing")


def test_test_beacon_reaches_a_listener(tmp_path: Path, udp_listener: socket.socket) -> None:
    cfg = _cfg(tmp_path / "s")
    dest = udp_listener.getsockname()
    text = _diag(cfg, dests=[dest, ("192.0.2.255", 9)])
    data, _ = udp_listener.recvfrom(2048)
    beacon = json.loads(data)
    assert beacon["type"] == "MDC_BEACON"
    assert beacon["host"] == "192.0.2.10" and beacon["port"] == cfg.network.tcp_port
    assert beacon["fp"] == load_certificate(tmp_path / "s").fingerprint
    assert f"127.0.0.1:{dest[1]} sent" in text


def test_no_beacon_modes_says_so(tmp_path: Path) -> None:
    out = io.StringIO()
    # destinations not injected: derived from network.beacon_modes, which is empty here
    assert run_diag(_cfg(tmp_path / "s", "network.beacon_modes=[]"), out, ENV) == 0
    text = out.getvalue()
    assert "network.beacon_modes is empty" in text
    assert "worker command:" in text


def test_cli_diag_runs_instead_of_the_coordinator(tmp_path: Path) -> None:
    state = tmp_path / "state"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "mdc.coordinator",
            "--diag",
            "--set",
            f"security.state_dir={state}",
            "--set",
            f"network.tcp_port={_free_port()}",
            "--set",
            f"dashboard.port={_free_port()}",
            "--set",
            "network.beacon_modes=[]",
            "--output-dir",
            str(tmp_path / "out"),
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "TESAR-Live coordinator diagnostics" in result.stdout
    assert load_certificate(state).fingerprint in result.stdout
    assert not (tmp_path / "out").exists()  # diagnostics never start a coordinator
