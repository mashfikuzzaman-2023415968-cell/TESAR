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
  bandit, ruff security rules, pinned and hashed dependencies audited with pip-audit.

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

```
  operator ── mdc.cli enroll ──► devices.json (0600: worker_id, secret)
      │                               │
      └── join code (QR / USB) ──► phone: host, port, worker_id, secret, cert fingerprint
                                      │
  phone ── TLS ──► coordinator: cert pinned (fingerprint) ─► CHALLENGE / HELLO(auth) / WELCOME(proof)
```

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

## Controls still to come (spec S.12)

| Phase | Controls | Tests |
|---|---|---|
| 2 | Kernels enforce `max_task_params` even when called directly; result schema validators | task-parameter and json-result validation tests |
| 3 | Worker: TLS + pinning, proof check, join-file permission check, lab-mode and CONTROL gating, local limits, no listening TCP ports, a single argument-list subprocess (`termux-battery-status`), beacon fingerprint filter, battery floor, root refusal, log rotation | `security/test_sec_worker_safety.py` |
| 4 | Server: connection limits (total and per IP), handshake/idle timeouts, auth-failure rate limiting and bans (`common/ratelimit.py`), attempt ownership, unsolicited-result handling, loopback-only trusted local worker with an ephemeral credential, live revocation, `security.jsonl` wired in | `test_sec_resource_limits.py`, `test_sec_ratelimit.py`, ownership/revocation tests |
| 5–9 | Clamping of self-reported values in estimators, energy and reputation; bounded queues | hostile-value tests in each module |
| 10 | Collusion-resistant verification; quarantine that survives reconnects | collusion test in `test_e2e_malicious.py` |
| 11 | Dashboard: admin token login, sessions, CSRF, Origin/Host checks, CSP and headers, safe DOM rendering, hardened HTTP/WebSocket parser | `test_sec_dashboard.py`, `test_sec_http.py`, `property/test_fuzz_http.py` |
| 12 | Worker package without secrets, QR enrollment, published zip hash, `--diag` never prints secrets | packaging tests |
| 14 | Final review against the threat model; `SECURITY.md`; soak test | full gate ×3, soak |

## Residual risks

1. An enrolled, compromised device can still waste time (slow responses) and, with low verification
   probability, a wrong result can occasionally survive (quantified in experiment E5).
2. Device secrets are stored readable by the coordinator's OS user; anyone with that account
   controls the system.
3. Trust bootstrapping depends on keeping join codes confidential during transfer.
4. Workers necessarily see the image tiles they process: do not offload sensitive images to devices
   you do not trust.
5. Radio-level jamming or deauthentication attacks on WiFi cannot be prevented by software.
6. The system has not had an independent security review; treat it as a well-defended research
   prototype and get a review before any real deployment.
