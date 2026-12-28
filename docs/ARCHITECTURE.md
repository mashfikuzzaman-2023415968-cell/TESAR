# Architecture

How the system is put together. The wire protocol is in `docs/PROTOCOL.md`, security in `docs/SECURITY_DESIGN.md`.

## Processes

```
                        ┌──────────────────────── coordinator (laptop) ────────────────────────┐
  UDP beacon  ◄──────── │ BeaconSender ── 255.255.255.255, subnet /24 broadcast, 239.255.77.77 │
                        │                                                                       │
  worker ── TLS/TCP ──► │ Server ──► Connection (one per worker, own write lock)                │
  (phone, laptop)       │   │  handshake: CHALLENGE / HELLO / WELCOME, limits, bans             │
                        │   │  reader:  PONG ──► FailureDetector    TASK_RESULT ──► Dispatcher  │
                        │   ▼                                                                   │
                        │ Registry (WorkerRecord, state machine) ◄── FailureDetector (PINGs)    │
                        │   ▲                                                                   │
                        │ Scheduler ── Policy.assign(ctx) ──► Dispatcher ── TASK_ASSIGN ──►     │
                        │   ▲                                   │                               │
                        │ Job (DAG of tiles, rows, final) ◄─────┘   Assembler ── output.png     │
                        │                                                                       │
  local worker ◄─────── │ LocalWorker: `python -m mdc.worker --local` over loopback (trusted)   │
                        └───────────────────────────────────────────────────────────────────────┘
```

Everything runs on one asyncio event loop. Blocking work (job building, the reference image,
stage-3 assembly, PNG encoding, the benchmark) runs in threads, so the loop only does networking
and bookkeeping and never blocks for more than a few milliseconds (tested by
`tests/test_concurrency.py`, R3).

## Components (`mdc/coordinator/`)

| Module | Role |
|---|---|
| `coordinator.py` | Builds and wires every component; `start()`, `run_job()`, `stop()` in dependency order |
| `__main__.py` | CLI, banner (bind address, LAN addresses, worker command, fingerprint, policy, dashboard URL and token file path), starts the dashboard unless `--headless`, exit codes |
| `server.py` | `asyncio.start_server` with TLS; ban and connection limits right after TLS; handshake (first RTT sample); bandwidth probe; per-connection reader; live revocation |
| `registry.py` | `WorkerRecord` per enrolled `worker_id` (survives reconnects); state machine; `STATE` lines |
| `failure_detector.py` | PING keepalive (concurrent sends, each bounded by one interval), PONG bookkeeping, `HEARTBEAT` summaries with the estimates; a 0.25 s check loop for SUSPECT/DEAD, the attempt-timeout sweep and the probe timeout |
| `scheduler.py` | Event-driven loop: wakes on any change or every 0.5 s; enforces capacity and validity of every policy decision; error cooldowns, trusted fallback, local takeover; battery floor, job energy budgets and a ledger re-check of every assignment (Phase 8, for every policy) |
| `policies/` | Pure decision functions: `local`, `round_robin`, `fastest`, `most_reliable` and `tesar` (cost `α·speed + (1−α)·κ·(−ln R)` per tile, replicas below `reliability_target`; Phase 9). `milp_offline.py` is an offline CLI (pulp + HiGHS) that compares the greedy rule with the MILP optimum on a run's `snapshot.json` |
| `netestimator.py` | Per-worker RTT (EWMA + minimum) and bandwidth (probe + passive samples), per-kind compression ratios |
| `chunking.py` | Adaptive chunk size per worker: time target, loss tolerance under λ, min/max, row boundary |
| `estimators.py` | One bundle of models (network, reputation, energy) shared by server, dispatcher, scheduler, detector and report |
| `energy.py` | Energy model `E = p_compute·compute + p_tx·transfer` per device class, job budgets (`capacity·pct·max_job_energy_pct`, fixed at first sight; none while charging or for an unknown level), the per-attempt ledger (commit on send, settle once: measured if answered, prediction if failed) and measured energy from PONG battery current |
| `dispatcher.py` | Attempts: send, result checks (ownership, late rules, integrity, schema, staleness), accept, requeue, cancel, timeouts, error backoff |
| `verifier.py` | Result verification (Phase 10): probation and random spot checks, dispatch to the trusted local worker (or the best non-claimant), judging by hash, trusted tiebreak, collusion rule, strikes, quarantine, retroactive repair and taint propagation; the job waits for outstanding checks |
| `reputation.py` | Beta reputation per `worker_id` (decay, per-kind failure weights), failure rate λ = −ln(1−p)/T, task reliability R = rep·e^(−λ·t), battery eligibility |
| `job.py`, `job_builder.py` | Task DAG and its construction (Phase 2) |
| `assembler.py` | Reference in a background thread (cached in `runs/.cache/`), stage 3, comparison |
| `metrics.py` | `report.json` |
| `local_worker.py` | Ephemeral credential, supervised subprocess, restart with backoff |
| `beacon.py` | LAN address detection and UDP beacons |
| `diag.py` | `--diag` (Phase 12): certificate (created if missing), addresses, TCP/UDP port availability, firewall hints per OS (and WSL), one test beacon; runs instead of the coordinator |

## Dashboard (`mdc/dashboard/`, Phase 11)

A second listener on the same event loop, started by the coordinator CLI (not by
`Coordinator.start()`, so in-process test coordinators stay headless). It reads coordinator
state only through the `Backend` protocol, so the HTTP layer is tested against a fake.

```
 browser ── HTTP/1.1 ──► HttpServer ──► DashboardApp (routes, auth, validation)
         ◄── WebSocket ── push hub ◄─┤  every push_interval_s: Backend.state_update()
                                     └─ EventLogger.subscribe → call_soon_threadsafe → queues
                          DashboardApp ──► CoordinatorBackend ──► Coordinator
                                           start_dashboard_job(), send_control(), job DAG,
                                           registry, estimators, verifier, output_dir
```

| Module | Role |
|---|---|
| `httpserver.py` | `asyncio.start_server`; strict request parser (sizes, header count, duplicates, versions, methods, path normalization), one request per connection under one timeout, `Router`, security headers on every response, `HTTP`/`REFUSE` lines |
| `websocket.py` | RFC 6455 handshake and frame reader/writer (masked, unfragmented text only, 64 KiB), ping/pong liveness, `WS_OPEN`/`WS_CLOSE` lines |
| `auth.py` | Admin token file, login limiter, sessions and CSRF tokens, cookie attributes, Host and Origin policy |
| `headers.py` | CSP and the other security headers |
| `web.py` | `DashboardApp`: every route, job/control validation, the static table, the push hub (`PushClient` queues of at most 1000 messages) |
| `backend.py` | `Backend` protocol and `CoordinatorBackend`: state schema, tile codes, worker colours, image list, PNG/report downloads |
| `__init__.py` | `Dashboard`: wires the parts, refuses a non-loopback bind without TLS, emits `dashboard_started` |
| `static/` | Vanilla HTML/CSS/JS UI (light and dark), no external URLs, no inline script or style |

A dashboard job changes six settings of the live config in place and rebuilds the policy
(`Coordinator.start_dashboard_job`); `job_status` and `display_job` keep the last job visible
after it ends.

## Deployment and calibration (Phase 12)

| File | Role |
|---|---|
| `scripts/package_worker.py` (`.sh` wrapper) | Deterministic `dist/mdc-worker.zip`: worker code only (`mdc/common` without `config.py`, `mdc/tasks`, `mdc/worker`, `mdc/cli.py`), sorted entries, fixed timestamps and modes; refuses credential files, join codes and private keys; writes the `.sha256` and prints the phone commands |
| `scripts/termux_setup.sh` | Runs on the phone: Python, numpy, Termux:API, wake lock |
| `mdc/calibrate.py` | `cli calibrate-energy`: per device class NNLS fit of measured energy on `compute_s`/`transfer_s`; prints suggestions only |
| `mdc/worker/__main__.py` `run_diag` | Worker `--diag`: platform, battery, benchmark, beacon (pinned, or any without a join file), TLS pin check or plain TCP connect |

## Experiments (Phase 13)

| File | Role |
|---|---|
| `configs/experiments/*.yaml` | E1-E5, E7 and E8: cluster profile, base overrides, matrix, repetitions |
| `experiments/run_matrix.py` | Checks every matrix point, then runs coordinator and cluster processes one run at a time with a fresh port and temporary state directory; resumable; one `results.csv` row per run |
| `experiments/plots.py` | Means with 95 % intervals, `summary.csv`, figures as PNG and PDF; for E7 it solves the saved snapshots with `milp_offline` |

They use the system only through its command line, `scripts/local_cluster.py` and the files a run
writes, so an experiment measures the same program a user runs.

## One job, step by step

1. `run_job()` builds the job in a thread, starts the reference computation in another thread,
   writes `snapshot.json` and emits `job_started`.
2. The scheduler wakes up, collects eligible workers (ACTIVE and
   `len(inflight) < slots + prefetch`), gives each the network estimates, asks the policy
   and re-checks each assignment. `fastest` sizes a chunk per worker (`chunking.py`) and
   compares predicted time per tile. `tesar` (the default) compares the per-tile cost of speed and
   unreliability and may add replicas of a chunk on other devices. A replica is sent only if its
   primary was, and never on a device that already runs a copy.
3. The dispatcher packs the chunk input, records an `Attempt` and writes `TASK_ASSIGN` in a
   background task (a slow link never blocks scheduling).
4. Each `TASK_RESULT` passes the ownership, lateness, integrity, schema and staleness checks
   before it is stored; accepted results refine the worker's speed EWMA and wake the scheduler.
5. Each accepted result of an untrusted worker may be checked (Phase 10, `verifier.py`):
   probation for new workers, then a sample; the check runs on the trusted local worker before
   any policy work, a wrong result is replaced and its dependents recomputed, and two strikes
   quarantine the worker. When every stage-2 task is done **and no check is outstanding**,
   stage 3 runs in a thread, `output.png` is compared with the
   reference and `report.json` is written (`output_correct`, `differing_pixels`).
6. A disconnect marks the worker DEAD (LEFT after `BYE`) and requeues its in-flight attempts.
   So does silence: SUSPECT after `suspect_after_s`, DEAD (connection closed) after
   `dead_after_s`. An attempt without a result after its `timeout_s` is cancelled and requeued;
   after `max_attempts_per_task` attempts a task runs on the trusted local worker.

## One task from start to end

The life of one chunk of four tiles, from a real run (512 × 512 image, 21 December 2026). The
coordinator shows the first 8 characters of the attempt id, the worker all of them. Both processes
ran on one laptop, so their clocks agree.

| Step | Code | Console line |
|---|---|---|
| 1. The policy picks `fast-phone` | `policies/tesar.py`, `scheduler.py` | (none: no network action) |
| 2. The dispatcher packs the pixels, notes the attempt and sends it | `Dispatcher.send` | `14:14:10.461 coord → TASK_ASSIGN attempt=att_7382e380 tiles=4 bytes=68.1KB purpose=primary timeout=3.0s` |
| 3. The worker checks kind, limits and checksum, then computes in a thread | `Session._on_assign`, `TaskExecutor.run` | `14:14:10.476 worker ← TASK_ASSIGN attempt=att_7382e38099bcd4fc … bytes=68.1KB` |
| 4. The worker sends the result | `Session._run_task` | `14:14:10.508 worker → TASK_RESULT … status=ok compute=28ms bytes=21.8KB` |
| 5. The coordinator checks owner, lateness, checksum, shape; accepts | `Dispatcher.on_result` | `14:14:10.512 coord ← TASK_RESULT … total=50ms compute=28ms` |
| 6. Other copies of the same tiles are cancelled | `Dispatcher.cancel` | `coord → TASK_CANCEL task already done` |
| 7. Perhaps a second opinion from the trusted local worker | `Verifier.on_accepted` | `VERIFY match` or `VERIFY mismatch` |
| 8. When all tiles of a row are done, its statistics become a task; at the end the image is put together | `job.py`, `assembler.py` | (none) |

If something goes wrong in between: no answer in time gives `TIMEOUT` and `RETRY`; a lost connection
gives `DISCONNECT … requeue=N`, `STATE …→DEAD` and `RETRY`; a wrong result gives `STRIKE` and
`REPAIR`.

## State machines

**Worker** (`registry.py`; a transition that is not listed is refused as a programming error):

```
CONNECTING ──► PROBING ──► ACTIVE ◄──► SUSPECT          SUSPECT: no pong for 3 s
     ▲            │           │            │             DEAD:    no pong for 6 s, or connection lost
     │            └───────────┴────────────┴──► DEAD     LEFT:    said BYE
     └──────────── reconnect ─────────────────  or LEFT
any state ── two strikes ──► QUARANTINED (stays until the coordinator restarts)
```

**Task** (`job.py`):

```
PENDING ─ inputs exist ─► READY ─ sent ─► RUNNING ─ accepted ─► DONE ◄─► VERIFYING
                            ▲                │                    │
                            └── all copies failed or timed out    └─ found wrong ─► INVALIDATED ─► sent again
```

**Attempt** (`job.py`): `inflight` always ends: as ok, error, timeout, lost or cancelled. That is why a
job cannot hang: whatever happens to an attempt, its task becomes READY again or is done. The answer
of a timed-out or lost attempt may still be used if its task is open (`LATE accepted`).

## Threads and tasks

- **One event loop per process.** It owns all shared state. Between two `await`s nothing else runs,
  so most structures need no lock. The exception is writing to a socket, which has one lock per
  connection.
- **Threads** do the blocking work: compute kernels, images, certificates, the reference.
- **Every background task is kept in a variable** and cancelled and awaited at shutdown.
- **Waiting in loops uses `timeutil.wait_event`**, because `asyncio.wait_for` can swallow a
  cancellation on Python 3.11. A test forbids `wait_for` in `mdc/`.

## Three logs

| Log | For | Where |
|---|---|---|
| Console `NET` lines | People watching live (R6) | Screen and `coordinator-net.log` |
| `events.jsonl` | Dashboard, reports, experiments | Output directory of the run |
| `security.jsonl` | Who was refused, banned, revoked, quarantined | `logs/` in the state directory |

One action may appear in all three. None replaces another.

## Design decisions

Longer reasons are in `DECISIONS.md` and in spec section 4.1.

1. **Workers connect to the coordinator.** Only the laptop needs an open port, and phones offer none.
2. **Discovery is a convenience.** Where beacons are blocked, an address on the command line or in the
   join file does the same.
3. **One connection per worker** for control and data; framing keeps messages apart.
4. **Only the coordinator's clock counts,** so no synchronization is needed and a worker cannot fake
   its speed.
5. **The local worker is an ordinary worker process** that is trusted: the judge for doubtful results,
   the baseline, and the last resort.
6. **Every execution is an attempt** with its own number, so retries, copies and checks are handled
   the same way and a late answer cannot be mistaken for a new one.
7. **Only the local worker is trusted.** An enrolled device may still lie.
8. **The dashboard is a second small server** that can be switched off.
9. **Policies are pure functions** from a picture of the current state to a list of assignments,
   which makes them easy to test and to compare with the exact optimum.

## Events and console lines

Every event in `events.jsonl` that corresponds to network activity also produces a console NET
line (spec Section 10 and 6.5). This is the single place where the mapping is kept.

| `events.jsonl` type | NET line(s) | Side | Since |
|---|---|---|---|
| `coordinator_started` | `LISTEN`, `LAN_IP`, first `BEACON` per destination | coord | 4 |
| — (beacon datagrams) | `BEACON` (verbose each; normal summary every 30 s) | coord | 4 |
| `worker_auth_failed` | `AUTH_FAIL`, `REJECT` (and `REFUSE` once banned) | coord | 4 |
| — (limits, bans) | `REFUSE` (reason `limit`, `per_ip_limit`, `ban`) | coord | 4 |
| `worker_connected` | `ACCEPT`, `HELLO`, `WELCOME` | coord | 4 |
| `worker_state` | `STATE` (warning for SUSPECT, DEAD, QUARANTINED) | coord | 4 |
| `attempt_sent` | `TASK_ASSIGN` (`purpose=primary\|replica` from Phase 9; `cost` in the event); `REPLICA R=… < target …` for each replica | both | 3/4, 9 |
| `attempt_result` | `TASK_RESULT` (and `INTEGRITY_FAIL` / `INVALID` before a failed one) | both | 3/4 |
| `attempt_cancelled` | `TASK_CANCEL` | both | 3/4 |
| `attempt_late` | `LATE accepted` / `LATE ignored` | coord | 4/5 |
| `attempt_lost` | `DISCONNECT` (with `requeue=N`), `RETRY` per requeued task | coord | 4/5 |
| `worker_strike` | `STRIKE` | coord | 4 |
| — (keepalive) | `PING`, `PONG` (verbose), `HEARTBEAT` (every `heartbeat_summary_s`) | both | 3/4 |
| — (every frame) | `SEND`, `RECV` (verbose) | both | 3/4 |
| — (shutdown) | `DISCONNECT` per worker, `STOP` | coord | 4 |
| `attempt_timeout` | `TIMEOUT` (warning), `TASK_CANCEL`, `RETRY` | coord | 5 |
| `task_fallback_local` | `FALLBACK` | coord | 5 |
| `worker_cooldown` | — (the `TASK_RESULT status=error` line before it) | coord | 5 |
| `probe_done` | `PROBE`, `PROBE_ACK` (with the measured bandwidth), `STATE PROBING→ACTIVE` | both | 6 |
| `reputation_low` | `REPUTATION rep=… λ=…/s` (warning, once per downward crossing of 0.3) | coord | 7 |
| `worker_ineligible_battery` | `ENERGY battery below floor; no new tasks pct=… floor=…` (warning, once per job; again after recovery) | coord | 8 |
| `energy_budget_exhausted` | `ENERGY job energy budget exhausted; no new tasks spent=…J budget=…J` (warning, once per job) | coord | 8 |
| `verify_started` | `VERIFY started reason=probation\|random\|replica\|tiebreak producer=… tasks=N` (the check's own `TASK_ASSIGN purpose=verify\|tiebreak` precedes it) | coord | 10 |
| `verify_result` | `VERIFY match` / `VERIFY mismatch` (warning) | coord | 10 |
| `worker_strike` | `STRIKE <cause> strikes=N` (warning) | coord | 4/10 |
| `worker_quarantined` | `STATE …→QUARANTINED reason=strikes` (warning) | coord | 10 |
| `task_invalidated` | `REPAIR repaired\|quarantine tasks=N` (one line per repair) | coord | 10 |
| `verification_skipped` | `VERIFY skipped: nobody can check` (warning) | coord | 10 |
| `dashboard_started` | `LISTEN dashboard tls=on\|off` | coord | 11 |
| — (each dashboard request) | `HTTP` (verbose for 2xx/3xx, normal for 4xx/5xx), `REFUSE` for parser rejections | coord | 11 |
| — (each push socket) | `WS_OPEN`, `WS_CLOSE` (code, duration, sent, dropped) | coord | 11 |
| — (demo control) | `CONTROL` toward the worker | coord | 11 |

## Shutdown

The CLI stops the dashboard first (state ticker, every HTTP and WebSocket connection aborted,
handler tasks cancelled), then `Coordinator.stop()` stops, in order: beacons, the scheduler (flag + wake-up + cancel), the
keepalive loops, background sends, the server (every connection aborted explicitly, every
handler task cancelled and awaited: before Python 3.12 `Server.wait_closed()` does not wait for
handlers), the local worker (SIGTERM, then SIGKILL after 5 s), and finally the event and security
logs. Nothing writes after the component it depends on is gone.
