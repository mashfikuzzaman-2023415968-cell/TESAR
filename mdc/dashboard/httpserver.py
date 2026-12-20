"""Hand-written HTTP/1.1 server for the dashboard (spec P11.1, S.9 item 12).

Lab requirement R1: the dashboard's web server is our own code on
``asyncio.start_server`` (plain stdlib sockets underneath), not a framework
and not ``http.server``. It is deliberately small:

* **one request per connection** (``Connection: close``), so there is no
  keep-alive, no pipelining and no request smuggling between requests; the
  only exception is a WebSocket upgrade, after which the socket belongs to
  :mod:`mdc.dashboard.websocket`;
* the whole request (head and body) must arrive within
  ``request_timeout_s`` (slowloris guard), the head within
  ``max_header_bytes`` and at most :data:`MAX_HEADERS` headers, the body
  within ``max_body_bytes`` and only with a valid ``Content-Length``;
* ``Transfer-Encoding`` is refused with 501 (no chunked bodies means no TE/CL
  ambiguity), duplicate ``Host``/``Content-Length``/``Cookie``/``Origin`` →
  400, methods other than GET/POST/HEAD → 405, an HTTP/2 preface → close;
* header names must be RFC 7230 tokens and values printable ASCII (no CR/LF:
  header injection), paths are percent-decoded once, normalized, and refused
  if they contain ``..``, ``\\``, NUL or an encoded separator.

Parser rejections are answered with a generic ``{"error": "<code>"}`` body,
logged as a ``REFUSE`` NET line and an ``http_rejected`` security event.
Handler exceptions become a generic 500; the traceback goes to the log only,
never to the client (S.9 item 9).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from email.utils import formatdate
from typing import Any, Protocol
from urllib.parse import parse_qsl, unquote

from mdc.common.netlog import INFO, NetLog, format_peer
from mdc.dashboard.headers import security_headers

log = logging.getLogger(__name__)

MAX_HEADERS = 64
MAX_QUERY_PARAMS = 32
METHODS = frozenset({"GET", "POST", "HEAD"})
VERSIONS = frozenset({"HTTP/1.0", "HTTP/1.1"})
# Headers whose duplicates would make the request ambiguous (S.9 item 12).
SINGLE_HEADERS = frozenset({"host", "content-length", "cookie", "origin"})
HTTP2_PREFACE = b"PRI * HTTP/2.0"
HTTP_CLIENT_ERROR = 400
HTTP_SERVER_ERROR = 500

REASONS: dict[int, str] = {
    101: "Switching Protocols",
    200: "OK",
    204: "No Content",
    302: "Found",
    303: "See Other",
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    408: "Request Timeout",
    409: "Conflict",
    411: "Length Required",
    413: "Content Too Large",
    415: "Unsupported Media Type",
    426: "Upgrade Required",
    429: "Too Many Requests",
    431: "Request Header Fields Too Large",
    500: "Internal Server Error",
    501: "Not Implemented",
    503: "Service Unavailable",
    505: "HTTP Version Not Supported",
}

_TOKEN_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_VALUE_RE = re.compile(r"^[\t\x20-\x7e]*$")
_TARGET_RE = re.compile(r"^/[\x21-\x7e]*$")
_ENCODED_SEPARATOR_RE = re.compile(r"%(2f|5c|00)", re.IGNORECASE)
_DIGITS_RE = re.compile(r"^[0-9]{1,12}$")


class HttpError(Exception):
    """A request the parser refuses.

    Args:
        status: HTTP status to answer with.
        code: short machine-readable code for the generic JSON body.
        close_only: drop the connection without any response (HTTP/2 preface).
        headers: extra response headers (e.g. ``Allow`` on 405).
    """

    def __init__(
        self,
        status: int,
        code: str,
        *,
        close_only: bool = False,
        headers: list[tuple[str, str]] | None = None,
    ) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.close_only = close_only
        self.headers = headers or []


@dataclass(frozen=True)
class Limits:
    """Parser limits (from ``dashboard.*`` config)."""

    max_header_bytes: int = 8192
    max_body_bytes: int = 65536
    request_timeout_s: float = 10.0


@dataclass
class Request:
    """One parsed HTTP request. Header names are lower-case."""

    method: str
    target: str
    path: str
    query: dict[str, str]
    version: str
    headers: dict[str, str]
    cookies: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    peer: tuple[str, int] = ("", 0)
    params: dict[str, str] = field(default_factory=dict)  # router {param} values


@dataclass
class Response:
    """One HTTP response; the server adds Date, Content-Length, Connection and security headers."""

    status: int
    headers: list[tuple[str, str]] = field(default_factory=list)
    body: bytes = b""


@dataclass
class WebSocketUpgrade:
    """Returned by an app to take over the socket after a ``101`` response.

    ``run(reader, writer)`` owns the connection until it returns; the server
    then closes the socket.
    """

    headers: list[tuple[str, str]]
    run: Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


App = Callable[[Request], Awaitable[Response | WebSocketUpgrade]]
Handler = Callable[[Request], Awaitable[Response | WebSocketUpgrade]]


class SecurityLogLike(Protocol):
    """The part of :class:`~mdc.coordinator.security_log.SecurityLog` we use."""

    def emit(self, event_type: str, **fields: Any) -> dict[str, Any] | None:
        """Record one security event."""


# ------------------------------------------------------------------ responses


def json_response(obj: object, status: int = 200) -> Response:
    """A compact JSON response."""
    body = json.dumps(obj, separators=(",", ":"), allow_nan=False).encode()
    return Response(status, [("Content-Type", "application/json")], body)


def text_response(text: str, status: int = 200) -> Response:
    """A plain-text response."""
    return Response(status, [("Content-Type", "text/plain; charset=utf-8")], text.encode())


def html_response(body: bytes, status: int = 200) -> Response:
    """An HTML response from bytes."""
    return Response(status, [("Content-Type", "text/html; charset=utf-8")], body)


def redirect(location: str, status: int = 302) -> Response:
    """A redirect to a local path (never to a value taken from the request)."""
    return Response(status, [("Location", location)], b"")


def error_response(status: int, code: str) -> Response:
    """Generic ``{"error": code}``: never exception text or a traceback (S.9 item 9)."""
    return json_response({"error": code}, status)


# ------------------------------------------------------------------ parsing


def normalize_path(raw: str) -> str:
    """Percent-decode and normalize a request path, or raise ``HttpError(400)``.

    Refuses encoded separators (``%2f``, ``%5c``, ``%00``) before decoding and
    ``..`` segments, backslashes, NUL or control characters after it, so the
    result can never climb out of a directory or smuggle a separator.
    """
    if not _TARGET_RE.fullmatch(raw) or _ENCODED_SEPARATOR_RE.search(raw):
        raise HttpError(400, "bad_path")
    try:
        decoded = unquote(raw, errors="strict")
    except UnicodeDecodeError as exc:
        raise HttpError(400, "bad_path") from exc
    if "\\" in decoded or any(ord(c) < 0x20 or ord(c) == 0x7F for c in decoded):  # noqa: PLR2004
        raise HttpError(400, "bad_path")
    segments = [s for s in decoded.split("/") if s not in ("", ".")]
    if ".." in segments:
        raise HttpError(400, "bad_path")
    return "/" + "/".join(segments)


def parse_query(raw: str) -> dict[str, str]:
    """Query parameters; the first value of a name wins; at most 32 parameters."""
    pairs = parse_qsl(raw, keep_blank_values=True, max_num_fields=MAX_QUERY_PARAMS + 1)
    if len(pairs) > MAX_QUERY_PARAMS:
        raise HttpError(400, "too_many_params")
    query: dict[str, str] = {}
    for name, value in pairs:
        query.setdefault(name, value)
    return query


def parse_cookies(header: str) -> dict[str, str]:
    """``a=1; b=2`` → dict (first value wins; malformed pairs are ignored)."""
    cookies: dict[str, str] = {}
    for part in header.split(";"):
        name, sep, value = part.strip().partition("=")
        name = name.strip()
        if sep and _TOKEN_RE.fullmatch(name):
            cookies.setdefault(name, value.strip())
    return cookies


def parse_head(head: bytes) -> Request:
    """Parse the request line and headers (everything up to the blank line).

    Raises:
        HttpError: for every malformed or refused request (S.9 item 12).
    """
    if head.startswith(HTTP2_PREFACE):
        raise HttpError(400, "http2_preface", close_only=True)
    try:
        text = head.decode("ascii")
    except UnicodeDecodeError as exc:
        raise HttpError(400, "non_ascii") from exc
    lines = text.split("\r\n")
    while lines and lines[-1] == "":
        lines.pop()
    if not lines:
        raise HttpError(400, "empty_request")
    parts = lines[0].split(" ")
    if len(parts) != 3:  # noqa: PLR2004 - METHOD SP TARGET SP VERSION
        raise HttpError(400, "bad_request_line")
    method, target, version = parts
    if not _TOKEN_RE.fullmatch(method):
        raise HttpError(400, "bad_method")
    if version not in VERSIONS:
        raise HttpError(505, "bad_version")
    if method not in METHODS:
        raise HttpError(405, "method_not_allowed", headers=[("Allow", "GET, POST, HEAD")])
    headers = parse_headers(lines[1:])
    if "transfer-encoding" in headers:
        raise HttpError(501, "transfer_encoding")
    raw_path, _, raw_query = target.partition("?")
    return Request(
        method=method,
        target=target,
        path=normalize_path(raw_path),
        query=parse_query(raw_query),
        version=version,
        headers=headers,
        cookies=parse_cookies(headers.get("cookie", "")),
    )


def parse_headers(lines: list[str]) -> dict[str, str]:
    """Header lines → lower-case dict (S.9 item 12 rules), or raise ``HttpError``."""
    if len(lines) > MAX_HEADERS:
        raise HttpError(431, "too_many_headers")
    headers: dict[str, str] = {}
    for line in lines:
        name, sep, value = line.partition(":")
        if not sep or not _TOKEN_RE.fullmatch(name):
            raise HttpError(400, "bad_header")
        value = value.strip(" \t")
        if not _VALUE_RE.fullmatch(value):
            raise HttpError(400, "bad_header_value")
        key = name.lower()
        if key in headers:
            if key in SINGLE_HEADERS:
                raise HttpError(400, "duplicate_header")
            headers[key] = f"{headers[key]}, {value}"
        else:
            headers[key] = value
    return headers


def content_length(req: Request, limits: Limits) -> int:
    """The body length to read (0 without a body), or raise ``HttpError``."""
    raw = req.headers.get("content-length")
    if raw is None:
        if req.method == "POST":
            raise HttpError(411, "length_required")
        return 0
    if not _DIGITS_RE.fullmatch(raw):
        raise HttpError(400, "bad_content_length")
    length = int(raw)
    if length > limits.max_body_bytes:
        raise HttpError(413, "body_too_large")
    return length


def encode_response(resp: Response, path: str, *, head_only: bool = False) -> bytes:
    """Serialize a response with Date, Content-Length, Connection and security headers."""
    reason = REASONS.get(resp.status, "Unknown")
    lines = [f"HTTP/1.1 {resp.status} {reason}"]
    own = {name.lower() for name, _ in resp.headers}
    for name, value in resp.headers:
        lines.append(f"{name}: {value}")
    for name, value in security_headers(path):
        if name.lower() not in own:
            lines.append(f"{name}: {value}")
    lines.append(f"Date: {formatdate(usegmt=True)}")
    lines.append(f"Content-Length: {len(resp.body)}")
    lines.append("Connection: close")
    head = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")
    return head if head_only else head + resp.body


def encode_upgrade(upgrade: WebSocketUpgrade) -> bytes:
    """The ``101 Switching Protocols`` head (no Content-Length, no ``Connection: close``)."""
    lines = ["HTTP/1.1 101 Switching Protocols"]
    lines += [f"{name}: {value}" for name, value in upgrade.headers]
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")


# ------------------------------------------------------------------ router


class Router:
    """Exact paths and single ``{param}`` segments, with per-route methods.

    ``HEAD`` is answered by the ``GET`` handler (the server drops the body).
    An unknown path is 404, a known path with another method 405 + ``Allow``.
    """

    def __init__(self) -> None:
        self._exact: dict[str, dict[str, Handler]] = {}
        self._patterns: list[tuple[list[str], dict[str, Handler]]] = []

    def add(self, method: str, path: str, handler: Handler) -> None:
        """Register ``handler`` for ``method path``."""
        if "{" in path:
            segments = path.strip("/").split("/")
            for pattern, handlers in self._patterns:
                if pattern == segments:
                    handlers[method] = handler
                    return
            self._patterns.append((segments, {method: handler}))
        else:
            self._exact.setdefault(path, {})[method] = handler

    def _match(self, path: str) -> tuple[dict[str, Handler], dict[str, str]] | None:
        if path in self._exact:
            return self._exact[path], {}
        segments = path.strip("/").split("/")
        for pattern, handlers in self._patterns:
            if len(pattern) != len(segments):
                continue
            params: dict[str, str] = {}
            for want, got in zip(pattern, segments, strict=True):
                if want.startswith("{") and want.endswith("}"):
                    params[want[1:-1]] = got
                elif want != got:
                    break
            else:
                return handlers, params
        return None

    async def __call__(self, req: Request) -> Response | WebSocketUpgrade:
        """Dispatch ``req`` to its handler."""
        found = self._match(req.path)
        if found is None:
            return error_response(404, "not_found")
        handlers, params = found
        method = "GET" if req.method == "HEAD" else req.method
        handler = handlers.get(method)
        if handler is None:
            allowed = sorted(handlers) + (["HEAD"] if "GET" in handlers else [])
            resp = error_response(405, "method_not_allowed")
            resp.headers.append(("Allow", ", ".join(allowed)))
            return resp
        req.params = params
        return await handler(req)


# ------------------------------------------------------------------ server


class HttpServer:
    """The dashboard's socket server.

    Args:
        host: bind address (loopback by default, S.9 item 1).
        port: TCP port (0 = any free port).
        app: async callable ``Request -> Response | WebSocketUpgrade``.
        ssl_ctx: the coordinator's server context for HTTPS, or ``None``.
        limits: parser limits.
        netlog: console NET lines (``HTTP``, ``REFUSE``), optional.
        security_log: audit log for ``http_rejected``, optional.
    """

    def __init__(
        self,
        host: str,
        port: int,
        app: App,
        *,
        ssl_ctx: Any = None,
        limits: Limits | None = None,
        netlog: NetLog | None = None,
        security_log: SecurityLogLike | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.app = app
        self.ssl_ctx = ssl_ctx
        self.limits = limits or Limits()
        self.netlog = netlog
        self.security_log = security_log
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self._tasks: set[asyncio.Task[None]] = set()

    @property
    def tls(self) -> bool:
        """True when serving HTTPS."""
        return self.ssl_ctx is not None

    async def start(self) -> int:
        """Listen; return the bound port."""
        self._server = await asyncio.start_server(
            self._handle,
            self.host,
            self.port,
            ssl=self.ssl_ctx,
            ssl_handshake_timeout=self.limits.request_timeout_s if self.ssl_ctx else None,
            limit=self.limits.max_header_bytes,
        )
        self.port = int(self._server.sockets[0].getsockname()[1])
        return self.port

    async def stop(self) -> None:
        """Stop listening and abort every open connection (also open websockets)."""
        if self._server is not None:
            self._server.close()
        for writer in list(self._writers):
            with contextlib.suppress(Exception):
                writer.transport.abort()
        for task in list(self._tasks):
            task.cancel()
        for task in list(self._tasks):
            with contextlib.suppress(BaseException):
                await task
        if self._server is not None:
            await self._server.wait_closed()
            self._server = None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        self._writers.add(writer)
        peername = writer.get_extra_info("peername") or ("", 0)
        peer = (str(peername[0]), int(peername[1]))
        try:
            await self._serve_one(reader, writer, peer)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            self._writers.discard(writer)
            if task is not None:
                self._tasks.discard(task)
            await self._close(writer)

    async def _close(self, writer: asyncio.StreamWriter) -> None:
        """Flush what is still buffered, then close; abort a peer that stops reading.

        ``drain()`` returns once the buffer is below its low-water mark, not empty:
        aborting right away cut the end off large responses (2.7 MB input.png).
        """
        writer.close()
        try:
            async with asyncio.timeout(self.limits.request_timeout_s):
                await writer.wait_closed()
        except (TimeoutError, ConnectionError, OSError):
            writer.transport.abort()

    async def _read_request(self, reader: asyncio.StreamReader, peer: tuple[str, int]) -> Request:
        async with asyncio.timeout(self.limits.request_timeout_s):
            try:
                head = await reader.readuntil(b"\r\n\r\n")
            except asyncio.LimitOverrunError as exc:
                raise HttpError(431, "header_too_large") from exc
            req = parse_head(head)
            length = content_length(req, self.limits)
            if length:
                req.body = await reader.readexactly(length)
        req.peer = peer
        return req

    async def _serve_one(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, peer: tuple[str, int]
    ) -> None:
        start = time.monotonic()
        try:
            req = await self._read_request(reader, peer)
        except TimeoutError:
            self._refuse(peer, HttpError(408, "request_timeout"))
            await self._write(writer, encode_response(error_response(408, "request_timeout"), "/"))
            return
        except HttpError as exc:
            self._refuse(peer, exc)
            if not exc.close_only:
                resp = error_response(exc.status, exc.code)
                resp.headers.extend(exc.headers)
                await self._write(writer, encode_response(resp, "/"))
            return
        try:
            result = await self.app(req)
        except Exception:
            # The traceback is for the operator's log only (S.9 item 9).
            log.exception("dashboard handler failed for %s %s", req.method, req.path)
            result = error_response(500, "internal_error")
        if isinstance(result, WebSocketUpgrade):
            await self._write(writer, encode_upgrade(result))
            self._http_line(peer, req, 101, 0, start)
            try:
                await result.run(reader, writer)
            except (ConnectionError, asyncio.IncompleteReadError):
                pass
            except Exception:
                log.exception("websocket handler failed for %s", req.path)
            return
        data = encode_response(result, req.path, head_only=req.method == "HEAD")
        await self._write(writer, data)
        self._http_line(peer, req, result.status, len(result.body), start)

    @staticmethod
    async def _write(writer: asyncio.StreamWriter, data: bytes) -> None:
        writer.write(data)
        await writer.drain()

    def _http_line(
        self, peer: tuple[str, int], req: Request, status: int, nbytes: int, start: float
    ) -> None:
        if self.netlog is None:
            return
        # 2xx/3xx at verbose level (the catalogue default), 4xx/5xx at normal.
        sev = INFO if status >= HTTP_CLIENT_ERROR else None
        self.netlog.received(
            format_peer(peer[0], peer[1]),
            "HTTP",
            sev=sev,
            method=req.method,
            status=status,
            bytes=nbytes,
            ms=round((time.monotonic() - start) * 1000, 1),
            # Last: a long path (worker ids) is what the 160-character cap may cut.
            path=req.path,
        )

    def _refuse(self, peer: tuple[str, int], exc: HttpError) -> None:
        if self.netlog is not None:
            self.netlog.conn(
                format_peer(peer[0], peer[1]), "REFUSE", "http request refused", reason=exc.code
            )
        if self.security_log is not None:
            self.security_log.emit("http_rejected", peer_ip=peer[0], reason=exc.code)
