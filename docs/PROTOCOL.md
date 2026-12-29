# Wire protocol (MDC1)

Implementation: [`mdc/common/protocol.py`](../mdc/common/protocol.py) (framing, arrays),
[`mdc/common/validation.py`](../mdc/common/validation.py) (schemas),
[`mdc/common/auth.py`](../mdc/common/auth.py) (handshake MACs),
[`mdc/common/tls.py`](../mdc/common/tls.py) (TLS + pinning).

All coordinator↔worker traffic is one long-lived **TLS** connection per worker, opened by the
worker (only the coordinator listens). Inside TLS, messages are exchanged as frames.

## 1. Frame format

```
+--------+----------------+-----------------+----------------------+-------------------+
| magic  | header_len     | payload_len     | header (UTF-8 JSON)  | payload (bytes)   |
| 4 bytes| uint32 big-end | uint32 big-end  | header_len bytes     | payload_len bytes |
| "MDC1" |                |                 |                      |                   |
+--------+----------------+-----------------+----------------------+-------------------+
          struct.pack("!4sII", b"MDC1", header_len, payload_len)
```

* TCP is a byte stream without message boundaries; the 12-byte prefix tells the reader exactly
  how many bytes belong to this message. `read_frame` uses `readexactly`, so a frame split over
  many TCP segments (even delivered byte by byte) is reassembled correctly.
* The prefix is checked **before** anything else is read: wrong magic,
  `header_len = 0`, `header_len > network.max_header_bytes` (16 KiB) or
  `payload_len > network.max_payload_bytes` (32 MiB) → `ProtocolError`, connection closed.
  A peer that claims a 4 GB payload costs the receiver 12 bytes, not 4 GB.
* Header: a compact, ASCII JSON **object** with at least `"type"` (`^[A-Z][A-Z0-9_]{0,31}$`) and
  `"v": 1` (exactly the integer 1, not `true` or `1.0`). Parsing is strict: invalid UTF-8,
  `NaN`/`Infinity`, numbers overflowing to infinity (`1e999`), integers longer than 20 digits,
  duplicate keys and nesting deeper than 8 are all rejected.
* Writes on one connection are serialized with an `asyncio.Lock` (`write_frame`), so two
  coroutines can never interleave their bytes.

### Arrays in payloads

Image tiles travel as raw bytes in the payload, described by these header fields:

| field | meaning |
|---|---|
| `shape` | list of 1–3 ints, each 1..16384 |
| `dtype` | `"uint8"`, `"int32"` or `"int64"` (always little-endian on the wire) |
| `comp` | `"zlib"` or `"none"` |
| `raw_len` | uncompressed size = `prod(shape) * itemsize`, ≤ `network.max_raw_array_bytes` (64 MiB) |
| `sha256` | hex SHA-256 of the **uncompressed** bytes |

Receiving order: validate fields → bounded decompression
(`decompressobj().decompress(data, raw_len + 1)`; reject if the output length ≠ `raw_len`,
if more output is pending, or if the stream is truncated or followed by extra data) →
SHA-256 check. A 64 KB "zip bomb" that would inflate to 64 MB is rejected after producing at
most `raw_len + 1` bytes.

## 2. Errors

| Exception | Meaning | Reaction |
|---|---|---|
| `ProtocolError` | malformed frame/header | close the connection, security-log `frame_rejected` |
| `ValidationError` (a `ProtocolError`) | well-formed but breaks a schema/limit | reject the message; close during the handshake; security-log `validation_failed` |
| `UnknownMessageType` (a `ValidationError`) | valid syntax, unknown type | after auth: log and ignore; more than 10 → disconnect |
| `IntegrityError` | payload hash mismatch (corruption in transit) | the attempt failed with a transmission error and is rescheduled; **not** evidence of dishonesty |
| `ConnectionClosed` | EOF exactly between frames | normal disconnect |

Error replies never echo internal details: `REJECT.reason` is one of a fixed set.

## 3. Messages

Direction: C = coordinator, W = worker. Every header also contains `"type"` and `"v": 1`.
Unknown fields are ignored (forward compatibility) and logged at DEBUG.

| Type | Dir | Header fields | Payload |
|---|---|---|---|
| `CHALLENGE` | C→W | `nonce` (32 hex), `server_version` | — |
| `HELLO` | W→C | `worker_id`, `name`, `platform`, `device_class`, `cpu_count`, `slots`, `bench_ms_per_unit`, `battery`, `version`, `trusted_local`, `nonce_w` (32 hex), `auth` (64 hex) | — |
| `WELCOME` | C→W | `session_id`, `ping_interval_s`, `accepted_slots`, `proof` (64 hex), `limits` | — |
| `REJECT` | C→W | `reason` ∈ {`auth`, `revoked`, `busy`, `protocol`, `version`} | — |
| `PING` | C→W | `seq`, `t_c` (coordinator monotonic) | — |
| `PONG` | W→C | `seq`, `t_c` (echoed), `active_tasks`, `queued_tasks`, `battery` | — |
| `PROBE` | C→W | `probe_id`, `t_c` | N random bytes |
| `PROBE_ACK` | W→C | `probe_id`, `t_c` (echoed), `received_bytes` | — |
| `TASK_ASSIGN` | C→W | `task_id`, `attempt_id`, `kind`, `params`, array fields | input array (none for `synthetic` and `matmul`) |
| `TASK_RESULT` | W→C | `task_id`, `attempt_id`, `status` (`ok`/`error`), `error`, `compute_ms`, `queue_ms`, `t_recv_w`, `t_send_w`, array fields **or** `json_result` | output array or empty |
| `TASK_CANCEL` | C→W | `attempt_id` | — |
| `CONTROL` | C→W | `action` ∈ {`crash`, `leave`, `set_malicious`, `set_slowdown`, `set_drop`}, `value` | — |
| `BYE` | either | `reason` | — |

Ids (`worker_id`, `session_id`, `task_id`, `attempt_id`, `probe_id`) match `^[A-Za-z0-9_-]{1,64}$`;
names match `^[A-Za-z0-9_.-]{1,32}$`; other strings are at most 256 characters.

### Example headers

```json
{"type":"CHALLENGE","v":1,"nonce":"9f0c3a...32 hex...","server_version":"0.1.0"}

{"type":"HELLO","v":1,"worker_id":"w_3f9a0c1d2e4b5a69","name":"phone-a","platform":"android",
 "device_class":"phone","cpu_count":8,"slots":1,"bench_ms_per_unit":41.7,
 "battery":{"pct":87.0,"charging":false,"current_ma":-412.0,"voltage_v":3.85,"source":"termux","ts_w":1234.5},
 "version":"0.1.0","trusted_local":false,"nonce_w":"1c2d...32 hex...","auth":"7e41...64 hex..."}

{"type":"WELCOME","v":1,"session_id":"s_a1b2c3d4e5f60718","ping_interval_s":1.0,"accepted_slots":1,
 "proof":"c09b...64 hex...","limits":{"blur_radius":5,"blur_iterations":64,"chain_len":5000000,"max_tile_pixels":4194304}}

{"type":"REJECT","v":1,"reason":"auth"}

{"type":"PING","v":1,"seq":42,"t_c":5123.875}
{"type":"PONG","v":1,"seq":42,"t_c":5123.875,"active_tasks":1,"queued_tasks":0,"battery":{...}}

{"type":"PROBE","v":1,"probe_id":"p_01","t_c":5124.0}            + 262144 random bytes
{"type":"PROBE_ACK","v":1,"probe_id":"p_01","t_c":5124.0,"received_bytes":262144}

{"type":"TASK_ASSIGN","v":1,"task_id":"s1_r03_c05","attempt_id":"att_9d8c7b6a5f4e3d2c",
 "kind":"img_tile","params":{"r":2,"iters":8},
 "shape":[162,290],"dtype":"uint8","comp":"zlib","raw_len":46980,"sha256":"5be1...64 hex..."}

{"type":"TASK_RESULT","v":1,"task_id":"s1_r03_c05","attempt_id":"att_9d8c7b6a5f4e3d2c",
 "status":"ok","error":null,"compute_ms":812.4,"queue_ms":0.3,"t_recv_w":991.2,"t_send_w":992.1,
 "shape":[128,256],"dtype":"uint8","comp":"zlib","raw_len":32768,"sha256":"a3f0...64 hex..."}

{"type":"TASK_RESULT","v":1,"task_id":"s2_r03","attempt_id":"att_...","status":"ok","error":null,
 "compute_ms":3.1,"queue_ms":0.0,"t_recv_w":1.0,"t_send_w":1.01,
 "json_result":{"hist":[...256 ints...],"edge_pixels":5120,"pixels":32768}}

{"type":"TASK_CANCEL","v":1,"attempt_id":"att_9d8c7b6a5f4e3d2c"}
{"type":"CONTROL","v":1,"action":"set_slowdown","value":3.0}
{"type":"BYE","v":1,"reason":"shutting down"}
```

### Battery object

```json
{"pct": 87.0, "charging": false, "current_ma": -412.0, "voltage_v": 3.85,
 "source": "termux" | "sysfs" | "mock", "ts_w": 1234.5}
```

`current_ma` is negative while discharging. Any field may be `null`. Self-reported values only
steer estimates and are clamped (`pct` to [0, 100], `slots` to ≤ 8, `bench_ms_per_unit` to
[0.01, 1e6]).

### Task kinds and parameters

Workers execute only these kinds — no code, pickles or module names ever cross the network:

| kind | `params` | input | output |
|---|---|---|---|
| `img_tile` | `r` (1..`blur_radius`), `iters` (1..`blur_iterations`) | 2-D uint8, each side > 2·halo, ≤ `max_tile_pixels` | uint8 array |
| `row_stats` | `edge_threshold` (0..255) | 2-D uint8 row strip | `{"hist": [256 ints summing to pixels], "edge_pixels", "pixels"}` |
| `synthetic` | `seed` (≥ 0), `chain_len` (1..`chain_len` limit) | none | `{"digest": 64 hex}` |
| `matmul` | `seed` (≥ 0), `n` (a multiple of 128, ≤ 2048), `row`, `col` (block position) | none | uint8 128 × 512: the 128 × 128 block of the product as little-endian int32 |

`halo = r * iters + 1`. Both sides enforce the limits; the worker uses its own copy.
A worker package built before `matmul` existed treats a matrix task as an invalid message and closes the
connection each time, which lowers its reputation. The others finish the job, but copy the current zip
to every phone first.

## 4. Handshake (inside TLS)

```
 Worker                                                     Coordinator
   |---- TCP connect + TLS handshake ------------------------->|
   |  check SHA-256(server cert) == fp from join code          |
   |  (mismatch: close, log pin_mismatch, send nothing)        |
   |<--------------------------------- CHALLENGE{nonce_c} -----|  nonce_c = 16 random bytes
   |  nonce_w = 16 random bytes                                |
   |  auth = HMAC(secret, "MDC-W"|nonce_c|nonce_w|id|fp)       |
   |---- HELLO{worker_id, ..., nonce_w, auth} ---------------->|
   |                                   look up worker_id:      |
   |                                     unknown -> REJECT auth|
   |                                     revoked -> REJECT revoked
   |                                   verify auth (constant time)
   |                                     bad -> REJECT auth, count failure for the IP
   |                                   non-HELLO first -> REJECT protocol
   |      proof = HMAC(secret, "MDC-C"|nonce_w|nonce_c|id|fp)  |
   |<------------------------------ WELCOME{session_id, proof}-|
   |  verify proof (bad: close, log coordinator_proof_failed)  |
   |                                                           |
   |  ... PROBE / PING / TASK_* for the rest of the session ...|
```

`|` is the length-prefixed concatenation `uint32_be(len) || bytes` of each field. The whole
handshake must finish within `network.handshake_timeout_s` (5 s).

Why it is safe:

* **No replay:** each connection uses a fresh `nonce_c`, so a recorded HELLO is worthless.
* **No reflection:** the labels `MDC-W` and `MDC-C` differ, so a coordinator proof can never be
  accepted as a worker auth (or vice versa).
* **Channel binding:** both MACs include the pinned certificate fingerprint; a
  man-in-the-middle with a different certificate cannot relay a valid MAC.
* **Mutual:** a rogue coordinator that somehow presents the right certificate still cannot
  produce `proof` without the device secret.

After WELCOME the coordinator registers the worker (PROBING) and sends a bandwidth `PROBE`
of 256 KiB random bytes in a background task (Phase 6); the worker becomes eligible for tasks
when the matching `PROBE_ACK` arrives or after 3 s (then with the default bandwidth). The
coordinator times the probe from its own record of the send time; the echoed `probe_id` and
`t_c` must match exactly and `received_bytes` must equal the probe size, otherwise the ACK
still ends PROBING but gives no bandwidth sample. CHALLENGE sent → HELLO received is the
worker's first RTT sample; PONGs give the rest. If the same
`worker_id` connects again while an old session exists, the old session is closed and its
in-flight attempts are reassigned; reputation is keyed by `worker_id`, so it carries over,
also across a restart of the coordinator (`mdc/coordinator/trust.py`).

### Worker reactions to handshake outcomes

| Outcome | Worker reaction |
|---|---|
| `REJECT` `auth` / `revoked` / `version` / `protocol` | log the reason clearly and exit with status 3 (retrying cannot help) |
| `REJECT` `busy` | reconnect with backoff |
| pin mismatch, bad WELCOME proof | log `pin_mismatch` / `coordinator_proof_failed`, reconnect with backoff (a later, genuine coordinator may answer) |
| message fails its schema after authentication | log `validation_failed`, close the connection |
| well-formed `TASK_ASSIGN` beyond the worker's limits | `TASK_RESULT{status:"error"}` with one of `busy`, `battery_low`, `integrity`, `invalid_task: <detail>`, `time_limit`, `internal_error` |

Effective task limits are the element-wise minimum of the worker's own limits and WELCOME
`limits` (a coordinator can tighten, never loosen); session slots are `min(own, accepted_slots)`.

Reconnects back off 1, 2, 4, 8, then at most 15 s with ±20 % jitter, reset after a session that
lasted longer than 30 s.

## 5. Console network lines for each step (R6)

Both programs print one timestamped NET line per network event (format and catalogue: spec 6.5,
`mdc/common/netlog.py`). Frame-level `SEND`/`RECV` lines (including `CHALLENGE`) appear only with
`--net-log verbose`. Field names are never secret-like (they would be masked as `***`), so checks
are reported as `verified=ok`. A successful and a failed handshake look like this:

Coordinator (`HELLO` arrives before authentication, so its peer is still `ip:port`: an
unverified name is never shown; from `WELCOME` on the peer is `name@ip`):
```
2026-12-19 14:03:22.399  NET  coord         ↔  192.168.0.23:51544     ACCEPT        conns=2/64 per_ip=1/8 tls=on
2026-12-19 14:03:22.412  NET  coord         ←  192.168.0.23:51544     HELLO         slots=1 cls=phone bench=3.1ms/u battery=87% trusted_local=false
2026-12-19 14:03:22.413  NET  coord         ↔  phone-a@192.168.0.23   STATE         CONNECTING→PROBING reason=authenticated
2026-12-19 14:03:22.425  NET  coord         →  phone-a@192.168.0.23   WELCOME       session=s_9f2c… verified=ok rtt=12ms slots=1 trusted=false
2026-12-19 14:03:22.438  NET  coord         ·  192.168.0.31:40112     AUTH_FAIL     bad MAC reason=auth fails=1
2026-12-19 14:03:22.451  NET  coord         →  192.168.0.31:40112     REJECT        reason=auth
2026-12-19 14:03:25.902  NET  coord         →  phone-a@192.168.0.23   TASK_ASSIGN   attempt=att_71c03e9a tiles=1 bytes=12.4KB purpose=primary timeout=3.0s
2026-12-19 14:03:27.330  NET  coord         ←  phone-a@192.168.0.23   TASK_RESULT   attempt=att_71c03e9a status=ok bytes=5.9KB total=1428ms compute=1210ms
```
The coordinator shows attempt ids as their first 12 characters, a prefix of the full id the
worker prints and `events.jsonl` records.

Worker:
```
2026-12-19 14:03:22.464  NET  worker:phone-a  ↔  192.168.0.10:50010     CONNECT       attempt=1
2026-12-19 14:03:22.477  NET  worker:phone-a  ↔  192.168.0.10:50010     TLS           pin=ok version=TLSv1.3
2026-12-19 14:03:22.490  NET  worker:phone-a  →  192.168.0.10:50010     HELLO         slots=1
2026-12-19 14:03:22.503  NET  worker:phone-a  ←  192.168.0.10:50010     WELCOME       session=s_9f2c verified=ok
2026-12-19 14:03:22.516  NET  worker:phone-a  ↔  192.168.0.99:50010     PIN_FAIL      expected=sha256:3fa1.. got=sha256:09bc..
```

The worker lines start in Phase 3 and the coordinator's in Phase 4 (plus `LISTEN`, `BEACON`,
`REFUSE`, `TASK_CANCEL`, `INTEGRITY_FAIL`, `INVALID`, `LATE`, `STRIKE`, `HEARTBEAT`, `BYE`,
`DISCONNECT`, `STOP`; `PING`/`PONG`/`SEND`/`RECV` at verbose). Phase 1 added the coordinator's local
`LAN_IP` line:
```
2026-12-19 14:03:20.001  NET  coord         ·  192.168.0.10           LAN_IP        method=route
```

Phase 6 adds the probe after WELCOME and the estimates in each `HEARTBEAT`:
```
2026-12-19 14:03:22.426  NET  coord         →  phone-a@192.168.0.23   PROBE         bytes=256.0KB
2026-12-19 14:03:22.611  NET  coord         ←  phone-a@192.168.0.23   PROBE_ACK     bytes=256.0KB elapsed=185ms bw=1.4MB/s
2026-12-19 14:03:22.612  NET  coord         ↔  phone-a@192.168.0.23   STATE         PROBING→ACTIVE reason=probe_done
2026-12-19 14:03:52.430  NET  coord         ·  phone-a@192.168.0.23   HEARTBEAT     pings=6 pongs=6 rtt=9/12/18ms est=12ms bw=1.2MB/s state=ACTIVE
```

Phase 7 adds one warning when a worker's reputation crosses 0.3 downward (printed again only
after it has recovered above 0.3 and drops again); on a console that cannot print `λ` it reads
`lambda=`:
```
2026-12-19 14:05:10.204  NET  coord         ·  phone-b@192.168.0.31   REPUTATION    rep=0.28 λ=0.04/s
```

Phase 8 adds two energy warnings, each printed once per job: a worker below the battery floor
(again only after it recovered and dropped again) and a worker whose job energy budget is used
up. The worker's connection is untouched; it just gets no new tasks:
```
2026-12-19 14:06:02.118  NET  coord         ·  old-phone@192.168.0.40  ENERGY       battery below floor; no new tasks pct=15% floor=20%
2026-12-19 14:06:31.502  NET  coord         ·  phone-a@192.168.0.23   ENERGY        job energy budget exhausted; no new tasks spent=216J budget=216J
```

Phase 9 makes `TASK_ASSIGN` always show `purpose=primary|replica` and adds one `REPLICA` line per
extra copy with the reason: the combined reliability of the copies planned before it, below the
target. `copies` counts the in-flight copies of the chunk including this one. The protocol frame
is unchanged; a replica is an ordinary `TASK_ASSIGN` for the same tasks on another device, and the
first accepted result cancels the others with `TASK_CANCEL`. From a real run (`hetero_faulty6`,
`tesar`, one laptop):
```
2026-12-20 20:13:25.046  NET  coord         →  crasher-phone@127.0.0.1  TASK_ASSIGN   attempt=att_ec975c6d tiles=8 bytes=350.6KB purpose=primary timeout=3.0s
2026-12-20 20:13:25.061  NET  coord         →  dropper-phone@127.0.0.1  TASK_ASSIGN   attempt=att_d85fa31f tiles=8 bytes=350.6KB purpose=replica timeout=3.0s
2026-12-20 20:13:25.061  NET  coord         ·  dropper-phone@127.0.0.1  REPLICA       R=0.50 < target 0.90 attempt=att_d85fa31f copies=2
```
`events.jsonl` records each copy as an `attempt_sent` with `purpose` and `cost` (the TESAR cost
of that device for that chunk; `null` for policies without a cost model).

Phase 10 adds verification. A check is an ordinary `TASK_ASSIGN` with `purpose=verify` (or
`purpose=tiebreak`), almost always to the trusted local worker; the coordinator then prints why it
was sent, the verdict, and any strike, quarantine and repair. From a real run (one worker
started with `--lab-mode --malicious-prob 1.0`):
```
2026-12-20 22:39:24.485  NET  coord         ·  local@127.0.0.1        VERIFY        started reason=probation producer=liar-phone tasks=8
2026-12-20 22:39:24.611  NET  coord         ·  local@127.0.0.1        VERIFY        mismatch producer=liar-phone tasks=8
2026-12-20 22:39:24.612  NET  coord         ·  liar-phone@127.0.0.1   REPAIR        repaired tasks=6
2026-12-20 22:39:24.612  NET  coord         ·  liar-phone@127.0.0.1   STRIKE        wrong result strikes=1
2026-12-20 22:39:24.698  NET  coord         ·  liar-phone@127.0.0.1   STRIKE        wrong result strikes=2
2026-12-20 22:39:24.698  NET  coord         ↔  liar-phone@127.0.0.1   STATE         ACTIVE→QUARANTINED reason=strikes
2026-12-20 22:39:24.702  NET  coord         ·  liar-phone@127.0.0.1   REPAIR        quarantine tasks=9
```
A matching check prints `VERIFY match producer=bad-phone tasks=8`. The wire protocol is unchanged.

## 6. Dashboard HTTP and WebSocket API (Phase 11)

The dashboard is a separate listener on the coordinator's event loop (default
`127.0.0.1:8080`, `dashboard.*`), served by our own HTTP/1.1 and RFC 6455 code in
`mdc/dashboard/` (R1). One request per connection (`Connection: close`); no chunked bodies.
Security rules are in `docs/SECURITY_DESIGN.md` (Phase 11); error bodies are always
`{"error": "<code>"}` and never carry a traceback.

### Routes

| Method, path | Auth | Answer |
|---|---|---|
| `GET /` | — | 302 to `/dashboard` |
| `GET /login` | — | login page (`?failed=1` shows the error line) |
| `POST /login` | Origin | form `token=…` → 303 `/dashboard` + cookie, or 303 `/login?failed=1`; JSON `{"token"}` → `{"ok":true}` or 401; 429 over the rate limit |
| `POST /logout` | session, Origin, CSRF | 303 `/login`, session ended, cookie cleared |
| `GET /dashboard` | session (else 302 `/login`) | the app page |
| `GET /static/{name}` | — | a file from the fixed table, else 404 |
| `GET /healthz` | — | `{"ok":true}` |
| `GET /api/state` | session | full state (below) plus `csrf` |
| `GET /api/images` | session | `[{"name","width","height"}]` from `data/images` |
| `POST /api/job/start` | session, Origin, CSRF | body below → `{"ok":true}`; 409 `job_running`; 400 on any bad field |
| `POST /api/workers/{id}/control` | session, Origin, CSRF | `{"action", "value"?}` → `{"ok":true}`; 403 unless lab mode and demo controls; 403 `not_controllable` for the trusted worker; 404 if not connected |
| `GET /api/output.png`, `/api/input.png`, `/api/report` | session | latest output, current/last input, latest `report.json`; 404 before the first job |
| `GET /ws` | session, Origin | 101 and the push stream; 401/403 otherwise; 503 over `max_ws_clients` |

Every POST except the login form needs `Content-Type: application/json` (415) and a valid
`Content-Length` (411 if missing, 413 if over `max_body_bytes`). The CSRF token comes from
`/api/state` or the WebSocket snapshot and goes in the `X-MDC-CSRF` header.

Job body (exactly these keys): `policy` (one of `local`, `round_robin`, `fastest`,
`most_reliable`, `tesar`), `alpha` (0–1), `image` (a name from `/api/images`),
`blur_iterations` (1–64), `verification`, `check_all` and `adaptive` (booleans; `check_all` only
together with `verification`). A matrix job has `matrix_size`
(512, 1024 or 2048) in place of `image` and `blur_iterations`. Control actions: `crash`,
`leave` (no value), `set_malicious` and `set_drop` (0–1), `set_slowdown` (1 to the worker's
maximum); they become a `CONTROL` frame (section 3) that a worker obeys only with
`--lab-mode --allow-demo-control`.

### State

```
{"coordinator": {"name","address","fingerprint_short","version","lab_mode","demo_controls"},
 "job": {"status": "idle|running|finished|failed","job_id","policy","alpha","image","elapsed_s",
         "tiles_total","tiles_done","tiles_verified","output_correct","differing_pixels",
         "makespan_s","speedup","repaired_tasks","unverified_results","check_all"},
 "grid": {"rows","cols","base_tile","width","height"},
 "tiles": [[code, colour, verified, attempts], ...],
 "workers": [{"id","name","device_class","platform","state","trusted","color","rep","lambda",
              "rtt_ms","bw_kbps","battery": {"pct","charging"},"slots","inflight","tasks_ok",
              "failed","wrong","energy_pred_j","energy_meas_j","avg_chunk","strikes"}, ...],
 "metrics": {"speedup_est","attempts","verifications","mismatches","replicas","quarantined",
             "energy_pred_j","energy_meas_j"},
 "events": [the last 50 events],
 "trust": [{"id","name","rep","successes","failed","wrong","strikes","quarantined_at",
            "points": [[time, reputation], ...]}, ...]}
```

Tile codes: `p` pending, `r` running, `d` done, `y` verifying, `v` verified, `w` wrong (shown for
1 s after the verifier repaired the tile), `i` invalidated. `colour` is the producing worker's
colour index (−1: none); the trusted worker is drawn slate whatever its index.

### WebSocket push

The server only sends text frames with one JSON object; client text messages are ignored. The
first message is `{"kind":"snapshot","data": <state + csrf>}`, then in queue order:

- `{"kind":"event","data": <event as in events.jsonl>}` for every new event;
- every `push_interval_s`: `{"kind":"state","data": {"job","workers","metrics","tiles_changed":
  [[index, code, colour, verified, attempts], ...],"dropped": N}}`, plus `grid` and `tiles`
  when a new job started or after this client lost messages, and `trust` after a job or a strike.

Each client's queue holds at most 1000 messages; extras are dropped and counted in `dropped`.
The server pings every 20 s and closes a peer silent for 40 s (code 1001); a peer that does not
read for 40 s is dropped too.

### Console lines

Each request gives an `HTTP` line (2xx/3xx at verbose, 4xx/5xx at normal; the path comes last
so the 160-character cap only cuts the path), sockets give `WS_OPEN` and `WS_CLOSE` (1006 when
the peer vanished without a close frame), parser refusals give `REFUSE`, and each demo control
gives a `CONTROL` line toward the worker. From a real run (coordinator CLI with
`--net-log verbose`, `hetero_faulty6` with `--allow-demo-control`):
```
2026-12-21 00:16:54.428  NET  coord         ·  127.0.0.1:8080         LISTEN        dashboard tls=off
2026-12-21 00:17:00.909  NET  coord         ←  127.0.0.1:39612        HTTP          method=POST status=303 bytes=0 ms=0.5 path=/login
2026-12-21 00:17:00.928  NET  coord         ←  127.0.0.1:39652        HTTP          method=GET status=101 bytes=0 ms=0.2 path=/ws
2026-12-21 00:17:00.929  NET  coord         ↔  127.0.0.1:39652        WS_OPEN       session=_dMdb-xa
2026-12-21 00:17:00.935  NET  coord         ←  127.0.0.1:39654        HTTP          method=POST status=200 bytes=11 ms=5.1 path=/api/job/start
2026-12-21 00:17:00.944  NET  coord         ←  127.0.0.1:39656        HTTP          method=POST status=409 bytes=23 ms=0.5 path=/api/job/start
2026-12-21 00:17:04.106  NET  coord         →  fast-phone@127.0.0.1   CONTROL       demo control action=crash value=-
2026-12-21 00:17:21.564  NET  coord         ↔  127.0.0.1:39652        WS_CLOSE      code=1006 duration_s=20.6 sent=770 dropped=0
```
`WS_OPEN` shows only the first 8 characters of the session id. The coordinator wire protocol is
unchanged.
