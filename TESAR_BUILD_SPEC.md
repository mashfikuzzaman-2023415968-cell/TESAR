# TESAR-Live — Complete Build Specification

**A real-world, socket-based implementation of reliability-aware compute offloading in a Mobile Device Cloud (MDC)**

Research basis: S. Saha, M. A. Habib, T. Adhikary, M. A. Razzaque, M. M. Rahman, *"Tradeoff between execution speedup and reliability for compute-intensive code offloading in mobile device cloud,"* Multimedia Systems 25, 577–589 (2019), DOI 10.1007/s00530-017-0563-8. The paper proposes **TESAR**, an optimization framework (formulated as a MILP) that selects donor devices for offloaded code by trading **execution speedup** against **reliability** (device reputation), while keeping **device energy** within a set range. This project implements that idea as a real distributed system over a real LAN/Wi-Fi network.

Project type: networking lab project for a two-person team, **Taeen** and **Sara** (Section 0.3). Repository: `https://github.com/mashfikuzzaman-2023415968-cell/TESAR` (local folder `tesar_final/`).

---

## 0. How Claude Code must use this document

You (Claude Code) are building the project described here, one phase at a time, for the developer who owns that phase (Section 0.3). This file is self-contained and is the single source of truth. Read it **completely** before writing any code, and re-read the section of the current phase before starting it.

At the start of **every** session, before touching code:
1. `git checkout main && git pull` — phases build on the merged result of the previous phase.
2. Read `.phase` (the last completed phase), `PROGRESS.md` and `DECISIONS.md`. They record what earlier phases built and every deviation from this spec; they override nothing here, but they explain the code you will find.
3. Run `python scripts/phase_gate.py --phase $(cat .phase)` once (from Phase 1 on) to confirm that `main` is green before you start. If it is not green, stop and report it to the developer; do not start a new phase on a red base.

### 0.1 Working rules (mandatory)

1. **Build strictly phase by phase** (Phase 0 → Phase 14). Do not start phase N unless `.phase` on `main` contains `N-1` (Phase 0 starts from an empty repository that contains only this spec).
2. **At the end of every phase**: run the **phase gate** (`python scripts/phase_gate.py --phase N`, defined in Section G). It runs lint, type checks, security scans, forbidden-pattern checks, the requirements-compliance check, the full regression test suite, the security test suite and coverage thresholds. A phase is **not done** until the gate prints `PHASE N GATE: PASS`. Then run the phase's manual check, update `PROGRESS.md` (what was built, what was tested, known issues, the gate table), write `N` into `.phase`, commit, push the phase branch and open a pull request exactly as described in Section 0.3. Then **stop and give the developer a short summary**: what was built, how to verify it, the gate table and the PR link. Wait until the developer has merged the PR and says "continue" before starting the next phase.
3. **The developer must be able to explain every line in a viva.** Write clear docstrings for every module, class and public function. Add comments explaining *why* (not just what) for every networking, concurrency, scheduling and math decision. Avoid clever one-liners. Prefer readable code over short code. When a phase ends, the summary to the developer lists the 3–5 most important functions of the phase with one sentence each, so they know where to look when asked.
4. **Never silently deviate from this spec.** If something in the spec is impossible, ambiguous, or clearly wrong, record it in `DECISIONS.md` (date, phase, decision, reason, alternatives) and tell the developer.
5. **Keep worker-side dependencies minimal** (Python standard library + `numpy` only), because workers run on Android phones through Termux. The coordinator (laptop) may use more libraries.
6. **No `multiprocessing` / `ProcessPoolExecutor` on the worker side.** Termux lacks a working `sem_open`, so these crash on Android. Use `ThreadPoolExecutor` (numpy releases the GIL in heavy operations).
7. **Everything must work offline** (the lab may have no internet). The dashboard must not load anything from a CDN.
8. **Determinism matters.** All compute tasks use integer arithmetic so that the same input gives byte-identical output on x86 laptops and ARM phones. This is required for result verification (Phase 10).
9. Keep a file `OBSERVATIONS.md` where real-world problems found during device testing are logged (e.g., "UDP broadcast blocked on campus WiFi", "Termux killed when screen locked"). Create it in Phase 0 with a template. These observations are research material.
10. Use Python **3.11+** (Termux ships Python 3.12 or newer; 3.11 is the minimum because the coordinator's image library Pillow has no security-fixed release for 3.10, see DECISIONS.md). Avoid features newer than 3.11 and keep the code simple: no `match` statements needed, no `TaskGroup`, no `tomllib`, and no `StreamWriter.start_tls` (the design never upgrades a plaintext connection). The development machine may run a newer Python; ruff `target-version = "py311"` and mypy `python_version = "3.11"` enforce compatibility, CI runs 3.11 and 3.12, and at milestone phases (5, 10, 14) the full suite is also run once under a real Python 3.11 interpreter (`uv python install 3.11` + a throw-away venv) and the result recorded in PROGRESS.md.
11. **Security is part of every phase, not a final step.** Section S defines the threat model and every security control. The table in S.12 says which controls belong to which phase; a phase is not complete until its controls are implemented and its security tests pass. Never weaken a security default to make a test or demo easier — add a fixture or an explicit lab-mode flag instead.
12. **Fail closed.** When validation, authentication, integrity or configuration checks fail, reject and log; never "continue anyway". Insecure modes require an explicit flag and print a loud warning on every startup.
13. **Never write a test that only checks the happy path.** Every component's tests include invalid input, boundary values and failure cases.
14. **The six lab requirements (Section 0.4) hold at every phase, not only at the end.** `scripts/check_requirements.py` (G.7) runs in every gate. In particular: no web framework or networking library may ever be added (rule 15), and every network action is logged to the console with a timestamp (rule 16).
15. **Real sockets only.** All networking is written by us on the Python standard library: `socket`, `ssl`, `asyncio` streams/datagram endpoints (which are thin wrappers around stdlib sockets). This includes the dashboard: its HTTP/1.1 and WebSocket server is hand-written on `asyncio.start_server` (Phase 11). Never add `aiohttp`, `flask`, `django`, `fastapi`, `starlette`, `tornado`, `twisted`, `websockets`, `requests`, `httpx`, `urllib3`, `zmq`, `grpc`, `socketio`, `paramiko` or any similar package, and never use `http.server`/`socketserver`/`urllib.request`/`http.client` in `mdc/`, `scripts/` or `experiments/` (the only allowed use of `http.server` is the documented one-off `python -m http.server` command for copying the worker zip to a phone, which is a shell instruction, not project code).
16. **Every network action is visible on the console.** Coordinator and worker print timestamped, human-readable network log lines (Section 6.5) through `mdc/common/netlog.py` from the phase in which the action is implemented. Adding a new message type, timeout, retry or connection path without its console log line is an incomplete change.
17. **Python 3.11 asyncio pitfalls are known; avoid them** (Section 15): never use `asyncio.wait_for` around a wait inside a loop that can be cancelled (use `mdc.common.timeutil.wait_event`); track and close every server connection yourself on shutdown (before 3.12 `Server.wait_closed()` does not wait for handlers); abort TLS transports on forced stop instead of waiting for `close_notify`.
18. **Tests are calibrated to the machine, never weakened.** If a timing-based test fails because the CPU is faster or slower than expected, calibrate the workload (e.g. from `run_benchmark()`), do not loosen an assertion, raise a timeout to hide a hang, or add retries. Never run two heavy test suites in parallel on the same machine (timing tests share the CPU).

### 0.2 Honesty note about the paper

The paper's text is not reproduced in this spec, and **no equation may be invented and attributed to the paper**. The scheduler in Phase 9 is *TESAR-based*: it implements the paper's published core idea — choose the donor device for each task by trading execution speedup against reliability (reputation), under a device energy constraint, with an exact MILP formulation and an online heuristic — and every weight and formula is configurable. If the paper's PDF is available, the developer places it at `docs/paper/saha2019_tesar.pdf` (git-ignored if its licence forbids redistribution; then keep only the notes). In Phase 9, if that file exists, Claude reads it and fills `docs/TESAR_ALIGNMENT.md` with the paper's actual symbols, equation numbers, objective and constraints, and adjusts configurable defaults (weights, normalization) to match the paper wherever the spec allows; every such adjustment is recorded in DECISIONS.md. If the file does not exist, the "to fill in" sections stay marked as such and the developer completes them by hand.

### 0.3 Team, phase ownership and Git workflow

Two developers build the project **sequentially, never at the same time**. Taeen builds Phases 0–7 (networking foundation through the reliability model). Sara then continues from the merged `main` and builds Phases 8–14 (energy, the TESAR scheduler, verification, dashboard, deployment, experiments, documentation). Each developer works with their own Claude Code session using this same spec.

| Phase | Title | Owner | Branch |
|---|---|---|---|
| 0 | Project skeleton, config, logging, quality and security tooling | Taeen | `phase-00-skeleton` |
| 1 | Wire protocol, TLS, enrollment, authentication, validation | Taeen | `phase-01-protocol-auth` |
| 2 | Compute kernels, tiling, task DAG | Taeen | `phase-02-tasks-dag` |
| 3 | Worker node, discovery, battery, fault injection | Taeen | `phase-03-worker` |
| 4 | Coordinator core — first end-to-end milestone | Taeen | `phase-04-coordinator-core` |
| 5 | Failure detection and recovery (milestone) | Taeen | `phase-05-failure-recovery` |
| 6 | Network estimation and adaptive chunking | Taeen | `phase-06-netest-chunking` |
| 7 | Reputation and reliability model | Taeen | `phase-07-reputation` |
| 8 | Energy model and battery measurement | Sara | `phase-08-energy` |
| 9 | Scheduling policies: fastest, most_reliable, TESAR, offline MILP | Sara | `phase-09-tesar-policies` |
| 10 | Result verification and malicious-worker detection (milestone) | Sara | `phase-10-verification` |
| 11 | Live dashboard: hand-written HTTP/WebSocket server and UI | Sara | `phase-11-dashboard` |
| 12 | Android/Termux deployment, diagnostics, calibration | Sara | `phase-12-deployment` |
| 13 | Experiment framework and plots | Sara | `phase-13-experiments` |
| 14 | Documentation, compliance report, demo, final manual testing | Sara | `phase-14-final` |

**Per-phase Git procedure (Claude performs steps 1–6; the developer performs step 7):**
1. `git checkout main && git pull`, then `git checkout -b <branch from the table>`.
2. Commit in small, meaningful steps while working (`phase-N: <what>`; e.g. `phase-4: server accepts and authenticates workers`). Never commit generated files that `.gitignore` excludes, secrets, join files or private keys.
3. When the gate passes: update `PROGRESS.md`, write `N` into `.phase`, final commit `phase-N: <short summary> (gate PASS)`.
4. `git push -u origin <branch>`.
5. Open a pull request into `main` (with `gh pr create` if the GitHub CLI is authenticated, otherwise print the compare URL `https://github.com/mashfikuzzaman-2023415968-cell/TESAR/compare/main...<branch>` for the developer). Title: `Phase N — <title>`. Body: what was built, the gate table, the manual check performed, known issues, and the list of new or changed files.
6. Stop and report to the developer (rule 0.1.2). **Never merge the PR yourself**, never push to `main` directly, never force-push a branch that has an open PR.
7. The repository owner (Taeen) reviews and merges the PR. Only then does the next phase start.

Credentials: never ask for, store, print or commit a GitHub token. Use the developer's existing `git`/`gh` authentication. If pushing fails for lack of authentication, stop and tell the developer how to authenticate (`gh auth login`).

Handover between owners happens at the Phase 7 → Phase 8 boundary. Phase 7's PR body and `PROGRESS.md` therefore end with a **"State of the system"** section: what runs end to end, which commands demonstrate it, the current gate table, the config keys and extension points that Phase 8+ will use (`Estimators`, the policy interface, the `report.json` builder, the event logger), and any known issues. Phase 8 begins by reading that section.

### 0.4 The six lab requirements and how this project meets them

These are hard requirements. A phase that breaks one of them fails its gate.

| # | Requirement | How TESAR-Live satisfies it | Where | Phase | Verified by |
|---|---|---|---|---|---|
| R1 | Real TCP/UDP sockets; no high-level frameworks or libraries that handle the core networking | Coordinator↔worker: TCP via stdlib `asyncio` streams + `ssl`, framed by our own protocol. Discovery: raw UDP `socket.socket(AF_INET, SOCK_DGRAM)` broadcast + multicast. Dashboard: our own HTTP/1.1 + WebSocket (RFC 6455) server on `asyncio.start_server`. Third-party packages are used only for maths, images, plots, YAML and certificate generation — none touches the network. | `common/protocol.py`, `common/tls.py`, `coordinator/server.py`, `coordinator/beacon.py`, `worker/discovery_listener.py`, `dashboard/httpserver.py`, `dashboard/websocket.py` | 1, 3, 4, 11 | `check_requirements.py` (no forbidden imports or dependencies), `test_requirements_compliance.py` |
| R2 | Works over a real network; configurable IP and port on both server and client; no hard-coded 127.0.0.1 | Coordinator binds `network.coordinator_bind` (default `0.0.0.0`) and `network.tcp_port`, both settable by `--bind HOST --port PORT` or `--set`; it auto-detects and prints its LAN IP. Worker connects to `--coordinator HOST:PORT`, or discovers the coordinator by beacon, or uses the address in its join code. Loopback is used only for the trusted local worker and the explicit `--insecure-dev` mode. | `coordinator/__main__.py`, `coordinator/beacon.py`, `worker/__main__.py` | 3, 4 | `check_requirements.py` (no literal `127.0.0.1`/`localhost` outside an allow-list), `test_requirements_compliance.py` (binds to the machine's LAN IP when one exists), two-laptop manual test (Phase 14) |
| R3 | ≥ 3–5 simultaneous clients without blocking the server | One asyncio event loop; one reader task per connection plus a per-connection write lock; compute and file I/O run in executors; bounded queues. Default limits allow 64 connections, 8 per IP. | `coordinator/server.py`, `worker/executor.py` | 4, 5 | `test_concurrency.py`: 6 workers at once complete a job; a client that stalls mid-frame does not delay the others' PING/PONG or results; the event loop never blocks > 100 ms during a job |
| R4 | A clear application-level protocol | Length-prefixed frames `MDC1 | header_len | payload_len | JSON header | binary payload`, versioned, 13 message types with per-type schemas, documented handshake. | `common/protocol.py`, `common/validation.py`, `docs/PROTOCOL.md` | 1 | protocol, fuzz and validation tests |
| R5 | At least one reliability/control mechanism | Many: heartbeats with SUSPECT/DEAD states, per-attempt timeouts, retries and reassignment, idempotent results, reconnect with exponential backoff, late-result handling, trusted local fallback, replication, SHA-256 integrity per payload, result verification and quarantine, rate limiting, connection limits, flow control by bounded queues, TLS + mutual authentication. | Phases 1, 4, 5, 9, 10 | 1–10 | e2e failure tests, soak test |
| R6 | Real-time, timestamped console logs of network activity on the server and every client | `mdc/common/netlog.py`: one-line, millisecond-timestamped `NET` log lines for connect/accept, TLS, auth, every message sent/received (summarized), heartbeats (periodic summary), timeouts, retries, reconnects, disconnects, bans and beacons, on both coordinator and worker consoles. | `common/netlog.py` + every networking module | 0 (module), 1–11 (call sites) | `test_netlog.py`, and e2e tests that capture both consoles and assert the expected lines and timestamp format |

Phase 14 writes `docs/REQUIREMENTS_COMPLIANCE.md`, the same table expanded with exact file/line references, sample console output and how to demonstrate each requirement live.

---

## 1. Project summary

A **coordinator** (laptop) runs a compute-intensive job (heavy image processing split into tiles, with a task dependency graph). Nearby **worker devices** (Android phones via Termux, other laptops) join over the local network using sockets. The coordinator decides, for every task, whether to run it locally or offload it to a worker, balancing **speedup** against **reliability** under **energy** limits.

The system is realistic about failure: workers may crash, walk out of WiFi range, become slow, run out of battery, or even return **wrong results**. The system detects all of this, recovers, and still produces a correct final output.

### 1.1 Feature list

**Core**
- Coordinator discovery via UDP broadcast + multicast, with a static-address fallback.
- Custom binary-framed application protocol over **TLS** (self-signed coordinator certificate, fingerprint pinning) with **per-device enrollment credentials** and **mutual** HMAC challenge-response authentication bound to the TLS channel.
- Compute job modelled as a DAG with partial dependencies (tile tasks → row-statistics tasks → final assembly).
- Deterministic integer image pipeline (iterated box blur + Sobel edges) with halo-based tiling, verified byte-exact against a whole-image reference.
- Worker execution on a thread pool while staying responsive to pings.

**Reliability**
- Ping/pong liveness detection with SUSPECT/DEAD states, per-task timeouts, automatic reassignment, attempt IDs, idempotent result handling, reconnection handling.
- Beta reputation system with time decay and per-failure-type weights.
- Optional task replication when predicted reliability is too low.

**New feature A — Network-aware scheduling**
- Per-worker RTT (EWMA) and bandwidth estimation (active probe at join + passive measurement from every transfer).
- Adaptive chunking: fast, stable workers get larger multi-tile chunks; slow or flaky workers get smaller ones.

**New feature B — Faulty/malicious worker detection**
- Workers can be configured to return corrupted-but-well-formed results.
- Transport integrity (SHA-256 of payload) separated from computational correctness.
- Probabilistic spot-check verification by re-execution on a trusted device, probation for new workers, tie-breaking, strikes, quarantine, and **retroactive taint propagation** through the DAG.

**Energy**
- Battery level/charging/current readings (Termux:API, Linux sysfs, or mock).
- Per-device energy model, battery floor, and per-job energy budget constraint.

**Scheduling policies (for comparison)**
- `local`, `round_robin`, `fastest`, `most_reliable`, `tesar` (the TESAR speedup–reliability trade-off as an online greedy rule with the α knob), and an optional offline MILP optimum for small instances.

**Security (Section S)**
- TLS on every worker connection, certificate pinning, mutual authentication, per-device credentials with revocation, strict schema validation of every message, decompression-bomb and resource-exhaustion limits, connection/auth rate limiting, whitelisted task kinds only (no code or pickle over the network), lab-mode gating of fault injection and demo controls, authenticated dashboard with CSRF/XSS/clickjacking protections and security headers, secret hygiene, security audit log, dependency pinning and auditing.

**Quality gates (Section G)**
- A single phase-gate command (lint, types, SAST, forbidden-pattern scan, dependency audit, unit/property/fuzz/e2e/security tests, coverage thresholds) run after every phase and in CI.

**Observability (lab requirement R6)**
- Real-time, millisecond-timestamped console network logs on the coordinator and every worker (connections, TLS, authentication, every task sent and result received, heartbeat summaries, timeouts, retries, reconnects, bans), colour-coded on terminals, with `quiet | normal | verbose` levels.
- Structured `events.jsonl` per run and a separate `security.jsonl` audit log.

**Tooling**
- Live web dashboard served by our **own HTTP/1.1 + WebSocket server** (no web framework): light and dark themes, tile grid, worker cards, KPIs, event log, guided job form, controls for live failure demos.
- Fault injection on workers (drops, crashes, slowdown, network shaping, flaky disconnects, malicious results).
- Local heterogeneous cluster launcher for laptop-only testing.
- Experiment runner + plotting scripts (mean ± 95% CI).
- Termux deployment guide and packaging script.

---

## 2. Technology choices

| Component | Choice | Reason |
|---|---|---|
| Language | Python 3.11+ | Runs on laptops and Termux |
| Networking (worker link) | stdlib `asyncio` streams (TCP) + `ssl`; our own framing (Section 6) | One event loop handles many connections and timers cleanly; asyncio streams are thin wrappers over stdlib sockets, which is what lab requirement R1 asks for |
| Networking (discovery) | stdlib `socket` (UDP, `SO_BROADCAST`, `IP_ADD_MEMBERSHIP`) wrapped in an asyncio datagram endpoint on the worker | Raw sockets, visible in the code |
| Networking (dashboard) | our own HTTP/1.1 + WebSocket server on `asyncio.start_server` (Phase 11) | No web framework (R1); also a second, very visible application-level protocol implementation |
| Worker compute | `numpy` + `ThreadPoolExecutor` | numpy works on Termux; threads avoid the `sem_open` problem |
| Coordinator extras | `Pillow` (image I/O), `PyYAML` (config), `matplotlib` (plots), `scipy` (CIs), `pulp` + `highspy` (optional offline MILP) | Laptop-only; none of them does networking |
| Tests | `pytest`, `pytest-asyncio`, `pytest-timeout`, `pytest-cov`, `hypothesis` | Standard |
| Serialization | JSON header + raw binary payload in a length-prefixed frame | Human-debuggable headers, efficient bulk data |
| Transport security | stdlib `ssl` (both sides); `cryptography` on the coordinator only, to generate the self-signed certificate | Worker stays numpy-only; Termux Python ships `ssl` |
| Join codes | `qrcode` (coordinator only, optional) to print an ASCII QR of a join code | Avoid typing long secrets on phones |
| Quality / security tooling | `ruff`, `mypy`, `bandit`, `pip-audit`, `pytest-cov`, `hypothesis`, `pip-tools`, `uv` (locking) | Phase gate (Section G) |

`requirements-worker.txt`: `numpy`
`requirements.txt` (coordinator runtime): `numpy`, `Pillow`, `PyYAML`, `matplotlib`, `scipy`, `cryptography`, `qrcode`, `pulp`, `highspy` (comment `qrcode`, `pulp`, `highspy` as optional). **No web or networking package**, ever (rule 0.1.15); `check_requirements.py` fails the gate if one appears in any requirements or lock file, or is imported anywhere in `mdc/`, `scripts/` or `experiments/`.
`requirements-dev.txt`: `-r requirements.txt` plus `pytest`, `pytest-asyncio`, `pytest-cov`, `pytest-timeout`, `hypothesis`, `ruff`, `mypy`, `types-PyYAML`, `bandit`, `pip-audit`, `pip-tools`, `uv`.
`requirements.lock` / `requirements-worker.lock`: pinned versions + hashes, generated with **uv's universal resolver** so the lock is valid on every supported Python (a plain `pip-compile` resolves only for the running interpreter and would pin packages that dropped 3.11 or omit 3.11-only dependencies):
`uv pip compile --universal --python-version 3.11 --generate-hashes requirements.txt -o requirements.lock` (same for the worker file). Put this exact command at the top of each lock file as a comment and in DECISIONS.md. Installation instructions in README use `pip install --require-hashes -r requirements.lock`. If the machine is offline when locking, document it in DECISIONS.md and lock later.

Notes the implementation must respect:
- `pulp` ≥ 4 no longer bundles the CBC solver; `highspy` (HiGHS) provides the solver. `pulp` 3 and 4 also differ in API (`LpVariable(...)` vs `problem.add_variable(...)`, int status vs a stats object). `milp_offline.py` imports pulp as `Any` and uses a small compatibility layer covering both, and tests run whichever version is installed.
- `cryptography` is imported only by `coordinator/certs.py` (and `mdc/cli.py` through it). Worker-side modules (`mdc/worker`, `mdc/tasks`, worker-side `mdc/common`) import only the standard library and numpy (`check_worker_isolation.py`).

---

## 3. Repository layout (create exactly this structure)

The repository root is the `tesar_final/` folder (GitHub repository `TESAR`). Files appear in the phase noted in brackets; Phase 0 creates every directory and a docstring-only placeholder for every module so imports and the gate work from the start.

```
TESAR/                                  (local folder: tesar_final/)
├── TESAR_BUILD_SPEC.md                 # this file (excluded from scans, never edited by phases)
├── README.md                           # [0] stub → [14] full
├── LICENSE                             # [0] MIT
├── PROGRESS.md                         # [0] one section per phase + gate tables
├── DECISIONS.md                        # [0] every deviation / suppression
├── OBSERVATIONS.md                     # [0] template → real-world findings
├── SECURITY.md                         # [0] stub → [14] residual risks, reporting
├── .phase                              # last completed phase number (CI uses it)
├── .gitignore
├── requirements.txt                    # coordinator runtime (no web/network packages)
├── requirements-worker.txt             # numpy only
├── requirements-dev.txt
├── requirements.lock                   # uv universal lock with hashes
├── requirements-worker.lock
├── pyproject.toml                      # metadata + pytest/ruff/mypy/coverage/bandit config
├── .pre-commit-config.yaml             # ruff, ruff-format, forbidden scan, requirements check
├── .github/workflows/ci.yml            # full gate on push / PR (3.11 and 3.12)
├── configs/
│   ├── default.yaml                    # [0] full default config (Section 5)
│   ├── cluster_profiles/               # [5]
│   │   ├── homogeneous4.yaml
│   │   ├── hetero5.yaml
│   │   ├── hetero_faulty6.yaml
│   │   └── hetero_malicious6.yaml      # [10] uses --malicious-prob
│   └── experiments/                    # [13]
│       ├── e1_baselines.yaml
│       ├── e2_alpha_sweep.yaml
│       ├── e3_failure_sweep.yaml
│       ├── e4_chunking.yaml
│       ├── e5_malicious.yaml
│       └── e7_milp_small.yaml
├── mdc/
│   ├── __init__.py                     # __version__ = "0.1.0"
│   ├── cli.py                          # [1–2,12] enroll/revoke/rotate/list/fingerprint, reference, compare, bench, calibrate-energy
│   ├── calibrate.py                    # [12] energy least-squares fit used by `cli calibrate-energy`
│   ├── common/
│   │   ├── __init__.py
│   │   ├── protocol.py                 # [1] framing, message types, errors, array packing
│   │   ├── auth.py                     # [1] mutual HMAC challenge-response, channel binding
│   │   ├── tls.py                      # [1] client/server SSL contexts, fingerprint pinning
│   │   ├── validation.py               # [1] strict schemas for every message + param ranges
│   │   ├── credentials.py              # [1] join-code encode/decode, join-file handling
│   │   ├── ratelimit.py                # [4] token buckets, per-IP failure tracking (bounded LRU)
│   │   ├── redact.py                   # [1] secret redaction for logs/config dumps
│   │   ├── safe_names.py               # [1] name/id validation, control-char stripping
│   │   ├── statedir.py                 # [0] secure 0700 dirs, atomic 0600 files, permission checks
│   │   ├── config.py                   # [0] YAML loading, dataclasses, validation (coordinator-only: imports yaml)
│   │   ├── logging_setup.py            # [0] console + rotating file logging, redaction factory
│   │   ├── netlog.py                   # [0] console network-activity logger (Section 6.5, R6)
│   │   ├── events.py                   # [0] structured JSONL event logger + subscribers
│   │   ├── ewma.py                     # [0] EWMA helper
│   │   ├── ids.py                      # [0] secrets-based id generation
│   │   └── timeutil.py                 # [0] monotonic helpers, cancellation-safe wait_event
│   ├── tasks/                          # [2] numpy + stdlib only (runs on phones)
│   │   ├── __init__.py
│   │   ├── errors.py                   # TaskError, TaskTimeLimitError, check_deadline
│   │   ├── base.py                     # TASK_KINDS registry, TaskLimits, cost model
│   │   ├── image_pipeline.py           # integer blur + sobel, valid convolution, reference
│   │   ├── tiling.py                   # grid, halo extraction, chunk rectangles, assembly
│   │   ├── row_stats.py                # stage-2 task: histogram + edge density
│   │   ├── synthetic.py                # SHA-256 hash-chain CPU task
│   │   └── benchmark.py                # standard benchmark → bench_ms_per_unit
│   ├── worker/                         # [3] numpy + stdlib only
│   │   ├── __init__.py
│   │   ├── __main__.py                 # `python -m mdc.worker` (CLI, safety checks, --diag)
│   │   ├── worker.py                   # connection loop, handshake, message handling
│   │   ├── executor.py                 # bounded queue + ThreadPoolExecutor execution
│   │   ├── battery.py                  # termux / sysfs / mock providers
│   │   ├── faults.py                   # lab-mode fault injection, corruption, collusion key
│   │   ├── shaper.py                   # app-level network shaping
│   │   └── discovery_listener.py       # UDP beacon listener (broadcast + multicast)
│   ├── coordinator/
│   │   ├── __init__.py
│   │   ├── __main__.py                 # [4] `python -m mdc.coordinator` (+ --diag [12])
│   │   ├── coordinator.py              # [4] top-level orchestration, start/stop, run_job
│   │   ├── server.py                   # [4] TLS accept, limits, handshake, per-connection reader
│   │   ├── beacon.py                   # [1: detect_lan_ip] [4] UDP broadcast/multicast beacons
│   │   ├── certs.py                    # [1] self-signed ECDSA cert + fingerprint
│   │   ├── enrollment.py               # [1] device registry (enroll/revoke/rotate/list), live reload
│   │   ├── security_log.py             # [1] security audit log (security.jsonl), event whitelist
│   │   ├── registry.py                 # [4] WorkerRecord, state machine
│   │   ├── local_worker.py             # [4] trusted local worker subprocess
│   │   ├── job.py                      # [2] Job, TaskNode, Attempt, DAG, invalidation, epochs
│   │   ├── job_builder.py              # [2] image/synthetic jobs, image I/O, execute_inprocess
│   │   ├── dispatcher.py               # [4] send tasks, receive results, timeouts, late results
│   │   ├── scheduler.py                # [4] event-driven scheduling loop, eligibility, fallback
│   │   ├── assembler.py                # [4] output assembly, reference comparison
│   │   ├── metrics.py                  # [4] report.json / snapshot.json builders
│   │   ├── failure_detector.py         # [5] ping loop, SUSPECT/DEAD, attempt timeouts
│   │   ├── netestimator.py             # [6] RTT + bandwidth estimation, probes
│   │   ├── chunking.py                 # [6] adaptive chunk sizing
│   │   ├── estimators.py               # [6–8] Estimators bundle (netest, reputation, energy)
│   │   ├── reputation.py               # [7] Beta reputation + failure rate λ
│   │   ├── energy.py                   # [8] energy model, budgets, ledger, measured energy
│   │   ├── verifier.py                 # [10] spot checks, tie-break, collusion rule, quarantine, taint
│   │   ├── diag.py                     # [12] coordinator --diag
│   │   └── policies/
│   │       ├── __init__.py             # [4] policy registry + make_policy
│   │       ├── base.py                 # [4] SchedulingContext, Assignment, Policy, prediction helpers
│   │       ├── local_only.py           # [4]
│   │       ├── round_robin.py          # [4]
│   │       ├── fastest.py              # [6]
│   │       ├── most_reliable.py        # [9]
│   │       ├── tesar.py                # [9] the TESAR policy
│   │       └── milp_offline.py         # [9] offline MILP (PuLP + HiGHS), CLI
│   └── dashboard/                      # [11]
│       ├── __init__.py
│       ├── httpserver.py               # hand-written HTTP/1.1 server: parser, router, responses
│       ├── websocket.py                # hand-written RFC 6455 WebSocket (handshake + frames)
│       ├── web.py                      # routes, JSON API, static files, websocket push loop
│       ├── auth.py                     # admin token login, sessions, CSRF, origin/host checks
│       ├── headers.py                  # security headers
│       ├── backend.py                  # Backend protocol + coordinator implementation
│       └── static/
│           ├── index.html              # dashboard shell
│           ├── login.html              # login page (plain form, no JS required)
│           ├── tokens.css              # design tokens: colours, spacing, type (light + dark)
│           ├── style.css               # components and layout
│           ├── theme.js                # applies the saved theme before first paint
│           ├── app.js                  # dashboard logic (vanilla JS, no libraries)
│           └── favicon.svg
├── scripts/
│   ├── phase_gate.py                   # [0] THE gate (Section G)
│   ├── check_forbidden.py              # [0] forbidden-pattern scanner (G.4)
│   ├── check_worker_isolation.py       # [0] worker side imports stdlib + numpy only
│   ├── check_requirements.py           # [0] lab requirements R1/R2/R6 static checks (G.7)
│   ├── make_test_images.py             # [0] deterministic test images
│   ├── local_cluster.py                # [5] launch N local workers from a profile
│   ├── chaos.py                        # [5] kill/stop/continue workers during a run
│   ├── package_worker.py               # [12] deterministic worker zip + secret scan
│   ├── package_worker.sh               # [12] thin wrapper around package_worker.py
│   └── termux_setup.sh                 # [12] run inside Termux
├── experiments/                        # [13]
│   ├── run_matrix.py
│   └── plots.py
├── docs/
│   ├── ARCHITECTURE.md                 # [4] → [14]
│   ├── PROTOCOL.md                     # [1] (+ dashboard HTTP/WS API in [11])
│   ├── SECURITY_DESIGN.md              # [1] → updated every phase
│   ├── TESTING.md                      # [0] → updated every phase
│   ├── TESAR_ALIGNMENT.md              # [9]
│   ├── DEPLOYMENT_TERMUX.md            # [12]
│   ├── EXPERIMENTS.md                  # [13]
│   ├── DEMO_SCRIPT.md                  # [14]
│   ├── REQUIREMENTS_COMPLIANCE.md      # [14] R1–R6 evidence
│   ├── MANUAL_TEST_PLAN.md             # [14] final manual test session
│   ├── VIVA_NOTES.md                   # [14] likely questions + where the answer is in the code
│   ├── paper/                          # optional: the paper PDF (Section 0.2)
│   ├── images/                         # [14] screenshots (light + dark)
│   └── results/                        # [13] committed figures + summary CSVs
├── data/images/                        # [0] generated test images (git-ignored except .gitkeep)
├── runs/                               # outputs (git-ignored)
└── tests/
    ├── __init__.py
    ├── conftest.py                     # fixtures (G.1)
    ├── gate_baseline.json              # [0] committed skip/regression baseline (G.2 step 16)
    ├── helpers/
    │   ├── __init__.py
    │   ├── memory.py                   # [1] peak_extra_bytes (tracemalloc against a reset baseline)
    │   ├── messages.py                 # [1] valid example header for every message type
    │   ├── handshake.py                # [1] scripted handshakes for auth tests
    │   ├── stub_coordinator.py         # [3] TLS coordinator stub driving a real worker
    │   ├── worker_harness.py           # [3] in-process worker for integration tests
    │   ├── raw_worker.py               # [4] hand-rolled hostile client for server tests
    │   ├── procs.py                    # [4] subprocess start/kill helpers (process groups)
    │   ├── netlog_capture.py           # [0] parse + assert console NET lines from captured output
    │   ├── http_client.py              # [11] tiny raw-socket HTTP/WS client for dashboard tests
    │   └── dashboard.py                # [11] fake Backend + logged-in session helper
    ├── property/
    │   ├── __init__.py
    │   ├── test_fuzz_protocol.py       # [1]
    │   ├── test_fuzz_validation.py     # [1]
    │   ├── test_prop_tiling.py         # [2]
    │   └── test_fuzz_http.py           # [11] random bytes into the HTTP parser / WS frame decoder
    ├── security/                       # every test here has pytestmark = pytest.mark.security
    │   ├── __init__.py
    │   ├── test_sec_static.py          # [0] forbidden scan + bandit + requirements check as tests
    │   ├── test_sec_config.py          # [0] insecure combos, state-dir permissions
    │   ├── test_sec_tls.py             # [1]
    │   ├── test_sec_auth.py            # [1, 4]
    │   ├── test_sec_enrollment.py      # [1]
    │   ├── test_sec_validation.py      # [1]
    │   ├── test_sec_secrets.py         # [1]
    │   ├── test_sec_kernels.py         # [2] hostile task params, deadlines
    │   ├── test_sec_worker_safety.py   # [3]
    │   ├── test_sec_resource_limits.py # [4]
    │   ├── test_sec_ratelimit.py       # [4]
    │   ├── test_sec_http.py            # [11] HTTP parser hardening (limits, smuggling, slowloris)
    │   └── test_sec_dashboard.py       # [11] auth, CSRF, origin/host, headers, traversal
    ├── test_common.py                  # [0] ewma, ids, events, timeutil, statedir, logging
    ├── test_config.py                  # [0]
    ├── test_netlog.py                  # [0] format, levels, colour, throttling, redaction
    ├── test_requirements_compliance.py # [0 → 11] R1–R6 checks (grows each phase)
    ├── test_protocol.py                # [1]
    ├── test_auth.py                    # [1]
    ├── test_image_pipeline.py          # [2]
    ├── test_tiling.py                  # [2]
    ├── test_synthetic.py               # [2]
    ├── test_tasks.py                   # [2] registry, row_stats, cost model, benchmark
    ├── test_dag.py                     # [2]
    ├── test_cli.py                     # [2]
    ├── test_worker_units.py            # [3] battery, faults, shaper, CLI parsing
    ├── test_worker_integration.py      # [3] worker against the stub coordinator
    ├── test_coordinator_units.py       # [4]
    ├── test_coordinator_integration.py # [4] in-process coordinator + workers over TLS loopback
    ├── test_concurrency.py             # [4] R3: many clients, stalled client, loop never blocks
    ├── test_e2e_basic.py               # [4]
    ├── test_failure_detection.py       # [5]
    ├── test_cluster_tools.py           # [5] local_cluster.py, chaos.py
    ├── test_e2e_failures.py            # [5]
    ├── test_netestimator.py            # [6]
    ├── test_netest_integration.py      # [6]
    ├── test_chunking.py                # [6]
    ├── test_e2e_chunking.py            # [6] chunk sizes differ per worker (real processes)
    ├── test_reputation.py              # [7]
    ├── test_energy.py                  # [8]
    ├── test_policies.py                # [9]
    ├── test_perf_smoke.py              # [9]
    ├── test_verifier.py                # [10]
    ├── test_e2e_malicious.py           # [10]
    ├── test_httpserver.py              # [11] parser, router, responses, keep-alive off
    ├── test_websocket.py               # [11] RFC 6455 vectors, masking, close, ping/pong
    ├── test_dashboard.py               # [11] API state, job start, push loop, real coordinator
    ├── test_ui_static.py               # [11] HTML/CSS/JS static checks, WCAG contrast of tokens
    ├── test_deployment.py              # [12] worker zip, diag, calibration
    ├── test_experiments.py             # [13]
    ├── test_code_quality.py            # [14] docstrings everywhere, public functions typed
    └── test_soak.py                    # [14]
```

`.gitignore` covers: `runs/`, `dist/`, `__pycache__/`, `*.pyc`, `.venv/`, `.coverage`, `.pytest_cache/`, `.mypy_cache/`, `.ruff_cache/`, `.hypothesis/`, `*.egg-info/`, `data/images/*` (except `.gitkeep`), `*.join`, `*.pem`, `*.key`, `tests/fixtures/`, `docs/paper/*.pdf` (unless the developer decides otherwise), `.env`.

## 4. Architecture overview

```
                 ┌───────────────────────── Coordinator (laptop) ─────────────────────────┐
 Browser ◄─ws──► │ Dashboard: own HTTP/1.1 + WebSocket server (stdlib asyncio, :8080)     │
                 │      ▲ events + state                                                  │
                 │ Job (DAG) ◄──► Scheduler ──► Policy (local/rr/fastest/reliable/tesar)  │
                 │      ▲             │  uses: Estimators = NetEstimator + Reputation     │
                 │      │             ▼        + Energy; Chunking; Registry              │
                 │ Assembler ◄── Dispatcher ──► Verifier (spot checks, quarantine, taint) │
                 │                   ▲   FailureDetector (ping/pong, timeouts)            │
                 │ TCP server :50010 ┘   UDP beacon → :50000 (broadcast + multicast)      │
                 │ NetLog → console (timestamped NET lines)   events.jsonl, security.jsonl│
                 └──────────────▲─────────────────────────────────────────────────────────┘
                                │ TLS/TCP (worker-initiated, pinned cert, mutual auth)
          ┌─────────────────────┼─────────────────────┬────────────────────────┐
     Local worker (trusted)   Phone A (Termux)      Phone B (Termux)       Laptop C
     subprocess, 127.0.0.1    numpy + threads       battery via termux-api  sysfs battery
     (each worker prints its own timestamped NET console log)
```

Mapping to the paper's vocabulary (use it in docs and the viva): the coordinator is the **offloader** (the device that owns the compute-intensive application); workers are **donor devices** of the mobile device cloud; a tile or chunk is an offloaded **code partition**; a policy decision is the **donor selection**; `rep` is the donor's **reputation**; `R` is its **reliability** for a task; the energy budget is the paper's **energy range** constraint.

### 4.1 Key design decisions (explain these in ARCHITECTURE.md)

1. **Workers connect to the coordinator, not the other way round.** Only the laptop needs an open inbound port. Phones behind restrictive networks can usually make outbound connections. This also simplifies NAT/hotspot setups.
2. **Discovery is a convenience, not a requirement.** The coordinator broadcasts beacons; workers that hear one connect automatically. If broadcast/multicast is blocked (common on university Wi-Fi), workers use `--coordinator HOST:PORT`, or the address stored in their join code.
3. **One persistent TCP connection per worker** carries control messages (ping/pong, control) and data (tasks/results). Messages are framed, so they never get mixed. Writes are serialized with an `asyncio.Lock` per connection.
4. **The coordinator owns all clocks.** RTT and transfer times are measured using the coordinator's monotonic clock only. It remembers when it sent each PING (by `seq`) and PROBE and times them itself; echoed timestamps are only checked for equality, never trusted (a dishonest worker could fake them to look fast). No clock synchronization is needed.
5. **The local worker is a real subprocess** connected over loopback, using the same code path as remote workers. It is marked `trusted=True` and acts as the ground truth for verification, the `local` baseline and the last-resort fallback.
6. **Every task execution is an Attempt** with a unique `attempt_id`. A task can have several attempts (retry, replica, verification, tiebreak). The first *accepted* result wins; late or duplicate results are handled by explicit rules (Phase 5) and logged.
7. **Security boundary:** the coordinator trusts only the local worker. Every remote worker is a potentially compromised device (it holds valid credentials but may lie), and every network peer is a potential attacker. Workers, in turn, trust only a coordinator that presents the pinned certificate **and** proves knowledge of their device secret. See Section S.
8. **Three logs, three audiences.** The console NET log (Section 6.5) is for humans watching live (lab requirement R6); `events.jsonl` is the machine-readable record of a run used by the dashboard, reports and experiments; `security.jsonl` is the audit trail. One action may write to all three; they never replace each other.
9. **The dashboard is just another socket server.** It runs on the coordinator's event loop with its own hand-written HTTP/1.1 and WebSocket implementation, talks to the coordinator only through a small `Backend` interface, and can be switched off (`--headless`) without changing anything else.
10. **Policies are pure functions of a snapshot** (`SchedulingContext` → list of `Assignment`), with no I/O, so every scheduling rule is unit-testable and the offline MILP can evaluate the same predictions.

## 5. Configuration (`configs/default.yaml`)

Create this file exactly (values are defaults; every one must be read from config, never hard-coded). Implement `mdc/common/config.py` with frozen-style dataclasses mirroring the structure, deep-merging a user YAML over defaults, plus CLI overrides of the form `--set scheduler.alpha=0.7` (parse the value with `yaml.safe_load` so numbers/bools/lists work).

Rules for `config.py`:
- The **defaults live in the dataclasses** (so they work wherever the package is installed); `test_defaults_match_default_yaml` asserts that the dataclass defaults equal `configs/default.yaml` exactly (values and key set), so the YAML never drifts.
- **Unknown keys are errors** (with the dotted path and a "did you mean" suggestion via `difflib.get_close_matches`); wrong types are errors (ints are widened to floats where a float is declared; bools are never accepted as numbers).
- **Range checks** (fail closed with a clear message naming the key): `alpha ∈ [0,1]`; all probabilities in [0,1]; ports in 1..65535; `suspect_after_s < dead_after_s`; `min_chunk_tiles ≤ max_chunk_tiles`; positive intervals/timeouts; `decay ∈ (0,1]`; job parameters must not exceed `security.max_task_params` (`job.blur_radius ≤ max_task_params.blur_radius`, etc.); `scheduler.policy` must be one of the five known names (`local`, `round_robin`, `fastest`, `most_reliable`, `tesar`) — any other name is a config error (exit 2); a known name whose policy is not implemented yet (e.g. `tesar` before Phase 9) passes config validation (so the default config always loads) but the **coordinator refuses to start** with exit status 2 and the list of available policies — never silently substitute another policy; `logging.console_net ∈ {quiet, normal, verbose}`.
- `check_security(cfg, insecure_dev)` refuses insecure combinations (S.12 row 0).
- `config.py` imports PyYAML, so it is **coordinator-only**: workers never import it (`check_worker_isolation.py` has exactly one documented exception for it, and a test checks in a fresh interpreter that importing the worker-side modules does not load `yaml`, `PIL`, `cryptography` or any dashboard module).
- `config_effective.yaml` (written per run) is the merged config passed through `redact.py`.

Convenience CLI flags map onto config keys (lab requirement R2): coordinator `--bind HOST` → `network.coordinator_bind`, `--port N` → `network.tcp_port`, `--advertise HOST` → `network.advertise_host`, `--dashboard-port N` → `dashboard.port`; worker `--coordinator HOST:PORT`, `--discovery-port N`. CLI flags are applied after `--config` and before `--set` (so `--set` wins), and the effective bind address and port are printed at startup.

```yaml
network:
  coordinator_bind: "0.0.0.0"
  tcp_port: 50010
  discovery_port: 50000           # UDP port workers listen on for beacons
  multicast_group: "239.255.77.77"
  beacon_interval_s: 1.0
  beacon_modes: ["broadcast", "multicast"]   # any subset
  advertise_host: null            # null = auto-detect primary LAN IP
  max_header_bytes: 16384
  max_payload_bytes: 33554432     # 32 MiB (compressed, on the wire)
  max_raw_array_bytes: 67108864   # 64 MiB after decompression (bomb guard)
  max_connections: 64
  max_connections_per_ip: 8       # several emulated workers may share one laptop's IP
  handshake_timeout_s: 5.0        # must finish TLS + auth within this
  idle_read_timeout_s: 30.0       # after auth; pings keep it alive
  compression: "zlib"             # "zlib" or "none" for task/result payloads
  zlib_level: 1

security:
  tls: true                       # false only with --insecure-dev (loud warning, refused unless bound to 127.0.0.1)
  state_dir: "~/.mdc"             # cert, key, devices.json, admin token; created with 0700, files 0600
  cert_days: 825
  auth_fail_limit: 5              # failures per IP within window ...
  auth_fail_window_s: 60
  auth_ban_s: 300                 # ... trigger a temporary ban
  lab_mode: false                 # enables fault injection + demo CONTROL; never on in "production"
  max_task_params:                # hard limits, enforced on BOTH sides
    blur_radius: 5
    blur_iterations: 64
    chain_len: 5000000
    max_tile_pixels: 4194304      # per chunk input
  security_log: "security.jsonl"  # inside state_dir/logs

liveness:
  ping_interval_s: 1.0
  suspect_after_s: 3.0            # no pong for this long -> SUSPECT
  dead_after_s: 6.0               # no pong for this long -> DEAD, reassign
  task_timeout_factor: 3.0        # timeout = factor * predicted_time + slack
  task_timeout_slack_s: 2.0
  task_timeout_min_s: 3.0
  max_attempts_per_task: 6

job:
  type: "image"                   # "image" or "synthetic"
  image_path: "data/images/test_2048.png"
  base_tile: 128                  # base tile edge in pixels
  blur_radius: 2
  blur_iterations: 8              # compute intensity knob
  edge_threshold: 64
  synthetic_tasks: 64
  synthetic_chain_len: 200000
  output_dir: "runs/latest"

workers:
  default_slots: 1                # concurrent tasks per worker (can be overridden by HELLO)
  prefetch: 1                     # extra queued tasks per worker to hide latency
  min_battery_pct: 20             # do not assign to devices below this (unless charging)
  local_worker: true              # spawn trusted local worker subprocess
  local_slots: 1

netest:
  rtt_ewma_alpha: 0.3
  bw_ewma_alpha: 0.3
  probe_bytes: 262144             # active probe size at join
  default_bw_bytes_per_s: 1000000
  min_bw_bytes_per_s: 10000

chunking:
  adaptive: true
  target_task_s: 2.0
  max_chunk_tiles: 8
  min_chunk_tiles: 1
  loss_tolerance: 0.1             # keep P(chunk lost) <= this for flaky workers
  fixed_chunk_tiles: 1            # used when adaptive=false

reputation:
  prior_success: 1.0
  prior_failure: 1.0
  decay: 0.98                     # multiply counts by this on each new event
  weight_timeout: 1.0
  weight_disconnect: 1.0
  weight_error: 1.0
  weight_wrong_result: 5.0
  failure_rate_ewma_alpha: 0.2
  default_failure_rate_per_s: 0.001

energy:
  enabled: true
  p_compute_w_phone: 2.0
  p_compute_w_laptop: 15.0
  p_tx_w_phone: 1.2
  p_tx_w_laptop: 2.0
  battery_capacity_wh_phone: 15.0
  battery_capacity_wh_laptop: 50.0
  max_job_energy_pct: 5.0         # a device may spend at most this % of its battery on one job
  nominal_voltage_v: 3.85
  sample_interval_s: 2.0

scheduler:
  policy: "tesar"                 # local | round_robin | fastest | most_reliable | tesar
  alpha: 0.5                      # 1.0 = pure speed, 0.0 = pure reliability
  kappa: 10.0                     # scales reliability cost term
  replication: true
  reliability_target: 0.90        # replicate if best single-device reliability < this
  max_replicas: 2
  allow_local: true               # tesar/fastest may also use the local worker

verification:
  enabled: true
  base_prob: 0.05
  low_rep_boost: 0.5              # p = base + (1 - rep) * boost, capped at 1
  probation_tasks: 3              # first N results of a new worker are always verified
  strikes_to_quarantine: 2
  prefer_local_verifier: true

dashboard:
  enabled: true
  host: "127.0.0.1"               # localhost by default; exposing it requires login anyway
  port: 8080
  demo_controls: false            # requires security.lab_mode=true as well
  session_ttl_s: 28800
  login_rate_limit_per_min: 10
  max_ws_clients: 8
  max_body_bytes: 65536           # request body limit (bytes)
  max_header_bytes: 8192          # request line + headers limit (bytes)
  request_timeout_s: 10.0         # whole request must arrive within this (slowloris guard)
  push_interval_s: 0.5            # compact state push over the websocket

logging:
  level: "INFO"
  events_file: "events.jsonl"     # written inside job.output_dir
  console_net: "normal"           # quiet | normal | verbose  (Section 6.5)
  color: "auto"                   # auto | always | never  (auto = only on a TTY, honours NO_COLOR)
  heartbeat_summary_s: 10.0       # one PING/PONG summary line per worker every N s (normal level)
  log_dir: "logs"                 # inside state_dir: rotating coordinator.log, local.log, security.jsonl
                                  # (a per-run copy of the coordinator log is also written to output_dir)

experiment:
  seed: 42
```

---

## 6. Wire protocol (implement in `mdc/common/protocol.py`, document in `docs/PROTOCOL.md`)

### 6.1 Frame format

```
+--------+----------------+-----------------+----------------------+-------------------+
| magic  | header_len     | payload_len     | header (UTF-8 JSON)  | payload (bytes)   |
| 4 bytes| uint32 big-end | uint32 big-end  | header_len bytes     | payload_len bytes |
| "MDC1" |                |                 |                      |                   |
+--------+----------------+-----------------+----------------------+-------------------+
```

- Use `struct.pack("!4sII", b"MDC1", hlen, plen)`.
- Reject frames with wrong magic, `header_len > max_header_bytes`, or `payload_len > max_payload_bytes` (raise `ProtocolError`, close connection, log event).
- Header JSON **must** contain `"type"` (string) and `"v": 1`.
- `async def read_frame(reader) -> Message` uses `reader.readexactly`. `async def write_frame(writer, msg, lock)` acquires the lock, writes, then `await writer.drain()`.
- `Message` dataclass: `type: str`, `header: dict`, `payload: bytes = b""`.
- Provide `encode_frame(msg) -> bytes` and `decode_frame(bytes) -> Message` helpers for unit tests.
- Payload compression: if header has `"comp": "zlib"`, payload is zlib-compressed; helpers `pack_array(np_array, compression) -> (header_fields, payload)` and `unpack_array(header_fields, payload) -> np.ndarray`. Array header fields: `shape` (list), `dtype` (string, e.g. `"uint8"`), `comp`, `raw_len`, `sha256` (hex of the **uncompressed** raw bytes).
- **Error hierarchy** (all in `protocol.py`; `validation.py` re-exports `ValidationError`): `WireError` is the base of `ProtocolError`, `IntegrityError` and `ConnectionClosed`; `ValidationError` subclasses `ProtocolError`; `UnknownMessageType` subclasses `ValidationError`. A schema violation is a protocol violation (close the connection); an integrity failure is corruption in transit and is **not** treated as hostility (the attempt is rescheduled, Phase 4). `ConnectionClosed` = clean EOF between frames; EOF inside a frame is a `ProtocolError`.
- **Strict JSON** (`strict_json_loads`): rejects `NaN`/`Infinity`/`-Infinity`, numbers that overflow to `inf` (`1e999`), **duplicate keys** (ambiguous across parsers), integers longer than 20 digits (Python's int-conversion limit would otherwise raise an unexpected `ValueError`), nesting deeper than 8, non-object top level, strings longer than their field's limit.
- **Task parameter names** are fixed in Phase 1 (validated before the kernels exist): `img_tile` → `{r, iters}`, `row_stats` → `{edge_threshold}`, `synthetic` → `{seed, chain_len}`, exactly these keys.

### 6.2 Message types

Direction: C = coordinator, W = worker.

| Type | Dir | Header fields | Payload |
|---|---|---|---|
| `CHALLENGE` | C→W | `nonce` (hex, 16 bytes), `server_version` | — |
| `HELLO` | W→C | `worker_id`, `name`, `platform` ("android"/"linux"/"windows"/"darwin"), `device_class` ("phone"/"laptop"), `cpu_count`, `slots`, `bench_ms_per_unit` (float), `battery` (object, see 6.3), `version`, `trusted_local` (bool), `nonce_w` (hex, 16 bytes), `auth` (hex HMAC, see 6.4) | — |
| `WELCOME` | C→W | `session_id`, `ping_interval_s`, `accepted_slots`, `proof` (hex HMAC proving the coordinator knows the device secret), `limits` (the `max_task_params` the coordinator will respect) | — |
| `REJECT` | C→W | `reason` — one of a fixed set: `"auth"`, `"revoked"`, `"busy"`, `"protocol"`, `"version"`; never echo internal errors | — |
| `PING` | C→W | `seq`, `t_c` (coordinator monotonic float) | — |
| `PONG` | W→C | `seq`, `t_c` (echoed), `active_tasks`, `queued_tasks`, `battery` | — |
| `PROBE` | C→W | `probe_id`, `t_c` | N random bytes |
| `PROBE_ACK` | W→C | `probe_id`, `t_c` (echoed), `received_bytes` | — |
| `TASK_ASSIGN` | C→W | `task_id`, `attempt_id`, `kind`, `params` (object), array fields (6.1) | input array |
| `TASK_RESULT` | W→C | `task_id`, `attempt_id`, `status` ("ok"/"error"), `error` (string or null), `compute_ms`, `queue_ms`, `t_recv_w`, `t_send_w` (worker monotonic, for durations only), array fields for output (or `json_result` object for row-stats/synthetic) | output array or empty |
| `TASK_CANCEL` | C→W | `attempt_id` | — |
| `CONTROL` | C→W | `action` ("crash"/"leave"/"set_malicious"/"set_slowdown"/"set_drop"), `value` | — |
| `BYE` | either | `reason` | — |

### 6.3 Battery object

```json
{"pct": 87.0, "charging": false, "current_ma": -412.0, "voltage_v": 3.85,
 "source": "termux" | "sysfs" | "mock", "ts_w": 1234.5}
```
`current_ma` negative = discharging (normalize sign across sources). Fields may be `null` when unavailable.

### 6.4 Handshake sequence (inside TLS — see Section S for details)

0. W opens a TCP connection and performs the TLS handshake. W checks that the SHA-256 fingerprint of the coordinator's certificate equals the fingerprint in its join code; mismatch → abort, log `pin_mismatch`, do not send anything.
1. C immediately sends `CHALLENGE{nonce_c}` (16 random bytes from `secrets.token_bytes`) and remembers when it sent it (first RTT sample).
2. W generates `nonce_w` and replies `HELLO` with
   `auth = HMAC_SHA256(key=device_secret, msg = b"MDC-W" | nonce_c | nonce_w | worker_id | cert_fingerprint)` (`|` = length-prefixed concatenation, see S.3).
3. C looks up `worker_id` in the enrollment registry (an unknown id triggers **one** immediate registry re-read, so a device enrolled after the coordinator started can join at once; still unknown → `REJECT{"auth"}`; revoked → `REJECT{"revoked"}`), recomputes and compares with `hmac.compare_digest`. Failure → `REJECT{"auth"}`, close, count an auth failure for that IP. Anything other than HELLO as the first message → `REJECT{"protocol"}`. Wrong `v` → `REJECT{"version"}`.
4. C replies `WELCOME` with `proof = HMAC_SHA256(device_secret, b"MDC-C" | nonce_w | nonce_c | worker_id | cert_fingerprint)`. W verifies the proof; failure → close and log `coordinator_proof_failed`. (Mutual authentication: a rogue coordinator that somehow had a matching certificate still cannot produce the proof without the device secret.)
5. The whole handshake must finish within `handshake_timeout_s` (TLS itself is bounded by `ssl_handshake_timeout` on `asyncio.start_server`).
6. After WELCOME, C registers the worker (state PROBING) and starts the bandwidth `PROBE` **in a background task**, so the probe neither counts against the handshake timeout nor blocks the reader loop (Phase 6; until then the worker becomes ACTIVE immediately). The worker becomes eligible for tasks when the matching `PROBE_ACK` arrives or after `PROBE_TIMEOUT_S = 3 s` (default bandwidth, `probe_done.timed_out = true`).
7. If the same `worker_id` connects while an old session exists, the old session is closed and its in-flight attempts are treated as lost (reassigned), and the new session continues with the **same reputation record** (reputation is keyed by `worker_id`, not session). A QUARANTINED worker that reconnects stays QUARANTINED (connection accepted, never scheduled).
8. The worker's display name is the operator-chosen name from the enrollment registry, not the self-reported HELLO `name`.

**Worker reactions** (implemented in Phase 3, tested against the stub coordinator):
- `REJECT` `auth`/`revoked`/`version`/`protocol` → log the reason clearly and exit with status 3 (retrying cannot help). `REJECT busy` → reconnect with backoff.
- Pin mismatch or bad WELCOME proof → logged (`pin_mismatch`, `coordinator_proof_failed`), reconnect with backoff (the worker never talks to that peer, but a later, genuine coordinator may answer).
- A message that fails its schema after authentication → `validation_failed` logged, connection closed. A well-formed `TASK_ASSIGN` that exceeds the worker's limits → `TASK_RESULT{status:"error"}` with a reason, so the coordinator learns why. Error strings form a fixed set: `busy`, `battery_low`, `integrity`, `invalid_task: <detail>`, `time_limit`, `internal_error`.
- Effective task limits = element-wise minimum of the worker's own limits and WELCOME `limits` (a coordinator can tighten, never loosen). Session slots = `min(own slots, accepted_slots)`.

**Worker target resolution order:** `--coordinator HOST:PORT` → the last address that authenticated successfully (kept in memory) → a UDP beacon whose `fp` equals the pinned fingerprint (listen up to 10 s) → the host:port stored in the join code (after printing the guidance "No beacon heard. Broadcast may be blocked on this network. Using the address from the join code; start the worker with --coordinator HOST:PORT to choose another."). The pin authenticates the peer whichever address is used.

**Reconnect policy:** exponential backoff 1, 2, 4, 8, max 15 s with ±20 % jitter (from a seeded `random.Random` when `--seed` is given), reset after a session that lasted longer than 30 s. Every attempt and every wait is a NET log line.

### 6.5 Console network logging (`mdc/common/netlog.py`) — lab requirement R6

Both programs print a live, timestamped account of their network activity to the console. This is separate from Python's general logging output and from `events.jsonl`, and is meant to be read by a human (an examiner) while the system runs.

**Line format** (one line per event, ≤ 160 characters, no secrets, peer-supplied strings sanitized and truncated):
```
2026-12-19 14:03:22.481  NET  <role>  <ARROW> <peer>  <EVENT>  key=value key=value ...
```
- timestamp: local time with milliseconds (`%Y-%m-%d %H:%M:%S.mmm`), always present, from `datetime.now()`;
- `role`: `coord` or `worker:<name>`;
- arrow: `→` sent, `←` received, `↔` connection-level, `·` local event (ASCII fallback `->`, `<-`, `<>`, `..` when the console encoding cannot print them);
- peer: `name@ip:port` once known, else `ip:port`;
- EVENT: upper-case word from the catalogue below; then compact key=value fields (sizes in human units, durations in ms).

Examples:
```
2026-12-19 14:03:20.002  NET  coord        ·  0.0.0.0:50010         LISTEN        tls=on advertise=192.168.0.10:50010
2026-12-19 14:03:20.010  NET  coord        →  255.255.255.255:50000 BEACON        modes=broadcast,multicast every=1.0s
2026-12-19 14:03:22.415  NET  coord        ↔  192.168.0.23:51544    ACCEPT        conns=2/64 per_ip=1/8
2026-12-19 14:03:22.471  NET  coord        ←  phone-a@192.168.0.23  HELLO         slots=1 class=phone bench=3.1ms/u battery=87%
2026-12-19 14:03:22.481  NET  coord        →  phone-a@192.168.0.23  WELCOME       session=s_9f2c verified=ok rtt=12ms
2026-12-19 14:03:25.902  NET  coord        →  phone-a@192.168.0.23  TASK_ASSIGN   attempt=a_71 tiles=4 bytes=88.0KB purpose=primary timeout=6.2s
2026-12-19 14:03:27.330  NET  coord        ←  phone-a@192.168.0.23  TASK_RESULT   attempt=a_71 status=ok compute=1210ms total=1428ms bytes=64.1KB
2026-12-19 14:03:32.000  NET  coord        ·  phone-a@192.168.0.23  HEARTBEAT     pings=10 pongs=10 rtt=11/14/19ms state=ACTIVE
2026-12-19 14:03:41.120  NET  coord        ·  phone-b@192.168.0.31  TIMEOUT       attempt=a_80 waited=6.2s → requeue tiles=2
2026-12-19 14:03:44.007  NET  coord        ↔  phone-b@192.168.0.31  STATE         ACTIVE→SUSPECT no_pong=3.0s
2026-12-19 14:03:22.399  NET  worker:phone-a  ←  192.168.0.10:50010  BEACON     coord=lab-laptop fp=ok
2026-12-19 14:03:22.470  NET  worker:phone-a  ↔  192.168.0.10:50010  TLS        pin=ok version=TLSv1.3
2026-12-19 14:03:27.329  NET  worker:phone-a  →  192.168.0.10:50010  TASK_RESULT attempt=a_71 status=ok compute=1210ms bytes=64.1KB
2026-12-19 14:03:50.500  NET  worker:phone-a  ·  192.168.0.10:50010  RECONNECT  in=2.0s attempt=2 reason=ConnectionResetError
```

**Event catalogue and levels** (`quiet` prints only WARN-level lines; `normal` is the default; `verbose` adds every frame):

| Event | Side | Level | When |
|---|---|---|---|
| `LISTEN`, `STOP` | coord | normal | server bound / stopped (bind address, port, TLS on/off, advertised address) |
| `LAN_IP` | coord | normal (warn when it fell back to loopback) | detected LAN address and method (Phase 1 `detect_lan_ip`) |
| `BEACON` | coord | normal (first, then every 30 s summary) / verbose (each) | beacon datagrams sent |
| `BEACON` | worker | normal | beacon heard (accepted or ignored, with the reason: `fp_mismatch`, `oversize`, `bad_json`, `rate`) |
| `CONNECT`, `TLS`, `PIN_FAIL` | worker | normal (PIN_FAIL warn) | outbound connect, TLS result |
| `ACCEPT`, `REFUSE` | coord | normal (REFUSE warn) | inbound connection, limits, bans |
| `HELLO`, `WELCOME`, `REJECT`, `AUTH_FAIL` | both | normal (REJECT/AUTH_FAIL warn) | handshake steps |
| `PROBE`, `PROBE_ACK` | both | normal | bandwidth probe sent/answered, with the measured bandwidth |
| `TASK_ASSIGN`, `TASK_RESULT`, `TASK_CANCEL` | both | normal | every task message (attempt, tiles, bytes, status, timings) |
| `PING`, `PONG` | both | verbose | every heartbeat frame |
| `HEARTBEAT` | coord | normal | per worker every `heartbeat_summary_s`: counts, RTT min/avg/max, state |
| `STATE` | coord | normal (SUSPECT/DEAD/QUARANTINED warn) | worker state transitions |
| `TIMEOUT`, `RETRY`, `LATE`, `FALLBACK` | coord | normal (TIMEOUT warn) | reliability actions (Phase 5) |
| `REPUTATION` | coord | warn | reputation crossed 0.3 downward, once per worker (Phase 7) |
| `ENERGY` | coord | warn | battery floor reached or energy budget exhausted (Phase 8) |
| `REPLICA` | coord | normal | replica sent and why (`R < target`) (Phase 9) |
| `VERIFY`, `STRIKE`, `REPAIR` | coord | normal (STRIKE warn) | verification started/result, strike, tasks repaired (Phase 10) |
| `INTEGRITY_FAIL`, `INVALID` | both | warn | SHA-256 mismatch, schema violation |
| `CONTROL` | both | warn | lab-mode control messages (applied or ignored) |
| `BYE`, `DISCONNECT` | both | normal | orderly or abrupt end, with duration and reason |
| `RECONNECT` | worker | normal | backoff wait and attempt number |
| `HTTP`, `WS_OPEN`, `WS_CLOSE` | coord (dashboard) | verbose for HTTP 2xx/3xx, normal for 4xx/5xx and WS open/close | dashboard traffic (Phase 11) |
| `SEND`, `RECV` | both | verbose | every frame: type, header bytes, payload bytes |

**Implementation:**
- `NetLog(role, level, color, stream=sys.stderr, clock=...)` with one method per arrow kind (`sent`, `received`, `conn`, `local`) taking `peer`, `event`, `**fields`. It writes through a dedicated `logging.Logger("mdc.net")` with its own handler and formatter (so `--log-level` for general logs and `--net-log` are independent), and also to the rotating log file when one is configured.
- Colour (ANSI) only when `color == "always"` or (`auto` and the stream is a TTY and `NO_COLOR` is unset): green for successful handshakes/results, yellow for warnings, red for failures, dim for heartbeats. No third-party colour library.
- Throttling: identical warning lines from the same peer are collapsed (`(repeated 37× in 10 s)`) so a flood cannot spam the console; the summary line is printed when the burst ends.
- Fields pass through `redact.py` and `safe_names.sanitize_for_log`; payload bytes are never printed. Because of that, a NET field must never be **named** like a secret (`auth`, `proof`, `token`, `secret`, `*_key`, … are masked to `***` whatever their value): report a successful check as `verified=ok`, not `auth=ok` or `proof=ok`.
- CLI: coordinator and worker accept `--net-log quiet|normal|verbose` (overrides `logging.console_net`) and `--no-color`.
- `NetLog` is used by every module that touches a socket from the phase it is built in (protocol helpers stay free of logging; the callers log). `tests/helpers/netlog_capture.py` parses captured console output into `(timestamp, role, arrow, peer, event, fields)` tuples so tests can assert on them.

## S. Security architecture (mandatory, implemented across phases)

### S.0 Scope and honesty

The goal is a **production-grade security posture for a LAN distributed-computing system**: secure defaults, defense in depth, fail-closed behavior, every control tested. No software is "perfect"; residual risks are listed in S.13 and must be copied into `SECURITY.md`. Write `docs/SECURITY_DESIGN.md` from this section (expanded with diagrams and the final implementation details) during Phase 1 and keep it updated.

### S.1 Assets to protect

1. Device secrets (per-worker HMAC keys) and the coordinator's TLS private key.
2. The dashboard admin token and sessions.
3. Correctness of job results.
4. Confidentiality of the user's input images in transit (they may be private photos).
5. Availability of the coordinator and of each phone (battery, CPU, storage).
6. Worker devices themselves: a phone owner lends their device; the system must not become a way to attack that phone.

### S.2 Threat model

| ID | Adversary | Capabilities | Main controls |
|---|---|---|---|
| A1 | Passive LAN eavesdropper | Sniffs WiFi traffic | TLS on all worker traffic (S.3) |
| A2 | Active LAN attacker | Spoofs beacons, MITM, impersonates coordinator or workers, floods connections, sends malformed frames | Cert pinning, mutual auth with channel binding, enrollment, strict validation, rate limits, timeouts (S.3–S.6) |
| A3 | Compromised or malicious **enrolled** worker | Valid credentials; lies about speed/battery; returns wrong results; floods results; tries to impersonate the trusted local worker | Verification + quarantine (Phase 10), clamping of self-reported values, attempt ownership checks, loopback-only trusted local (S.8) |
| A4 | Malicious or compromised coordinator (from the phone's view) | Sends huge or crafted tasks, CONTROL messages | Whitelisted task kinds only, local parameter limits, CONTROL gated by lab mode, no inbound ports, no shell/file access (S.7) |
| A5 | Web attacker via the operator's browser | CSRF, XSS through worker names/events, clickjacking, DNS rebinding | Dashboard auth, CSRF tokens, Origin/Host checks, CSP, safe DOM rendering (S.9) |
| A6 | Other local users on the laptop | Read files | State dir 0700, secret files 0600, secrets never in argv/logs (S.4, S.10) |
| A7 | Supply chain | Malicious/vulnerable dependency | Minimal deps, pinned hashes, pip-audit, bandit (S.11) |

### S.3 Transport security and cryptographic design

1. **TLS everywhere** for coordinator↔worker TCP (`security.tls: true`). Plaintext only with `--insecure-dev`, which is refused unless the coordinator binds to `127.0.0.1`, and prints a red warning every startup.
2. **Coordinator certificate** (`coordinator/certs.py`, `cryptography` lib): ECDSA P-256 self-signed, generated on first start into `state_dir/tls/` (`cert.pem` 0644, `key.pem` 0600), validity `cert_days`. Fingerprint = `sha256:` + hex SHA-256 of the DER certificate. `python -m mdc.cli show-fingerprint` prints it.
3. **Server context**: `ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)`, `minimum_version = TLSv1_2`, `load_cert_chain`, `options |= OP_NO_COMPRESSION`, default secure ciphers (do not hand-tune cipher lists).
4. **Client context and pinning** (`common/tls.py` — the **only** module allowed to disable CA verification): `PROTOCOL_TLS_CLIENT`, `minimum_version = TLSv1_2`, `check_hostname = False`, `verify_mode = CERT_NONE` **because trust comes from pinning instead of a CA**; immediately after the handshake, get `ssl_object.getpeercert(binary_form=True)`, hash it, and compare with the pinned fingerprint using `hmac.compare_digest`; on mismatch close the socket before sending any application byte. Document clearly why this is safe (exact-certificate pinning is stricter than CA validation).
5. **Mutual authentication with channel binding** (handshake in 6.4): HMAC-SHA256 with 32-byte device secrets; both sides contribute fresh 16-byte nonces from `secrets.token_bytes`; the MAC covers a **domain-separation label** (`MDC-W`, `MDC-C`, `MDC-BEACON` reserved), both nonces, the worker id and the certificate fingerprint. Message construction is unambiguous: each field is encoded as `uint32_be(len) || bytes`. Replay is impossible because every connection gets a new `nonce_c`; reflection is impossible because of the distinct labels.
6. No home-made cryptography beyond HMAC construction as specified. Randomness for anything security-relevant comes only from `secrets`.
7. Beacons are **not** trusted: a worker uses a beacon only to learn the coordinator's current IP/port and only if the beacon's `fp` field equals its pinned fingerprint; the TLS pin check is what actually authenticates. A spoofed beacon can at most cause a failed connection attempt (logged), never a connection to a fake coordinator.

### S.4 Enrollment and credentials

1. **No self-registration and no shared token.** Every worker device is enrolled by the operator: `python -m mdc.cli enroll --name phone-a [--out phone-a.join] [--qr]`. This blocks Sybil attacks (an attacker can't mint identities) and allows per-device revocation.
2. Registry `state_dir/devices.json` (0600), schema `{"v":1,"devices":[{"worker_id","name","secret_b64","created","revoked":false,"revoked_at":null,"last_seen":null}]}`. Writes are atomic (`tempfile` in the same dir + `os.replace`) and guarded by a lock file. The secrets must be stored retrievably (HMAC needs them) — protection is file permissions; record this residual risk.
3. **Join code** (`common/credentials.py`): `MDC1.` + base64url(JSON `{"v":1,"host","port","worker_id","name","secret","fp"}`), with strict decoding (size ≤ 1 KB, all fields validated). Join files are created with mode 0600; the worker refuses to read a join file that is group/world-readable (on platforms with POSIX permissions) and explains how to fix it.
3a. `mdc.cli enroll --name N` writes `./N.join` (0600) unless `--out` is given; `--qr` prints only the QR code. The join-code text itself is **never echoed** to the terminal (scroll-back and screen sharing leak it). Workers read it from `--join-file PATH`, from the `MDC_JOIN_CODE` environment variable, or from standard input with `--join-code -`; any other `--join-code` value is refused with an explanation (argv is visible in the process list).
4. CLI: `enroll`, `revoke --name`, `rotate-secret --name` (old secret stops working immediately), `list-devices` (never prints secrets), `show-fingerprint`, `rotate-cert` (warns that all join codes must be re-issued; re-issues them on request).
5. The running coordinator reloads the registry when its mtime changes (check every 2 s) and immediately closes sessions of revoked/rotated devices (security-log `device_revoked_session_closed`).
6. Names: `^[A-Za-z0-9_.-]{1,32}$`, unique. Max 256 devices.
7. The local worker uses an ephemeral in-memory credential (Phase 4), accepted only from a loopback peer.

### S.5 Input validation (`common/validation.py`)

Every frame from the network is untrusted, on both sides. Validate **before** acting on it.
1. Frame level: magic, `header_len ≤ max_header_bytes`, `payload_len ≤ max_payload_bytes` — checked **before** reading the body (never allocate based on an unchecked length).
2. JSON: parse with `json.loads(..., parse_constant=reject)` so `NaN`/`Infinity` are rejected; max nesting depth 8; header must be an object; strings ≤ 256 chars unless a field says otherwise; integers within declared ranges; floats finite.
3. One schema per message type (implemented as small explicit validator functions or declarative dicts — no external schema library needed): required fields, types, ranges, regexes (`task_id`/`attempt_id`/`session_id`: `^[A-Za-z0-9_-]{1,64}$`). Unknown fields are ignored (forward compatibility) but logged at DEBUG. Unknown message types after auth are logged and ignored; more than 10 → disconnect.
4. Arrays: dtype whitelist `{uint8, int32, int64}`, `ndim ≤ 3`, each dimension 1..16384, `raw_len == prod(shape) * itemsize`, `raw_len ≤ max_raw_array_bytes`. **Decompression-bomb guard:** `zlib.decompressobj().decompress(data, raw_len + 1)`; reject if output length ≠ `raw_len` or `unconsumed_tail` is non-empty. Then the SHA-256 integrity check.
5. Task semantics: `kind` must be in the `TASK_KINDS` whitelist; params checked against `security.max_task_params` (worker enforces its own copy too — it never trusts the coordinator's limits to be sane); input shape consistent with params (e.g., halo).
6. Results (`json_result`) validated per kind: `hist` exactly 256 non-negative ints summing to `pixels`; `0 ≤ edge_pixels ≤ pixels`; `digest` 64 hex chars. Output array shape must equal the expected chunk output shape.
7. Every validation failure raises `ValidationError` → reject message / close connection as appropriate → security-log entry. Never use `assert` for validation (stripped under `python -O`).

### S.6 Resource-exhaustion and DoS controls

1. `max_connections`, `max_connections_per_ip`; extra connections are closed immediately after accept (security-log, rate-limited logging to avoid log flooding).
2. `handshake_timeout_s` covers TLS + CHALLENGE/HELLO/WELCOME (slowloris protection). `idle_read_timeout_s` after auth.
3. Auth-failure rate limiting per source IP (`auth_fail_limit` in `auth_fail_window_s` → ban for `auth_ban_s`), implemented in `common/ratelimit.py` (token bucket + sliding window), with bounded memory (LRU of at most 1024 IPs).
4. Bounded queues everywhere: worker task queue ≤ `slots + prefetch + 1` (extra TASK_ASSIGN → immediate `TASK_RESULT{status:"error", error:"busy"}`); coordinator per-worker inflight ≤ `slots + prefetch`; event subscriber queues bounded (for a slow dashboard client, queued events are still delivered oldest-first and new events beyond the bound are dropped and counted — S.9 item 11).
5. Worker-side CPU/time guard: compute kernels check elapsed time between iterations and abort with `error:"time_limit"` beyond `task_max_s` (default 120 s, config on worker CLI).
6. UDP: datagrams > 1024 bytes ignored; beacon processing ≤ 10/s.
7. Dashboard: ≤ 8 websocket clients; login rate limit; request body ≤ 64 KB.
8. Self-reported values are clamped: `slots ≤ 8`, `bench_ms_per_unit` within [0.01, 1e6], battery pct in [0, 100]; `compute_ms`/`queue_ms` clamped to [0, measured total time].

### S.7 Protecting worker devices (phone owners)

1. Workers execute **only** functions from the static `TASK_KINDS` registry. No code, bytecode, pickles, or module names are ever accepted over the network. (In the paper, "code offloading" means moving computation; here that is done by a fixed function registry, which is the secure way to do it.)
2. Workers never open listening TCP ports; the only inbound socket is the UDP beacon listener, which parses ≤ 1 KB JSON and nothing else.
3. Only one external command is ever run: `termux-battery-status`, resolved once via `shutil.which`, executed with an argument list (no shell), timeout 5 s.
4. Workers write nothing to disk except their own rotating log (5 MB × 3) in their app directory; task inputs stay in memory and are dropped right after the result is sent.
5. CONTROL actions and fault injection require `--lab-mode` (and `--allow-demo-control` for CONTROL). Without them, CONTROL is ignored and security-logged on the worker.
6. Device-owner protection: the worker stops accepting tasks below its own `--min-battery` (default 15%) unless charging, and honors `--max-cpu-slots`.
7. The worker refuses to run as root on Linux/Android (warn and exit unless `--allow-root` in lab mode).

### S.8 Coordinator trust in workers

1. Reported speed, battery and slots only influence scheduling estimates, are clamped (S.6.8), and are replaced by measured values as soon as possible.
2. **Attempt ownership:** a `TASK_RESULT` is accepted only from the session that the attempt was sent to; anything else → reject, security-log `result_from_wrong_worker`, record a failure for the sender.
3. Unsolicited results (unknown attempt ids) beyond 3 per minute → disconnect and strike.
4. `trusted_local` only with the ephemeral local credential **and** loopback peer address.
5. **Collusion-resistant verification:** two matching results from replicas count as verification only if at least one of the two producers is trusted, or has `rep ≥ 0.9` and ≥ 10 trusted-verified results; otherwise the task still gets a trusted spot check. (Two colluding malicious workers returning the same wrong output must not "verify" each other.)
6. Quarantine is per `worker_id` and survives reconnects for the coordinator's lifetime; operators can additionally `revoke`.

### S.9 Dashboard security

1. Bind `127.0.0.1` by default. If `dashboard.host` is not loopback, the dashboard **must** be served over HTTPS using the coordinator certificate (refuse to start otherwise). Our HTTP server supports this by passing the coordinator's server `SSLContext` to `asyncio.start_server`.
2. **Authentication:** a 32-byte admin token is generated on first run into `state_dir/admin_token` (0600). At startup the coordinator prints the local login URL. `/login` accepts the token (POST), compared with `hmac.compare_digest`, rate-limited; on success creates a server-side session (random 32-byte id) in a cookie with `HttpOnly`, `SameSite=Strict`, `Secure` when on HTTPS, expiry `session_ttl_s`. Logout endpoint. Every API route and the websocket require a valid session.
3. **CSRF:** state-changing API routes (`/api/...`, `/logout`) are POST with JSON only, require header `X-MDC-CSRF` equal to the session's CSRF token (delivered in `/api/state`), and an `Origin` header matching the dashboard origin. The single exception is `POST /login` (no session exists yet): it also accepts a plain form so sign-in works without JavaScript, and is protected by the `Origin` check, `SameSite=Strict` cookies and the login rate limit.
4. **DNS-rebinding protection:** reject requests whose `Host` header is not one of the configured host, `localhost`, `127.0.0.1` (with port).
5. **Headers middleware:** `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: same-origin` (see item 10), `Cache-Control: no-store` on API responses, `Cross-Origin-Opener-Policy: same-origin`.
6. **XSS:** no inline scripts or inline event handlers (required by the CSP); the frontend builds DOM with `createElement`/`textContent` only — `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write` and `eval` are forbidden (enforced by G.4). Names are validated at enrollment anyway (defense in depth).
7. **Path traversal:** images are chosen by basename from a server-generated list; the server resolves the path and checks that its parent is exactly the resolved `data/images` directory and that the extension is in `{.png, .jpg, .jpeg}`. No file upload feature (deliberately).
8. **Image parsing:** set `PIL.Image.MAX_IMAGE_PIXELS = 50_000_000`, catch `DecompressionBombError`, and reject images larger than 8192×8192.
9. Errors return generic JSON (`{"error":"bad_request"}`) with no stack traces; `/healthz` returns only `{"ok":true}`.
10. **Referrer policy is `same-origin`, not `no-referrer`.** Under `no-referrer`, browsers serialize the `Origin` of the page's own POST requests (the login form and every `fetch`) as `null`, and item 3 would then reject the dashboard's own requests in a real browser. `same-origin` sends the real origin to the dashboard and nothing to other sites. `Origin: null` is still refused (tested).
11. **WebSocket:** the upgrade request needs the session cookie **and** an `Origin` equal to the dashboard's own origin (otherwise any website the operator visits could open a cross-site websocket riding on the cookie). Per-socket outgoing event queue bounded at 1000 (oldest delivered first, extra events dropped for a slow browser, a `dropped` counter is sent with the next state message). At most `max_ws_clients` sockets.
12. **HTTP parser hardening** (our own server, Phase 11): request line + headers ≤ `max_header_bytes`, at most 64 headers, body ≤ `max_body_bytes` and only with a valid `Content-Length` (requests with `Transfer-Encoding` are refused with 501, which rules out request smuggling via TE/CL ambiguity; duplicate `Content-Length`, `Host`, `Cookie` or `Origin` headers → 400); methods `GET`, `POST`, `HEAD` only (others 405); HTTP/1.0 and 1.1 only (`HTTP/2` preface → close); header names must be RFC 7230 tokens, values printable without CR/LF (header injection); the whole request must arrive within `request_timeout_s` (slowloris); one request per connection (`Connection: close`; no keep-alive, no pipelining) except the websocket upgrade; paths are normalized and must not contain `..`, `\`, NUL or percent-encoded separators; static files are served only from a fixed in-memory table built at startup from `static/` (no filesystem access per request).

### S.10 Secrets, logging and audit

1. `common/redact.py` masks values of secret-like keys — matched by **name components**, not substrings (exact rule in Phase 1 item 4, so `auth_fail_limit` and `key_path` stay readable) — and any string containing an `MDC1.` join code or a PEM private key; applied to log records (logging filter), `config_effective.yaml`, `report.json`, exception messages shown to users.
2. Peer-supplied strings are sanitized before logging (strip control characters, truncate to 256 chars) to prevent log injection.
3. Payload bytes are never logged.
4. `security.jsonl` (in `state_dir/logs/`, rotated) records: `auth_failed`, `ip_banned`, `pin_mismatch`, `coordinator_proof_failed`, `frame_rejected`, `validation_failed`, `connection_limit`, `result_from_wrong_worker`, `unsolicited_result`, `trusted_local_spoof`, `device_enrolled`, `device_revoked`, `device_revoked_session_closed`, `worker_quarantined`, `dashboard_login_failed`, `csrf_rejected`, `host_rejected`, `origin_rejected`, `http_rejected`, `insecure_mode_enabled`, `control_ignored`, `device_secret_rotated`, `certificate_rotated`, `wrong_result`, `result_from_quarantined`. `SecurityLog.emit` accepts only whitelisted event types and **refuses reserved field names** (`type`, `wall`, `suppressed_before`): a peer-controlled value written as `type=...` would otherwise let an attacker choose the event name in the audit log; call sites use e.g. `msg_type=`.
5. `.gitignore` covers `state_dir` content, `*.join`, `runs/cluster_secrets/`, `dist/`. A pre-commit hook and `check_forbidden.py` reject committed files containing `MDC1.` join codes or PEM private keys.
6. Secrets never appear in process arguments (env var or 0600 file only).

### S.11 Supply chain and code hygiene

1. Minimal dependencies; worker = numpy only. Locked with hashes (uv universal lock, Section 2), audited with `pip-audit` in the gate.
2. `bandit` and ruff's `S` (flake8-bandit) rules must be clean (no medium/high findings; any suppression needs `# nosec <id> <reason>` and a DECISIONS.md entry).
3. Forbidden constructs listed in G.4. `yaml.safe_load` only. `subprocess` only with argument lists and timeouts. `random.Random(seed)` instances (named `rng`) only for experiment randomness, never for security.
4. Type hints and mypy (G.2) reduce whole classes of bugs in validation and protocol code.

### S.12 Security controls by phase (a phase is not done without its row)

| Phase | Controls to implement | Security tests (all `@pytest.mark.security`) |
|---|---|---|
| 0 | Config validation (unknown keys, wrong types → error), refuse insecure combos (`tls:false` without `--insecure-dev`; `demo_controls` without `lab_mode`; dashboard on a non-loopback host while `security.tls` is false, since a non-loopback dashboard is always served over HTTPS with the coordinator certificate, S.9 item 1), secure state-dir creation (0700/0600), `.gitignore`, pre-commit, `check_forbidden.py`, `check_requirements.py`, `phase_gate.py`, NetLog redaction/sanitization | `test_sec_static.py` (forbidden scan, bandit, requirements check clean), `test_sec_config.py` (insecure combos, state-dir permissions), NetLog never prints secrets (`test_netlog.py`) |
| 1 | `tls.py`, `certs.py`, mutual auth (`auth.py`), `credentials.py` + enrollment CLI (`enroll/revoke/rotate-secret/list-devices/show-fingerprint`), `validation.py`, decompression guard, `redact.py`, `safe_names.py`, `docs/SECURITY_DESIGN.md` | `test_sec_tls.py`, `test_sec_auth.py`, `test_sec_enrollment.py`, `test_sec_validation.py`, `test_sec_secrets.py`, `property/test_fuzz_protocol.py`, `property/test_fuzz_validation.py` |
| 2 | Kernels enforce `max_task_params` even when called directly; result schema validators | validation tests for task params and json results |
| 3 | Worker: TLS + pinning, proof check, join-file permission check, lab-mode gating, CONTROL gating, local limits, no listening ports, single safe subprocess, beacon fp filtering, battery floor, root refusal, log rotation | `test_sec_worker_safety.py` |
| 4 | Server: connection limits, handshake/idle timeouts, auth rate limiting + bans, attempt ownership, unsolicited-result handling, loopback-only trusted local with env-var credential, live revocation, `security.jsonl` | `test_sec_resource_limits.py`, `test_sec_ratelimit.py`, ownership/revocation tests in `test_sec_auth.py` |
| 5–9 | Clamping of self-reported values in estimators/energy/reputation; bounded queues | hostile-value tests in each module's tests |
| 10 | Collusion-resistant verification, quarantine persistence across reconnect | collusion test (two workers with identical corruption → still caught) in `test_e2e_malicious.py` |
| 11 | Full S.9 including items 10–12 (own HTTP/WS server hardening) | `test_sec_dashboard.py`, `test_sec_http.py`, `property/test_fuzz_http.py` |
| 12 | Package scan (no secrets in zip), QR enrollment, published zip hash, `--diag` never prints secrets | packaging test |
| 14 | Final review against S.2 table; `SECURITY.md` with residual risks; soak test | full gate ×3, soak test |

### S.13 Residual risks (copy into SECURITY.md)

1. An enrolled, compromised device can still waste time (slow responses) and, with low verification probability, a wrong result can occasionally survive (quantified in experiment E5).
2. Device secrets are stored readable by the coordinator's OS user; anyone with that account controls the system.
3. Trust bootstrapping depends on keeping join codes confidential during transfer.
4. Workers necessarily see the image tiles they process — do not offload sensitive images to devices you don't trust.
5. Radio-level jamming/deauthentication attacks on WiFi cannot be prevented by software.
6. The system has not had an independent security review; treat it as a well-defended research prototype, and get a review before any real deployment.

---

## G. Phase gate test suite (run after EVERY phase)

### G.1 Test layers and markers

| Layer | Location | Marker | Purpose |
|---|---|---|---|
| Unit | `tests/test_*.py` | (none) | One component, fast, no network |
| Property / fuzz | `tests/property/` | `property` | `hypothesis`: invariants (tiling exactness, EWMA bounds, reputation in (0,1)) and fuzzing decoders/validators/HTTP parser with random bytes |
| Integration | `tests/test_*.py` using loopback sockets | `integration` | Two real components over asyncio TLS loopback |
| End-to-end | `tests/test_e2e_*.py`, `test_concurrency.py` | `e2e` | Coordinator + worker **subprocesses**, real jobs, console output captured |
| Security | `tests/security/` | `security` | Every control in Section S |
| Compliance | `tests/test_requirements_compliance.py` | `compliance` | Lab requirements R1–R6 (Section 0.4) |
| UI static | `tests/test_ui_static.py` | `ui` | HTML/CSS/JS structure, forbidden sinks, ids used by JS exist, WCAG contrast of both themes |
| Static | gate steps + `test_sec_static.py` | `security` | lint, types, SAST, forbidden patterns, requirements check |
| Performance smoke | `tests/test_perf_smoke.py` (from Phase 9) | `perf` | Scheduler decision for 20 workers × 200 ready tasks < 20 ms; protocol encode/decode 10 MB (compression `none`) < 200 ms |
| Soak | `tests/test_soak.py` (Phase 14) | `soak` | 40 consecutive lab-mode chaos jobs (`MDC_SOAK_ROUNDS`): no hang, every job correct, nothing left over, memory growth < 150 MB, liar quarantined |

`pyproject.toml`: register all markers, `--strict-markers -ra`, `pytest-timeout` default 60 s (e2e tests `@pytest.mark.timeout(180)`, soak `@pytest.mark.timeout(0)` — never run the soak with `-p no:timeout`, that unregisters the marker and breaks collection under `--strict-markers`), `asyncio_mode = "auto"`, `asyncio_default_fixture_loop_scope = "function"`, and `filterwarnings`:
```
"error:::mdc(\\..*)?"                                  # any warning from our package is a bug
"error::ResourceWarning"                               # leaked sockets/files/transports fail the test
"error::pytest.PytestUnraisableExceptionWarning"
"error::pytest.PytestUnhandledThreadExceptionWarning"
```
An autouse fixture installs an asyncio exception handler and fails any test during which asyncio reported "Task was destroyed but it is pending" or an unretrieved task exception.

`tests/conftest.py` fixtures (each cleans up even when the test fails — `try/finally`, kill whole process groups, close sockets): `tmp_state_dir` (fresh cert + devices.json, correct permissions), `tls_cert`, `security_log`, `registry`, `enrolled(name, port=...)` → join file, `worker_proc(join_file, *flags)` (subprocess in its own process group, stdout/stderr captured to a file the test can read, killed at teardown), `coordinator(config_overrides)` (in-process, ephemeral port, headless), `cluster(profile)`, `free_port()`, `lan_ip()` (the machine's non-loopback IPv4 or `None`). `conftest.py` also writes every test id and skip reason to the JSON file named by `MDC_GATE_RESULTS` (used by the skip guard, G.2 step 16 — avoids parsing junit XML).

### G.2 `scripts/phase_gate.py`

Usage: `python scripts/phase_gate.py --phase N [--repeat-e2e K] [--offline] [--keep-going] [--soak]`.

The file `.phase` in the repo root stores the last completed phase (written at the end of each phase); CI uses it.

Steps, in order (stop at first failure unless `--keep-going`; always print the summary):

1. **Environment**: Python ≥ 3.11 is enforced by `requires-python`; required tools present (`ruff`, `mypy`, `bandit`, `pytest`); no stray secret files (`*.join`, `*.pem`, `*.key` outside `tests/fixtures/`), git branch name printed.
2. **Compile**: `python -m compileall -q mdc scripts experiments tests`.
3. **Format**: `ruff format --check .`
4. **Lint**: `ruff check .` with rule sets `E,F,W,I,B,UP,S,SIM,C4,RUF,ASYNC,PL` (pylint thresholds: max-args 8, max-branches 15, max-returns 8, max-statements 60; tests may use `S101`, `PLR2004`, `S603`, `S108`; `scripts/` and `experiments/` may use `S603` — record in DECISIONS.md). When a function hits an argument limit, bundle related collaborators in a dataclass (e.g. `Estimators`) instead of suppressing the rule.
5. **Types**: `mypy mdc` — `disallow_untyped_defs = true`, `warn_unused_ignores`, `no_implicit_optional` everywhere; `strict = true` for `mdc.common.*`, `mdc.tasks.*`, `mdc.coordinator.policies.*`, `mdc.coordinator.verifier`, `mdc.coordinator.enrollment`, `mdc.dashboard.auth`, `mdc.dashboard.httpserver`, `mdc.dashboard.websocket`.
6. **SAST**: `bandit -r mdc scripts -c pyproject.toml -ll` (fail on medium/high; each `# nosec <id>` needs a reason and a DECISIONS.md entry — e.g. B104 for the intentional `0.0.0.0` default bind).
7. **Forbidden patterns**: `python scripts/check_forbidden.py` (G.4).
8. **Worker isolation**: `python scripts/check_worker_isolation.py` — AST-scan `mdc/worker`, `mdc/tasks` and the worker-side `mdc/common` modules for imports of `mdc.coordinator`, `mdc.dashboard`, or any third-party package other than `numpy` (one documented exception: `mdc/common/config.py` may import `yaml`, and no worker-side module may import `config.py`).
9. **Requirements compliance**: `python scripts/check_requirements.py --phase N` (G.7).
10. **Dependency audit**: `pip-audit -r requirements.lock -r requirements-worker.lock` (with `--offline`: skipped, summary shows `PASS (offline: dependency audit skipped)` and PROGRESS.md notes it must be run later).
11. **Unit + property + integration + compliance + ui** with coverage: `pytest -m "not e2e and not soak and not perf" --cov=mdc --cov-branch --cov-report=term-missing --cov-report=json --cov-fail-under=T(N)`.
12. **Security suite**: `pytest -m security`.
13. **End-to-end** (phase ≥ 4): `pytest -m e2e`, repeated `K` times (default K=1; the gate forces K=3 at milestone phases 5, 10 and 14 to catch flakiness).
14. **Perf smoke** (phase ≥ 9) and **soak** (phase 14 only, or `--soak`).
15. **Security-critical coverage**: per-module line coverage ≥ 95 % for `common/protocol.py`, `common/auth.py`, `common/tls.py`, `common/validation.py`, `common/credentials.py`, `common/ratelimit.py`, `coordinator/enrollment.py`, `coordinator/verifier.py`, `dashboard/auth.py`, `dashboard/httpserver.py`, `dashboard/websocket.py` (each from the phase it is introduced). Coverage includes `__main__.py` modules (they contain safety logic; do not omit them).
16. **Skip/regression guard**: read `MDC_GATE_RESULTS`; compare the set of test ids and skips with `tests/gate_baseline.json` (created at the first PASS and updated at every local PASS; it is **committed** with each phase so the guard survives fresh clones and the Taeen → Sara handover; CI only compares, never writes it). A test that existed in the baseline and no longer exists, or a new skip, fails the gate unless the skip reason is an optional dependency (`pulp`, no LAN interface for the LAN-bind test) **and** is recorded in DECISIONS.md. Tests from earlier phases are **never** deleted or deselected to make a gate pass; when a later phase legitimately changes behaviour, the test is updated in place (name kept, assertion not weakened) and the change explained in DECISIONS.md.
17. **Phase-specific checks** for **every** phase k ≤ N (`PHASE_CHECKS[k]`; earlier phases' acceptance checks become regression tests; a missing entry for a completed phase fails the gate):
    - P0: config loads and validates; test images exist (generate if missing); state dir created with correct permissions; `NetLog` prints a correctly formatted line.
    - P1: generate a temp cert; enroll a device; round-trip a join code; TLS loopback handshake with pin succeeds and with a wrong pin fails before any application byte.
    - P2: `cli reference` on `test_1000x1300.png` + tiled assembly (`execute_inprocess`) equality.
    - P3: worker `--diag` runs and prints no secret (scan output for the join secret and `MDC1.`).
    - P4: headless 512×512 job with 2 enrolled workers (round_robin) → `output_correct: true`; the coordinator console contains `ACCEPT`, `HELLO`, `WELCOME`, `TASK_ASSIGN`, `TASK_RESULT` and each worker console `CONNECT`, `TLS`, `WELCOME`, `TASK_ASSIGN`, `TASK_RESULT` lines, all with valid timestamps.
    - P5: same job with a crashing and a dropping worker → correct; coordinator console contains `TIMEOUT` or `STATE …DEAD` lines.
    - P6–P9: `hetero5` small job with the phase's policy → correct; `attempt_sent` events contain the phase's new fields (P6: `n_tiles`, `est_rtt_s`, `est_bw_bytes_per_s`; P7: `predicted_R`; P8: `predicted_energy_j`; P9: `cost`, `purpose`). P7 uses `round_robin` with single-tile chunks on a 1024×1024 image so that every worker in `hetero_faulty6` builds a history.
    - P10: `hetero_malicious6` with `verification.base_prob=1.0` → quarantine event present, output correct.
    - P11: start the dashboard on a free port; raw-socket HTTP checks (using `tests/helpers/http_client.py`, never `http.client`/`urllib`): security headers present, 401 without session, 403 without CSRF header, 403 on foreign Origin, 400 on foreign Host, websocket upgrade refused without session, accepted with session + origin and first message is a snapshot.
    - P12: build the worker zip; scan it for `MDC1.`, `PRIVATE KEY`, `devices.json`; zip is byte-identical when built twice.
    - P13: `run_matrix.py --dry-run` on every experiment config; run e1 with 1 repetition on a tiny image; `plots.py` produces files.
    - P14: README quick-start commands executed in a temporary copy of what git would ship (`git ls-files --cached --others --exclude-standard`) with a fresh `HOME`, free ports and `--headless --exit-after-job` added; `docs/REQUIREMENTS_COMPLIANCE.md` references only files and line ranges that exist.
18. **Report**: print a table (step, status, duration, notes), write `runs/gates/phase-N.json`, append a summary block (date, branch, Python version, table, test counts, coverage) to `PROGRESS.md`, and print `PHASE N GATE: PASS` or `PHASE N GATE: FAIL (step X)`. The gate lists every `forbidden-ok` and `nosec` exception so they get reviewed.

Coverage thresholds `T(N)`: phases 0–3 → 70 %, phases 4–7 → 80 %, phases 8–14 → 85 % (branch coverage enabled).

### G.3 Required tests per phase (in addition to the phase's own "Tests" list)

Minimum test functions per phase (parametrized cases count once; these are floors, not targets): P0 ≥ 80, P1 ≥ 160, P2 ≥ 80, P3 ≥ 70, P4 ≥ 60, P5 ≥ 30, P6 ≥ 22, P7 ≥ 16, P8 ≥ 16, P9 ≥ 20, P10 ≥ 22, P11 ≥ 70, P12 ≥ 10, P13 ≥ 11, P14 ≥ 3. The gate prints the count of test functions added by the phase.

| Phase | Must exist and pass |
|---|---|
| 0 | config: defaults equal `default.yaml`, overrides, unknown key rejected (with suggestion), type error rejected, every range check, insecure combos refused; EWMA; ids from `secrets`; events JSONL format, reserved field names refused, subscribers, thread safety; `wait_event` returns on set/timeout and never swallows cancellation (300 start/stop loop); state-dir permissions; NetLog format (timestamp regex `^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3}  NET  `), levels, colour on/off/`NO_COLOR`, throttling, redaction of secrets and join codes, sanitization of control characters; static scans clean; requirements check clean |
| 1 | protocol round trips (all types), byte-by-byte delivery, real loopback 10 MB transfer, limits, integrity; fuzz: random bytes into `decode_frame`/validators only ever raise `ProtocolError`/`ValidationError`/`IntegrityError` (never other exceptions, never hang, peak memory bounded via `tests/helpers/memory.peak_extra_bytes`); NaN/Infinity/`1e999`/duplicate keys/huge ints/deep nesting/oversize string rejected; decompression bomb rejected with bounded memory; TLS: pin ok, wrong pin aborts before app data, plaintext client fails, TLS < 1.2 refused; auth: replayed HELLO rejected, reflected proof rejected, wrong fp rejected, swapped nonces rejected; enrollment: perms, atomic write, lock file, revoke, rotate, list hides secrets, tampered/oversize join code rejected, join file with group/world permissions refused; redaction (component matching, `MDC1.` and PEM masking, LogRecordFactory catches records sent to foreign handlers) |
| 2 | kernel vs naive reference; pinned SHA-256 of a reference output; tiling exactness (property-based, ≥ 200 hypothesis examples); DAG readiness, invalidation cascade, epochs reject stale attempts, `replace_result`; params out of range or of the wrong exact type (bool/float/numpy scalar) rejected by kernels called directly; deadlines raise `TaskTimeLimitError`; json result validators; CLI reference/compare/bench |
| 3 | battery parsers (termux incl. `UNPLUGGED`, sysfs incl. Mains online = charging, mock drain); corruption function (plausible, same shape/dtype, sha computed after corruption, collusion key gives identical corruption); shaper math; lab-mode gating; CONTROL ignored without permission; join file permission refusal; `--join-code` other than `-` refused; unknown task kind rejected; worker-side limit enforcement (min with WELCOME limits); beacon fp filter, oversize datagram ignored, rate limit; no listening TCP socket (Linux `/proc/net/tcp*` inode check, else skip with reason); battery floor; root refusal; answers PING while computing; reconnect after stub restart with backoff; REJECT reactions and exit codes; NET lines for connect/TLS/HELLO/WELCOME/TASK_*/RECONNECT |
| 4 | e2e basic (local + round_robin); **R3**: 6 workers at once complete a job, a client stalled mid-frame does not delay other workers' PONGs (max PONG gap stays < 2 × ping interval) and the loop never blocks > 100 ms (loop-lag probe); connection flood; per-IP limit; slowloris closed after handshake timeout; mid-frame stall closed after idle timeout; auth-failure ban and recovery; result from wrong worker rejected; unsolicited results → disconnect; trusted-local spoof rejected (non-loopback or non-local credential); live revocation closes session; shutdown closes every connection even under pre-3.12 `wait_closed` semantics; **R2**: coordinator binds to `--bind <lan_ip>` and a worker connects to that address (skip only when the machine has no non-loopback IPv4, recorded); **R6**: both consoles contain the P4 lines |
| 5 | e2e failures (crash, drop, SIGSTOP/SIGCONT, flaky); all-workers-fail → local fallback completes; no duplicate DONE; late result rules; error backoff (no hot loop: < 50 attempts per worker per 10 s while it returns errors); e2e ×3 |
| 6 | netestimator math, hostile values (negative/NaN/huge compute_ms, faked echoed `t_c`) ignored or clamped; probe in background, timeout path; chunking rules; real-process chunk-size difference |
| 7 | reputation properties (always in (0,1), monotonic responses, decay), λ behaviour (`−ln(1−p)/T` with clamps, default until 3 attempts, late result counted once), R decreases with predicted time |
| 8 | energy formulas, budget fixed at first sight, charging/unknown battery = no budget, battery floor, local exemption, ledger commit/charge/failed-attempt charge, measured-energy integration with caps, hostile battery values |
| 9 | policy decisions (α extremes, energy, replication count and cost order, never two copies on one worker), MILP vs greedy (if pulp), pulp 3/4 shim, perf smoke |
| 10 | verifier unit tests; e2e malicious (detect, quarantine, repair, verification-off negative control); collusion test (two workers with identical corruption → both struck); quarantine survives reconnect; local takeover when no remote worker is ACTIVE; e2e ×3 |
| 11 | HTTP parser/router unit tests and fuzz; RFC 6455 vectors; dashboard API/state; 401 without session (HTTP + websocket); login rate limit; CSRF missing/wrong → 403; bad/`null` Origin → 403; bad Host → 400; security headers + CSP without `unsafe-inline`; path traversal → 400/404; demo control 403 when not lab mode; non-loopback without TLS refuses to start; no stack trace in error bodies; UI static checks (ids, sinks, both themes meet WCAG AA, no external URLs); one integration test against a real coordinator; NET lines for WS open/close and 4xx |
| 12 | worker zip contents/secret scan/determinism; `--diag` outputs contain no secrets (worker and coordinator); calibration fit on synthetic data (exact recovery for two unknowns, too few samples refused) |
| 13 | experiment config parsing; dry run; CSV schema; CI computation against a hand-computed example; resume skips finished runs |
| 14 | full gate ×3; soak; README quick start in temp copy; docstring/typing quality test; compliance doc references valid |

### G.4 Forbidden-pattern scanner (`scripts/check_forbidden.py`)

Scan `mdc/`, `scripts/`, `experiments/` (Python, via the **AST** so that `asyncio.create_subprocess_exec(` is not mistaken for `exec(`) and `mdc/dashboard/static/` (JS/HTML/CSS, via regex). `TESAR_BUILD_SPEC.md` is excluded from every scan. Fail on:

- Python: `import pickle`, `marshal`, `shelve`, `eval(`, `exec(`, `__import__(`, `yaml.load(` (only `safe_load`), `shell=True`, `os.system(`, `os.popen(`, `tempfile.mktemp(`, any world-writable `chmod` mode, `ssl.CERT_NONE` or `check_hostname = False` outside `mdc/common/tls.py`, `import random` / `random.` in `auth.py`, `tls.py`, `credentials.py`, `ids.py`, `ratelimit.py`, `enrollment.py`, `dashboard/auth.py`, `==`/`!=` comparisons on names whose underscore-separated components include `mac|digest|token|secret|proof|fingerprint` (must use `hmac.compare_digest`; ALL_CAPS constants are exempt, e.g. `len(secret) != SECRET_BYTES`), `assert ` in non-test code under `mdc/`, logging calls whose arguments contain variables named `secret|token|join_code`, `TODO|FIXME` in security-critical modules, calls to the builtin `print` (AST `Call` whose function is the name `print`, so `fingerprint(` never matches) in `mdc/` outside `__main__.py` modules, `cli.py`, `calibrate.py`, `coordinator/diag.py`, `policies/milp_offline.py` (its CLI) and `common/netlog.py` (startup banners are printed by the `__main__` modules).
- JS/HTML: `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write`, `eval(`, `new Function(`, `setTimeout("`, inline `on[a-z]+=` attributes, `<script>` blocks with inline code, `style=` attributes in HTML, any `http://` or `https://` URL (no external resources; the SVG namespace string `http://www.w3.org/2000/svg` in `favicon.svg` and in `createElementNS` calls is the single allowed exception, marked `forbidden-ok`).
- Repository: files containing `MDC1.` followed by base64url (join codes) or `-----BEGIN .*PRIVATE KEY-----` outside `tests/fixtures/` (generated at test time, git-ignored). Skip `.git`, `.venv`, `runs/`, `dist/`.

An exception requires an inline comment `# forbidden-ok: <reason>` (Python), `// forbidden-ok: <reason>` (JS) or `<!-- forbidden-ok: <reason> -->` (HTML/SVG) on the same line.

### G.5 Continuous integration (`.github/workflows/ci.yml`)

On push and pull request: matrix Python 3.11 and 3.12 on `ubuntu-latest`, `permissions: contents: read`; install with `pip install --require-hashes -r requirements.lock` plus `requirements-dev.txt`; `python scripts/make_test_images.py`; run `python scripts/phase_gate.py --phase $(cat .phase)`; upload `runs/gates/` and test logs as artifacts (`if: always()`). `.pre-commit-config.yaml`: ruff, ruff-format, `check_forbidden.py`, `check_requirements.py`.

### G.6 Rules for Claude Code when the gate fails

1. Fix the cause; never weaken a test, threshold, lint rule or security default to get a pass.
2. If a test is genuinely wrong, fix the test and explain why in DECISIONS.md.
3. Flaky e2e tests are bugs: find the race (usually missing awaits, timeouts too tight for CI, port reuse, or a workload that is too short on a fast CPU) instead of adding retries. Diagnose hangs with a watchdog that dumps all thread stacks and asyncio tasks.
4. Report the final gate table to the developer at the end of each phase.

### G.7 Requirements check (`scripts/check_requirements.py`)

A static check of the lab requirements, run in every gate and by pre-commit, printing one line per requirement (`R1 PASS …`):
- **R1:** no import (AST) of any forbidden networking/web package (rule 0.1.15 list, plus `http.server`, `socketserver`, `urllib.request`, `http.client`, `xmlrpc`, `asyncore`, `smtplib`, `ftplib`) anywhere in `mdc/`, `scripts/`, `experiments/`; none of those package names in `requirements*.txt` or the lock files; phase-aware existence checks: from Phase 1 a `socket.socket(` call (`detect_lan_ip`) and `asyncio.open_connection` via `tls.py`; from Phase 3 the UDP beacon listener socket; from Phase 4 `asyncio.start_server(` in `coordinator/server.py` and the UDP beacon sender; from Phase 11 `asyncio.start_server(` in `dashboard/httpserver.py`.
- **R2:** the literals `"127.0.0.1"`, `"localhost"` and `"::1"` appear in `mdc/` only in an explicit allow-list (`local_worker.py`, `config.py` dashboard default, `server.py` loopback check helpers, `worker/__main__.py` and `worker/worker.py` `--local`/`--insecure-dev` loopback handling, `dashboard/auth.py` allowed-host list, `beacon.py` fallback) — any new occurrence fails with the file and line; `network.coordinator_bind` default is not loopback; the worker CLI exposes `--coordinator` (from Phase 3) and the coordinator CLI `--bind/--port` (from Phase 4).
- **R6:** every module under `mdc/` that opens, accepts, reads from or writes to a socket (detected by calls to `start_server`, `open_connection`, `create_datagram_endpoint`, `socket.socket`, `read_frame`, `write_frame`) also references `netlog`/`NetLog`. Exempt (documented in the script): `common/protocol.py` and `common/tls.py` (pure helpers; their callers log), `coordinator/diag.py` (prints its own diagnostic report) and everything under `tests/`.
- R3, R4, R5 are behavioural and are verified by tests (`test_concurrency.py`, protocol tests, failure e2e tests); the script prints which tests cover them.

## 7. Core data models (coordinator side)

Implement as `@dataclass`es. Field names are part of the spec because the dashboard and experiment code depend on them.

### 7.1 `WorkerRecord` (`registry.py`)

```
worker_id: str               # device id issued at enrollment (from the join code)
name: str
platform: str
device_class: str            # "phone" | "laptop"
trusted: bool                # True only for the local worker
slots: int
session_id: str | None
state: WorkerState           # CONNECTING, PROBING, ACTIVE, SUSPECT, DEAD, QUARANTINED, LEFT
last_pong_t: float           # coordinator monotonic
bench_ms_per_unit: float     # from HELLO, then refined by EWMA of observed compute
battery: dict
inflight: dict[str, Attempt] # attempt_id -> Attempt
completed: int
failed: int
wrong: int
strikes: int
verified_ok: int
energy_spent_j: float        # model-estimated energy for current job
energy_measured_j: float     # from battery current sampling, if available
joined_t: float
```
Later phases add fields where they need them (record each in DECISIONS.md), e.g. `peer_ip`, `color_index` (dashboard), `trusted_verified` (Phase 10), `cooldown_until` / `error_streak` (Phase 5 error backoff), `energy_committed_j`, `budget_j`, `battery_start` (Phase 8). Names above are fixed; additions must not rename them.

State machine (log every transition as an event):
```
CONNECTING --HELLO ok--> PROBING --probe done/timeout--> ACTIVE
ACTIVE --no pong > suspect_after_s--> SUSPECT --pong--> ACTIVE
SUSPECT --no pong > dead_after_s--> DEAD (reassign in-flight)
any --TCP closed--> DEAD (reassign in-flight)
ACTIVE/SUSPECT --strikes >= threshold--> QUARANTINED (never scheduled again this run)
any --BYE--> LEFT
DEAD --same worker_id reconnects--> CONNECTING (new session, same reputation)
QUARANTINED --reconnects--> QUARANTINED (connection accepted, never scheduled)
```
SUSPECT workers receive **no new tasks**, but their in-flight tasks are not yet reassigned.

### 7.2 Job model (`job.py`)

```
TaskNode:
  task_id: str                  # e.g. "s1_r03_c05" (stage1 row 3 col 5), "s2_r03", "final"
  stage: int                    # 1 = tile compute, 2 = row stats, 3 = final (always local, in-process)
  kind: str                     # "img_tile" | "row_stats" | "synthetic"
  deps: list[str]
  status: TaskStatus            # PENDING, READY, RUNNING, DONE, VERIFYING, INVALIDATED, FAILED
  work_units: float             # for cost model
  input_bytes_est: int
  output_bytes_est: int
  result: object | None         # numpy array or dict
  result_sha256: str | None
  produced_by: str | None       # worker_id that produced the accepted result
  verified: bool
  attempts: list[str]           # attempt ids
  row: int | None, col: int | None   # grid position (stage 1/2)
  params: dict                  # kernel params for this task
  epoch: int                    # bumped on every invalidation of this task

Chunk / Attempt:
  attempt_id: str
  task_ids: list[str]           # a chunk can cover several stage-1 base tiles (adaptive chunking)
  worker_id: str
  purpose: "primary" | "replica" | "verify" | "tiebreak"
  sent_t, result_t: float | None
  predicted_s: float
  timeout_s: float
  status: "inflight" | "ok" | "error" | "timeout" | "lost" | "cancelled" | "late" | "rejected"
  bytes_in, bytes_out: int
  compute_ms, queue_ms: float | None
  task_epochs: dict[str, int]   # epoch of each task when the attempt was sent
  timed_out: bool               # history flag: it timed out at some point (a late result may still be accepted)
  status additionally: "late_accepted"
```

The `Job` holds `tasks: dict[str, TaskNode]`, `attempts: dict[str, Attempt]`, the tiling geometry, start/end times, the policy name and parameters, and helper methods: `ready_tasks()`, `mark_done(task_id, result, worker_id)`, `invalidate(task_id)`, `replace_result(task_id, result, worker_id)`, `attempt_is_current(attempt)`, `is_complete()`.

Invalidation semantics (needed for Phase 10 taint repair, built in Phase 2):
- `invalidate(t)`: `t` becomes INVALIDATED (runnable again); every **transitive** dependent that had a result or was running loses it and becomes PENDING (so `final` is re-run). Every affected task's `epoch` is bumped.
- `attempt_is_current(a)` is false if any task's epoch changed since `a` was sent: a stage-2 result computed from a since-corrected tile can never be accepted.
- `replace_result(t, ...)` keeps `t` DONE with the corrected result and invalidates only its dependents.
- VERIFYING counts as "dependency satisfied" (optimistic execution, Phase 10).

A task becomes READY when all deps are DONE. Stage-3 `final` is executed in-process by the coordinator (assembly), never scheduled.

---

## 8. Compute tasks (exact algorithms)

### 8.1 Integer image pipeline (`tasks/image_pipeline.py`)

Input: 2-D `uint8` grayscale array. All intermediate math in `int32`/`int64`, results `uint8`. **Valid** convolution only (output shrinks), so tile results can be stitched exactly.

```
box_blur_valid(img, r):
    # output[y, x] = floor(sum of (2r+1)x(2r+1) window centered at (y+r, x+r)) / (2r+1)^2)
    # Implement with a 2-D summed-area table (np.cumsum along both axes on int64, padded with a zero row/col).
    # Output shape: (H - 2r, W - 2r). Use integer floor division (//).

sobel_valid(img):
    # gx kernel [[-1,0,1],[-2,0,2],[-1,0,1]], gy kernel [[-1,-2,-1],[0,0,0],[1,2,1]]
    # Implement with numpy slicing (no scipy). Output shape (H-2, W-2).
    # magnitude = min(255, |gx| + |gy|)   (L1 magnitude keeps it integer)

pipeline_valid(img, r, iters):
    x = img
    repeat iters times: x = box_blur_valid(x, r)
    return sobel_valid(x)

halo(r, iters) = r * iters + 1      # total shrink per side
```

Reference whole-image result: pad the full image with **edge replication** by `halo` on all sides (`np.pad(mode="edge")`), then run `pipeline_valid`. The result has the original image's shape. This is the ground truth used by tests and by `mdc.cli reference`.

### 8.2 Tiling (`tasks/tiling.py`)

- Base grid: tile edge `T = base_tile`. Image H×W → `rows = ceil(H/T)`, `cols = ceil(W/T)`. Edge tiles may be smaller.
- `padded = np.pad(image, halo, mode="edge")` computed once by the coordinator.
- Input for a rectangle covering base tiles in row `r`, columns `c0..c1` (inclusive): core region `y0 = r*T`, `y1 = min((r+1)*T, H)`, `x0 = c0*T`, `x1 = min((c1+1)*T, W)`; input slice = `padded[y0 : y1 + 2*halo, x0 : x1 + 2*halo]` (indices in padded coordinates are shifted by `halo`, which cancels out as written). Output shape = `(y1-y0, x1-x0)`.
- A chunk is always a **horizontal run of contiguous base tiles in one row** (rectangle). Provide `split_chunk_output(chunk_output, c0, c1)` that slices the output back into per-base-tile arrays so each stage-1 TaskNode stores its own result.
- `assemble(results_by_tile)` places tile outputs into the full output image.
- Tests must prove: for random images (various sizes including non-multiples of T), random r ∈ {1,2,3}, iters ∈ {1..4}, and random chunkings, assembled output **equals** the reference **byte for byte**.

### 8.3 Row statistics (`tasks/row_stats.py`) — stage 2

Task `s2_rXX` depends on all stage-1 tasks in row XX. Input: the row strip (assembled stage-1 outputs of that row, `uint8`). Output (`json_result`): `{"hist": [256 ints], "edge_pixels": int, "pixels": int}` where `edge_pixels = count(x >= edge_threshold)`. Small and cheap; it exists to create **partial dependencies** in the DAG and to demonstrate taint propagation (if a stage-1 tile is found wrong later, its row's stage-2 result must be invalidated and recomputed).

### 8.4 Final assembly (stage 3, in-process)

Depends on all stage-2 tasks (and therefore all stage-1). Assemble the output image, save `output.png`, compute global edge density = Σedge_pixels / Σpixels, save `report.json` (see Section 11.3).

### 8.5 Synthetic task (`tasks/synthetic.py`)

For controlled experiments without images. Params `{seed: int, chain_len: int}`; "seed bytes" = the seed as 8 big-endian bytes (`0 ≤ seed < 2^63`); seeds of a synthetic job are `experiment.seed * 1_000_003 + i`; synthetic tasks are never chunked. `h = sha256(seed bytes)`; repeat `chain_len` times `h = sha256(h).digest()`; result `{"digest": hex}`. Deterministic. `work_units = chain_len / 1000`. Synthetic jobs have independent tasks plus one final aggregation (XOR of digests) — no stage 2.

### 8.5a Kernel safety (`tasks/errors.py`, `tasks/base.py`)

Every kernel (`box_blur_valid`, `pipeline_valid`, `reference`, `hash_chain`, `row_stats`) checks its parameters against `TaskLimits` itself, with **exact** `int` type checks (bools, floats and numpy scalars are rejected), so a direct call is as safe as a call through the registry. Long kernels check an optional `deadline` (monotonic time) between blur iterations and every 10 000 hashes and raise `TaskTimeLimitError` (`error: "time_limit"`); the worker supplies the deadline from `--task-max-s`. `TaskError`/`TaskTimeLimitError`/`check_deadline` live in `tasks/errors.py` to avoid an import cycle with `base.py`. Image loading/saving (Pillow) lives in `coordinator/job_builder.py`, never in `mdc/tasks` (phones have no Pillow), and applies S.9.8 there.

### 8.6 Cost model (`tasks/base.py`)

```
img_tile work_units = (core_h * core_w / 1e6) * blur_iterations * (2r+1)  # roughly proportional to compute
row_stats work_units = pixels / 1e7
synthetic work_units = chain_len / 1000
```
`bench_ms_per_unit` (from `tasks/benchmark.py`): run a fixed img_tile task (256×256 core, r=2, iters=4) 5 times after one warm-up, take the median ms, divide by its work_units. Store it; the coordinator refines it with EWMA (α=0.3) of observed `compute_ms / work_units` per worker per kind (keep a separate estimate per kind; fall back to the benchmark value).

Predicted compute time on device d: `compute_s(task, d) = work_units * ms_per_unit[d][kind] / 1000`.

---

## 9. Phases

Every phase lists: goal, files, detailed requirements, tests, manual check, acceptance criteria.

---

### Phase 0 — Project skeleton

**Owner:** Taeen · **Branch:** `phase-00-skeleton` · **Requirements touched:** R2 (configurable addresses), R6 (NetLog module)

**Goal:** a clean, installable repository with config, logging (including the console network logger), event logging, documentation stubs and the complete quality/security/compliance tooling that every later phase relies on.

**Starting point:** the repository contains only `TESAR_BUILD_SPEC.md` (and possibly `README.md`/`LICENSE` created by GitHub) on `main`. If the local folder is not yet a git repository: `git init -b main`, `git remote add origin https://github.com/mashfikuzzaman-2023415968-cell/TESAR.git`, if the remote already has commits, `git fetch origin && git checkout -B main origin/main` (untracked local files such as the spec are kept; move a same-named file aside first; never overwrite remote history), commit the spec on `main` if it is not there yet, push `main`, then create the phase branch.

**Do:**
1. Create the full directory tree from Section 3 with placeholder modules containing a one-paragraph docstring that says what the module will hold and in which phase (no placeholder code).
2. `pyproject.toml` (package `tesar-live`, `requires-python = ">=3.11"`, MIT, authors Taeen and Sara, `dependencies = ["numpy"]`, optional extra `coordinator` = the coordinator packages, `package-data` for `mdc/dashboard/static/*`) with the pytest/ruff/mypy/coverage/bandit configuration from G.1–G.2.
3. `requirements*.txt` (Section 2) and the two lock files (uv command from Section 2). `.gitignore` (Section 3). `LICENSE` (MIT, "Copyright (c) 2026 Taeen and Sara").
4. `configs/default.yaml` exactly as Section 5; `mdc/common/config.py` (dataclasses with the defaults, deep merge, `--set` overrides, unknown-key/type/range validation, `check_security`, `load_config(path=None, overrides=[], cli=None)`, `dump_effective(cfg) -> str` redacted).
5. `mdc/common/logging_setup.py`: `setup_logging(level, logfile=None, max_bytes=5 MB, backups=3)` → console + rotating file, format `%(asctime)s %(levelname)s [%(name)s] %(message)s`, files created 0600 inside a 0700 dir. Installs the redacting `LogRecordFactory` (Phase 1 adds the redaction rules; Phase 0 provides the hook).
6. `mdc/common/netlog.py` — the console network logger exactly as Section 6.5 (format, arrows with ASCII fallback, levels, colour rules, throttling, redaction hook, `--net-log`/`--no-color` helpers `add_netlog_args(parser)` and `netlog_from_args(args, role)`). It is complete in Phase 0 even though the first network call sites arrive in Phase 1.
7. `mdc/common/events.py`: `EventLogger(path | None)` with `emit(type: str, **fields)`, writing one JSON object per line with `t` (monotonic seconds since the logger was created/reset), `wall` (ISO-8601 UTC) and `type`; refuses reserved field names (`t`, `wall`, `type`); in-memory ring of the last 1000 events; `subscribe(callback)`/`unsubscribe`; a broken subscriber is logged and never breaks the caller; thread/async safe with a lock, and callbacks are invoked **outside** the lock so a subscriber that emits cannot deadlock.
8. `mdc/common/ewma.py`: `class EWMA(alpha, initial=None)` with `update(x)`, `value`, `count`; rejects non-finite samples.
9. `mdc/common/ids.py`: `new_id(prefix)` built on `secrets.token_hex` (never `random` for ids on the wire). The worker's persistent identity is the `worker_id` inside its join code (issued at enrollment, Phase 1/S.4).
10. `mdc/common/timeutil.py`: `monotonic()`, `wall_iso()`, and **`wait_event(event, timeout) -> bool`** built on `asyncio.wait` (never `asyncio.wait_for`), which never hides the caller's cancellation (CPython gh-86296 on Python ≤ 3.11). Every looping wait in the code base uses it.
11. `mdc/common/statedir.py`: `ensure_private_dir(path)` (create 0700, refuse if group/world-accessible and owned by someone else), `write_private_file(path, data)` (atomic: temp file in the same dir + `os.replace`, mode 0600), `check_private_file(path)` (refuse group/world-readable secret files with a message explaining `chmod 600`), each degrading gracefully on platforms without POSIX permissions (documented).
12. Docs stubs: README (one-paragraph summary, team, quick-start placeholder), PROGRESS.md (template: per phase → owner, branch, built, tested, gate table, known issues), DECISIONS.md (format line), OBSERVATIONS.md with this template:
   ```
   ## <date> — <short title>
   - Environment: (network name/type, devices, OS versions)
   - What happened:
   - How we detected it:
   - Fix/workaround:
   - Research relevance (does the paper's model capture this?):
   ```
   plus `SECURITY.md`, `docs/SECURITY_DESIGN.md` and `docs/TESTING.md` stubs.
13. `scripts/make_test_images.py`: deterministic (seeded numpy) test images: `test_512.png`, `test_1024.png`, `test_2048.png`, `test_1000x1300.png` (1000 wide × 1300 high — neither side a multiple of the 128-px tile). Gradients + random shapes + noise so edges exist. Idempotent (skips existing identical files).
14. **Quality, security and compliance tooling (complete now; it runs on whatever exists):** `scripts/phase_gate.py` (G.2 — all steps; steps that refer to modules not built yet run on what exists; `PHASE_CHECKS[0]`), `scripts/check_forbidden.py` (G.4), `scripts/check_worker_isolation.py`, `scripts/check_requirements.py` (G.7), `.pre-commit-config.yaml`, `.github/workflows/ci.yml` (G.5), `.phase` (written as `0` at the end of the phase), `tests/conftest.py` (fixtures that already make sense: `tmp_state_dir` (directory and permissions only; Phase 1 adds the certificate and `devices.json`), `free_port`, `lan_ip`, gate-results writer, asyncio leak detector), and the Phase-0 security controls from S.12.

**Tests:** `test_config.py`, `test_common.py`, `test_netlog.py`, `test_requirements_compliance.py` (R1/R2/R6 static parts on the current tree), `security/test_sec_static.py`, `security/test_sec_config.py` — covering everything in G.3 row 0.

**Manual check:** `python -c "from mdc.common.netlog import NetLog; n=NetLog('coord','normal','always'); n.local('0.0.0.0:50010','LISTEN',tls='on')"` prints one coloured, timestamped line; `--no-color` equivalent prints it plain.

**Acceptance:** `pip install -r requirements-dev.txt` works; `python -c "import mdc"` works; test images generated; `python scripts/phase_gate.py --phase 0` prints `PHASE 0 GATE: PASS`; PR opened.

---

### Phase 1 — Protocol and authentication

**Owner:** Taeen · **Branch:** `phase-01-protocol-auth` · **Requirements touched:** R1 (sockets, TLS), R4 (protocol), R5 (integrity, authentication), R6 (handshake NET lines in test helpers)

**Goal:** a robust, tested framing layer, TLS with pinning, device enrollment, strict validation and the mutual-authentication handshake. This is the security foundation; it gets the most tests of any phase.

**Do:**
1. Implement everything in Section 6.1–6.2 in `protocol.py`: constants for every message type, `Message`, the error hierarchy, `FrameLimits`, `read_frame`, `write_frame`, `encode_frame`, `decode_frame`, `pack_array`, `unpack_array`, `safe_decompress`, `sha256_hex(bytes)`, `strict_json_loads`. Document the frame format at the top of the module with an ASCII diagram and the reasons for a length prefix.
2. `unpack_array` verifies `sha256` against the decompressed bytes and raises `IntegrityError` on mismatch (this is **transport integrity**, distinct from computational correctness in Phase 10).
3. `auth.py`: `make_nonce()`, `worker_auth(secret, nonce_c, nonce_w, worker_id, fp)`, `coordinator_proof(...)`, `verify_*` using `hmac.compare_digest`, with the length-prefixed message construction and domain-separation labels from S.3.
4. The Phase-1 security controls from S.12: `tls.py` (server/client contexts, pinning helper `connect_pinned(host, port, fp, timeout)` returning streams only after the pin matched), `coordinator/certs.py`, `validation.py` (one validator per message type, `TASK_KINDS` whitelist and param schemas), `credentials.py` (join codes, join-file reading with permission check), `coordinator/enrollment.py` (registry with atomic writes + lock file, enroll/revoke/rotate_secret/list, `reload_if_changed()`), `coordinator/security_log.py`, `redact.py` (name-component matching: a key is secret if a component split on `_ - .` is `secret|token|password|passphrase|proof`, if it is exactly `auth`, or if its last component is `key`; values containing `MDC1.` codes or PEM private keys are masked everywhere — so `auth_fail_limit` and `key_path` stay readable), `safe_names.py` (`is_valid_name`, `sanitize_for_log`).
5. `detect_lan_ip()` in `coordinator/beacon.py` (UDP-connect trick to `8.8.8.8:80` without sending; fall back to the first non-loopback interface address from `socket.getaddrinfo(socket.gethostname())`; last resort `127.0.0.1` with a loud warning) — needed now because `cli enroll` writes the coordinator address into join codes. It takes an optional `NetLog` and prints a local `LAN_IP` line (address and detection method), so `beacon.py` already satisfies the R6 static check (G.7) from Phase 1.
6. `mdc/cli.py`: `enroll`, `revoke`, `rotate-secret`, `list-devices`, `show-fingerprint`, `rotate-cert` (S.4), each printing a short, friendly confirmation and never a secret.
7. `docs/PROTOCOL.md`: frame diagram, every message with an example JSON header, the handshake sequence diagram (ASCII), error handling rules, and a sample of the NET console lines each step produces. `docs/SECURITY_DESIGN.md` written from Section S.
8. `tests/helpers/memory.py` (`peak_extra_bytes`, correct even when `PYTHONTRACEMALLOC` is already on), `tests/helpers/messages.py`, `tests/helpers/handshake.py`.

**Tests (`test_protocol.py`, `test_auth.py`, property and security files):**
- Round trip for every message type with and without payload.
- Large payload (10 MB) round trip through an in-memory `asyncio.StreamReader` (`feed_data`) and through a real loopback TCP connection.
- Partial delivery: feed a frame byte-by-byte; `read_frame` still works.
- Bad magic, oversize header, oversize payload → `ProtocolError` after reading only 12 bytes.
- `pack_array`/`unpack_array` with zlib and none, several dtypes/shapes; tampered payload → `IntegrityError`.
- Auth: correct secret passes, wrong secret fails, wrong worker_id fails, swapped nonces fail, different fingerprint fails, coordinator proof cannot be reused as a worker auth (domain separation).
- Plus every Phase-1 test listed in Section G.3. Fuzz tests use 250 Hypothesis examples each (150 for the async stream fuzzer) so the slowest stays well inside the 60 s timeout.

**Acceptance:** all tests pass; PROTOCOL.md and SECURITY_DESIGN.md complete; gate PASS.

---

### Phase 2 — Compute tasks, tiling, DAG

**Owner:** Taeen · **Branch:** `phase-02-tasks-dag` · **Requirements touched:** see Section 0.4

**Goal:** correct, deterministic compute kernels and the job graph, all testable without networking.

**Do:**
1. Implement Section 8 fully: `image_pipeline.py`, `tiling.py`, `row_stats.py`, `synthetic.py`, `benchmark.py`, `base.py` (a `TASK_KINDS` registry mapping kind → `execute(params, input_array) -> (output_array | None, json_result | None)` and `work_units(...)`).
2. `coordinator/job.py` and `coordinator/job_builder.py`:
   - `build_image_job(cfg) -> Job`: load image (Pillow, convert "L"), compute halo, padded image, base grid, create stage-1 TaskNodes (one per base tile, deps=[]), stage-2 TaskNodes per row (deps = all stage-1 tiles in that row), stage-3 `final` (deps = all stage-2).
   - `build_synthetic_job(cfg) -> Job`.
   - Methods to produce the **input array + params** for a chunk of stage-1 tasks, and for a stage-2 task (assemble the row strip from stage-1 results).
3. `mdc/cli.py` commands:
   - `python -m mdc.cli reference --image IMG --r 2 --iters 8 --out ref.png` (whole-image reference).
   - `python -m mdc.cli compare a.png b.png` (prints identical / number of differing pixels).
   - `python -m mdc.cli bench` (prints this machine's `ms_per_unit`).

**Also:**
- `tasks/errors.py` and kernel self-checks with deadlines (Section 8.5a); `TaskLimits` built from `security.max_task_params`.
- `job_builder.execute_inprocess(job, ...)`: runs a whole job through the same Attempt/registry path as a distributed run, without sockets (used by tests, the P2 gate check, `mdc.cli` and later the local baseline).
- `test_image_pipeline.py` pins the SHA-256 of a reference output computed on the development machine; the same hash must be reproduced on ARM phones (checked in the final manual tests).
- `python -m mdc.cli reference --check-hash` recomputes the pinned reference output and prints `MATCH`/`MISMATCH` (used on phones to prove cross-platform determinism).
- Extra test files: `test_tasks.py`, `test_cli.py`, `security/test_sec_kernels.py`.

**Tests:**
- `test_image_pipeline.py`: blur on a constant image stays constant; blur output shape; sobel on constant image is 0; known small hand-computed example (write a naive double-loop reference implementation in the test and compare on random 20×20 arrays).
- `test_tiling.py`: the exactness property from 8.2 over many random cases (use a seeded RNG; at least 30 cases), including chunks of 1..max tiles and edge tiles.
- `test_synthetic.py`: determinism and known digest for a tiny chain.
- `test_dag.py`: readiness logic; invalidation cascades (invalidate a stage-1 tile → its row's stage-2 becomes not-DONE and `final` not complete); `is_complete`.

**Acceptance:** tests pass; `cli bench` prints a sensible number; `cli reference` produces an edge image that looks right.

---

### Phase 3 — Worker node and discovery

**Owner:** Taeen · **Branch:** `phase-03-worker` · **Requirements touched:** see Section 0.4

**Goal:** a worker that can be started on a laptop or phone, finds the coordinator, authenticates, stays responsive, executes tasks, and supports fault injection.

**CLI:** `python -m mdc.worker (--join-file PATH | --join-code - | env MDC_JOIN_CODE) [--coordinator HOST:PORT] [--name NAME] [--slots N] [--max-cpu-slots N] [--prefetch N] [--device-class phone|laptop] [--battery auto|termux|sysfs|mock] [--mock-battery-pct 80] [--mock-drain-pct-per-min 0.5] [--min-battery 15] [--task-max-s 120] [--idle-timeout-s 30] [--battery-interval-s 2] [--discovery-port 50000] [--multicast-group 239.255.77.77] [--local] [--seed S] [--lab-mode] [--allow-demo-control] [--allow-root] [--insecure-dev] [fault flags] [--log-level INFO] [--log-dir ~/.mdc-worker/logs] [--net-log quiet|normal|verbose] [--no-color] [--diag] [--diag-listen-s 5]`

Security rules for the worker CLI: the join code is read from a file (mode 0600, refuse world-readable files with a clear error), the `MDC_JOIN_CODE` environment variable, or standard input with `--join-code -`; passing secrets as a plain argument is allowed only for the join *file path*, never the secret itself (command lines are visible in process lists). Fault flags and `--allow-demo-control` are **refused unless `--lab-mode` is given**, and lab mode prints a red warning banner. The worker validates every incoming header with `validation.py` and enforces `max_task_params` locally even if the coordinator is misbehaving.

Fault flags (`faults.py`, lab mode only): `--drop-prob P` (accept task, never answer), `--crash-prob P` (exit process immediately on receiving a task), `--crash-after-s S` (exit after S seconds), `--malicious-prob P` (return corrupted output), `--slowdown F` (sleep `(F-1) * compute_time` after computing), `--flaky-mean-s M` (disconnect after an exponentially distributed time with mean M, reconnect after uniform 2–10 s), `--net-delay-ms D`, `--net-bw-kbps B`.

**Do:**
1. `discovery_listener.py`: if `--coordinator` not given, listen on UDP `discovery_port` (bind `""`, `SO_REUSEADDR`, and `SO_REUSEPORT` where available; also join the multicast group with `IP_ADD_MEMBERSHIP` — wrap in try/except since some Android builds refuse). Beacon payload is JSON: `{"type":"MDC_BEACON","v":1,"host":"192.168.0.10","port":50010,"coord_id":"...","name":"...","fp":"sha256:<hex>"}` (≤ 1024 bytes; `fp` is the coordinator certificate fingerprint). Take the first valid beacon whose `fp` equals the pinned fingerprint (S.3 item 7); others are logged as ignored with reason `fp_mismatch`. If nothing is heard within 10 s, print the guidance and fall back to the join-code address exactly as in Section 6.4 (target resolution order).
2. `worker.py` main loop: connect → handle `CHALLENGE` → send `HELLO` (run benchmark once at startup and cache it; include battery) → wait `WELCOME` → run concurrently: (a) message reader loop, (b) battery sampler. On disconnect: reconnect with exponential backoff (1, 2, 4, … max 15 s), keeping the same `worker_id`.
3. Message handling:
   - `PING` → reply `PONG` immediately (the reader loop must never block on compute).
   - `PROBE` → reply `PROBE_ACK` with `received_bytes`.
   - `TASK_ASSIGN` → put into an internal queue; executor (`executor.py`, `ThreadPoolExecutor(max_workers=slots)`) runs `TASK_KINDS[kind].execute` via `loop.run_in_executor`; measure `queue_ms` and `compute_ms` with `time.perf_counter`; apply faults; pack the result; send `TASK_RESULT`.
   - `TASK_CANCEL` → if still queued, remove it; if running, mark to discard the result (threads cannot be killed; just don't send).
   - `CONTROL` → ignored and logged unless the worker was started with `--lab-mode --allow-demo-control`; otherwise apply action (crash = `os._exit(1)`; leave = send BYE and exit; set_malicious/set_slowdown/set_drop update fault settings live).
4. Malicious corruption (must be "plausible", not obviously broken): copy output, choose a random rectangle covering 5–20% of the area, add a random value in [20, 80] modulo 256 to those pixels (or for json results, change `edge_pixels` by ±1–5% and alter the digest for synthetic). Compute the result sha256 **after** corruption so transport integrity still passes.
5. `battery.py` providers with a common `read() -> dict` (Section 6.3):
   - `TermuxBattery`: run `termux-battery-status` via `subprocess.run(timeout=5)`, parse JSON (`percentage`, `status`, `plugged`, `current` in µA → mA; sign: if discharging ensure negative). Cache last good value; on failure return last value with `source` still "termux" and log a warning once.
   - `SysfsBattery`: read `/sys/class/power_supply/BAT*/capacity`, `status`, `current_now` (µA) / `voltage_now` (µV) or `power_now` (µW).
   - `MockBattery`: starts at `--mock-battery-pct`, drains linearly at `--mock-drain-pct-per-min` plus extra drain proportional to busy time; `current_ma` synthesized from busy state.
   - `auto`: termux if `termux-battery-status` exists on PATH, else sysfs if a battery exists, else mock.
6. `shaper.py`: before sending a frame of `n` bytes, `await asyncio.sleep(delay_ms/1000 + n*8/(bw_kbps*1000))` when shaping is enabled (applied to TASK_RESULT and PROBE_ACK sends only, not to PONG, so it models bulk-transfer bandwidth without breaking liveness).
7. `--local` mode: name "local", `trusted_local=true`, no faults allowed (refuse fault flags), connects to `127.0.0.1`.
8. Logging: network activity goes through `NetLog` (Section 6.5; every frame at `verbose`, tasks at `normal`); other diagnostics use the standard `logging` module.

**Additional rules (all mandatory):**
- **Join code input:** `--join-file PATH`, `MDC_JOIN_CODE`, or `--join-code -` (stdin). Any other `--join-code` value is refused with an explanation (S.4 item 3a).
- **Target resolution, REJECT reactions, reconnect policy:** exactly as Section 6.4.
- **Console logging (R6):** the worker prints NET lines (Section 6.5) for beacon heard/ignored, CONNECT, TLS/PIN_FAIL, HELLO sent, WELCOME/REJECT received, PROBE/PROBE_ACK, every TASK_ASSIGN received and TASK_RESULT sent (attempt, tiles, bytes, status, compute ms), TASK_CANCEL, CONTROL (applied/ignored), DISCONNECT, RECONNECT; PING/PONG only at `verbose`. At startup it prints a short banner: worker name, worker id, pinned fingerprint (first 16 hex), target coordinator, slots, battery provider, lab mode (red if on).
- **Stopping:** `stop()` and the flaky-disconnect fault use `transport.abort()`; `writer.close()` on a TLS stream waits for the peer's `close_notify` (asyncio default 30 s) and would make SIGTERM take > 15 s. Ordinary session ends still close gracefully.
- **Security events** are log lines `SECURITY <event> key=value` on logger `mdc.worker.security` in the worker's own rotating log (default `~/.mdc-worker/logs`, dir 0700, files 0600); workers have no `security.jsonl` and write nothing else to disk.
- **`--diag`** is implemented in this phase (the P3 gate check needs it): versions, platform, identity (worker id, fingerprint — never the secret), battery reading, benchmark, a 5 s beacon listen, and a TLS + pin connectivity test.
- **Battery details:** Termux `plugged: "UNPLUGGED"` means not charging even if `status` is unknown; on sysfs an online `Mains`/`AC` supply means charging even when the battery reports "Not charging" (charge thresholds); an unknown battery level (desktop) is reported as `pct: null`.
- **`--slowdown F`** also multiplies the reported `bench_ms_per_unit` by F (an emulated slow phone must also *benchmark* slow, otherwise the coordinator's first chunks treat it as fast), and `compute_ms` includes the slowdown sleep.
- **`--min-battery PCT`** (default 15) and `--task-max-s S` (default 120) exist on the CLI; `--local` implies `--min-battery 0` (the laptop running the coordinator has no battery floor).
- Exit codes: 0 normal stop, 2 usage/safety refusal (e.g. root without `--allow-root`, fault flag without `--lab-mode`), 3 authentication rejected.

**Tests:** unit-test the battery parsers with sample JSON/sysfs content (use temp files / monkeypatched subprocess), the corruption function (output differs, same shape/dtype), and the shaper delay math.

**Manual check:** run a tiny test coordinator stub (write `tests/helpers/stub_coordinator.py`) that sends CHALLENGE/WELCOME/PING/TASK_ASSIGN and prints results; confirm the worker answers PINGs while a long task is computing.

**Acceptance:** worker connects to the stub, authenticates, answers pings during compute, executes tasks, reconnects after the stub restarts.

---

### Phase 4 — Coordinator core (first end-to-end milestone)

**Owner:** Taeen · **Branch:** `phase-04-coordinator-core` · **Requirements touched:** see Section 0.4

**Goal:** a coordinator that accepts workers, runs an image job with `local` and `round_robin` policies, and produces an output identical to the reference.

**CLI:** `python -m mdc.coordinator [--config configs/default.yaml] [--set key=value ...] [--headless] [--run-job] [--exit-after-job] [--wait-workers N] [--wait-timeout-s 30] [--output-dir DIR]`
- `--headless`: no dashboard.
- `--run-job`: start the job automatically once `--wait-workers` ACTIVE remote workers (local worker not counted) are present or the timeout expires.
- `--exit-after-job`: shut down cleanly after the job (send BYE to workers is **not** done; workers just see the connection close and keep retrying — this is fine for experiments).

**Do:**
1. `beacon.py`: periodic UDP beacon to `255.255.255.255`, to the subnet broadcast address of the advertised interface (compute from IP assuming /24 if the netmask cannot be read; document this in DECISIONS.md), and to the multicast group (TTL 1). Auto-detect the LAN IP with `detect_lan_ip()` (Phase 1); `network.advertise_host` / `--advertise` overrides it. Print the IP prominently at startup: `Workers can connect with: --coordinator 192.168.0.10:50010`.
2. `server.py`: `asyncio.start_server`; per connection: challenge/auth/hello, create/update `WorkerRecord`, then reader loop dispatching messages to the right component (`PONG` → failure detector + netestimator, `PROBE_ACK` → netestimator, `TASK_RESULT` → dispatcher). One write lock per connection.
3. `local_worker.py`: create an ephemeral, non-persisted enrollment for the local worker (fresh random secret each coordinator run, flagged `trusted_local`, only accepted from a loopback peer address), and spawn `[sys.executable, "-m", "mdc.worker", "--local", "--coordinator", "127.0.0.1:PORT", "--slots", N]` with the join code passed through the `MDC_JOIN_CODE` **environment variable** (never argv). Terminate it on shutdown; restart it if it dies (log an event). A HELLO claiming `trusted_local` from a non-loopback address or with a non-local credential is rejected and security-logged.
4. `scheduler.py`: event-driven loop. Triggers: job start, task became READY, attempt finished/failed, worker became ACTIVE/left, timer every 0.5 s (safety). Calls `policy.assign(ctx)` which returns a list of `Assignment(task_ids, worker_id, purpose)`; the scheduler forms chunks/inputs via the job and asks the dispatcher to send. A worker is eligible if ACTIVE, not QUARANTINED, and `len(inflight) < slots + prefetch`.
5. `policies/base.py`: `SchedulingContext` gives read access to: ready tasks (ordered: stage-2 tasks first, then stage-1 in row-major order — stage-2 first keeps the pipeline flowing), eligible workers, estimators (net, reputation, energy, compute speed), config, and `now`. `Policy.assign(ctx) -> list[Assignment]`. Policies must be **pure decision logic** (no I/O), so they are unit-testable.
6. `policies/local_only.py`: assign everything to the local worker. `policies/round_robin.py`: cycle through eligible workers (including local only if `allow_local`), one base tile per assignment.
7. `dispatcher.py`: build `TASK_ASSIGN` (pack input array), record Attempt (`sent_t`, `predicted_s`, `timeout_s`), send; on `TASK_RESULT`: validate attempt id (an unknown attempt id is an unsolicited result, S.8 item 3; a known attempt that already ended → mark `late`, log, ignore — Phase 5 refines the late rules), unpack (IntegrityError → treat as transmission error: attempt `error`, reschedule), split chunk outputs per tile, hand to job (`mark_done`), update compute-speed EWMA, emit events, trigger scheduler. On `status: error` → attempt `error`, task back to READY.
8. `assembler.py` + stage-3 `final`: when all stage-2 are DONE, assemble, write `output.png`, `report.json`, and compare with the reference (compute the reference in a background thread at job start so it is ready by the end) → `report.json` field `output_correct: true/false`, `differing_pixels`.
9. `metrics.py`: run summary (Section 11.3).
10. Graceful shutdown on Ctrl+C: stop beacon, close server, terminate local worker, flush event log.

**Additional rules (all mandatory):**
- **CLI (R2):** besides `--config/--set`, the coordinator accepts `--bind HOST`, `--port N`, `--advertise HOST`, `--dashboard-port N`, `--net-log LEVEL`, `--no-color`, `--log-level`. At startup it prints a banner: bind address and port, every detected LAN address, the exact worker command (`python -m mdc.worker --join-file <name>.join --coordinator 192.168.0.10:50010`), the certificate fingerprint, the policy and α, and the output directory.
- **Console logging (R6):** the coordinator prints NET lines for LISTEN, BEACON (first + 30 s summaries), ACCEPT/REFUSE (with connection counts and the reason: limit, per-IP limit, ban), HELLO/WELCOME/REJECT/AUTH_FAIL, every TASK_ASSIGN/TASK_RESULT/TASK_CANCEL, INTEGRITY_FAIL, STATE transitions, DISCONNECT (duration, reason), HEARTBEAT summaries, and STOP.
- **Connection handling:** `asyncio.start_server(..., ssl=ctx, ssl_handshake_timeout=handshake_timeout_s)` performs TLS before the handler runs, so per-IP bans, `max_connections` and `max_connections_per_ip` are enforced immediately **after** TLS (rejecting before TLS would need `start_tls`, which is 3.11+). Every failed handshake counts towards the IP ban (bad MAC, unknown or revoked id, invalid/absent HELLO, trusted-local spoof, handshake timeout); a successful authentication clears that IP's history. When the per-IP limit is hit, the coordinator logs a warning naming `network.max_connections_per_ip`.
- **Shutdown:** the server tracks every connection and closes it explicitly (before 3.12 `Server.wait_closed()` does not wait for handlers); all background tasks are tracked and cancelled; the scheduler stops via a flag + wake-up, not cancellation alone.
- **Pulled forward from Phases 5/6 (minimal):** a PING loop as keepalive (records `last_pong_t` and battery; without it idle workers drop after 30 s); TCP close → worker DEAD and its in-flight attempts `lost` and requeued; PROBING → ACTIVE immediately after WELCOME (the probe arrives in Phase 6).
- **Default policy:** `configs/default.yaml` says `tesar` (Phase 9). Until then the coordinator refuses to start with it (exit status 2, listing the available policies; config validation itself accepts the name, Section 5); Phase-4 runs pass `--set scheduler.policy=round_robin` (or `local`).
- **Local worker:** started with `--local --min-battery 0`, logs to `state_dir/logs/local.log`, gets the package root on `PYTHONPATH`, join code only through `MDC_JOIN_CODE`.
- **Reference cache:** reference images are cached in `runs/.cache/` keyed by image hash + params (`Coordinator(cache_dir=...)` overrides).
- **Exit status:** 0 job finished with correct output (or served until Ctrl+C); 1 job incorrect, failed, timed out or interrupted; 2 configuration error.
- **`job_started`** uses the field `job_type` (not `type`, which names the event in every JSONL line).
- **R3 test (`test_concurrency.py`, marked `e2e`):** (a) 6 worker subprocesses connect at the same moment and all complete tasks of one job; (b) a raw client authenticates and then sends half a frame and stalls — during the stall, the PONG gap of every other worker stays below 2 × `ping_interval_s` and results keep arriving; (c) a loop-lag probe (`asyncio.sleep(0.01)` in a loop measuring overshoot) never exceeds 100 ms during a job; (d) the stalled client is closed after `idle_read_timeout_s`.
- **R2 test:** when `lan_ip()` is not `None`, the coordinator binds `--bind <lan_ip>` and a worker connects to `<lan_ip>:<port>`; otherwise skip with reason "no non-loopback IPv4 interface" (allowed by the skip guard).
- **R6 test:** the e2e basic test captures both consoles and asserts, with `tests/helpers/netlog_capture.py`, that the coordinator console has ACCEPT, HELLO, WELCOME, ≥ 1 TASK_ASSIGN and TASK_RESULT per worker, and each worker console has CONNECT, TLS, WELCOME, TASK_ASSIGN, TASK_RESULT — all with valid timestamps in non-decreasing order.

**Tests (`test_e2e_basic.py`):** spin up the coordinator in-process (headless) on an ephemeral port plus 3 worker subprocesses on loopback (via a pytest fixture that uses `scripts/local_cluster.py` logic or direct `subprocess.Popen`), run a small job (512×512, r=1, iters=2) with `round_robin`, assert `output_correct` and that every remote worker completed ≥1 task. Repeat with `local`. Mark e2e tests with `@pytest.mark.e2e` and keep them under ~30 s each.

**Manual check:** enroll two devices: `python -m mdc.cli enroll --name w1 --out w1.join` and the same for `w2` (files are written 0600). Terminal 1: `python -m mdc.coordinator --headless --run-job --wait-workers 2 --set scheduler.policy=round_robin` (watch the NET lines); terminals 2–3: `python -m mdc.worker --join-file w1.join` / `--join-file w2.join`. Output image matches reference. Repeat with the coordinator on one laptop and a worker on a second laptop on the same Wi-Fi if one is available (`--coordinator <LAN IP>:50010`). Also try a third worker with a tampered join file → it is rejected and `security.jsonl` records it.

**Acceptance:** e2e test green; manual run correct; beacon discovery works on one machine.

---

### Phase 5 — Failure detection and recovery

**Owner:** Taeen · **Branch:** `phase-05-failure-recovery` · **Requirements touched:** see Section 0.4

**Goal:** jobs always complete correctly despite crashes, drops, disconnects and reconnects.

**Do:**
1. `failure_detector.py`: every `ping_interval_s` send `PING{seq, t_c}` to every connected worker; on `PONG` update `last_pong_t`, an RTT sample timed from the coordinator's own send time for that `seq` (the echoed `t_c` must match; Section 4.1 item 4), battery, queue info. A periodic checker applies the state machine (7.1). On DEAD: close that worker's TCP connection (so a frozen-then-resumed worker is forced to reconnect with a fresh session instead of delivering stale state on the old one), mark every in-flight attempt `lost`, record a `disconnect` failure in reputation (Phase 7 hooks; for now a stub), return the tasks to READY, trigger the scheduler.
2. Per-attempt timeout: `timeout_s = max(task_timeout_min_s, task_timeout_factor * predicted_s + task_timeout_slack_s)`, where `predicted_s` is the policy's prediction (Phase 6+; until then use compute estimate + 0.5 s). A timer task per attempt (or one periodic sweep every 0.25 s — preferred, simpler). On timeout: attempt `timeout`, send `TASK_CANCEL`, record `timeout` failure, task back to READY (unless another attempt for the same task is still inflight — then just wait for that one).
3. `max_attempts_per_task`: if exceeded, run the task on the local worker (trusted fallback) and log `task_fallback_local`. The job must never hang.
4. Late results: if a result arrives for an attempt already marked `timeout`/`lost` and the task is **not** yet DONE, **accept it** (it's valid work; mark attempt `late_accepted`, cancel other inflight attempts of that task). If the task is already DONE, mark `late` and ignore (but still use it for verification if a verify is pending — Phase 10).
5. Reconnection: same `worker_id` reconnecting → new session, old session cleanup (Section 6.4 item 7).
6. `scripts/chaos.py`: given a coordinator events file or worker PIDs (from `local_cluster.py`'s PID file `runs/cluster_pids.json`), perform actions at given times: `--kill NAME@T`, `--stop NAME@T` (SIGSTOP to simulate a frozen phone) `--cont NAME@T`, `--random-kills K --window A-B`.
7. `scripts/local_cluster.py`: read a profile YAML:
   ```yaml
   coordinator: "127.0.0.1:50010"
   lab_mode: true          # profiles with fault flags require lab mode
   workers:
     - {name: "fast-phone", slots: 1, args: ["--device-class","phone","--battery","mock","--mock-battery-pct","90"]}
     - {name: "slow-phone", slots: 1, args: ["--slowdown","3","--net-bw-kbps","2000","--net-delay-ms","40","--device-class","phone"]}
     - {name: "flaky-phone", slots: 1, args: ["--flaky-mean-s","20","--drop-prob","0.05","--device-class","phone"]}
     - {name: "laptop-b", slots: 2, args: ["--device-class","laptop"]}
   ```
   Before launching, enroll each worker through the enrollment API (`enrollment.enroll(name, state_dir=...)`) into the coordinator's state dir (or a temp state dir passed to both), write each join code to `runs/cluster_secrets/<name>.join` with mode 0600, and pass it via `--join-file`. Launch each as a subprocess with its own log file in `runs/cluster_logs/`, write PIDs to `runs/cluster_pids.json`, forward Ctrl+C to all children, support `--seed` (each worker gets `seed + index`). Create the four profiles listed in Section 3 (`hetero_faulty6` includes droppers/crashers/flaky; `hetero_malicious6` includes one worker with `--malicious-prob 0.3` and one with `0.05`).

**Additional rules (all mandatory):**
- **Report counting by final state:** an attempt can time out and later have its late result accepted; count from each attempt's final status (`attempts_ok` = `ok` + `late_accepted`; `attempts_timeout` = attempts with `timed_out`; `attempts_late` = `late` + `late_accepted`; plus `attempts_cancelled`).
- **Late results** are accepted only for attempts that timed out or were lost, only with `status: ok`, only from the session they were sent to, and only if one of their tasks still lacks a result; late errors and late invalid results change nothing (logged as LATE).
- **Trusted fallback:** "attempts" counts primary + replica attempts (verification attempts excluded). A task with `max_attempts_per_task` attempts is reserved for the local worker (never chunked with other tiles, never offered to the policy); `task_fallback_local` is emitted once per task. Without a local worker, a warning is logged once and the task stays with the policy.
- **Error backoff:** a worker returning error results (`battery_low`, `busy`, …) enters an exponential cooldown (0.25 s, 0.5 s, … capped at 10 s) during which it is not eligible; a success resets it. Without this the scheduler hot-loops (thousands of attempts per minute).
- **RTT sanity:** PONG-based RTT samples that are negative or above 600 s are discarded.
- **`local_cluster.py`:** re-running a profile re-keys already enrolled names (`rotate_secret`, same `worker_id`, reputation kept); workers default to `--battery mock` unless the profile chooses a provider; `--duration S`; prints the `--set network.max_connections_per_ip=…` value needed when the profile has more workers than the default allows from one IP. `chaos.py --events FILE` starts its clock at the coordinator's `job_started` event.
- **Console logging:** TIMEOUT (warn), RETRY (task requeued, attempt number), LATE (accepted/ignored), FALLBACK, STATE transitions ACTIVE→SUSPECT→DEAD (warn) and SUSPECT→ACTIVE.
- Timing-sensitive tests must use workloads long enough on a fast CPU (e.g. crash tests use 64-tile jobs with `job.base_tile=64` so the job is still running when the crash happens) and assert `attempts_lost + attempts_timeout >= 1` (either recovery path is correct; which wins is a race the test must not depend on).

**Tests (`test_e2e_failures.py`):**
- A worker with `--crash-after-s 2` during a job → job completes, `output_correct`.
- A worker with `--drop-prob 1.0` → all its attempts time out, job completes correctly.
- SIGSTOP a worker for longer than `dead_after_s`, then SIGCONT → it is marked DEAD, tasks reassigned, it reconnects later (or its socket resumes; either way no duplicate DONE and output correct).
- Flaky worker with short `--flaky-mean-s` → job completes.

**Acceptance:** all failure e2e tests pass repeatedly (run them 3 times).

---

### Phase 6 — Network estimation and adaptive chunking (New feature A)

**Owner:** Taeen · **Branch:** `phase-06-netest-chunking` · **Requirements touched:** see Section 0.4

**Goal:** the coordinator knows each worker's RTT and bandwidth and sizes work accordingly.

**Do:**
1. `netestimator.py`, per worker:
   - `rtt`: EWMA (`rtt_ewma_alpha`) of PING/PONG samples (seconds). Also keep the min RTT seen.
   - Active probe at join: send `PROBE` with `probe_bytes` random payload; on `PROBE_ACK`: `bw_up_sample = probe_bytes / max(1e-3, (now - probe_sent_t) - rtt_min_or_default)`, where `probe_sent_t` is the coordinator's own record (the echoed `t_c` is only checked for equality). (This measures coordinator→worker direction mainly; document the limitation.)
   - Passive samples from every completed attempt: `total = result_t - sent_t`; `net_time = total - (compute_ms + queue_ms)/1000`; `transfer_time = max(1e-3, net_time - rtt)`; `bw_sample = (bytes_in + bytes_out) / transfer_time`. Ignore samples where `transfer_time` is under 5 ms or where `bytes_in + bytes_out < 16 KiB` (too noisy). Clamp to `[min_bw, 1e9]`.
   - `bw`: EWMA of all samples; default `default_bw_bytes_per_s` until the first sample.
   - `predict_transfer_s(worker, bytes_in, bytes_out) = rtt + (bytes_in + bytes_out) / bw`.
   - Expose a snapshot for the dashboard.
2. Prediction function used by all smart policies (put it in `policies/base.py` as a helper):
   ```
   predicted_s(task_or_chunk, d) = queue_wait_s(d) + predict_transfer_s(d, in, out) + compute_s(chunk, d)
   queue_wait_s(d) = sum of remaining predicted time of d's inflight attempts / d.slots
   ```
   where remaining time of an inflight attempt = `max(0, predicted_s - (now - sent_t))`. Payload sizes use the compressed-size estimate: keep an EWMA of the observed compression ratio per kind (start at 1.0).
3. `chunking.py`: `choose_chunk_tiles(d, first_tile, ctx) -> int`:
   ```
   if not adaptive: return fixed_chunk_tiles
   per_tile_s = compute_s(one tile, d) + (tile_in + tile_out) / bw(d)
   n_time = floor((target_task_s - rtt(d)) / per_tile_s)
   λ = failure_rate(d)            # from Phase 7; until then default_failure_rate_per_s
   # keep the probability of losing the whole chunk <= loss_tolerance:  1 - exp(-λ * n * per_tile_s) <= tol
   n_loss = floor(-ln(1 - loss_tolerance) / (λ * per_tile_s))   (∞ if λ == 0)
   n = clamp(min(n_time, n_loss), min_chunk_tiles, max_chunk_tiles)
   then shrink n to the number of contiguous READY tiles in the same row starting at first_tile
   ```
   Document the reasoning in comments: big chunks amortize RTT and per-message overhead; small chunks limit wasted work when a device is likely to fail.
4. The scheduler forms the chunk **after** the policy picks the device for the first tile (policies call `chunking.choose_chunk_tiles` themselves so they can predict with the real chunk size). Round-robin and local use fixed chunking.

**Additional rules (all mandatory):**
- **`fastest` is implemented in this phase** (pulled forward from Phase 9): Phase 6's acceptance needs a policy that uses adaptive chunking. It compares workers by **predicted time per tile** (`predicted_s / n_tiles`), because each worker is offered its own chunk size and comparing whole-chunk times would always favour the worker offered the smallest chunk.
- **Timing never trusts the worker's echo** (Section 4.1 item 4): the coordinator keeps a bounded history (64) of `seq → send time` for PINGs and the send time of each PROBE; the echoed `t_c` must match exactly or the sample is discarded (it still counts as a liveness PONG). The handshake (CHALLENGE sent → HELLO received) provides the first RTT sample.
- **Probe:** 256 KiB of `os.urandom` bytes (incompressible), sent in a background task after the handshake (Section 6.4 item 6).
- **Predictions everywhere:** the dispatcher predicts every attempt as `queue_wait + rtt + wire_bytes / bw + compute`, also for `round_robin`/`local`/fallback, so timeouts (`factor × predicted + slack`) account for queueing and transfer. Chunk wire bytes use the exact chunk geometry (one shared halo) times the observed per-kind, per-direction compression ratio. `attempt_sent` additionally records `est_rtt_s` and `est_bw_bytes_per_s`.
- **Known limitation (document it):** with app-level shaping only the worker's *sends* are slowed, so the passive estimate of a shaped link is too high (ordering still right); real radio links are slow both ways. In-process tests contaminate timings, so chunk-size behaviour is asserted with real worker processes (`test_e2e_chunking.py`) using `target_task_s = 0.1` and a workload calibrated from `run_benchmark()` so a 128×128 tile costs ~10 ms on the fast worker.
- **Estimators bundle:** `coordinator/estimators.py` introduces `Estimators(netest, ...)`, shared by dispatcher, scheduler, failure detector and report builder; Phases 7 and 8 add `reputation` and `energy` to it.
- **Console logging:** PROBE sent / PROBE_ACK received with measured bandwidth, and the HEARTBEAT summary now shows RTT min/avg/max from the estimator.

**Tests:** `test_netestimator.py` (EWMA behavior, passive-sample math on synthetic numbers, noisy samples ignored), `test_chunking.py` (fast stable worker → larger chunk; high λ → smaller; respects min/max and row boundaries; non-adaptive returns fixed).

**Manual check:** run the `hetero5` profile and watch logs/dashboard later: the `slow-phone` (low bandwidth) should get fewer/smaller chunks; RTT estimates should be near the configured `--net-delay-ms` for shaped workers (note: shaping applies to result sends, so the effect shows mainly in bandwidth, not ping RTT — document this).

**Acceptance:** tests pass; chunk sizes visibly differ per worker in the events log (`attempt_sent` events include `n_tiles`).

---

### Phase 7 — Reputation and reliability model

**Owner:** Taeen · **Branch:** `phase-07-reputation` · **Requirements touched:** see Section 0.4

**Goal:** a principled, history-based reliability estimate per device.

**Do (`reputation.py`):**
1. Beta reputation per `worker_id` (persists across reconnects within one coordinator run):
   ```
   s, f start at prior_success, prior_failure
   on each event: s *= decay; f *= decay        # old behaviour slowly matters less
   success: s += 1
   failure of type k: f += weight_k             # timeout, disconnect, error, wrong_result
   rep = s / (s + f)                            # expected probability of success
   ```
   Events: `success` (accepted ok result — for unverified results count as success; if later proven wrong, the wrong_result penalty applies), `timeout`, `disconnect` (per lost attempt), `error`, `wrong_result`.
2. Failure rate λ (failures per second of assigned work), using `reputation.failure_rate_ewma_alpha` for the EWMAs: the exact form is given under *Additional rules* below (`λ = −ln(1 − p) / T`), default `default_failure_rate_per_s` until ≥ 3 attempts.
3. Task-level reliability prediction:
   ```
   R(task, d) = rep(d) * exp(-λ(d) * predicted_s(task, d))
   if d is SUSPECT: never scheduled (R irrelevant)
   if battery(d) < min_battery_pct and not charging: R = 0 (ineligible)
   trusted local worker: R = 0.9999
   ```
4. Hook reputation into Phase 5 failure paths and dispatcher success paths.
5. Expose snapshot: `rep`, `λ`, `s`, `f`, counts by type.

**Additional rules (all mandatory):**
- **Form of λ:** per finished attempt keep EWMAs of `p` (did it fail: 0/1) and `T` (its predicted duration), and invert the Poisson model that `R` already assumes: `P(fail within T) = 1 − e^(−λT) = p` ⇒ `λ = −ln(1 − p) / T`, with `p ≤ 0.999`, `T ≥ 50 ms`, `λ ≥ 1e-6`; `default_failure_rate_per_s` until 3 attempts. (The naive `failures / max(1, busy_time)` turns λ into "failures per attempt" for sub-second tasks and makes `e^(−λT)` nearly independent of `T`.) Record this in DECISIONS.md and `docs/TESAR_ALIGNMENT.md`.
- An attempt counts once: a late result accepted after a timeout adds a reputation success (valid work) but not a second attempt sample.
- `battery_eligible`: unknown level = eligible; charging bypasses the floor.
- `reputation` joins the `Estimators` bundle; the scheduler takes it from there.
- **Console logging:** when a worker's reputation crosses 0.3 downward a `STATE`-style NET line `REPUTATION rep=0.28 λ=0.04/s` (warn) is printed once.
- **Handover:** this is the last phase owned by Taeen. Write the **"State of the system"** section (Section 0.3) in `PROGRESS.md` and the PR body.

**Tests (`test_reputation.py`):** new worker rep = 0.5 with priors 1/1; successes raise it; one wrong_result lowers it much more than one timeout; decay makes old failures matter less; λ increases with failures; R decreases with predicted time.

**Acceptance:** tests pass; flaky worker in `hetero_faulty6` ends a run with clearly lower rep than stable workers (check `report.json`).

---

### Phase 8 — Energy model and battery measurement

**Owner:** Sara · **Branch:** `phase-08-energy` · **Requirements touched:** see Section 0.4

**Goal:** respect device energy, and measure it where possible.

**Starting point (first phase owned by Sara):** read the "State of the system" section of `PROGRESS.md` written at the end of Phase 7, run the gate for Phase 7 on `main`, run the laptop-only demo once (`local_cluster.py` with `hetero5`) and look at both consoles, then start.

**Do (`energy.py`):**
1. Model per device class:
   ```
   E_task(d) [J] = p_compute_w(class) * compute_s + p_tx_w(class) * transfer_s
   capacity_j(d) = battery_capacity_wh(class) * 3600
   budget_j(d) = capacity_j * (battery_pct/100) * (max_job_energy_pct/100)   # fixed when d is first considered in a job
   ```
   Note in comments: these constants are rough placeholders; real phones vary a lot; the team calibrates them from measurements (Phase 12, `cli calibrate-energy`) and record values in DECISIONS.md.
2. Ledger: on each assignment add predicted energy to `energy_committed_j`; on completion replace with the energy computed from actual `compute_ms` and measured transfer time (`energy_spent_j`).
3. Feasibility check used by policies: device eligible for a task iff `battery_pct >= min_battery_pct or charging` **and** `energy_spent_j + energy_committed_j + E_task <= budget_j`. The local worker is exempt (it's the laptop the user is already running).
4. Measured energy: if a worker's battery reports `current_ma` and it is not charging, integrate `|current_ma|/1000 * voltage_v * dt` between consecutive PONG battery samples into `energy_measured_j`. Subtract nothing for idle baseline in the code, but record idle baseline at job start (average of samples during the first `--wait-workers` period) in `report.json` so analysis can subtract it.
5. `report.json` per device: predicted energy, measured energy (or null), battery start/end, charging flag.

**Additional rules (all mandatory):**
- **Budget** (`capacity · pct · max_job_energy_pct`) is fixed the first time a worker is considered during a job (job start for connected workers, first sight for late joiners). A worker that is **charging** or reports **no battery level** has no budget limit. The trusted local worker is exempt from budget and battery floor.
- **Ledger:** a sent attempt commits its predicted energy; a successful one is then charged the energy computed from measured times (worker `compute_ms`, clamped to the coordinator's measured total; the rest of the round trip as transfer). **Failed** attempts (timeout, lost, error, cancelled) are charged their prediction (the device probably did some of the work; keeps the budget conservative). A late result after a timeout is not charged twice.
- **Enforcement for every policy:** the scheduler drops remote workers that are below the battery floor (not charging) or cannot afford the next ready task, and re-checks each assignment against the live ledger whatever the policy returned. `fastest` and `round_robin` also skip unaffordable workers themselves so the work goes elsewhere in the same round — protecting volunteers' batteries is a safety rule, not a preference.
- Events: `worker_ineligible_battery` (once per job; again only after the worker recovered and dropped again) and `energy_budget_exhausted` (once per job). Console: `ENERGY` NET lines (warn) for both.
- **Measured energy:** `|current_ma|/1000 · voltage_v · dt` between PONG samples, `dt` on the coordinator's clock capped at 3 × `energy.sample_interval_s`; current capped at 20 A and voltage at 30 V; charging samples skipped. Samples before the job form `idle_baseline_w` in the report (not subtracted).
- `energy` joins the `Estimators` bundle.

**Tests (`test_energy.py`):** energy formula, budget computation, feasibility denies when over budget or low battery, charging bypasses battery floor, local exemption, integration of current samples.

**Acceptance:** with mock batteries where one worker starts at 15%, that worker gets no tasks (unless charging) and an event `worker_ineligible_battery` is logged.

---

### Phase 9 — Scheduling policies: fastest, most_reliable, TESAR (+ offline MILP)

**Owner:** Sara · **Branch:** `phase-09-tesar-policies` · **Requirements touched:** see Section 0.4

**Goal:** the policies that the experiments compare, centred on a configurable speedup–reliability tradeoff.

**Do:**
1. `policies/fastest.py` (built in Phase 6; keep its per-tile comparison): for the first READY task, choose the eligible, energy-feasible device with minimum predicted time per tile (`predicted_s / n_tiles`, including queue wait). Chunk adaptively. Ignores reliability. Repeat while workers have free capacity.
2. `policies/most_reliable.py`: choose max `R(task, d)`; ties broken by lower `predicted_s`.
3. `policies/tesar.py` — the main contribution, explained thoroughly in docstrings:
   ```
   For the first READY task t (ordering from Phase 4 item 5):
     T_loc(t) = predicted compute time of t on the local worker (no transfer)
     for each eligible, energy-feasible device d (including local if allow_local):
         n  = choose_chunk_tiles(d, t)              # chunk = t plus following tiles
         Ts = predicted_s(chunk, d)
         Rd = R(chunk, d)
         speed_cost = (Ts / n) / T_loc(t)           # normalized time per tile (1.0 = as slow as local)
         rel_cost   = -ln(max(Rd, 1e-6)) / n        # per-tile "unreliability" cost
         cost(d) = alpha * speed_cost + (1 - alpha) * kappa * rel_cost
     pick d* = argmin cost
     emit Assignment(chunk on d*, purpose="primary")
     replication (if enabled and R(chunk, d*) < reliability_target):
         pick d2 = argmin cost among remaining eligible devices (not d*), with the SAME chunk tiles
         combined R = 1 - (1 - R1)(1 - R2); add replicas until combined >= target or max_replicas
         emit Assignment(..., purpose="replica")
   repeat until no eligible capacity or no READY tasks
   ```
   Explain in the docstring why `-ln R` is used: the probability that *all* tasks succeed is the product of their reliabilities, so minimizing Σ −ln R maximizes overall job reliability; it makes the reliability term additive, exactly like time — which is also what makes the MILP below linear.
   Replicas: first accepted result wins; the dispatcher sends `TASK_CANCEL` to the others; if both finish, compare hashes for free (counts as a verification — feed into Phase 10).
   `alpha=1` ≈ fastest; `alpha=0` ≈ most_reliable. This α sweep is the key experiment (E2).
4. `policies/milp_offline.py` (optional, only if `pulp` is installed; skip gracefully otherwise). Offline (not live): given a snapshot (devices with speeds, bandwidth, rep, λ, budgets) and a set of independent tasks (stage-1 tiles, chunk size 1), solve:
   ```
   variables: x[t,d] ∈ {0,1}, M ≥ 0 (makespan)
   Σ_d x[t,d] = 1                                   ∀t
   Σ_t x[t,d] * c[t,d] ≤ M * slots[d]                ∀d     (c = predicted time incl. transfer)
   Σ_t x[t,d] * e[t,d] ≤ budget[d]                  ∀d
   minimize  alpha * M / M_ref  +  (1 - alpha) * kappa * Σ x[t,d] * (-ln R[t,d]) / N
   ```
   `M_ref` = total local time of all tasks; `N` = number of tasks. Provide `python -m mdc.coordinator.policies.milp_offline --snapshot runs/<run>/snapshot.json --alpha 0.5` that prints optimal objective vs the greedy TESAR objective on the same snapshot (simulate greedy assignment statically using the same predictions). The coordinator writes `snapshot.json` at job start (all estimator values) so this works on real runs. Keep instances ≤ ~60 tasks × 8 devices.
5. Create `docs/TESAR_ALIGNMENT.md` with sections: *Paper's problem statement (to fill in)*, *Paper's objective and constraints (to fill in, with equation numbers)*, *Our formulation (copy of the cost and MILP above)*, *Matches*, *Differences and why (online greedy vs offline MILP, measured vs assumed reputation, network-aware prediction, chunking, verification)*, *Open questions*. If `docs/paper/saha2019_tesar.pdf` exists, read it now and fill sections 1, 2, 4 and 5 with the paper's own symbols and equation numbers (Section 0.2); never invent equations.

**Additional rules (all mandatory):**
- **`scheduler.max_replicas` counts extra copies** (with the default 2 a chunk runs on at most three devices). Replicas are added in cost order until `1 − Π(1 − R_i) ≥ reliability_target`; never on the primary's device (the scheduler also refuses two in-flight attempts of one task on one worker), never for a trusted-local primary.
- **`T_loc`** uses the trusted local worker's measured speed (carried in the context even when the local worker is busy); without a local worker, the mean benchmark of the eligible workers stands in (only ratios matter).
- **`most_reliable`** uses adaptive chunks like `fastest` and compares `R(chunk, d)`; ties by predicted time, then worker id.
- **Performance:** memoize `SchedulingContext.wire_bytes` per scheduling round (the chunk geometry does not depend on the worker) so `tesar` with 20 workers × 200 ready tasks stays well under 20 ms.
- **MILP:** `snapshot.json` records each worker's `rep`/`lambda` and the scheduler and energy settings so the offline MILP sees exactly what the live policy saw; pulp 3/4 compatibility layer + `highspy` (Section 2).
- `attempt_sent` adds `cost` and `purpose`; console: `TASK_ASSIGN` lines show `purpose=primary|replica`, and a `REPLICA` NET line explains why (`R=0.71 < target 0.90`).
- `report.json` records `reliability_target`, `max_replicas`, `allow_local`.
- **Paper alignment:** the TESAR policy docstring states the mapping to the paper (Section 4 vocabulary) and which parts are the paper's idea and which are this system's extensions (adaptive chunks, replication, measured reputation, network-aware time).

**Tests (`test_policies.py`)** with hand-built contexts (no networking):
- fastest picks the fast device; most_reliable picks the reliable one when they differ.
- tesar with α=1 matches fastest's choice; α=0 matches most_reliable's choice (compare with fixed one-tile chunks: with adaptive chunks tesar compares per tile); α=0.5 picks a sensible middle device in a constructed 3-device case.
- energy-infeasible device never chosen; low-battery device never chosen; quarantined/suspect never chosen.
- replication triggers below target and stops at max_replicas; replicas never on the same device.
- milp_offline (if pulp available): on a tiny instance, MILP objective ≤ greedy objective.

**Acceptance:** tests pass; an image job with `--set scheduler.policy=tesar` completes correctly on `hetero_faulty6`; `report.json` contains per-policy parameters.

---

### Phase 10 — Result verification and malicious worker detection (New feature B)

**Owner:** Sara · **Branch:** `phase-10-verification` · **Requirements touched:** see Section 0.4

**Goal:** detect wrong-but-well-formed results, quarantine bad workers, and repair any damage they did to the job.

**Do (`verifier.py`):**
1. **Two different checks — keep them separate in code and docs:**
   - *Transport integrity* (Phase 1): payload sha256 matches header → detects corruption in transit. Failure = transmission error, not dishonesty.
   - *Computational correctness* (this phase): does the result equal what an honest device computes? Detected only by re-execution.
2. Deciding what to verify, on every accepted result from an untrusted worker:
   ```
   if this is one of the worker's first `probation_tasks` accepted results: verify
   else verify with probability p = min(1, base_prob + (1 - rep) * low_rep_boost)   # seeded RNG
   results from the trusted local worker are never verified
   results already confirmed by a matching replica are considered verified
   ```
3. Verification = new Attempt with `purpose="verify"` for the same task ids, on the local worker if `prefer_local_verifier` (else the eligible worker with highest rep, excluding the producer). The task's status becomes VERIFYING but **dependents may proceed** using the unverified result (optimistic execution — keeps speed; damage is repaired by taint propagation if needed). Document this choice.
4. Comparison by `result_sha256` (array tasks) or canonical JSON hash (json tasks):
   - match → `verified=True`, producer `verified_ok += 1`, reputation success (already counted) stays.
   - mismatch and verifier is trusted → producer is wrong: reputation `wrong_result`, `wrong += 1`, `strikes += 1`; replace the task's result with the verifier's; **invalidate dependents** (taint propagation, step 6).
   - mismatch and verifier untrusted → run a `tiebreak` attempt on the local worker; whichever disagrees with the local result gets the strike.
5. Quarantine: `strikes >= strikes_to_quarantine` → state QUARANTINED, cancel its inflight attempts (tasks back to READY), emit `worker_quarantined`. **Retroactive repair:** every task whose accepted result was produced by this worker and is not yet verified gets re-executed by others (mark INVALIDATED → READY), cascading to dependents.
6. Taint propagation uses `Job.invalidate(task_id)`: when a stage-1 tile's result changes, its row's stage-2 result (if DONE) becomes INVALIDATED and is recomputed; if `final` already ran, it is re-run. The job only finishes when `final` is DONE **and** no verification attempts are outstanding.
7. Metrics for experiments: verification attempts count, overhead (verification compute time / total compute time), detection latency per malicious worker (time from its first wrong result to quarantine), number of wrong results that reached `final` before being repaired, final `output_correct`.

**Additional rules (all mandatory):**
- **Optimistic execution, verified completion:** dependents use unverified results, but the job finishes only when `final` can run **and** no check is outstanding. `wrong_results_reached_final` counts tiles of the final output that differ from the reference.
- **What is re-executed:** the producing attempt's whole chunk; only the tiles that attempt actually stored ("claims") are judged. One strike per caught check (not per tile).
- **Every worker that returned the judged wrong hash gets the strike** — the producer and any replica or untrusted verifier that agreed with it. That is what catches colluders.
- **Free comparisons:** a cancelled replica that finishes anyway is decoded and compared; agreement counts as verification only under the collusion rule (S.8 item 5), otherwise a trusted check is forced.
- **Verifier choice:** with `prefer_local_verifier` and a local worker, checks wait for the trusted local worker even if it is busy; the scheduler dispatches checks before policy work every round. Without a local worker, the highest-reputation live non-claimant verifies; untrusted disagreement goes to a trusted tiebreak; if no worker can ever run a check, emit `verification_skipped` instead of hanging (residual risk).
- **Counters:** `verified_ok` counts matches; a per-run `trusted_verified` count feeds the collusion rule.
- **Report semantics:** `attempts_*`, `wasted_work_s`, `avg_chunk_tiles` count work attempts (primary/replica) only; verification has its own fields (`verifications`, `verification_overhead_pct`, `tiebreaks`, `free_replica_matches`, `repaired_tasks`, `quarantined`, `detection_latency_s`).
- **New lab fault `--collude-key K`** (worker, requires `--lab-mode`): corruption seeded from K and the task input, so workers sharing K return identical wrong results (collusion test).
- **Local takeover:** when no remote worker is ACTIVE (all quarantined, dead or gone) the scheduler hands ready tasks to the trusted local worker even if `allow_local` is false (`task_fallback_local`, reason `no_remote_workers`) — a job must never hang.
- Security events `wrong_result` and `result_from_quarantined` are whitelisted; verifier unit tests spy on the real `SecurityLog.emit` so an unknown event type fails a test.
- Earlier tests whose assumptions change (e.g. the Phase 5 failure-detection harness) run with `verification.enabled=false` so they keep testing failure handling in isolation; record in DECISIONS.md.
- **Console logging:** `VERIFY` (started: reason probation/random/replica; result: match/mismatch), `STRIKE` (warn), `STATE …→QUARANTINED` (warn, red), `REPAIR tasks=N`.

**Tests:**
- `test_verifier.py` (unit, fake job/context): probation forces verification; probability formula; mismatch with trusted verifier assigns a strike and swaps result; quarantine after 2 strikes; retroactive invalidation selects only unverified tasks of that worker; dependents invalidated.
- `test_e2e_malicious.py`: cluster with one worker `--malicious-prob 1.0` and two honest workers, `tesar` policy → the malicious worker is quarantined, `output_correct == true`. Second case: `--malicious-prob 0.2` with `--set verification.base_prob=1.0` (verify everything) → output must be correct. (With the default low `base_prob`, a probabilistic scheme can let a wrong result slip through; that is a measured outcome in experiment E5, not a test failure, so do not assert correctness there.) Third case: one worker with `--malicious-prob 1.0` and `--set verification.enabled=false` → assert output is **incorrect** (proves the feature matters).

**Acceptance:** tests pass; dashboard (next phase) will show quarantine; `report.json` includes the verification metrics.

---

### Phase 11 — Live dashboard: hand-written HTTP/WebSocket server and UI

**Owner:** Sara · **Branch:** `phase-11-dashboard` · **Requirements touched:** R1 (our own HTTP + WebSocket over stdlib sockets), R3 (browser clients alongside workers), R4 (a second documented application protocol), R6 (HTTP/WS NET lines)

**Goal:** a clear, beautiful, offline, real-time view of the whole system for demos, served by a web server we wrote ourselves on `asyncio.start_server` — no web framework. It must look polished in **both light and dark mode**, be friendly to someone seeing it for the first time, and stay secure (S.9).

#### P11.1 HTTP/1.1 server (`dashboard/httpserver.py`)

- `Request` dataclass: `method`, `target`, `path` (decoded, normalized), `query: dict[str, str]` (first value wins, ≤ 32 params), `version`, `headers` (lower-case names → value; duplicates of `host`, `content-length`, `cookie`, `origin` rejected), `cookies: dict[str, str]`, `body: bytes`, `peer: tuple[str, int]`.
- `Response` dataclass: `status`, `headers: list[tuple[str, str]]`, `body: bytes`; helpers `json_response(obj, status=200)`, `text_response`, `html_response`, `redirect(location)`, `error_response(status, code)` (generic `{"error": "<code>"}`, never exception text).
- `Router`: exact paths and single `{param}` segments (`/api/workers/{id}/control`), per-route allowed methods (405 with `Allow`), `HEAD` answered from the `GET` handler without a body.
- `HttpServer(host, port, app, *, ssl_ctx=None, limits, netlog)`: `asyncio.start_server`; per connection: read the head with `reader.readuntil(b"\r\n\r\n")` under `limit = max_header_bytes`, parse the request line and headers (S.9 item 12 hardening), read exactly `Content-Length` body bytes, all within one `request_timeout_s` deadline; call `app(request) -> Response | WebSocketUpgrade`; write the response with `Date`, `Content-Length`, `Connection: close` and the security headers (`headers.py`); close. Every connection is tracked and closed on `stop()`; handler exceptions become a generic 500 and a logged traceback (never sent to the client).
- Status reason phrases from a fixed table; only `GET`, `POST`, `HEAD`.
- NET lines (Section 6.5): `HTTP` with method, path (no query string), status, bytes, ms — verbose for 2xx/3xx, normal for 4xx/5xx; `REFUSE` for parser rejections.

#### P11.2 WebSocket (`dashboard/websocket.py`, RFC 6455)

- `accept_key(key) = base64(sha1(key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"))`; test vector: key `dGhlIHNhbXBsZSBub25jZQ==` → `s3pPLMBiTxaQ9kYGzzhZRbK+xOo=`.
- Upgrade validation: `GET`, `Upgrade: websocket` (case-insensitive), `Connection` contains `upgrade`, `Sec-WebSocket-Version: 13` (else 426 with `Sec-WebSocket-Version: 13`), `Sec-WebSocket-Key` decodes to exactly 16 bytes; plus session cookie and same-origin `Origin` (S.9 item 11). Response `101 Switching Protocols`.
- Frames: server frames are unmasked; client frames **must** be masked (else close 1002); RSV bits must be 0 (1002); no fragmentation support (`FIN=0` or continuation → close 1003); opcodes text (1), close (8), ping (9 → pong with the same payload), pong (10, ignored); binary → close 1003; payload lengths 7-bit / 16-bit / 64-bit decoded correctly, but anything > 64 KiB → close 1009; text must be valid UTF-8 (else 1007); control frames ≤ 125 bytes and never fragmented. Close handshake: echo the close code, then close the TCP connection. The server sends a ping every 20 s and closes a socket that has not answered within 40 s.
- `WebSocket.send_json(obj)` serializes with `json.dumps(separators=(",", ":"))`; one writer lock per socket.
- NET lines: `WS_OPEN` (peer, session id prefix), `WS_CLOSE` (code, duration, messages sent, dropped).

#### P11.3 Routes and API (`dashboard/web.py`, `dashboard/backend.py`)

The coordinator starts the dashboard unless `--headless`. `web.py` talks to the coordinator only through a `Backend` protocol (`state()`, `state_update()`, `images()`, `start_job(params)`, `control(worker_id, action, value)`, `output_png()`, `input_png()`, `report()`); `backend.py` implements it for the real coordinator, `tests/helpers/dashboard.py` provides a fake.

| Route | Auth | Purpose |
|---|---|---|
| `GET /` | — | `302` → `/dashboard` (reserved: a public landing page may replace this redirect later; build no landing page now) |
| `GET /dashboard` | session (else `302 /login`) | `static/index.html` |
| `GET /login` | — | `static/login.html`; with `?failed=1` the server removes the `hidden` attribute from the fixed `<p id="login-error" hidden>That token did not match.</p>` element by replacing a fixed byte marker (nothing from the request is ever reflected, and no JS is needed) |
| `POST /login` | Origin | form (`application/x-www-form-urlencoded`) or JSON `{"token": "..."}`; rate-limited per address even when the token is right; success → session cookie + `303 /dashboard` (form) or `{"ok": true}` (JSON) |
| `POST /logout` | session + CSRF | ends the session, `303 /login` |
| `GET /static/<file>` | — | from the in-memory static table (correct `Content-Type`, `Cache-Control: no-cache`) |
| `GET /healthz` | — | `{"ok": true}` |
| `GET /api/state` | session | full snapshot (schema below) incl. the session's CSRF token |
| `GET /api/images` | session | `[{"name", "width", "height"}]` from `data/images` (S.9 item 7 rules) |
| `POST /api/job/start` | session + CSRF + Origin | body `{"policy", "alpha", "image", "blur_iterations", "verification", "adaptive"}` validated strictly; `409 {"error":"job_running"}` if a job runs |
| `POST /api/workers/{id}/control` | session + CSRF + Origin | `{"action": "crash"|"leave"|"set_malicious"|"set_slowdown"|"set_drop", "value": ...}`; `403` unless `security.lab_mode` **and** `dashboard.demo_controls` (the worker also needs `--lab-mode --allow-demo-control`, so the trusted local worker always ignores it) |
| `GET /api/output.png`, `GET /api/input.png` | session | latest output / the job's input image (`404` if none) |
| `GET /api/report` | session | latest `report.json` |
| `GET /ws` | session + Origin | WebSocket: first message `{"kind":"snapshot","data":<state>}`, then `{"kind":"event","data":{...}}` per event and `{"kind":"state","data":{...}}` every `push_interval_s` |

**State schema** (`/api/state` and the snapshot message; field names are part of the spec):
```json
{
  "coordinator": {"name": "lab-laptop", "address": "192.168.0.10:50010", "fingerprint_short": "642fca8dcb6a6b35",
                  "version": "0.1.0", "lab_mode": false, "demo_controls": false},
  "job": {"status": "idle|running|finished|failed", "job_id": "j_…", "policy": "tesar", "alpha": 0.5,
          "image": "test_2048.png", "elapsed_s": 12.4, "tiles_total": 256, "tiles_done": 120,
          "tiles_verified": 31, "output_correct": null, "differing_pixels": null, "makespan_s": null},
  "grid": {"rows": 16, "cols": 16, "base_tile": 128, "width": 2048, "height": 2048},
  "tiles": [["d", 2, 1], ["r", 0, 0], ["p", -1, 0]],
  "workers": [{"id": "w_…", "name": "phone-a", "device_class": "phone", "platform": "android",
               "state": "ACTIVE", "trusted": false, "color": 2, "rep": 0.83, "lambda": 0.004,
               "rtt_ms": 12.1, "bw_kbps": 5400, "battery": {"pct": 87, "charging": false},
               "slots": 1, "inflight": 1, "tasks_ok": 40, "failed": 1, "wrong": 0,
               "energy_pred_j": 31.2, "energy_meas_j": 28.9, "avg_chunk": 3.4, "strikes": 0}],
  "metrics": {"speedup_est": 2.7, "attempts": {"ok": 0, "timeout": 0, "lost": 0, "error": 0, "late": 0},
              "verifications": 0, "mismatches": 0, "replicas": 0, "quarantined": 0},
  "events": [],
  "csrf": "…"
}
```
Tile codes: `p` pending, `r` running, `d` done, `y` verifying, `v` verified, `w` wrong (caught), `i` invalidated; then the worker colour index (−1 = none) and a verified flag. The compact `state` push carries `job`, `workers`, `metrics`, `tiles_changed: [[index, code, color, verified], …]` and `dropped`.

#### P11.4 UI design (vanilla HTML/CSS/JS, no libraries, no external fonts or URLs)

**Design tokens (`tokens.css`).** All colours, spacing, radii, shadows and type sizes are CSS custom properties defined once for the light theme on `:root[data-theme="light"]` and once for dark on `:root[data-theme="dark"]` (the same set of names). Starting values (contrast verified by `test_ui_static.py`; adjust a value only if the test fails, and record it):

| Token | Light | Dark | Use |
|---|---|---|---|
| `--bg` | `#f5f7fb` | `#0d1117` | page background |
| `--surface` | `#ffffff` | `#151b24` | cards, app bar |
| `--surface-2` | `#eef1f7` | `#1c2430` | inputs, pending tiles, table stripes |
| `--border` | `#dfe4ec` | `#2a3442` | card and input borders |
| `--text` | `#111827` | `#e6e9ef` | primary text |
| `--text-muted` | `#566074` | `#9aa5b8` | labels, secondary text |
| `--accent` | `#2f5bea` | `#7ea3ff` | primary buttons, links, progress, focus |
| `--on-accent` | `#ffffff` | `#0d1117` | text on accent |
| `--ok` | `#15803d` | `#4ade80` | ACTIVE, correct, success |
| `--warn` | `#b45309` | `#fbbf24` | SUSPECT, verifying, warnings |
| `--bad` | `#b91c1c` | `#f87171` | DEAD/QUARANTINED, wrong, errors |
| `--info` | `#0369a1` | `#38bdf8` | info events |
| `--focus` | `#2f5bea` | `#7ea3ff` | 2 px focus ring, offset 2 px |

Spacing scale 4/8/12/16/24/32 px; radius 12 px cards, 8 px inputs/buttons, 999 px pills; one soft shadow per theme; type: `system-ui, -apple-system, "Segoe UI", Roboto, Ubuntu, sans-serif`, sizes 12/13/14/16/20/24 px, numbers with `font-variant-numeric: tabular-nums`, addresses and ids in `ui-monospace, SFMono-Regular, Menlo, Consolas, monospace`. Motion 150–250 ms ease-out; everything animated is disabled under `prefers-reduced-motion: reduce`.

**Worker colours:** a fixed, colour-blind-aware palette of 10, readable on both themes: `#0072B2`, `#E69F00`, `#009E73`, `#CC79A7`, `#D55E00`, `#56B4E9`, `#8C6D31`, `#7B61FF`, `#3BA99C`, `#B8860B`; colour index = order of first connection (stable for the session). The trusted local worker always uses a neutral slate (`#64748B`) and a "trusted" shield icon.

**Theme switching (`theme.js`).** A three-way control in the app bar — *System · Light · Dark* (segmented button group with icons and text labels, `aria-pressed`). The choice is stored in `localStorage["tesar.theme"]`; *System* follows `prefers-color-scheme` live (listen for changes). `theme.js` is loaded in `<head>` **without** `defer` and only sets `document.documentElement.dataset.theme` before first paint (no flash of the wrong theme); `app.js` (deferred) wires the control. The canvas reads its colours from the computed custom properties and redraws on theme change. The login page uses the same tokens and `theme.js`.

**Layout (`index.html`, `style.css`).**
1. **App bar** (sticky): logo mark (inline SVG) + "TESAR-Live"; connection pill (`● Live` green / `◌ Reconnecting…` amber with retry countdown / `○ Offline` red) driven by the WebSocket state, with automatic reconnect (1, 2, 4 … 15 s); coordinator address chip in monospace with a **Copy** button ("Workers connect to 192.168.0.10:50010"); theme control; **New job** primary button; account menu with **Log out**.
2. **Progress strip** under the app bar: thin bar (tiles done / total) with an accessible label.
3. **KPI row** of six stat cards (label, big number, small sub-line): *Progress* (120 / 256 tiles, 47 %), *Elapsed* (mm:ss), *Speed-up* (×2.7 vs local estimate), *Workers* (5 active / 6), *Reliability* (31 verified · 2 failures · 0 wrong in output), *Energy* (total predicted J, measured when available).
4. **Main area** — desktop (≥ 1200 px): 12-column grid, **Tile map** card spanning 7 columns, **Workers** panel spanning 5; tablet (768–1199 px): tile map full width, workers below as a 2-column card grid; phone (< 768 px): one column, KPIs two per row, the job form opens full screen.
5. **Events** card (full width): newest first; filter chips *All · Info · Warnings · Errors* with counts; search box; **Pause** toggle (when paused, a "12 new events" pill appears; clicking it resumes and scrolls to the top); each row = time (`HH:MM:SS.mmm`), severity icon + colour, short human sentence ("phone-b timed out on 2 tiles — reassigned"), and a disclosure to show the raw event JSON. At most 500 rows in the DOM.

**Tile map card.** Title with the image name and grid size; the canvas (device-pixel-ratio aware, square cells with 1 px gaps, rounded 2 px); legend of worker colours and tile states below it. States: *pending* `--surface-2`; *running* worker colour at 45 % with animated diagonal hatching (static hatching under reduced motion); *done* solid worker colour; *verifying* done + 2 px `--warn` outline; *verified* done + small check glyph; *wrong (caught)* `--bad` flash for 1 s, then pending; *invalidated* pending fill + dashed `--bad` outline. **Hover/focus tooltip**: tile id, row/column, state, worker name, verified, number of attempts. The canvas is focusable; arrow keys move a visible cursor between tiles and the tooltip follows (keyboard access). A visually hidden live region summarizes progress every 10 % ("120 of 256 tiles done, 31 verified"). Before any job: an illustrated empty state "No job yet — start one to watch tiles being computed across devices" with a **New job** button.

**Result panel** (inside the tile map card, after a job): a large status banner — `✓ Output correct` (ok) or `✗ Output incorrect — 1 234 pixels differ` (bad) — with makespan, speed-up, verifications and repaired tiles; input and output thumbnails side by side (click opens a `<dialog>` lightbox, closable with Esc); buttons **Download output.png** and **Download report.json**.

**Workers panel.** One card per worker, sorted ACTIVE first then by name; a "Cards / Table" toggle switches to a compact sortable table with the same fields. Card content: colour dot + name + device icon (phone/laptop, inline SVG `<symbol>` sprite in `index.html`) + "trusted" shield for the local worker; **state badge** with text and icon (ACTIVE green, PROBING blue, SUSPECT amber, DEAD grey, QUARANTINED red, LEFT dark) — colour is never the only signal; reputation as a bar with its value; λ; RTT ms; bandwidth (KB/s or MB/s); battery icon with % and a bolt when charging (`—` when unknown); done / failed / wrong; energy predicted / measured J; in-flight / slots; average chunk size. QUARANTINED cards are dimmed with a red left border and the reason. **Empty state** when no remote worker is connected: "No devices yet" with the two commands to copy (`python -m mdc.cli enroll --name phone-a --qr` and `python -m mdc.worker --join-file phone-a.join --coordinator <address>`). **Demo controls** (only when `demo_controls`): an overflow "⋯" menu per card with *Crash*, *Make malicious*, *Slow ×3*, *Back to normal*; destructive actions need an inline two-step confirm inside the menu (never `alert`/`confirm`/`prompt`).

**New job drawer.** Slides in from the right (full screen on phones), focus-trapped, Esc closes, returns focus to the button. Fields, each with a one-line helper text:
- *Policy* — select with a description under it that changes with the choice: tesar "balances speed and reliability (the paper's method)", fastest, most_reliable, round_robin, local.
- *Speed ↔ Reliability (α)* — range 0–1 step 0.05 with tick labels "Reliability · Balanced · Speed", the numeric value, and a live sentence ("α = 0.70: prefers faster devices, still avoids unreliable ones"); disabled unless the policy is tesar.
- *Image* — select showing name and size from `/api/images`.
- *Blur iterations* — number 1–64 with "higher = more computation per tile".
- *Verify results* and *Adaptive chunking* — switches with explanations.
- **Start job** button (disabled while a job runs, shows a spinner while the request is in flight); server errors appear inline in plain language (409 → "A job is already running").

**Toasts** (bottom-right, `aria-live="polite"`, max 4, 5 s, pause on hover, dismiss button): worker joined/left, worker quarantined (error style), job started, job finished (correct/incorrect), API errors.

**Login page (`login.html`).** Centered card on `--bg`: logo, "Sign in to the TESAR-Live dashboard", one password field for the admin token with a show/hide toggle (works without JS as a plain field), a helper line "The token is in `~/.mdc/admin_token` on the coordinator laptop (readable only by you)", primary **Sign in** button, the fixed error message when `?failed=1`, theme follows the saved choice. Plain `<form method="post" action="/login">`; no JavaScript required to sign in.

**Implementation rules.**
- DOM built only with `createElement`, `textContent`, `setAttribute`, `classList`, `replaceChildren` (no HTML sinks, G.4). Styling via classes and CSS custom properties; per-element colours via `element.style.setProperty("--c", value)` from JS (CSSOM is allowed by the CSP; inline `style=` attributes in HTML are not).
- Rendering is batched with `requestAnimationFrame`; WebSocket `state` messages only mark data dirty.
- All fetches send `X-MDC-CSRF` and `credentials: "same-origin"`; a 401 anywhere redirects to `/login`.
- Numbers formatted with `Intl.NumberFormat`; times with zero-padded `HH:MM:SS.mmm`.
- Accessibility: landmarks (`header`, `main`, `nav`, `section` with headings), every control labelled, visible focus ring, logical tab order, WCAG AA contrast in both themes (text ≥ 4.5:1, large text and UI components ≥ 3:1), no information by colour alone, respects reduced motion.
- `index.html` contains no inline script or style; `favicon.svg` is a simple tile-grid mark in the accent colour.

#### P11.5 Tests

- `test_httpserver.py`: request-line and header parsing, limits, duplicate headers, `Transfer-Encoding` → 501, bad methods → 405, `HEAD`, path normalization and traversal attempts, slowloris (partial head never completed → closed after `request_timeout_s`), one request per connection, generic 500 without traceback, connections closed on stop.
- `test_websocket.py`: RFC 6455 accept-key vector, handshake validation (version, key length, missing upgrade), masked/unmasked frames, 16/64-bit lengths, oversize → 1009, binary → 1003, fragmentation → 1003, invalid UTF-8 → 1007, ping → pong, close echo, server ping timeout.
- `property/test_fuzz_http.py`: random bytes and mutated valid requests into the parser and the frame decoder only ever produce a 4xx/close, never another exception or a hang.
- `test_dashboard.py`: `/api/state` structure against the schema above, job start + 409, images list, push loop (snapshot first, then events and state updates), slow-client queue bound and `dropped`, integration test against a real coordinator running a small job.
- `security/test_sec_dashboard.py` and `security/test_sec_http.py`: every S.9 control (G.3 row 11), using `tests/helpers/http_client.py` (raw-socket HTTP/WS client — no `urllib`/`requests`).
- `test_ui_static.py`: every `getElementById`/`querySelector('#…')` id used in `app.js` exists in `index.html`; both themes define the same token set; computed WCAG contrast of `--text`/`--text-muted`/`--accent`/`--ok`/`--warn`/`--bad`/`--info` on `--surface` and `--bg` meets AA in light and dark, and `--on-accent` on `--accent` too; `theme.js` is in `<head>` without `defer`; no external URLs; no forbidden sinks; `login.html` form posts to `/login` with no script required; the reduced-motion media query exists.
- `test_requirements_compliance.py` gains: the dashboard module imports no forbidden package; `HttpServer` uses `asyncio.start_server`.

**Manual check (in a real browser — tests set `Origin` by hand and cannot catch browser behaviour):** run coordinator + `hetero_faulty6` cluster (`--set security.lab_mode=true --set dashboard.demo_controls=true`), open `http://127.0.0.1:8080/`, log in with the token, switch System/Light/Dark and reload (choice persists, no flash), start a job from the drawer, press *Crash* on a worker mid-run and watch its tiles return to pending and get picked up by others, press *Make malicious* on another and watch it get caught and quarantined, check the result banner, download the report, resize to phone width, tab through the page with the keyboard, and confirm the page works with the network cable/Wi-Fi off (loopback only). Take screenshots of both themes for `docs/images/`.

**Acceptance:** all of the above works; gate PASS; screenshots committed.

---

### Phase 12 — Android/Termux deployment, diagnostics and calibration

**Owner:** Sara · **Branch:** `phase-12-deployment` · **Requirements touched:** see Section 0.4

**Goal:** run workers on real phones; make the real-world problems easy to diagnose.

**Do:**
1. `scripts/package_worker.sh`: create `dist/mdc-worker.zip` containing `mdc/__init__.py`, `mdc/common/`, `mdc/tasks/`, `mdc/worker/`, `requirements-worker.txt`, `scripts/termux_setup.sh`, and a short `WORKER_README.txt`. (Workers import nothing from `mdc.coordinator` or `mdc.dashboard`: enforced by `check_worker_isolation.py`, and `test_deployment.py` asserts the zip contains no `mdc/coordinator/`, `mdc/dashboard/` or `config.py` files and that importing `mdc.worker` from the unzipped tree in a fresh interpreter loads no `yaml`, `PIL`, `cryptography` or dashboard module.)
2. Easy transfer: document `python -m http.server 8000 --directory dist` on the laptop and `curl -O http://LAPTOP_IP:8000/mdc-worker.zip` on the phone, **for the code zip only** (it contains no secrets; also publish its SHA-256 and show how to check it with `sha256sum` on the phone). Join codes must **never** be served over plain HTTP: transfer them by scanning the ASCII QR printed by `python -m mdc.cli enroll --name phone-a --qr` (copy the scanned text into `termux-clipboard-get > phone-a.join && chmod 600 phone-a.join`), or by USB (`adb push`). Stop the HTTP server after the download.
3. `scripts/termux_setup.sh` (runs inside Termux):
   ```
   pkg update -y && pkg upgrade -y
   pkg install -y python python-numpy termux-api unzip
   termux-wake-lock            # keep CPU awake while worker runs
   echo "Install the Termux:API app (F-Droid) if termux-battery-status fails"
   termux-battery-status || true
   ```
4. `docs/DEPLOYMENT_TERMUX.md`, step by step, including:
   - Install **Termux and Termux:API from F-Droid** (the Play Store builds are outdated). Both must come from the same source.
   - Grant Termux:API permissions; disable battery optimization for Termux (Android Settings → Apps → Termux → Battery → Unrestricted); keep the notification; `termux-wake-lock`.
   - Unzip and start: `python -m mdc.worker --join-file phone-rafi.join --device-class phone --battery termux` (with `--coordinator IP:50010` if discovery fails; the pinned fingerprint still protects the connection).
   - Lost or stolen phone: `python -m mdc.cli revoke --name phone-rafi` (takes effect immediately, active session closed).
   - **Network troubleshooting checklist:** (a) laptop firewall must allow inbound TCP 50010 and UDP traffic (Windows Defender Firewall: allow Python on Private networks; Linux `ufw allow 50010/tcp` and `ufw allow 50000/udp` on workers that use discovery); (b) client isolation on campus/public WiFi blocks device-to-device traffic — test with `curl http://LAPTOP_IP:8000` from the phone; if it fails, use a personal router or a phone hotspot (the hotspot phone itself can be a worker); (c) beacons blocked → use `--coordinator`; (d) wrong interface detected on the laptop (VPN, virtual adapters) → set `network.advertise_host` explicitly.
   - How to read measured energy (phone must be unplugged; screen state affects drain — keep screens off during runs and note it in OBSERVATIONS.md).
5. Extend the worker's `--diag` (built in Phase 3) where needed: platform info, battery provider result, a benchmark, beacon listening result for 5 s, and a TCP connect test to `--coordinator` if given. Add `python -m mdc.coordinator --diag`: prints detected interfaces/IPs, checks port availability, sends a test beacon.
6. Calibration helper: `python -m mdc.cli calibrate-energy --runs runs/<dir>` reads measured vs predicted energy per device from reports and suggests `p_compute_w` values (least squares on compute_s and transfer_s). Print suggestions only; the team decides and records chosen values in DECISIONS.md.

**Additional rules (all mandatory):**
- `scripts/package_worker.sh` is a thin wrapper around `scripts/package_worker.py` (Python, so it is unit-tested). The zip is **deterministic** (sorted entries, fixed timestamps and modes): the same sources always give the same SHA-256, so the hash printed on the laptop is the one `sha256sum -c` checks on the phone. The build refuses files containing a join code or private-key pattern and prints the SHA-256 and the exact phone-side commands.
- `report.json` per worker gains `compute_s` and `transfer_s` (measured) for calibration. `calibrate-energy` (in `mdc/calibrate.py`) fits `measured − idle_W·makespan ≈ p_compute·compute_s + p_tx·transfer_s` per device class by non-negative least squares (exact for two unknowns), needs ≥ 2 samples per class, prints suggestions only and never edits configuration.
- `python -m mdc.coordinator --diag` creates the certificate if it does not exist yet (to show the fingerprint workers must pin) and prints interfaces/IPs, port availability (TCP and UDP), firewall hints per OS, and a test beacon; it never prints join codes, device secrets or the dashboard token.
- `docs/DEPLOYMENT_TERMUX.md` §8 is a **real-device checklist** for the final manual test session (Phase 14): what to install, how to enroll by QR, how to start, what to watch on both consoles, how to walk a phone out of range, what to record in OBSERVATIONS.md, and how to check that the pinned reference hash from Phase 2 is reproduced on the phone's ARM CPU (`python -m mdc.cli reference --check-hash`).

**Acceptance:** gate PASS; the worker zip builds deterministically; the checklist is complete. The physical test with real phones is **not** part of this phase's acceptance: Claude cannot carry phones around, and the team runs all manual and real-device tests together in the final session (Phase 14, `docs/MANUAL_TEST_PLAN.md`).

---

### Phase 13 — Experiment framework and plots

**Owner:** Sara · **Branch:** `phase-13-experiments` · **Requirements touched:** see Section 0.4

**Goal:** reproducible, statistically honest results.

**Do:**
1. Experiment config format (`configs/experiments/*.yaml`):
   ```yaml
   name: e2_alpha_sweep
   cluster_profile: configs/cluster_profiles/hetero_faulty6.yaml
   repetitions: 5
   base_overrides:
     - job.image_path=data/images/test_1024.png
     - job.blur_iterations=6
   matrix:                       # cartesian product
     scheduler.policy: [tesar]
     scheduler.alpha: [0.0, 0.25, 0.5, 0.75, 1.0]
   timeout_s: 300
   ```
2. `experiments/run_matrix.py CONFIG [--dry-run] [--only N]`: for each matrix point × repetition: choose a fresh port, start the coordinator (`--headless --run-job --exit-after-job --wait-workers K --output-dir runs/<name>/<point_id>/rep<i>`) with seed `experiment.seed + i`, start the cluster with the same seed, wait, collect, kill the cluster, sleep 1 s. Resume support: skip runs whose `report.json` exists. Append one row per run to `runs/<name>/results.csv` with all matrix parameters and the metrics from Section 11.3. Print a progress line per run.
3. Also support a "local baseline" run per point automatically (policy=local) or as part of matrix, so speedup can be computed.
4. `experiments/plots.py EXPERIMENT_DIR`: produce PNG + PDF figures with mean ± 95% CI (t-distribution) error bars, axis labels with units, saved under `EXPERIMENT_DIR/figures/`:
   - **E1** `e1_makespan_by_policy.png` (bar), `e1_failures_by_policy.png` (stacked bar of timeout/lost/error).
   - **E2** `e2_tradeoff_curve.png`: x = α, left axis makespan (or speedup), right axis wasted work / failed attempts; plus `e2_pareto.png`: speedup vs job-level reliability proxy (1 − failed_attempts/attempts) with points labelled by α. **This is the headline figure mirroring the paper's tradeoff.**
   - **E3** makespan and wasted work vs failure intensity (drop/crash probability), one line per policy.
   - **E4** adaptive vs fixed chunking: makespan and number of messages under heterogeneous bandwidth.
   - **E5** malicious: detection latency and final-output correctness rate vs `verification.base_prob`, and verification overhead (%).
   - **E7** greedy vs MILP objective gap (box plot) on saved snapshots.
5. Create experiment configs `e1`–`e5`, `e7` (Section 3) with sensible matrices (keep each experiment runnable in under ~30 minutes on one laptop with default sizes; document expected runtime at the top of each file).
6. `docs/EXPERIMENTS.md`: what each experiment asks, its hypothesis, how to run it, how to read the figures, threats to validity (local simulation ≠ real phones; app-level shaping ≠ real radio behavior; energy constants are estimates).

**Additional rules (all mandatory):**
- **Matrix keys** are configuration keys or `cluster.<flag>`; the latter becomes a worker option for every worker through `local_cluster.py --extra-args` (lab-mode profiles only) — this is how E3 varies the drop probability.
- **Isolation per run:** fresh port and fresh temporary state directory (enrollment, certificate) per run; seeds `seed + rep` for the coordinator and the cluster; runs are executed repetition-major so an interrupted experiment has balanced partial results; resume skips runs that have a `report.json`.
- **Local baseline:** `local_baseline: true` adds one `policy=local` run per repetition; plots then report a *measured* speed-up per repetition (else the report's estimated speed-up).
- **Confidence intervals:** mean ± t(0.975, n − 1)·s/√n; with n = 1 no bar is drawn; failed runs are excluded from metric means but counted (and count as incorrect in E5's correct-output rate).
- **E7** runs ordinary small jobs and solves the MILP afterwards on each saved `snapshot.json` (first 24 tiles).
- Figures use the same colour palette as the dashboard, readable in print, with axis labels and units.
- Copy the first full results (figures + `summary.csv` per experiment) to `docs/results/<experiment>/` with a short, honest `docs/results/README.md` reading (including negative results, e.g. "on one laptop offloading does not pay, because all emulated devices share one CPU"); raw `runs/` stays out of git.

**Acceptance:** `python experiments/run_matrix.py configs/experiments/e1_baselines.yaml` then `python experiments/plots.py runs/e1_baselines` produce the figures with CIs; results.csv has one row per run; `docs/results/` populated for every experiment.

---

### Phase 14 — Documentation, compliance report, demo and final manual testing

**Owner:** Sara · **Branch:** `phase-14-final` · **Requirements touched:** all (final evidence)

**Do:**
1. `README.md`: project summary; research basis (paper citation and one paragraph on what TESAR is and how this project implements it); team (Taeen: Phases 0–7, Sara: Phases 8–14, with one line each on what those phases contain); feature list; architecture diagram (Section 4); a "Lab requirements" table linking to `docs/REQUIREMENTS_COMPLIANCE.md`; quick start (laptop-only in 3 commands: make images, start the coordinator, `local_cluster.py hetero5`; the default `max_connections_per_ip: 8` already allows the 5 emulated workers on one IP); two-laptop start; real phones; dashboard screenshots in **both** themes; sample console output from coordinator and worker; repository map; how to run tests, the gate and experiments; licence; an **"AI assistance"** section that the team fills in according to the course's rules (leave the heading and a placeholder sentence; do not invent its content).
2. `docs/ARCHITECTURE.md`: components, data flow of one task (assign → result → verify → assemble) with the NET lines it produces, state machines, threading/async model, the three logs, design decisions from 4.1 and DECISIONS.md.
3. `docs/REQUIREMENTS_COMPLIANCE.md`: Section 0.4 table expanded — for each requirement: the claim, the exact files and line ranges (kept valid by the P14 gate check), a short code excerpt, sample console output, the tests that verify it, and **how to demonstrate it live in under one minute** (commands to type and what the examiner will see). Include the list of third-party packages with one line each on why none of them handles networking.
4. `docs/MANUAL_TEST_PLAN.md`: the final manual test session, as checklists with *steps*, *expected result*, *actual result*, *pass/fail*, *notes* columns (blank for the team to fill in):
   - **M1 Two laptops on one Wi-Fi** (R2): coordinator on laptop A with `--bind 0.0.0.0`; worker on laptop B with `--coordinator <A's IP>:50010`; and once with beacon discovery; firewall notes.
   - **M2 Five simultaneous clients** (R3): ≥ 5 workers across ≥ 2 machines (or one machine; the default per-IP limit of 8 allows it) join; a job completes; consoles show interleaved activity; one worker is frozen (`kill -STOP`) and the others keep working.
   - **M3 Protocol walk-through** (R4): run with `--net-log verbose` and read one task's full exchange on both consoles next to `docs/PROTOCOL.md`.
   - **M4 Reliability** (R5): pull a worker's Wi-Fi mid-job (SUSPECT → DEAD → tasks reassigned → correct output); kill a worker; restart it and watch it reconnect with backoff; revoke a device and watch its session close.
   - **M5 Console logs** (R6): every client and the server show timestamped NET lines for each of the above; screenshot each console.
   - **M6 Malicious worker:** start one worker with `--lab-mode --malicious-prob 1.0`; it is struck, quarantined, its tiles repaired; output correct.
   - **M7 Dashboard in a real browser:** login, both themes + System, persistence, job drawer, demo controls, result banner and downloads, keyboard-only navigation, phone-width layout, works offline.
   - **M8 Real phones (Termux):** follow `docs/DEPLOYMENT_TERMUX.md` §8 with ≥ 2 phones; ARM reference hash check; walk one phone out of range; battery/energy readings; record findings in OBSERVATIONS.md.
   - **M9 Security spot checks:** tampered join file rejected; wrong certificate pin refused; dashboard refuses a request without a session.
   - **M10 Demo rehearsal:** run `docs/DEMO_SCRIPT.md` end to end within 5 minutes, including the fallback plan.
5. `docs/DEMO_SCRIPT.md`: a 5-minute live demo plan:
   1. Show the coordinator console (LISTEN, BEACON) and the dashboard; phones/laptops join (ACCEPT/HELLO/WELCOME lines appear on both sides, cards appear in the dashboard).
   2. Run `local` policy → note the time.
   3. Run `tesar` α = 0.5 → faster; tiles coloured by device; point at TASK_ASSIGN/TASK_RESULT lines.
   4. Walk a phone out of range / press *Crash* → SUSPECT → DEAD → tiles reassigned → correct output.
   5. Make a worker malicious → caught by verification → quarantined → damaged tiles repaired (taint propagation) → output still correct ✓.
   6. Show the α trade-off figure from E2 and explain it in terms of the paper.
   Include a fallback plan if the room Wi-Fi blocks traffic (personal router or phone hotspot; or a laptop-only cluster) and a one-line answer for each lab requirement.
6. `docs/VIVA_NOTES.md`: about 30 likely questions with short answers and the file/function where the answer lives — e.g. "Why a length prefix?", "How do you handle 5 clients at once?", "What happens if a worker disappears mid-task?", "How is a dishonest worker detected?", "Why TLS pinning instead of a CA?", "Where is the HTTP request parsed?", "How does the WebSocket handshake work?", "What exactly is TESAR and which parts are from the paper?", "Why −ln R?", "How is λ estimated?", "Why is the energy budget per job?". Split by owner (questions about Phases 0–7 / 8–14) so each developer prepares their part — and both prepare the protocol and the requirements questions.
7. Code polish: `compileall` clean; dead code removed; every module has a docstring and every public function type hints (`tests/test_code_quality.py` enforces both); no TODO/FIXME (security-critical modules are enforced by G.4; elsewhere move them to PROGRESS.md "Future work").
8. Final `PROGRESS.md` section "Future work / research directions": competing offloaders and incentives, mobility prediction, learning-based failure prediction, radio-level energy measurement, an exact online re-optimization every N seconds using the MILP, a public landing page for the dashboard.
9. **Final manual testing session:** stop and hand `docs/MANUAL_TEST_PLAN.md` to the team. When they report results, record them (and any fixes) in PROGRESS.md and OBSERVATIONS.md; fixes go on this branch with tests, then the gate runs again.

**Acceptance:** a new person can clone, install, run the laptop-only demo and the tests by following README alone (P14 gate check); `python scripts/phase_gate.py --phase 14 --repeat-e2e 3` passes, including the soak test; REQUIREMENTS_COMPLIANCE, MANUAL_TEST_PLAN, DEMO_SCRIPT and VIVA_NOTES exist and are complete; the manual test plan has been executed by the team and its results recorded.

## 10. Event catalogue (`events.jsonl`)

Every event: `{"t": float, "wall": "ISO", "type": "...", ...}`. Implement at least these types with these fields. A field belongs to the phase that introduces its model (e.g. `predicted_R` from Phase 7, `predicted_energy_j` from Phase 8, `cost` from Phase 9); before that phase it is omitted, never filled with a fake value.

| type | fields |
|---|---|
| `coordinator_started` | ip, tcp_port, policy, config_hash |
| `worker_connected` | worker_id, name, platform, device_class, slots, bench_ms_per_unit, battery |
| `worker_auth_failed` | peer, reason |
| `worker_state` | worker_id, name, old, new, reason |
| `probe_done` | worker_id, bw_bytes_per_s, rtt_s, timed_out |
| `job_started` | job_id, job_type, policy, alpha, n_tasks, rows, cols, halo |
| `attempt_sent` | attempt_id, task_ids, n_tiles, worker_id, purpose, predicted_s, timeout_s, bytes_in, est_rtt_s, est_bw_bytes_per_s, predicted_R, predicted_energy_j, cost |
| `attempt_result` | attempt_id, worker_id, status, compute_ms, queue_ms, total_s, bytes_out |
| `attempt_timeout` | attempt_id, worker_id, waited_s |
| `attempt_lost` | attempt_id, worker_id, reason |
| `attempt_late` | attempt_id, worker_id, accepted (bool) |
| `task_done` | task_id, worker_id, verified |
| `task_fallback_local` | task_id, attempts |
| `verify_started` | task_ids, producer, verifier, reason ("probation"/"random"/"replica") |
| `verify_result` | task_ids, producer, verifier, match |
| `worker_strike` | worker_id, strikes |
| `worker_quarantined` | worker_id, strikes, retro_invalidated |
| `task_invalidated` | task_id, cause |
| `worker_ineligible_battery` | worker_id, pct |
| `energy_budget_exhausted` | worker_id, spent_j, budget_j |
| `job_finished` | job_id, makespan_s, output_correct |
| `attempt_cancelled` | attempt_id, worker_id, reason |
| `worker_cooldown` | worker_id, seconds, error |
| `verification_skipped` | task_ids, reason |
| `local_worker_restarted` | pid, exit_code |
| `dashboard_started` | host, port, tls |

Every event that corresponds to network activity also produces a console NET line (Section 6.5); the mapping is kept in one table in `docs/ARCHITECTURE.md`.

## 11. Outputs per run (`output_dir/`)

### 11.1 Files
`output.png`, `reference.png` (cached by image+params hash in `runs/.cache/`), `report.json`, `events.jsonl`, `snapshot.json` (estimator state at job start), `config_effective.yaml`, `coordinator.log`.

### 11.2 `snapshot.json`
Per worker: speed per kind, rtt, bw, rep, λ, battery, budget, slots, trusted; plus job task list with work units and byte estimates.

### 11.3 `report.json` / results.csv metrics
```
job_id, policy, alpha, kappa, adaptive_chunking, verification_enabled, replication, seed,
image, blur_iterations, n_tiles, n_workers_remote,
makespan_s, local_estimate_s, speedup (= local_estimate_s / makespan_s; also store measured local makespan when a local run exists),
attempts_total, attempts_ok, attempts_timeout, attempts_lost, attempts_error, attempts_late, attempts_cancelled,
wasted_work_s (compute time of attempts whose results were not used, excluding verification),
replicas, verifications, verification_mismatches, verification_overhead_pct, tiebreaks, free_replica_matches, repaired_tasks, quarantined, idle_baseline_w,
reliability_target, max_replicas, allow_local,
detection_latency_s (per malicious worker, list), wrong_results_reached_final,
output_correct, differing_pixels,
messages_sent, bytes_sent, bytes_received, avg_chunk_tiles,
per_worker: {name: {tasks_ok, failed, wrong, rep_final, lambda_final, energy_pred_j, energy_meas_j, battery_start, battery_end, avg_rtt_ms, bw_kbps, compute_s, transfer_s}}
```

## 12. Concurrency and robustness checklist (verify before finishing Phase 5 and again at Phase 14)

- [ ] No blocking calls on the event loop (compute, file I/O of large images, PNG encoding, reference computation all run in `run_in_executor`).
- [ ] Each connection has exactly one reader task and a write lock; no concurrent `writer.write` without the lock.
- [ ] Every `await` on network reads has a timeout or is inside a task that the failure detector can cancel.
- [ ] All background tasks are tracked and cancelled on shutdown; no "Task was destroyed but it is pending" warnings.
- [ ] A task result is accepted at most once (idempotency via attempt status + task status checks).
- [ ] The job can never hang: every inflight attempt ends by result, timeout, loss, or cancellation; max-attempts fallback to local exists.
- [ ] Unknown message types are logged and ignored (forward compatibility), malformed frames close the connection.
- [ ] Random choices use seeded `random.Random` instances (reproducible experiments).
- [ ] All times use `time.monotonic()` except human-readable `wall` timestamps and console timestamps.
- [ ] Looping waits use `wait_event`, never `asyncio.wait_for` (Section 15).
- [ ] The server tracks and closes every connection itself on shutdown; forced stops abort TLS transports.
- [ ] Every network action has its console NET line (R6); `check_requirements.py` passes.
- [ ] A stalled or malicious client never delays other clients (R3, `test_concurrency.py`).

## 13. Definition of done

1. All phases' acceptance criteria met; `python scripts/phase_gate.py --phase 14 --repeat-e2e 3` passes (all test layers, coverage thresholds, lint, types, SAST, forbidden patterns, requirements check, dependency audit).
2. Lab requirements R1–R6 verified by the gate and demonstrated in the manual test session; `docs/REQUIREMENTS_COMPLIANCE.md` complete.
3. Every control in Section S implemented and covered by a test in `tests/security/`; `docs/SECURITY_DESIGN.md` and `SECURITY.md` complete, including residual risks (S.13).
4. Laptop-only demo runs from README instructions.
5. Real-device checklist (Phase 12) and manual test plan (Phase 14) executed by the team, results recorded.
6. Experiments E1–E5 (and E7 if pulp installed) runnable with figures generated.
7. Docs complete: README, ARCHITECTURE, PROTOCOL (incl. dashboard HTTP/WS API), SECURITY_DESIGN, TESTING, DEPLOYMENT_TERMUX, EXPERIMENTS, DEMO_SCRIPT, REQUIREMENTS_COMPLIANCE, MANUAL_TEST_PLAN, VIVA_NOTES, TESAR_ALIGNMENT (filled from the paper if available, else with marked blanks), PROGRESS, DECISIONS, OBSERVATIONS.
8. Every phase merged into `main` through its own pull request, in order.

## 14. Suggested first message to the developer after reading this file

"I have read the full specification, including the team workflow (Section 0.3), the lab requirements (Section 0.4), the security architecture (Section S) and the phase gate (Section G). `.phase` on `main` says the last completed phase is N−1, so I will build **Phase N — <title>** on branch `<branch>`. I will stop when its gate passes, push the branch, open the pull request and summarize what to review. Say 'go' to start."

## 15. Platform facts and pitfalls (read before Phases 0, 3, 4 and 11)

These are facts about Python, asyncio, Android and browsers that the implementation must respect. Each has a regression test where noted.

1. **`asyncio.wait_for` can swallow cancellation on Python ≤ 3.11** (CPython gh-86296): if the inner wait completes just as the task is cancelled, the cancellation is lost and a loop keeps running, so shutdown hangs. Use `mdc.common.timeutil.wait_event` (built on `asyncio.wait`) for every looping wait; one-shot `wait_for` calls outside loops are fine. Test: start/stop the scheduler 300 times.
2. **`asyncio.Server.wait_closed()` does not wait for connection handlers before Python 3.12** (it does from 3.12). Track every accepted connection and close it yourself; test handlers close their writers in `finally`.
3. **TLS `writer.close()` waits for the peer's `close_notify`** (default up to 30 s). For forced stops use `transport.abort()`.
4. **`asyncio.start_server(ssl=...)` completes TLS before your handler runs.** Limits and bans therefore apply right after TLS; bound TLS with `ssl_handshake_timeout`. `StreamWriter.start_tls` (manual upgrade) only exists from 3.11.
5. **Termux has no working `sem_open`**: no `multiprocessing`/`ProcessPoolExecutor` on workers; use threads (numpy releases the GIL).
6. **Termux and Termux:API must both come from F-Droid** (Play Store builds are outdated and incompatible). Android may kill Termux with the screen off: `termux-wake-lock` and "Unrestricted" battery mode.
7. **University/public Wi-Fi often isolates clients** (device-to-device traffic blocked) and blocks broadcast/multicast. Test with a phone hotspot or personal router; workers fall back to `--coordinator` or the join-code address.
8. **Laptop firewalls** block inbound TCP 50010 / UDP 50000 by default (Windows: allow Python on Private networks; Linux: `ufw allow 50010/tcp`, `ufw allow 50000/udp`).
9. **A plugged-in laptop can report a dying battery** (charge thresholds, "Not charging" status): treat an online Mains/AC supply as charging; Termux `plugged: "UNPLUGGED"` means not charging even when `status` is unknown.
10. **Browsers and `Referrer-Policy: no-referrer`** send `Origin: null` on same-origin POSTs, which breaks Origin-based CSRF checks; use `same-origin` (S.9 item 10). Always test the dashboard login in a real browser.
11. **pulp ≥ 4 ships no solver**; install `highspy`; handle the pulp 3/4 API difference.
12. **Lock files must be universal** (`uv pip compile --universal --python-version 3.11 --generate-hashes`); a lock produced on a newer Python can pin packages that dropped 3.11 or miss 3.11-only dependencies (`async-timeout`-style markers).
13. **pytest's own log capture is a handler you did not install**: redaction must happen at record creation (`LogRecordFactory`), not only in your handlers' filters.
14. **Timing-based tests depend on CPU speed and power state** (a laptop on battery may be throttled): calibrate workloads from `run_benchmark()` and keep tasks long enough that a crash or timeout happens while the job is still running. Never run two heavy suites in parallel.
15. **`-p no:timeout` unregisters the `timeout` marker** and breaks collection under `--strict-markers`; disable timeouts per test with `@pytest.mark.timeout(0)`.
16. **ruff S105 flags constants whose name contains "token"** (e.g. a file-name constant): name it `ADMIN_FILE`; tests generate random tokens instead of literals.
17. **Emulated devices on one laptop share one CPU and one loopback interface**: offloading cannot beat local execution there, and shaped links are only slowed in one direction. Report this honestly in experiments; real speed-up needs real devices.
