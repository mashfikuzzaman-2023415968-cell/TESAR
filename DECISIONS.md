# Decisions and deviations

Every deviation from `TESAR_BUILD_SPEC.md`, every lint/SAST suppression and every non-obvious
choice. Format: **date — phase — decision.** Reason. Alternatives considered.

---

**2026-12-19 — Phase 0 — Ports may be 0 (ephemeral) in configuration.**
Section 5 says ports are in 1..65535. `network.tcp_port`, `network.discovery_port` and
`dashboard.port` also accept 0, meaning "let the OS choose a free port". Reason: tests and the
experiment runner start many coordinators in parallel and must not collide on fixed ports; the
effective port is printed at startup. Alternative: a separate test-only flag — rejected as more
code paths for the same thing.

**2026-12-19 — Phase 0 — `redact.py` and `safe_names.py` implemented in Phase 0, not Phase 1.**
The spec lists them under Phase 1, but the Phase 0 console network logger must already mask secrets
and strip control characters (G.3 row 0). Implementing them once now avoids a temporary stub.
Phase 1 keeps their tests and adds the remaining secret-handling tests (`test_sec_secrets.py`).

**2026-12-19 — Phase 0 — `tests/helpers/procs.py` (`child_env`) created in Phase 0.**
The layout tags it Phase 4, but Phase 0 already starts subprocesses (worker-side import isolation
test). Phase 4 adds the process-group start/kill helpers to the same file.

**2026-12-19 — Phase 0 — NetLog details.**
- The event name must be in the Section 6.5 catalogue (`ValueError` otherwise), so code, catalogue
  and `docs/PROTOCOL.md` cannot drift apart.
- Each event has a default severity from the catalogue's Level column (e.g. `REFUSE` warn,
  `AUTH_FAIL` fail, `PING` verbose, `HEARTBEAT` dim; `LISTEN` and `WELCOME` are green successes); call sites override it where the catalogue
  says so (STATE→SUSPECT/DEAD warn, HTTP 4xx normal, first BEACON normal).
- Field values never contain whitespace (replaced by `_`), so every line splits cleanly into
  `key=value` tokens for `tests/helpers/netlog_capture.py`.
- An in-memory text stream (no `encoding`) counts as Unicode-capable; real consoles whose encoding
  cannot print `→ ← ↔ ·` get the ASCII arrows.
- pytest attaches its capture handlers directly to non-propagating loggers such as `mdc.net`, so
  the independence test checks that handlers on the root logger (where the general log lives)
  never receive NET lines, rather than inspecting `caplog`.

**2026-12-19 — Phase 0 — `load_config(..., cli=...)` takes a mapping of dotted keys.**
Convenience flags (`--bind`, `--port`, `--advertise`, `--dashboard-port`) are passed as
`{"network.tcp_port": 50011}`; `None` means "flag not given". Applied after `--config` and before
`--set`, exactly as Section 5 orders them.

**2026-12-19 — Phase 0 — Phase gate behaviour.**
- The skip/regression baseline is `tests/gate_baseline.json` (committed). It is written only after
  a full PASS and never in CI (`CI=true`).
- The baseline also stores the number of test functions after each phase, so the gate enforces the
  G.3 minimum of new test functions per phase (parametrized cases count once).
- Each phase's gate summary in `PROGRESS.md` is one block that is replaced on every re-run, so the
  file does not fill up with repeated tables.
- Optional-dependency skips (`pulp`) and the no-LAN-interface skip of the R2 bind test are accepted
  only if their reason is recorded here (they are: see "pulp optional" and "LAN-bind test" below).

**2026-12-19 — Phase 0 — Suppressions.**
- bandit B104 / ruff S104 on the default bind `0.0.0.0` in `config.py`: binding all interfaces is
  the point of a LAN coordinator (lab requirement R2). The same `noqa: S104` marks one log-line
  string in `scripts/phase_gate.py`.
- ruff per-file ignores: `tests/**` — S101 (pytest asserts), PLR2004 (expected values), S603 (tests
  start our own tools), S108 (temporary paths in assertions); `scripts/**` and `experiments/**` —
  S603 (fixed argument lists of our own tools, no shell, with timeouts).

**2026-12-19 — Phase 0 — pulp optional.**
`pulp` and `highspy` are optional coordinator dependencies (offline MILP, Phase 9). Tests that need
them skip with a reason containing "pulp" when they are not installed.

**2026-12-19 — Phase 0 — LAN-bind test.**
The R2 test (Phase 4) binds to the machine's LAN address. On a machine with no non-loopback IPv4
interface it skips with the reason "no non-loopback IPv4 interface". The `lan_ip` fixture finds the
address by "connecting" a UDP socket to the documentation address 198.51.100.1 (TEST-NET-2), which
sends no packet.

**2026-12-19 — Phase 0 — Lock files.**
`requirements.lock` and `requirements-worker.lock` were generated with
`uv pip compile --universal --python-version 3.11 --generate-hashes requirements.txt -o requirements.lock`
(and the same for the worker file); the command is also the first comment of each lock file.

**2026-12-19 — Phase 0 — Minimum Python raised from 3.10 to 3.11 (spec updated, agreed by Taeen).**
The dependency audit found many CVEs in Pillow 12.3.0, the last Pillow release for Python 3.10; the
fixed release (13.0.0) requires Python 3.11. A coordinator on 3.10 would therefore always run a
vulnerable image parser. Termux ships Python 3.12+, so phones are unaffected. Changed:
`requires-python = ">=3.11"`, ruff `py311`, mypy `3.11`, CI matrix 3.11 + 3.12, lock files
regenerated with `--python-version 3.11`, and the spec (rule 0.1.10, rule 0.1.17, Sections 2, 3,
G.2, G.5, Phase 0, Phase 4 and Section 15). The asyncio pitfalls that still apply to 3.11 stay in
force (`wait_for` swallowing cancellation, `Server.wait_closed()` not waiting for handlers before
3.12). Alternatives rejected: ignoring the Pillow advisories in pip-audit (weakens a security gate,
forbidden by G.6), or testing only 3.12 while still claiming 3.10 support.

**2026-12-19 — Phase 0 — `noqa: ASYNC109` on `mdc/common/timeutil.wait_event`.** Targeting 3.11
enables ruff's suggestion to use `asyncio.timeout` instead of a `timeout` parameter. The spec fixes
the signature `wait_event(event, timeout)`, and the helper exists precisely to avoid the
`wait_for`/timeout-context cancellation trap (it is built on `asyncio.wait`). Reviewed; kept.

**2026-12-19 — Phase 1 — `noqa: ASYNC109` on `mdc/common/tls.connect_pinned`.** The spec fixes the
signature `connect_pinned(host, port, fp, timeout)`: one deadline covers TCP connect, TLS and the
pin check, and callers (worker reconnect loop, tests, gate) pass a single number. Internally it
uses `asyncio.timeout` (never `wait_for`, which can swallow a cancellation on 3.11). Reviewed; kept.

**2026-12-19 — Phase 1 — Spec example `WELCOME … auth=ok` changed to `verified=ok`.** The spec's own
redaction rule (a key named exactly `auth`, or with a `proof`/`token`/`secret` component, is
secret) masks such NET fields to `***`, so the example line could never be printed as shown. The
example and a note in spec 6.5 now use `verified=ok`; redaction is unchanged.

**2026-12-19 — Phase 2 — Lazy imports in `mdc/cli.py` (ruff `PLC0415` ignored for that file).**
`python -m mdc.cli reference --check-hash` must run on phones to prove cross-platform
determinism, and phones have only numpy (no PyYAML, cryptography or Pillow). The CLI therefore
imports those packages inside the commands that need them; `reference --check-hash` and `bench`
skip loading the YAML configuration. The pinned check image is generated by an integer formula
(no Pillow, no RNG), r=2, iters=8, 240x320; its SHA-256 lives in
`mdc/tasks/image_pipeline.REFERENCE_CHECK_SHA256` and was reproduced on Python 3.11 and 3.12.

**2026-12-19 — Phase 3 — ruff `ASYNC109` ignored under `tests/`.** Test helpers (stub coordinator,
raw worker) take a plain `timeout` argument, mirroring `connect_pinned`; production code keeps the
rule (two reviewed `noqa` lines for spec signatures).

**2026-12-19 — Phase 3 — The worker's NET lines go to `worker-net.log` next to `worker.log`.**
Spec 6.5 wants NET lines in the rotating log file too, and S.7.4 allows the worker only its own
rotating log in its app directory. Two handlers rotating one file would corrupt it, so the worker
keeps two private (0600) rotating logs in the same 0700 directory: `worker.log` (diagnostics and
`SECURITY ...` lines) and `worker-net.log` (NET lines). Nothing else is written; the safety test
checks exactly these files.

**2026-12-20 — Phase 4 — Subnet broadcast assumes a /24 network.** Beacons go to
`255.255.255.255`, to the advertised address's /24 broadcast address and to the multicast group.
Reading the real netmask portably needs platform-specific code (`ioctl`, `ip`, Windows APIs);
/24 is what home and lab Wi-Fi use, and the limited broadcast and multicast copies still reach
workers on larger subnets.

**2026-12-20 — Phase 4 — Coordinator NET lines show attempt ids as their first 12 characters.**
`att_` plus 16 hex digits made `TASK_ASSIGN`/`TASK_RESULT` lines exceed the 160-character limit and
lose their last fields. The coordinator prints `att_` plus 8 hex digits, a prefix of the full id
the worker prints and `events.jsonl` records, so grep still finds every line. `TASK_RESULT` lists
`error`, `bytes` and `total` before `compute`, and omits `compute` for results that were not used,
so an over-long line (very long device names) loses only the least important field.

**2026-12-20 — Phase 4 — The coordinator's `HELLO` line shows `ip:port`, not a name.** HELLO is
printed before authentication, when the claimed identity is not verified yet; showing a name
there would let anyone put any device name on the coordinator's console. From `WELCOME` on, the
peer column is `name@ip`.

**2026-12-20 — Phase 4 — `WorkerRecord` fields beyond spec 7.1.** `speed` (EWMA of ms per work
unit per task kind, spec 8.6), `tiles_done` (accepted task results), `attempts_sent` and
`chunk_tiles_sent` (average chunk size), `peer_ip` (console peer column). Later phases add their
own (`cooldown_until`/`error_streak` in Phase 5, probe bookkeeping in Phase 6, `battery_start` and
energy fields in Phase 8).

**2026-12-20 — Phase 4 — What was pulled forward, and how little.** The PING keepalive lives in
`failure_detector.py` (Phase 5 adds the SUSPECT/DEAD checks and attempt timeouts to the same
class); pings go to all workers concurrently, each send bounded by one ping interval, so a peer
that stopped reading cannot delay the others. Workers go PROBING → ACTIVE right after WELCOME
(`reason=probe skipped`) until the Phase 6 probe. Predictions (`queue + transfer + compute`) use
no RTT and `netest.default_bw_bytes_per_s` until the Phase 6 estimator. The attempt timeout is
computed and recorded now but enforced from Phase 5 (Phase 5 changed the network part of the
prediction to a flat 0.5 s, as the spec asks, until the estimator exists).

**2026-12-20 — Phase 4 — Reports contain only what exists.** `report.json` and `snapshot.json`
leave out fields whose model arrives later (reputation and λ, energy, RTT/bandwidth estimates,
verification and replication counters) instead of filling them with placeholders, following
spec Section 10. Each phase adds its fields.

**2026-12-20 — Phase 4 — `coordinator-net.log` next to `coordinator.log`.** As on the worker
(Phase 3), NET lines go to their own rotating file in the output directory, so two handlers never
rotate one file.

**2026-12-20 — Phase 4 — Beacon `name` is the host name.** Reduced to the characters the beacon
label allows (`[A-Za-z0-9_.-]`, 64 at most), `coordinator` if nothing is left. Workers print it in
their `BEACON` line (`coord=lab-laptop`), which helps when two coordinators share a network.

**2026-12-20 — Phase 5 — One periodic check instead of a timer per attempt.** The failure
detector's loop runs every 0.25 s and does both the SUSPECT/DEAD checks and the attempt-timeout
sweep (the spec's preferred option). Timeouts therefore fire up to 0.25 s late, which is small next
to `task_timeout_min_s`, and there are never thousands of timer handles to cancel.

**2026-12-20 — Phase 5 — No new NET event for the error backoff.** The spec's event list (6.5) has
no cooldown line, so the backoff is the `worker_cooldown` event in `events.jsonl`; on the console
the `TASK_RESULT status=error` line just before it shows the cause. Adding an event name outside
the list would make `NetLog` refuse it by design.

**2026-12-20 — Phase 5 — "Without a local worker" means no trusted record exists.** The fallback
reserves exhausted tasks whenever the coordinator has a trusted local worker record, even while
that worker is restarting (the tasks wait for it); only when there is none at all
(`workers.local_worker: false`) do tasks stay with the policy, with one warning.

**2026-12-20 — Phase 5 — Local takeover ignores `allow_local`.** When no remote worker is ACTIVE
(all dead, left or quarantined), the local worker runs the ready tasks even with
`scheduler.allow_local: false`; workers that are only cooling down still count as present. A job
must never hang, and `allow_local` expresses a preference, not a ban.

**2026-12-20 — Phase 5 — Late results go through every normal check.** A late result that is
still wanted is decoded and validated exactly like a timely one (integrity, shape, staleness); if
any check fails it is logged as `LATE ignored` and the attempt keeps its `timeout`/`lost` status
and failure count, so a late result can never make the record worse or count twice.

**2026-12-20 — Phase 5 — Reputation counters now, scores in Phase 7.** `reputation.py` holds per
device the number of successes and failures by kind, and the dispatcher feeds it at every outcome
(`disconnect` on loss, `timeout`, `error` for error and rejected results). Phase 7 adds the Beta
score and λ on top of the same calls instead of adding new hooks.

**2026-12-20 — Phase 5 — The P5 gate check uses `chaos.py`, not `--crash-after-s`.** The crash
timer starts with the worker process, and the gate starts workers together with the coordinator,
so a fixed delay may fire before or after the job. `chaos.py --events` starts its clock at
`job_started`, so the SIGKILL always lands mid-job and the check can require both lost and
timed-out attempts. The pytest crash test keeps `--crash-after-s 2` with workers started after the
coordinator is ready.

**2026-12-20 — Phase 6 — Late results give no bandwidth sample.** A late-accepted result's
round trip includes the time it sat past its timeout, so it would drag the estimate down; only
timely accepted results feed the passive estimator.

**2026-12-20 — Phase 6 — The probe echo uses the PING tolerance.** The echoed `t_c` of a
PROBE_ACK must equal our send time within 1 µs (the same tolerance as PONGs: a JSON float round
trip), and `received_bytes` must equal the probe size; otherwise the ACK still ends PROBING
(the worker is not punished for a network oddity) but gives no bandwidth sample.

**2026-12-20 — Phase 6 — λ is the configured default until Phase 7.** Every `WorkerView`
carries `failure_rate_per_s = reputation.default_failure_rate_per_s` (0.001/s), so chunking's
loss term is active but equal for all workers; Phase 7 replaces it with each device's estimate
without changing the chunking code.

**2026-12-20 — Phase 6 — The `Estimators` bundle holds network and reputation now.** The
reputation counters from Phase 5 moved into the bundle so dispatcher, scheduler and report all
see one instance; Phase 8 adds the energy model to the same bundle.

**2026-12-20 — Phase 6 — HEARTBEAT keeps the per-window RTT and adds the estimates.** The line
shows the window's measured min/avg/max (`rtt=`), then the estimator's smoothed RTT (`est=`)
and bandwidth (`bw=`), so a reader sees both the raw samples and what the scheduler uses.

**2026-12-20 — Phase 6 — The P6 gate check reports chunk sizes, it does not assert them.**
On the gate's small job every tile is cheap, so every worker may earn the maximum chunk; the
per-worker difference is asserted by `test_e2e_chunking.py`, whose workload is calibrated from
the machine's benchmark (spec Phase 6 rules).

**2026-12-20 — Phase 6 — Two earlier tests updated in place.**
`test_policies_not_built_yet_are_refused[fastest]` now asserts that `fastest` is built (it
exists since this phase); the `tesar` and `most_reliable` cases still assert refusal.
`test_prediction_is_compute_plus_half_a_second` (Phase 5) now checks the Phase 6 prediction
(`queue + rtt + wire_bytes / bw + compute`) and the estimates recorded in `attempt_sent`, which
replace the flat 0.5 s allowance. Names kept as the skip guard requires; neither assertion is
weaker than before.

**2026-12-20 — Phase 7 — λ is the Poisson inversion −ln(1 − p)/T.** Per finished attempt two
EWMAs (`failure_rate_ewma_alpha`) track `p` (did it fail) and `T` (its predicted duration);
`λ = −ln(1 − p)/T` with `p ≤ 0.999`, `T ≥ 50 ms`, `λ ≥ 1e-6`, and the configured default until
3 attempts. This is the rate that makes `R = rep·e^(−λT)` reproduce the observed failure
fraction. A naive `failures / busy_time` would make λ "failures per attempt" for sub-second
tasks, so `e^(−λT)` would barely depend on `T`. Also recorded in `docs/TESAR_ALIGNMENT.md`.

**2026-12-20 — Phase 7 — The predicted duration, not the measured one, is T.** A timed-out or
lost attempt has no meaningful measured duration, and R is evaluated on predicted times, so
using predictions keeps λ consistent with how it is applied.

**2026-12-20 — Phase 7 — The battery floor is applied in the scheduler.** `battery_eligible`
(unknown level eligible, charging bypasses `workers.min_battery_pct`) removes a worker from the
eligible list, which is what "R = 0 (ineligible)" means for a greedy policy; `predicted_R` is
also 0 there. The trusted local worker is exempt. Phase 8 adds the energy budget on top.

**2026-12-20 — Phase 7 — The REPUTATION warning re-arms after recovery.** The spec asks for one
warning per worker when rep crosses 0.3 downward; a worker that recovers above 0.3 and drops
again gets a second warning, because that is a new crossing. A `reputation_low` event
(`worker_id`, `rep`, `lambda`) goes with the line, so the crossing is in `events.jsonl` too
(Section 11.1 lists the minimum set of event types).

**2026-12-20 — Phase 7 — The REPUTATION values are line text.** NetLog field names are ASCII
(`[a-z][a-z0-9_]*`), so `rep=0.28 λ=0.04/s` is the line's text exactly as the spec writes it.
On a console that cannot encode `λ`, NetLog prints `lambda` (like `×` → `x`).

**2026-12-20 — Phase 7 — `build_report` takes the `Estimators` bundle.** Instead of one
parameter per model (network, reputation, then energy), the report builder receives the bundle;
Phase 8 adds energy fields without changing its signature. `snapshot.json` records each worker's
`rep` and `lambda`, which the offline MILP (Phase 9) needs.

**2026-12-20 — Phase 7 — `WorkerView` gains `rep`.** Policies see each worker's measured
reputation next to λ (already there since Phase 6), so the Phase 9 policies need no new
plumbing.

**2026-12-20 — Phase 7 — Two earlier tests updated in place.** `test_reputation_stub` (Phase 5)
compared the whole snapshot dict; it now checks the same counters plus `rep == 0.5` for a new
worker, since the snapshot gained rep, λ, s, f and attempts. `test_refusing_worker_backs_off`
(Phase 5, e2e) sets `workers.min_battery_pct=0` on the coordinator: with the new floor the
scheduler never sends to its 5 % worker, so the worker's own floor would never be exercised.
Names kept as the skip guard requires; no assertion was weakened.

**2026-12-20 — Phase 8 — Measured charge: transfer excludes queueing.** A successful attempt is
charged `p_compute · compute + p_tx · transfer` with compute = the worker's `compute_ms` (clamped
to our measured round trip) and transfer = round trip − compute − `queue_ms`. The spec says "the
rest of the round trip as transfer"; with `prefetch: 1` a chunk often waits behind the previous
one, and a device waiting for its turn is neither computing nor transmitting for this chunk.
This is the same split as `metrics.busy_seconds` (`compute_s`/`transfer_s` in the report).
Alternative: charging the queue time as radio time — rejected, it would overcharge every
prefetched chunk by a whole task duration.

**2026-12-20 — Phase 8 — When the budget is fixed.** The budget is fixed the first time the
worker is seen during the job *discharging with a known level* (job start for connected
workers, the first scheduling round for late joiners) and never moves afterwards. While a worker
is charging, or reports no level, it has no limit; a worker that was charging at job start and
unplugs mid-job therefore gets a budget from its level at that moment instead of staying
unlimited for the rest of the job. `battery_start` is the level at first sight either way.

**2026-12-20 — Phase 8 — "Can afford the next ready task" = one tile.** The scheduler drops a
remote worker that cannot afford the first ready task as a single tile (the smallest unit of
work); policies size the real chunk, and the per-assignment re-check uses the real chunk against
the live ledger, so a worker that can afford one tile but not a full chunk still gets a smaller
one from `fastest` or a single tile from `round_robin`.

**2026-12-20 — Phase 8 — Local takeover also when no remote worker may take work.** If every
ACTIVE remote worker is below the battery floor or out of budget, ready tasks go to the trusted
local worker (`task_fallback_local`, reason `no_affordable_workers`), even with
`scheduler.allow_local: false`, exactly like the Phase 5 takeover when no remote worker is
ACTIVE. A job must never hang, and the energy rules must never be bypassed to finish it.

**2026-12-20 — Phase 8 — `energy.enabled: false` turns off budgets only.** Energy is still
predicted (`predicted_energy_j`), committed, settled, measured and reported; budgets are not
enforced. The battery floor is a separate rule (`workers.min_battery_pct`, Phase 7) and still
applies.

**2026-12-20 — Phase 8 — `idle_baseline_w` per worker and in total.** Spec 11.3 lists one
top-level `idle_baseline_w`, but the baseline is measured per device. `per_worker` has each
device's value (mean power of the valid PONG intervals before the job, `null` without samples);
the top-level field is the sum over remote workers with a baseline (`null` if none). Nothing is
subtracted in code.

**2026-12-20 — Phase 8 — Measured energy uses the trapezoid of consecutive PONG samples.**
`(P_prev + P_now) / 2 · dt`, `dt` on the coordinator's clock capped at 3 × `sample_interval_s`
(so a silence or reconnect adds at most three intervals at the observed power); an interval is
skipped if either sample is charging or lacks a usable current. `energy_meas_j` is `null` when no
interval of the job could be used (e.g. no current reported).

**2026-12-20 — Phase 8 — Worker flag `--mock-charging`.** The mock battery already supported a
charging state but the worker CLI could not set it; the acceptance test ("unless charging") and
the P8 gate check need it. It only affects `--battery mock` (and `auto` falling back to the
mock); no lab mode needed, since it changes nothing on a real device.

**2026-12-20 — Phase 8 — Unknown device classes use the phone constants.** `device_class` is
validated to `phone`/`laptop` at the handshake; the fallback is defensive. Phones have the
smaller battery, so it is the cautious choice. The class is self-reported: a worker that claims
`laptop` gets a larger budget, but only on its own battery (SECURITY_DESIGN.md, Phase 8).

**2026-12-20 — Phase 8 — `WorkerRecord` energy fields and the snapshot.** Added the spec 7.1
fields `energy_committed_j`, `budget_j`, `battery_start` plus two announcement flags
(`battery_low_announced`, `budget_announced`). `energy_spent_j`/`energy_measured_j` existed since
Phase 4 (spec 7.1 names them) and stayed 0 until now; from this phase they hold real values and
are reset at each job start. `snapshot.json` adds per worker `budget_j`, `battery_start`,
`energy_committed_j` and top-level `energy` settings and `min_battery_pct`, so the Phase 9 MILP
sees what the live check used.

**2026-12-20 — Phase 8 — The battery floor stays in `Scheduler.eligible()`.** Phase 7 already
applied `battery_eligible` there; Phase 8 adds the once-per-job announcement in the scheduling
round instead of a second floor check, so there is one rule in one place.

**2026-12-20 — Phase 9 — `cost` is `null` for policies without a cost model.** Only `tesar`
computes a cost, so `attempt_sent.cost` is a number for its attempts and `null` for `local`,
`round_robin`, `fastest`, `most_reliable` and the local fallback. A made-up number (predicted
time, say) would look like a TESAR cost in the analysis and is never written.

**2026-12-20 — Phase 9 — `most_reliable` compares `R(chunk, d)`, `tesar` compares per tile.**
The spec says "choose max `R(task, d)`". With adaptive chunks a task travels in the chunk the
device would get, so `most_reliable` compares `R` of that chunk (its predicted time covers the
whole chunk). With λ > 0 a device offered a smaller chunk can then look more reliable; this is
noted in the module docstring. `tesar` divides both terms by `n` (`(Ts/n)/T_loc` and `−ln R/n`),
so its comparison is per tile, like `fastest`'s.

**2026-12-20 — Phase 9 — `T_loc` when the local worker is busy or absent.** `T_loc` is the
compute time (no transfer) on the trusted local worker, taken from its record even when it is
busy, restarting or not allowed to compute (`SchedulingContext.local_view`). Without a local
worker the mean benchmark of the eligible workers stands in; only ratios of times matter in the
cost. `T_loc ≥ 1e-9` guards the division. The MILP uses the same rule (and the coordinator's own
`local_bench_ms_per_unit` from the snapshot when no local record exists).

**2026-12-20 — Phase 9 — Replicas run the primary's chunk.** A replica is offered exactly the
primary's task ids (not its own adaptive chunk), so the copies can race for the same result and
the first accepted one cancels the others. Candidates are every other allowed worker with a free
slot that can afford that same chunk on top of the energy already given out this round; the
battery floor and SUSPECT/QUARANTINED have already removed workers from the context. Copies are
added in cost order until `1 − Π(1 − R_i) ≥ reliability_target` or `max_replicas` extra copies.
No replica for a trusted primary (R = 0.9999) or when `replication` is false.

**2026-12-20 — Phase 9 — An orphan replica is dropped.** The scheduler sends a replica only if its
tasks already have an in-flight attempt, so if a re-check drops the primary (capacity, live energy
ledger), its replicas are dropped too. The other re-checks (another device than every in-flight
copy, live ledger) apply to replicas unchanged.

**2026-12-20 — Phase 9 — Initial replication burst.** With priors 1/1 every new worker starts with
rep 0.5, so R < 0.9 and early chunks get up to `max_replicas` extra copies until reputations
grow (bounded by free slots and budgets). This is the spec's rule working as written. It is
visible in the gate (`check_p9`: 19 replicas for 16 primaries on hetero5) and in the manual check.

**2026-12-20 — Phase 9 — MILP instance.** The offline MILP and its greedy comparison use stage-1
tiles only, chunk size 1, raw (uncompressed) bytes, no queue term inside `c[t,d]` (the makespan
constraint adds the load), and only workers that were ACTIVE and above the battery floor in the
snapshot (the local one only with `allow_local`). The greedy side is TESAR's rule simulated
statically on the same predictions (queue wait = load so far / slots), so both are scored with
the same objective. A budget missing from the snapshot is recomputed from the energy model; the
trusted local worker never has one. The CLI exits 3 with a message when `pulp` is missing, and 2
on an unreadable or unusable snapshot.

**2026-12-20 — Phase 9 — pulp 3 and 4.** The lock installs pulp 3.3.2 on Python 3.11 and 4.3.1 on
3.12+. pulp 4 removed `LpVariable(..., cat=)` in favour of `problem.add_variable(...)` and returns
a stats object from `solve()`. `milp_offline` uses pulp as `Any` through `_new_var` and
`_status_code` (`int(getattr(result, "status", result))`), so both CI jobs run the same MILP
tests and neither skips them.

**2026-12-20 — Phase 9 — Perf calibration.** `test_perf_smoke.py` times a fixed pure-Python
reference loop first (the scheduler is pure Python; `run_benchmark` measures numpy) and multiplies
the spec's limits by `max(1, measured / 0.020 s)`. A slower machine gets more time, a faster one
never gets less strict limits. Each measurement is the median of 5 runs. Measured on the
development machine: tesar round ≈ 5.5 ms (limit 20 ms), 10 MB round trip ≈ 67 ms (limit 200 ms).

**2026-12-20 — Phase 9 — One shared energy prediction.** `Dispatcher.predict_energy_j` and
`Scheduler.task_energy_j` both predicted a chunk's energy (review note on PR #9). They now call
`Estimators.chunk_energy_j(job, task_ids, record)`, so the commitment and the re-check can never
disagree.

**2026-12-20 — Phase 9 — Chunking survives non-finite estimates.** `choose_chunk_tiles` (Phase 6)
crashed with `ValueError`/`OverflowError` on a NaN speed or an infinite RTT (found by the new
hostile-value tests). It now returns `min_chunk_tiles` for a non-finite per-tile time or RTT and
clamps both floors to `[0, 10^9]`; finite inputs give the same result as before.

**2026-12-20 — Phase 9 — Three earlier tests updated in place.**
`test_coordinator_units.py::test_policies_not_built_yet_are_refused[tesar|most_reliable]` now
asserts that each policy is built under its own name (like `[fastest]` since Phase 6), and still
asserts that an unknown name is refused. `test_e2e_basic.py::test_coordinator_cli_refuses_the_default_policy_until_it_exists`
now runs the default config (`tesar`) with the local worker only and asserts exit 0,
`Policy: tesar` and `output_correct`. `test_coordinator_netlog.py` asserted that `TASK_ASSIGN`
has no `purpose` field for a primary; spec Phase 9 makes it always show `purpose=primary|replica`,
so it asserts `purpose == "primary"`. Names kept as the skip guard requires; no assertion
weakened.

**2026-12-20 — Phase 9 — `check_p8` not extended.** The PR #9 review suggested asserting that the
charging worker got work. With `fastest` that depends on timing (a fast neighbour can take every
tile), so it is not added to the gate; the deterministic `round_robin` e2e test
`test_energy.py::test_e2e_low_battery_worker_gets_no_tasks` already asserts it.

**2026-12-20 — Phase 9 — The online cost and the MILP objective weight speed differently.** Both
are implemented exactly as the spec writes them, but they do not scale the same way. Summed over
tasks, the online cost weighs speed by each task's queue-inclusive time over one tile's `T_loc`.
The MILP weighs the makespan over the total local time `M_ref`, so it gives speed roughly `N/2`
times less weight. At α = 0 and α = 1 the two agree (0 % gap on the `hetero_faulty6` snapshot).
At α = 0.5 the greedy rule spreads work to fast but less reliable devices, which the MILP
objective scores as worse (347 % gap on the same snapshot). The printed gap therefore measures
objective mismatch as well as greedy sub-optimality. No formula was changed. Reconciling the two
(for example dividing the MILP makespan term by `T_loc` per task, or calibrating κ per objective)
is a design choice for the team once the paper's own objective is known (TESAR_ALIGNMENT.md,
open questions).

**2026-12-20 — Phase 9 — Replica hash comparison is left to Phase 10.** The spec says that if
both copies finish, their hashes are compared "for free (counts as a verification — feed into
Phase 10)". Phase 9 keeps the existing rules: the first accepted result wins and cancels the
other copies, and a copy that still arrives is handled by the late rules. Comparing it with the
accepted result belongs to the verifier in Phase 10.

**2026-12-20 — Phase 10 — Probation counts accepted attempts over the coordinator's lifetime.**
"The worker's first `probation_tasks` accepted results" is counted per enrolled worker id across
jobs (a worker is new once), and per accepted *attempt* (a chunk of 8 tiles is one result, and
one check re-executes it). Alternative per job: rejected, a known liar would get three free
checks every job.

**2026-12-20 — Phase 10 — A check re-executes the chunk, judges the claims, strikes once.** As the
spec says: the verifier recomputes the producing attempt's whole chunk, compares only the tiles
that attempt stored, replaces only the wrong ones, and gives one strike per check. The tiles stay
VERIFYING while the check is pending; VERIFYING already satisfies dependents (optimistic
execution).

**2026-12-20 — Phase 10 — Tiebreaks are reported as `verify_started reason=tiebreak`.** The event
catalogue lists the reasons probation/random/replica; a trusted tiebreak after an untrusted
disagreement (or a disagreeing free comparison) uses its own reason `tiebreak` and an attempt with
`purpose: tiebreak`, so experiments can count them (`tiebreaks` in the report).

**2026-12-20 — Phase 10 — An untrusted verifier's agreement also needs the collusion rule.** S.8
item 5 talks about replicas; an untrusted verifier that agrees with the producer is the same
situation (two untrusted workers agreeing), so it counts only if one of the two vouches (trusted,
or rep ≥ 0.9 with ≥ 10 trusted-verified results); otherwise the check goes to the trusted worker.

**2026-12-20 — Phase 10 — `verification_mismatches` counts decided checks in which someone was
wrong.** A check decided by the trusted worker counts once if any returned hash differed (the
producer, a replica or an untrusted verifier), also when the producer was right and only a copy
was wrong. An untrusted disagreement alone is not counted until the tiebreak decides it.

**2026-12-20 — Phase 10 — When a check is skipped.** `verification_skipped` (reason `no_verifier`)
when there is no local worker and no connected, non-quarantined worker other than those that
already returned a result for the tiles; reason `no_trusted_tiebreak` when a trusted decision is
needed and there is no local worker. While another worker may still come back (CONNECTING,
PROBING, ACTIVE or SUSPECT) the check waits. A skipped check leaves the tiles unverified.

**2026-12-20 — Phase 10 — One strike rule for every cause.** The unsolicited-result strike (S.8
item 3, Phase 4) now goes through `Verifier.strike`, so it counts towards quarantine like a wrong
result. The `STRIKE` line for it is a warning (was red); the event and the disconnect are
unchanged. Strikes and quarantine work even with `verification.enabled=false`.

**2026-12-20 — Phase 10 — Checks never block a requeue or get cancelled by a result.**
`Job.work_inflight` counts only primary/replica attempts: `Job.requeue`, the orphan-replica check
and the replica `copies` count use it, so an in-flight check cannot keep a task RUNNING, and the
dispatcher's "task already done" cancellation leaves checks running. A failed, lost, timed-out,
stale or cancelled check goes back to the verifier's queue (an untrusted verifier that failed is
not asked again).

**2026-12-20 — Phase 10 — Free comparisons.** A work copy that is no longer needed (cancelled,
late after its task was done, or the part of a chunk another worker had delivered) is decoded
without touching its status or energy settlement and compared with the stored result. A copy
differing from an already-verified result is struck directly.

**2026-12-20 — Phase 10 — `trusted_verified` on `WorkerRecord`.** Spec 7.1 names it as a Phase 10
addition: results of the worker confirmed by the trusted worker, over the coordinator's lifetime
(snapshot and report per worker), feeding the collusion rule. The report also gains per worker
`verified_ok` (existing field) and top-level `verifications_skipped`.

**2026-12-20 — Phase 10 — P10 check job size.** `hetero_malicious6` has a 30 % and a 5 % liar.
With the 512×512 default and adaptive 8-tile chunks the 30 % liar returns only a handful of
results, and two caught ones are not certain. The check uses a 1024×1024 image in 1-tile chunks
(about 270 attempts) with `base_prob=1.0`, so a quarantine is near certain (first run: both
liars quarantined, 264 checks).

**2026-12-20 — Phase 10 — e2e negative control and collusion use `round_robin` without
replication.** With replicas, an honest copy can win the race and hide the liar's tiles (case 3
would then pass by luck), or the colluders' copies can be cancelled before they compute (case 4
would not strike them). Case 3 also sets `allow_local=false` so the liar surely gets tiles. Case 1
and 2 use `tesar` as the spec says.

**2026-12-20 — Phase 10 — No earlier test needed `verification.enabled=false`.** The spec allows
switching earlier tests to `verification.enabled=false` where their assumptions change. The full
suite, the e2e suite and the P4–P9 phase checks all passed unchanged with verification on (the
Phase 5 harness builds its dispatcher without a verifier, and verification attempts are excluded
from `attempts_*`), so no earlier test was changed.

**2026-12-21 — Phase 11 — The dashboard is started by the coordinator CLI, not by
`Coordinator.start()`.** `python -m mdc.coordinator` starts it unless `--headless` or
`dashboard.enabled: false`. In-process coordinators in tests stay headless without new flags, and
the dashboard is still "just another socket server" on the same event loop (spec 4.9). Tests and
the gate start it explicitly with `Dashboard(cfg, backend)`.

**2026-12-21 — Phase 11 — `Backend` has `subscribe`/`unsubscribe` besides the eight spec
methods.** The push loop needs the event stream, and `web.py` may only see the coordinator through
`Backend`. Both forward to `EventLogger.subscribe/unsubscribe`. The PNG, image-list, job and
control methods are `async` because they read files or send frames; `state()` and
`state_update()` stay synchronous (pure reads of coordinator state).

**2026-12-21 — Phase 11 — Dashboard jobs change six settings in the live config.**
`POST /api/job/start` maps its body onto `scheduler.policy`, `scheduler.alpha`, `job.image_path`,
`job.blur_iterations`, `verification.enabled` and `chunking.adaptive`. The new values are first
validated by building a complete new `Config` (same rules as `--set`), then copied into the
running config in place, because every component holds a reference to its config section; the
policy object is rebuilt because it copies its parameters. Other settings (blur radius, tile
size, ...) stay as the coordinator was started.

**2026-12-21 — Phase 11 — A dashboard job reuses `output_dir`.** Each job overwrites `output.png`,
`report.json` and `snapshot.json` of the previous one; `events.jsonl` keeps appending (every event
carries its `job_id` where relevant). Downloads always give the latest run. Experiments use the
CLI with one output directory per run, so nothing they need is overwritten.

**2026-12-21 — Phase 11 — `job_status` and `display_job` on the coordinator.** The dashboard shows
`idle | running | finished | failed` and the last job's tiles after it ended, also after a failed
job. `run_job()` claims `running` before its first `await`, so a CLI job and a dashboard job can
never start together (the second gets 409 / `JobFailed`).

**2026-12-21 — Phase 11 — Tiles carry a fourth element: the attempt count.** The spec's tile is
`[code, colour, verified]` and its tooltip shows "number of attempts". The state sends
`[code, colour, verified, attempts]`, and `tiles_changed` entries
`[index, code, colour, verified, attempts]`. The first three elements keep the spec meaning.

**2026-12-21 — Phase 11 — Colour indices and the trusted worker.** The backend gives every worker
a colour index in order of first connection (registry insertion order), including the trusted
local worker. The UI paints the worker whose `trusted` is true in slate `#64748B` with a shield,
whatever its index, so tiles of the local worker are slate. Colour −1 means "no worker" (pending
tiles), as the spec says.

**2026-12-21 — Phase 11 — The `w` (wrong, caught) tile code.** It is sent for one second after a
`task_invalidated` event with cause `repaired` for that tile (the verifier caught a wrong result
and replaced it). After that the tile shows its real state (normally verified).

**2026-12-21 — Phase 11 — Demo controls are refused for the trusted local worker on the
coordinator side too.** The local worker never has `--allow-demo-control`, so it would ignore the
CONTROL anyway; the dashboard answers 403 `not_controllable` and sends nothing (defence in
depth). "Back to normal" sends three controls: `set_malicious 0`, `set_slowdown 1`, `set_drop 0`.

**2026-12-21 — Phase 11 — Two reviewed `forbidden-ok` exemptions for the SVG namespace.** The
forbidden-pattern scan flags every `http://` in static files. The SVG namespace identifier
`http://www.w3.org/2000/svg` is needed in `favicon.svg` (a standalone SVG file) and once in
`app.js` (`createElementNS` for icons). It is an identifier, never fetched. Both lines carry a
`forbidden-ok` comment and are listed by the gate.

**2026-12-21 — Phase 11 — `login.js`.** The login page's show/hide toggle needs a script, and the
CSP forbids inline scripts. `static/login.js` (not in the spec's file list) un-hides the toggle and
wires it. Without JavaScript the button stays hidden and the field is a plain password field, so
signing in never needs JS.

**2026-12-21 — Phase 11 — Small HTTP choices.** POST without `Content-Length` is 411 (S.9 item 12
allows bodies only with a valid length). A whole request that does not arrive within
`request_timeout_s` gets a best-effort `408` before the socket is closed. Versions other than
HTTP/1.0 and 1.1 get 505; an HTTP/2 preface is dropped without a response. A server-initiated
close after the 40 s pong timeout uses code 1001 (going away); a peer that drops TCP without a
close frame is logged in `WS_CLOSE` as 1006 (RFC 6455 7.1.5: reported, never sent). The router sends `Allow` with 405.
State-changing routes need `Content-Type: application/json` (415 otherwise), except the
`POST /login` form.

**2026-12-21 — Phase 11 — Field order of the `HTTP` NET line.** `method status bytes ms path`:
the path comes last because control paths carry a worker id and a long line is cut at 160
characters; cutting the path keeps the status and timing readable (found in the manual run).

**2026-12-21 — Phase 11 — A browser that stops reading is dropped, and state messages share the
queue bound.** Found while writing the security design: state messages were queued without a
bound, and a blocked send held the write lock that pings and the close frame need, so a client
that stopped reading kept its socket and a growing queue forever. Now events and state messages
share the 1000-message bound (a client that missed a state message gets the whole grid in its
next one, because state messages carry only changed tiles), a send that cannot finish within the
pong timeout (40 s) aborts the socket, and the pinger aborts after the pong timeout without
waiting for the lock. `test_slow_client_queue_is_bounded_and_counts_drops` (written in this phase)
was tightened in place to assert the bound for state messages.

**2026-12-21 — Phase 11 follow-up — Connections close gracefully.** `drain()` returns once the
send buffer is below its low-water mark, not empty, so aborting the transport right after it cut
the end off large responses (seen as `ERR_CONTENT_LENGTH_MISMATCH` on the 2.7 MB `input.png` under
a busy event loop). Every connection now ends with `close()` + `wait_closed()` (which flushes),
bounded by `request_timeout_s`; only a peer that stops reading is aborted. Two new tests drive
`_handle` with a fake writer.

**2026-12-21 — Phase 11 follow-up — UI fixes from the real-browser pass.** The document click
handler treated a click whose target its own handler had already removed (Crash → confirm step)
as an outside click and closed the menu; such targets now count as inside. The workers panel
gives focus back to the same control after its rebuild. `.event-list` is `position: relative` so
the rows' absolute visually-hidden labels stay inside its scroll box. Esc closes the drawer from
anywhere while it is open.


**2026-12-21 — Phase 12 — Worker zip contents.** The spec's list plus `mdc/cli.py`, because the
real-device checklist runs `python -m mdc.cli reference --check-hash` (and `bench`) on the phone.
`mdc/cli.py` imports coordinator modules only inside the commands that need them, and a test runs
`reference --check-hash` from the unzipped tree. Only `.py` files of `mdc/common`, `mdc/tasks` and
`mdc/worker` are packed (no `__pycache__`), `mdc/common/config.py` is left out (the coordinator's
YAML loader, the one documented isolation exception), and `WORKER_README.txt` is generated by
`package_worker.py` instead of being a second file to keep in sync. The `.sha256` file next to the
zip lets the phone run `sha256sum -c`.

**2026-12-21 — Phase 12 — The secret scan matches values, not words.** The worker code itself
contains the join-code prefix (`credentials.py`) and the PEM header in a regular expression
(`redact.py`), so scanning for the bare strings `MDC1.` and `PRIVATE KEY` (G.6 P12) would refuse
every build. The build and the P12 check refuse a join-code value (`MDC1.` followed by at least 32
base64url characters; a real code has about 200), a PEM private-key block (header followed by
base64), and files named `*.join`, `devices.json`, `admin_token`, `*.pem` or `*.key`. Test fixtures
build such values at run time so the repository-wide forbidden-pattern scan stays clean.

**2026-12-21 — Phase 12 — `compute_s` and `transfer_s` were already in the report.** Phase 8 added
them per worker (`metrics.busy_seconds`): compute is the worker's own `compute_ms` (clamped to the
coordinator-measured round trip), transfer the rest of the round trip minus queueing. They are the
measured values Phase 12 asks for, so no field was added. They cover answered attempts only; the
energy a device spent on attempts that failed is in its measured energy but not in these times,
which biases the fitted constants slightly upward for unreliable devices.

**2026-12-21 — Phase 12 — Calibration sample selection.** `calibrate-energy` skips the trusted
local worker (the laptop's battery also powers the coordinator), workers that were charging at the
end of the run, and workers without measured energy, and counts every skip in its output. A worker
without an idle baseline is used with 0 W idle and counted. The two-unknown NNLS is solved exactly
in pure Python (enumerating the active sets), so the calibration needs no numpy or scipy.

**2026-12-21 — Phase 12 — `coordinator --diag` runs instead of the coordinator.** It is handled
right after the configuration is loaded, before the output directory, logging or any socket is
created, so the port checks see the machine as the coordinator would. It touches only the
certificate (created if missing, as the spec asks) and sends one beacon round with the coordinator
id `coord_diag`; it never opens the device registry or the dashboard token file.

**2026-12-21 — Phase 12 — Worker `--diag` without a join file.** It now listens for beacons
anyway (any coordinator's beacon is reported with its fingerprint, marked "not checked") and, with
`--coordinator`, tests a plain TCP connection. With a join file the behaviour is unchanged
(pinned beacon, TLS connect with pin check). `Beacon` gained an `fp` field that is excluded from
equality.

**2026-12-21 — Phase 12 — Rotation race fixed.** A worker whose secret was rotated on disk
(`local_cluster.py` re-runs, `rotate-secret`) failed authentication until the coordinator's 2 s
registry poll had re-read `devices.json`, and repeated failures could ban 127.0.0.1. Now a failed
MAC of a known, non-local worker re-reads the registry if its file changed and checks once more.
The second check happens only after a real file change, so it gives a guesser nothing; an old code
and a forged MAC still fail (`test_rotated_secret_works_before_the_registry_poll`).

**2026-12-21 — Phase 12 — Result banner text.** The banner icon already shows ✓ or ✗, so the
text no longer repeats it ("Output correct", "Output incorrect — N pixels differ"). Text-only
change; it still needs a look in a real browser.

**2026-12-21 — Phase 12 — Seven test ids renamed in `tests/gate_baseline.json`.** The default ids
of `test_scan_refuses_secrets` contained its key-shaped fixture bytes, which reached the committed
baseline and failed the forbidden-pattern scan in CI. The cases now have explicit ids; because the
baseline only ever grows and a vanished id fails the gate, the seven old ids (written by this
phase's own first gate run, never merged) were replaced by the new ones in the baseline file
before the gate was run again.

**2026-12-21 — Phase 13 — Greedy against MILP: a per-task unit for the speed term.** Resolves the
Phase 9 entry "The online cost and the MILP objective weight speed differently". `milp_offline`
gained `--speed-ref total|per_task`. `total` (default) is the spec's `M / M_ref`, unchanged.
`per_task` divides the makespan by the mean local time of one task, `M_ref / N`, the unit the online
cost uses. On four snapshots of earlier runs the gap at α = 0.5 fell from 108–277 % to 16–29 % with
start reputations, and from 2–55 % to 0–13 % with learned ones. E7 reports `per_task` as its main result
and `total` beside it. A difference remains by construction: greedy adds queue-inclusive times, the
MILP takes the largest load. This is our choice, not the paper's; revisit it when the paper's
objective is known.

**2026-12-21 — Phase 13 — `unused_attempt_s` beside `wasted_work_s`.** `wasted_work_s` (11.3) sums
compute time that workers reported for unused results. Dropped, crashed and cancelled attempts
report none, so it was 0 in every pilot run, even with 15 timeouts, and the spec's "wasted work"
figures would be empty. The runner adds `unused_attempt_s` from `events.jsonl` (time from sending
to timeout, loss or cancellation) and the figures use it. The 11.3 metric is kept unchanged.

**2026-12-21 — Phase 13 — The runner uses `local_cluster.py` as a module.** Same functions as its
CLI (`prepare`, `launch` with extra worker options, `stop_all`), but the workers are enrolled before
the coordinator starts, which avoids two processes creating the certificate and the wait for the
registry reload. The state directory with every secret is a temporary directory outside `runs/`.

**2026-12-21 — Phase 13 — `--only N` is a matrix point**, numbered as in `--dry-run`, for all its
repetitions. The spec does not say whether N is a point or a run.

**2026-12-21 — Phase 13 — Extra runner options** `--repetitions`, `--set`, `--runs-dir`: needed by
the gate's tiny run and useful for trials. Resuming with a changed experiment definition is refused
(`experiment.json` in the results directory), so two versions never mix in one `results.csv`.

**2026-12-21 — Phase 13 — Wilson interval for the correct-output rate.** The spec's t interval has
zero width when all runs agree and would claim certainty after ten runs. All other intervals are
the t interval.

**2026-12-21 — Phase 13 — Design of the experiments.** E2 sets `allow_local=false`: the trusted
local worker has R = 0.9999, so α = 0 would mean "run everything locally". E2 sweeps α with and
without replication, because new devices start at reputation 0.5 and nearly every chunk is copied.
E4 uses `fastest` and `allow_local=false`: the local worker has no added delay and took half the
tiles in a pilot. E5 turns replication off (free replica comparisons are a second kind of check).
Image sizes and iterations were set from one-run pilots by run time and by faults occurring, not by
which policy won, and the files were committed before the full runs.

**2026-12-21 — Phase 14 — The soak test checks every result (`verification.base_prob=1.0`).** The spec wants every
one of 40 jobs correct with a dishonest worker present. With the default of 0.05 that is not
guaranteed (E5: 1 of 10 correct with two cheaters). The default itself is unchanged.

**2026-12-21 — Phase 14 — The soak test alternates `tesar` and `round_robin`.** With `tesar` alone, bad devices
soon get no work and the later rounds would contain no faults. The policy is swapped between jobs in
the same way as by a dashboard job.

**2026-12-21 — Phase 14 — Code excerpts must equal the lines they cite.** The spec asks only that line ranges exist.
After an edit further up in a file, a range still exists but shows other code. The check lives in
`scripts/check_docs.py` (not in the spec's file list) so it can be run by hand and tested.

**2026-12-21 — Phase 14 — The quick start waits up to 120 s for the workers.** With the default of 30 s a person who
needs time to open a second terminal would get a job without them. The gate runs the README's
commands with `--headless --exit-after-job`, a free port and `--coordinator`; the installation lines
are not run there because CI installs the locked packages itself.

**2026-12-21 — Phase 14 — README shortened; command details moved to `docs/USAGE.md`.** The README had grown by
one paragraph per phase. Nothing was dropped.

**2026-12-21 — Phase 14 — The demo uses a new dishonest worker.** The spec says "make a worker malicious". In six
rehearsals of that on a device that had already earned trust, it was not caught once and the output
was wrong. A new device is always checked first; that worked in all three rehearsals. The demo also starts
with a warm-up job, because `tesar` replicates heavily while devices are unknown.

**2026-12-21 — Phase 14 — A dashboard job is cancelled by `Coordinator.stop()`.** Found while going through the
spec's section 12 checklist: the task was stored but never cancelled, so after the server had closed it
waited for results that could not arrive. The command-line program was not affected in practice
(`asyncio.run` cancels what is left), but anything that embeds `Coordinator` was.

**2026-12-21 — Phase 14 — Unused code removed:** `worker.with_options`, `protocol.SHA256_HEX_LEN` and
`httpserver.HTTP_SERVER_ERROR` had no reference in code or tests. `auth.LABEL_BEACON` stays: the spec
reserves that label. Helpers used only by tests stay too.

**2026-12-21 — Phase 14 — Status "awaiting manual test session".** `.phase` is 14 so that CI runs the final checks, but
Phase 14 is complete only when the team has carried out `docs/MANUAL_TEST_PLAN.md`.

**2026-12-21 — After Phase 14 — `test_e2e_chunking` uses a 0.3 s chunk target instead of 0.1 s.** A CI run failed
because the fast worker got single tiles: its tiles took 38 to 41 ms instead of the calibrated 10 ms,
so with transfer time no second tile fitted into 0.1 s. The chunking rule was right; the test's
margin was too thin. The slow worker still gets one tile per chunk at 0.3 s. Assertions unchanged.

**2026-12-21 — After Phase 14 — The P7 gate check seeds its workers.** It used the profile's flags without `--seed`, so
the dropper's 20 % drops were random; in one CI run it dropped little and ended at reputation 0.91,
"not clearly below" the stable 0.99. It now seeds like `local_cluster.py` (1 + index): the dropper ends
at 0.42 in every run.

**2026-12-21 — After Phase 14 — `test_dashboard_runs_a_job_on_a_real_coordinator` reads until both "finished" and
`job_finished` arrived.** A CI run failed because the state tick pushed "finished" one message before the
`job_finished` event: the event's fan-out is queued with `call_soon` and runs one loop iteration
later. Both messages reach the browser; only the test stopped reading too early. Assertions unchanged.

**2026-12-23 — Manual test M3 — The coordinator logs every frame at `--net-log verbose`.** Spec 6.5 asks for a `SEND` or
`RECV` line per frame on both sides. The coordinator had no `SEND` lines at all, so `CHALLENGE`, the
first message of every connection, was missing from its console; it printed `RECV` only for `HELLO`
and rare message types. Sending and reading now go through `Connection.send` and `Connection.read`,
which log each frame like the worker does. The field is `type=` on both sides (the coordinator used
`msg=`). The `normal` and `quiet` levels are unchanged.

**2026-12-23 — Dependency audit — One exception: CVE-2026-137940 in Pillow.** The advisory
(GHSA-rr9w-vmjp-9cg9, published 2026-12-22) affects Pillow 13.0.0, the newest release, and no fixed
release exists, so the audit fails on every branch. The bug is in `ImageMath`: an integer division
overflow crashes the process. TESAR never uses that module; it only opens, converts and saves
images. pip-audit therefore ignores this one identifier and still fails on any other advisory.
`tests/security/test_sec_static.py::test_imagemath_is_never_used` fails if our code starts using the
module. This is a deliberate, temporary departure from G.6 rule 1 and from the 2026-12-19 decision
not to ignore Pillow advisories; that time a fixed release was available and could be adopted.
**Remove the exception as soon as a fixed Pillow is released, and update the lock files.**

**2026-12-28 — Manual test M7 — Two layout faults in the dashboard.** The status pill showed two dots,
because the text repeated the dot that the pill already draws; the symbols were removed from the text.
At 320 px the events search box did not shrink and pushed the page sideways; it now has `min-width: 0`.

**2026-12-29 — Experiment E8 — The replication defaults stay (`reliability_target` 0.9, `max_replicas` 2).** E1 had
suggested that copies for unknown devices make TESAR slow. The rule for a change was fixed before the
full runs: clearly faster on the unreliable cluster, not clearly slower without or with 20 % drops, not
clearly fewer correct outputs with two cheaters. A lower target fails the second condition: without
copies, jobs with 20 % drops took about three times as long. One copy instead of two fails the first: its gain,
0.38 s, cannot be told from zero in 20 runs. Numbers: `docs/results/README.md`.

**2026-12-29 — The paper's formula — We keep our own cost.** On 25 saved jobs the paper's objective (15) and
ours chose equally reliable plans at equal speed (`experiments/paper_formula.py`,
`docs/TESAR_ALIGNMENT.md`). Ours is not better; it is kept because the online rule, replication and all
measurements are built on it. The default α also stays at 0.5: a lower value looks promising in this
comparison but was not tested in complete jobs.

**2026-12-29 — After Phase 14 — A task kind the specification does not have: `matmul`.** Matrix
multiplication shows that scheduling, recovery and verification do not depend on images. The matrices come
from a seed, so nothing large is sent to a phone; sending them would make the link the limit. Blocks are
exact int32 numbers sent as bytes, so the protocol keeps its single array type and the verifier compares
them like tiles. An optimised library on the laptop alone would be faster: the task is a load to share,
not a fast way to multiply. Checked with `tests/test_matmul.py`.

**2026-12-29 — After Phase 14 — The coordinator remembers its devices (`trust.py`), beyond spec S.8.6 and Phase 7.** The
specification keeps reputation and quarantine for one coordinator run. Until now a restart therefore let a
quarantined device back in, although the README called quarantine permanent, and TESAR paid again for
copies of devices it had known. E9 measured the second effect before the feature was built. Choices:
the number of checked results is not saved, so checks start again after a restart; a damaged file stops
the coordinator instead of being ignored; old records do not fade with time, because `tesar` never
excludes a device for a low reputation, so an unlucky one keeps getting work and can recover; `mdc.cli
forget` gives a device a second chance.

**2026-12-29 — After Phase 14 — One wrong result is enough to check everything from a device, beyond spec S.8.6.** The
specification throws away unconfirmed results only at quarantine, the second strike. If the job ended in between,
the other lies stayed in the output. The results are checked and not simply redone: only the laptop's answer
is certain, and a check also finds the second lie. Quarantine still needs two strikes, so a single fault does
not lock a device out. Measured with the same seeds: 105 → 141 correct jobs of 180 after a restart, for the
same number of checks. `verification.check_all` is a separate switch and not `base_prob=1`, because it
promises more: only the laptop confirms, and a check is never skipped. It is off by default, because it costs
all the speed-up (E10). `base_prob` stays at 0.05; that remains a decision for the team.
