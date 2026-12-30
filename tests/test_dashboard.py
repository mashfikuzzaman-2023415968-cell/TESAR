"""Dashboard API, state schema, push loop and backend (spec P11.3, P11.5).

Most tests drive a real dashboard (our HTTP/WS server on a loopback port)
around ``FakeBackend``; the last one runs a real in-process coordinator with
its trusted local worker and starts a job from the dashboard API.
"""

from __future__ import annotations

import asyncio
import io
import json
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from mdc.common.netlog import NetLog
from mdc.coordinator.coordinator import Coordinator
from mdc.coordinator.job import TaskNode, TaskStatus
from mdc.dashboard import Dashboard
from mdc.dashboard.backend import CoordinatorBackend, list_images, resolve_image, tile_code
from mdc.dashboard.web import QUEUE_MAX, PushClient, validate_control
from tests.helpers.dashboard import (
    SAMPLE_STATE,
    FakeBackend,
    authed,
    login,
    post_json,
    running_dashboard,
)
from tests.helpers.http_client import WsClient, request
from tests.helpers.netlog_capture import find, parse_output
from tests.helpers.procs import REPO

JOB = {
    "policy": "tesar",
    "alpha": 0.5,
    "image": "test_512.png",
    "blur_iterations": 4,
    "verification": True,
    "check_all": False,
    "adaptive": True,
}
LAB = ("security.lab_mode=true", "dashboard.demo_controls=true")
STATE_KEYS = {"coordinator", "job", "grid", "tiles", "workers", "metrics", "events", "csrf"}
JOB_KEYS = {
    "status",
    "job_id",
    "policy",
    "alpha",
    "image",
    "elapsed_s",
    "tiles_total",
    "tiles_done",
    "tiles_verified",
    "output_correct",
    "differing_pixels",
    "makespan_s",
    "check_all",
}
WORKER_KEYS = {
    "id",
    "name",
    "device_class",
    "platform",
    "state",
    "trusted",
    "color",
    "rep",
    "lambda",
    "rtt_ms",
    "bw_kbps",
    "battery",
    "slots",
    "inflight",
    "tasks_ok",
    "failed",
    "wrong",
    "energy_pred_j",
    "energy_meas_j",
    "avg_chunk",
    "strikes",
}
METRIC_KEYS = {"speedup_est", "attempts", "verifications", "mismatches", "replicas", "quarantined"}


# ------------------------------------------------------------------ API


async def test_state_has_the_spec_schema_and_the_session_csrf(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        cookie, csrf = await login(fx)
        res = await request(fx.port, "GET", "/api/state", headers=authed(fx, cookie))
        state = res.json()
    assert set(state) == STATE_KEYS
    assert state["csrf"] == csrf and len(csrf) >= 43
    assert set(state["coordinator"]) == set(SAMPLE_STATE["coordinator"])
    assert set(state["job"]) >= JOB_KEYS
    assert set(state["workers"][0]) >= WORKER_KEYS
    assert set(state["metrics"]) >= METRIC_KEYS
    assert set(state["grid"]) == {"rows", "cols", "base_tile", "width", "height"}


async def test_job_start_then_conflict(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        cookie, csrf = await login(fx)
        first = await post_json(fx, "/api/job/start", JOB, cookie, csrf)
        second = await post_json(fx, "/api/job/start", JOB, cookie, csrf)
        assert (first.status, first.json()) == (200, {"ok": True})
        assert (second.status, second.json()) == (409, {"error": "job_running"})
        assert fx.backend.jobs == [JOB]


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"policy": "best"}, "bad_policy"),
        ({"alpha": 1.5}, "bad_alpha"),
        ({"alpha": True}, "bad_alpha"),
        ({"alpha": "0.5"}, "bad_alpha"),
        ({"image": "../etc/passwd"}, "bad_image"),
        ({"image": "missing.png"}, "bad_image"),
        ({"blur_iterations": 0}, "bad_blur_iterations"),
        ({"blur_iterations": 65}, "bad_blur_iterations"),
        ({"blur_iterations": 4.0}, "bad_blur_iterations"),
        ({"verification": "yes"}, "bad_verification"),
        ({"adaptive": 1}, "bad_adaptive"),
        ({"extra": 1}, "bad_fields"),
        ({"check_all": 1}, "bad_check_all"),
        ({"check_all": True, "verification": False}, "bad_check_all"),
    ],
)
async def test_job_body_is_validated_strictly(
    tmp_state_dir: Path, change: dict[str, Any], code: str
) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        cookie, csrf = await login(fx)
        res = await post_json(fx, "/api/job/start", {**JOB, **change}, cookie, csrf)
        assert (res.status, res.json()) == (400, {"error": code})
        assert fx.backend.jobs == []


MATRIX_JOB = {k: v for k, v in JOB.items() if k not in ("image", "blur_iterations")} | {
    "matrix_size": 512
}


@pytest.mark.parametrize(
    ("change", "status", "code"),
    [
        ({}, 200, None),
        ({"matrix_size": 513}, 400, "bad_matrix_size"),
        ({"matrix_size": 4096}, 400, "bad_matrix_size"),
        ({"matrix_size": "512"}, 400, "bad_matrix_size"),
        ({"image": "test_512.png"}, 400, "bad_fields"),  # one kind of job at a time
    ],
)
async def test_matrix_job_body(
    tmp_state_dir: Path, change: dict[str, Any], status: int, code: str | None
) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        cookie, csrf = await login(fx)
        res = await post_json(fx, "/api/job/start", {**MATRIX_JOB, **change}, cookie, csrf)
        assert (res.status, res.json().get("error")) == (status, code)
        assert fx.backend.jobs == ([MATRIX_JOB] if code is None else [])


async def test_state_changes_need_a_json_body(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        cookie, csrf = await login(fx)
        form = await request(
            fx.port,
            "POST",
            "/api/job/start",
            headers=authed(
                fx, cookie, csrf, **{"Content-Type": "application/x-www-form-urlencoded"}
            ),
            body=b"policy=tesar",
        )
        broken = await request(
            fx.port,
            "POST",
            "/api/job/start",
            headers=authed(fx, cookie, csrf, **{"Content-Type": "application/json"}),
            body=b"{not json",
        )
        array = await post_json(fx, "/api/job/start", [1, 2], cookie, csrf)
        assert form.status == 415
        assert broken.status == 400
        assert array.status == 400


async def test_images_list(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        cookie, _ = await login(fx)
        res = await request(fx.port, "GET", "/api/images", headers=authed(fx, cookie))
        assert res.json() == [{"name": "test_512.png", "width": 512, "height": 512}]


async def test_report_and_images_routes(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        cookie, _ = await login(fx)
        headers = authed(fx, cookie)
        out = await request(fx.port, "GET", "/api/output.png", headers=headers)
        inp = await request(fx.port, "GET", "/api/input.png", headers=headers)
        rep = await request(fx.port, "GET", "/api/report", headers=headers)
        assert (out.status, out.header("content-type"), out.body) == (
            200,
            "image/png",
            b"\x89PNG-out",
        )
        assert inp.body == b"\x89PNG-in"
        assert rep.json()["output_correct"] is True
        assert "attachment" in (rep.header("content-disposition") or "")
        fx.backend.output = fx.backend.input = None
        fx.backend.report_data = None
        for path in ("/api/output.png", "/api/input.png", "/api/report"):
            missing = await request(fx.port, "GET", path, headers=headers)
            assert missing.status == 404, path


async def test_pages_redirects_and_static_files(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        root = await request(fx.port, "GET", "/")
        anon = await request(fx.port, "GET", "/dashboard")
        assert (root.status, root.header("location")) == (302, "/dashboard")
        assert (anon.status, anon.header("location")) == (302, "/login")
        cookie, _ = await login(fx)
        page = await request(fx.port, "GET", "/dashboard", headers=authed(fx, cookie))
        assert page.status == 200 and b'id="tilemap"' in page.body
        for name, ctype in (
            ("app.js", "text/javascript"),
            ("theme.js", "text/javascript"),
            ("tokens.css", "text/css"),
            ("favicon.svg", "image/svg+xml"),
        ):
            res = await request(fx.port, "GET", f"/static/{name}")
            assert res.status == 200, name
            assert (res.header("content-type") or "").startswith(ctype)
            assert res.header("cache-control") == "no-cache"
        assert (await request(fx.port, "GET", "/static/nope.js")).status == 404
        assert (await request(fx.port, "GET", "/healthz")).json() == {"ok": True}


async def test_logout_ends_the_session(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        cookie, csrf = await login(fx)
        res = await post_json(fx, "/logout", {}, cookie, csrf)
        assert (res.status, res.header("location")) == (303, "/login")
        assert "Max-Age=0" in (res.header("set-cookie") or "")
        after = await request(fx.port, "GET", "/api/state", headers=authed(fx, cookie))
        assert after.status == 401


async def test_demo_controls_are_forwarded_in_lab_mode(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir, *LAB) as fx:
        cookie, csrf = await login(fx)
        path = "/api/workers/w_phone_a/control"
        ok = await post_json(fx, path, {"action": "set_malicious", "value": 1.0}, cookie, csrf)
        crash = await post_json(fx, path, {"action": "crash"}, cookie, csrf)
        gone = await post_json(
            fx, "/api/workers/w_other/control", {"action": "crash"}, cookie, csrf
        )
        assert ok.status == 200 and crash.status == 200
        assert gone.status == 404
        assert fx.backend.controls == [
            ("w_phone_a", "set_malicious", 1.0),
            ("w_phone_a", "crash", None),
        ]


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"action": "explode"}, 400),
        ({"action": "set_malicious", "value": 2}, 400),
        ({"action": "set_slowdown", "value": 0.5}, 400),
        ({"action": "set_drop"}, 400),
        ({"action": "crash", "value": 1}, 400),
        ({"value": 1}, 400),
        ({"action": "crash", "extra": 1}, 400),
    ],
)
async def test_control_body_is_validated(
    tmp_state_dir: Path, body: dict[str, Any], status: int
) -> None:
    async with running_dashboard(tmp_state_dir, *LAB) as fx:
        cookie, csrf = await login(fx)
        res = await post_json(fx, "/api/workers/w_phone_a/control", body, cookie, csrf)
        assert res.status == status
        assert fx.backend.controls == []


def test_validate_control_accepts_every_action() -> None:
    assert validate_control({"action": "crash"}) == ("crash", None)
    assert validate_control({"action": "leave"}) == ("leave", None)
    assert validate_control({"action": "set_slowdown", "value": 3}) == ("set_slowdown", 3.0)
    assert validate_control({"action": "set_drop", "value": 0}) == ("set_drop", 0.0)


async def test_dashboard_started_event_and_listen_line(tmp_state_dir: Path) -> None:
    stream = io.StringIO()
    netlog = NetLog("coord", level="normal", color="never", stream=stream)
    try:
        async with running_dashboard(tmp_state_dir, netlog=netlog) as fx:
            port = fx.port
            assert fx.events == [
                {"type": "dashboard_started", "host": "127.0.0.1", "port": port, "tls": False}
            ]
            assert fx.dashboard.url == f"http://127.0.0.1:{port}/"
    finally:
        netlog.close()
    assert find(parse_output(stream.getvalue()), "LISTEN", tls="off")


# ------------------------------------------------------------------ push loop


async def test_push_loop_snapshot_first_then_events_and_state(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir, "dashboard.push_interval_s=0.05") as fx:
        cookie, csrf = await login(fx)
        res, ws = await WsClient.connect(fx.port, cookie=cookie)
        assert res.status == 101 and ws is not None
        try:
            first = await ws.recv_json()
            assert first["kind"] == "snapshot"
            assert set(first["data"]) == STATE_KEYS and first["data"]["csrf"] == csrf
            fx.backend.emit({"type": "worker_connected", "worker_id": "w_x"})
            kinds: dict[str, Any] = {}
            while not {"event", "state"} <= set(kinds):
                msg = await ws.recv_json()
                kinds.setdefault(msg["kind"], msg["data"])
            assert kinds["event"] == {"type": "worker_connected", "worker_id": "w_x"}
            state = kinds["state"]
            assert {"job", "workers", "metrics", "tiles_changed", "dropped"} <= set(state)
            assert state["dropped"] == 0
        finally:
            await ws.close()


async def test_events_from_worker_threads_reach_the_browser(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        cookie, _ = await login(fx)
        _, ws = await WsClient.connect(fx.port, cookie=cookie)
        assert ws is not None
        try:
            await ws.recv_json()  # snapshot
            thread = threading.Thread(target=fx.backend.emit, args=({"type": "from_thread"},))
            thread.start()
            thread.join()
            msg = await ws.recv_json()
            assert msg == {"kind": "event", "data": {"type": "from_thread"}}
        finally:
            await ws.close()


class _FakeWs:
    closed = False
    dropped = 0


def test_slow_client_queue_is_bounded_and_counts_drops() -> None:
    client = PushClient(_FakeWs())  # type: ignore[arg-type]
    for i in range(QUEUE_MAX + 5):
        client.offer_event({"type": "e", "i": i})
    assert len(client.queue) == QUEUE_MAX
    assert client.dropped == 5
    assert client.ws.dropped == 5
    assert client.queue[0]["data"]["i"] == 0  # oldest kept, delivered first
    full_calls: list[int] = []

    def full_grid() -> dict[str, Any]:
        full_calls.append(1)
        return {"grid": {"rows": 1, "cols": 1}, "tiles": [["v", 0, True, 1]]}

    # State messages share the bound: a full queue drops them too and marks a resync.
    client.offer_state({"job": {}}, full_grid)
    assert len(client.queue) == QUEUE_MAX
    assert client.dropped == 6
    assert client.resync
    client.queue.popleft()
    client.offer_state({"job": {}, "tiles_changed": []}, full_grid)
    assert client.queue[-1] == {
        "kind": "state",
        "data": {
            "job": {},
            "tiles_changed": [],
            "dropped": 6,
            "grid": {"rows": 1, "cols": 1},
            "tiles": [["v", 0, True, 1]],
        },
    }
    assert not client.resync
    client.queue.popleft()
    client.offer_state({"job": {}}, full_grid)
    assert client.queue[-1] == {"kind": "state", "data": {"job": {}, "dropped": 6}}
    assert len(full_calls) == 1  # the whole grid is built only for the resync


async def test_a_client_that_stops_reading_is_dropped(tmp_state_dir: Path) -> None:
    """A stalled reader cannot hold a send (and the queue) forever: dropped after the timeout."""
    async with running_dashboard(tmp_state_dir, ws_ping_s=20.0, ws_timeout_s=0.5) as fx:
        cookie, _ = await login(fx)
        _, ws = await WsClient.connect(fx.port, cookie=cookie)
        assert ws is not None
        try:
            for _ in range(50):
                if fx.dashboard.app.clients:
                    break
                await asyncio.sleep(0.02)
            assert fx.dashboard.app.clients
            # ~30 MB never read: more than every socket buffer on the way can hold.
            filler = "x" * 30_000
            for i in range(QUEUE_MAX):
                fx.backend.emit({"type": "bulk", "i": i, "pad": filler})
            for _ in range(250):
                if not fx.dashboard.app.clients:
                    break
                await asyncio.sleep(0.02)
            assert not fx.dashboard.app.clients
        finally:
            await ws.close()


async def test_too_many_websockets_get_503(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir, "dashboard.max_ws_clients=1") as fx:
        cookie, _ = await login(fx)
        _, first = await WsClient.connect(fx.port, cookie=cookie)
        assert first is not None
        try:
            await first.recv_json()
            res, second = await WsClient.connect(fx.port, cookie=cookie)
            assert res.status == 503 and second is None
        finally:
            await first.close()


async def test_a_failing_state_update_does_not_stop_the_push_loop(tmp_state_dir: Path) -> None:
    backend = FakeBackend()
    calls = {"n": 0}
    original = backend.state_update

    def flaky() -> dict[str, Any]:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient")
        return original()

    backend.state_update = flaky  # type: ignore[method-assign]
    async with running_dashboard(
        tmp_state_dir, "dashboard.push_interval_s=0.05", backend=backend
    ) as fx:
        cookie, _ = await login(fx)
        _, ws = await WsClient.connect(fx.port, cookie=cookie)
        assert ws is not None
        try:
            await ws.recv_json()
            assert (await ws.recv_json())["kind"] == "state"
        finally:
            await ws.close()
    assert calls["n"] >= 2


# ------------------------------------------------------------------ backend units


def _task(status: TaskStatus, verified: bool = False) -> TaskNode:
    return TaskNode("s1_r00_c00", 1, "img_tile", [], status=status, verified=verified)


def test_tile_codes() -> None:
    now = 100.0
    assert tile_code(_task(TaskStatus.PENDING), False, 0.0, now) == "p"
    assert tile_code(_task(TaskStatus.READY), True, 0.0, now) == "r"
    assert tile_code(_task(TaskStatus.DONE), False, 0.0, now) == "d"
    assert tile_code(_task(TaskStatus.DONE, verified=True), False, 0.0, now) == "v"
    assert tile_code(_task(TaskStatus.VERIFYING), True, 0.0, now) == "y"
    assert tile_code(_task(TaskStatus.INVALIDATED), False, 0.0, now) == "i"
    assert tile_code(_task(TaskStatus.DONE, verified=True), False, now + 0.5, now) == "w"


def _png(path: Path, size: tuple[int, int]) -> None:
    Image.new("L", size).save(path)


def test_image_list_follows_the_path_rules(tmp_path: Path) -> None:
    images = tmp_path / "images"
    images.mkdir()
    _png(images / "a.png", (16, 8))
    _png(images / "b.jpeg", (4, 4))
    (images / "notes.txt").write_text("x")
    (images / "broken.png").write_bytes(b"not an image")
    outside = tmp_path / "secret.png"
    _png(outside, (2, 2))
    (images / "link.png").symlink_to(outside)
    (images / "sub").mkdir()
    listed = list_images(images)
    assert listed == [
        {"name": "a.png", "width": 16, "height": 8},
        {"name": "b.jpeg", "width": 4, "height": 4},
    ]
    assert resolve_image(images, "a.png") == (images / "a.png").resolve()
    for bad in ("link.png", "../secret.png", "notes.txt", "sub", "", "..", "a/b.png", "x.png"):
        assert resolve_image(images, bad) is None, bad
    assert list_images(tmp_path / "missing") == []


def test_oversized_images_are_not_listed(tmp_path: Path) -> None:
    _png(tmp_path / "wide.png", (8193, 1))
    assert list_images(tmp_path) == []


# ------------------------------------------------------------------ real coordinator

StartCoordinator = Callable[..., Awaitable[Coordinator]]
SMALL_JOB = (
    f"job.image_path={REPO / 'data/images/test_512.png'}",
    "job.blur_radius=1",
    "job.base_tile=128",
)


@pytest.mark.integration
@pytest.mark.timeout(120)
async def test_dashboard_runs_a_job_on_a_real_coordinator(
    coordinator: StartCoordinator, tmp_state_dir: Path
) -> None:
    coord = await coordinator(
        *SMALL_JOB, "dashboard.port=0", "dashboard.push_interval_s=0.1", local_worker=True
    )
    await coord.wait_for_workers(0, 60)
    assert coord.local_active()
    backend = CoordinatorBackend(coord, REPO / "data" / "images", name="test-coord")
    dashboard = Dashboard(coord.cfg, backend, events=coord.events)
    await dashboard.start()
    try:
        token = (tmp_state_dir / "admin_token").read_text().strip()
        origin = f"http://127.0.0.1:{dashboard.port}"
        login_res = await request(
            dashboard.port,
            "POST",
            "/login",
            headers={"Origin": origin, "Content-Type": "application/json"},
            body=json.dumps({"token": token}).encode(),
        )
        cookie = login_res.cookie("mdc_session")
        headers = {"Cookie": f"mdc_session={cookie}", "Origin": origin}
        idle = (await request(dashboard.port, "GET", "/api/state", headers=headers)).json()
        assert idle["job"]["status"] == "idle" and idle["tiles"] == []
        assert idle["coordinator"]["name"] == "test-coord"
        assert any(w["trusted"] for w in idle["workers"])
        names = [
            i["name"]
            for i in (await request(dashboard.port, "GET", "/api/images", headers=headers)).json()
        ]
        assert "test_512.png" in names

        _, ws = await WsClient.connect(dashboard.port, cookie=cookie)
        assert ws is not None
        try:
            assert (await ws.recv_json())["kind"] == "snapshot"
            body = {**JOB, "policy": "local", "blur_iterations": 2}
            start = await request(
                dashboard.port,
                "POST",
                "/api/job/start",
                headers={**headers, "X-MDC-CSRF": idle["csrf"], "Content-Type": "application/json"},
                body=json.dumps(body).encode(),
            )
            assert start.status == 200, start.body
            seen_events: set[str] = set()
            grid_seen = False
            final: dict[str, Any] | None = None
            async with asyncio.timeout(90):
                # Until both arrived: the state tick may push "finished" just before the
                # job_finished event (the event's fan-out runs one loop iteration later).
                while final is None or "job_finished" not in seen_events:
                    msg = await ws.recv_json(timeout=30)
                    if msg["kind"] == "event":
                        seen_events.add(msg["data"]["type"])
                    elif msg["kind"] == "state":
                        grid_seen = grid_seen or bool(msg["data"].get("tiles"))
                        if final is None and msg["data"]["job"]["status"] == "finished":
                            final = msg["data"]
        finally:
            await ws.close()
        assert {"job_started", "job_finished", "attempt_sent"} <= seen_events
        assert grid_seen
        assert final is not None and final["job"]["output_correct"] is True
        assert final["job"]["tiles_done"] == final["job"]["tiles_total"] == 16
        assert coord.cfg.scheduler.policy == "local"
        assert coord.cfg.job.blur_iterations == 2
        state = (await request(dashboard.port, "GET", "/api/state", headers=headers)).json()
        assert {t[0] for t in state["tiles"]} <= {"d", "v"}
        assert state["grid"] == {
            "rows": 4,
            "cols": 4,
            "base_tile": 128,
            "width": 512,
            "height": 512,
        }
        out = await request(dashboard.port, "GET", "/api/output.png", headers=headers)
        inp = await request(dashboard.port, "GET", "/api/input.png", headers=headers)
        rep = await request(dashboard.port, "GET", "/api/report", headers=headers)
        assert out.body.startswith(b"\x89PNG") and inp.body.startswith(b"\x89PNG")
        assert rep.json()["output_correct"] is True
    finally:
        await dashboard.stop()


# ------------------------------------------------------------------ coordinator hooks


async def test_dashboard_job_overrides_are_validated(coordinator: StartCoordinator) -> None:
    from mdc.common.config import ConfigError  # noqa: PLC0415

    coord = await coordinator()
    with pytest.raises(ValueError, match="not a dashboard job setting"):
        coord.start_dashboard_job({"security.lab_mode": True})
    with pytest.raises(ConfigError):
        coord.start_dashboard_job({"scheduler.alpha": 2.0})
    assert coord.cfg.scheduler.alpha == 0.5  # nothing was applied
    assert coord.job_status == "idle"


async def test_stop_ends_a_running_dashboard_job(coordinator: StartCoordinator) -> None:
    # No worker at all: the job can only end because stop() cancels it.
    coord = await coordinator("job.base_tile=256")
    coord.start_dashboard_job({"job.image_path": str(REPO / "data/images/test_512.png")})
    async with asyncio.timeout(30):
        while coord.job is None or coord.job.start_t is None:  # noqa: ASYNC110 - no event for it
            await asyncio.sleep(0.02)
        await coord.stop()
    assert coord.job_status == "failed"
    assert coord.job is None
    names = {t.get_coro().__qualname__ for t in asyncio.all_tasks()}  # type: ignore[union-attr]
    assert not any("_run_dashboard_job" in name for name in names)


async def test_demo_control_refuses_the_trusted_worker(coordinator: StartCoordinator) -> None:
    coord = await coordinator(local_worker=True)
    await coord.wait_for_workers(0, 60)
    local = next(r for r in coord.registry if r.trusted)
    with pytest.raises(PermissionError):
        await coord.send_control(local.worker_id, "crash", None)
    assert await coord.send_control("w_unknown", "crash", None) is False


async def test_cli_prints_the_dashboard_url_and_token_file_only(
    coordinator: StartCoordinator, tmp_state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from mdc.coordinator.__main__ import start_dashboard  # noqa: PLC0415

    coord = await coordinator("dashboard.port=0")
    dashboard = await start_dashboard(coord, coord.cfg)
    try:
        out = capsys.readouterr().out
        token = (tmp_state_dir / "admin_token").read_text().strip()
        assert f"http://127.0.0.1:{dashboard.port}/" in out
        assert str(tmp_state_dir / "admin_token") in out
        assert token not in out
    finally:
        await dashboard.stop()
