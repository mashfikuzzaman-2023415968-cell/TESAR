"""Console network-activity logger (spec Section 6.5, lab requirement R6).

Both the coordinator and every worker print a live, human-readable account of
their network activity, one line per event, for an examiner watching the
consoles. Example::

    2026-12-19 14:03:22.415  NET  coord         ↔  192.168.0.23:51544     ACCEPT        conns=2/64

Fields, left to right:

* local wall-clock time with milliseconds (always present),
* the fixed tag ``NET`` (so these lines are easy to grep),
* the role: ``coord`` or ``worker:<name>``,
* an arrow: ``→`` sent, ``←`` received, ``↔`` connection-level, ``·`` local
  (ASCII ``->``, ``<-``, ``<>``, ``..`` when the console cannot print them),
* the peer (``name@ip:port`` once known, else ``ip:port``),
* an upper-case EVENT from the catalogue in Section 6.5,
* optional free text and compact ``key=value`` fields.

This is deliberately separate from Python's general logging output (``--log-level``)
and from ``events.jsonl`` (machine-readable). It has its own verbosity
(``--net-log quiet|normal|verbose``):

* ``quiet``   — only warnings and failures,
* ``normal``  — every connection, handshake step, task message, timeout,
  reconnect and heartbeat summary (the default),
* ``verbose`` — additionally every single frame (``PING``, ``PONG``, ``SEND``, ``RECV``).

Safety: every value passes through :mod:`mdc.common.redact` (join codes, PEM
keys and secret-named fields are masked) and :func:`sanitize_for_log`
(control characters stripped, length capped), so a peer cannot inject fake log
lines or terminal escapes, and payload bytes are never printed. Identical
warning lines from one peer are collapsed into a single
``(repeated N times in T s)`` summary line, so a flood cannot spam the console.

Implementation: lines are emitted through the dedicated logger ``mdc.net``
(``propagate = False``) with this instance's own handlers, so the general log
level and the network log level are independent, and the rotating log file
receives the same lines (without colour).
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TextIO

from mdc.common.logging_setup import PrivateRotatingFileHandler
from mdc.common.redact import MASK, is_secret_key, redact_text
from mdc.common.safe_names import sanitize_for_log

LEVELS = ("quiet", "normal", "verbose")
COLOR_MODES = ("auto", "always", "never")

# Severities. Each maps to the lowest console level that prints it and a colour.
VERBOSE = "verbose"  # every frame; printed only at --net-log verbose (dim)
INFO = "info"  # normal activity
DIM = "dim"  # normal activity that is mostly noise (heartbeat summaries)
OK = "ok"  # a success worth noticing (handshake done, result accepted)
WARN = "warn"  # something went wrong but the system copes (timeout, refuse)
FAIL = "fail"  # a failure (auth failed, pin mismatch, integrity error)
SEVERITIES = (VERBOSE, INFO, DIM, OK, WARN, FAIL)
_MIN_LEVEL = {VERBOSE: 2, INFO: 1, DIM: 1, OK: 1, WARN: 0, FAIL: 0}
_LEVEL_RANK = {"quiet": 0, "normal": 1, "verbose": 2}

# The event catalogue of spec Section 6.5. An event outside it is a programming
# error: the catalogue, docs/PROTOCOL.md and the code must stay in sync.
EVENTS = frozenset(
    {
        "LISTEN",
        "STOP",
        "LAN_IP",
        "BEACON",
        "CONNECT",
        "TLS",
        "PIN_FAIL",
        "ACCEPT",
        "REFUSE",
        "HELLO",
        "WELCOME",
        "REJECT",
        "AUTH_FAIL",
        "PROBE",
        "PROBE_ACK",
        "TASK_ASSIGN",
        "TASK_RESULT",
        "TASK_CANCEL",
        "PING",
        "PONG",
        "HEARTBEAT",
        "STATE",
        "TIMEOUT",
        "RETRY",
        "LATE",
        "FALLBACK",
        "REPUTATION",
        "ENERGY",
        "REPLICA",
        "VERIFY",
        "STRIKE",
        "REPAIR",
        "INTEGRITY_FAIL",
        "INVALID",
        "CONTROL",
        "BYE",
        "DISCONNECT",
        "RECONNECT",
        "HTTP",
        "WS_OPEN",
        "WS_CLOSE",
        "SEND",
        "RECV",
    }
)

# Default severity of each event (spec 6.5 "Level" column). Callers override it
# where the catalogue says so, e.g. STATE ->SUSPECT/DEAD is a warning, HTTP 4xx
# is printed at normal level, the first BEACON is normal and later ones verbose.
_EVENT_DEFAULT_SEV = {
    "PING": VERBOSE,
    "PONG": VERBOSE,
    "SEND": VERBOSE,
    "RECV": VERBOSE,
    "HTTP": VERBOSE,
    "HEARTBEAT": DIM,
    "LISTEN": OK,
    "WELCOME": OK,
    "REFUSE": WARN,
    "REJECT": WARN,
    "TIMEOUT": WARN,
    "CONTROL": WARN,
    "INVALID": WARN,
    "REPUTATION": WARN,
    "ENERGY": WARN,
    "STRIKE": WARN,
    "PIN_FAIL": FAIL,
    "AUTH_FAIL": FAIL,
    "INTEGRITY_FAIL": FAIL,
}


def default_severity(event: str) -> str:
    """The catalogue severity of ``event`` (``info`` unless listed above)."""
    return _EVENT_DEFAULT_SEV.get(event, INFO)


ARROWS_UNICODE = {"sent": "→", "received": "←", "conn": "↔", "local": "·"}
ARROWS_ASCII = {"sent": "->", "received": "<-", "conn": "<>", "local": ".."}

TIMES = "\u00d7"  # the multiplication sign in "(repeated 37x in 10 s)"
KIB = 1024
MAX_LINE = 160
MAX_VALUE = 64
THROTTLE_WINDOW_S = 10.0
MAX_THROTTLE_KEYS = 256
_ROLE_RE = re.compile(r"^(coord|worker:[A-Za-z0-9_.-]{1,32})$")
_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_WHITESPACE_RE = re.compile(r"\s+")

_ANSI = {
    VERBOSE: "\033[2m",
    DIM: "\033[2m",
    OK: "\033[32m",
    WARN: "\033[33m",
    FAIL: "\033[31m",
}
_ANSI_RESET = "\033[0m"

NET_LOGGER_NAME = "mdc.net"
_SEV_ATTR = "netlog_sev"
_ID_ATTR = "netlog_id"


# ------------------------------------------------------------------ formatting


def format_timestamp(moment: datetime) -> str:
    """``2026-12-19 14:03:22.481`` (local time, millisecond precision)."""
    return f"{moment:%Y-%m-%d %H:%M:%S}.{moment.microsecond // 1000:03d}"


def format_peer(host: str | None, port: int | None = None, name: str | None = None) -> str:
    """``phone-a@192.168.0.23:51544``, ``192.168.0.23:51544`` or ``-``.

    IPv6 addresses are bracketed (``[::1]:50010``) so the port stays readable.
    """
    if not host:
        return "-"
    shown = f"[{host}]" if ":" in host and not host.startswith("[") else host
    address = f"{shown}:{port}" if port is not None else shown
    if name:
        return f"{sanitize_for_log(name, 32)}@{address}"
    return address


def format_bytes(n: float) -> str:
    """Human units for sizes: ``512B``, ``88.0KB``, ``3.2MB``, ``1.1GB``."""
    value = float(n)
    for unit in ("B", "KB", "MB"):
        if abs(value) < KIB:
            return f"{int(value)}B" if unit == "B" else f"{value:.1f}{unit}"
        value /= KIB
    return f"{value:.1f}GB"


def format_ms(seconds: float) -> str:
    """Durations in milliseconds: ``0.0123`` -> ``12ms``."""
    return f"{seconds * 1000:.0f}ms"


def _format_value(value: object) -> str:
    """Render one field value compactly and safely (no spaces, no secrets)."""
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        text = f"{value:.4g}"
    elif isinstance(value, (list, tuple, set, frozenset)):
        text = ",".join(_format_value(v) for v in value)
    else:
        text = str(value)
    text = sanitize_for_log(redact_text(text), MAX_VALUE)
    # Values never contain whitespace, so "key=value" tokens stay parseable.
    return _WHITESPACE_RE.sub("_", text) or "''"


def format_fields(fields: dict[str, object]) -> str:
    """``{"a": 1, "secret": "x"}`` -> ``a=1 secret=***`` (insertion order kept)."""
    parts = []
    for key, value in fields.items():
        if not _KEY_RE.fullmatch(key):
            raise ValueError(f"invalid NetLog field name {key!r}")
        shown = MASK if is_secret_key(key) and value is not None else _format_value(value)
        parts.append(f"{key}={shown}")
    return " ".join(parts)


def stream_supports_unicode(stream: TextIO) -> bool:
    """True if the stream's encoding can print the arrow characters."""
    encoding = getattr(stream, "encoding", None)
    if not encoding:
        return True  # an in-memory text stream (io.StringIO) holds any character
    try:
        "".join(ARROWS_UNICODE.values()).encode(encoding)
        TIMES.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return False
    return True


def color_enabled(mode: str, stream: TextIO) -> bool:
    """Decide whether to colour output (spec 6.5).

    ``always`` -> yes; ``never`` -> no; ``auto`` -> only when the stream is a
    terminal and the ``NO_COLOR`` environment variable is not set (the common
    ``NO_COLOR`` convention; no third-party colour library).
    """
    if mode not in COLOR_MODES:
        raise ValueError(f"color must be one of {COLOR_MODES}, got {mode!r}")
    if mode == "always":
        return True
    if mode == "never":
        return False
    if "NO_COLOR" in os.environ:
        return False
    isatty = getattr(stream, "isatty", None)
    return bool(isatty and isatty())


class _ColorFormatter(logging.Formatter):
    """Wraps the already-built line in an ANSI colour chosen by severity."""

    def format(self, record: logging.LogRecord) -> str:
        line = record.getMessage()
        code = _ANSI.get(getattr(record, _SEV_ATTR, INFO))
        return f"{code}{line}{_ANSI_RESET}" if code else line


class _PlainFormatter(logging.Formatter):
    """Write the finished line only: a NET line already carries its own timestamp."""

    def format(self, record: logging.LogRecord) -> str:
        return record.getMessage()


class _OwnRecords(logging.Filter):
    """Pass only the records emitted by one NetLog instance.

    Several NetLog instances can live in one process (tests run a coordinator
    and an in-process worker side by side); all share the ``mdc.net`` logger,
    so each instance's handlers must ignore the others' lines.
    """

    def __init__(self, owner_id: int) -> None:
        super().__init__()
        self.owner_id = owner_id

    def filter(self, record: logging.LogRecord) -> bool:
        return getattr(record, _ID_ATTR, None) == self.owner_id


@dataclass
class _Burst:
    """State of one collapsed run of identical warning lines."""

    prefix: str  # the line without timestamp, used to print the summary
    sev: str
    first_t: float
    last_t: float
    suppressed: int = 0


# ------------------------------------------------------------------ the logger


class NetLog:
    """Prints timestamped network-activity lines for one role.

    Args:
        role: ``"coord"`` or ``"worker:<name>"``.
        level: ``quiet`` | ``normal`` | ``verbose``.
        color: ``auto`` | ``always`` | ``never``.
        stream: where console lines go (default ``sys.stderr``).
        clock: returns the current local time (injectable for tests).
        mono: monotonic clock used for throttling (injectable for tests).
        throttle_window_s: identical warnings within this window are collapsed.
    """

    def __init__(
        self,
        role: str,
        level: str = "normal",
        color: str = "auto",
        stream: TextIO | None = None,
        clock: Callable[[], datetime] = datetime.now,
        mono: Callable[[], float] = time.monotonic,
        throttle_window_s: float = THROTTLE_WINDOW_S,
    ) -> None:
        if not isinstance(role, str) or not _ROLE_RE.fullmatch(role):
            raise ValueError(f"role must be 'coord' or 'worker:<name>', got {role!r}")
        if level not in LEVELS:
            raise ValueError(f"level must be one of {LEVELS}, got {level!r}")
        self.role = role
        self.level = level
        self._stream = stream if stream is not None else sys.stderr
        self._clock = clock
        self._mono = mono
        self._window = throttle_window_s
        self._unicode = stream_supports_unicode(self._stream)
        self._arrows = ARROWS_UNICODE if self._unicode else ARROWS_ASCII
        self._lock = threading.Lock()
        self._bursts: dict[tuple[str, str, str], _Burst] = {}
        self._id = id(self)
        self._logger = logging.getLogger(NET_LOGGER_NAME)
        self._logger.setLevel(logging.DEBUG)
        # Network lines never reach the root logger: their verbosity is
        # controlled by --net-log only, independently of --log-level.
        self._logger.propagate = False
        self._handlers: list[logging.Handler] = []
        console = logging.StreamHandler(self._stream)
        console.setFormatter(
            _ColorFormatter() if color_enabled(color, self._stream) else _PlainFormatter()
        )
        self._add_handler(console)

    # -- handlers -----------------------------------------------------------

    def _add_handler(self, handler: logging.Handler) -> None:
        handler.addFilter(_OwnRecords(self._id))
        self._logger.addHandler(handler)
        self._handlers.append(handler)

    def add_file(
        self, path: str | Path, max_bytes: int = 5 * 1024 * 1024, backups: int = 3
    ) -> None:
        """Also write every printed line (uncoloured) to a rotating 0600 file."""
        file_path = Path(path)
        file_path.parent.mkdir(parents=True, exist_ok=True)
        handler = PrivateRotatingFileHandler(
            file_path, maxBytes=max_bytes, backupCount=backups, encoding="utf-8"
        )
        handler.setFormatter(_PlainFormatter())
        self._add_handler(handler)

    def close(self) -> None:
        """Print pending repeat summaries and detach this instance's handlers."""
        self.flush()
        for handler in self._handlers:
            self._logger.removeHandler(handler)
            handler.close()
        self._handlers.clear()

    def __enter__(self) -> NetLog:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- public API: one method per arrow kind --------------------------------

    def sent(
        self, peer: str, event: str, text: str = "", *, sev: str | None = None, **fields: object
    ) -> str | None:
        """A message this side sent to ``peer`` (arrow ``→``)."""
        return self._log("sent", peer, event, text, sev, fields)

    def received(
        self, peer: str, event: str, text: str = "", *, sev: str | None = None, **fields: object
    ) -> str | None:
        """A message this side received from ``peer`` (arrow ``←``)."""
        return self._log("received", peer, event, text, sev, fields)

    def conn(
        self, peer: str, event: str, text: str = "", *, sev: str | None = None, **fields: object
    ) -> str | None:
        """A connection-level event: accept, TLS, state change, close (``↔``)."""
        return self._log("conn", peer, event, text, sev, fields)

    def local(
        self, peer: str, event: str, text: str = "", *, sev: str | None = None, **fields: object
    ) -> str | None:
        """A local event about ``peer`` (listen, timeout, retry, summary) (``·``)."""
        return self._log("local", peer, event, text, sev, fields)

    def enabled(self, sev: str) -> bool:
        """Would a line of severity ``sev`` be printed at the current level?"""
        return _MIN_LEVEL[sev] <= _LEVEL_RANK[self.level]

    def flush(self) -> None:
        """Print the summary of every collapsed burst that is still open."""
        with self._lock:
            pending = list(self._bursts.values())
            self._bursts.clear()
        for burst in pending:
            self._emit_summary(burst)

    # -- internals ------------------------------------------------------------

    def _log(
        self,
        kind: str,
        peer: str,
        event: str,
        text: str,
        sev: str | None,
        fields: dict[str, object],
    ) -> str | None:
        if event not in EVENTS:
            raise ValueError(f"unknown NetLog event {event!r} (see spec Section 6.5)")
        if sev is None:
            sev = default_severity(event)
        if sev not in SEVERITIES:
            raise ValueError(f"unknown severity {sev!r}")
        self._close_finished_bursts()
        if not self.enabled(sev):
            return None
        prefix = self._prefix(kind, peer, event)
        body = " ".join(
            part
            for part in (
                _WHITESPACE_RE.sub(" ", sanitize_for_log(redact_text(text), MAX_LINE)).strip(),
                format_fields(fields),
            )
            if part
        )
        if sev in (WARN, FAIL) and self._suppress(prefix, body, sev):
            return None
        return self._write(f"{prefix}{body}", sev)

    def _prefix(self, kind: str, peer: str, event: str) -> str:
        shown_peer = sanitize_for_log(redact_text(peer), 48).replace(" ", "_") or "-"
        return f"NET  {self.role:<12}  {self._arrows[kind]:<2} {shown_peer:<21}  {event:<13} "

    def _write(self, line_without_time: str, sev: str) -> str:
        line = f"{format_timestamp(self._clock())}  {line_without_time}".rstrip()
        if not self._unicode:  # REPUTATION lines carry "λ=" (spec 6.5)
            line = line.replace("λ", "lambda")
        if len(line) > MAX_LINE:
            line = line[: MAX_LINE - 3] + "..."
        self._logger.info(line, extra={_SEV_ATTR: sev, _ID_ATTR: self._id})
        return line

    def _suppress(self, prefix: str, body: str, sev: str) -> bool:
        """True if this warning repeats one printed less than a window ago."""
        key = (prefix, body, sev)
        now = self._mono()
        with self._lock:
            burst = self._bursts.get(key)
            if burst is not None and now - burst.last_t <= self._window:
                burst.suppressed += 1
                burst.last_t = now
                return True
            if len(self._bursts) >= MAX_THROTTLE_KEYS:
                oldest = min(self._bursts, key=lambda k: self._bursts[k].last_t)
                evicted = self._bursts.pop(oldest)
            else:
                evicted = None
            self._bursts[key] = _Burst(prefix + body, sev, now, now)
        if evicted is not None:
            self._emit_summary(evicted)
        return False

    def _close_finished_bursts(self) -> None:
        """Print summaries for bursts whose last repeat is older than the window."""
        now = self._mono()
        with self._lock:
            done = [k for k, b in self._bursts.items() if now - b.last_t > self._window]
            finished = [self._bursts.pop(k) for k in done]
        for burst in finished:
            self._emit_summary(burst)

    def _emit_summary(self, burst: _Burst) -> None:
        if burst.suppressed == 0:
            return
        times = TIMES if self._unicode else "x"
        span = burst.last_t - burst.first_t
        self._write(
            f"{burst.prefix} (repeated {burst.suppressed}{times} in {span:.0f} s)", burst.sev
        )


# ------------------------------------------------------------------ CLI helpers


def add_netlog_args(parser: argparse.ArgumentParser) -> None:
    """Add ``--net-log quiet|normal|verbose`` and ``--no-color`` to a CLI."""
    group = parser.add_argument_group("console network log (lab requirement R6)")
    group.add_argument(
        "--net-log",
        choices=LEVELS,
        default=None,
        help="network log verbosity (default: logging.console_net, normally 'normal')",
    )
    group.add_argument("--no-color", action="store_true", help="never colour the network log lines")


def netlog_from_args(
    args: argparse.Namespace,
    role: str,
    default_level: str = "normal",
    default_color: str = "auto",
    stream: TextIO | None = None,
) -> NetLog:
    """Build a :class:`NetLog` from parsed CLI arguments (CLI flags win over config)."""
    level = getattr(args, "net_log", None) or default_level
    color = "never" if getattr(args, "no_color", False) else default_color
    return NetLog(role, level=level, color=color, stream=stream)
