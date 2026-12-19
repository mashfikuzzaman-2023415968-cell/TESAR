"""Parse captured console output into NET lines and assert on them (spec 6.5, R6).

A NET line looks like::

    2026-12-19 14:03:22.415  NET  coord         ↔  192.168.0.23:51544     ACCEPT        conns=2/64

:func:`parse_output` turns captured stdout/stderr (possibly coloured, possibly
mixed with ordinary log lines) into :class:`NetLine` records; the ``require_*``
helpers give readable failures listing what the console actually showed.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from itertools import pairwise

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
LINE_RE = re.compile(
    r"^(?P<ts>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3})  NET  "
    r"(?P<role>\S+)\s+(?P<arrow>→|←|↔|·|->|<-|<>|\.\.)\s+(?P<peer>\S+)\s+"
    r"(?P<event>[A-Z][A-Z0-9_]*)(?:\s+(?P<rest>.*))?$"
)
TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S.%f"


@dataclass
class NetLine:
    """One parsed console network-log line."""

    timestamp: datetime
    role: str
    arrow: str
    peer: str
    event: str
    fields: dict[str, str] = field(default_factory=dict)
    text: str = ""  # tokens that are not key=value (e.g. "ACTIVE→SUSPECT")
    raw: str = ""


def parse_line(line: str) -> NetLine | None:
    """Parse one line; ``None`` if it is not a NET line."""
    clean = ANSI_RE.sub("", line.rstrip("\r\n"))
    match = LINE_RE.match(clean)
    if match is None:
        return None
    fields: dict[str, str] = {}
    words: list[str] = []
    for token in (match.group("rest") or "").split():
        key, sep, value = token.partition("=")
        if sep and key.isidentifier():
            fields[key] = value
        else:
            words.append(token)
    return NetLine(
        timestamp=datetime.strptime(match.group("ts"), TIMESTAMP_FORMAT),
        role=match.group("role"),
        arrow=match.group("arrow"),
        peer=match.group("peer"),
        event=match.group("event"),
        fields=fields,
        text=" ".join(words),
        raw=clean,
    )


def parse_output(text: str) -> list[NetLine]:
    """All NET lines in captured output, in order (other lines are ignored)."""
    lines = (parse_line(line) for line in text.splitlines())
    return [line for line in lines if line is not None]


def events(lines: Iterable[NetLine]) -> list[str]:
    """The EVENT column of each line."""
    return [line.event for line in lines]


def find(lines: Iterable[NetLine], event: str, **fields: str) -> list[NetLine]:
    """Lines with ``event`` whose fields contain all of ``fields``."""
    return [
        line
        for line in lines
        if line.event == event and all(line.fields.get(k) == v for k, v in fields.items())
    ]


def require_events(text: str, required: Iterable[str]) -> list[NetLine]:
    """Assert that every event in ``required`` appears at least once.

    Returns the parsed lines. The assertion message shows the events that were
    seen, which makes a failing e2e test easy to diagnose.
    """
    lines = parse_output(text)
    seen = set(events(lines))
    missing = [e for e in required if e not in seen]
    if missing:
        raise AssertionError(f"missing NET events {missing}; console showed {sorted(seen)}")
    return lines


def require_non_decreasing(lines: list[NetLine]) -> None:
    """Assert that timestamps never go backwards within one console."""
    for previous, current in pairwise(lines):
        if current.timestamp < previous.timestamp:
            raise AssertionError(f"timestamp went backwards: {previous.raw!r} -> {current.raw!r}")
