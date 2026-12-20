"""Hand-written WebSocket (RFC 6455) for the dashboard push channel (spec P11.2).

Only what the dashboard needs, and strict about everything else:

* handshake: ``GET`` with ``Upgrade: websocket``, ``Connection: upgrade``,
  ``Sec-WebSocket-Version: 13`` (else 426) and a key that decodes to exactly
  16 bytes; the reply carries ``Sec-WebSocket-Accept`` = base64(sha1(key +
  GUID)). The session cookie and same-origin ``Origin`` are checked by the
  caller (``web.py``, S.9 item 11) before :func:`check_upgrade` runs.
* frames: client frames must be masked (else close 1002), RSV bits 0 (1002),
  no fragmentation (``FIN=0`` or a continuation frame → 1003), text and
  control frames only (binary → 1003, unknown opcode → 1002), payloads above
  64 KiB → 1009 before a byte of it is read, text must be UTF-8 (1007),
  control frames ≤ 125 bytes. Ping → pong with the same payload; pong is
  ignored apart from proving liveness; close is echoed, then the TCP
  connection is closed.
* server frames are unmasked; :meth:`WebSocket.send_json` serializes
  compactly and one lock per socket keeps frames from interleaving.
* liveness: a ping every 20 s; a socket that has sent nothing (no pong, no
  message) for 40 s is closed.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import hashlib
import json
import logging
import struct
import time
from collections.abc import Awaitable, Callable

from mdc.common.netlog import NetLog
from mdc.dashboard.httpserver import HttpError, Request

log = logging.getLogger(__name__)

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
KEY_BYTES = 16
VERSION = "13"
MAX_PAYLOAD = 64 * 1024
MAX_CONTROL_PAYLOAD = 125
PING_INTERVAL_S = 20.0
PONG_TIMEOUT_S = 40.0

OP_CONTINUATION, OP_TEXT, OP_BINARY = 0x0, 0x1, 0x2
OP_CLOSE, OP_PING, OP_PONG = 0x8, 0x9, 0xA
CONTROL_OPCODES = frozenset({OP_CLOSE, OP_PING, OP_PONG})
KNOWN_OPCODES = frozenset({OP_CONTINUATION, OP_TEXT, OP_BINARY, *CONTROL_OPCODES})

CLOSE_NORMAL = 1000
CLOSE_GOING_AWAY = 1001
CLOSE_PROTOCOL_ERROR = 1002
CLOSE_UNSUPPORTED = 1003
CLOSE_NO_STATUS = 1005
# Reported (never sent) when the peer vanished without a close frame (RFC 6455 7.1.5).
CLOSE_ABNORMAL = 1006
# How long a close frame may wait for the write lock before the socket is aborted anyway.
CLOSE_SEND_S = 1.0
CLOSE_INVALID_DATA = 1007
CLOSE_TOO_BIG = 1009

_LEN16, _LEN64 = 126, 127
_FIN, _RSV, _OPCODE = 0x80, 0x70, 0x0F
_MASK, _LEN7 = 0x80, 0x7F
_MIN_CLOSE_CODE = 1000
_MAX_CLOSE_CODE = 4999


def accept_key(key: str) -> str:
    """``base64(sha1(key + GUID))`` (RFC 6455 section 4.2.2)."""
    digest = hashlib.sha1((key + GUID).encode("ascii"), usedforsecurity=False).digest()
    return base64.b64encode(digest).decode("ascii")


def check_upgrade(req: Request) -> list[tuple[str, str]]:
    """Validate a WebSocket upgrade request; return the ``101`` response headers.

    Raises:
        HttpError: 400 for a malformed upgrade, 426 (with
            ``Sec-WebSocket-Version: 13``) for another protocol version.
    """
    if req.method != "GET":
        raise HttpError(400, "ws_bad_method")
    if req.headers.get("upgrade", "").strip().lower() != "websocket":
        raise HttpError(400, "ws_no_upgrade")
    tokens = {t.strip().lower() for t in req.headers.get("connection", "").split(",")}
    if "upgrade" not in tokens:
        raise HttpError(400, "ws_no_connection_upgrade")
    if req.headers.get("sec-websocket-version", "").strip() != VERSION:
        raise HttpError(426, "ws_version", headers=[("Sec-WebSocket-Version", VERSION)])
    key = req.headers.get("sec-websocket-key", "").strip()
    try:
        raw = base64.b64decode(key, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HttpError(400, "ws_bad_key") from exc
    if len(raw) != KEY_BYTES:
        raise HttpError(400, "ws_bad_key")
    return [
        ("Upgrade", "websocket"),
        ("Connection", "Upgrade"),
        ("Sec-WebSocket-Accept", accept_key(key)),
    ]


class WsClose(Exception):
    """The connection must be closed with ``code`` (protocol error or peer close)."""

    def __init__(self, code: int, reason: str = "") -> None:
        super().__init__(f"{code} {reason}".strip())
        self.code = code
        self.reason = reason


def encode_frame(opcode: int, payload: bytes, *, mask: bytes | None = None) -> bytes:
    """One final frame. Servers send unmasked; ``mask`` is for test clients."""
    n = len(payload)
    head = bytearray([_FIN | opcode])
    mask_bit = _MASK if mask is not None else 0
    if n < _LEN16:
        head.append(mask_bit | n)
    elif n <= 0xFFFF:  # noqa: PLR2004
        head.append(mask_bit | _LEN16)
        head += struct.pack("!H", n)
    else:
        head.append(mask_bit | _LEN64)
        head += struct.pack("!Q", n)
    if mask is None:
        return bytes(head) + payload
    return bytes(head) + mask + _apply_mask(payload, mask)


def _apply_mask(payload: bytes, mask: bytes) -> bytes:
    if not payload:
        return b""
    repeated = (mask * (len(payload) // 4 + 1))[: len(payload)]
    return (int.from_bytes(payload, "big") ^ int.from_bytes(repeated, "big")).to_bytes(
        len(payload), "big"
    )


async def read_frame(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    """Read one client frame and return ``(opcode, unmasked payload)``.

    Raises:
        WsClose: for every frame the server refuses (see module docstring).
        asyncio.IncompleteReadError: the peer closed the TCP connection.
    """
    b0, b1 = await reader.readexactly(2)
    fin, opcode = b0 & _FIN, b0 & _OPCODE
    if b0 & _RSV:
        raise WsClose(CLOSE_PROTOCOL_ERROR, "rsv bits set")
    if opcode not in KNOWN_OPCODES:
        raise WsClose(CLOSE_PROTOCOL_ERROR, "unknown opcode")
    if not b1 & _MASK:
        raise WsClose(CLOSE_PROTOCOL_ERROR, "client frame not masked")
    n = b1 & _LEN7
    if opcode in CONTROL_OPCODES:
        if not fin or n > MAX_CONTROL_PAYLOAD:
            raise WsClose(CLOSE_PROTOCOL_ERROR, "bad control frame")
    elif not fin or opcode == OP_CONTINUATION:
        raise WsClose(CLOSE_UNSUPPORTED, "fragmentation not supported")
    elif opcode == OP_BINARY:
        raise WsClose(CLOSE_UNSUPPORTED, "binary not supported")
    if n == _LEN16:
        (n,) = struct.unpack("!H", await reader.readexactly(2))
    elif n == _LEN64:
        (n,) = struct.unpack("!Q", await reader.readexactly(8))
    if n > MAX_PAYLOAD:
        raise WsClose(CLOSE_TOO_BIG, "message too big")
    mask = await reader.readexactly(4)
    payload = _apply_mask(await reader.readexactly(n), mask)
    return opcode, payload


def _close_payload(code: int) -> bytes:
    return struct.pack("!H", code)


def parse_close(payload: bytes) -> int:
    """The status code of a close frame (1005 when it has none).

    Raises:
        WsClose: 1002 for a 1-byte payload or an out-of-range code, 1007 for a
            reason that is not UTF-8.
    """
    if not payload:
        return CLOSE_NO_STATUS
    if len(payload) < 2:  # noqa: PLR2004
        raise WsClose(CLOSE_PROTOCOL_ERROR, "bad close payload")
    code = int.from_bytes(payload[:2], "big")
    if not _MIN_CLOSE_CODE <= code <= _MAX_CLOSE_CODE or code in (1004, 1005, 1006, 1015):
        raise WsClose(CLOSE_PROTOCOL_ERROR, "bad close code")
    try:
        payload[2:].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WsClose(CLOSE_INVALID_DATA, "bad close reason") from exc
    return code


TextHandler = Callable[[str], Awaitable[None]]


class WebSocket:
    """One accepted WebSocket connection (server side).

    Args:
        reader, writer: the upgraded stream.
        peer: ``ip:port`` for NET lines.
        session_prefix: first characters of the session id (never the whole id).
        netlog: console ``WS_OPEN`` / ``WS_CLOSE`` lines, optional.
        ping_interval_s, pong_timeout_s: liveness (injectable for tests).
    """

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        peer: str = "-",
        session_prefix: str = "",
        netlog: NetLog | None = None,
        ping_interval_s: float = PING_INTERVAL_S,
        pong_timeout_s: float = PONG_TIMEOUT_S,
    ) -> None:
        self.reader = reader
        self.writer = writer
        self.peer = peer
        self.session_prefix = session_prefix
        self.netlog = netlog
        self.ping_interval_s = ping_interval_s
        self.pong_timeout_s = pong_timeout_s
        self.sent = 0
        self.dropped = 0  # set by the owner (push hub) for the WS_CLOSE line
        self.closed = False
        self.close_code: int | None = None
        self._lock = asyncio.Lock()
        self._opened = time.monotonic()
        self._last_seen = self._opened

    async def _send_frame(self, opcode: int, payload: bytes) -> None:
        async with self._lock:
            if self.closed and opcode != OP_CLOSE:
                raise ConnectionError("websocket closed")
            self.writer.write(encode_frame(opcode, payload))
            await self.writer.drain()

    async def send_text(self, text: str) -> None:
        """Send one text message."""
        await self._send_frame(OP_TEXT, text.encode("utf-8"))
        self.sent += 1

    async def send_json(self, obj: object) -> None:
        """Send one JSON message (compact separators)."""
        await self.send_text(json.dumps(obj, separators=(",", ":"), allow_nan=False))

    async def close(self, code: int = CLOSE_NORMAL) -> None:
        """Send a close frame (once) and mark the socket closed."""
        if self.closed:
            return
        self.closed = True
        self.close_code = code
        with contextlib.suppress(Exception):
            await self._send_frame(OP_CLOSE, _close_payload(code))

    async def _pinger(self) -> None:
        while not self.closed:
            await asyncio.sleep(self.ping_interval_s)
            if time.monotonic() - self._last_seen > self.pong_timeout_s:
                # The close frame waits for the write lock, which a blocked send may hold:
                # try briefly, then abort regardless.
                with contextlib.suppress(Exception):
                    async with asyncio.timeout(CLOSE_SEND_S):
                        await self.close(CLOSE_GOING_AWAY)
                self.writer.transport.abort()
                return
            with contextlib.suppress(Exception):
                async with asyncio.timeout(self.ping_interval_s):
                    await self._send_frame(OP_PING, b"")

    async def run(self, on_text: TextHandler | None = None) -> int:
        """Read frames until the connection ends; return the close code."""
        if self.netlog is not None:
            self.netlog.conn(self.peer, "WS_OPEN", session=self.session_prefix)
        pinger = asyncio.create_task(self._pinger())
        try:
            await self._loop(on_text)
        finally:
            pinger.cancel()
            with contextlib.suppress(BaseException):
                await pinger
            self.closed = True
            if self.netlog is not None:
                self.netlog.conn(
                    self.peer,
                    "WS_CLOSE",
                    code=self.close_code if self.close_code is not None else CLOSE_ABNORMAL,
                    duration_s=round(time.monotonic() - self._opened, 1),
                    sent=self.sent,
                    dropped=self.dropped,
                )
        return self.close_code if self.close_code is not None else CLOSE_ABNORMAL

    async def _loop(self, on_text: TextHandler | None) -> None:
        while not self.closed:
            try:
                opcode, payload = await read_frame(self.reader)
            except WsClose as exc:
                await self.close(exc.code)
                return
            except (asyncio.IncompleteReadError, ConnectionError):
                self.closed = True
                return
            self._last_seen = time.monotonic()
            if opcode == OP_CLOSE:
                try:
                    code = parse_close(payload)
                except WsClose as exc:
                    code = exc.code
                # Echo the peer's code (1000 if it sent none), then end.
                await self.close(CLOSE_NORMAL if code == CLOSE_NO_STATUS else code)
                return
            if opcode == OP_PING:
                with contextlib.suppress(ConnectionError):
                    await self._send_frame(OP_PONG, payload)
                continue
            if opcode == OP_PONG:
                continue
            try:
                text = payload.decode("utf-8")
            except UnicodeDecodeError:
                await self.close(CLOSE_INVALID_DATA)
                return
            if on_text is not None:
                await on_text(text)
