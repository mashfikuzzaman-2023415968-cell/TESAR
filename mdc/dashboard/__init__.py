"""Live dashboard served by our own HTTP/1.1 + WebSocket server (no web framework).

:class:`Dashboard` wires the pieces together: the admin token
(:mod:`~mdc.dashboard.auth`), the application (:mod:`~mdc.dashboard.web`) and
the socket server (:mod:`~mdc.dashboard.httpserver`). The coordinator CLI
starts it unless ``--headless``; it runs on the coordinator's event loop and
sees the coordinator only through a :class:`~mdc.dashboard.backend.Backend`.

S.9 item 1: the dashboard binds to loopback by default. On any other address
it must be served over HTTPS with the coordinator's certificate, and it
refuses to start without an ``SSLContext``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mdc.common.config import LOOPBACK_HOSTS, Config
from mdc.common.netlog import NetLog, format_peer
from mdc.dashboard.auth import admin_token_path, ensure_admin_token
from mdc.dashboard.backend import Backend
from mdc.dashboard.httpserver import HttpServer, Limits, SecurityLogLike
from mdc.dashboard.web import DashboardApp


class DashboardRefused(RuntimeError):
    """The dashboard may not start with this configuration (S.9 item 1)."""


class Dashboard:
    """The running dashboard.

    Args:
        cfg: the full configuration (``dashboard`` and ``security`` sections).
        backend: the coordinator as the dashboard sees it.
        ssl_ctx: the coordinator's server ``SSLContext`` (required off loopback).
        netlog: console NET lines, optional.
        security_log: audit log, optional.
        events: event logger for ``dashboard_started``, optional.
        ws_ping_s, ws_timeout_s: websocket liveness (tests shorten them).
    """

    def __init__(
        self,
        cfg: Config,
        backend: Backend,
        *,
        ssl_ctx: Any = None,
        netlog: NetLog | None = None,
        security_log: SecurityLogLike | None = None,
        events: Any = None,
        ws_ping_s: float = 20.0,
        ws_timeout_s: float = 40.0,
    ) -> None:
        d = cfg.dashboard
        if d.host not in LOOPBACK_HOSTS and ssl_ctx is None:
            raise DashboardRefused(
                f"dashboard.host {d.host!r} is not loopback: it must be served over HTTPS "
                "(security.tls with the coordinator certificate)"
            )
        self.cfg = cfg
        self.netlog = netlog
        self.events = events
        self.token_path: Path = admin_token_path(cfg.security.state_dir)
        self.app = DashboardApp(
            d,
            lab_mode=cfg.security.lab_mode,
            backend=backend,
            admin_token=ensure_admin_token(cfg.security.state_dir),
            security_log=security_log,
            netlog=netlog,
            ws_ping_s=ws_ping_s,
            ws_timeout_s=ws_timeout_s,
        )
        self.server = HttpServer(
            d.host,
            d.port,
            self.app,
            ssl_ctx=ssl_ctx,
            limits=Limits(d.max_header_bytes, d.max_body_bytes, d.request_timeout_s),
            netlog=netlog,
            security_log=security_log,
        )

    @property
    def port(self) -> int:
        """The bound port (after :meth:`start`)."""
        return self.server.port

    @property
    def url(self) -> str:
        """The login URL to open in a browser."""
        scheme = "https" if self.server.tls else "http"
        host = self.cfg.dashboard.host
        shown = f"[{host}]" if ":" in host else host
        return f"{scheme}://{shown}:{self.port}/"

    async def start(self) -> int:
        """Listen, start the push loop; return the port."""
        port = await self.server.start()
        self.app.bind(port, tls=self.server.tls)
        self.app.start()
        if self.netlog is not None:
            self.netlog.local(
                format_peer(self.cfg.dashboard.host, port),
                "LISTEN",
                "dashboard",
                tls="on" if self.server.tls else "off",
            )
        if self.events is not None:
            self.events.emit(
                "dashboard_started", host=self.cfg.dashboard.host, port=port, tls=self.server.tls
            )
        return port

    async def stop(self) -> None:
        """Stop the push loop and the server (every socket closed)."""
        await self.app.stop()
        await self.server.stop()
