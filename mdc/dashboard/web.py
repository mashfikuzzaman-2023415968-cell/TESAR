"""Dashboard routes, JSON API, static files and the WebSocket push loop (spec P11.3).

Every request first passes the ``Host`` check (DNS rebinding, S.9 item 4).
Then, per route:

* pages and reads need a session (``/dashboard`` redirects to ``/login``,
  ``/api/...`` answers 401);
* state-changing routes are POST with a JSON body and need a session, an
  ``Origin`` equal to the dashboard's own, and the session's CSRF token in
  ``X-MDC-CSRF`` (S.9 item 3); ``POST /login`` needs only the Origin and is
  rate-limited per address;
* ``/ws`` needs the session cookie and the Origin (S.9 item 11).

Static files come from a table read once at startup; a request never touches
the filesystem (S.9 item 12). Nothing from a request is ever reflected into a
page: ``/login?failed=1`` only removes a fixed ``hidden`` attribute.

Push loop: each socket has an outgoing queue bounded at
:data:`QUEUE_MAX` events. A slow browser keeps the oldest queued events,
newer ones are dropped and counted, and the count travels with the next
``state`` message (S.9 item 11). Events can be emitted from worker threads,
so they enter the loop through ``call_soon_threadsafe``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from importlib import resources
from typing import Any
from urllib.parse import parse_qsl

from mdc.common.config import POLICIES, DashboardConfig
from mdc.common.netlog import NetLog, format_peer
from mdc.common.validation import CONTROL_ACTIONS, ID_RE, MAX_SLOWDOWN
from mdc.dashboard.auth import (
    CSRF_HEADER,
    SESSION_COOKIE,
    LoginLimiter,
    OriginPolicy,
    Session,
    SessionStore,
    clear_cookie,
    csrf_matches,
    session_cookie,
    token_matches,
)
from mdc.dashboard.backend import Backend, JobRunningError
from mdc.dashboard.httpserver import (
    HttpError,
    Request,
    Response,
    Router,
    SecurityLogLike,
    WebSocketUpgrade,
    error_response,
    html_response,
    json_response,
    redirect,
)
from mdc.dashboard.websocket import WebSocket, check_upgrade

log = logging.getLogger(__name__)

QUEUE_MAX = 1000
SESSION_PREFIX = 8
MAX_IMAGE_NAME = 255
MAX_BLUR = 64
LOGIN_ERROR_HIDDEN = b'<p id="login-error" hidden>'
LOGIN_ERROR_SHOWN = b'<p id="login-error">'
_COMMON_KEYS = {"policy", "alpha", "verification", "check_all", "adaptive"}
JOB_KEYS = frozenset({*_COMMON_KEYS, "image", "blur_iterations"})
MATRIX_JOB_KEYS = frozenset({*_COMMON_KEYS, "matrix_size"})
MATRIX_SIZES = frozenset({512, 1024, 2048})  # what the form offers
CONTROL_KEYS = frozenset({"action", "value"})
MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
}


def load_static() -> dict[str, tuple[str, bytes]]:
    """``{file name: (content type, bytes)}`` for every file in ``static/`` (read once)."""
    table: dict[str, tuple[str, bytes]] = {}
    for entry in resources.files("mdc.dashboard").joinpath("static").iterdir():
        name = entry.name
        suffix = name[name.rfind(".") :] if "." in name else ""
        if entry.is_file() and suffix in MIME and not name.startswith("."):
            table[name] = (MIME[suffix], entry.read_bytes())
    return table


def _number(value: object) -> float | None:
    """``value`` as a finite float, or None (bools are not numbers here)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def validate_job(body: dict[str, Any], images: list[str]) -> dict[str, Any]:
    """Strict check of the job form (exact keys and types), or raise ``HttpError(400)``.

    An image job names an image and its blur iterations; a matrix job a size instead.
    """
    matrix = set(body) == MATRIX_JOB_KEYS
    if not matrix and set(body) != JOB_KEYS:
        raise HttpError(400, "bad_fields")
    if body["policy"] not in POLICIES:
        raise HttpError(400, "bad_policy")
    alpha = _number(body["alpha"])
    if alpha is None or not 0.0 <= alpha <= 1.0:
        raise HttpError(400, "bad_alpha")
    if matrix:
        size = body["matrix_size"]
        if type(size) is not int or size not in MATRIX_SIZES:
            raise HttpError(400, "bad_matrix_size")
    else:
        image = body["image"]
        if not isinstance(image, str) or len(image) > MAX_IMAGE_NAME or image not in images:
            raise HttpError(400, "bad_image")
        blur = body["blur_iterations"]
        if type(blur) is not int or not 1 <= blur <= MAX_BLUR:
            raise HttpError(400, "bad_blur_iterations")
    for key in ("verification", "check_all", "adaptive"):
        if type(body[key]) is not bool:
            raise HttpError(400, f"bad_{key}")
    if body["check_all"] and not body["verification"]:
        raise HttpError(400, "bad_check_all")
    return body


def validate_control(body: dict[str, Any]) -> tuple[str, float | None]:
    """Strict check of a demo control body (same ranges as the CONTROL message)."""
    if not set(body) <= CONTROL_KEYS or "action" not in body:
        raise HttpError(400, "bad_fields")
    action, raw = body["action"], body.get("value")
    if action not in CONTROL_ACTIONS:
        raise HttpError(400, "bad_action")
    value = _number(raw)
    if action in {"set_malicious", "set_drop"}:
        if value is None or not 0.0 <= value <= 1.0:
            raise HttpError(400, "bad_value")
        return action, value
    if action == "set_slowdown":
        if value is None or not 1.0 <= value <= MAX_SLOWDOWN:
            raise HttpError(400, "bad_value")
        return action, value
    if raw is not None:
        raise HttpError(400, "bad_value")
    return action, None


def json_body(req: Request) -> dict[str, Any]:
    """The request body as a JSON object (S.9 item 3: state changes are JSON only)."""
    ctype = req.headers.get("content-type", "").split(";")[0].strip().lower()
    if ctype != "application/json":
        raise HttpError(415, "json_required")
    try:
        body = json.loads(req.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HttpError(400, "bad_json") from exc
    if not isinstance(body, dict):
        raise HttpError(400, "bad_json")
    return body


@dataclass(eq=False)  # identity semantics: clients live in a set
class PushClient:
    """One connected browser: its socket and bounded outgoing queue.

    Events and state messages share one bound of :data:`QUEUE_MAX`. A state message carries only
    the tiles that changed since the previous tick, so a client that lost one is marked
    ``resync`` and its next state message carries the whole grid again.
    """

    ws: WebSocket
    queue: deque[dict[str, Any]] = field(default_factory=deque)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    dropped: int = 0
    resync: bool = False

    def _drop(self) -> None:
        self.dropped += 1
        self.ws.dropped = self.dropped

    def offer_event(self, event: dict[str, Any]) -> None:
        """Queue an event unless the queue is full (then count it as dropped)."""
        if len(self.queue) >= QUEUE_MAX:
            self._drop()
            return
        self.queue.append({"kind": "event", "data": event})
        self.wake.set()

    def offer_state(self, update: dict[str, Any], full_grid: Callable[[], dict[str, Any]]) -> None:
        """Queue a state message (with ``dropped``) unless the queue is full.

        ``full_grid()`` returns ``{"grid", "tiles"}``; it is called only for a client that
        missed a state message, so the common case costs nothing extra.
        """
        if len(self.queue) >= QUEUE_MAX:
            self._drop()
            self.resync = True
            return
        data = {**update, "dropped": self.dropped}
        if self.resync:
            data.update(full_grid())
            self.resync = False
        self.queue.append({"kind": "state", "data": data})
        self.wake.set()


Handler = Callable[[Request], Awaitable[Response | WebSocketUpgrade]]


class DashboardApp:
    """The dashboard application (an ``HttpServer`` app).

    Args:
        cfg: ``dashboard`` config section.
        lab_mode: ``security.lab_mode`` (demo controls need it too).
        backend: the coordinator as seen through :class:`Backend`.
        admin_token: the login token (never logged).
        security_log: audit log, optional.
        netlog: console NET lines for the websocket, optional.
        ws_ping_s, ws_timeout_s: websocket liveness (tests shorten them).
    """

    def __init__(
        self,
        cfg: DashboardConfig,
        *,
        lab_mode: bool,
        backend: Backend,
        admin_token: str,
        security_log: SecurityLogLike | None = None,
        netlog: NetLog | None = None,
        ws_ping_s: float = 20.0,
        ws_timeout_s: float = 40.0,
    ) -> None:
        self.cfg = cfg
        self.lab_mode = lab_mode
        self.backend = backend
        self._admin_token = admin_token
        self.security_log = security_log
        self.netlog = netlog
        self.ws_ping_s = ws_ping_s
        self.ws_timeout_s = ws_timeout_s
        self.sessions = SessionStore(cfg.session_ttl_s)
        self.limiter = LoginLimiter(cfg.login_rate_limit_per_min)
        self.static = load_static()
        self.origins: OriginPolicy | None = None
        self.tls = False
        self.clients: set[PushClient] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ticker: asyncio.Task[None] | None = None
        self.router = Router()
        self._routes()

    # ------------------------------------------------------------ lifecycle

    def bind(self, port: int, *, tls: bool) -> None:
        """Called once the server listens: fixes the allowed Host/Origin values."""
        self.tls = tls
        self.origins = OriginPolicy(self.cfg.host, port, tls=tls)

    def start(self) -> None:
        """Start the push loop (call from the event loop)."""
        self._loop = asyncio.get_running_loop()
        self.backend.subscribe(self._on_event)
        self._ticker = asyncio.create_task(self._tick())

    async def stop(self) -> None:
        """Stop the push loop."""
        self.backend.unsubscribe(self._on_event)
        if self._ticker is not None:
            self._ticker.cancel()
            with contextlib.suppress(BaseException):
                await self._ticker
            self._ticker = None

    def _on_event(self, event: dict[str, Any]) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        with contextlib.suppress(RuntimeError):  # loop closing
            loop.call_soon_threadsafe(self._fanout, event)

    def _fanout(self, event: dict[str, Any]) -> None:
        for client in list(self.clients):
            client.offer_event(event)

    async def _tick(self) -> None:
        while True:
            await asyncio.sleep(self.cfg.push_interval_s)
            if not self.clients:
                continue
            try:
                update = self.backend.state_update()
            except Exception:
                log.exception("dashboard state update failed")
                continue
            for client in list(self.clients):
                client.offer_state(update, self._full_grid)

    def _full_grid(self) -> dict[str, Any]:
        state = self.backend.state()
        return {"grid": state["grid"], "tiles": state["tiles"]}

    # ------------------------------------------------------------ checks

    def _audit(self, event_type: str, req: Request, **fields: Any) -> None:
        if self.security_log is not None:
            self.security_log.emit(event_type, peer_ip=req.peer[0], path=req.path, **fields)

    def _session(self, req: Request) -> Session | None:
        return self.sessions.get(req.cookies.get(SESSION_COOKIE))

    def _origin_ok(self, req: Request) -> bool:
        ok = self.origins is not None and self.origins.origin_ok(req.headers.get("origin"))
        if not ok:
            self._audit("origin_rejected", req)
        return ok

    def _guard_post(self, req: Request) -> Session | Response:
        """Session + Origin + CSRF for state-changing routes."""
        session = self._session(req)
        if session is None:
            return error_response(401, "unauthorized")
        if not self._origin_ok(req):
            return error_response(403, "bad_origin")
        if not csrf_matches(session, req.headers.get(CSRF_HEADER)):
            self._audit("csrf_rejected", req)
            return error_response(403, "bad_csrf")
        return session

    async def __call__(self, req: Request) -> Response | WebSocketUpgrade:
        """Host check, then route."""
        if self.origins is None or not self.origins.host_ok(req.headers.get("host")):
            self._audit("host_rejected", req)
            return error_response(400, "bad_host")
        try:
            return await self.router(req)
        except HttpError as exc:
            resp = error_response(exc.status, exc.code)
            resp.headers.extend(exc.headers)
            return resp

    # ------------------------------------------------------------ routes

    def _routes(self) -> None:
        add = self.router.add
        add("GET", "/", self._root)
        add("GET", "/dashboard", self._dashboard)
        add("GET", "/login", self._login_page)
        add("POST", "/login", self._login)
        add("POST", "/logout", self._logout)
        add("GET", "/static/{name}", self._static)
        add("GET", "/healthz", self._healthz)
        add("GET", "/api/state", self._api_state)
        add("GET", "/api/images", self._api_images)
        add("POST", "/api/job/start", self._api_job_start)
        add("POST", "/api/workers/{id}/control", self._api_control)
        add("GET", "/api/output.png", self._api_output)
        add("GET", "/api/input.png", self._api_input)
        add("GET", "/api/report", self._api_report)
        add("GET", "/ws", self._ws)

    async def _root(self, req: Request) -> Response:
        return redirect("/dashboard")

    def _page(self, name: str) -> bytes:
        entry = self.static.get(name)
        if entry is None:
            raise HttpError(404, "not_found")
        return entry[1]

    async def _dashboard(self, req: Request) -> Response:
        if self._session(req) is None:
            return redirect("/login")
        return html_response(self._page("index.html"))

    async def _login_page(self, req: Request) -> Response:
        page = self._page("login.html")
        if req.query.get("failed") == "1":
            page = page.replace(LOGIN_ERROR_HIDDEN, LOGIN_ERROR_SHOWN, 1)
        return html_response(page)

    async def _login(self, req: Request) -> Response:
        if not self._origin_ok(req):
            return error_response(403, "bad_origin")
        ctype = req.headers.get("content-type", "").split(";")[0].strip().lower()
        as_form = ctype == "application/x-www-form-urlencoded"
        # Every attempt counts, also a correct one (S.9 item 2).
        if not self.limiter.allow(req.peer[0]):
            self._audit("dashboard_login_failed", req, reason="rate_limited")
            return error_response(429, "too_many_attempts")
        if as_form:
            try:
                fields = dict(parse_qsl(req.body.decode("utf-8"), max_num_fields=8))
            except (UnicodeDecodeError, ValueError):
                fields = {}
            given = fields.get("token", "")
        else:
            given_obj = json_body(req).get("token")
            given = given_obj if isinstance(given_obj, str) else ""
        if not given or not token_matches(given, self._admin_token):
            self._audit("dashboard_login_failed", req, reason="bad_token")
            if as_form:
                return redirect("/login?failed=1", 303)
            return error_response(401, "bad_token")
        session = self.sessions.create()
        cookie = ("Set-Cookie", session_cookie(session, self.cfg.session_ttl_s, secure=self.tls))
        resp = redirect("/dashboard", 303) if as_form else json_response({"ok": True})
        resp.headers.append(cookie)
        return resp

    async def _logout(self, req: Request) -> Response:
        guard = self._guard_post(req)
        if isinstance(guard, Response):
            return guard
        self.sessions.end(guard.sid)
        resp = redirect("/login", 303)
        resp.headers.append(("Set-Cookie", clear_cookie(secure=self.tls)))
        return resp

    async def _static(self, req: Request) -> Response:
        entry = self.static.get(req.params.get("name", ""))
        if entry is None:
            return error_response(404, "not_found")
        ctype, body = entry
        return Response(200, [("Content-Type", ctype), ("Cache-Control", "no-cache")], body)

    async def _healthz(self, req: Request) -> Response:
        return json_response({"ok": True})

    async def _api_state(self, req: Request) -> Response:
        session = self._session(req)
        if session is None:
            return error_response(401, "unauthorized")
        return json_response({**self.backend.state(), "csrf": session.csrf})

    async def _api_images(self, req: Request) -> Response:
        if self._session(req) is None:
            return error_response(401, "unauthorized")
        return json_response(await self.backend.images())

    async def _api_job_start(self, req: Request) -> Response:
        guard = self._guard_post(req)
        if isinstance(guard, Response):
            return guard
        names = [str(i["name"]) for i in await self.backend.images()]
        params = validate_job(json_body(req), names)
        try:
            await self.backend.start_job(params)
        except JobRunningError:
            return error_response(409, "job_running")
        except ValueError:
            return error_response(400, "bad_request")
        return json_response({"ok": True})

    async def _api_control(self, req: Request) -> Response:
        guard = self._guard_post(req)
        if isinstance(guard, Response):
            return guard
        if not (self.lab_mode and self.cfg.demo_controls):
            return error_response(403, "demo_controls_disabled")
        worker_id = req.params.get("id", "")
        if not ID_RE.fullmatch(worker_id):
            return error_response(400, "bad_worker_id")
        action, value = validate_control(json_body(req))
        try:
            sent = await self.backend.control(worker_id, action, value)
        except PermissionError:
            return error_response(403, "not_controllable")
        if not sent:
            return error_response(404, "worker_not_connected")
        return json_response({"ok": True})

    @staticmethod
    def _png(body: bytes | None) -> Response:
        if body is None:
            return error_response(404, "not_found")
        return Response(200, [("Content-Type", "image/png")], body)

    async def _api_output(self, req: Request) -> Response:
        if self._session(req) is None:
            return error_response(401, "unauthorized")
        return self._png(await self.backend.output_png())

    async def _api_input(self, req: Request) -> Response:
        if self._session(req) is None:
            return error_response(401, "unauthorized")
        return self._png(await self.backend.input_png())

    async def _api_report(self, req: Request) -> Response:
        if self._session(req) is None:
            return error_response(401, "unauthorized")
        report = await self.backend.report()
        if report is None:
            return error_response(404, "not_found")
        resp = json_response(report)
        resp.headers.append(("Content-Disposition", 'attachment; filename="report.json"'))
        return resp

    async def _ws(self, req: Request) -> Response | WebSocketUpgrade:
        session = self._session(req)
        if session is None:
            return error_response(401, "unauthorized")
        if not self._origin_ok(req):
            return error_response(403, "bad_origin")
        if len(self.clients) >= self.cfg.max_ws_clients:
            return error_response(503, "too_many_clients")
        headers = check_upgrade(req)
        peer = format_peer(req.peer[0], req.peer[1])

        async def run(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            ws = WebSocket(
                reader,
                writer,
                peer=peer,
                session_prefix=session.sid[:SESSION_PREFIX],
                netlog=self.netlog,
                ping_interval_s=self.ws_ping_s,
                pong_timeout_s=self.ws_timeout_s,
            )
            await self._serve_socket(ws, session)

        return WebSocketUpgrade(headers, run)

    async def _serve_socket(self, ws: WebSocket, session: Session) -> None:
        client = PushClient(ws)
        # The snapshot goes first; events from now on queue behind it.
        client.queue.append(
            {"kind": "snapshot", "data": {**self.backend.state(), "csrf": session.csrf}}
        )
        client.wake.set()
        self.clients.add(client)
        sender = asyncio.create_task(self._sender(client))
        try:
            await ws.run()
        finally:
            self.clients.discard(client)
            sender.cancel()
            with contextlib.suppress(BaseException):
                await sender

    @staticmethod
    async def _sender(client: PushClient) -> None:
        while not client.ws.closed:
            await client.wake.wait()
            client.wake.clear()
            while client.queue and not client.ws.closed:
                message = client.queue.popleft()
                try:
                    # A peer that stops reading would block this send (and its pings, which
                    # share the write lock) forever: give it the pong timeout, then drop it.
                    async with asyncio.timeout(client.ws.pong_timeout_s):
                        await client.ws.send_json(message)
                except TimeoutError:
                    client.ws.writer.transport.abort()
                    return
                except (ConnectionError, OSError):
                    return
