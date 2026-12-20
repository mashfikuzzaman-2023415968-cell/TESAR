"""Fuzzing the HTTP request parser and the WebSocket frame decoder (spec P11.5).

Property: random bytes and mutated valid requests only ever produce an
``HttpError`` (a 4xx/5xx answer or a silent close) from the parser and a
``WsClose`` (or end of stream) from the frame decoder: never another
exception, and never a hang.
"""

from __future__ import annotations

import asyncio

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from mdc.dashboard.httpserver import HttpError, Limits, content_length, parse_head
from mdc.dashboard.websocket import WsClose, encode_frame, read_frame

pytestmark = pytest.mark.property

FUZZ = settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])
LIMITS = Limits(max_header_bytes=8192, max_body_bytes=65536, request_timeout_s=1.0)
VALID_REQUESTS = [
    b"GET /dashboard HTTP/1.1\r\nHost: 127.0.0.1:8080\r\nCookie: mdc_session=abc\r\n\r\n",
    b"POST /api/job/start HTTP/1.1\r\nHost: 127.0.0.1:8080\r\nOrigin: http://127.0.0.1:8080\r\n"
    b"Content-Type: application/json\r\nContent-Length: 2\r\nX-MDC-CSRF: t\r\n\r\n",
    b"GET /ws HTTP/1.1\r\nHost: localhost:8080\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
    b"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n",
    b"GET /static/app.js?v=1&x=%20 HTTP/1.0\r\n\r\n",
]
VALID_FRAMES = [
    encode_frame(0x1, b'{"hello":1}', mask=b"abcd"),
    encode_frame(0x9, b"ping", mask=b"\x00\x01\x02\x03"),
    encode_frame(0x8, b"\x03\xe8bye", mask=b"wxyz"),
    encode_frame(0x1, b"x" * 300, mask=b"mask"),
]


def _parse(data: bytes) -> None:
    try:
        req = parse_head(data)
        content_length(req, LIMITS)
    except HttpError as exc:
        assert 400 <= exc.status < 600


def _mutate(data: bytes, positions: list[int], values: list[int]) -> bytes:
    out = bytearray(data)
    for pos, value in zip(positions, values, strict=False):
        out[pos % len(out)] = value
    return bytes(out)


@FUZZ
@given(st.binary(max_size=4096))
def test_random_bytes_into_the_parser(data: bytes) -> None:
    _parse(data)


@FUZZ
@given(
    st.sampled_from(VALID_REQUESTS),
    st.lists(st.integers(0, 10_000), max_size=8),
    st.lists(st.integers(0, 255), max_size=8),
)
def test_mutated_requests_into_the_parser(
    base: bytes, positions: list[int], values: list[int]
) -> None:
    _parse(_mutate(base, positions, values))


@FUZZ
@given(st.sampled_from(VALID_REQUESTS), st.integers(0, 400))
def test_truncated_requests_into_the_parser(base: bytes, cut: int) -> None:
    _parse(base[: cut % (len(base) + 1)])


@FUZZ
@given(st.text(max_size=200))
def test_random_text_paths(path: str) -> None:
    _parse(f"GET /{path} HTTP/1.1\r\n\r\n".encode("utf-8", errors="surrogatepass"))


async def _decode(data: bytes) -> None:
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    async with asyncio.timeout(2):
        while True:
            try:
                await read_frame(reader)
            except (WsClose, asyncio.IncompleteReadError):
                return


@FUZZ
@given(st.binary(max_size=2048))
def test_random_bytes_into_the_frame_decoder(data: bytes) -> None:
    asyncio.run(_decode(data))


@FUZZ
@given(
    st.sampled_from(VALID_FRAMES),
    st.lists(st.integers(0, 10_000), max_size=6),
    st.lists(st.integers(0, 255), max_size=6),
)
def test_mutated_frames_into_the_decoder(
    base: bytes, positions: list[int], values: list[int]
) -> None:
    asyncio.run(_decode(_mutate(base, positions, values)))
