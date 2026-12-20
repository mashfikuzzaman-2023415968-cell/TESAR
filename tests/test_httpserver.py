"""Hand-written HTTP/1.1 server: parser, router, responses and connection handling (P11.1)."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
from collections.abc import AsyncIterator

import pytest

from mdc.common.netlog import NetLog
from mdc.dashboard.httpserver import (
    MAX_HEADERS,
    HttpError,
    HttpServer,
    Limits,
    Request,
    Response,
    Router,
    WebSocketUpgrade,
    content_length,
    encode_response,
    error_response,
    html_response,
    json_response,
    normalize_path,
    parse_cookies,
    parse_head,
    parse_query,
    redirect,
    text_response,
)
from tests.helpers.dashboard import SpySecurityLog
from tests.helpers.http_client import parse_response, raw_exchange, request
from tests.helpers.netlog_capture import find, parse_output


def head(*lines: str) -> bytes:
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")


def expect_error(data: bytes, status: int, code: str | None = None) -> HttpError:
    with pytest.raises(HttpError) as info:
        parse_head(data)
    assert info.value.status == status
    if code is not None:
        assert info.value.code == code
    return info.value


# ------------------------------------------------------------------ parser


def test_parse_head_fields() -> None:
    req = parse_head(
        head(
            "GET /api/state?x=1&y=two HTTP/1.1",
            "Host: 127.0.0.1:8080",
            "X-Custom:   padded value  ",
            "Cookie: mdc_session=abc; other=1",
        )
    )
    assert (req.method, req.path, req.version) == ("GET", "/api/state", "HTTP/1.1")
    assert req.target == "/api/state?x=1&y=two"
    assert req.query == {"x": "1", "y": "two"}
    assert req.headers["host"] == "127.0.0.1:8080"
    assert req.headers["x-custom"] == "padded value"
    assert req.cookies == {"mdc_session": "abc", "other": "1"}


def test_query_first_value_wins_and_is_bounded() -> None:
    assert parse_query("a=1&a=2&b=") == {"a": "1", "b": ""}
    assert len(parse_query("&".join(f"k{i}=v" for i in range(32)))) == 32
    with pytest.raises(HttpError) as info:
        parse_query("&".join(f"k{i}=v" for i in range(33)))
    assert info.value.status == 400


@pytest.mark.parametrize("name", ["Host", "Content-Length", "Cookie", "Origin"])
def test_duplicate_single_headers_are_refused(name: str) -> None:
    expect_error(
        head("GET / HTTP/1.1", f"{name}: 1", f"{name.lower()}: 2"), 400, "duplicate_header"
    )


def test_duplicate_ordinary_headers_are_joined() -> None:
    req = parse_head(head("GET / HTTP/1.1", "Accept: a", "Accept: b"))
    assert req.headers["accept"] == "a, b"


def test_transfer_encoding_is_not_implemented() -> None:
    expect_error(head("POST / HTTP/1.1", "Transfer-Encoding: chunked"), 501, "transfer_encoding")


@pytest.mark.parametrize("method", ["PUT", "DELETE", "OPTIONS", "PATCH", "TRACE", "CONNECT"])
def test_other_methods_get_405_with_allow(method: str) -> None:
    err = expect_error(head(f"{method} / HTTP/1.1"), 405)
    assert ("Allow", "GET, POST, HEAD") in err.headers


@pytest.mark.parametrize(
    "line",
    ["GET /", "GET  / HTTP/1.1", "G(T / HTTP/1.1", "GET / HTTP/1.1 extra"],
)
def test_malformed_request_lines(line: str) -> None:
    expect_error(head(line), 400)


@pytest.mark.parametrize("version", ["HTTP/0.9", "HTTP/2.0", "HTTP/1.2", "http/1.1"])
def test_only_http_10_and_11(version: str) -> None:
    expect_error(head(f"GET / {version}"), 505, "bad_version")


def test_http10_is_accepted() -> None:
    assert parse_head(head("GET / HTTP/1.0")).version == "HTTP/1.0"


def test_http2_preface_closes_without_answer() -> None:
    err = expect_error(b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n", 400)
    assert err.close_only


@pytest.mark.parametrize(
    "header",
    ["Bad Name: x", "Bad(name): x", "NoColon", ": empty-name", "X: a\x01b", "X: caf\x7f"],
)
def test_header_names_and_values_are_checked(header: str) -> None:
    expect_error(head("GET / HTTP/1.1", header), 400)


def test_too_many_headers() -> None:
    lines = [f"X-{i}: v" for i in range(MAX_HEADERS + 1)]
    expect_error(head("GET / HTTP/1.1", *lines), 431, "too_many_headers")
    assert parse_head(head("GET / HTTP/1.1", *lines[:MAX_HEADERS])).method == "GET"


def test_non_ascii_and_empty_heads() -> None:
    expect_error("GET /é HTTP/1.1\r\n\r\n".encode(), 400, "non_ascii")
    expect_error(b"\r\n\r\n", 400, "empty_request")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("/", "/"),
        ("/dashboard", "/dashboard"),
        ("/static//app.js", "/static/app.js"),
        ("/./static/./app.js", "/static/app.js"),
        ("/api/state/", "/api/state"),
        ("/a%20b", "/a b"),
    ],
)
def test_normalize_path_accepts(raw: str, expected: str) -> None:
    assert normalize_path(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "/../etc/passwd",
        "/static/../../x",
        "/static/%2e%2e/%2e%2e/x",
        "/static%2fapp.js",
        "/static%2Fapp.js",
        "/a%5cb",
        "/a%00b",
        "/a\\b",
        "/a%5Cb",
        "relative",
        "http://evil/x",
        "/a%ff",
        "/a%0d%0aX:1",
    ],
)
def test_normalize_path_refuses_traversal_and_separators(raw: str) -> None:
    with pytest.raises(HttpError) as info:
        normalize_path(raw)
    assert info.value.status == 400


def test_content_length_rules() -> None:
    limits = Limits(max_body_bytes=10)
    get = parse_head(head("GET / HTTP/1.1"))
    assert content_length(get, limits) == 0
    post = parse_head(head("POST / HTTP/1.1"))
    with pytest.raises(HttpError, match="length_required"):
        content_length(post, limits)
    for bad in ("-1", "1e3", "0x10", " ", "9" * 13):
        req = parse_head(head("POST / HTTP/1.1", f"Content-Length: {bad}"))
        with pytest.raises(HttpError) as info:
            content_length(req, limits)
        assert info.value.status in (400, 413)
    big = parse_head(head("POST / HTTP/1.1", "Content-Length: 11"))
    with pytest.raises(HttpError) as info:
        content_length(big, limits)
    assert info.value.status == 413
    ok = parse_head(head("POST / HTTP/1.1", "Content-Length: 10"))
    assert content_length(ok, limits) == 10


def test_parse_cookies_ignores_malformed_pairs() -> None:
    assert parse_cookies("a=1; bad; =x; b = 2 ; a=3; c(d)=4") == {"a": "1", "b": "2"}


def test_response_helpers() -> None:
    assert json.loads(json_response({"a": 1}, 201).body) == {"a": 1}
    assert text_response("hi").headers == [("Content-Type", "text/plain; charset=utf-8")]
    assert html_response(b"<p>").status == 200
    assert redirect("/x").headers == [("Location", "/x")]
    err = error_response(404, "not_found")
    assert (err.status, json.loads(err.body)) == (404, {"error": "not_found"})


def test_encode_response_adds_standard_and_security_headers() -> None:
    data = encode_response(json_response({"ok": True}), "/api/state")
    res = parse_response(data)
    assert res.status == 200
    assert res.header("connection") == "close"
    assert res.header("content-length") == str(len(res.body))
    assert res.header("date")
    assert res.header("x-frame-options") == "DENY"
    assert res.header("cache-control") == "no-store"
    head_only = encode_response(json_response({"ok": True}), "/x", head_only=True)
    assert head_only.endswith(b"\r\n\r\n")
    assert parse_response(head_only).header("content-length") == str(len(b'{"ok":true}'))


def test_own_header_is_not_duplicated_by_security_headers() -> None:
    resp = Response(200, [("Cache-Control", "no-cache")], b"x")
    res = parse_response(encode_response(resp, "/api/x"))
    assert res.headers["cache-control"] == ["no-cache"]


# ------------------------------------------------------------------ router


async def ok_handler(req: Request) -> Response:
    return json_response({"path": req.path, "params": req.params, "method": req.method})


async def test_router_exact_param_404_405_and_head() -> None:
    router = Router()
    router.add("GET", "/a", ok_handler)
    router.add("POST", "/a", ok_handler)
    router.add("POST", "/w/{id}/control", ok_handler)
    router.add("GET", "/w/{id}/control", ok_handler)

    def req(method: str, path: str) -> Request:
        return parse_head(head(f"{method} {path} HTTP/1.1"))

    res = await router(req("GET", "/a"))
    assert isinstance(res, Response)
    assert res.status == 200
    res = await router(req("POST", "/w/abc/control"))
    assert isinstance(res, Response)
    assert json.loads(res.body)["params"] == {"id": "abc"}
    res = await router(req("HEAD", "/a"))
    assert isinstance(res, Response)
    assert res.status == 200
    res = await router(req("GET", "/nope"))
    assert isinstance(res, Response)
    assert res.status == 404
    res = await router(req("GET", "/w/abc/other"))
    assert isinstance(res, Response)
    assert res.status == 404
    only_post = Router()
    only_post.add("POST", "/login", ok_handler)
    res = await only_post(req("GET", "/login"))
    assert isinstance(res, Response)
    assert res.status == 405
    assert ("Allow", "POST") in res.headers


# ------------------------------------------------------------------ server


async def app(req: Request) -> Response | WebSocketUpgrade:
    if req.path == "/boom":
        raise RuntimeError("secret detail /home/sara/.mdc/admin_token")
    if req.path == "/echo":
        return json_response({"len": len(req.body), "body": req.body.decode()})
    if req.path == "/upgrade-fails":

        async def run(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            raise RuntimeError("handler bug")

        return WebSocketUpgrade([("Upgrade", "websocket")], run)
    return json_response({"path": req.path})


@contextlib.asynccontextmanager
async def server(
    limits: Limits | None = None,
    netlog: NetLog | None = None,
    security: SpySecurityLog | None = None,
) -> AsyncIterator[HttpServer]:
    srv = HttpServer("127.0.0.1", 0, app, limits=limits, netlog=netlog, security_log=security)
    await srv.start()
    try:
        yield srv
    finally:
        await srv.stop()


async def test_get_round_trip_closes_connection() -> None:
    async with server() as srv:
        assert not srv.tls
        res = await request(srv.port, "GET", "/hello")
        assert res.status == 200
        assert res.json() == {"path": "/hello"}
        assert res.header("connection") == "close"
        assert res.header("content-security-policy")


async def test_head_returns_headers_only() -> None:
    async with server() as srv:
        res = await request(srv.port, "HEAD", "/hello")
        assert res.status == 200
        assert res.body == b""
        assert int(res.header("content-length") or 0) > 0


async def test_body_is_read_exactly_by_content_length() -> None:
    async with server() as srv:
        res = await request(srv.port, "POST", "/echo", body=b"hello")
        assert res.json() == {"len": 5, "body": "hello"}


async def test_oversized_head_gets_431() -> None:
    async with server(Limits(max_header_bytes=1024)) as srv:
        raw = await raw_exchange(srv.port, b"GET / HTTP/1.1\r\nX-Big: " + b"a" * 2000 + b"\r\n\r\n")
        assert parse_response(raw).status == 431


async def test_oversized_body_gets_413() -> None:
    async with server(Limits(max_body_bytes=8)) as srv:
        res = await request(srv.port, "POST", "/echo", body=b"123456789")
        assert res.status == 413


async def test_slowloris_is_cut_off_after_request_timeout() -> None:
    async with server(Limits(request_timeout_s=0.3)) as srv:
        reader, writer = await asyncio.open_connection("127.0.0.1", srv.port)
        try:
            writer.write(b"GET / HTTP/1.1\r\nHost: x\r\n")  # never finishes the head
            await writer.drain()
            loop = asyncio.get_running_loop()
            start = loop.time()
            async with asyncio.timeout(5):
                data = await reader.read()
            assert loop.time() - start < 3
            assert parse_response(data).status == 408
        finally:
            writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await writer.wait_closed()


async def test_slow_body_is_cut_off_too() -> None:
    async with server(Limits(request_timeout_s=0.3)) as srv:
        raw = await raw_exchange(srv.port, b"POST /echo HTTP/1.1\r\nContent-Length: 10\r\n\r\nabc")
        assert parse_response(raw).status == 408


async def test_one_request_per_connection() -> None:
    async with server() as srv:
        two = b"GET /a HTTP/1.1\r\n\r\nGET /b HTTP/1.1\r\n\r\n"
        raw = await raw_exchange(srv.port, two)
        assert raw.count(b"HTTP/1.1 200") == 1
        assert parse_response(raw).json() == {"path": "/a"}


async def test_handler_exception_is_a_generic_500(caplog: pytest.LogCaptureFixture) -> None:
    async with server() as srv:
        res = await request(srv.port, "GET", "/boom")
    assert res.status == 500
    assert res.json() == {"error": "internal_error"}
    assert b"secret" not in res.body
    assert b"Traceback" not in res.body
    assert "Traceback" in caplog.text  # the operator still gets it in the log


async def test_upgrade_handler_errors_are_contained(caplog: pytest.LogCaptureFixture) -> None:
    async with server() as srv:
        raw = await raw_exchange(srv.port, b"GET /upgrade-fails HTTP/1.1\r\n\r\n")
    assert raw.startswith(b"HTTP/1.1 101 Switching Protocols")
    assert "websocket handler failed" in caplog.text


async def test_http2_preface_is_dropped_silently() -> None:
    async with server() as srv:
        raw = await raw_exchange(srv.port, b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n")
        assert raw == b""


async def test_client_that_disconnects_mid_head_is_harmless() -> None:
    async with server() as srv:
        _reader, writer = await asyncio.open_connection("127.0.0.1", srv.port)
        writer.write(b"GET / HT")
        await writer.drain()
        writer.close()
        await writer.wait_closed()
        await asyncio.sleep(0.05)
        res = await request(srv.port, "GET", "/still-alive")
        assert res.status == 200


class _FakeTransport:
    def __init__(self) -> None:
        self.aborted = False

    def abort(self) -> None:
        self.aborted = True


class _FakeWriter:
    """Records how a connection is ended; ``hang`` makes the flush never finish."""

    def __init__(self, hang: bool = False) -> None:
        self.transport = _FakeTransport()
        self.data = bytearray()
        self.closed = False
        self.flushed = False
        self.hang = hang

    def get_extra_info(self, name: str) -> object:
        return ("127.0.0.1", 1) if name == "peername" else None

    def write(self, data: bytes) -> None:
        self.data += data

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        if self.hang:
            await asyncio.sleep(3600)
        self.flushed = True


def _fed_reader(raw: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data(raw)
    reader.feed_eof()
    return reader


async def test_response_is_flushed_before_the_connection_closes() -> None:
    """Close (which sends what is still buffered) and wait for it; never abort a reader."""
    srv = HttpServer("127.0.0.1", 0, app)
    writer = _FakeWriter()
    await srv._handle(_fed_reader(b"GET /hi HTTP/1.1\r\nHost: x\r\n\r\n"), writer)  # type: ignore[arg-type]
    assert writer.data.startswith(b"HTTP/1.1 200")
    assert writer.closed and writer.flushed
    assert not writer.transport.aborted


async def test_peer_that_stops_reading_is_aborted_after_the_timeout() -> None:
    srv = HttpServer("127.0.0.1", 0, app, limits=Limits(request_timeout_s=0.05))
    writer = _FakeWriter(hang=True)
    async with asyncio.timeout(5):
        await srv._handle(_fed_reader(b"GET /hi HTTP/1.1\r\nHost: x\r\n\r\n"), writer)  # type: ignore[arg-type]
    assert writer.closed and writer.transport.aborted


async def test_stop_closes_open_connections() -> None:
    srv = HttpServer("127.0.0.1", 0, app, limits=Limits(request_timeout_s=30))
    await srv.start()
    reader, writer = await asyncio.open_connection("127.0.0.1", srv.port)
    try:
        writer.write(b"GET / HTTP/1.1\r\n")  # incomplete: the handler is waiting
        await writer.drain()
        await asyncio.sleep(0.05)
        async with asyncio.timeout(5):
            await srv.stop()
            assert await reader.read() == b""
    finally:
        writer.close()
        with contextlib.suppress(ConnectionError, OSError):
            await writer.wait_closed()


async def test_net_lines_and_refusals_are_logged() -> None:
    stream = io.StringIO()
    netlog = NetLog("coord", level="verbose", color="never", stream=stream)
    security = SpySecurityLog()
    try:
        async with server(netlog=netlog, security=security) as srv:
            await request(srv.port, "GET", "/ok?secret=1")
            await request(srv.port, "GET", "/missing", headers={"Transfer-Encoding": "chunked"})
    finally:
        netlog.close()
    lines = parse_output(stream.getvalue())
    http = find(lines, "HTTP", method="GET", status="200")
    assert http
    assert http[0].fields["path"] == "/ok"  # never the query string
    assert "secret" not in stream.getvalue()
    refused = find(lines, "REFUSE")
    assert refused
    assert refused[0].fields["reason"] == "transfer_encoding"
    assert security.types() == ["http_rejected"]


async def test_4xx_lines_print_at_normal_level() -> None:
    stream = io.StringIO()
    netlog = NetLog("coord", level="normal", color="never", stream=stream)
    try:
        async with server(netlog=netlog) as srv:
            await request(srv.port, "GET", "/ok")
            await request(srv.port, "GET", "/boom")
    finally:
        netlog.close()
    statuses = [line.fields.get("status") for line in find(parse_output(stream.getvalue()), "HTTP")]
    assert statuses == ["500"]  # the 200 is verbose-only
