"""Dashboard authentication: admin token, sessions, CSRF, Host and Origin checks (S.9).

* **Admin token** (S.9 item 2): 32 random bytes (URL-safe text) generated on
  first run into ``state_dir/admin_token`` with mode 0600; re-used on later
  runs (its permissions are checked on every read). It is never printed or
  logged: the coordinator banner shows the *file path* only.
* **Login**: the submitted token is compared with :func:`hmac.compare_digest`.
  Every attempt from an address counts towards its per-minute limit, also a
  correct one, so the limit cannot be used to learn whether a guess was right.
* **Sessions**: server-side, keyed by a random 32-byte id held in an
  ``HttpOnly; SameSite=Strict`` cookie (``Secure`` on HTTPS); each session has
  its own random CSRF token, delivered in ``/api/state`` and required in the
  ``X-MDC-CSRF`` header of every state-changing request (S.9 item 3).
* **DNS rebinding** (item 4): the ``Host`` header must name the configured
  dashboard host, ``localhost`` or ``127.0.0.1`` with the dashboard port.
* **Origin** (items 3, 10, 11): POSTs and the WebSocket upgrade need an
  ``Origin`` equal to the dashboard's own origin; ``null`` is refused.
"""

from __future__ import annotations

import hmac
import secrets
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from mdc.common.ratelimit import SlidingCounter
from mdc.common.statedir import read_private_file, write_private_file

ADMIN_FILE = "admin_token"
SECRET_BYTES = 32
SESSION_COOKIE = "mdc_session"
CSRF_HEADER = "x-mdc-csrf"
LOGIN_WINDOW_S = 60.0
MAX_SESSIONS = 64
MAX_TRACKED_ADDRESSES = 1024
DEFAULT_PORTS = {"http": 80, "https": 443}
# Host names always accepted besides the configured one (S.9 item 4).
LOCAL_HOST_NAMES = ("localhost", "127.0.0.1")

Clock = Callable[[], float]


def admin_token_path(state_dir: str | Path) -> Path:
    """Where the admin token lives."""
    return Path(state_dir).expanduser() / ADMIN_FILE


def ensure_admin_token(state_dir: str | Path) -> str:
    """Return the admin token, creating it (0600) on first run.

    Raises:
        InsecurePermissionsError: if an existing token file is readable by others.
    """
    path = admin_token_path(state_dir)
    if path.exists():
        existing = read_private_file(path).decode("utf-8").strip()
        if existing:
            return existing
    fresh = secrets.token_urlsafe(SECRET_BYTES)
    write_private_file(path, fresh + "\n")
    return fresh


def token_matches(given: str, expected: str) -> bool:
    """Constant-time comparison of a submitted token."""
    return hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))


class LoginLimiter:
    """Per-address login attempts per minute (every attempt counts)."""

    def __init__(self, per_minute: int, clock: Clock = time.monotonic) -> None:
        self.per_minute = per_minute
        self._clock = clock
        self._counters: OrderedDict[str, SlidingCounter] = OrderedDict()

    def allow(self, address: str) -> bool:
        """Record one attempt from ``address``; False once over the limit."""
        counter = self._counters.get(address)
        if counter is None:
            counter = SlidingCounter(LOGIN_WINDOW_S, self._clock)
            self._counters[address] = counter
            while len(self._counters) > MAX_TRACKED_ADDRESSES:
                self._counters.popitem(last=False)
        self._counters.move_to_end(address)
        return counter.add() <= self.per_minute


@dataclass
class Session:
    """One logged-in browser."""

    sid: str
    csrf: str
    expires: float


class SessionStore:
    """Server-side sessions with a fixed lifetime (at most :data:`MAX_SESSIONS`)."""

    def __init__(self, ttl_s: float, clock: Clock = time.monotonic) -> None:
        self.ttl_s = ttl_s
        self._clock = clock
        self._sessions: OrderedDict[str, Session] = OrderedDict()

    def create(self) -> Session:
        """A new session with fresh random id and CSRF token."""
        session = Session(
            sid=secrets.token_urlsafe(SECRET_BYTES),
            csrf=secrets.token_urlsafe(SECRET_BYTES),
            expires=self._clock() + self.ttl_s,
        )
        self._sessions[session.sid] = session
        while len(self._sessions) > MAX_SESSIONS:
            self._sessions.popitem(last=False)  # the oldest login loses its session
        return session

    def get(self, sid: str | None) -> Session | None:
        """The live session for ``sid`` (expired ones are removed)."""
        if not sid:
            return None
        session = self._sessions.get(sid)
        if session is None:
            return None
        if self._clock() >= session.expires:
            del self._sessions[sid]
            return None
        return session

    def end(self, sid: str) -> None:
        """Log out."""
        self._sessions.pop(sid, None)

    def __len__(self) -> int:
        return len(self._sessions)


def session_cookie(session: Session, ttl_s: float, *, secure: bool) -> str:
    """``Set-Cookie`` value for a new session."""
    parts = [
        f"{SESSION_COOKIE}={session.sid}",
        "Path=/",
        f"Max-Age={int(ttl_s)}",
        "HttpOnly",
        "SameSite=Strict",
    ]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def clear_cookie(*, secure: bool) -> str:
    """``Set-Cookie`` value that removes the session cookie."""
    parts = [f"{SESSION_COOKIE}=", "Path=/", "Max-Age=0", "HttpOnly", "SameSite=Strict"]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def csrf_matches(session: Session, header: str | None) -> bool:
    """True when the ``X-MDC-CSRF`` header equals the session's CSRF token."""
    if not header:
        return False
    return hmac.compare_digest(header.encode("utf-8"), session.csrf.encode("utf-8"))


class OriginPolicy:
    """Which ``Host`` and ``Origin`` values belong to this dashboard.

    Args:
        host: the configured ``dashboard.host``.
        port: the port the dashboard actually listens on.
        tls: True when served over HTTPS.
    """

    def __init__(self, host: str, port: int, *, tls: bool) -> None:
        self.scheme = "https" if tls else "http"
        names = {host.lower(), *LOCAL_HOST_NAMES}
        self.hosts: frozenset[str] = frozenset(self._authorities(names, port))
        self.origins: frozenset[str] = frozenset(f"{self.scheme}://{a}" for a in self.hosts)

    def _authorities(self, names: set[str], port: int) -> set[str]:
        out = set()
        for name in names:
            shown = f"[{name}]" if ":" in name else name  # IPv6 literal
            out.add(f"{shown}:{port}")
            if DEFAULT_PORTS[self.scheme] == port:
                out.add(shown)  # browsers omit the default port
        return out

    def host_ok(self, value: str | None) -> bool:
        """DNS-rebinding guard: the ``Host`` header names this dashboard."""
        return value is not None and value.lower() in self.hosts

    def origin_ok(self, value: str | None) -> bool:
        """The ``Origin`` header is this dashboard's own origin (``null`` never is)."""
        return value is not None and value.lower() in self.origins
