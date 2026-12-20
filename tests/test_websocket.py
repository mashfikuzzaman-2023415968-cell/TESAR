"""Hand-written RFC 6455 WebSocket: handshake, frames, close and liveness (P11.2)."""

from __future__ import annotations

import asyncio
import contextlib
import io
import struct
from collections.abc import AsyncIterator

import pytest

from mdc.common.netlog import NetLog
from mdc.dashboard.httpserver import HttpError, HttpServer, Request, WebSocketUpgrade, parse_head
from mdc.dashboard.websocket import (
    CLOSE_ABNORMAL,
    CLOSE_GOING_AWAY,
    CLOSE_INVALID_DATA,
    CLOSE_NO_STATUS,
    CLOSE_NORMAL,
    CLOSE_PROTOCOL_ERROR,
    CLOSE_TOO_BIG,
    CLOSE_UNSUPPORTED,
    MAX_PAYLOAD,
    OP_BINARY,
    OP_CLOSE,
    OP_PING,
    OP_PONG,
    OP_TEXT,
    WebSocket,
    WsClose,
    accept_key,
    check_upgrade,
    encode_frame,
    parse_close,
    read_frame,
)
from tests.helpers.http_client import WsClient
from tests.helpers.netlog_capture import find, parse_output

MASK = b"\x01\x02\x03\x04"


def upgrade_request(**overrides: str | None) -> Request:
    headers = {
        "Upgrade": "websocket",
        "Connection": "keep-alive, Upgrade",
        "Sec-WebSocket-Version": "13",
        "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
    }
    for name, value in overrides.items():
        key = name.replace("_", "-")
        if value is None:
            headers.pop(key, None)
        else:
            headers[key] = value
    lines = ["GET /ws HTTP/1.1"] + [f"{k}: {v}" for k, v in headers.items()]
    return parse_head(("\r\n".join(lines) + "\r\n\r\n").encode())


def reader_with(data: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    return reader


# ------------------------------------------------------------------ handshake


def test_accept_key_rfc_vector() -> None:
    assert accept_key("dGhlIHNhbXBsZSBub25jZQ==") == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="


def test_valid_upgrade_returns_101_headers() -> None:
    headers = dict(check_upgrade(upgrade_request()))
    assert headers["Sec-WebSocket-Accept"] == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="
    assert headers["Upgrade"] == "websocket"
    assert dict(check_upgrade(upgrade_request(Upgrade="WebSocket")))  # case-insensitive


def test_wrong_version_gets_426_with_supported_version() -> None:
    with pytest.raises(HttpError) as info:
        check_upgrade(upgrade_request(Sec_WebSocket_Version="8"))
    assert info.value.status == 426
    assert ("Sec-WebSocket-Version", "13") in info.value.headers


@pytest.mark.parametrize(
    "overrides",
    [
        {"Upgrade": None},
        {"Upgrade": "h2c"},
        {"Connection": "keep-alive"},
        {"Sec_WebSocket_Key": None},
        {"Sec_WebSocket_Key": "not base64!"},
        {"Sec_WebSocket_Key": "c2hvcnQ="},  # decodes to 5 bytes
        {"Sec_WebSocket_Key": "AAAAAAAAAAAAAAAAAAAAAAAAAAAA"},  # 21 bytes
    ],
)
def test_bad_upgrades_get_400(overrides: dict[str, str | None]) -> None:
    with pytest.raises(HttpError) as info:
        check_upgrade(upgrade_request(**overrides))
    assert info.value.status == 400


def test_upgrade_must_be_get() -> None:
    req = upgrade_request()
    req.method = "POST"
    with pytest.raises(HttpError):
        check_upgrade(req)


# ------------------------------------------------------------------ frames


async def test_masked_text_frame_is_unmasked() -> None:
    opcode, payload = await read_frame(reader_with(encode_frame(OP_TEXT, b"hello", mask=MASK)))
    assert (opcode, payload) == (OP_TEXT, b"hello")


@pytest.mark.parametrize("size", [0, 125, 126, 65535, 65536])
async def test_7_16_and_64_bit_lengths(size: int) -> None:
    payload = bytes(i % 251 for i in range(size))
    frame = encode_frame(OP_TEXT, payload, mask=MASK)
    if size >= 126:
        assert frame[1] & 0x7F == (126 if size <= 65535 else 127)
    _, got = await read_frame(reader_with(frame))
    assert got == payload


async def test_64_bit_length_above_limit_is_1009_before_reading_payload() -> None:
    frame = bytes([0x81, 0x80 | 127]) + struct.pack("!Q", MAX_PAYLOAD + 1) + MASK
    with pytest.raises(WsClose) as info:
        await read_frame(reader_with(frame))  # no payload bytes were sent at all
    assert info.value.code == CLOSE_TOO_BIG


@pytest.mark.parametrize(
    ("frame", "code"),
    [
        (encode_frame(OP_TEXT, b"x"), CLOSE_PROTOCOL_ERROR),  # unmasked client frame
        (bytes([0xC1, 0x81]) + MASK + b"x", CLOSE_PROTOCOL_ERROR),  # RSV1 set
        (bytes([0x83, 0x81]) + MASK + b"x", CLOSE_PROTOCOL_ERROR),  # reserved opcode 3
        (bytes([0x01, 0x81]) + MASK + b"x", CLOSE_UNSUPPORTED),  # FIN=0: fragment
        (bytes([0x80, 0x81]) + MASK + b"x", CLOSE_UNSUPPORTED),  # continuation
        (encode_frame(OP_BINARY, b"x", mask=MASK), CLOSE_UNSUPPORTED),
        (bytes([0x09, 0x80]) + MASK, CLOSE_PROTOCOL_ERROR),  # fragmented ping
        (bytes([0x89, 0x80 | 126]) + struct.pack("!H", 126) + MASK, CLOSE_PROTOCOL_ERROR),
    ],
)
async def test_refused_frames(frame: bytes, code: int) -> None:
    with pytest.raises(WsClose) as info:
        await read_frame(reader_with(frame))
    assert info.value.code == code


def test_parse_close_payloads() -> None:
    assert parse_close(b"") == CLOSE_NO_STATUS
    assert parse_close(struct.pack("!H", 1000) + b"bye") == 1000
    for bad, code in (
        (b"\x03", CLOSE_PROTOCOL_ERROR),
        (struct.pack("!H", 999), CLOSE_PROTOCOL_ERROR),
        (struct.pack("!H", 1005), CLOSE_PROTOCOL_ERROR),
        (struct.pack("!H", 5000), CLOSE_PROTOCOL_ERROR),
        (struct.pack("!H", 1000) + b"\xff", CLOSE_INVALID_DATA),
    ):
        with pytest.raises(WsClose) as info:
            parse_close(bad)
        assert info.value.code == code


# ------------------------------------------------------------------ live sockets


class EchoApp:
    """Upgrades /ws and echoes text messages back with a prefix."""

    def __init__(self, ping_s: float = 20.0, timeout_s: float = 40.0, netlog: NetLog | None = None):
        self.ping_s = ping_s
        self.timeout_s = timeout_s
        self.netlog = netlog
        self.sockets: list[WebSocket] = []

    async def __call__(self, req: Request) -> WebSocketUpgrade:
        headers = check_upgrade(req)

        async def run(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            ws = WebSocket(
                reader,
                writer,
                peer="127.0.0.1:1",
                session_prefix="abcd1234",
                netlog=self.netlog,
                ping_interval_s=self.ping_s,
                pong_timeout_s=self.timeout_s,
            )
            self.sockets.append(ws)

            async def on_text(text: str) -> None:
                await ws.send_json({"echo": text})

            await ws.run(on_text)

        return WebSocketUpgrade(headers, run)


@contextlib.asynccontextmanager
async def echo_server(app: EchoApp | None = None) -> AsyncIterator[tuple[HttpServer, EchoApp]]:
    app = app or EchoApp()
    srv = HttpServer("127.0.0.1", 0, app)
    await srv.start()
    try:
        yield srv, app
    finally:
        await srv.stop()


async def connect(port: int) -> WsClient:
    res, client = await WsClient.connect(port, origin_header=None)
    assert res.status == 101, res.body
    assert client is not None
    return client


async def test_text_round_trip_and_send_json() -> None:
    async with echo_server() as (srv, _):
        client = await connect(srv.port)
        try:
            await client.send_text("hi")
            assert await client.recv_json() == {"echo": "hi"}
        finally:
            await client.close()


async def test_ping_gets_pong_with_same_payload() -> None:
    async with echo_server() as (srv, _):
        client = await connect(srv.port)
        try:
            await client.send_frame(OP_PING, b"are-you-there")
            assert await client.recv() == (OP_PONG, b"are-you-there")
            await client.send_frame(OP_PONG, b"ignored")  # unsolicited pong: no answer
            await client.send_text("after")
            assert await client.recv_json() == {"echo": "after"}
        finally:
            await client.close()


async def test_close_is_echoed_then_connection_closed() -> None:
    async with echo_server() as (srv, app):
        client = await connect(srv.port)
        try:
            await client.send_frame(OP_CLOSE, struct.pack("!H", 4001))
            assert await client.recv_close() == 4001
            assert await client.at_eof()
        finally:
            await client.close()
        assert app.sockets[0].close_code == 4001


async def test_close_without_code_is_answered_with_1000() -> None:
    async with echo_server() as (srv, _):
        client = await connect(srv.port)
        try:
            await client.send_frame(OP_CLOSE, b"")
            assert await client.recv_close() == CLOSE_NORMAL
        finally:
            await client.close()


async def test_bad_close_payload_closes_with_protocol_error() -> None:
    async with echo_server() as (srv, _):
        client = await connect(srv.port)
        try:
            await client.send_frame(OP_CLOSE, b"\x03")
            assert await client.recv_close() == CLOSE_PROTOCOL_ERROR
        finally:
            await client.close()


@pytest.mark.parametrize(
    ("opcode", "payload", "masked", "code"),
    [
        (OP_TEXT, b"x", False, CLOSE_PROTOCOL_ERROR),
        (OP_BINARY, b"x", True, CLOSE_UNSUPPORTED),
        (OP_TEXT, b"\xff\xfe", True, CLOSE_INVALID_DATA),
        (OP_TEXT, b"a" * (MAX_PAYLOAD + 1), True, CLOSE_TOO_BIG),
    ],
)
async def test_server_closes_with_the_right_code(
    opcode: int, payload: bytes, masked: bool, code: int
) -> None:
    async with echo_server() as (srv, _):
        client = await connect(srv.port)
        try:
            await client.send_frame(opcode, payload, masked=masked)
            assert await client.recv_close() == code
        finally:
            await client.close()


async def test_fragmented_message_is_refused_with_1003() -> None:
    async with echo_server() as (srv, _):
        client = await connect(srv.port)
        try:
            await client.send_raw(bytes([0x01, 0x81]) + MASK + bytes([ord("a") ^ 1]))
            assert await client.recv_close() == CLOSE_UNSUPPORTED
        finally:
            await client.close()


async def test_server_pings_and_drops_a_silent_peer() -> None:
    app = EchoApp(ping_s=0.1, timeout_s=0.35)
    async with echo_server(app) as (srv, _):
        client = await connect(srv.port)
        try:
            opcode, _ = await client.recv(timeout=2)
            assert opcode == OP_PING
            # Say nothing: the server closes after the pong timeout.
            assert await client.recv_close(timeout=3) == CLOSE_GOING_AWAY
            assert await client.at_eof(timeout=3)
        finally:
            await client.close()


async def test_answering_pings_keeps_the_socket_open() -> None:
    app = EchoApp(ping_s=0.1, timeout_s=0.35)
    async with echo_server(app) as (srv, _):
        client = await connect(srv.port)
        try:
            for _ in range(8):  # ~0.8 s, longer than the timeout
                opcode, payload = await client.recv(timeout=2)
                assert opcode == OP_PING
                await client.send_frame(OP_PONG, payload)
            await client.send_text("still here")
            assert await client.recv_json() == {"echo": "still here"}
        finally:
            await client.close()


async def test_send_after_close_raises_and_close_is_idempotent() -> None:
    async with echo_server() as (srv, app):
        client = await connect(srv.port)
        try:
            await client.send_text("x")
            await client.recv_json()
            ws = app.sockets[0]
            await ws.close(CLOSE_NORMAL)
            await ws.close(CLOSE_GOING_AWAY)  # no second close frame
            assert ws.close_code == CLOSE_NORMAL
            with pytest.raises(ConnectionError):
                await ws.send_json({"late": True})
            assert await client.recv_close() == CLOSE_NORMAL
        finally:
            await client.close()


async def test_ws_open_and_close_net_lines() -> None:
    stream = io.StringIO()
    netlog = NetLog("coord", level="normal", color="never", stream=stream)
    try:
        async with echo_server(EchoApp(netlog=netlog)) as (srv, _):
            client = await connect(srv.port)
            await client.send_text("x")
            await client.recv_json()
            await client.send_frame(OP_CLOSE, struct.pack("!H", 1000))
            await client.recv_close()
            await client.close()
            await asyncio.sleep(0.05)
    finally:
        netlog.close()
    lines = parse_output(stream.getvalue())
    opened = find(lines, "WS_OPEN")
    closed = find(lines, "WS_CLOSE")
    assert opened
    assert opened[0].fields["session"] == "abcd1234"
    assert closed
    assert closed[0].fields["code"] == "1000"
    assert closed[0].fields["sent"] == "1"
    assert closed[0].fields["dropped"] == "0"


async def test_peer_vanishing_ends_the_socket_quietly() -> None:
    async with echo_server() as (srv, app):
        client = await connect(srv.port)
        await client.close()
        for _ in range(50):
            if app.sockets and app.sockets[0].closed:
                break
            await asyncio.sleep(0.02)
        assert app.sockets[0].closed


async def test_peer_vanishing_is_reported_as_1006() -> None:
    """A TCP drop without a close frame is logged as 1006 (abnormal), never sent on the wire."""
    stream = io.StringIO()
    netlog = NetLog("coord", level="normal", color="never", stream=stream)
    try:
        async with echo_server(EchoApp(netlog=netlog)) as (srv, _):
            client = await connect(srv.port)
            await client.send_text("x")
            await client.recv_json()
            await client.close()  # no close handshake
            for _ in range(50):
                if find(parse_output(stream.getvalue()), "WS_CLOSE"):
                    break
                await asyncio.sleep(0.02)
    finally:
        netlog.close()
    closed = find(parse_output(stream.getvalue()), "WS_CLOSE")
    assert closed
    assert closed[0].fields["code"] == str(CLOSE_ABNORMAL)


async def test_silent_peer_is_dropped_even_while_a_send_holds_the_lock() -> None:
    """The pong timeout aborts the socket even if a blocked send keeps the write lock."""
    app = EchoApp(ping_s=0.1, timeout_s=0.3)
    async with echo_server(app) as (srv, _):
        client = await connect(srv.port)
        try:
            for _ in range(50):
                if app.sockets:
                    break
                await asyncio.sleep(0.02)
            ws = app.sockets[0]
            await ws._lock.acquire()  # as if a send were stuck in drain()
            try:
                assert await client.at_eof(timeout=5)
                assert ws.closed
            finally:
                ws._lock.release()
        finally:
            await client.close()
