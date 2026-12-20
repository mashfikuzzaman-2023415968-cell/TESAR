"""S.9 item 12: hardening of our own HTTP server, tested through the full dashboard.

Every request here is built byte by byte (``tests/helpers/http_client.py``), so
the tests send exactly what an attacker would: smuggling attempts, injected
header lines, traversal paths, oversized or never-finished requests.
"""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path

import pytest

from tests.helpers.dashboard import FakeBackend, authed, login, login_cookie, running_dashboard
from tests.helpers.http_client import parse_response, raw_exchange, request

pytestmark = pytest.mark.security


async def test_te_cl_smuggling_attempt_is_refused(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        raw = await raw_exchange(
            fx.port,
            f"POST /login HTTP/1.1\r\nHost: 127.0.0.1:{fx.port}\r\nContent-Length: 4\r\n"
            "Transfer-Encoding: chunked\r\n\r\n0\r\n\r\nGET /api/state HTTP/1.1\r\n\r\n".encode(),
        )
        res = parse_response(raw)
        assert res.status == 501
        assert raw.count(b"HTTP/1.1 ") == 1  # the smuggled second request is never answered
        assert "http_rejected" in fx.security.types()


async def test_duplicate_content_length_is_refused(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        raw = await raw_exchange(
            fx.port,
            f"POST /login HTTP/1.1\r\nHost: 127.0.0.1:{fx.port}\r\nContent-Length: 2\r\n"
            "Content-Length: 40\r\n\r\n{}".encode(),
        )
        assert parse_response(raw).status == 400


@pytest.mark.parametrize(
    "dupes",
    ["Host: evil.example", "Cookie: a=1\r\nCookie: b=2", "Origin: a\r\nOrigin: b"],
)
async def test_duplicate_host_cookie_origin_are_refused(tmp_state_dir: Path, dupes: str) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        head = f"GET /healthz HTTP/1.1\r\nHost: 127.0.0.1:{fx.port}\r\n{dupes}\r\n\r\n"
        raw = await raw_exchange(fx.port, head.encode())
        assert parse_response(raw).status == 400


async def test_header_injection_characters_are_refused(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        raw = await raw_exchange(
            fx.port,
            f"GET /healthz HTTP/1.1\r\nHost: 127.0.0.1:{fx.port}\r\n"
            "X-A: a\rSet-Cookie: x=1\r\n\r\n".encode(),
        )
        res = parse_response(raw)
        assert res.status == 400
        assert res.header("set-cookie") is None


@pytest.mark.parametrize(
    "path",
    [
        "/static/../index.html",
        "/static/%2e%2e/%2e%2e/etc/passwd",
        "/static/..%2fapp.js",
        "/static/..%5capp.js",
        "/static/app.js%00.png",
        "/static/..\\..\\x",
    ],
)
async def test_traversal_paths_are_refused(tmp_state_dir: Path, path: str) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        res = await request(fx.port, "GET", path)
        assert res.status in (400, 404)
        assert b"root:" not in res.body


async def test_static_table_serves_only_known_files(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        for name in (".gitkeep", "web.py", "__init__.py", "index.html.bak"):
            res = await request(fx.port, "GET", f"/static/{name}")
            assert res.status == 404, name


async def test_methods_outside_get_post_head_get_405(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        for method in ("PUT", "DELETE", "OPTIONS", "TRACE"):
            res = await request(fx.port, method, "/api/state")
            assert res.status == 405, method
            assert res.header("allow") == "GET, POST, HEAD"


async def test_wrong_method_on_a_route_gets_405(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        res = await request(fx.port, "GET", "/logout")
        assert res.status == 405
        assert res.header("allow") == "POST"


async def test_oversized_body_and_head_are_refused(tmp_state_dir: Path) -> None:
    async with running_dashboard(
        tmp_state_dir, "dashboard.max_body_bytes=16", "dashboard.max_header_bytes=1024"
    ) as fx:
        body = await request(
            fx.port,
            "POST",
            "/login",
            headers={"Origin": fx.origin, "Content-Type": "application/json"},
            body=b"x" * 17,
        )
        assert body.status == 413
        raw = await raw_exchange(
            fx.port,
            f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{fx.port}\r\nX: {'a' * 2048}\r\n\r\n".encode(),
        )
        assert parse_response(raw).status == 431


async def test_slowloris_is_closed_after_request_timeout(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir, "dashboard.request_timeout_s=0.3") as fx:
        reader, writer = await asyncio.open_connection("127.0.0.1", fx.port)
        try:
            for chunk in (b"GET /dash", b"board HTTP/1.1\r\n", b"Host: x\r\n"):
                writer.write(chunk)
                await writer.drain()
                await asyncio.sleep(0.05)
            async with asyncio.timeout(3):
                data = await reader.read()
            assert parse_response(data).status == 408
        finally:
            writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await writer.wait_closed()


async def test_http2_preface_is_dropped(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        assert await raw_exchange(fx.port, b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n") == b""


async def test_no_keep_alive_or_pipelining(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        host = f"Host: 127.0.0.1:{fx.port}\r\n"
        raw = await raw_exchange(
            fx.port,
            f"GET /healthz HTTP/1.1\r\n{host}Connection: keep-alive\r\n\r\n"
            f"GET /healthz HTTP/1.1\r\n{host}\r\n".encode(),
        )
        assert raw.count(b"HTTP/1.1 200") == 1
        assert parse_response(raw).header("connection") == "close"


async def test_errors_never_leak_exception_text(
    tmp_state_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    backend = FakeBackend()
    backend.fail_state = True
    async with running_dashboard(tmp_state_dir, backend=backend) as fx:
        cookie = await login_cookie(fx)
        res = await request(fx.port, "GET", "/api/state", headers=authed(fx, cookie))
    assert res.status == 500
    assert res.json() == {"error": "internal_error"}
    assert b"secret" not in res.body and b".mdc" not in res.body and b"Traceback" not in res.body
    assert "secret internal detail" in caplog.text  # logged for the operator only


async def test_healthz_says_only_ok(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        res = await request(fx.port, "GET", "/healthz")
        assert res.body == b'{"ok":true}'


async def test_login_page_reflects_nothing_from_the_request(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        plain = await request(fx.port, "GET", "/login")
        failed = await request(fx.port, "GET", "/login?failed=1")
        evil = await request(fx.port, "GET", "/login?failed=%3Cscript%3Ealert(1)%3C/script%3E")
        assert b'<p id="login-error" hidden>' in plain.body
        assert b'<p id="login-error">That token did not match.</p>' in failed.body
        assert evil.body == plain.body
        assert b"<script>alert" not in evil.body


async def test_session_survives_only_with_the_exact_cookie(tmp_state_dir: Path) -> None:
    async with running_dashboard(tmp_state_dir) as fx:
        cookie, _ = await login(fx)
        for forged in (cookie[:-1], cookie + "x", "", "a" * 43):
            res = await request(fx.port, "GET", "/api/state", headers=authed(fx, forged))
            assert res.status == 401
