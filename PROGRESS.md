# Progress

One section per phase: owner, branch, what was built, what was tested, the gate table and known
issues. The gate appends/replaces its summary block for each phase automatically.

| Phase | Owner | Branch | Status |
|---|---|---|---|
| 0 | Taeen | `phase-00-skeleton` | done |
| 1 | Taeen | `phase-01-protocol-auth` | done |
| 2 | Taeen | `phase-02-tasks-dag` | done |
| 3 | Taeen | `phase-03-worker` | done |
| 4 | Taeen | `phase-04-coordinator-core` | done |
| 5 | Taeen | `phase-05-failure-recovery` | done |
| 6 | Taeen | `phase-06-netest-chunking` | done |
| 7 | Taeen | `phase-07-reputation` | done |
| 8 | Sara | `phase-08-energy` | done |
| 9 | Sara | `phase-09-tesar-policies` | done |
| 10 | Sara | `phase-10-verification` | done |
| 11 | Sara | `phase-11-dashboard` | done |
| 12 | Sara | `phase-12-deployment` | done |
| 13 | Sara | `phase-13-experiments` | done |
| 14 | Sara | `phase-14-final` | done; 38 of 47 manual test steps passed |

---

## Phase 0 — Project skeleton, config, logging, quality and security tooling

**Owner:** Taeen · **Branch:** `phase-00-skeleton`

### Built
- Full repository layout (Section 3) with a docstring placeholder for every later module.
- `configs/default.yaml` and `mdc/common/config.py`: dataclass defaults equal to the YAML, deep
  merge, `--set` overrides, a CLI-flag layer (`--bind`/`--port`/...), unknown-key errors with
  "did you mean" suggestions, type and range validation, `check_security`, `dump_effective`.
- `mdc/common/netlog.py`: the console network logger for lab requirement R6 (timestamped NET lines,
  arrows with ASCII fallback, quiet/normal/verbose, colour rules incl. `NO_COLOR`, throttling of
  repeated warnings, redaction and sanitisation, optional rotating file, CLI helpers).
- Shared modules: `events.py` (JSONL events, 1000-event ring, subscribers), `ewma.py`, `ids.py`,
  `timeutil.py` (`wait_event`), `statedir.py`, `logging_setup.py`, `redact.py`, `safe_names.py`.
- Tooling: `scripts/phase_gate.py` (all 18 steps), `check_forbidden.py`, `check_worker_isolation.py`,
  `check_requirements.py` (R1/R2/R6), `make_test_images.py`; pre-commit; CI on Python 3.11 and 3.12;
  hashed universal lock files.
- Test helpers: `tests/conftest.py` (state dir, free port, LAN IP, asyncio leak guard, gate results
  writer), `tests/helpers/netlog_capture.py`, `tests/helpers/procs.py`.

### Tested
See `docs/TESTING.md` (Phase 0). Manual check: a coloured and a plain NET line printed by
`NetLog('coord', 'normal', 'always')` / `'never'`.

### Known issues
None.

<!-- gate:phase-0 -->
#### Gate run — Phase 0

**PHASE 0 GATE: PASS** — 2026-12-19T17:17:38+00:00 — branch `phase-00-skeleton` — Python 3.12.15

| Step | Status | Time | Notes |
|---|---|---|---|
| 1 environment | PASS | 0.6s | Python 3.12.15; tools ok; branch phase-00-skeleton |
| 2 compile | PASS | 0.0s | mdc, scripts, experiments, tests |
| 3 format | PASS | 0.0s | formatted |
| 4 lint | PASS | 0.0s | E,F,W,I,B,UP,S,SIM,C4,RUF,ASYNC,PL clean |
| 5 types | PASS | 0.1s | mypy clean |
| 6 sast | PASS | 0.2s | no medium/high findings |
| 7 forbidden | PASS | 0.1s | clean; 1 reviewed exemption(s) |
| 8 isolation | PASS | 0.0s | worker side = stdlib + numpy |
| 9 requirements | PASS | 0.1s | R1 R2 R6 PASS (R3-R5 by tests) |
| 10 dep-audit | PASS | 0.3s | no known vulnerabilities |
| 11 unit+prop+integ | PASS | 5.6s | coverage 98.3% (threshold 70%) |
| 12 security | PASS | 1.4s | security suite green |
| 13 e2e | SKIP | 0.0s | e2e tests start at Phase 4 |
| 14 perf/soak | SKIP | 0.0s | perf from Phase 9, soak at Phase 14 |
| 15 critical-cov | SKIP | 0.0s | no security-critical module due yet (first ones in Phase 1) |
| 16 skip-guard | PASS | 0.0s | 458 test cases, 0 skipped (all known); 208 test functions, +208 this phase (min 80) |
| 17 phase-checks | PASS | 0.0s | P0: config ok; 4 images; state dir 0700 / files 0600; NetLog format ok |

- Coverage: 98.3%
- Test functions: 208 (+208 this phase); test cases run: 458
<!-- /gate:phase-0 -->

## Phase 1 — Protocol and authentication

**Owner:** Taeen · **Branch:** `phase-01-protocol-auth`

### Built
- `mdc/common/protocol.py`: MDC1 framing (12-byte prefix checked before the body is read), every
  message type, the error hierarchy (`WireError` → `ProtocolError`/`IntegrityError`/
  `ConnectionClosed`; `ValidationError` → `UnknownMessageType`), `FrameLimits`, strict JSON, array
  packing with a bounded decompressor and SHA-256 transport integrity.
- `mdc/common/auth.py`: nonces, worker auth and coordinator proof (length-prefixed fields,
  `MDC-W`/`MDC-C` domain separation, constant-time verification).
- `mdc/common/tls.py` (server/client contexts, `connect_pinned`), `coordinator/certs.py` (ECDSA
  P-256 self-signed certificate, rotation), `common/validation.py` (one validator per message
  type, task-kind whitelist, parameter schemas, result validators, clamping),
  `common/credentials.py` (join codes and 0600 join files), `coordinator/enrollment.py` (registry
  with lock file and atomic writes, enroll/revoke/rotate/list, `reload_if_changed`),
  `coordinator/security_log.py` (whitelisted audit events, reserved field names refused).
- `coordinator/beacon.detect_lan_ip`: route trick, host-name fallback, loopback last resort with a
  warning, `LAN_IP` NET line.
- `mdc/cli.py`: `enroll`, `revoke`, `rotate-secret`, `list-devices`, `show-fingerprint`,
  `rotate-cert`; join codes are never echoed.
- Docs: `docs/PROTOCOL.md` (frames, messages, handshake, errors, worker reactions, NET lines) and
  `docs/SECURITY_DESIGN.md` (written from spec Section S).
- Test helpers: `tests/helpers/memory.py`, `messages.py`, `handshake.py`; conftest fixtures
  `tls_cert`, `security_log`, `registry`, `enrolled`. Phase check P1 in the gate.

### Tested
See `docs/TESTING.md` (Phase 1). Manual check: `python -m mdc.cli enroll --name phone-a` writes a
0600 join file and prints no secret; `list-devices` and `show-fingerprint` work.

### Known issues
None.

<!-- gate:phase-1 -->
#### Gate run — Phase 1

**PHASE 1 GATE: PASS** — 2026-12-19T17:29:15+00:00 — branch `phase-01-protocol-auth` — Python 3.12.15

| Step | Status | Time | Notes |
|---|---|---|---|
| 1 environment | PASS | 0.6s | Python 3.12.15; tools ok; branch phase-01-protocol-auth |
| 2 compile | PASS | 0.0s | mdc, scripts, experiments, tests |
| 3 format | PASS | 0.0s | formatted |
| 4 lint | PASS | 0.0s | E,F,W,I,B,UP,S,SIM,C4,RUF,ASYNC,PL clean |
| 5 types | PASS | 0.9s | mypy clean |
| 6 sast | PASS | 0.3s | no medium/high findings |
| 7 forbidden | PASS | 0.2s | clean; 1 reviewed exemption(s) |
| 8 isolation | PASS | 0.0s | worker side = stdlib + numpy |
| 9 requirements | PASS | 0.1s | R1 R2 R6 PASS (R3-R5 by tests) |
| 10 dep-audit | PASS | 0.3s | no known vulnerabilities |
| 11 unit+prop+integ | PASS | 24.0s | coverage 99.5% (threshold 70%) |
| 12 security | PASS | 6.5s | security suite green |
| 13 e2e | SKIP | 0.0s | e2e tests start at Phase 4 |
| 14 perf/soak | SKIP | 0.0s | perf from Phase 9, soak at Phase 14 |
| 15 critical-cov | PASS | 0.0s | auth.py 100%, credentials.py 99%, protocol.py 100%, tls.py 100%, validation.py 100%, enrollment.py 99% |
| 16 skip-guard | PASS | 0.0s | 967 test cases, 0 skipped (all known); 399 test functions, +191 this phase (min 160) |
| 17 phase-checks | PASS | 0.1s | P0: config ok; 4 images; state dir 0700 / files 0600; NetLog format ok / P1: cert ok; enroll ok; join code round trip; pin ok / wrong pin refused, 0 bytes sent |

- Coverage: 99.5%
- Test functions: 399 (+191 this phase); test cases run: 967
<!-- /gate:phase-1 -->

## Phase 2 — Compute tasks, tiling, DAG

**Owner:** Taeen · **Branch:** `phase-02-tasks-dag`

### Built
- `mdc/tasks/`: integer image pipeline (box blur via summed-area table, Sobel L1, edge-replicated
  reference), exact tiling with halos and chunk splitting, row statistics, synthetic hash chains,
  the `TASK_KINDS` registry with the cost model, the benchmark, and `errors.py` (deadlines,
  `TaskTimeLimitError`). Every kernel checks its own parameters with exact `int` types.
- Pinned reference output: `image_pipeline.REFERENCE_CHECK_SHA256` over a formula-defined image
  (r=2, iters=8); `python -m mdc.cli reference --check-hash` prints `MATCH`/`MISMATCH` and needs
  only numpy, so it runs on phones.
- `mdc/coordinator/job.py`: `TaskNode`, `Attempt`, `Job` (readiness, `mark_done`, transitive
  `invalidate` with epochs, `replace_result`, `attempt_is_current`, `is_complete`, final assembly).
- `mdc/coordinator/job_builder.py`: image and synthetic jobs from the configuration, defensive image
  loading (S.9.8), `task_limits(cfg)`, `execute_inprocess`.
- `mdc/cli.py`: `reference` (and `--check-hash`), `compare`, `bench`; coordinator-only packages are
  imported lazily. Phase check P2 in the gate.

### Tested
See `docs/TESTING.md` (Phase 2). Manual check: `python -m mdc.cli bench` prints a positive
ms-per-unit value; `python -m mdc.cli reference --image data/images/test_512.png --out ref.png`
writes a plausible edge image.

### Known issues
None.

<!-- gate:phase-2 -->
#### Gate run — Phase 2

**PHASE 2 GATE: PASS** — 2026-12-19T17:39:15+00:00 — branch `phase-02-tasks-dag` — Python 3.12.15

| Step | Status | Time | Notes |
|---|---|---|---|
| 1 environment | PASS | 0.6s | Python 3.12.15; tools ok; branch phase-02-tasks-dag |
| 2 compile | PASS | 0.1s | mdc, scripts, experiments, tests |
| 3 format | PASS | 0.0s | formatted |
| 4 lint | PASS | 0.0s | E,F,W,I,B,UP,S,SIM,C4,RUF,ASYNC,PL clean |
| 5 types | PASS | 0.2s | mypy clean |
| 6 sast | PASS | 0.4s | no medium/high findings |
| 7 forbidden | PASS | 0.2s | clean; 1 reviewed exemption(s) |
| 8 isolation | PASS | 0.1s | worker side = stdlib + numpy |
| 9 requirements | PASS | 0.2s | R1 R2 R6 PASS (R3-R5 by tests) |
| 10 dep-audit | PASS | 0.3s | no known vulnerabilities |
| 11 unit+prop+integ | PASS | 31.5s | coverage 99.2% (threshold 70%) |
| 12 security | PASS | 7.3s | security suite green |
| 13 e2e | SKIP | 0.0s | e2e tests start at Phase 4 |
| 14 perf/soak | SKIP | 0.0s | perf from Phase 9, soak at Phase 14 |
| 15 critical-cov | PASS | 0.0s | auth.py 100%, credentials.py 99%, protocol.py 100%, tls.py 100%, validation.py 100%, enrollment.py 99% |
| 16 skip-guard | PASS | 0.0s | 1210 test cases, 0 skipped (all known); 505 test functions, +106 this phase (min 80) |
| 17 phase-checks | PASS | 0.7s | P0: config ok; 4 images; state dir 0700 / files 0600; NetLog format ok / P1: cert ok; enroll ok; join code round trip; pin ok / wrong pin refused, 0 bytes sent / P2: reference 1000x1300 == tiled (100 tasks); pinned hash MATCH |

- Coverage: 99.2%
- Test functions: 505 (+106 this phase); test cases run: 1210
<!-- /gate:phase-2 -->

## Phase 3 — Worker node and discovery

**Owner:** Taeen · **Branch:** `phase-03-worker`

### Built
- `mdc/worker/worker.py`: connect → pinned TLS → CHALLENGE/HELLO/WELCOME (proof verified) → reader
  loop that never computes (PINGs answered while every slot is busy), tasks in a thread pool,
  PROBE_ACK, TASK_CANCEL, CONTROL gating, fault injection, target resolution (`--coordinator` →
  last good address → beacon → join code), reconnect with 1, 2, 4, … 15 s backoff, ±20 % jitter
  (seeded with `--seed`), reset after a session longer than 30 s; fixed error strings.
- NET lines for every network step (R6): BEACON, CONNECT, TLS/PIN_FAIL, HELLO, WELCOME/REJECT,
  AUTH_FAIL, PROBE/PROBE_ACK, TASK_ASSIGN, TASK_RESULT, TASK_CANCEL, CONTROL, BYE, DISCONNECT,
  RECONNECT, INVALID, INTEGRITY_FAIL, TIMEOUT; PING/PONG and SEND/RECV at verbose.
- `discovery_listener.py` (ignore reasons `fp_mismatch`, `oversize`, `bad_json`, `invalid`,
  `rate`, each printed once per sender), `battery.py` (termux, sysfs, mock, auto), `faults.py`
  (drop, crash, malicious with collusion key, slowdown, flaky, shaping), `shaper.py`,
  `executor.py`.
- `python -m mdc.worker`: credentials from file/stdin/env only, safety refusals (exit 2), startup
  banner, `--net-log`/`--no-color`, `--diag`, `--local` (no battery floor). Phase check P3 in the
  gate. Test helpers: stub coordinator, worker harness, raw worker, `worker_proc` fixture.

### Tested
See `docs/TESTING.md` (Phase 3). Manual check: start `tests/helpers/stub_coordinator.py`, connect a
worker, confirm it answers PINGs during a long task and reconnects after the stub restarts.

### Known issues
None.

<!-- gate:phase-3 -->
#### Gate run — Phase 3

**PHASE 3 GATE: PASS** — 2026-12-19T17:54:16+00:00 — branch `phase-03-worker` — Python 3.12.15

| Step | Status | Time | Notes |
|---|---|---|---|
| 1 environment | PASS | 0.6s | Python 3.12.15; tools ok; branch phase-03-worker |
| 2 compile | PASS | 0.1s | mdc, scripts, experiments, tests |
| 3 format | PASS | 0.0s | formatted |
| 4 lint | PASS | 0.0s | E,F,W,I,B,UP,S,SIM,C4,RUF,ASYNC,PL clean |
| 5 types | PASS | 0.1s | mypy clean |
| 6 sast | PASS | 0.5s | no medium/high findings |
| 7 forbidden | PASS | 0.2s | clean; 1 reviewed exemption(s) |
| 8 isolation | PASS | 0.1s | worker side = stdlib + numpy |
| 9 requirements | PASS | 0.2s | R1 R2 R6 PASS (R3-R5 by tests) |
| 10 dep-audit | PASS | 3.9s | no known vulnerabilities |
| 11 unit+prop+integ | PASS | 93.8s | coverage 97.5% (threshold 70%) |
| 12 security | PASS | 16.7s | security suite green |
| 13 e2e | SKIP | 0.0s | e2e tests start at Phase 4 |
| 14 perf/soak | SKIP | 0.0s | perf from Phase 9, soak at Phase 14 |
| 15 critical-cov | PASS | 0.0s | auth.py 100%, credentials.py 100%, protocol.py 100%, tls.py 100%, validation.py 100%, enrollment.py 99% |
| 16 skip-guard | PASS | 0.1s | 1363 test cases, 0 skipped (all known); 599 test functions, +94 this phase (min 70) |
| 17 phase-checks | PASS | 1.3s | P0: config ok; 4 images; state dir 0700 / files 0600; NetLog format ok / P1: cert ok; enroll ok; join code round trip; pin ok / wrong pin refused, 0 bytes sent / P2: reference 1000x1300 == tiled (100 tasks); pinned hash MATCH / P3: worker --diag ok, no secret in output |

- Coverage: 97.5%
- Test functions: 599 (+94 this phase); test cases run: 1363
<!-- /gate:phase-3 -->

---

## Phase 4 — Coordinator core (first end-to-end milestone)

**Owner:** Taeen · **Branch:** `phase-04-coordinator-core`

### Built
- `server.py`: TLS server with `ssl_handshake_timeout`; ban, total and per-IP limits right after
  TLS; CHALLENGE/HELLO/WELCOME with the trusted-local rules; reader loop (PONG, TASK_RESULT, BYE)
  with an idle timeout; TCP close → DEAD (BYE → LEFT) with in-flight attempts requeued; live
  revocation; explicit close of every connection at shutdown.
- `common/ratelimit.py` (token bucket, per-IP failure tracker with bans and an LRU bound, sliding
  counter); `registry.py` (records per enrolled id, state machine); `failure_detector.py` (PING
  keepalive pulled forward from Phase 5, HEARTBEAT summaries); `scheduler.py`; `policies/`
  (`local`, `round_robin`; other names exit 2 until their phase); `dispatcher.py` (attempts,
  result checks, requeue, cancel, speed EWMA); `assembler.py` (reference in the background,
  cached in `runs/.cache/`); `metrics.py` (`report.json`); `local_worker.py` (ephemeral
  credential through `MDC_JOIN_CODE`, restarts); `beacon.py` sender (broadcast, /24 subnet
  broadcast, multicast TTL 1); `coordinator.py`; `python -m mdc.coordinator` with the R2 flags,
  banner and exit codes.
- NET lines (R6): LISTEN, LAN_IP, BEACON (first + 30 s summaries), ACCEPT/REFUSE, HELLO, WELCOME,
  REJECT, AUTH_FAIL, STATE, TASK_ASSIGN/TASK_RESULT/TASK_CANCEL, INTEGRITY_FAIL, INVALID, LATE,
  STRIKE, HEARTBEAT, BYE, DISCONNECT, STOP; PING/PONG/RECV at verbose; `coordinator-net.log`.
- `docs/ARCHITECTURE.md` (components, job flow, event → NET line table, shutdown order); phase
  check P4 in the gate; `coordinator` test fixture and process-group helpers.

### Tested
See `docs/TESTING.md` (Phase 4). Manual run on one laptop: coordinator + local worker + two
enrolled workers on the 512×512 image with `round_robin`: output correct, all three workers
computed tiles, every expected NET line on both consoles.

### Known issues
- In-flight attempts are not timed out yet: a worker that keeps its connection but never answers
  holds its tasks until it disconnects. Timeouts and SUSPECT/DEAD come in Phase 5.
- No bandwidth probe yet (Phase 6): workers become ACTIVE right after WELCOME and predictions use
  the default bandwidth without RTT.
- The dashboard arrives in Phase 11; until then the coordinator always runs headless.

<!-- gate:phase-4 -->
#### Gate run — Phase 4

**PHASE 4 GATE: PASS** — 2026-12-19T20:18:58+00:00 — branch `phase-04-coordinator-core` — Python 3.12.15

| Step | Status | Time | Notes |
|---|---|---|---|
| 1 environment | PASS | 0.6s | Python 3.12.15; tools ok; branch phase-04-coordinator-core |
| 2 compile | PASS | 0.1s | mdc, scripts, experiments, tests |
| 3 format | PASS | 0.0s | formatted |
| 4 lint | PASS | 0.0s | E,F,W,I,B,UP,S,SIM,C4,RUF,ASYNC,PL clean |
| 5 types | PASS | 0.1s | mypy clean |
| 6 sast | PASS | 0.6s | no medium/high findings |
| 7 forbidden | PASS | 0.2s | clean; 1 reviewed exemption(s) |
| 8 isolation | PASS | 0.1s | worker side = stdlib + numpy |
| 9 requirements | PASS | 0.3s | R1 R2 R6 PASS (R3-R5 by tests) |
| 10 dep-audit | PASS | 4.0s | no known vulnerabilities |
| 11 unit+prop+integ | PASS | 111.3s | coverage 94.9% (threshold 80%) |
| 12 security | PASS | 22.8s | security suite green |
| 13 e2e | PASS | 8.6s | e2e green x1 |
| 14 perf/soak | SKIP | 0.0s | perf from Phase 9, soak at Phase 14 |
| 15 critical-cov | PASS | 0.0s | auth.py 100%, credentials.py 100%, protocol.py 100%, ratelimit.py 100%, tls.py 100%, validation.py 100%, enrollment.py 99% |
| 16 skip-guard | PASS | 0.1s | 1465 test cases, 0 skipped (all known); 685 test functions, +86 this phase (min 60) |
| 17 phase-checks | PASS | 2.9s | P0: config ok; 4 images; state dir 0700 / files 0600; NetLog format ok / P1: cert ok; enroll ok; join code round trip; pin ok / wrong pin refused, 0 bytes sent / P2: reference 1000x1300 == tiled (100 tasks); pinned hash MATCH / P3: worker --diag ok, no secret in output / P4: 512x512 round_robin, 2 workers: output_correct, 20 attempts ok; coordinator + worker NET lines present |

- Coverage: 94.9%
- Test functions: 685 (+86 this phase); test cases run: 1465
<!-- /gate:phase-4 -->

---

## Phase 5 — Failure detection and recovery (milestone)

**Owner:** Taeen · **Branch:** `phase-05-failure-recovery`

### Built
- `failure_detector.py`: a check loop every 0.25 s applies the state machine. ACTIVE → SUSPECT
  after `suspect_after_s` without a PONG (warning only), SUSPECT → ACTIVE on the next PONG, DEAD
  after `dead_after_s`: the TCP connection is closed (a frozen worker must come back with a new
  session), in-flight attempts are `lost`, their tasks go back to READY, the scheduler is woken.
  The same loop sweeps attempt timeouts. PONGs now also record the worker's queue
  (`active_tasks`, `queued_tasks`).
- `dispatcher.py`: `sweep_timeouts` (attempt `timeout`, `timed_out` kept, `TASK_CANCEL`, requeue
  unless another copy is still in flight); `predicted_s` = queue wait + compute + 0.5 s until the
  Phase 6 estimator; late results accepted only for timed-out/lost attempts, only `ok`, only from
  the session they were sent to, only while a task still lacks a result (`late_accepted`, other
  copies cancelled), everything else `LATE ignored` without side effects; error backoff
  (`WorkerRecord.note_error`: 0.25 s, 0.5 s, … 10 s; a success resets it; `worker_cooldown`).
- `reputation.py`: per-device counters of successes and failures by kind (`timeout`,
  `disconnect`, `error`, `wrong_result`), fed at every outcome; Phase 7 turns them into rep and λ.
- `scheduler.py`: workers in a cooldown are not eligible; trusted fallback (a task with
  `max_attempts_per_task` primary/replica attempts is reserved for the local worker: one tile, never
  offered to the policy, `task_fallback_local` + `FALLBACK` once per task; without a local worker a
  single warning); local takeover when no remote worker is ACTIVE, even with `allow_local: false`.
- `scripts/local_cluster.py` (profiles, enrollment or re-keying, 0600 join files, per-worker logs,
  PID file, `--seed`, `--duration`, `--extra-args`, mock battery by default, the per-IP limit hint
  only when the default 8 is too small); `scripts/chaos.py` (`--kill/--stop/--cont NAME@T`,
  `--random-kills K --window A-B`, `--events` starts the clock at `job_started`); the four profiles
  in `configs/cluster_profiles/`.
- NET lines (R6): `TIMEOUT` (warning), `RETRY` (task requeued, next attempt number), `LATE accepted
  | ignored`, `FALLBACK`, `STATE` for ACTIVE→SUSPECT→DEAD and SUSPECT→ACTIVE.
- Phase check P5 in the gate; `cluster` test fixture; the last `asyncio.wait_for` in production
  code (local worker stop) replaced by `asyncio.timeout`, with a test that keeps it out.

### Tested
See `docs/TESTING.md` (Phase 5). Manual run on one laptop: the coordinator CLI with
`liveness.suspect_after_s=1`, `dead_after_s=2`, `job.base_tile=64` (2048×2048 image, 1056 tasks),
`local_cluster.py configs/cluster_profiles/hetero_faulty6.yaml`, and `chaos.py --events …
--stop slow-phone@1 --cont slow-phone@5`: output correct, every task done exactly once, 2 attempts
lost and 3 timed out and recovered; slow-phone went ACTIVE→SUSPECT→DEAD (connection closed),
reconnected with a new session after SIGCONT and became ACTIVE again.

### Section 12 checklist (verified for Phase 5)
- Blocking work (job build, reference, stage 3, PNG files, benchmark) runs in executors.
- One reader task per connection; writes go through the connection's lock.
- Every network read has a timeout (handshake, idle read) or belongs to a session the failure
  detector can close.
- Background tasks are tracked and cancelled on shutdown; the leak detector fixture fails any
  test that leaves a pending task.
- A result is accepted at most once (attempt status + `Job.mark_done` idempotency + late rules).
- Every attempt ends by result, timeout, loss or cancellation; the local fallback and takeover
  mean a job cannot hang while the local worker lives.
- Unknown message types are logged and ignored (a limit closes spammers); malformed frames close.
- Randomness comes from seeded `random.Random` instances (`chaos.py --seed`, worker `--seed`).
- Times are `time.monotonic()` except wall-clock and console timestamps.
- Looping waits use `wait_event`; production code never calls `asyncio.wait_for` (tested).
- The server closes every connection itself on shutdown.
- Every network action has its NET line; `check_requirements.py` passes.
- A stalled client never delays the others (`test_concurrency.py`).

### Known issues
- Predictions still use a flat 0.5 s for the network; the Phase 6 estimator replaces it, which
  also tightens timeouts on slow links.
- Reputation only counts outcomes; scheduling ignores it until Phase 7/9.
- If the trusted local worker itself is down, fallback tasks wait for its restart (it is
  restarted with backoff); a coordinator without a local worker relies on its remote workers.

<!-- gate:phase-5 -->
#### Gate run — Phase 5

**PHASE 5 GATE: PASS** — 2026-12-19T20:50:15+00:00 — branch `phase-05-failure-recovery` — Python 3.12.15

| Step | Status | Time | Notes |
|---|---|---|---|
| 1 environment | PASS | 0.6s | Python 3.12.15; tools ok; branch phase-05-failure-recovery |
| 2 compile | PASS | 0.0s | mdc, scripts, experiments, tests |
| 3 format | PASS | 0.0s | formatted |
| 4 lint | PASS | 0.0s | E,F,W,I,B,UP,S,SIM,C4,RUF,ASYNC,PL clean |
| 5 types | PASS | 0.1s | mypy clean |
| 6 sast | PASS | 0.6s | no medium/high findings |
| 7 forbidden | PASS | 0.2s | clean; 1 reviewed exemption(s) |
| 8 isolation | PASS | 0.1s | worker side = stdlib + numpy |
| 9 requirements | PASS | 0.3s | R1 R2 R6 PASS (R3-R5 by tests) |
| 10 dep-audit | PASS | 2.3s | no known vulnerabilities |
| 11 unit+prop+integ | PASS | 114.5s | coverage 94.9% (threshold 80%) |
| 12 security | PASS | 22.7s | security suite green |
| 13 e2e | PASS | 230.9s | e2e green x3 |
| 14 perf/soak | SKIP | 0.0s | perf from Phase 9, soak at Phase 14 |
| 15 critical-cov | PASS | 0.0s | auth.py 100%, credentials.py 100%, protocol.py 100%, ratelimit.py 100%, tls.py 100%, validation.py 100%, enrollment.py 100% |
| 16 skip-guard | PASS | 0.1s | 1532 test cases, 0 skipped (all known); 740 test functions, +55 this phase (min 30) |
| 17 phase-checks | PASS | 23.4s | P0: config ok; 4 images; state dir 0700 / files 0600; NetLog format ok / P1: cert ok; enroll ok; join code round trip; pin ok / wrong pin refused, 0 bytes sent / P2: reference 1000x1300 == tiled (100 tasks); pinned hash MATCH / P3: worker --diag ok, no secret in output / P4: 512x512 round_robin, 2 workers: output_correct, 20 attempts ok; coordinator + worker NET lines present / P5: kill (chaos.py) + drop workers: output_correct, 72 tasks done once each, 2 lost / 16 timed out recovered |

- Coverage: 94.9%
- Test functions: 740 (+55 this phase); test cases run: 1532
<!-- /gate:phase-5 -->

---

## Phase 6 — Network estimation and adaptive chunking (new feature A)

**Owner:** Taeen · **Branch:** `phase-06-netest-chunking`

### Built
- `netestimator.py`: per worker, RTT as an EWMA plus the minimum (first sample from the
  handshake, then every PONG); bandwidth as one EWMA of the join probe
  (`probe_bytes / max(1 ms, elapsed - rtt_min)`) and passive samples from every timely result
  (`(bytes_in + bytes_out) / max(1 ms, total - compute - queue - rtt)`, ignored under 5 ms or
  16 KiB, clamped); compression ratio per task kind and direction; snapshot.
- Probe (spec 6.4 step 6): 256 KiB of `os.urandom` sent in a background task after WELCOME;
  the worker stays PROBING until the matching ACK (echo checked, size checked) or 3 s
  (`probe_done.timed_out`); `PROBE`/`PROBE_ACK` NET lines with the measured bandwidth.
- `estimators.py`: one `Estimators` (network, reputation counters) shared by server,
  dispatcher, scheduler, failure detector and report.
- Predictions everywhere: `queue_wait + rtt + wire_bytes / bw + compute`, with the exact chunk
  geometry (one shared halo) times the observed compression ratio; also for `round_robin`,
  `local` and the fallback, so timeouts include queueing and transfer. `attempt_sent` records
  `est_rtt_s` and `est_bw_bytes_per_s`.
- `chunking.py`: `choose_chunk_tiles` (time target `target_task_s`, loss tolerance under λ,
  min/max, then the row boundary); λ is the configured default until Phase 7 estimates it.
- `fastest` policy (pulled forward from Phase 9): a chunk sized per worker, compared by
  predicted time per tile, queue load added after each decision.
- HEARTBEAT shows the estimator's RTT (`est`) and bandwidth (`bw`); `report.json` adds
  `adaptive_chunking` and per worker `avg_rtt_ms`, `bw_kbps`; `snapshot.json` adds each worker's
  network estimates. Phase check P6 in the gate.

### Tested
See `docs/TESTING.md` (Phase 6). Manual run on one laptop: the coordinator CLI with
`scheduler.policy=fastest` and `local_cluster.py configs/cluster_profiles/hetero5.yaml` on the
default 2048×2048 image: output correct; the probe measured 5.8 MB/s for `slow-phone`
(2 Mbit/s shaping, see the limitation below) and 10.7 MB/s for `mid-phone` against 130–180 MB/s
for the unshaped workers; `slow-phone` received the fewest tiles (16 of 256) and its measured
speed was the slowest. On this fast machine the default image's tiles are so cheap that every
worker earned the maximum chunk of 8; the calibrated e2e test is what shows chunk sizes
differing per worker.

### Known issues
- App-level shaping slows only the worker's sends, so the estimates of an emulated slow link are
  too high (the ordering is right); real radio links are slow both ways. The probe measures
  mainly the coordinator → worker direction (the ACK is tiny).
- The RTT of shaped workers stays near the real loopback RTT: shaping applies to results and
  probe ACKs, not to PONGs (so liveness is never affected), so `--net-delay-ms` shows up in
  bandwidth, not ping RTT.
- λ is the same default for every worker until Phase 7, so the loss term of chunking does not
  yet distinguish flaky devices. (Resolved in Phase 7.)

<!-- gate:phase-6 -->
#### Gate run — Phase 6

**PHASE 6 GATE: PASS** — 2026-12-19T21:29:53+00:00 — branch `phase-06-netest-chunking` — Python 3.12.15

| Step | Status | Time | Notes |
|---|---|---|---|
| 1 environment | PASS | 0.6s | Python 3.12.15; tools ok; branch phase-06-netest-chunking |
| 2 compile | PASS | 0.0s | mdc, scripts, experiments, tests |
| 3 format | PASS | 0.0s | formatted |
| 4 lint | PASS | 0.0s | E,F,W,I,B,UP,S,SIM,C4,RUF,ASYNC,PL clean |
| 5 types | PASS | 0.1s | mypy clean |
| 6 sast | PASS | 0.7s | no medium/high findings |
| 7 forbidden | PASS | 0.2s | clean; 1 reviewed exemption(s) |
| 8 isolation | PASS | 0.1s | worker side = stdlib + numpy |
| 9 requirements | PASS | 0.3s | R1 R2 R6 PASS (R3-R5 by tests) |
| 10 dep-audit | PASS | 0.3s | no known vulnerabilities |
| 11 unit+prop+integ | PASS | 127.3s | coverage 95.1% (threshold 80%) |
| 12 security | PASS | 23.2s | security suite green |
| 13 e2e | PASS | 76.4s | e2e green x1 |
| 14 perf/soak | SKIP | 0.0s | perf from Phase 9, soak at Phase 14 |
| 15 critical-cov | PASS | 0.0s | auth.py 100%, credentials.py 100%, protocol.py 100%, ratelimit.py 100%, tls.py 100%, validation.py 100%, enrollment.py 100% |
| 16 skip-guard | PASS | 0.1s | 1574 test cases, 0 skipped (all known); 772 test functions, +32 this phase (min 22) |
| 17 phase-checks | PASS | 22.7s | P0: config ok; 4 images; state dir 0700 / files 0600; NetLog format ok / P1: cert ok; enroll ok; join code round trip; pin ok / wrong pin refused, 0 bytes sent / P2: reference 1000x1300 == tiled (100 tasks); pinned hash MATCH / P3: worker --diag ok, no secret in output / P4: 512x512 round_robin, 2 workers: output_correct, 20 attempts ok; coordinator + worker NET lines present / P5: kill (chaos.py) + drop workers: output_correct, 72 tasks done once each, 2 lost / 28 timed out recovered / P6: hetero5 + fastest: output_correct, 6 probed, 16 attempts with estimates, tile chunk sizes [8] |

- Coverage: 95.1%
- Test functions: 772 (+32 this phase); test cases run: 1574
<!-- /gate:phase-6 -->

---

## Phase 7 — Reputation and reliability model

**Owner:** Taeen · **Branch:** `phase-07-reputation`

### Built
- `reputation.py`: Beta reputation per `worker_id` (priors 1/1, decay 0.98 per event, failure
  weights timeout 1 / disconnect 1 / error 1 / wrong_result 5, `rep = s/(s+f)`); failure rate
  `λ = −ln(1 − p)/T` from EWMAs of the failure indicator and the predicted duration (clamped,
  default until 3 attempts); `R = rep·e^(−λ·predicted_s)` (0.9999 trusted, 0 ineligible);
  `battery_eligible`; snapshot with rep, λ, s, f, counts by type and attempts.
- Hooks: every accepted result is a success and one λ sample; timeouts, lost attempts and error
  results are failures and one λ sample each; a late result accepted after its timeout is a
  success but no second sample. Records are keyed by `worker_id`, so reputation survives
  reconnects. `wrong_result` is ready for verification (Phase 10).
- `REPUTATION rep=… λ=…/s` warning (and a `reputation_low` event) once when rep crosses 0.3
  downward; re-armed after recovery.
- `attempt_sent.predicted_R`; the scheduler's worker views carry the measured `rep` and λ (so
  adaptive chunking now shrinks chunks for flaky devices); the scheduler skips workers below
  `workers.min_battery_pct` unless charging or trusted.
- `report.json` per worker `rep_final`, `lambda_final`; `snapshot.json` per worker `rep`,
  `lambda`; `build_report` takes the `Estimators` bundle. `docs/TESAR_ALIGNMENT.md` created
  (reliability model and the λ decision; the rest is filled in Phase 9). Phase check P7.

### Tested
See `docs/TESTING.md` (Phase 7). Manual run on one laptop: the coordinator CLI with
`round_robin`, `chunking.adaptive=false`, `chunking.fixed_chunk_tiles=1` on the default
2048×2048 image and `local_cluster.py configs/cluster_profiles/hetero_faulty6.yaml`: output
correct (4 timeouts, 1 lost attempt recovered); `rep_final`: dropper-phone 0.42 (λ 13/s),
flaky-phone 0.88 (λ 7.7/s, ended DEAD), all stable workers 0.98–0.99 (λ at the 1e-6 floor).
No worker crossed 0.3 in that run, so the `REPUTATION` line is shown by the tests.

### Known issues
- λ is per second of *predicted* work; with very short predicted tasks (below the 50 ms floor)
  a device that fails often gets a large λ (e.g. 13/s above). That is intended: R for any
  realistic task length is then low.
- No policy uses `rep`/R for decisions yet; `round_robin` and `fastest` ignore it by design.
  The TESAR and most-reliable policies (Phase 9) are the consumers.
- With a short job the crasher (`--crash-after-s 15`) may finish before it crashes; the
  reputation then correctly stays high.

## State of the system (handover to Phase 8)

**What runs end to end.** A TLS-pinned, HMAC-authenticated coordinator distributes a two-stage
image pipeline (blur, then Sobel, then row statistics) over enrolled workers on one LAN, verifies
the output against a local reference, and recovers from crashes, freezes, drops and slow links
(SUSPECT/DEAD, timeouts, retries, late results, local fallback). Each worker is probed for
bandwidth at join; RTT/bandwidth/compression estimates drive predictions and adaptive chunk sizes;
every device has a Beta reputation and failure rate λ, and every attempt records `predicted_R`.

**Commands that demonstrate it.**
```bash
python scripts/phase_gate.py --phase 7                       # the full gate
python -m mdc.coordinator --headless --run-job --wait-workers 6 --set scheduler.policy=fastest
python scripts/local_cluster.py configs/cluster_profiles/hetero_faulty6.yaml
python scripts/chaos.py --events runs/latest/events.jsonl --kill crasher-phone@5
```
Results: `runs/latest/report.json` (per worker `tasks_ok`, `failed`, `avg_rtt_ms`, `bw_kbps`,
`rep_final`, `lambda_final`), `events.jsonl`, `snapshot.json`, `coordinator-net.log`.

**Gate.** See the Phase 7 gate table below (all 17 steps; P0–P7 phase checks).

**Config keys Phase 8+ will use.** `energy.*` (defined, unused so far), `workers.min_battery_pct`
(already enforced by the scheduler), `scheduler.alpha`/`kappa`/policy names `tesar` and
`most_reliable` (refused until Phase 9), `verification.*` (Phase 10), `dashboard.*` (Phase 11).

**Extension points.**
- `mdc/coordinator/estimators.py` — `Estimators(netest, reputation)`; add `energy` here and
  build it in `Estimators.from_config`. Server, dispatcher, scheduler, detector and report
  already share the one instance from `Coordinator`.
- Policy interface — `mdc/coordinator/policies/base.py`: `Policy.assign(ctx) -> list[Assignment]`,
  pure logic; `SchedulingContext` (ready tasks, `WorkerView`s with speed, rtt, bw, battery, `rep`,
  `failure_rate_per_s`, queue load; `predict_s`, `transfer_s`, `wire_bytes`); register new
  policies in `policies/__init__.py` `POLICIES`. `chunking.choose_chunk_tiles` sizes chunks.
- Reliability — `Reputation.reliability(worker_id, predicted_s, trusted, eligible)` gives R;
  `record_failure(worker_id, "wrong_result")` is the verification hook.
- Report — `mdc/coordinator/metrics.py` `build_report(..., estimators)`: add a model's fields
  under `if estimators is not None`; never fill a field before its phase.
- Events and console — `EventLogger.emit(type, **fields)` (`events.jsonl`); `NetLog.local/sent/
  received/conn` with the fixed event list in `mdc/common/netlog.py` (`ENERGY`, `REPLICA`,
  `VERIFY`, `STRIKE`, `REPAIR` are already reserved).
- `attempt_sent` still lacks `predicted_energy_j` (Phase 8) and `cost` (Phase 9).

**Known issues.** As listed under Phases 5–7: app-level shaping only slows the worker's sends;
shaped workers' ping RTT stays near loopback; reputation is not yet used for decisions.

<!-- gate:phase-7 -->
#### Gate run — Phase 7

**PHASE 7 GATE: PASS** — 2026-12-20T02:59:20+00:00 — branch `phase-07-reputation` — Python 3.12.15

| Step | Status | Time | Notes |
|---|---|---|---|
| 1 environment | PASS | 6.9s | Python 3.12.15; tools ok; branch phase-07-reputation |
| 2 compile | PASS | 0.3s | mdc, scripts, experiments, tests |
| 3 format | PASS | 0.2s | formatted |
| 4 lint | PASS | 0.2s | E,F,W,I,B,UP,S,SIM,C4,RUF,ASYNC,PL clean |
| 5 types | PASS | 1.0s | mypy clean |
| 6 sast | PASS | 7.5s | no medium/high findings |
| 7 forbidden | PASS | 2.7s | clean; 1 reviewed exemption(s) |
| 8 isolation | PASS | 0.7s | worker side = stdlib + numpy |
| 9 requirements | PASS | 3.2s | R1 R2 R6 PASS (R3-R5 by tests) |
| 10 dep-audit | PASS | 3.1s | no known vulnerabilities |
| 11 unit+prop+integ | PASS | 521.1s | coverage 95.2% (threshold 80%) |
| 12 security | PASS | 101.9s | security suite green |
| 13 e2e | PASS | 126.0s | e2e green x1 |
| 14 perf/soak | SKIP | 0.0s | perf from Phase 9, soak at Phase 14 |
| 15 critical-cov | PASS | 0.1s | auth.py 100%, credentials.py 100%, protocol.py 100%, ratelimit.py 100%, tls.py 100%, validation.py 100%, enrollment.py 100% |
| 16 skip-guard | PASS | 1.0s | 1602 test cases, 0 skipped (all known); 797 test functions, +25 this phase (min 16) |
| 17 phase-checks | PASS | 49.2s | P0: config ok; 4 images; state dir 0700 / files 0600; NetLog format ok / P1: cert ok; enroll ok; join code round trip; pin ok / wrong pin refused, 0 bytes sent / P2: reference 1000x1300 == tiled (100 tasks); pinned hash MATCH / P3: worker --diag ok, no secret in output / P4: 512x512 round_robin, 2 workers: output_correct, 20 attempts ok; coordinator + worker NET lines present / P5: kill (chaos.py) + drop workers: output_correct, 72 tasks done once each, 2 lost / 28 timed out recovered / P6: hetero5 + fastest: output_correct, 6 probed, 16 attempts with estimates, tile chunk sizes [8] / P7: hetero_faulty6 + round_robin x1 tile: output_correct, rep_final fast=0.99 slow=0.98 flaky=0.95 dropper=0.62 crasher=0.99 laptop=0.99 |

- Coverage: 95.2%
- Test functions: 797 (+25 this phase); test cases run: 1602
<!-- /gate:phase-7 -->

---

## Phase 8 — Energy model and battery measurement

**Owner:** Sara · **Branch:** `phase-08-energy`

### Built
- `energy.py`: `E = p_compute·compute_s + p_tx·transfer_s` per device class (unknown class =
  phone), `capacity_j`, job budget `capacity · pct · max_job_energy_pct` (none while charging or
  for an unknown level), and `EnergyModel`: the per-attempt ledger (commit on send; settle once —
  measured times for an answered attempt, the prediction for a timeout/lost/error/cancelled one;
  a late result after a timeout is not charged twice), budgets fixed at first sight, and measured
  energy from PONG battery current (trapezoid, coordinator clock, `dt` ≤ 3 × sample interval,
  20 A / 30 V caps, charging intervals skipped; pre-job samples → `idle_baseline_w`).
- `energy` joins the `Estimators` bundle; `WorkerRecord` gains `energy_committed_j`, `budget_j`,
  `battery_start` (spec 7.1) and two announcement flags.
- Enforcement for every policy (scheduler): battery floor (unchanged rule in `eligible()`),
  budgets fixed for late joiners each round, remote workers that cannot afford the next ready
  tile dropped, every assignment re-checked against the live ledger; local takeover when no
  remote worker may take work (`no_affordable_workers`). `fastest` and `round_robin` route
  around unaffordable workers themselves (per-round headroom). The local worker is exempt.
- `worker_ineligible_battery` (once per job, re-armed after recovery) and
  `energy_budget_exhausted` (once per job) with `ENERGY` warning lines.
- `attempt_sent.predicted_energy_j`; `report.json` per worker `energy_pred_j`, `energy_meas_j`,
  `battery_start`, `budget_j`, `idle_baseline_w` and a top-level `idle_baseline_w`;
  `snapshot.json` per worker `budget_j`, `battery_start`, `energy_committed_j` plus the energy
  settings. Worker flag `--mock-charging`. Phase check P8 in the gate.

### Tested
See `docs/TESTING.md` (Phase 8): 37 new test functions (model, ledger, measurement, scheduler,
policies, report, an e2e acceptance test). Manual check on one laptop, real CLI (`fastest`,
default 2048×2048 image) with a temporary profile = `hetero5` + `low-phone` (mock 15 %) +
`plugged-phone` (mock 15 %, `--mock-charging`), fresh state dir:
- Run a (defaults): output correct, makespan 0.74 s; `low-phone` 0 attempts, one
  `worker_ineligible_battery` and one `ENERGY battery below floor … pct=15% floor=20%` line;
  `plugged-phone` 39 tiles with no budget; budgets 2430 J (90 %), 2160 J (80 %), 945 J
  (`old-phone`, 35 %), 7200 J (`laptop-b`).
- Run b (`energy.max_job_energy_pct=0.005`): output correct; `old-phone` stopped at its
  0.945 J budget (0.94 J charged) with one `energy_budget_exhausted` and its `ENERGY` line; every
  worker stayed within its budget.
- Run c (`job.blur_iterations=64`, makespan 10.8 s): measured energy 21–31 J on the discharging
  mock phones and `laptop-b` (model predictions 7–163 J: the mock's synthetic current and the
  placeholder constants disagree, as expected before Phase 12 calibration), `null` for the
  charging `plugged-phone` and the local worker (its sysfs battery reports charging),
  7.6 J idle draw measured on `low-phone`, which got no work.

### Known issues
- `idle_baseline_w` is `null` in `--run-job` runs: the job starts as soon as the last worker is
  ACTIVE, before two PONG samples exist for most workers. The unit tests cover the baseline; a
  run whose workers connect well before the job (real phones joining over minutes) records it.
- Energy constants are placeholders until the Phase 12 calibration; on one laptop the mock
  battery's synthetic current is what "measured" means.
- Pre-existing (not Phase 8): rerunning `local_cluster.py` against a running coordinator with
  an existing state dir can get a worker `REJECT auth` — the script rotates the secret of an
  already enrolled name while the coordinator re-reads `devices.json` only every 2 s (unknown ids
  trigger an immediate re-read, known ids do not). The gate is unaffected (fresh state each time).

<!-- gate:phase-8 -->
#### Gate run — Phase 8

**PHASE 8 GATE: PASS** — 2026-12-20T13:16:07+00:00 — branch `phase-08-energy` — Python 3.14.4

| Step | Status | Time | Notes |
|---|---|---|---|
| 1 environment | PASS | 1.2s | Python 3.14.4; tools ok; branch phase-08-energy |
| 2 compile | PASS | 0.1s | mdc, scripts, experiments, tests |
| 3 format | PASS | 0.1s | formatted |
| 4 lint | PASS | 0.0s | E,F,W,I,B,UP,S,SIM,C4,RUF,ASYNC,PL clean |
| 5 types | PASS | 0.2s | mypy clean |
| 6 sast | PASS | 1.5s | no medium/high findings |
| 7 forbidden | PASS | 0.5s | clean; 1 reviewed exemption(s) |
| 8 isolation | PASS | 0.1s | worker side = stdlib + numpy |
| 9 requirements | PASS | 0.5s | R1 R2 R6 PASS (R3-R5 by tests) |
| 10 dep-audit | PASS | 3.8s | no known vulnerabilities |
| 11 unit+prop+integ | PASS | 224.4s | coverage 95.3% (threshold 85%) |
| 12 security | PASS | 44.7s | security suite green |
| 13 e2e | PASS | 86.8s | e2e green x1 |
| 14 perf/soak | SKIP | 0.0s | perf from Phase 9, soak at Phase 14 |
| 15 critical-cov | PASS | 0.0s | auth.py 100%, credentials.py 100%, protocol.py 100%, ratelimit.py 100%, tls.py 100%, validation.py 100%, enrollment.py 100% |
| 16 skip-guard | PASS | 0.2s | 1648 test cases, 0 skipped (all known); 834 test functions, +37 this phase (min 16) |
| 17 phase-checks | PASS | 31.2s | P0: config ok; 4 images; state dir 0700 / files 0600; NetLog format ok / P1: cert ok; enroll ok; join code round trip; pin ok / wrong pin refused, 0 bytes sent / P2: reference 1000x1300 == tiled (100 tasks); pinned hash MATCH / P3: worker --diag ok, no secret in output / P4: 512x512 round_robin, 2 workers: output_correct, 20 attempts ok; coordinator + worker NET lines present / P5: kill (chaos.py) + drop workers: output_correct, 72 tasks done once each, 2 lost / 27 timed out recovered / P6: hetero5 + fastest: output_correct, 6 probed, 16 attempts with estimates, tile chunk sizes [8] / P7: hetero_faulty6 + round_robin x1 tile: output_correct, rep_final fast=0.99 slow=0.95 flaky=0.90 dropper=0.84 crasher=0.99 laptop=0.99 / P8: hetero5 + 15% + 15% charging, fastest: output_correct, 16 attempts with predicted_energy_j, 15% worker 0 attempts + 1 worker_ineligible_battery, model energy 0.8 J |

- Coverage: 95.3%
- Test functions: 834 (+37 this phase); test cases run: 1648
<!-- /gate:phase-8 -->

## Phase 9 — Scheduling policies: fastest, most_reliable, TESAR (+ offline MILP)

**Owner:** Sara · **Branch:** `phase-09-tesar-policies`

### Built
- `policies/most_reliable.py`: max `R(chunk, d)`, ties to the shorter prediction, then worker id;
  adaptive chunks, per-round slots and energy headroom (`RoundLedger`, shared with `tesar`).
- `policies/tesar.py` (the default): per-tile cost `α·(Ts/n)/T_loc + (1−α)·κ·(−ln max(R,1e-6))/n`,
  `T_loc` from the trusted local worker even when busy (`SchedulingContext.local_view`; mean
  benchmark without one); replicas of the same chunk in cost order until `1 − Π(1 − R_i)` reaches
  `reliability_target` or `max_replicas`, never on the primary's device, on an unaffordable device,
  or for a trusted primary. The docstring explains why `−ln R` is used and separates the paper's
  idea from this system's extensions.
- `policies/milp_offline.py`: MILP (pulp + HiGHS, pulp 3/4 shim) on a run's `snapshot.json` vs
  greedy TESAR simulated on the same predictions; CLI
  `python -m mdc.coordinator.policies.milp_offline --snapshot … --alpha …` (exit 3 without pulp).
- Wiring: `Assignment.cost`/`group_reliability`; `attempt_sent.cost` (`null` for policies
  without a cost model); `TASK_ASSIGN purpose=primary|replica` always; `REPLICA R=… < target …
  copies=…`; the scheduler drops a replica whose primary was not sent; `report.json`
  `replication`, `replicas`, `reliability_target`, `max_replicas`; one energy prediction
  `Estimators.chunk_energy_j` for dispatcher and scheduler; chunking guards non-finite estimates.
- `docs/TESAR_ALIGNMENT.md` completed except the paper sections (no PDF in `docs/paper/`).
  Phase check P9 in the gate.

### Tested
See `docs/TESTING.md` (Phase 9): 37 new test functions (`test_policies.py`, `test_perf_smoke.py`),
three earlier tests updated in place (DECISIONS.md). The gate ran on Python 3.12 (pulp 4); CI also
runs 3.11 (pulp 3). Manual check on one laptop, real CLI, fresh state dir per run:
- `hetero_faulty6`, `tesar`, default 2048×2048 image with `job.blur_iterations=64`: output
  correct in 9.76 s (speedup 3.12); 48 primary + 40 replica attempts, all 88 with a numeric
  cost (0.34–3199); 40 `REPLICA` lines; 38 copies cancelled after another copy won; 2 lost and 6
  late attempts recovered. Final rep: local 0.95, laptop-b 0.94, fast-phone 0.90, crasher-phone
  0.88, slow/dropper 0.80, flaky-phone 0.49 (λ 0.53/s). The crasher's 15 s crash did not happen
  before the job ended.
- MILP on that snapshot (60 tasks × 7 devices): α = 0 → greedy = optimum (0.001000); α = 1 →
  greedy = optimum (0.238459, makespan 0.228 s); α = 0.5 → greedy 2.652 vs optimum 0.594 (347 %
  above). Mostly an objective-scale mismatch, see Known issues.
- `hetero5`, `tesar`, `blur_iterations=16`: α = 0 → 1.91 s, 68 tiles on the local worker
  (R = 0.9999), 21 replicas; α = 1 → 1.59 s, 44 tiles on the local worker, 31 replicas; both
  output correct.

### Known issues
- The online TESAR cost and the MILP objective, both as written in the spec, weight speed
  differently (per-task queue-inclusive time / `T_loc` vs makespan / `M_ref`, about `N/2` apart).
  The MILP gap at intermediate α is therefore not purely greedy sub-optimality (DECISIONS.md,
  Phase 9). Resolved in Phase 13 with a per-task unit (`--speed-ref per_task`), to be revisited
  once the paper's objective is known.
- Initial replication burst: new workers start at rep 0.5 < 0.9, so early chunks get up to two
  replicas until reputations grow (spec rule as written; bounded by free slots and budgets).
- Paper sections of `docs/TESAR_ALIGNMENT.md` are still *to fill in* (no PDF).
- Comparing the hashes of two finished replicas (a free verification) is left to Phase 10.
- Pre-existing: the `local_cluster.py` secret-rotation race (Phase 8 known issues) still applies.
  Use a fresh state dir for manual runs.

<!-- gate:phase-9 -->
#### Gate run — Phase 9

**PHASE 9 GATE: PASS** — 2026-12-20T14:25:12+00:00 — branch `phase-09-tesar-policies` — Python 3.12.16

| Step | Status | Time | Notes |
|---|---|---|---|
| 1 environment | PASS | 1.8s | Python 3.12.16; tools ok; branch phase-09-tesar-policies |
| 2 compile | PASS | 0.3s | mdc, scripts, experiments, tests |
| 3 format | PASS | 0.0s | formatted |
| 4 lint | PASS | 0.0s | E,F,W,I,B,UP,S,SIM,C4,RUF,ASYNC,PL clean |
| 5 types | PASS | 0.2s | mypy clean |
| 6 sast | PASS | 1.6s | no medium/high findings |
| 7 forbidden | PASS | 0.6s | clean; 1 reviewed exemption(s) |
| 8 isolation | PASS | 0.1s | worker side = stdlib + numpy |
| 9 requirements | PASS | 0.7s | R1 R2 R6 PASS (R3-R5 by tests) |
| 10 dep-audit | PASS | 4.8s | no known vulnerabilities |
| 11 unit+prop+integ | PASS | 248.6s | coverage 95.4% (threshold 85%) |
| 12 security | PASS | 49.1s | security suite green |
| 13 e2e | PASS | 89.9s | e2e green x1 |
| 14 perf/soak | PASS | 2.5s | perf ok |
| 15 critical-cov | PASS | 0.0s | auth.py 100%, credentials.py 100%, protocol.py 100%, ratelimit.py 100%, tls.py 100%, validation.py 100%, enrollment.py 100% |
| 16 skip-guard | PASS | 0.2s | 1693 test cases, 0 skipped (all known); 871 test functions, +37 this phase (min 20) |
| 17 phase-checks | PASS | 39.2s | P0: config ok; 4 images; state dir 0700 / files 0600; NetLog format ok / P1: cert ok; enroll ok; join code round trip; pin ok / wrong pin refused, 0 bytes sent / P2: reference 1000x1300 == tiled (100 tasks); pinned hash MATCH / P3: worker --diag ok, no secret in output / P4: 512x512 round_robin, 2 workers: output_correct, 20 attempts ok; coordinator + worker NET lines present / P5: kill (chaos.py) + drop workers: output_correct, 72 tasks done once each, 2 lost / 29 timed out recovered / P6: hetero5 + fastest: output_correct, 6 probed, 16 attempts with estimates, tile chunk sizes [8] / P7: hetero_faulty6 + round_robin x1 tile: output_correct, rep_final fast=0.99 slow=0.95 flaky=0.80 dropper=0.83 crasher=0.99 laptop=0.99 / P8: hetero5 + 15% + 15% charging, fastest: output_correct, 16 attempts with predicted_energy_j, 15% worker 0 attempts + 1 worker_ineligible_battery, model energy 0.7 J / P9: hetero5, tesar: output_correct, 34 attempts with cost+purpose (34 costed), 18 replicas |

- Coverage: 95.4%
- Test functions: 871 (+37 this phase); test cases run: 1693
<!-- /gate:phase-9 -->

## Phase 10 — Result verification and malicious worker detection

**Owner:** Sara · **Branch:** `phase-10-verification`

### Built
- `mdc/coordinator/verifier.py` (mypy strict, 99 % line coverage): keeps transport integrity
  (Phase 1 sha256) apart from computational correctness (re-execution). Probation checks on each
  worker's first `probation_tasks` accepted results, then `p = min(1, base_prob + (1 − rep)·
  low_rep_boost)` from a seeded RNG; trusted results are never checked. Checks run on the trusted
  local worker (they wait while it is busy), otherwise on the highest-rep non-claimant; an
  untrusted disagreement goes to a trusted tiebreak; an untrusted agreement counts only under the
  collusion rule (one side trusted, or rep ≥ 0.9 with ≥ 10 `trusted_verified`). Every worker that
  returned the wrong hash gets one strike per check; 2 strikes → QUARANTINED (sticky, survives
  reconnect and restart); its in-flight attempts are requeued and its unverified results are
  invalidated with cascade (retroactive repair). Wrong tiles are replaced by the trusted result
  (`Job.replace_result`). `verification_skipped` when nobody can check.
- Optimistic execution: VERIFYING tiles satisfy dependencies; the job ends only when the output is
  final and no check is outstanding.
- Free comparisons: a cancelled or late work copy that finishes anyway is decoded and compared.
- Wiring: dispatcher (check results, `result_from_quarantined`, `work_inflight` so a check never
  blocks a requeue, one strike rule), scheduler (checks dispatched first each round), coordinator
  (job-done condition), registry `trusted_verified`, report fields `verification_enabled`,
  `verifications`, `verification_mismatches`, `verification_overhead_pct`, `tiebreaks`,
  `free_replica_matches`, `repaired_tasks`, `verifications_skipped`, `quarantined`,
  `detection_latency_s`; per worker `verified_ok`, `trusted_verified`. Console `VERIFY`, `STRIKE`,
  `REPAIR` lines; events `verify_started`, `verify_result`, `worker_strike`,
  `worker_quarantined`, `task_invalidated`, `verification_skipped`.
- Phase check P10 in the gate (`hetero_malicious6`, `base_prob=1.0`, 1-tile chunks).

### Tested
See `docs/TESTING.md` (Phase 10): 41 new test functions (`test_verifier.py`, `test_e2e_malicious.py`);
no earlier test needed changing. Manual check on one laptop, real CLI + `local_cluster.py`,
`hetero_malicious6` (bad-phone lies 30 %, sneaky-phone 10 %), `tesar`, `blur_iterations=16`,
fresh state dir per run:

| Run | Output | Makespan / speedup | Checks | Mismatches | Quarantined (latency) | Repaired | Overhead |
|---|---|---|---|---|---|---|---|
| default `base_prob` 0.05, run 1 | **incorrect**, 4 wrong tiles in final | 3.07 s / 0.79 | 22 | (pre-fix count) | none; sneaky 1 strike | — | 26.8 % |
| default `base_prob` 0.05, run 2 | correct | 2.59 s / 0.72 | 28 | 3 | sneaky-phone (1.17 s) | 37 | 24.6 % |
| `base_prob=1.0` | correct | 3.23 s / 0.66 | 47 | 4 | sneaky-phone (1.22 s), bad-phone (0.82 s) | 42 | 32.5 % |
| `verification.enabled=false` | **incorrect**, 5 wrong tiles (negative control) | 1.82 s / 2.99 | 0 | 0 | none | 0 | 0 % |
| single `--malicious-prob 1.0` worker (M6) | correct | 1.77 s / 0.70 | 2 | 2 | liar (0.23 s) | 19 | 9.6 % |

### Known issues
- With the default `base_prob` 0.05 a liar that passes its 3 probation checks by luck gains
  reputation and is then checked rarely, so wrong tiles can reach the output (run 1 above). This is
  the residual risk of sampling (SECURITY_DESIGN S.13 item 1); `base_prob=1.0` removes it at a cost.
- Speedup drops under verification on this laptop because every check runs on the local worker,
  which is also the reference for speedup.
- Pre-existing: the `local_cluster.py` secret-rotation race (Phase 8 known issues) still applies.
  Use a fresh state dir for manual runs.

<!-- gate:phase-10 -->
#### Gate run — Phase 10

**PHASE 10 GATE: PASS** — 2026-12-20T16:51:14+00:00 — branch `phase-10-verification` — Python 3.12.16

| Step | Status | Time | Notes |
|---|---|---|---|
| 1 environment | PASS | 1.9s | Python 3.12.16; tools ok; branch phase-10-verification |
| 2 compile | PASS | 0.1s | mdc, scripts, experiments, tests |
| 3 format | PASS | 0.0s | formatted |
| 4 lint | PASS | 0.0s | E,F,W,I,B,UP,S,SIM,C4,RUF,ASYNC,PL clean |
| 5 types | PASS | 0.6s | mypy clean |
| 6 sast | PASS | 1.9s | no medium/high findings |
| 7 forbidden | PASS | 0.9s | clean; 1 reviewed exemption(s) |
| 8 isolation | PASS | 0.1s | worker side = stdlib + numpy |
| 9 requirements | PASS | 0.8s | R1 R2 R6 PASS (R3-R5 by tests) |
| 10 dep-audit | PASS | 3.2s | no known vulnerabilities |
| 11 unit+prop+integ | PASS | 237.6s | coverage 95.4% (threshold 85%) |
| 12 security | PASS | 47.9s | security suite green |
| 13 e2e | PASS | 298.4s | e2e green x3 |
| 14 perf/soak | PASS | 2.4s | perf ok |
| 15 critical-cov | PASS | 0.0s | auth.py 100%, credentials.py 100%, protocol.py 100%, ratelimit.py 100%, tls.py 100%, validation.py 100%, enrollment.py 100%, verifier.py 99% |
| 16 skip-guard | PASS | 0.3s | 1734 test cases, 0 skipped (all known); 912 test functions, +41 this phase (min 22) |
| 17 phase-checks | PASS | 38.0s | P0: config ok; 4 images; state dir 0700 / files 0600; NetLog format ok / P1: cert ok; enroll ok; join code round trip; pin ok / wrong pin refused, 0 bytes sent / P2: reference 1000x1300 == tiled (100 tasks); pinned hash MATCH / P3: worker --diag ok, no secret in output / P4: 512x512 round_robin, 2 workers: output_correct, 20 attempts ok; coordinator + worker NET lines present / P5: kill (chaos.py) + drop workers: output_correct, 72 tasks done once each, 2 lost / 26 timed out recovered / P6: hetero5 + fastest: output_correct, 6 probed, 27 attempts with estimates, tile chunk sizes [8] / P7: hetero_faulty6 + round_robin x1 tile: output_correct, rep_final fast=0.99 slow=0.95 flaky=0.84 dropper=0.85 crasher=0.99 laptop=0.99 / P8: hetero5 + 15% + 15% charging, fastest: output_correct, 28 attempts with predicted_energy_j, 15% worker 0 attempts + 1 worker_ineligible_battery, model energy 1.1 J / P9: hetero5, tesar: output_correct, 47 attempts with cost+purpose (36 costed), 19 replicas / P10: hetero_malicious6, base_prob=1.0: output_correct, quarantined ['gate-w5', 'gate-w6'], 242 checks, 44 repaired |

- Coverage: 95.4%
- Test functions: 912 (+41 this phase); test cases run: 1734
<!-- /gate:phase-10 -->

## Phase 11 — Live dashboard: hand-written HTTP/WebSocket server and UI

**Owner:** Sara · **Branch:** `phase-11-dashboard`

### Built
- `mdc/dashboard/httpserver.py` (mypy strict, 100 %): our own HTTP/1.1 server on
  `asyncio.start_server` (R1). Strict parser (head/body limits, ≤ 64 headers, duplicate
  `Host`/`Content-Length`/`Cookie`/`Origin` refused, `Transfer-Encoding` 501, GET/POST/HEAD only,
  HTTP/1.0–1.1 only, path normalization), one request per connection under one timeout (408),
  router with 405 + `Allow`, security headers on every response, generic 500, `HTTP`/`REFUSE`
  lines and `http_rejected`.
- `websocket.py` (strict, 100 %): RFC 6455 handshake and frames (masked, unfragmented text,
  ≤ 64 KiB, valid UTF-8), ping every 20 s, silent peer dropped after 40 s (also when a blocked
  send holds the write lock), `WS_OPEN`/`WS_CLOSE` (1006 for a vanished peer).
- `auth.py` (strict, 100 %): admin token in `state_dir/admin_token` (0600), login limit before the
  token check, sessions + CSRF tokens, strict cookies, Host/Origin policy.
- `web.py`: every route of P11.3, strict job/control validation, static table, push hub
  (snapshot, events, state ticks; one 1000-message queue per client with `dropped` and a grid
  resync; a browser that stops reading is dropped). `backend.py`: `CoordinatorBackend` and the
  state schema, tile codes `p r d y v w i`. `__init__.py`: `Dashboard` (refuses a non-loopback
  bind without TLS).
- Coordinator: `job_status`/`display_job`, `start_dashboard_job()` (validated overrides copied
  into the live config, policy rebuilt), `send_control()` (trusted worker refused). The CLI
  starts the dashboard unless `--headless`; the banner prints the URL and the token file path.
- UI (`static/`): vanilla HTML/CSS/JS, light/dark tokens, canvas tile map, workers cards and
  table, events with filters, job drawer, result panel and downloads, toasts, demo menu in lab
  mode; no inline script or style, no external URL, DOM built without HTML sinks.
- Phase check P11 in the gate (raw-socket checks of the S.9 controls).

### Tested
See `docs/TESTING.md` (Phase 11): 152 new test functions (258 cases in the seven new files).
Manual check on one laptop: real coordinator CLI with the dashboard (`security.lab_mode=true`,
`dashboard.demo_controls=true`), `local_cluster.py hetero_faulty6 --extra-args=--allow-demo-control`,
driven by a raw-socket script acting as the browser; 2048×2048, `tesar`, α 0.5, 64 blur
iterations, verification on:

| Run | Crash fast-phone | Make laptop-b malicious (1.0) | Result | Makespan / speedup | Verified tiles | Repaired |
|---|---|---|---|---|---|---|
| 1 | at 56/256 tiles → DEAD | at 80/256 → 2 strikes → QUARANTINED | correct, 0 differing pixels | 15.87 s / 0.97 | 145 | 108 |
| 2 (after the two fixes below) | at 56/256 → DEAD | at 80/256 → QUARANTINED | correct, 0 differing pixels | 19.68 s / 0.52 | 157 | 60 |

Both runs: wrong token → 303 `/login?failed=1` + `dashboard_login_failed`; login → cookie
`HttpOnly; SameSite=Strict; Max-Age=28800`; second job start → 409; control on the local worker
→ 403 `not_controllable`; report/output/input downloads 200; logout → 401 afterwards. Against
the real dashboard: all security headers, foreign Host 400, foreign Origin 403, encoded
traversal 400, WebSocket without a session 401; token file mode 600, token in no log. The run
found two small issues, fixed before run 2: `WS_CLOSE` reported 1001 for a dropped peer (now
1006) and the 160-character cap cut the status of long `HTTP` lines (path now last).

### Known issues
- Real-browser pass (2026-12-21, Chrome 142, real coordinator + `hetero_faulty6`, lab mode): login
  (wrong token, cookie flags), theme persistence without a flash and System following the OS,
  drawer focus trap and Esc, a tesar job with fast-phone crashed and laptop-b made malicious from
  the card menus (laptop-b QUARANTINED, output correct), tile tooltip by keyboard, result panel,
  both downloads, lightbox, event filters, table view, 900 px and 390 px widths without overflow,
  logout, no console errors or CSP violations. Screenshots: `docs/images/dashboard_{light,dark}.png`.
  It found five bugs, fixed in the same pass: large HTTP responses could lose their last bytes
  (the connection was aborted before the send buffer was flushed); the card menu's two-step
  confirm closed itself; the workers panel rebuild took keyboard focus away; the event list's
  visually-hidden labels stretched the page (28 000 px with 500 events); and Esc did not close the
  drawer after a click on its text.
- Speedup varies between runs on one laptop: the demo crashes one device and turns another
  malicious mid-job, and every check runs on the local worker.
- Pre-existing: the `local_cluster.py` secret-rotation race (Phase 8 known issues) still applies.

<!-- gate:phase-11 -->
#### Gate run — Phase 11

**PHASE 11 GATE: PASS** — 2026-12-20T18:31:09+00:00 — branch `phase-11-dashboard` — Python 3.12.16

| Step | Status | Time | Notes |
|---|---|---|---|
| 1 environment | PASS | 1.6s | Python 3.12.16; tools ok; branch phase-11-dashboard |
| 2 compile | PASS | 0.1s | mdc, scripts, experiments, tests |
| 3 format | PASS | 0.0s | formatted |
| 4 lint | PASS | 0.0s | E,F,W,I,B,UP,S,SIM,C4,RUF,ASYNC,PL clean |
| 5 types | PASS | 0.2s | mypy clean |
| 6 sast | PASS | 1.9s | no medium/high findings |
| 7 forbidden | PASS | 0.6s | clean; 3 reviewed exemption(s) |
| 8 isolation | PASS | 0.1s | worker side = stdlib + numpy |
| 9 requirements | PASS | 0.8s | R1 R2 R6 PASS (R3-R5 by tests) |
| 10 dep-audit | PASS | 0.6s | no known vulnerabilities |
| 11 unit+prop+integ | PASS | 275.4s | coverage 95.7% (threshold 85%) |
| 12 security | PASS | 56.0s | security suite green |
| 13 e2e | PASS | 94.3s | e2e green x1 |
| 14 perf/soak | PASS | 2.8s | perf ok |
| 15 critical-cov | PASS | 0.0s | auth.py 100%, credentials.py 99%, protocol.py 100%, ratelimit.py 100%, tls.py 100%, validation.py 100%, enrollment.py 100%, verifier.py 99%, auth.py 100%, httpserver.py 100%, websocket.py 100% |
| 16 skip-guard | PASS | 0.3s | 1994 test cases, 0 skipped (all known); 1064 test functions, +152 this phase (min 70) |
| 17 phase-checks | PASS | 37.4s | P0: config ok; 4 images; state dir 0700 / files 0600; NetLog format ok / P1: cert ok; enroll ok; join code round trip; pin ok / wrong pin refused, 0 bytes sent / P2: reference 1000x1300 == tiled (100 tasks); pinned hash MATCH / P3: worker --diag ok, no secret in output / P4: 512x512 round_robin, 2 workers: output_correct, 20 attempts ok; coordinator + worker NET lines present / P5: kill (chaos.py) + drop workers: output_correct, 72 tasks done once each, 2 lost / 27 timed out recovered / P6: hetero5 + fastest: output_correct, 6 probed, 27 attempts with estimates, tile chunk sizes [8] / P7: hetero_faulty6 + round_robin x1 tile: output_correct, rep_final fast=0.99 slow=0.95 flaky=0.93 dropper=0.66 crasher=0.99 laptop=0.99 / P8: hetero5 + 15% + 15% charging, fastest: output_correct, 29 attempts with predicted_energy_j, 15% worker 0 attempts + 1 worker_ineligible_battery, model energy 1.2 J / P9: hetero5, tesar: output_correct, 48 attempts with cost+purpose (34 costed), 18 replicas / P10: hetero_malicious6, base_prob=1.0: output_correct, quarantined ['gate-w5', 'gate-w6'], 265 checks, 23 repaired / P11: dashboard on a free port: headers ok; 401 without session; 403 without CSRF; 403 foreign Origin; 400 foreign Host; ws refused without session, snapshot first with session |

- Coverage: 95.7%
- Test functions: 1064 (+152 this phase); test cases run: 1994
<!-- /gate:phase-11 -->

## Phase 12 — Android/Termux deployment, diagnostics and calibration

**Owner:** Sara · **Branch:** `phase-12-deployment`

### Built
- `scripts/package_worker.py` (+ `package_worker.sh` wrapper): deterministic `dist/mdc-worker.zip`
  (sorted entries, 1980-01-01 timestamps, fixed modes and compression) with worker code only
  (`mdc/common` without `config.py`, `mdc/tasks`, `mdc/worker`, `mdc/cli.py`,
  `requirements-worker.txt`, `termux_setup.sh`, generated `WORKER_README.txt`). It refuses
  credential file names, join-code values and private keys, writes `mdc-worker.zip.sha256`, and
  prints the hash and the exact laptop/phone commands. `scripts/termux_setup.sh` per spec.
- `python -m mdc.coordinator --diag` (`mdc/coordinator/diag.py`): certificate (created if
  missing) and fingerprint, LAN address and method, all addresses, advertised address, TCP/UDP port
  availability, firewall hints per OS plus WSL NAT advice, one test beacon per destination; never
  reads join codes, secrets or the dashboard token.
- Worker `--diag` extended: listens for beacons and tests a plain TCP connection also without a
  join file (fingerprint marked "not checked").
- `python -m mdc.cli calibrate-energy --runs DIR` (`mdc/calibrate.py`): exact two-variable NNLS per
  device class on the existing measured `compute_s`/`transfer_s`, ≥ 2 samples per class, skips
  trusted/charging/unmeasured workers, prints suggestions only.
- Rotation race (Phase 8 known issue) fixed: a bad MAC re-reads a changed device registry and
  checks once more.
- `docs/DEPLOYMENT_TERMUX.md` with the network troubleshooting checklist (incl. WSL) and the §8
  real-device checklist for Phase 14. Result banner text no longer repeats the icon's ✓/✗.
- Phase check P12 in the gate.

### Tested
See `docs/TESTING.md` (Phase 12): 46 new test functions (55 cases); the gate counts +48 against
the Phase 11 baseline because it includes the 2 `test_httpserver.py` tests of PR #13. Manual check
in WSL (no phone; the physical test is Phase 14), fresh state dir, coordinator on port 50110
(another coordinator was using 50010):
- `scripts/package_worker.sh` twice and the P12 check: the same SHA-256 `de4fd730…6f27a91`
  (37 files, 89 468 bytes). Served with `python -m http.server`, fetched with `curl`,
  `sha256sum -c` → `mdc-worker.zip: OK`, server stopped.
- `coordinator --diag`: certificate created now, WSL NAT address `172.27.148.67` (method route)
  with the mirrored-networking/port-forward hint, 50110 free, test beacon sent to 3 destinations.
- From the unzipped tree (`python -E -s`, nothing else on the path): worker `--diag` with the join
  file heard the pinned beacon although a second coordinator was beaconing on the LAN, TLS pin ok;
  without a join file it reported the *other* coordinator's beacon as "not checked" and a
  reachable TCP port. The unzipped worker then ran a 512×512 job: 12 tasks, `output_correct: true`.
- No secret form (hex, base64, join code, `MDC1.`, `PRIVATE KEY`) in either diag's output.
- `calibrate-energy` on the 10 existing reports (mock batteries): 47 usable samples; suggested
  phone `p_compute_w` 4.38 / `p_tx_w` 2.07 (current 2 / 1.2), laptop 3.40 / 0 with the note that
  the data cannot separate compute from transfer. These come from mock currents and only show the
  tool works; real values need phones (Phase 14).

### Known issues
- Nothing was run on a real phone (by design: Phase 14). The guide's Termux steps follow the spec
  and current Termux packaging but are unverified on hardware until then.
- The result banner text change has not been looked at in a real browser yet.
- `compute_s`/`transfer_s` cover answered attempts only, so calibrated constants lean slightly high
  for unreliable devices (DECISIONS).

<!-- gate:phase-12 -->
#### Gate run — Phase 12

**PHASE 12 GATE: PASS** — 2026-12-21T04:44:06+00:00 — branch `phase-12-deployment` — Python 3.12.16

| Step | Status | Time | Notes |
|---|---|---|---|
| 1 environment | PASS | 3.5s | Python 3.12.16; tools ok; branch phase-12-deployment |
| 2 compile | PASS | 0.1s | mdc, scripts, experiments, tests |
| 3 format | PASS | 0.1s | formatted |
| 4 lint | PASS | 0.1s | E,F,W,I,B,UP,S,SIM,C4,RUF,ASYNC,PL clean |
| 5 types | PASS | 0.5s | mypy clean |
| 6 sast | PASS | 4.1s | no medium/high findings |
| 7 forbidden | PASS | 1.1s | clean; 3 reviewed exemption(s) |
| 8 isolation | PASS | 0.3s | worker side = stdlib + numpy |
| 9 requirements | PASS | 1.5s | R1 R2 R6 PASS (R3-R5 by tests) |
| 10 dep-audit | PASS | 1.5s | no known vulnerabilities |
| 11 unit+prop+integ | PASS | 321.3s | coverage 95.7% (threshold 85%) |
| 12 security | PASS | 54.2s | security suite green |
| 13 e2e | PASS | 97.5s | e2e green x1 |
| 14 perf/soak | PASS | 2.5s | perf ok |
| 15 critical-cov | PASS | 0.0s | auth.py 100%, credentials.py 100%, protocol.py 100%, ratelimit.py 100%, tls.py 100%, validation.py 100%, enrollment.py 100%, verifier.py 99%, auth.py 100%, httpserver.py 100%, websocket.py 100% |
| 16 skip-guard | PASS | 0.3s | 2051 test cases, 0 skipped (all known); 1112 test functions, +48 this phase (min 10) |
| 17 phase-checks | PASS | 37.2s | P0: config ok; 4 images; state dir 0700 / files 0600; NetLog format ok / P1: cert ok; enroll ok; join code round trip; pin ok / wrong pin refused, 0 bytes sent / P2: reference 1000x1300 == tiled (100 tasks); pinned hash MATCH / P3: worker --diag ok, no secret in output / P4: 512x512 round_robin, 2 workers: output_correct, 20 attempts ok; coordinator + worker NET lines present / P5: kill (chaos.py) + drop workers: output_correct, 72 tasks done once each, 2 lost / 27 timed out recovered / P6: hetero5 + fastest: output_correct, 6 probed, 27 attempts with estimates, tile chunk sizes [8] / P7: hetero_faulty6 + round_robin x1 tile: output_correct, rep_final fast=0.99 slow=0.95 flaky=0.94 dropper=0.81 crasher=0.99 laptop=0.99 / P8: hetero5 + 15% + 15% charging, fastest: output_correct, 29 attempts with predicted_energy_j, 15% worker 0 attempts + 1 worker_ineligible_battery, model energy 0.9 J / P9: hetero5, tesar: output_correct, 51 attempts with cost+purpose (37 costed), 21 replicas / P10: hetero_malicious6, base_prob=1.0: output_correct, quarantined ['gate-w5', 'gate-w6'], 233 checks, 31 repaired / P11: dashboard on a free port: headers ok; 401 without session; 403 without CSRF; 403 foreign Origin; 400 foreign Host; ws refused without session, snapshot first with session / P12: worker zip 37 files, 89468 bytes, identical twice, sha256 de4fd73038610583..., no secrets |

- Coverage: 95.7%
- Test functions: 1112 (+48 this phase); test cases run: 2051
<!-- /gate:phase-12 -->

## Phase 13 — Experiment framework and plots

**Owner:** Sara · **Branch:** `phase-13-experiments`

### Built
- `experiments/run_matrix.py`: strict experiment files, every matrix point checked before anything
  starts, `cluster.<flag>` keys as worker options, one real coordinator and cluster per run with a
  fresh port and temporary state directory, seeds `42 + rep`, repetition-major order, resume,
  `results.csv` with all 11.3 metrics, the measured speed-up and `unused_attempt_s`.
- `experiments/plots.py`: 95 % t intervals (Wilson for the correct-output rate), `summary.csv`, the
  figures of E1–E5 and E7 as PNG and PDF in the dashboard's colours; for E7 it solves the MILP on
  every saved snapshot.
- `configs/experiments/` e1–e5 and e7, with measured runtimes; `docs/EXPERIMENTS.md` (hypotheses
  written before the full runs); `docs/results/` with figures, summaries and an honest reading.
- `milp_offline --speed-ref per_task`: the MILP's speed term in the online cost's unit. This settles
  the Phase 9 known issue; the spec's formula stays the default.
- Phase check P13 in the gate.

### Tested
See `docs/TESTING.md` (Phase 13): 30 new test functions. Real runs, one laptop, nothing in parallel:
- All six experiments: 245 runs, 0 failed, one `results.csv` row per run, 45 min in total. Each
  command run again skipped every run.
- Interrupted with Ctrl+C after 2 of 5 runs and resumed: 2 skipped, 3 run, 5 rows. Three further
  interrupts at other moments left no process and no temporary directory.
- Every figure looked at; overlapping labels, ticks and bars fixed.

Main results (`docs/results/README.md` has intervals and limits):
- E1: `tesar` 14.5 s, the other offloading policies 11.0–11.6 s, `local` 16.3 s.
- E2: without replication 3.0 failed attempts per job at α = 0 and 5.0 at α = 1; no measurable effect
  of α on speed-up. Replication cost 3.5 s per job without clearly fewer failures.
- E3: with 30 % drops `tesar` 5.0 s, `fastest` 5.9 s, `round_robin` 14.3 s.
- E4: 68 messages against 307; at 80 ms delay 1.41 s against 2.96 s.
- E5: correct output in 1 of 10 jobs at the default `base_prob` 0.05, in 10 of 10 at 1.0.
- E7: greedy within 1.6 % (median) of the optimum at α = 0 and 1, 5–40 % above it in between.

### Known issues
- The expected α trade-off curve did not appear clearly, and default TESAR was not faster than the
  simpler policies here. Replication of still unknown devices (reputation 0.5 < 0.9) is the likely
  cause. No default was changed; this is for the team to decide.
- `verification.base_prob = 0.05` is weak when two of six workers cheat (E5). Also a team decision.
- The laptop slowed down during the session (the same local job: 16.3 s in E1, 22.6 s in E2), so
  absolute times must not be compared between experiments.
- `wasted_work_s` is 0 in most runs because failed and cancelled attempts report no compute time
  (DECISIONS); the figures use `unused_attempt_s`.
- Emulated devices on one CPU: real speed-up needs the phones of Phase 14.

<!-- gate:phase-13 -->
#### Gate run — Phase 13

**PHASE 13 GATE: PASS** — 2026-12-21T06:27:20+00:00 — branch `phase-13-experiments` — Python 3.12.16

| Step | Status | Time | Notes |
|---|---|---|---|
| 1 environment | PASS | 2.3s | Python 3.12.16; tools ok; branch phase-13-experiments |
| 2 compile | PASS | 0.1s | mdc, scripts, experiments, tests |
| 3 format | PASS | 0.0s | formatted |
| 4 lint | PASS | 0.0s | E,F,W,I,B,UP,S,SIM,C4,RUF,ASYNC,PL clean |
| 5 types | PASS | 0.5s | mypy clean |
| 6 sast | PASS | 1.8s | no medium/high findings |
| 7 forbidden | PASS | 0.8s | clean; 3 reviewed exemption(s) |
| 8 isolation | PASS | 0.1s | worker side = stdlib + numpy |
| 9 requirements | PASS | 0.8s | R1 R2 R6 PASS (R3-R5 by tests) |
| 10 dep-audit | PASS | 4.2s | no known vulnerabilities |
| 11 unit+prop+integ | PASS | 367.6s | coverage 95.7% (threshold 85%) |
| 12 security | PASS | 77.1s | security suite green |
| 13 e2e | PASS | 102.7s | e2e green x1 |
| 14 perf/soak | PASS | 4.0s | perf ok |
| 15 critical-cov | PASS | 0.0s | auth.py 100%, credentials.py 99%, protocol.py 100%, ratelimit.py 100%, tls.py 100%, validation.py 100%, enrollment.py 100%, verifier.py 99%, auth.py 100%, httpserver.py 100%, websocket.py 100% |
| 16 skip-guard | PASS | 0.3s | 2106 test cases, 0 skipped (all known); 1142 test functions, +30 this phase (min 11) |
| 17 phase-checks | PASS | 62.6s | P0: config ok; 4 images; state dir 0700 / files 0600; NetLog format ok / P1: cert ok; enroll ok; join code round trip; pin ok / wrong pin refused, 0 bytes sent / P2: reference 1000x1300 == tiled (100 tasks); pinned hash MATCH / P3: worker --diag ok, no secret in output / P4: 512x512 round_robin, 2 workers: output_correct, 20 attempts ok; coordinator + worker NET lines present / P5: kill (chaos.py) + drop workers: output_correct, 72 tasks done once each, 2 lost / 29 timed out recovered / P6: hetero5 + fastest: output_correct, 6 probed, 27 attempts with estimates, tile chunk sizes [8] / P7: hetero_faulty6 + round_robin x1 tile: output_correct, rep_final fast=0.99 slow=0.96 flaky=0.88 dropper=0.87 crasher=0.99 laptop=0.99 / P8: hetero5 + 15% + 15% charging, fastest: output_correct, 29 attempts with predicted_energy_j, 15% worker 0 attempts + 1 worker_ineligible_battery, model energy 1.0 J / P9: hetero5, tesar: output_correct, 47 attempts with cost+purpose (35 costed), 19 replicas / P10: hetero_malicious6, base_prob=1.0: output_correct, quarantined ['gate-w5', 'gate-w6'], 258 checks, 37 repaired / P11: dashboard on a free port: headers ok; 401 without session; 403 without CSRF; 403 foreign Origin; 400 foreign Host; ws refused without session, snapshot first with session / P12: worker zip 37 files, 89468 bytes, identical twice, sha256 de4fd73038610583..., no secrets / P13: 6 dry runs, E1 with 5 policies correct, 4 figure files |

- Coverage: 95.7%
- Test functions: 1142 (+30 this phase); test cases run: 2106
<!-- /gate:phase-13 -->

---

## Phase 14 — Documentation, compliance report, demo and final manual testing

**Owner:** Sara · **Branch:** `phase-14-final` · **Status:** built; 38 of 47 manual test steps passed

### Built
- `docs/REQUIREMENTS_COMPLIANCE.md`, `docs/MANUAL_TEST_PLAN.md`, `docs/DEMO_SCRIPT.md`,
  `docs/VIVA_NOTES.md`, `docs/USAGE.md`; `README.md` rewritten; `docs/ARCHITECTURE.md` with one
  task's journey, state machines and design decisions; `SECURITY.md` and the final threat review.
- `tests/test_soak.py`, `tests/test_code_quality.py`, `tests/test_docs.py`, `scripts/check_docs.py`,
  gate check P14.
- Fixed: a job started from the dashboard kept waiting after `Coordinator.stop()`.
- Unused code removed, missing docstrings added (DECISIONS).

### Tested
- Soak, 40 rounds, twice: 50 s and 42 s, all 80 outputs correct, 8–9 crashes, 13–19 lost and
  7–12 timed-out attempts per run, memory +2 and +4 MB, nothing left over.
- README followed by hand in a clean copy with a new environment on Python 3.14: 5 workers, output
  correct.
- Pre-checks of the manual plan with emulated workers in WSL (they do not replace the session):
  M2 freeze (`SUSPECT` after 3.1 s, `DEAD` after 6.2 s, output correct), M3, M4 kill, coordinator
  restart (reconnect at the 4th attempt), revocation; M6 (3 of 3 caught, output correct); M9.
- Demo steps rehearsed through the dashboard's API; figures in `docs/DEMO_SCRIPT.md`.
- Spec section 12 checklist, read against the code:

| Point | Result |
|---|---|
| No blocking work on the event loop | Yes; only small JSON files are written directly. Loop delay under 100 ms is tested |
| One reader and one write lock per connection | Yes (`protocol.write_frame`, `websocket.WebSocket`) |
| Every network read has a timeout or can be cancelled | Yes |
| Background tasks tracked and cancelled | **Fixed in this phase** for dashboard jobs |
| A result is accepted at most once | Yes |
| The job cannot hang | Yes, 80 soak jobs |
| Unknown messages ignored, malformed frames close | Yes (fuzz tests) |
| Seeded random choices | Yes |
| Monotonic time everywhere except shown timestamps | Yes; certificate validity and enrollment dates also use wall time by nature |
| `wait_event` in loops, no `wait_for` | Yes, enforced by a test |
| Server closes every connection itself | Yes |
| A NET line for every network action | Yes (`check_requirements.py`) |
| A stalled client delays nobody | Yes (`test_concurrency.py`) |

### Manual test session
Run by Taeen; details in `docs/MANUAL_TEST_PLAN.md`.
- 2026-12-23, emulated devices on one laptop: M2 (except step 1), M3, M6, M9. M3 found that the
  coordinator did not log every frame; fixed.
- 2026-12-28, Samsung Galaxy A14 (Android 15) over home Wi-Fi: M2 step 1, M4, M5, M7, and M8 except
  step 4. M7 found two small layout faults in the dashboard; fixed.
- 2026-12-29, the same phone over a guest Wi-Fi: phone menu and home-screen button, two jobs with correct
  output. A second tap started a second worker; fixed.
- Open: M1 (second laptop), M8 step 4 (walk out of range) and a second phone, M10 (demo rehearsal).

### Known issues
- Not yet tried: two physical laptops, two real phones at once, walking out of range.
- With default settings a device that first earns trust and then cheats can get wrong results
  through (E5; seen in 1 of 6 rehearsals). `verification.base_prob` is a decision for the team.
- `tesar` can be slower than `local` in the first job, while devices are unknown.
- The paper's sections in `docs/TESAR_ALIGNMENT.md` were filled in on 2026-12-29.

- **Follow-up on 2026-12-29.** The paper's formula and ours compared on saved jobs (equally good at equal
  speed), and experiment E8 on backup copies (340 runs). No default changed: `docs/results/README.md`,
  `DECISIONS.md`.
- **Added on 2026-12-29.** A phone menu with a home-screen button (`scripts/termux_menu.sh`), and matrix
  multiplication as a second kind of job (`mdc/tasks/matmul.py`, `tests/test_matmul.py`). Not yet tried on a
  real phone: matrix jobs, and the button after its fix.

### Future work / research directions
- **Better starting values for unknown devices,** so that TESAR does not replicate nearly everything
  in the first job; and checking more often when a wrong result would do more damage.
- **Several competing offloaders** and incentives for lending a device.
- **Mobility prediction:** give less work to a device that is about to leave.
- **Learned failure prediction** from signal strength, battery and past sessions instead of one rate λ.
- **Radio-level energy measurement** instead of whole-battery current.
- **Exact re-optimization every few seconds** with the MILP on small instances, compared with the
  online rule.
- **A public landing page** for the dashboard.

### After Phase 14: trust history (29 December 2026)

- `mdc/coordinator/trust.py`: reputation, strikes and quarantine survive a restart; `mdc.cli forget`; a
  **Trust history** panel in the dashboard.
- `experiments/known_devices.py` (E9): TESAR is about a third faster with known unreliable devices, and the
  history does not help cheaters. Numbers: `docs/results/README.md`.
- Not tried on a real phone yet (manual test M6, step 4).
- After a first wrong result everything from that device is checked: 78 % instead of 58 % correct jobs after a
  restart with two cheaters. New mode `verification.check_all` / **Check every result** (E10). Faults in the
  handling of partial copies and overlapping checks corrected. Numbers: `docs/results/README.md`.

<!-- gate:phase-14 -->
#### Gate run — Phase 14

**PHASE 14 GATE: PASS** — 2026-12-28T18:01:51+00:00 — branch `manual-tests-phone` — Python 3.12.15

| Step | Status | Time | Notes |
|---|---|---|---|
| 1 environment | PASS | 0.8s | Python 3.12.15; tools ok; branch manual-tests-phone |
| 2 compile | PASS | 0.1s | mdc, scripts, experiments, tests |
| 3 format | PASS | 0.0s | formatted |
| 4 lint | PASS | 0.0s | E,F,W,I,B,UP,S,SIM,C4,RUF,ASYNC,PL clean |
| 5 types | PASS | 0.2s | mypy clean |
| 6 sast | PASS | 0.9s | no medium/high findings |
| 7 forbidden | PASS | 0.3s | clean; 3 reviewed exemption(s) |
| 8 isolation | PASS | 0.1s | worker side = stdlib + numpy |
| 9 requirements | PASS | 0.4s | R1 R2 R6 PASS (R3-R5 by tests) |
| 10 dep-audit | PASS | 6.5s | no known vulnerabilities (CVE-2026-137940 ignored, see DECISIONS.md) |
| 11 unit+prop+integ | PASS | 219.7s | coverage 95.7% (threshold 85%) |
| 12 security | PASS | 41.8s | security suite green |
| 13 e2e | PASS | 263.0s | e2e green x3 |
| 14 perf/soak | PASS | 47.8s | perf ok, soak ok |
| 15 critical-cov | PASS | 0.0s | auth.py 100%, credentials.py 99%, protocol.py 100%, ratelimit.py 100%, tls.py 100%, validation.py 100%, enrollment.py 100%, verifier.py 99%, auth.py 100%, httpserver.py 100%, websocket.py 100% |
| 16 skip-guard | PASS | 0.1s | 2129 test cases, 0 skipped (all known); 1155 test functions, +13 this phase (min 3) |
| 17 phase-checks | PASS | 72.3s | P0: config ok; 4 images; state dir 0700 / files 0600; NetLog format ok / P1: cert ok; enroll ok; join code round trip; pin ok / wrong pin refused, 0 bytes sent / P2: reference 1000x1300 == tiled (100 tasks); pinned hash MATCH / P3: worker --diag ok, no secret in output / P4: 512x512 round_robin, 2 workers: output_correct, 20 attempts ok; coordinator + worker NET lines present / P5: kill (chaos.py) + drop workers: output_correct, 72 tasks done once each, 2 lost / 29 timed out recovered / P6: hetero5 + fastest: output_correct, 6 probed, 27 attempts with estimates, tile chunk sizes [8] / P7: hetero_faulty6 + round_robin x1 tile: output_correct, rep_final fast=0.99 slow=0.92 flaky=0.88 dropper=0.42 crasher=0.99 laptop=0.99 / P8: hetero5 + 15% + 15% charging, fastest: output_correct, 29 attempts with predicted_energy_j, 15% worker 0 attempts + 1 worker_ineligible_battery, model energy 0.5 J / P9: hetero5, tesar: output_correct, 50 attempts with cost+purpose (36 costed), 20 replicas / P10: hetero_malicious6, base_prob=1.0: output_correct, quarantined ['gate-w5', 'gate-w6'], 179 checks, 30 repaired / P11: dashboard on a free port: headers ok; 401 without session; 403 without CSRF; 403 foreign Origin; 400 foreign Host; ws refused without session, snapshot first with session / P12: worker zip 37 files, 89433 bytes, identical twice, sha256 127a65ba8473ff17..., no secrets / P13: 6 dry runs, E1 with 5 policies correct, 4 figure files / P14: README quick start in a clean copy (264 files): 5 workers, output correct in 0.6 s; document references and excerpts valid |

- Coverage: 95.7%
- Test functions: 1155 (+13 this phase); test cases run: 2129
<!-- /gate:phase-14 -->
