"""Tiny raw-socket HTTP/1.1 and WebSocket client for dashboard tests (spec P11.5).

Deliberately not ``urllib``/``http.client``/``requests``: the tests must be
able to send exactly the bytes an attacker would (duplicate headers, bad
lengths, unmasked frames ...), and R1 forbids those packages anyway.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import struct
from dataclasses import dataclass, field
from typing import Any

from mdc.dashboard.websocket import encode_frame

TIMEOUT_S = 5.0


@dataclass
class HttpResult:
    """A parsed HTTP response."""

    status: int
    reason: str
    headers: dict[str, list[str]] = field(default_factory=dict)
    body: bytes = b""
    raw_head: bytes = b""

    def header(self, name: str) -> str | None:
        """First value of header ``name`` (case-insensitive)."""
        values = self.headers.get(name.lower())
        return values[0] if values else None

    def json(self) -> Any:
        """The body as JSON."""
        return json.loads(self.body)

    def cookie(self, name: str) -> str | None:
        """Value of cookie ``name`` from ``Set-Cookie``."""
        for value in self.headers.get("set-cookie", []):
            first = value.split(";")[0]
            key, _, val = first.partition("=")
            if key.strip() == name:
                return val.strip()
        return None


def parse_head(head: bytes) -> tuple[int, str, dict[str, list[str]]]:
    """Status code, reason and headers of a response head."""
    lines = head.decode("latin-1").split("\r\n")
    _, status, reason = ([*lines[0].split(" ", 2), ""])[:3]
    headers: dict[str, list[str]] = {}
    for line in lines[1:]:
        if not line:
            continue
        name, _, value = line.partition(":")
        headers.setdefault(name.strip().lower(), []).append(value.strip())
    return int(status), reason, headers


def parse_response(raw: bytes) -> HttpResult:
    """Parse a complete ``Connection: close`` response."""
    head, sep, body = raw.partition(b"\r\n\r\n")
    if not sep:
        raise ValueError(f"no complete response head in {raw[:200]!r}")
    status, reason, headers = parse_head(head)
    return HttpResult(status, reason, headers, body, head)


async def raw_exchange(port: int, data: bytes, host: str = "127.0.0.1") -> bytes:
    """Send ``data``, read until the server closes; returns everything received."""
    reader, writer = await asyncio.open_connection(host, port)
    try:
        writer.write(data)
        await writer.drain()
        async with asyncio.timeout(TIMEOUT_S):
            return await reader.read()
    finally:
        writer.close()
        with contextlib.suppress(ConnectionError, OSError):
            await writer.wait_closed()


def build_request(
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes = b"",
    host: str | None = "default",
) -> bytes:
    """Bytes of a request; ``Host`` defaults to ``127.0.0.1:<port>`` (``None`` omits it)."""
    lines = [f"{method} {path} HTTP/1.1"]
    if host == "default":
        lines.append(f"Host: 127.0.0.1:{port}")
    elif host is not None:
        lines.append(f"Host: {host}")
    for name, value in (headers or {}).items():
        lines.append(f"{name}: {value}")
    if body or method == "POST":
        lines.append(f"Content-Length: {len(body)}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body


async def request(
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes = b"",
    host: str | None = "default",
) -> HttpResult:
    """One request/response over a fresh connection."""
    raw = await raw_exchange(
        port, build_request(port, method, path, headers=headers, body=body, host=host)
    )
    return parse_response(raw)


def origin(port: int) -> str:
    """The dashboard's own origin on ``port``."""
    return f"http://127.0.0.1:{port}"


class WsClient:
    """A WebSocket client speaking raw frames (always masked unless told otherwise)."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer

    @classmethod
    async def connect(
        cls,
        port: int,
        *,
        cookie: str | None = None,
        origin_header: str | None = "default",
        extra: dict[str, str] | None = None,
        key: str | None = None,
    ) -> tuple[HttpResult, WsClient | None]:
        """Send the upgrade; return the response and a client (None if not 101)."""
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        headers = {
            "Upgrade": "websocket",
            "Connection": "Upgrade",
            "Sec-WebSocket-Version": "13",
            "Sec-WebSocket-Key": key or base64.b64encode(os.urandom(16)).decode(),
        }
        if origin_header == "default":
            headers["Origin"] = origin(port)
        elif origin_header is not None:
            headers["Origin"] = origin_header
        if cookie is not None:
            headers["Cookie"] = f"mdc_session={cookie}"
        headers.update(extra or {})
        writer.write(build_request(port, "GET", "/ws", headers=headers))
        await writer.drain()
        async with asyncio.timeout(TIMEOUT_S):
            head = await reader.readuntil(b"\r\n\r\n")
        status, reason, hdrs = parse_head(head[:-4])
        result = HttpResult(status, reason, hdrs, b"", head)
        if status != 101:
            async with asyncio.timeout(TIMEOUT_S):
                result.body = await reader.read()
            writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await writer.wait_closed()
            return result, None
        return result, cls(reader, writer)

    async def send_raw(self, data: bytes) -> None:
        """Write bytes as they are."""
        self.writer.write(data)
        await self.writer.drain()

    async def send_frame(self, opcode: int, payload: bytes, *, masked: bool = True) -> None:
        """One final frame."""
        mask = os.urandom(4) if masked else None
        await self.send_raw(encode_frame(opcode, payload, mask=mask))

    async def send_text(self, text: str) -> None:
        """A masked text frame."""
        await self.send_frame(0x1, text.encode())

    async def recv(self, timeout: float = TIMEOUT_S) -> tuple[int, bytes]:
        """One server frame (unmasked) as ``(opcode, payload)``."""
        async with asyncio.timeout(timeout):
            b0, b1 = await self.reader.readexactly(2)
            n = b1 & 0x7F
            if n == 126:
                (n,) = struct.unpack("!H", await self.reader.readexactly(2))
            elif n == 127:
                (n,) = struct.unpack("!Q", await self.reader.readexactly(8))
            payload = await self.reader.readexactly(n)
        return b0 & 0x0F, payload

    async def recv_json(self, timeout: float = TIMEOUT_S) -> Any:
        """Next text frame as JSON (pings are answered and skipped)."""
        while True:
            opcode, payload = await self.recv(timeout)
            if opcode == 0x9:
                await self.send_frame(0xA, payload)
                continue
            if opcode == 0x1:
                return json.loads(payload)
            raise AssertionError(f"expected text, got opcode {opcode}")

    async def recv_close(self, timeout: float = TIMEOUT_S) -> int:
        """Read until a close frame; return its code."""
        while True:
            opcode, payload = await self.recv(timeout)
            if opcode == 0x8:
                return int(struct.unpack("!H", payload[:2])[0]) if len(payload) >= 2 else 1005
            if opcode == 0x9:
                continue

    async def at_eof(self, timeout: float = TIMEOUT_S) -> bool:
        """True once the server has closed the TCP connection."""
        async with asyncio.timeout(timeout):
            while True:
                data = await self.reader.read(4096)
                if not data:
                    return True

    async def close(self) -> None:
        """Close the TCP connection (no close handshake)."""
        self.writer.close()
        with contextlib.suppress(ConnectionError, OSError):
            await self.writer.wait_closed()
