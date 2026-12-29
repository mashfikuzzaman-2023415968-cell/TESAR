# Lab requirements: evidence

How TESAR-Live meets the six lab requirements, where the code is, and how to show each one live in
under a minute. File references are checked by the phase gate (`scripts/check_docs.py`): a cited
line range must exist and every code excerpt must still equal the code it cites. Console samples
come from real runs on one laptop (21 December 2026); long lines are shortened with `…`.

| # | Requirement | Short answer | Demonstrate |
|---|---|---|---|
| R1 | Real TCP/UDP sockets, no networking framework | Standard library `socket`, `ssl`, `asyncio` only; our own protocol, HTTP and WebSocket code | [R1](#r1-real-sockets-no-networking-framework) |
| R2 | Real network, configurable IP and port | Binds `0.0.0.0`; `--bind`/`--port` on the server, `--coordinator HOST:PORT` on clients | [R2](#r2-real-network-configurable-address) |
| R3 | 3–5 simultaneous clients without blocking | One event loop, one task per connection, compute in threads; up to 64 clients | [R3](#r3-several-simultaneous-clients) |
| R4 | Clear application-level protocol | Length-prefixed `MDC1` frames, 13 message types, documented handshake | [R4](#r4-application-level-protocol) |
| R5 | Reliability or control mechanism | Heartbeats, timeouts, retries, reconnects, integrity checks, verification, limits | [R5](#r5-reliability-and-control) |
| R6 | Timestamped console logs, server and clients | One `NET` line per network action on both sides | [R6](#r6-console-network-logs) |

**Setup for the demonstrations.** Activate the virtual environment and, in terminal 1, start the
coordinator; in terminal 2, start five emulated devices:

```bash
python -m mdc.coordinator                                                 # terminal 1
python scripts/local_cluster.py configs/cluster_profiles/hetero5.yaml     # terminal 2
```

Where a demonstration needs a running job, open the dashboard (address and token file are in the
coordinator's banner), choose **New job** and set blur iterations to 64. That job takes about 10 s,
long enough to act in the middle of it; the default job is over in about one second.

## R1: Real sockets, no networking framework

**Claim.** Every byte on the network is sent and received by our own code on the Python standard
library. No package that handles networking is imported or installed.

**Where.**

- UDP discovery: raw sockets for sending `mdc/coordinator/beacon.py:210-215` and
  receiving `mdc/worker/discovery_listener.py:160-189`.
- TCP between coordinator and workers: server `mdc/coordinator/server.py:222-243`, client
  `mdc/common/tls.py:115-143`, framing `mdc/common/protocol.py:314-331` and
  `mdc/common/protocol.py:346-370`.
- Dashboard: our own HTTP/1.1 parser `mdc/dashboard/httpserver.py:245-284` and WebSocket
  frames `mdc/dashboard/websocket.py:118-133` and `mdc/dashboard/websocket.py:145-176`.

<!-- excerpt mdc/coordinator/beacon.py:211-215 -->
```python
sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)  # stay on the LAN
sock.setblocking(False)
return sock
```
`mdc/coordinator/beacon.py:211-215`

**Is `asyncio` a framework?** It is part of the standard library and gives us a non-blocking socket
and a byte stream. It knows nothing about messages: where one message ends, what it means, and what
happens when a peer is silent is all our code.

**Third-party packages** (`requirements.txt`, `requirements-worker.txt`), none of which touches the
network:

| Package | Used for |
|---|---|
| `numpy` | Image arrays and the compute kernels; the only package on workers |
| `Pillow` | Reading and writing image files |
| `PyYAML` | Reading configuration files |
| `matplotlib`, `scipy` | Experiment figures and confidence intervals |
| `cryptography` | Creating the coordinator's self-signed certificate; the TLS connection itself is the standard library's `ssl` |
| `qrcode` | Drawing a join code as a QR code in the terminal |
| `pulp`, `highspy` | Solving the offline optimization problem |

**Tests.** `tests/test_requirements_compliance.py:test_repository_passes_requirements_check`,
`tests/test_requirements_compliance.py:test_runtime_requirements_contain_no_networking_package`.

**Demonstrate.**

```bash
python scripts/check_requirements.py
grep -rhoE "^(import|from) (socket|ssl|asyncio|http|urllib|requests|flask|websockets)" mdc | sort | uniq -c
```

*You see:* `R1 PASS`, and only `socket`, `ssl`, `asyncio` and `urllib` in the list. `urllib` is
`urllib.parse` in the dashboard, which only decodes text such as `%20`; it opens no connection.

## R2: Real network, configurable address

**Claim.** The coordinator listens on every interface by default and shows its LAN address. Address
and port can be set on both sides, and a worker can also find the coordinator by itself.

**Where.** Options of the coordinator and its banner
`mdc/coordinator/__main__.py:97-117`, LAN address detection
`mdc/coordinator/beacon.py:101-109`, and the worker's choice of address
`mdc/worker/worker.py:304-328`: `--coordinator`, else the last address that
worked, else a beacon, else the address in the join code.

<!-- excerpt mdc/coordinator/__main__.py:65-66 -->
```python
net.add_argument("--bind", default=None, help="listen address (network.coordinator_bind)")
net.add_argument("--port", type=int, default=None, help="TCP port (network.tcp_port)")
```
`mdc/coordinator/__main__.py:65-66`

Loopback is used only by the trusted local worker, the dashboard's safe default and the explicit
`--insecure-dev` mode; `scripts/check_requirements.py` fails if the literal appears anywhere else.

**Console** (coordinator):

```
2026-12-21 14:11:43.483  NET  coord         ·  0.0.0.0:50110          LISTEN        tls=on max_conns=64 per_ip=8
2026-12-21 14:11:43.483  NET  coord         ·  172.27.148.67          LAN_IP        method=route
2026-12-21 14:11:43.489  NET  coord         →  255.255.255.255:50000  BEACON        bytes=203 every=1s
```

**Tests.** `tests/test_requirements_compliance.py:test_default_bind_is_not_loopback`,
`tests/test_requirements_compliance.py:test_r2_loopback_literal_outside_allow_list_detected`, and
`tests/test_e2e_basic.py:test_r2_worker_connects_over_the_lan_address` (binds to the machine's real
LAN address, and a worker connects to it).
Two physical laptops: M1 in `docs/MANUAL_TEST_PLAN.md`.

**Demonstrate.** Stop the coordinator and start it on another port; on a second laptop, start a
worker with the address that the banner prints:

```bash
python -m mdc.coordinator --bind 0.0.0.0 --port 50555
python -m mdc.worker --join-file laptop-b.join --coordinator <address from the banner>:50555
```

*You see:* `LISTEN 0.0.0.0:50555`, the LAN address in the banner, then `ACCEPT` with the other
laptop's address.

## R3: Several simultaneous clients

**Claim.** Five or more clients work at the same time, and a slow or stuck one never delays the
others. Defaults allow 64 connections, 8 per address.

**Where.**

- Each connection gets its own handler task `mdc/coordinator/server.py:286-344` with its own
  reader `mdc/coordinator/server.py:590-639`; `await` hands control to the other tasks
  whenever a socket has nothing to read.
- Each connection has its own write lock, so two tasks cannot mix their bytes and a full send
  buffer only holds up its own client `mdc/common/protocol.py:373-390`.
- Computing runs in threads, never on the event loop `mdc/worker/executor.py:36-56`.

<!-- excerpt mdc/common/protocol.py:387-390 -->
```python
async with lock:
    writer.write(frame)
    await writer.drain()
return len(frame)
```
`mdc/common/protocol.py:387-390`

**Console** (coordinator; five devices join within 0.1 s, plus its own local worker):

```
2026-12-21 14:11:44.314  NET  coord         ↔  127.0.0.1:56482        ACCEPT        conns=4/64 per_ip=4/8 tls=on
2026-12-21 14:11:44.319  NET  coord         ↔  127.0.0.1:56484        ACCEPT        conns=5/64 per_ip=5/8 tls=on
2026-12-21 14:11:44.326  NET  coord         ↔  127.0.0.1:56496        ACCEPT        conns=6/64 per_ip=6/8 tls=on
```

**Tests.** `tests/test_concurrency.py:test_six_workers_connect_at_once_and_all_work`,
`tests/test_concurrency.py:test_stalled_client_does_not_block_others` (also checks that the event
loop never stops for more than 100 ms).

**Demonstrate.** With the setup running, freeze one client during a job:

```bash
kill -STOP $(python -c "import json; print(json.load(open('runs/cluster_pids.json'))['mid-phone'])")
```

*You see:* `mid-phone` goes to `SUSPECT` after about 3 s and `DEAD` after about 6 s while
`TASK_RESULT` lines of the other devices continue. `kill -CONT` with the same number wakes it up
and it reconnects.

## R4: Application-level protocol

**Claim.** We designed the protocol: framing, 13 message types with checked fields, a versioned
handshake with mutual authentication. Full description: `docs/PROTOCOL.md`.

```
| "MDC1" | header length | payload length | JSON header | binary payload |
|  4 B   |  4 B, big-e.  |  4 B, big-e.   |             |                |
```

TCP is a stream without message boundaries; the two lengths tell the reader exactly where a message
ends, and are checked before any memory is reserved.

**Where.** Writing `mdc/common/protocol.py:314-331`, checking the prefix
`mdc/common/protocol.py:302-311`, reading `mdc/common/protocol.py:346-370`, field rules
in `mdc/common/validation.py`, handshake `mdc/coordinator/server.py:416-509` and
`mdc/worker/worker.py:454-490`.

<!-- excerpt mdc/common/protocol.py:304-311 -->
```python
magic, header_len, payload_len = PREFIX.unpack(prefix)
if magic != MAGIC:
    raise ProtocolError("bad magic (not an MDC1 frame)")
if header_len == 0 or header_len > limits.max_header_bytes:
    raise ProtocolError(f"header length {header_len} outside 1..{limits.max_header_bytes}")
if payload_len > limits.max_payload_bytes:
    raise ProtocolError(f"payload length {payload_len} > {limits.max_payload_bytes}")
return header_len, payload_len
```
`mdc/common/protocol.py:304-311`

**Console** (a worker; handshake, then one task):

```
2026-12-21 14:14:10.286  NET  worker:fast-phone  ↔  127.0.0.1:50110        TLS           pin=ok version=TLSv1.3
2026-12-21 14:14:10.287  NET  worker:fast-phone  →  127.0.0.1:50110        HELLO         slots=1 class=phone bench=8.70ms/u battery=90%
2026-12-21 14:14:10.288  NET  worker:fast-phone  ←  127.0.0.1:50110        WELCOME       session=s_d4a9f976edccdb22 verified=ok slots=1
2026-12-21 14:14:10.476  NET  worker:fast-phone  ←  127.0.0.1:50110        TASK_ASSIGN   attempt=att_7382e38099bcd4fc task=s1_r02_c00 …
2026-12-21 14:14:10.508  NET  worker:fast-phone  →  127.0.0.1:50110        TASK_RESULT   attempt=att_7382e38099bcd4fc status=ok compute=28ms …
```

**Tests.** `tests/test_protocol.py`, `tests/property/test_fuzz_protocol.py` (random bytes never crash
or hang the decoder), `tests/security/test_sec_validation.py`.

**Demonstrate.** Start the coordinator with `--net-log verbose` and run one worker:

```bash
python -m mdc.coordinator --headless --net-log verbose
```

*You see:* a `SEND` or `RECV` line for every single frame, to read next to the message table in
`docs/PROTOCOL.md`.

## R5: Reliability and control

**Claim.** Devices may crash, freeze, leave the network, drop work or lie; the job still finishes.

| Mechanism | Where |
|---|---|
| Heartbeats, `SUSPECT` and `DEAD` states | `mdc/coordinator/failure_detector.py:160-184` |
| Timeout per attempt, then reassignment | `mdc/coordinator/dispatcher.py:455-500` |
| A result is accepted at most once, late ones by rule | `mdc/coordinator/dispatcher.py:547-587` |
| Reconnect with growing, randomized delay | `mdc/worker/worker.py:232-293` |
| Last resort: the trusted local worker | `mdc/coordinator/scheduler.py:203-218` |
| SHA-256 of every payload | `mdc/common/protocol.py:398-426`, `mdc/common/protocol.py:481-508` |
| Re-checking results, strikes, quarantine, repair | `mdc/coordinator/verifier.py:636-702` |
| Replicas for unreliable devices | `mdc/coordinator/policies/tesar.py:156-189` |
| Connection limits, bans after failed logins | `mdc/coordinator/server.py:346-382` |

<!-- excerpt mdc/coordinator/failure_detector.py:176-181 -->
```python
silent = now - record.last_pong_t
if silent > lv.dead_after_s:
    self.declare_dead(record, silent)
    dead.append(record.worker_id)
elif silent > lv.suspect_after_s and record.state is not WorkerState.SUSPECT:
    self.registry.set_state(record, WorkerState.SUSPECT, f"silent_{silent:.1f}s")
```
`mdc/coordinator/failure_detector.py:176-181`

**Console** (coordinator; `mid-phone` was frozen during a job, which still ended with correct output):

```
2026-12-21 14:14:57.397  NET  coord         ↔  mid-phone@127.0.0.1    STATE         ACTIVE→SUSPECT reason=silent_3.1s
2026-12-21 14:15:00.497  NET  coord         ↔  mid-phone@127.0.0.1    STATE         SUSPECT→DEAD reason=silent_6.2s
2026-12-21 14:15:00.498  NET  coord         ↔  mid-phone@127.0.0.1    DISCONNECT    connection closed duration=7.5s requeue=0
```

**Tests.** `tests/test_e2e_failures.py` (crash, drop, freeze, flaky, all workers lost),
`tests/test_e2e_malicious.py`, and `tests/test_soak.py`: 40 jobs in a row with failing and dishonest
workers, every output correct.

**What this does not promise.** By default only a sample of results is re-checked. A device that
behaves well first and cheats later can slip through (experiment E5, `docs/results/README.md`).
`--set verification.check_all=true` checks everything, at a cost in time.

**Demonstrate.** During a job, kill one device:

```bash
kill -9 $(python -c "import json; print(json.load(open('runs/cluster_pids.json'))['fast-phone'])")
```

*You see:* `DISCONNECT … requeue=N`, `STATE ACTIVE→DEAD`, `N` tasks sent to other devices, and at the
end `output correct`.

## R6: Console network logs

**Claim.** The server and every client print one line per network action, live, with the local time
in milliseconds, direction, peer and event name. The same lines go to a file.

**Where.** `mdc/common/netlog.py`: time format `mdc/common/netlog.py:186-188`, line
`mdc/common/netlog.py:484-491`. Every module that uses a socket calls it;
`scripts/check_requirements.py` fails if one does not. Secrets are masked and control characters
removed before printing. Every event is listed in `docs/ARCHITECTURE.md`.

<!-- excerpt mdc/common/netlog.py:186-188 -->
```python
def format_timestamp(moment: datetime) -> str:
    """``2026-12-19 14:03:22.481`` (local time, millisecond precision)."""
    return f"{moment:%Y-%m-%d %H:%M:%S}.{moment.microsecond // 1000:03d}"
```
`mdc/common/netlog.py:186-188`

```
time (ms)                NET  who           dir peer                  event         details
2026-12-21 14:14:10.461  NET  coord         →  fast-phone@127.0.0.1   TASK_ASSIGN   attempt=att_7382e380 tiles=4 bytes=68.1KB …
2026-12-21 14:14:10.512  NET  coord         ←  fast-phone@127.0.0.1   TASK_RESULT   attempt=att_7382e380 status=ok bytes=21.8KB …
```

`→` sent, `←` received, `↔` connection or state change, `·` local event.

**Tests.** `tests/test_netlog.py`, `tests/test_coordinator_netlog.py`, `tests/test_worker_netlog.py`;
the gate also runs a real job and looks for the expected lines on both consoles.

**Demonstrate.** Put the coordinator's terminal next to a worker's:

```bash
tail -f runs/cluster_logs/fast-phone/stdout.log
```

*You see:* the same attempt number leave the coordinator (`→ TASK_ASSIGN`), arrive at the worker
(`← TASK_ASSIGN`), and come back (`TASK_RESULT`).
