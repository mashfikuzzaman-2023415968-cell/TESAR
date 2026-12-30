"""Fake coordinator backend and a running-dashboard helper for tests (spec P11.5).

``FakeBackend`` implements :class:`mdc.dashboard.backend.Backend` with canned
data that follows the P11.3 state schema, records what the dashboard asked
for (jobs, controls) and lets a test emit events as the coordinator would.

``running_dashboard()`` starts a real :class:`mdc.dashboard.Dashboard` (our
HTTP/WS server on a free loopback port) around a backend, and ``login()``
gets a session cookie and CSRF token through the real login route.
"""

from __future__ import annotations

import contextlib
import copy
import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mdc.common.config import Config, load_config
from mdc.coordinator.security_log import SECURITY_EVENTS
from mdc.dashboard import Dashboard
from mdc.dashboard.backend import JobRunningError
from tests.helpers.http_client import origin, request

SAMPLE_STATE: dict[str, Any] = {
    "coordinator": {
        "name": "lab-laptop",
        "address": "192.168.0.10:50010",
        "fingerprint_short": "642fca8dcb6a6b35",
        "version": "0.1.0",
        "lab_mode": False,
        "demo_controls": False,
    },
    "job": {
        "status": "running",
        "job_id": "j_test",
        "policy": "tesar",
        "alpha": 0.5,
        "image": "test_512.png",
        "elapsed_s": 1.5,
        "tiles_total": 4,
        "tiles_done": 1,
        "tiles_verified": 0,
        "output_correct": None,
        "differing_pixels": None,
        "makespan_s": None,
        "check_all": False,
    },
    "grid": {"rows": 2, "cols": 2, "base_tile": 256, "width": 512, "height": 512},
    "tiles": [["d", 0, 0, 1], ["r", 1, 0, 1], ["p", -1, 0, 0], ["p", -1, 0, 0]],
    "workers": [
        {
            "id": "w_phone_a",
            "name": "phone-a",
            "device_class": "phone",
            "platform": "android",
            "state": "ACTIVE",
            "trusted": False,
            "color": 0,
            "rep": 0.83,
            "lambda": 0.004,
            "rtt_ms": 12.1,
            "bw_kbps": 5400,
            "battery": {"pct": 87, "charging": False},
            "slots": 1,
            "inflight": 1,
            "tasks_ok": 40,
            "failed": 1,
            "wrong": 0,
            "energy_pred_j": 31.2,
            "energy_meas_j": 28.9,
            "avg_chunk": 3.4,
            "strikes": 0,
        }
    ],
    "metrics": {
        "speedup_est": 2.7,
        "attempts": {"ok": 1, "timeout": 0, "lost": 0, "error": 0, "late": 0},
        "verifications": 0,
        "mismatches": 0,
        "replicas": 0,
        "quarantined": 0,
    },
    "events": [],
}

IMAGES = [{"name": "test_512.png", "width": 512, "height": 512}]
EventCallback = Callable[[dict[str, Any]], None]


class FakeBackend:
    """Canned :class:`~mdc.dashboard.backend.Backend` for HTTP/WS tests."""

    def __init__(self) -> None:
        self.state_data = copy.deepcopy(SAMPLE_STATE)
        self.update_data: dict[str, Any] = {
            "job": self.state_data["job"],
            "workers": self.state_data["workers"],
            "metrics": self.state_data["metrics"],
            "tiles_changed": [[2, "r", 0, 0, 1]],
        }
        self.images_list = list(IMAGES)
        self.running = False
        self.jobs: list[dict[str, Any]] = []
        self.controls: list[tuple[str, str, float | None]] = []
        self.connected = {"w_phone_a"}
        self.trusted = {"w_local"}
        self.output: bytes | None = b"\x89PNG-out"
        self.input: bytes | None = b"\x89PNG-in"
        self.report_data: dict[str, Any] | None = {"job_id": "j_test", "output_correct": True}
        self.subscribers: list[EventCallback] = []
        self.fail_state = False

    def state(self) -> dict[str, Any]:
        if self.fail_state:
            raise RuntimeError("secret internal detail /home/user/.mdc")
        return copy.deepcopy(self.state_data)

    def state_update(self) -> dict[str, Any]:
        return copy.deepcopy(self.update_data)

    async def images(self) -> list[dict[str, Any]]:
        return list(self.images_list)

    async def start_job(self, params: dict[str, Any]) -> None:
        if self.running:
            raise JobRunningError("a job is already running")
        self.running = True
        self.jobs.append(params)

    async def control(self, worker_id: str, action: str, value: float | None) -> bool:
        if worker_id in self.trusted:
            raise PermissionError("trusted")
        if worker_id not in self.connected:
            return False
        self.controls.append((worker_id, action, value))
        return True

    async def output_png(self) -> bytes | None:
        return self.output

    async def input_png(self) -> bytes | None:
        return self.input

    async def report(self) -> dict[str, Any] | None:
        return self.report_data

    def subscribe(self, callback: EventCallback) -> None:
        self.subscribers.append(callback)

    def unsubscribe(self, callback: EventCallback) -> None:
        if callback in self.subscribers:
            self.subscribers.remove(callback)

    def emit(self, event: dict[str, Any]) -> None:
        """Deliver an event to the dashboard as the coordinator's event log would."""
        for callback in list(self.subscribers):
            callback(event)


class SpySecurityLog:
    """Records security events; refuses types outside the audit whitelist."""

    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def emit(self, event_type: str, **fields: Any) -> dict[str, Any] | None:
        if event_type not in SECURITY_EVENTS:
            raise ValueError(f"unknown security event type {event_type!r}")
        record = {"type": event_type, **fields}
        self.records.append(record)
        return record

    def types(self) -> list[str]:
        return [r["type"] for r in self.records]


@dataclass
class DashFixture:
    """A running dashboard and the things a test needs to talk to it."""

    dashboard: Dashboard
    backend: FakeBackend
    security: SpySecurityLog
    token: str
    cfg: Config
    events: list[dict[str, Any]] = field(default_factory=list)

    @property
    def port(self) -> int:
        return self.dashboard.port

    @property
    def origin(self) -> str:
        return origin(self.port)


class EventSink:
    """Stand-in event logger for ``dashboard_started``."""

    def __init__(self, sink: list[dict[str, Any]]) -> None:
        self.sink = sink

    def emit(self, type: str, **fields: Any) -> dict[str, Any]:
        event = {"type": type, **fields}
        self.sink.append(event)
        return event


def dashboard_config(state_dir: Path, *overrides: str) -> Config:
    """A validated config with the dashboard on a free loopback port."""
    return load_config(None, [f"security.state_dir={state_dir}", "dashboard.port=0", *overrides])


@contextlib.asynccontextmanager
async def running_dashboard(
    state_dir: Path,
    *overrides: str,
    backend: FakeBackend | None = None,
    netlog: Any = None,
    ws_ping_s: float = 20.0,
    ws_timeout_s: float = 40.0,
) -> AsyncIterator[DashFixture]:
    """Start a dashboard around ``backend`` (a :class:`FakeBackend` by default)."""
    cfg = dashboard_config(state_dir, *overrides)
    backend = backend or FakeBackend()
    security = SpySecurityLog()
    events: list[dict[str, Any]] = []
    dashboard = Dashboard(
        cfg,
        backend,
        netlog=netlog,
        security_log=security,
        events=EventSink(events),
        ws_ping_s=ws_ping_s,
        ws_timeout_s=ws_timeout_s,
    )
    await dashboard.start()
    token = (state_dir / "admin_token").read_text().strip()
    try:
        yield DashFixture(dashboard, backend, security, token, cfg, events)
    finally:
        await dashboard.stop()


async def login_cookie(fx: DashFixture) -> str:
    """Log in through ``POST /login`` (JSON); return the session cookie only."""
    resp = await request(
        fx.port,
        "POST",
        "/login",
        headers={"Origin": fx.origin, "Content-Type": "application/json"},
        body=json.dumps({"token": fx.token}).encode(),
    )
    if resp.status != 200:
        raise AssertionError(f"login failed: {resp.status} {resp.body!r}")
    cookie = resp.cookie("mdc_session")
    if cookie is None:
        raise AssertionError("no session cookie")
    return cookie


async def login(fx: DashFixture) -> tuple[str, str]:
    """Log in and read the CSRF token from ``/api/state``: ``(session cookie, csrf token)``."""
    cookie = await login_cookie(fx)
    state = await request(fx.port, "GET", "/api/state", headers={"Cookie": f"mdc_session={cookie}"})
    return cookie, state.json()["csrf"]


def authed(fx: DashFixture, cookie: str, csrf: str | None = None, **extra: str) -> dict[str, str]:
    """Headers of a logged-in same-origin request (with CSRF when given)."""
    headers = {"Cookie": f"mdc_session={cookie}", "Origin": fx.origin}
    if csrf is not None:
        headers["X-MDC-CSRF"] = csrf
    headers.update(extra)
    return headers


async def post_json(fx: DashFixture, path: str, body: object, cookie: str, csrf: str | None) -> Any:
    """POST a JSON body as a logged-in browser would."""
    return await request(
        fx.port,
        "POST",
        path,
        headers=authed(fx, cookie, csrf, **{"Content-Type": "application/json"}),
        body=json.dumps(body).encode(),
    )
