"""Tests for mdc.common.netlog, the console network logger (spec 6.5, R6)."""

from __future__ import annotations

import argparse
import io
import logging
import re
import stat
import threading
from datetime import datetime
from pathlib import Path

import pytest

from mdc.common import netlog as nl
from mdc.common.logging_setup import setup_logging, teardown_logging
from mdc.common.netlog import (
    DIM,
    EVENTS,
    FAIL,
    INFO,
    OK,
    VERBOSE,
    WARN,
    NetLog,
    add_netlog_args,
    color_enabled,
    format_bytes,
    format_fields,
    format_ms,
    format_peer,
    format_timestamp,
    netlog_from_args,
)
from tests.helpers.netlog_capture import (
    find,
    parse_line,
    parse_output,
    require_events,
    require_non_decreasing,
)

SPEC_TS_RE = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3}  NET  ")
FIXED = datetime(2026, 12, 19, 14, 3, 22, 481_999)
PEER = "phone-a@192.168.0.23:51544"


class FakeTTY(io.StringIO):
    """A StringIO that claims to be a terminal."""

    def isatty(self) -> bool:
        return True


class AsciiStream(io.StringIO):
    """A console whose encoding cannot print the arrow characters."""

    @property
    def encoding(self) -> str:  # type: ignore[override]
        return "ascii"


class Clock:
    """Controllable monotonic clock for throttling tests."""

    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def make(
    level: str = "normal",
    color: str = "never",
    stream: io.StringIO | None = None,
    mono: Clock | None = None,
    role: str = "coord",
) -> tuple[NetLog, io.StringIO]:
    out = stream if stream is not None else io.StringIO()
    log = NetLog(role, level, color, stream=out, clock=lambda: FIXED, mono=mono or Clock())
    return log, out


def lines_of(out: io.StringIO) -> list[str]:
    return [line for line in out.getvalue().splitlines() if line]


# ------------------------------------------------------------------ format


def test_line_format_matches_spec() -> None:
    log, out = make()
    log.local("0.0.0.0:50010", "LISTEN", tls="on", advertise="192.168.0.10:50010")
    (line,) = lines_of(out)
    assert SPEC_TS_RE.match(line)
    assert line.startswith("2026-12-19 14:03:22.481  NET  coord")
    assert "·  0.0.0.0:50010" in line
    assert "LISTEN" in line
    assert line.endswith("tls=on advertise=192.168.0.10:50010")
    log.close()


def test_timestamp_has_milliseconds_and_is_truncated_not_rounded() -> None:
    assert format_timestamp(FIXED) == "2026-12-19 14:03:22.481"
    assert format_timestamp(datetime(2026, 1, 2, 3, 4, 5, 0)) == "2026-01-02 03:04:05.000"


def test_default_clock_is_local_wall_time() -> None:
    out = io.StringIO()
    with NetLog("coord", stream=out, color="never") as log:
        before = datetime.now().replace(microsecond=0)
        log.local("-", "LISTEN")
    parsed = parse_line(out.getvalue())
    assert parsed is not None
    assert abs((parsed.timestamp - before).total_seconds()) < 5


@pytest.mark.parametrize(
    ("method", "arrow"), [("sent", "→"), ("received", "←"), ("conn", "↔"), ("local", "·")]
)
def test_arrows_unicode(method: str, arrow: str) -> None:
    log, out = make()
    getattr(log, method)(PEER, "HELLO")
    assert f"  {arrow}  {PEER}" in out.getvalue() or f" {arrow}  {PEER}" in out.getvalue()
    assert parse_output(out.getvalue())[0].arrow == arrow
    log.close()


@pytest.mark.parametrize(
    ("method", "arrow"), [("sent", "->"), ("received", "<-"), ("conn", "<>"), ("local", "..")]
)
def test_arrows_ascii_fallback(method: str, arrow: str) -> None:
    log, out = make(stream=AsciiStream())
    getattr(log, method)(PEER, "HELLO")
    text = out.getvalue()
    assert text.isascii()
    assert parse_output(text)[0].arrow == arrow
    log.close()


def test_role_for_worker() -> None:
    log, out = make(role="worker:phone-a")
    log.received("192.168.0.10:50010", "BEACON", coord="lab-laptop", fp="ok")
    parsed = parse_output(out.getvalue())[0]
    assert parsed.role == "worker:phone-a"
    assert parsed.fields == {"coord": "lab-laptop", "fp": "ok"}
    log.close()


def test_free_text_comes_before_fields() -> None:
    log, out = make()
    log.conn(PEER, "STATE", "ACTIVE→SUSPECT", no_pong="3.0s", sev=WARN)
    parsed = parse_output(out.getvalue())[0]
    assert parsed.text == "ACTIVE→SUSPECT"
    assert parsed.fields == {"no_pong": "3.0s"}
    log.close()


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        (None, "-"),
        (True, "true"),
        (False, "false"),
        (3, "3"),
        (0.123456789, "0.1235"),
        (["broadcast", "multicast"], "broadcast,multicast"),
        ("two words", "two_words"),
        ("", "''"),
    ],
)
def test_field_value_formatting(value: object, shown: str) -> None:
    assert format_fields({"k": value}) == f"k={shown}"


def test_fields_keep_insertion_order() -> None:
    assert format_fields({"b": 1, "a": 2, "c": 3}) == "b=1 a=2 c=3"


@pytest.mark.parametrize(
    ("host", "port", "name", "expected"),
    [
        ("192.168.0.23", 51544, "phone-a", "phone-a@192.168.0.23:51544"),
        ("192.168.0.23", 51544, None, "192.168.0.23:51544"),
        ("192.168.0.23", None, None, "192.168.0.23"),
        ("::1", 50010, None, "[::1]:50010"),
        ("fe80::1", 1, "w", "w@[fe80::1]:1"),
        (None, None, None, "-"),
        ("", 5, "x", "-"),
    ],
)
def test_format_peer(host: str | None, port: int | None, name: str | None, expected: str) -> None:
    assert format_peer(host, port, name) == expected


def test_format_peer_sanitizes_names() -> None:
    assert format_peer("10.0.0.1", 1, "bad\nname") == "badname@10.0.0.1:1"


@pytest.mark.parametrize(
    ("n", "expected"),
    [
        (0, "0B"),
        (512, "512B"),
        (1023, "1023B"),
        (1024, "1.0KB"),
        (90112, "88.0KB"),
        (3 * 1024 * 1024, "3.0MB"),
        (5 * 1024**3, "5.0GB"),
    ],
)
def test_format_bytes(n: int, expected: str) -> None:
    assert format_bytes(n) == expected


def test_format_ms() -> None:
    assert format_ms(1.21) == "1210ms"
    assert format_ms(0.0004) == "0ms"


def test_line_never_exceeds_160_characters() -> None:
    log, out = make()
    log.sent(PEER, "TASK_ASSIGN", **{f"k{i}": "v" * 60 for i in range(10)})
    (line,) = lines_of(out)
    assert len(line) <= 160
    assert line.endswith("...")
    log.close()


def test_long_values_are_truncated() -> None:
    text = format_fields({"reason": "x" * 500})
    assert len(text) < 120
    assert "[truncated]" in text


# ------------------------------------------------------------------ levels


@pytest.mark.parametrize(
    ("level", "printed"),
    [
        ("quiet", {WARN, FAIL}),
        ("normal", {INFO, DIM, OK, WARN, FAIL}),
        ("verbose", {VERBOSE, INFO, DIM, OK, WARN, FAIL}),
    ],
)
def test_levels_filter_by_severity(level: str, printed: set[str]) -> None:
    log, out = make(level=level)
    for i, sev in enumerate((VERBOSE, INFO, DIM, OK, WARN, FAIL)):
        log.local(f"10.0.0.{i}:1", "RECV", sev=sev, sev_name=sev)
    shown = {line.fields["sev_name"] for line in parse_output(out.getvalue())}
    assert shown == printed
    assert {s for s in (VERBOSE, INFO, DIM, OK, WARN, FAIL) if log.enabled(s)} == printed
    log.close()


def test_suppressed_by_level_returns_none_printed_returns_line() -> None:
    log, out = make(level="quiet")
    assert log.local(PEER, "HEARTBEAT") is None
    line = log.local(PEER, "TIMEOUT", sev=WARN, waited="6.2s")
    assert line is not None and line in out.getvalue()
    log.close()


# ------------------------------------------------------------------ colour


@pytest.mark.parametrize(
    ("sev", "code"),
    [(OK, "\033[32m"), (WARN, "\033[33m"), (FAIL, "\033[31m"), (DIM, "\033[2m")],
)
def test_colour_always_uses_severity_colours(sev: str, code: str) -> None:
    log, out = make(color="always")
    log.local(PEER, "HELLO", sev=sev)
    text = out.getvalue()
    assert text.startswith(code)
    assert text.rstrip("\n").endswith("\033[0m")
    log.close()


def test_colour_info_lines_are_plain_even_when_colour_is_on() -> None:
    log, out = make(color="always")
    log.local(PEER, "HELLO")
    assert "\033[" not in out.getvalue()
    log.close()


def test_colour_never_prints_no_escape_codes() -> None:
    log, out = make(color="never", stream=FakeTTY())
    log.local(PEER, "AUTH_FAIL", sev=FAIL)
    assert "\033[" not in out.getvalue()
    log.close()


def test_colour_auto_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    assert color_enabled("auto", FakeTTY()) is True
    assert color_enabled("auto", io.StringIO()) is False  # not a terminal
    monkeypatch.setenv("NO_COLOR", "1")
    assert color_enabled("auto", FakeTTY()) is False  # NO_COLOR convention
    assert color_enabled("always", io.StringIO()) is True
    assert color_enabled("never", FakeTTY()) is False


def test_colour_auto_with_no_color_set_prints_plain(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NO_COLOR", "")
    log, out = make(color="auto", stream=FakeTTY())
    log.local(PEER, "AUTH_FAIL", sev=FAIL)
    assert "\033[" not in out.getvalue()
    log.close()


def test_invalid_colour_mode_rejected() -> None:
    with pytest.raises(ValueError, match="color"):
        color_enabled("rainbow", io.StringIO())


# ------------------------------------------------------------------ validation


@pytest.mark.parametrize("role", ["", "coordinator", "worker:", "worker:bad name", "worker:a\n"])
def test_invalid_role_rejected(role: str) -> None:
    with pytest.raises(ValueError, match="role"):
        NetLog(role, stream=io.StringIO())


def test_invalid_level_rejected() -> None:
    with pytest.raises(ValueError, match="level"):
        NetLog("coord", "loud", stream=io.StringIO())


def test_unknown_event_rejected() -> None:
    log, _ = make()
    with pytest.raises(ValueError, match="unknown NetLog event"):
        log.local(PEER, "HACKED")
    log.close()


def test_unknown_severity_rejected() -> None:
    log, _ = make()
    with pytest.raises(ValueError, match="severity"):
        log.local(PEER, "HELLO", sev="loud")
    log.close()


@pytest.mark.parametrize("key", ["Bad", "with space", "a" * 40, "1x"])
def test_invalid_field_names_rejected(key: str) -> None:
    with pytest.raises(ValueError, match="field name"):
        format_fields({key: 1})


def test_event_catalogue_matches_spec_section_6_5() -> None:
    required = {
        "LISTEN", "STOP", "LAN_IP", "BEACON", "CONNECT", "TLS", "PIN_FAIL", "ACCEPT",
        "REFUSE", "HELLO", "WELCOME", "REJECT", "AUTH_FAIL", "PROBE", "PROBE_ACK",
        "TASK_ASSIGN", "TASK_RESULT", "TASK_CANCEL", "PING", "PONG", "HEARTBEAT", "STATE",
        "TIMEOUT", "RETRY", "LATE", "FALLBACK", "REPUTATION", "ENERGY", "REPLICA", "VERIFY",
        "STRIKE", "REPAIR", "INTEGRITY_FAIL", "INVALID", "CONTROL", "BYE", "DISCONNECT",
        "RECONNECT", "HTTP", "WS_OPEN", "WS_CLOSE", "SEND", "RECV",
    }  # fmt: skip
    assert required == EVENTS


# ------------------------------------------------------------------ safety


@pytest.mark.parametrize(
    "key", ["secret", "device_secret", "token", "admin_token", "auth", "proof", "private_key"]
)
def test_secret_named_fields_are_masked(key: str) -> None:
    text = format_fields({key: "hunter2"})
    assert "hunter2" not in text
    assert text == f"{key}=***"


@pytest.mark.parametrize("key", ["auth_fail_limit", "key_path", "tokens_used_count_x"])
def test_component_matching_keeps_harmless_names_readable(key: str) -> None:
    # "tokens" is not the component "token"; "key_path" does not end in "key".
    assert format_fields({key: 5}) == f"{key}=5"


def test_join_codes_and_private_keys_are_redacted_everywhere() -> None:
    code = "MDC1" + ".eyJ2IjoxLCJzZWNyZXQiOiJ4In0abcdefghijkl"
    pem = "-----BEGIN " + "EC PRIVATE KEY-----MHcCAQEE"
    log, out = make()
    log.local(f"{code}@10.0.0.1:1", "HELLO", f"text {code}", note=code, blob=pem)
    text = out.getvalue()
    assert "eyJ2" not in text
    assert "MHcCAQEE" not in text
    assert "MDC1.<redacted>" in text
    log.close()


def test_control_characters_cannot_forge_lines_or_escape_terminal() -> None:
    log, out = make()
    log.received(
        "10.0.0.1:1\n2026-01-01 00:00:00.000  NET  coord  ·  x  LISTEN",
        "HELLO",
        "evil\r\nNET fake",
        name="phone\x1b[31mred\x07",
    )
    text = out.getvalue()
    assert text.count("\n") == 1
    assert "\x1b" not in text and "\x07" not in text and "\r" not in text
    log.close()


def test_payload_bytes_are_never_printed() -> None:
    text = format_fields({"data": b"\x00secret-bytes"})
    assert "secret-bytes" not in text or "\\x00" in text  # repr at most, never raw bytes
    assert "\x00" not in text


# ------------------------------------------------------------------ throttling


def test_identical_warnings_are_collapsed_and_summarised() -> None:
    clock = Clock()
    log, out = make(mono=clock)
    for _ in range(38):
        log.conn("10.0.0.9:4000", "REFUSE", reason="ban")
        clock.t += 0.2
    assert len(lines_of(out)) == 1  # only the first line so far
    clock.t += 11  # burst over
    log.local(PEER, "HEARTBEAT")  # any later call prints the summary first
    lines = lines_of(out)
    assert any("(repeated 37\u00d7 in 7 s)" in line for line in lines)
    assert lines[-1].endswith("HEARTBEAT")
    log.close()


def test_flush_prints_pending_summary_and_close_flushes() -> None:
    log, out = make()
    for _ in range(5):
        log.conn("10.0.0.9:4000", "REFUSE", reason="ban")
    log.close()
    assert "(repeated 4\u00d7 in 0 s)" in out.getvalue()


def test_single_warning_has_no_summary() -> None:
    log, out = make()
    log.conn("10.0.0.9:4000", "REFUSE", reason="ban")
    log.close()
    assert "repeated" not in out.getvalue()


def test_different_peers_or_fields_are_not_collapsed() -> None:
    log, out = make()
    log.conn("10.0.0.1:1", "REFUSE", reason="ban")
    log.conn("10.0.0.2:1", "REFUSE", reason="ban")
    log.conn("10.0.0.1:1", "REFUSE", reason="limit")
    assert len(lines_of(out)) == 3
    log.close()


def test_info_lines_are_never_collapsed() -> None:
    log, out = make()
    for _ in range(5):
        log.sent(PEER, "TASK_ASSIGN", attempt="a_1")
    assert len(lines_of(out)) == 5
    log.close()


def test_a_new_burst_after_the_window_prints_again() -> None:
    clock = Clock()
    log, out = make(mono=clock)
    log.conn("10.0.0.9:4000", "REFUSE", reason="ban")
    clock.t += 30
    log.conn("10.0.0.9:4000", "REFUSE", reason="ban")
    assert len(lines_of(out)) == 2
    log.close()


def test_ascii_console_uses_x_in_summary() -> None:
    log, out = make(stream=AsciiStream())
    log.conn("10.0.0.9:4000", "REFUSE")
    log.conn("10.0.0.9:4000", "REFUSE")
    log.close()
    assert "(repeated 1x in 0 s)" in out.getvalue()


def test_throttle_memory_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nl, "MAX_THROTTLE_KEYS", 3)
    clock = Clock()
    log, out = make(mono=clock)
    log.conn("10.0.0.1:1", "REFUSE")
    log.conn("10.0.0.1:1", "REFUSE")  # suppressed: burst with 1 repeat
    for i in range(2, 6):
        clock.t += 0.01
        log.conn(f"10.0.0.{i}:1", "REFUSE")
    assert len(log._bursts) <= 3
    assert "(repeated 1\u00d7 in 0 s)" in out.getvalue()  # evicted burst was summarised
    log.close()


# ------------------------------------------------------------------ outputs


def test_add_file_writes_plain_lines_with_private_permissions(tmp_path: Path) -> None:
    log, out = make(color="always")
    target = tmp_path / "logs" / "coordinator.log"
    log.add_file(target)
    log.local(PEER, "AUTH_FAIL", sev=FAIL, reason="auth")
    log.close()
    file_text = target.read_text()
    assert "\033[" not in file_text
    assert SPEC_TS_RE.match(file_text)
    assert "\033[31m" in out.getvalue()
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_two_instances_do_not_cross_print() -> None:
    a, out_a = make(role="coord")
    b, out_b = make(role="worker:w1")
    a.local(PEER, "LISTEN")
    b.sent("10.0.0.1:50010", "HELLO")
    assert "worker:w1" not in out_a.getvalue()
    assert "coord" not in out_b.getvalue()
    a.close()
    b.close()


def test_closed_instance_prints_nothing() -> None:
    log, out = make()
    log.close()
    log.local(PEER, "LISTEN")
    assert out.getvalue() == ""


def test_net_lines_do_not_reach_root_handlers() -> None:
    """--log-level and --net-log are independent: NET lines never reach the
    handlers of the general log (installed on the root logger)."""

    class Collector(logging.Handler):
        def __init__(self) -> None:
            super().__init__(logging.DEBUG)
            self.seen: list[str] = []

        def emit(self, record: logging.LogRecord) -> None:
            self.seen.append(record.getMessage())

    collector = Collector()
    root = logging.getLogger()
    old_level = root.level
    root.addHandler(collector)
    root.setLevel(logging.DEBUG)
    try:
        log, out = make()
        log.local(PEER, "LISTEN")
        log.close()
    finally:
        root.removeHandler(collector)
        root.setLevel(old_level)
    assert "LISTEN" in out.getvalue()
    assert not any("LISTEN" in m for m in collector.seen)


def test_works_with_redacting_record_factory_installed(tmp_path: Path) -> None:
    setup_logging("WARNING", tmp_path / "general.log")
    try:
        log, out = make()
        log.local(PEER, "LISTEN", tls="on")
        log.close()
        assert "tls=on" in out.getvalue()
    finally:
        teardown_logging()


def test_concurrent_threads_never_interleave_lines() -> None:
    log, out = make()

    def worker(n: int) -> None:
        for i in range(50):
            log.sent(f"10.0.0.{n}:1", "TASK_RESULT", attempt=f"a_{n}_{i}", status="ok")

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    log.close()
    lines = lines_of(out)
    assert len(lines) == 400
    assert all(SPEC_TS_RE.match(line) for line in lines)
    assert len(parse_output(out.getvalue())) == 400


# ------------------------------------------------------------------ CLI helpers


def _parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    add_netlog_args(parser)
    return parser.parse_args(argv)


def test_cli_defaults_come_from_config() -> None:
    args = _parse([])
    assert args.net_log is None and args.no_color is False
    log = netlog_from_args(args, "coord", default_level="verbose", stream=io.StringIO())
    assert log.level == "verbose"
    log.close()


def test_cli_flags_override_config() -> None:
    out = FakeTTY()
    log = netlog_from_args(
        _parse(["--net-log", "quiet", "--no-color"]), "coord", default_color="always", stream=out
    )
    assert log.level == "quiet"
    log.local(PEER, "AUTH_FAIL", sev=FAIL)
    assert "\033[" not in out.getvalue()
    log.close()


def test_cli_rejects_unknown_level() -> None:
    with pytest.raises(SystemExit):
        _parse(["--net-log", "loud"])


# ------------------------------------------------------------------ capture helper


def test_capture_helper_round_trip_and_ignores_other_lines() -> None:
    log, out = make(color="always")
    out.write("2026-12-19 14:00:00,000 INFO [mdc] an ordinary log line\n")
    log.conn("192.168.0.23:51544", "ACCEPT", conns="2/64", per_ip="1/8", sev=OK)
    log.received(PEER, "HELLO", slots=1)
    log.close()
    lines = require_events(out.getvalue(), ["ACCEPT", "HELLO"])
    assert [line.event for line in lines] == ["ACCEPT", "HELLO"]
    assert find(lines, "ACCEPT", conns="2/64")[0].peer == "192.168.0.23:51544"
    require_non_decreasing(lines)


def test_capture_helper_reports_missing_events() -> None:
    log, out = make()
    log.local(PEER, "LISTEN")
    log.close()
    with pytest.raises(AssertionError, match=r"missing NET events \['WELCOME'\]"):
        require_events(out.getvalue(), ["LISTEN", "WELCOME"])


def test_capture_helper_detects_time_going_backwards() -> None:
    text = (
        "2026-12-19 14:00:01.000  NET  coord  ·  - LISTEN\n"
        "2026-12-19 14:00:00.000  NET  coord  ·  - STOP\n"
    )
    with pytest.raises(AssertionError, match="backwards"):
        require_non_decreasing(parse_output(text))


def test_parse_line_rejects_non_net_lines() -> None:
    assert parse_line("hello") is None
    assert parse_line("2026-12-19 14:00:01.000  LOG  coord  ·  - LISTEN") is None
