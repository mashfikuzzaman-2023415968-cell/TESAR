"""S.9 dashboard controls: auth, sessions, CSRF, Origin/Host, headers, websocket, demo
controls, HTTPS off loopback and the admin token (spec G.3 row 11)."""

from __future__ import annotations

import asyncio
import io
import json
import os
import ssl
import stat
from pathlib import Path

import pytest

from mdc.common.config import ConfigError, load_config
from mdc.common.netlog import NetLog
from mdc.common.statedir import InsecurePermissionsError
from mdc.common.tls import server_context
from mdc.coordinator.certs import CertInfo
from mdc.dashboard import Dashboard, DashboardRefused
from mdc.dashboard.auth import (
    LoginLimiter,
    OriginPolicy,
    SessionStore,
    clear_cookie,
    csrf_matches,
    ensure_admin_token,
    session_cookie,
    token_matches,
)
from mdc.dashboard.headers import CSP
from tests.helpers.dashboard import (
    FakeBackend,
    authed,
    dashboard_config,
    login,
    login_cookie,
    post_json,
    running_dashboard,
)
from tests.helpers.http_client import WsClient, parse_response, request

pytestmark = pytest.mark.security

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
GET_API = ["/api/state", "/api/images", "/api/output.png", "/api/input.png", "/api/report"]
POST_ROUTES = [
    ("/api/job/start", JOB),
    ("/api/workers/w_phone_a/control", {"action": "crash"}),
    ("/logout", {}),
]


# ------------------------------------------------------------------ authentication


@pytest.mark.parametrize("path", GET_API)
async def test_every_api_read_needs_a_session(tmp_state_dir: Path, path: str) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        res = await request(fx.port, "GET", path)
        assert (res.status, res.json()) == (401, {"error": "unauthorized"})


@pytest.mark.parametrize(("path", "body"), POST_ROUTES)
async def test_every_state_change_needs_a_session(
    tmp_state_dir: Path, path: str, body: object
) -> None:
    async with running_dashboard(tmp_state_dir, *LAB) as fx:
        res = await request(
            fx.port,
            "POST",
            path,
            headers={"Origin": fx.origin, "Content-Type": "application/json", "X-MDC-CSRF": "x"},
            body=json.dumps(body).encode(),
        )
        assert res.status == 401
        assert fx.backend.jobs == [] and fx.backend.controls == []


async def test_websocket_needs_a_session(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        res, ws = await WsClient.connect(fx.port, cookie=None)
        assert res.status == 401 and ws is None
        res, ws = await WsClient.connect(fx.port, cookie="forged-session-id")
        assert res.status == 401 and ws is None


async def test_wrong_token_form_and_json(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        form = await request(
            fx.port,
            "POST",
            "/login",
            headers={"Origin": fx.origin, "Content-Type": "application/x-www-form-urlencoded"},
            body=b"token=wrong",
        )
        as_json = await request(
            fx.port,
            "POST",
            "/login",
            headers={"Origin": fx.origin, "Content-Type": "application/json"},
            body=b'{"token": 12}',
        )
        empty = await request(
            fx.port,
            "POST",
            "/login",
            headers={"Origin": fx.origin, "Content-Type": "application/x-www-form-urlencoded"},
            body=b"\xff\xfe",
        )
        assert (form.status, form.header("location")) == (303, "/login?failed=1")
        assert form.header("set-cookie") is None
        assert (as_json.status, as_json.json()) == (401, {"error": "bad_token"})
        assert empty.status == 303
        assert fx.security.types().count("dashboard_login_failed") == 3


async def test_form_login_sets_a_strict_http_only_cookie(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        res = await request(
            fx.port,
            "POST",
            "/login",
            headers={"Origin": fx.origin, "Content-Type": "application/x-www-form-urlencoded"},
            body=f"token={fx.token}".encode(),
        )
        assert (res.status, res.header("location")) == (303, "/dashboard")
        cookie = res.header("set-cookie") or ""
        for attribute in ("HttpOnly", "SameSite=Strict", "Path=/", "Max-Age=28800"):
            assert attribute in cookie
        assert "Secure" not in cookie  # plain HTTP on loopback
        sid = res.cookie("mdc_session") or ""
        assert len(sid) >= 43  # 32 random bytes


async def test_login_rate_limit_applies_even_to_the_right_token(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir, "dashboard.login_rate_limit_per_min=3") as fx:
        for _ in range(3):
            await login_cookie(fx)
        res = await request(
            fx.port,
            "POST",
            "/login",
            headers={"Origin": fx.origin, "Content-Type": "application/json"},
            body=json.dumps({"token": fx.token}).encode(),
        )
        assert res.status == 429
        assert res.header("set-cookie") is None
        assert "dashboard_login_failed" in fx.security.types()


async def test_sessions_are_independent_and_random(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        (c1, t1), (c2, t2) = await login(fx), await login(fx)
        assert c1 != c2 and t1 != t2
        # The CSRF token of one session does not work with another session's cookie.
        res = await post_json(fx, "/api/job/start", JOB, c1, t2)
        assert res.status == 403


def test_session_expiry_and_bounds() -> None:
    now = [1000.0]
    store = SessionStore(ttl_s=10, clock=lambda: now[0])
    session = store.create()
    assert store.get(session.sid) is session
    assert store.get(None) is None and store.get("unknown") is None
    now[0] += 10
    assert store.get(session.sid) is None
    assert len(store) == 0
    sessions = [store.create() for _ in range(70)]
    assert len(store) == 64
    assert store.get(sessions[0].sid) is None  # the oldest login was dropped
    store.end(sessions[-1].sid)
    assert store.get(sessions[-1].sid) is None


def test_cookie_and_secret_helpers() -> None:
    store = SessionStore(ttl_s=60)
    session = store.create()
    assert "Secure" in session_cookie(session, 60, secure=True)
    assert "Secure" in clear_cookie(secure=True) and "Max-Age=0" in clear_cookie(secure=False)
    assert csrf_matches(session, session.csrf)
    assert not csrf_matches(session, None) and not csrf_matches(session, session.csrf + "x")
    assert token_matches("abc", "abc") and not token_matches("abc", "abd")


def test_login_limiter_bounds_its_memory() -> None:
    limiter = LoginLimiter(per_minute=2, clock=lambda: 0.0)
    assert limiter.allow("a") and limiter.allow("a") and not limiter.allow("a")
    for i in range(1100):
        limiter.allow(f"10.0.{i // 256}.{i % 256}")
    assert len(limiter._counters) <= 1024


# ------------------------------------------------------------------ CSRF and Origin


@pytest.mark.parametrize(("path", "body"), POST_ROUTES)
async def test_missing_or_wrong_csrf_is_refused(
    tmp_state_dir: Path, path: str, body: object
) -> None:
    async with running_dashboard(tmp_state_dir, *LAB) as fx:
        cookie, csrf = await login(fx)
        missing = await post_json(fx, path, body, cookie, None)
        wrong = await post_json(fx, path, body, cookie, csrf[:-2] + "xx")
        assert (missing.status, missing.json()) == (403, {"error": "bad_csrf"})
        assert wrong.status == 403
        assert fx.security.types().count("csrf_rejected") == 2
        assert fx.backend.jobs == [] and fx.backend.controls == []


@pytest.mark.parametrize("bad_origin", ["http://evil.example", "null", None, "http://127.0.0.1:1"])
@pytest.mark.parametrize(("path", "body"), [*POST_ROUTES, ("/login", {"token": "x"})])
async def test_foreign_null_or_missing_origin_is_refused(
    tmp_state_dir: Path, path: str, body: object, bad_origin: str | None
) -> None:
    async with running_dashboard(tmp_state_dir, *LAB) as fx:
        cookie, csrf = await login(fx)
        headers = {
            "Cookie": f"mdc_session={cookie}",
            "X-MDC-CSRF": csrf,
            "Content-Type": "application/json",
        }
        if bad_origin is not None:
            headers["Origin"] = bad_origin
        res = await request(fx.port, "POST", path, headers=headers, body=json.dumps(body).encode())
        assert (res.status, res.json()) == (403, {"error": "bad_origin"})
        assert "origin_rejected" in fx.security.types()
        assert fx.backend.jobs == [] and fx.backend.controls == []


async def test_websocket_needs_the_dashboard_origin(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        cookie = await login_cookie(fx)
        for origin in ("http://evil.example", "null", None):
            res, ws = await WsClient.connect(fx.port, cookie=cookie, origin_header=origin)
            assert res.status == 403 and ws is None, origin
        res, ws = await WsClient.connect(fx.port, cookie=cookie)
        assert res.status == 101 and ws is not None
        try:
            assert (await ws.recv_json())["kind"] == "snapshot"
        finally:
            await ws.close()


# ------------------------------------------------------------------ Host header


@pytest.mark.parametrize(
    "host", ["evil.example", "evil.example:{port}", "127.0.0.1", None, "[::1]:1"]
)
async def test_foreign_host_header_is_refused(tmp_state_dir: Path, host: str | None) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        value = host.format(port=fx.port) if host else None
        res = await request(fx.port, "GET", "/healthz", host=value)
        assert (res.status, res.json()) == (400, {"error": "bad_host"})
        assert "host_rejected" in fx.security.types()


async def test_localhost_and_loopback_hosts_are_accepted(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        for host in (f"localhost:{fx.port}", f"127.0.0.1:{fx.port}", f"LOCALHOST:{fx.port}"):
            res = await request(fx.port, "GET", "/healthz", host=host)
            assert res.status == 200, host


def test_origin_policy_default_ports() -> None:
    http80 = OriginPolicy("127.0.0.1", 80, tls=False)
    assert http80.host_ok("localhost") and http80.origin_ok("http://localhost")
    https = OriginPolicy("lab.local", 8443, tls=True)
    assert https.origin_ok("https://lab.local:8443") and not https.origin_ok(
        "http://lab.local:8443"
    )
    assert https.host_ok("lab.local:8443") and not https.host_ok("lab.local")
    v6 = OriginPolicy("::1", 8080, tls=False)
    assert v6.host_ok("[::1]:8080")


# ------------------------------------------------------------------ headers


async def test_security_headers_on_every_kind_of_response(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        cookie = await login_cookie(fx)
        responses = [
            await request(fx.port, "GET", "/login"),
            await request(fx.port, "GET", "/"),
            await request(fx.port, "GET", "/api/state"),
            await request(fx.port, "GET", "/api/state", headers=authed(fx, cookie)),
            await request(fx.port, "GET", "/static/app.js"),
            await request(fx.port, "GET", "/nope"),
        ]
        for res in responses:
            assert res.header("content-security-policy") == CSP, res.status
            assert res.header("x-content-type-options") == "nosniff"
            assert res.header("x-frame-options") == "DENY"
            assert res.header("referrer-policy") == "same-origin"
            assert res.header("cross-origin-opener-policy") == "same-origin"
        assert responses[3].header("cache-control") == "no-store"


def test_csp_has_no_unsafe_directives() -> None:
    assert "unsafe-inline" not in CSP and "unsafe-eval" not in CSP
    for directive in (
        "default-src 'self'",
        "script-src 'self'",
        "frame-ancestors 'none'",
        "base-uri 'none'",
        "form-action 'self'",
    ):
        assert directive in CSP


# ------------------------------------------------------------------ demo controls


async def test_demo_controls_are_refused_outside_lab_mode(tmp_state_dir: Path) -> None:
    for overrides in ((), ("security.lab_mode=true",)):
        async with running_dashboard(tmp_state_dir, *overrides) as fx:
            cookie, csrf = await login(fx)
            res = await post_json(
                fx, "/api/workers/w_phone_a/control", {"action": "crash"}, cookie, csrf
            )
            assert (res.status, res.json()) == (403, {"error": "demo_controls_disabled"})
            assert fx.backend.controls == []


async def test_trusted_local_worker_is_never_controllable(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir, *LAB) as fx:
        cookie, csrf = await login(fx)
        res = await post_json(fx, "/api/workers/w_local/control", {"action": "crash"}, cookie, csrf)
        bad_id = await post_json(
            fx, "/api/workers/w%20x/control", {"action": "crash"}, cookie, csrf
        )
        assert (res.status, res.json()) == (403, {"error": "not_controllable"})
        assert bad_id.status == 400
        assert fx.backend.controls == []


def test_demo_controls_config_needs_lab_mode(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="lab_mode"):
        load_config(None, [f"security.state_dir={tmp_path}", "dashboard.demo_controls=true"])


# ------------------------------------------------------------------ HTTPS off loopback


def test_non_loopback_dashboard_without_tls_refuses_to_start(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="HTTPS"):
        load_config(
            None,
            [
                f"security.state_dir={tmp_path}",
                "network.coordinator_bind=127.0.0.1",
                "dashboard.host=0.0.0.0",
                "security.tls=false",
            ],
            insecure_dev=True,
        )
    cfg = load_config(None, [f"security.state_dir={tmp_path}", "dashboard.host=0.0.0.0"])
    with pytest.raises(DashboardRefused, match="HTTPS"):
        Dashboard(cfg, FakeBackend())  # no SSLContext


async def test_https_dashboard_marks_cookies_secure(
    tmp_state_dir: Path, tls_cert: CertInfo
) -> None:
    cfg = dashboard_config(tmp_state_dir)
    dashboard = Dashboard(
        cfg, FakeBackend(), ssl_ctx=server_context(tls_cert.cert_path, tls_cert.key_path)
    )
    await dashboard.start()
    try:
        assert dashboard.url.startswith("https://")
        client = ssl.create_default_context()
        client.check_hostname = False
        client.verify_mode = ssl.CERT_NONE  # the test only checks what the server sends
        token = (tmp_state_dir / "admin_token").read_text().strip()
        body = json.dumps({"token": token}).encode()
        reader, writer = await asyncio.open_connection("127.0.0.1", dashboard.port, ssl=client)
        try:
            writer.write(
                (
                    f"POST /login HTTP/1.1\r\nHost: 127.0.0.1:{dashboard.port}\r\n"
                    f"Origin: https://127.0.0.1:{dashboard.port}\r\n"
                    f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
                ).encode()
                + body
            )
            await writer.drain()
            async with asyncio.timeout(5):
                raw = await reader.read()
        finally:
            writer.transport.abort()
        res = parse_response(raw)
        assert res.status == 200
        assert "Secure" in (res.header("set-cookie") or "")
    finally:
        await dashboard.stop()


# ------------------------------------------------------------------ admin token


def test_admin_token_is_private_random_and_reused(tmp_state_dir: Path) -> None:
    first = ensure_admin_token(tmp_state_dir)
    path = tmp_state_dir / "admin_token"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert len(first) >= 43
    assert ensure_admin_token(tmp_state_dir) == first
    path.write_text("\n")
    os.chmod(path, 0o600)
    regenerated = ensure_admin_token(tmp_state_dir)
    assert regenerated and regenerated != first


def test_admin_token_with_loose_permissions_is_refused(tmp_state_dir: Path) -> None:
    ensure_admin_token(tmp_state_dir)
    os.chmod(tmp_state_dir / "admin_token", 0o644)
    with pytest.raises(InsecurePermissionsError):
        ensure_admin_token(tmp_state_dir)


async def test_admin_token_never_appears_in_logs_or_responses(
    tmp_state_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    stream = io.StringIO()
    netlog = NetLog("coord", level="verbose", color="never", stream=stream)
    try:
        async with running_dashboard(tmp_state_dir, netlog=netlog) as fx:
            cookie, csrf = await login(fx)
            await request(fx.port, "GET", "/api/state", headers=authed(fx, cookie))
            await request(
                fx.port,
                "POST",
                "/login",
                headers={"Origin": fx.origin, "Content-Type": "application/json"},
                body=b'{"token": "wrong"}',
            )
            responses = [
                await request(fx.port, "GET", "/api/state", headers=authed(fx, cookie)),
                await request(fx.port, "GET", "/login"),
            ]
            token = fx.token
            records = json.dumps(fx.security.records)
    finally:
        netlog.close()
    assert token not in stream.getvalue()
    assert token not in caplog.text
    assert token not in records
    assert cookie not in stream.getvalue() and csrf not in stream.getvalue()
    for res in responses:
        assert token.encode() not in res.body
