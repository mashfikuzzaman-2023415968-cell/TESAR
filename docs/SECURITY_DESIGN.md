# Security design

This document expands spec Section S. It is written in Phase 1 (transport, authentication,
enrollment, validation) and kept up to date by every later phase. The short version, including the
residual risks, goes into [../SECURITY.md](../SECURITY.md).

The goal is a production-grade security posture for a LAN distributed-computing system: secure
defaults, defense in depth, fail-closed behaviour and a test for every control. No software is
perfect; the residual risks are listed at the end.

## Assets

1. Device secrets (per-worker HMAC keys) and the coordinator's TLS private key.
2. The dashboard admin token and sessions.
3. Correctness of job results.
4. Confidentiality of the user's input images in transit (they may be private photos).
5. Availability of the coordinator and of each phone (battery, CPU, storage).
6. The worker devices themselves: a phone owner lends their device; the system must not become a
   way to attack that phone.

## Phase 0 controls (in place)

- **Fail-closed configuration** (`mdc/common/config.py`): unknown keys (with a "did you mean"
  suggestion), wrong types and out-of-range values are errors. Insecure combinations are refused:
  `security.tls: false` without `--insecure-dev` or on a non-loopback bind; `dashboard.demo_controls`
  without `security.lab_mode`; a non-loopback dashboard while `security.tls` is false.
- **Private state directory** (`mdc/common/statedir.py`): `0700` directories, atomic `0600` secret
  files, refusal of group/world-readable secret files, symlinked or foreign-owned state directories.
- **Secret hygiene** (`mdc/common/redact.py`, `mdc/common/safe_names.py`): secret-named fields
  (matched by name components), join codes and PEM private keys are masked in logs, config dumps
  and console network lines; peer-supplied strings are stripped of control characters and truncated.
- **Console network log** (`mdc/common/netlog.py`): never prints payload bytes or secrets; repeated
  warnings are collapsed so a flood cannot spam the console.
- **Static gates**: forbidden-pattern scanner (`scripts/check_forbidden.py`), worker isolation
  (`scripts/check_worker_isolation.py`), lab requirements check (`scripts/check_requirements.py`),
  bandit, ruff security rules, pinned and hashed dependencies audited with pip-audit
  (one reviewed exception, CVE-2026-137940 in Pillow; see `DECISIONS.md`, 2026-12-23).

## Phase 1 controls (in place)

### Threat model

| ID | Adversary | Capabilities | Controls (module) |
|---|---|---|---|
| A1 | Passive LAN eavesdropper | sniffs WiFi | TLS ≥ 1.2 on every worker connection (`common/tls.py`) |
| A2 | Active LAN attacker | spoofs beacons, MITM, impersonates either side, floods, malformed frames | certificate pinning, mutual HMAC auth with channel binding (`common/auth.py`), enrollment (`coordinator/enrollment.py`), strict framing/validation (`common/protocol.py`, `common/validation.py`); rate limits and timeouts in Phase 4 |
| A3 | Malicious enrolled worker | valid credentials, lies | clamping of self-reported values (`validation.clamp_*`); attempt ownership (Phase 4); verification + quarantine (Phase 10) |
| A4 | Malicious coordinator (phone's view) | crafted tasks/CONTROL | task-kind whitelist + local limits (`validate_task_params`, `validate_task_input`); CONTROL lab-mode gating (Phase 3) |
| A5 | Web attacker | CSRF/XSS/rebinding | Phase 11 |
| A6 | Other local users | read files | 0700 state dir, 0600 key/registry/join files, secrets never in argv/logs |
| A7 | Supply chain | bad dependency | hash-pinned locks, pip-audit, bandit |

### Data flow of trust

![Trust: enrolling writes the secret to devices.json and creates a join code; the phone uses the code to check the coordinator's certificate, then both prove that they know the secret](images/trust_flow.png)

### Transport (S.3)

* Coordinator certificate (`coordinator/certs.py`): ECDSA P-256, self-signed, valid
  `security.cert_days`; `state_dir/tls/cert.pem` (0644) and `key.pem` (0600). Loading refuses a
  loose key file, a key that does not match the certificate, or an **expired** certificate (it is
  not silently replaced: that would break every pin without telling anyone). Rotation:
  `mdc.cli rotate-cert --yes [--reissue-dir DIR]`.
* Server context: `PROTOCOL_TLS_SERVER`, minimum TLS 1.2, `OP_NO_COMPRESSION`, default ciphers.
* Client context: minimum TLS 1.2, `OP_NO_COMPRESSION`, `check_hostname = False`,
  `verify_mode = CERT_NONE` **because trust comes from exact-certificate pinning**:
  `connect_pinned(host, port, fp, timeout)` hashes the presented DER certificate and compares it with the pinned
  fingerprint (`hmac.compare_digest`) before returning; on mismatch it closes the connection
  without sending a byte. Pinning one exact certificate is stricter than CA validation — even a
  CA-signed certificate for the right name is rejected. `common/tls.py` is the only module
  allowed to touch these settings (`check_forbidden.py`).
* Tested (`tests/security/test_sec_tls.py`): pin ok; wrong pin aborts before application data;
  an impostor certificate with the same name is rejected; a plaintext client never reaches the
  handler; TLS 1.0/1.1 clients are refused; a server that never completes TLS hits the timeout.
  The connect + TLS + pin deadline uses `asyncio.timeout` (never `asyncio.wait_for`, which can
  swallow a cancellation on Python 3.11). The phase gate (P1 check) repeats the pin test with a
  server that counts received bytes: a wrong pin delivers exactly zero application bytes.

### Mutual authentication (S.3.5)

`auth = HMAC-SHA256(secret, "MDC-W" | nonce_c | nonce_w | worker_id | fp)` and
`proof = HMAC-SHA256(secret, "MDC-C" | nonce_w | nonce_c | worker_id | fp)`, with every field
length-prefixed. Fresh 16-byte nonces from `secrets`, 32-byte secrets, constant-time comparison.
Tested: replay, reflection, wrong fingerprint (MITM), wrong/rotated/unknown/revoked credentials,
rogue coordinator without the secret, non-HELLO first message (`test_sec_auth.py`).

### Enrollment and credentials (S.4)

* No self-registration, no shared token: `mdc.cli enroll --name N` creates a `worker_id`
  (`w_` + 64 random bits) and a 32-byte secret per device. Names `^[A-Za-z0-9_.-]{1,32}$`,
  unique among active devices; at most 256 records.
* `devices.json` (0600) is changed only under an exclusive lock file and written atomically;
  it is parsed strictly (exact field sets, valid ids/names/secret lengths, no duplicate ids or
  active names) and refused if group/world accessible.
* Join code `MDC1.` + base64url(JSON) — strict decoding (≤ 1 KB, exact field set, every field
  validated). Join files are 0600; a group/world-readable join file is refused with a `chmod 600`
  hint. The worker gets the code from a file or `MDC_JOIN_CODE`, never from argv.
* `revoke` (secret stops working; a running coordinator reloads the registry on mtime change —
  `reload_if_changed`, wired up in Phase 4), `rotate-secret` (same id, new secret),
  `list-devices` (no secrets), `show-fingerprint`.

### Input validation (S.5)

Framing checks lengths before reading; strict JSON (no NaN/Infinity/overflow/huge ints/duplicate
keys/depth > 8). One explicit validator per message type; payload rules per type; arrays:
dtype whitelist, ≤ 3 dims of 1..16384, `raw_len` consistent and ≤ 64 MiB, bounded
decompression, then SHA-256. Task kinds are a whitelist; parameters are checked against
`max_task_params`; per-kind result validators (histogram sums, digest format, output shape).
Fuzzing (`tests/property/`) shows decoders/validators raise only the declared error types,
never hang and keep peak memory bounded.

### Secrets in logs and files (S.10)

* `common/redact.py`: dict keys that name secrets → `***`; join codes and PEM private keys are
  masked inside any string. Applied to every log record **at creation time** (a global
  `LogRecordFactory`, so even handlers we did not install see only redacted records), to log
  handlers as a filter, to config dumps and to the security log.
* Peer strings are sanitized before logging (`safe_names.sanitize_for_log`: control/format
  characters removed, 256-char cap). Payload bytes are never logged.
* `coordinator/security_log.py` writes `state_dir/logs/security.jsonl`: whitelisted event types,
  redacted + sanitized fields, rotation (5 MB × 5), per-type rate limiting with a
  `suppressed_before` count. `SecurityLog.emit` refuses the reserved field names `type`, `wall`
  and `suppressed_before`, so a peer-controlled value can never choose the audit event's name
  (call sites write e.g. `msg_type=`).


### LAN address detection

`coordinator/beacon.detect_lan_ip` only asks the OS which local address it would use (a UDP
`connect()` sends nothing), then falls back to the host name lookup, and finally to `127.0.0.1`
with a warning (console and a `LAN_IP` NET line at warning level), because a loopback address in a
join code would make the phone unable to connect. `network.advertise_host` or `--host` overrides it.

## Phase 3 controls (in place): protecting worker devices (S.7) and trusting the network (S.3.7)

* **Only registry functions run.** A worker executes task kinds from the static `TASK_KINDS`
  registry and nothing else: no code, pickles or module names cross the network. Parameters are
  checked against the worker's *own* limits, tightened (never loosened) by WELCOME `limits`.
* **TLS + pin + proof.** The worker sends nothing until the certificate matches its join code
  (`PIN_FAIL` line, `SECURITY pin_mismatch`), and trusts the session only after verifying the
  coordinator's proof (`SECURITY coordinator_proof_failed`); both then back off and retry.
* **Credentials never on the command line.** `--join-file` (refused if group/world readable),
  `MDC_JOIN_CODE` or `--join-code -` (stdin); any other `--join-code` value is refused.
* **Fail-closed CLI.** Fault flags, `--allow-demo-control` and `--allow-root` require `--lab-mode`
  (red banner); `--local` refuses faults and connects only to loopback; `--insecure-dev` only to a
  loopback coordinator; running as root is refused. Usage/safety refusals exit with status 2,
  authentication rejections with status 3.
* **No inbound TCP.** The worker never listens on TCP (tested via `/proc/net/tcp*`); its only
  inbound socket is the UDP beacon listener, which drops datagrams over 1 KB, processes at most
  10 per second and parses strictly. A beacon is used only if its fingerprint equals the pin.
* **Owner protection.** Bounded queue (`slots + prefetch + 1`, then `busy`), battery floor
  (`--min-battery`, unless charging; 0 for the coordinator's own `--local` worker), cooperative
  time limit per task (`--task-max-s`, `time_limit`), CONTROL ignored unless
  `--lab-mode --allow-demo-control` (`SECURITY control_ignored`, `CONTROL … ignored` NET line).
* **One external command.** Only `termux-battery-status`, resolved with `shutil.which`, run with an
  argument list (no shell) and a 5 s timeout.
* **Nothing else on disk.** The worker writes only its two private rotating logs (`worker.log`,
  `worker-net.log`; directory 0700, files 0600, 5 MB × 3); task inputs live in memory only until
  the result is sent. Security events are `SECURITY <event>` lines on `mdc.worker.security`.
* **Fixed error strings** in `TASK_RESULT`: `busy`, `battery_low`, `integrity`,
  `invalid_task: <detail>`, `time_limit`, `internal_error`.

## Phase 4 controls (in place): the coordinator's server (S.6, S.8)

* **Limits right after TLS.** `asyncio.start_server(..., ssl=ctx, ssl_handshake_timeout=...)`
  finishes TLS before our handler runs; the handler then refuses at once a banned IP, a
  connection beyond `network.max_connections`, or beyond `network.max_connections_per_ip`
  (security event `connection_limit`, console `REFUSE reason=ban|limit|per_ip_limit`, and a
  warning naming `network.max_connections_per_ip`). Rejecting before TLS would need `start_tls`;
  TLS is cheap next to the limits it protects, and a slowloris that never finishes TLS is cut by
  `ssl_handshake_timeout`.
* **Bounded handshake and idle time.** CHALLENGE/HELLO/WELCOME must finish within
  `handshake_timeout_s` (`asyncio.timeout`, never `wait_for`); after authentication a connection
  that sends nothing (not even a PONG) for `idle_read_timeout_s` is closed — including one that
  stalls in the middle of a frame (tested, R3).
* **Auth-failure bans** (`common/ratelimit.FailureTracker`, 100 % covered): every failed handshake
  (bad MAC, unknown or revoked id, missing/invalid HELLO, trusted-local spoof, handshake timeout)
  counts for the peer IP; `auth_fail_limit` failures within `auth_fail_window_s` ban the IP for
  `auth_ban_s` (`ip_banned`); a successful authentication clears the IP's history. Memory is
  bounded (LRU of 1024 IPs), so address spraying cannot exhaust it.
* **Attempt ownership** (S.8 item 2): a `TASK_RESULT` is accepted only on the session the attempt
  was sent to; otherwise `result_from_wrong_worker` is logged, nothing is stored and the sender is
  charged a failure. **Unsolicited results** (unknown attempt ids) are logged
  (`unsolicited_result`); a fourth within a minute disconnects the sender and adds a strike.
* **What a result must pass before it is stored:** ownership, still in flight (Phase 5: a late
  result is considered only for a timed-out or lost attempt, only `ok`, only from its own session,
  only while still needed), `status`, payload SHA-256 (a mismatch is a transmission error: rescheduled, not held
  against the worker), exact output shape and dtype or the JSON schema of its kind, the row pixel
  count for row statistics, and the DAG epoch check. Self-reported `compute_ms`/`queue_ms` are
  clamped to the round trip the coordinator measured; HELLO slots, benchmark and battery are
  clamped before use.
* **Trusted local worker** (S.8 item 4): a fresh random credential per coordinator run, kept in
  memory only, handed to the child through the `MDC_JOIN_CODE` environment variable (never argv,
  which `ps` shows to every user). The server accepts it only from a loopback peer, it must claim
  `trusted_local`, and no enrolled credential may claim it (`trusted_local_spoof`).
* **Live revocation** (S.4.5): every 2 s the device registry is re-read if it changed, and
  sessions of revoked or re-keyed devices are closed (`device_revoked_session_closed`).
* **Too many unexpected messages** (> 10 of unknown type) or any invalid frame closes the
  connection; only validated messages reach the components.
* **Console lines never carry secrets**: field names are never secret-like, and the security test
  of the AUTH_FAIL lines checks that the device secret does not appear.

## Phase 5 controls (in place): failures and misbehaving workers

* **A frozen or silent worker loses its session.** DEAD closes the TCP connection, so a worker
  resumed after SIGSTOP must authenticate again; results for attempts of the old session are
  refused as `result_from_wrong_worker`.
* **Late results cannot be abused.** Only `ok` results of timed-out or lost attempts, from the
  session they were sent to, while one of their tasks still has no result, and after every normal
  check; a late error or invalid result changes nothing. A task is never completed twice.
* **No hot loop from a refusing worker.** Error results put the worker into an exponential cooldown
  (0.25 s … 10 s), bounding a worker that refuses everything to < 50 attempts per 10 s.
* **The job cannot be held hostage.** Attempt timeouts free work held by a worker that keeps its
  connection but never answers; after `max_attempts_per_task` a task runs only on the trusted
  local worker; with no remote worker left, the local worker takes over.
* **Cluster tooling keeps secrets off argv.** `local_cluster.py` writes each join code to a 0600
  file in a 0700 directory and passes `--join-file`; it strips `MDC_JOIN_CODE` from the children's
  environment.

## Phase 6 controls (in place): estimates a worker cannot fake

* **The coordinator owns every clock** (spec 4.1 item 4). RTT comes from our own send time of
  each PING `seq` (bounded history of 64) and of the CHALLENGE; the probe from our own send
  time. Echoed `t_c` and `probe_id` must match exactly, otherwise there is no sample (a PONG
  still counts for liveness). A worker therefore cannot look closer or faster to attract work.
* **The probe is incompressible** (`os.urandom`), and an ACK must report exactly the bytes sent;
  ACKs of an old or foreign probe are ignored.
* **Hostile numbers never reach the estimates:** non-finite or negative samples are dropped,
  RTT above 600 s is rejected, bandwidth is clamped to `[min_bw, 1e9]`, compression ratios to
  ≤ 2, and noisy passive samples (< 5 ms or < 16 KiB) are ignored. Self-reported
  `compute_ms`/`queue_ms` were already clamped to the measured round trip (Phase 4).
* **The probe runs in a background task**, so a peer that reads slowly cannot hold the
  handshake or delay PONG handling; the probe ends after 3 s regardless.

## Phase 7 controls (in place): reputation a worker cannot inflate

* **Reputation comes only from the coordinator's own observations:** accepted results,
  timeouts measured on our clock, lost connections and rejected results. Nothing a worker sends
  is read as a reputation claim, and the record is keyed by the enrolled `worker_id`, so
  reconnecting (or reconnecting under a new session) never resets it.
* **One attempt, one λ sample:** a late result after a timeout is a success but not a second
  sample, so a worker cannot dilute its failure history by answering timed-out work late.
* **Hostile numbers stay harmless:** `rep` is always strictly between 0 and 1 (property test);
  λ uses clamped inputs (`p ≤ 0.999`, `T ≥ 50 ms`, `λ ≥ 1e-6`), non-finite or negative predicted
  times count as 0, and `R` stays in [0, 1]. The battery level was already clamped at the
  handshake and on every PONG (Phase 4/5); a worker that lies "charging" only bypasses the
  floor on its own battery.

## Phase 8 controls (in place): protecting volunteers' batteries

* **A safety rule, enforced for every policy:** the scheduler drops remote workers below
  `workers.min_battery_pct` (unless charging) or unable to afford the next ready task, and
  re-checks every assignment a policy returns against the live energy ledger (commitments of
  the sends just made included). A buggy or future policy cannot overspend a device's budget;
  `fastest` and `round_robin` also route around unaffordable workers themselves. The worker
  keeps its own `--min-battery` floor (Phase 3) as a second, independent line of defence.
* **Self-reported battery values are capped:** the level was already clamped to [0, 100] at
  the handshake and on every PONG; for measured energy the current is capped at 20 A and the
  voltage at 30 V, a missing or non-positive voltage falls back to `nominal_voltage_v`,
  non-numeric or non-finite currents (and bools) are ignored, and `dt` comes from the
  coordinator's clock, capped at 3 × `sample_interval_s`, so silence or a skewed worker clock
  cannot invent energy. Predicted times that are negative or non-finite count as 0, and the
  ledger ignores non-finite or negative amounts (hostile-value tests in `tests/test_energy.py`).
* **What a lying worker gains:** a worker claiming `charging` or `device_class: laptop` gets
  no budget or a larger one, but the only battery it can drain that way is its own; it cannot
  affect other devices' budgets. Measured energy is reported, never used for scheduling, so
  fake current readings change no decision.
* **Every attempt is charged once:** a late result after a timeout finds its attempt already
  settled; failed attempts are charged their prediction (conservative).

## Phase 9 controls (in place): policies cannot be steered past the safety rules

* **Policies stay pure and are re-checked.** `most_reliable` and `tesar` only return
  assignments; the scheduler still enforces capacity, runnable tasks, the battery floor,
  SUSPECT/QUARANTINED exclusion and the live energy ledger for each one. Replicas pass the same
  checks plus two more: never on a device that already runs a copy of the task, and never without
  a sent primary.
* **Replicas respect volunteers' batteries.** A replica is offered only to devices that can
  afford the same chunk on top of the energy already given out in the round. Devices below the
  battery floor are never in the context. A trusted-local primary never gets a replica.
* **Inputs a worker can influence are clamped.** The TESAR cost reads only measured or clamped
  values (speed EWMA, RTT, bandwidth, `rep`, λ). `R` is floored at 1e-6 before `−ln`. A non-finite
  or negative prediction costs ∞ and is never preferred, and `T_loc ≥ 1e-9`. Adaptive chunking
  falls back to the smallest chunk on a non-finite estimate instead of raising (hostile-value
  tests in `tests/test_policies.py`). A worker that lies about its speed can attract work, but
  its rep and λ fall when it fails, and Phase 10 catches wrong results by re-execution.
* **The MILP is offline.** `milp_offline` reads a local `snapshot.json` the coordinator wrote, with
  strict JSON loading and non-finite values replaced by defaults. It never touches the network,
  and the coordinator never imports it.

## Phase 10 controls (in place): catching wrong-but-well-formed results

* **Two separate checks.** Transport integrity (Phase 1: the payload's SHA-256 matches its
  header) only proves the bytes arrived intact; a failure is a transmission error, never a
  strike. Computational correctness (Phase 10, `verifier.py`) re-executes a result on a device
  we trust and compares hashes; only that can prove a worker dishonest.
* **What is checked.** Every new worker's first `verification.probation_tasks` (3) accepted
  results; afterwards each result with probability `min(1, base_prob + (1 − rep)·low_rep_boost)`
  from a seeded RNG. **After one strike everything is checked:** what the worker already delivered to
  the running job and all it sends later (strikes survive a restart). With `verification.check_all`
  every result of every worker is checked, only the trusted local worker can confirm one, and a check
  waits for it instead of being skipped, so the job cannot end with an unconfirmed result. The trusted local worker is never checked (it is the ground truth). A
  check re-executes the whole chunk and judges only the tiles the producer actually stored.
* **Optimistic execution, verified completion.** Dependents run on unverified results (speed),
  but the job only finishes when no check is outstanding; a result proved wrong is replaced by
  the trusted one and every dependent is invalidated and recomputed (taint propagation), so a
  caught lie never reaches `output.png`.
* **Collusion-resistant (S.8 item 5).** Two untrusted results that agree (replica, late copy,
  untrusted verifier) count as verification only if one of the two workers is trusted or has
  `rep ≥ 0.9`, ≥ 10 trusted-verified results and no strike; otherwise a trusted check is still forced.
  A copy of only some tiles of a chunk is judged on those tiles and confirms only those.
  Every worker that returned the judged-wrong hash gets the strike, so colluders sharing one
  wrong answer are all caught (`test_e2e_malicious.py`, `--collude-key`).
* **Quarantine.** At `strikes_to_quarantine` (2) strikes, from wrong results or from unsolicited
  results (one rule), a worker is QUARANTINED for good, across reconnects (S.8 item 6, the state
  has no way out) and restarts (trust history, below); its in-flight attempts are cancelled and
  requeued and every result it produced that is not yet verified is recomputed (retroactive
  repair). A result that still arrives from it is ignored and security-logged
  (`result_from_quarantined`); `wrong_result` and `worker_quarantined` are security events too.
* **Never hang.** If no worker can ever run a check (no trusted worker for a tiebreak, nobody
  but the claimant left), `verification_skipped` is emitted and the result stays unverified
  (residual risk 1); when every remote worker is quarantined, the trusted local worker finishes
  the job (`no_remote_workers`).

### Trust history (`coordinator/trust.py`, `tests/test_trust.py`)

`state_dir/trust.json` keeps reputation, strikes and quarantine over restarts. It must not become a way around
the checks:

* **The checks start again.** Neither the number of checked results nor the right to vouch for others is
  saved: after every restart the first `probation_tasks` results of each device are recomputed. A
  device that earned trust and was then compromised still meets them.
* **Fail closed.** The file is private (0600), written atomically and parsed strictly. If it is damaged
  or readable by others, the coordinator does not start; going on without it would let quarantined devices in.
* **Only the operator forgets.** `mdc.cli forget` lifts a quarantine and is security-logged
  (`device_forgotten`). It is refused while a coordinator runs. Nothing on the network or in the dashboard can do it.
* **Only coordinator observations** are stored, no secrets. Whoever can change the file is already the
  operator (residual risk 2).
* Measured: with two cheaters, 78 % of the outputs were correct with the history and 69 % without it, for half the checks (E9).

## Phase 11 controls (in place): the dashboard (S.9)

The dashboard is a browser UI that can start jobs and, in lab mode, crash or corrupt workers, so
it is an administrative surface. It is served by our own HTTP/1.1 and WebSocket code
(`mdc/dashboard/`, R1), which keeps every parsing rule in view and testable.

* **Bind and transport (S.9.1).** Default `127.0.0.1:8080`. A non-loopback dashboard needs
  `security.tls` (config check) and refuses to start without the coordinator's `SSLContext`
  (`DashboardRefused`); the session cookie then gets `Secure`.
* **Login (S.9.2).** A 32-byte admin token is generated once into `state_dir/admin_token`
  (mode 0600, the permissions are checked on every read). The coordinator banner prints the
  file's path only, never the token; no log, event or response ever contains it. The login
  compares with `hmac.compare_digest`. A per-address sliding-window limit is applied **before**
  the token is checked, so a guess after the limit gets 429 even when it is right. A failed login
  is the security event `dashboard_login_failed`.
* **Sessions (S.9.3).** 32-byte random session id and a separate 32-byte CSRF token, TTL
  `session_ttl_s`, at most 64 sessions (the oldest is dropped), logout ends the session. Cookie
  `mdc_session`: `HttpOnly; SameSite=Strict; Path=/; Max-Age`, plus `Secure` on HTTPS.
* **Cross-site requests (S.9.4).** Every state-changing request needs, in this order, a valid
  session (401), a same-origin `Origin` (403 `bad_origin`, security event `origin_rejected`; a
  `null` Origin is refused too) and the `X-MDC-CSRF` header equal to the session's token
  (403 `bad_csrf`, `csrf_rejected`). Bodies must be `application/json` (415). The WebSocket
  upgrade needs the session and the Origin as well.
* **DNS rebinding (S.9.5).** Every request's `Host` must be the configured host, `localhost` or
  `127.0.0.1` with the right port; anything else is 400 before routing (`host_rejected`).
* **Headers (S.9.6).** CSP `default-src 'self'; script-src 'self'; style-src 'self'; img-src
  'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'`
  (no `unsafe-inline`: the pages have no inline script or style), `nosniff`, `X-Frame-Options:
  DENY`, `Referrer-Policy: same-origin`, `Cross-Origin-Opener-Policy: same-origin`, and
  `Cache-Control: no-store` on `/api/*`.
* **Files (S.9.7, S.9.8).** Static files are a fixed in-memory table loaded at start (no
  filesystem path is ever built from a URL). Job images are only names from the server's list of
  `data/images/*.png|jpg|jpeg` whose resolved parent is exactly that folder, at most 8192×8192
  (size read with Pillow's pixel limit). Paths with `..`, `\`, NUL or encoded `/`, `\`, NUL are
  400 before routing.
* **Input (S.9.9, S.9.12).** The job body has exactly six keys with fixed types and ranges
  (policy from the list, `0 ≤ alpha ≤ 1`, blur 1–64, two booleans); unknown keys are 400. The
  HTTP parser bounds the head (`max_header_bytes`, 64 headers), the body (`max_body_bytes`, only
  with a valid `Content-Length`: missing 411, too large 413), the whole request time
  (`request_timeout_s`, slowloris → 408), refuses duplicate `Host`/`Content-Length`/`Cookie`/
  `Origin` (request smuggling), `Transfer-Encoding` (501), other methods (405) and versions
  (505), and closes after one request. The WebSocket reader needs masked client frames, RSV 0,
  text only, no fragments, at most 64 KiB, control frames ≤ 125 bytes, valid UTF-8, and drops a
  peer silent for 40 s. A fuzzer (`property/test_fuzz_http.py`) feeds random bytes to both: the
  only outcomes are a refusal or a close. Rejections are `REFUSE` lines and `http_rejected`.
* **Push limits (S.9.10).** At most `max_ws_clients` sockets (503). Each client has one queue of
  at most 1000 messages (events and state); a slow client loses the newest extras (counted as
  `dropped` and shown in every state message) and then gets the whole tile grid again. A client
  that stops reading is dropped once a send has waited 40 s (the pong timeout); the pinger
  aborts a silent socket even if a blocked send holds the write lock. The coordinator never
  waits for a browser.
* **Safe rendering (S.9.11).** `app.js` builds the DOM only with `createElement`,
  `textContent`, `setAttribute` and `classList`; device names and event text never reach an HTML
  parser. The forbidden-pattern scan fails the gate on `innerHTML`, `eval`, external URLs and
  similar (two reviewed exemptions: the SVG namespace identifier).
* **Demo controls (S.9.13).** `POST /api/workers/{id}/control` works only with
  `security.lab_mode` and `dashboard.demo_controls` (403 otherwise), the id must match the id
  pattern, and the trusted local worker is refused (403 `not_controllable`). The worker obeys
  only with `--lab-mode --allow-demo-control` (Phase 3), so two independent switches are needed.
* **Errors.** A handler exception is a generic 500 `{"error":"internal"}`; the traceback goes to
  the log only.

## Phase 12 controls (in place): getting code and credentials onto phones

* **Code and credentials travel separately.** Only the worker zip is served over plain HTTP, and
  only while a phone downloads it. Join codes go to the phone by scanning the ASCII QR code on the
  laptop screen (`enroll --qr`) or over USB (`adb push`), never over the network, and are stored
  with mode 0600 (`chmod 600` in the instructions; the worker refuses looser permissions).
* **The zip cannot carry secrets.** `package_worker.py` refuses to build if any file is named like
  a credential (`*.join`, `devices.json`, `admin_token`, `*.pem`, `*.key`) or contains a join-code
  value or a PEM private key; the gate (P12) scans the built zip again. Coordinator and dashboard
  code are not in it at all.
* **Integrity of the download.** The zip is deterministic, so the SHA-256 printed on the laptop is
  the one `sha256sum -c` checks on the phone; a tampered download fails the check. (The hash
  travels next to the zip, so it protects against corruption and against a tampering attacker
  only when it is compared with the value shown on the laptop screen, as the guide says.)
* **Diagnostics print no secrets.** Worker `--diag` shows identity, fingerprint and address,
  never the device secret; coordinator `--diag` touches only the certificate and never reads the
  device registry or the dashboard token. Tests run both against real credentials and search the
  output for every encoding of the secret, the join code, the key and the token.
* **Manual addressing stays safe.** `--coordinator IP:PORT` (when discovery fails) still checks
  the pinned fingerprint, so a wrong or hostile address cannot impersonate the coordinator.
* **Revocation of a lost phone** (`cli revoke`) closes its session at once (Phase 4); the guide
  names it in the steps and in the checklist.

## Phase 14: final review against the threat model

Every adversary of the threat model, the controls that exist now, and the tests that prove them.

| ID | Adversary | Controls in place | Tests |
|---|---|---|---|
| A1 | Eavesdropper on the LAN | TLS 1.2 or newer on every worker connection | `tests/security/test_sec_tls.py` |
| A2 | Active attacker on the LAN | Certificate pinning, mutual authentication with fresh random numbers, strict framing and validation, limits, timeouts, bans; a beacon is only a hint | `tests/security/test_sec_auth.py`, `test_sec_validation.py`, `test_sec_resource_limits.py`, `test_sec_ratelimit.py`, `tests/property/` |
| A3 | Dishonest enrolled worker | Verification, strikes, quarantine and repair; own clock for all timing; limits on reported values; ownership of attempts; trusted role only over loopback with a one-time credential | `tests/test_e2e_malicious.py`, `test_sec_auth.py`, `tests/test_soak.py` |
| A4 | Dishonest coordinator | Fixed list of task kinds, local limits, control messages only in lab mode, no open port, no root | `test_sec_worker_safety.py`, `test_sec_kernels.py` |
| A5 | Website in the operator's browser | Login, CSRF token, `Host` and `Origin` checks, strict content policy, no HTML built from data | `test_sec_dashboard.py`, `test_sec_http.py`, `tests/test_ui_static.py` |
| A6 | Other users of the laptop | Private directory and files, no secrets in arguments or logs | `test_sec_secrets.py`, `test_sec_enrollment.py`, `test_sec_config.py` |
| A7 | Bad dependency | Few packages, pinned with hashes, audited in every gate run | gate steps 6, 7 and 10 |

**Result.** Every control of spec S.12 exists and has a test. One gap is a choice of settings, not a
missing control: with the default `verification.base_prob` of 0.05, A3 is only partly covered
(residual risk 1). The defaults were not changed here; that is a decision for the team.
`verification.check_all` closes the gap for jobs that need it.

Changed in this review: a job started from the dashboard kept waiting when the coordinator was
stopped; it is now cancelled first.

## Residual risks

1. An enrolled, compromised device can still waste time (slow responses) and, with low verification
   probability, a wrong result can occasionally survive (quantified in experiment E5);
   `verification.check_all` leaves nothing unchecked, at the price of all speed-up.
2. Device secrets are stored readable by the coordinator's OS user; anyone with that account
   controls the system.
3. Trust bootstrapping depends on keeping join codes confidential during transfer.
4. Workers necessarily see the image tiles they process: do not offload sensitive images to devices
   you do not trust.
5. Radio-level jamming or deauthentication attacks on WiFi cannot be prevented by software.
6. The system has not had an independent security review; treat it as a well-defended research
   prototype and get a review before any real deployment.
