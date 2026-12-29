# Testing

All tests run through the phase gate: `python scripts/phase_gate.py --phase N` (spec Section G).

| Layer | Location | Marker |
|---|---|---|
| Unit | `tests/test_*.py` | (none) |
| Property / fuzz | `tests/property/` | `property` |
| Integration | `tests/test_*.py` with loopback sockets | `integration` |
| End-to-end | `tests/test_e2e_*.py`, `tests/test_concurrency.py` | `e2e` |
| Security | `tests/security/` | `security` |
| Compliance (R1–R6) | `tests/test_requirements_compliance.py` | `compliance` |
| UI static | `tests/test_ui_static.py` | `ui` |
| Performance smoke | `tests/test_perf_smoke.py` | `perf` |
| Soak | `tests/test_soak.py` | `soak` |

Run one layer: `python -m pytest -m security`. Run everything except slow layers:
`python -m pytest -m "not e2e and not soak and not perf"`.

## Phase 0

- `tests/test_config.py` — defaults equal `configs/default.yaml`, merging, overrides, CLI layer,
  unknown keys with suggestions, type and range checks.
- `tests/test_common.py` — EWMA, ids, event log, logging setup, redaction, names, worker-side import
  isolation, cancellation-safe `wait_event` (300 start/stop cycles).
- `tests/test_netlog.py` — NET line format, arrows (Unicode and ASCII), levels, colour rules,
  redaction, sanitisation, throttling, file output, CLI helpers, the capture helper.
- `tests/test_requirements_compliance.py` — R1/R2/R6 static checks on the tree, every rule fires.
- `tests/security/test_sec_static.py`, `tests/security/test_sec_config.py` — scanners, bandit,
  insecure configuration combinations, state-directory permissions.

## Phase 1

- `tests/test_protocol.py` — round trip of every message type, byte-by-byte delivery, 10 MB over
  an in-memory stream and over real loopback TCP, frame limits checked after 12 bytes, strict JSON
  (NaN, Infinity, `1e999`, duplicate keys, huge integers, deep nesting), array packing, tampered
  payloads, decompression bomb with bounded memory.
- `tests/test_auth.py` — MAC construction, wrong secret/id/fingerprint, swapped nonces, domain
  separation.
- `tests/test_lan_ip.py` — detection order, unusable addresses, loopback fallback warning, the
  `LAN_IP` NET line at each level, the address written into join codes.
- `tests/security/test_sec_tls.py` — pin ok, wrong pin aborts before application data, impostor
  certificate, plaintext client, TLS < 1.2 refused, TLS timeout.
- `tests/security/test_sec_auth.py` — mutual authentication over real TLS, replay, reflection,
  wrong fingerprint, unknown/revoked/rotated devices, rogue coordinator, non-HELLO first message.
- `tests/security/test_sec_enrollment.py` — registry permissions, atomic writes, lock file,
  revoke/rotate, list hides secrets, tampered/oversize join codes, loose join-file permissions,
  certificates, the enrollment CLI.
- `tests/security/test_sec_validation.py` — every message schema, ids, arrays, task parameters,
  result validators, clamping.
- `tests/security/test_sec_secrets.py` — redaction by name components, join codes and PEM keys
  masked, LogRecordFactory catches records sent to foreign handlers, security log rules.
- `tests/property/test_fuzz_protocol.py`, `tests/property/test_fuzz_validation.py` — random bytes
  only ever raise the declared error types, never hang, peak memory bounded.

## Phase 2

- `tests/test_image_pipeline.py` — blur/Sobel against naive double-loop references on random
  images, constant images, shapes, parameter limits and exact types, deadlines, the pinned
  reference hash (and that one changed pixel changes it).
- `tests/test_tiling.py`, `tests/property/test_prop_tiling.py` — tiled output equals the reference
  byte for byte for random images, radii, iteration counts and chunkings (≥ 200 Hypothesis
  examples), grid geometry, invalid chunks.
- `tests/test_synthetic.py` — known digest, definition, determinism, parameter checks, deadline.
- `tests/test_matmul.py` — matrix entries match their definition, blocks equal the independent
  float64 product, bad parameters, deadline; whole jobs with an honest worker and with a liar,
  who is caught with verification and gets through without it.
- `tests/test_dag.py` — readiness, invalidation cascades, epochs reject stale attempts,
  `replace_result`, final assembly, image loading limits.
- `tests/test_job_builder.py` — jobs from the configuration, task ids and dependencies, cost model,
  task limits, in-process runs on the real test images equal the reference, synthetic seeds and
  XOR, kernel outputs pass the result validators.
- `tests/test_tasks.py`, `tests/security/test_sec_kernels.py` — registry, cost model, benchmark,
  kernels refuse bad parameters even when called directly.
- `tests/test_cli.py` — `reference`, `--check-hash` (match, mismatch, no config, numpy-only run),
  `compare`, `bench`, one-line errors.

## Phase 3

- `tests/test_worker_units.py` — battery parsers (Termux incl. `UNPLUGGED`, sysfs incl. online
  mains = charging, mock drain), corruption (plausible, same shape/dtype, collusion key gives
  identical corruption), shaper math, fault settings, beacon parsing, limit tightening.
- `tests/test_worker_integration.py` — against a stub coordinator over real TLS: handshake,
  PINGs answered while computing, tasks, cancel, busy, limits, integrity, time limit, battery
  floor, probe and shaping, faults, CONTROL, reconnect after a restart, REJECT exit codes.
- `tests/test_worker_netlog.py` — the NET line for every step (normal, verbose, quiet), REJECT,
  PIN_FAIL then RECONNECT, DISCONNECT/RECONNECT, beacon fallback, beacon ignore reasons printed
  once, jittered and capped backoff, CLI flags and banner, a real worker process's console.
- `tests/security/test_sec_worker_safety.py` — join-file permissions, `--join-code` other than `-`
  refused, lab-mode gating, CONTROL ignored, unknown task kinds, oversize/rate-limited beacons,
  no listening TCP socket (Linux `/proc`), only its own logs written, root refusal, SIGTERM,
  `--diag` never prints secrets.

## Phase 4

- `tests/test_coordinator_units.py` — policies (`round_robin` rotation and local participation,
  `local` chunks and capacity), the refusal of policies not built yet, scheduling context helpers,
  registry transitions, speed EWMA, the scheduler refusing every kind of bad assignment, dispatcher
  predictions and timeouts, beacon payload/destinations/sender, report on an untouched job, and a
  300-round start/stop loop of the scheduler (never hangs).
- `tests/test_coordinator_integration.py` — in-process coordinator with real workers over TLS:
  `round_robin` with two workers (every output file and event present), `local` policy, synthetic
  job, a worker lost mid-job (tasks requeued), reconnect keeps the record, `BYE` → LEFT, a second
  session replaces the first, the local worker restarted after SIGKILL, job timeout and double
  start, bad results (error status, wrong shape, integrity, JSON for an image) retried, row-stats
  pixel count checked, self-reported times clamped.
- `tests/test_coordinator_netlog.py` — the coordinator's console (R6): handshake, STATE, BYE and
  DISCONNECT lines; AUTH_FAIL/REJECT/REFUSE with ban; per-IP refusal reason; INVALID frames;
  PING/PONG/SEND/RECV only at verbose; quiet prints only warnings; HEARTBEAT summary; TASK_ASSIGN,
  TASK_RESULT, INTEGRITY_FAIL, LATE, TASK_CANCEL, INVALID, STRIKE; every line ≤ 160 characters
  with the important fields first; one stuck connection never delays the others' PINGs; RTT on our
  own clock with fake echoes rejected; beacon first line, 30 s summaries and failure-once; local
  worker credential only in the environment.
- `tests/test_e2e_basic.py` (e2e) — three worker processes plus the local worker run the 512×512
  job with `round_robin` and with `local`; both consoles are parsed and must show the Phase 4 NET
  lines with non-decreasing timestamps (R6); **R2**: the coordinator binds the machine's LAN
  address and a worker connects to it (skipped only without a non-loopback IPv4 interface); the
  real CLI (`--headless --run-job --exit-after-job`, banner, `coordinator-net.log`, `--no-color`);
  the default config (`tesar`, Phase 9; exit status 2 "not available yet" until then) runs a small
  job with the local worker to completion, insecure combinations and config errors; insecure-dev
  mode on loopback.
- `tests/test_concurrency.py` (e2e, **R3**) — six worker processes connect at once and all complete
  tasks; a client stalled mid-frame does not delay the other workers' PONGs (gap < 2 × ping
  interval) or their results, the event loop never lags > 100 ms, and the stalled client is closed
  after `idle_read_timeout_s`.
- `tests/security/test_sec_resource_limits.py` — connection flood, per-IP limit (slots released),
  slowloris without TLS, silent after TLS (counted), mid-frame stall, oversize frame, invalid
  message, unexpected-message limit, unsolicited results → disconnect and strike, auth-failure ban
  and recovery.
- `tests/security/test_sec_ratelimit.py` — token bucket, failure tracker (window, ban, LRU bound),
  sliding counter, with a fake clock.
- `tests/security/test_sec_auth.py` (Phase 4 part) — result from the wrong worker rejected, an
  enrolled device cannot claim `trusted_local`, the local credential must claim it, the
  trusted-local rules table, live revocation and secret rotation close sessions, unknown and
  revoked devices rejected live, a device enrolled after start is accepted at once.

Phase check P4 (gate step 17) runs the real coordinator CLI with two enrolled worker processes on
the 512×512 image and checks `output_correct` and both consoles' NET lines.

Manual check (Phase 4): enroll `w1` and `w2`, run
`python -m mdc.coordinator --headless --run-job --wait-workers 2 --set scheduler.policy=round_robin`
and `python -m mdc.worker --join-file w1.join` / `w2.join` in two more terminals; watch the NET
lines; the output matches the reference. A third worker with a tampered join file is rejected and
`~/.mdc/logs/security.jsonl` records `auth_failed`.

## Phase 5 — Failure detection and recovery

- `tests/test_failure_detection.py` — with a fake clock and a real small image job: SUSPECT after
  `suspect_after_s` (reported once) and back to ACTIVE on a PONG (queue info recorded); DEAD after
  `dead_after_s` closes the connection, loses and requeues the attempt, records a `disconnect`,
  wakes the scheduler and prints RETRY; boundaries and non-ACTIVE states left alone; no double
  DEAD; the loops start, sweep and stop, and survive an exception; timeout sweep (exact boundary,
  `TASK_CANCEL`, TIMEOUT/RETRY lines with the next attempt number) and waiting for another copy;
  prediction = compute + 0.5 s; late rules: accepted after timeout or loss (other copies
  cancelled), ignored when the task is done, late errors and late invalid results change nothing,
  a new session cannot deliver an old attempt, cancelled attempts are never revived; trusted
  fallback (one tile on the local worker, never offered to the policy, announced once, waits for a
  busy local worker, replicas count and verification attempts do not); a single warning without
  a local worker; local takeover when no remote worker is left; error backoff (ineligible while
  cooling down, reset by a success, 0.25 → 10 s cap, < 50 attempts in 10 s for an always-failing
  worker); the reputation counters.
- `tests/test_cluster_tools.py` — the four shipped profiles (lab mode exactly when fault flags
  are used, the two dishonest workers), malformed profiles rejected, worker argv without secrets
  and with mock battery by default, enrollment then re-keying with the same `worker_id`, 0600/0700
  modes, a real launch and clean stop, the per-IP hint, `--extra-args` only with lab mode; chaos
  action parsing, seeded random kills, plan ordering and validation, signals on schedule (with a
  fake clock), `job_started` wait, CLI errors.
- `tests/test_e2e_failures.py` (e2e, run ×3 by the milestone gate) — real worker processes slowed
  by 400 ms emulated delay so faults land mid-job: `--crash-after-s 2` (64 tiles; the worker exits,
  is DEAD, `attempts_lost + attempts_timeout >= 1`), `--drop-prob 1.0` (every attempt times out,
  none accepted), SIGSTOP longer than `dead_after_s` then SIGCONT (SUSPECT then DEAD, work
  recovered, the worker reconnects to ACTIVE), a flaky worker (drops out at least once), all remote
  workers dropping → every task falls back to the local worker exactly once, a worker that refuses
  every task (battery 5 %) is backed off (< 50 attempts per 10 s), and the `hetero_faulty6` cluster
  through `local_cluster.py`. Every test checks the output against the reference and that no task
  was completed twice.
- `tests/test_concurrency.py` — adds a scan that keeps `asyncio.wait_for` out of `mdc/`.

Phase check P5 (gate step 17) runs the real coordinator CLI with three worker processes on 64
tiles: `scripts/chaos.py` SIGKILLs one worker one second after `job_started`, another drops every
result. Output must be correct, no task done twice, and the report must show lost *and* timed-out
attempts; the console must show TIMEOUT, RETRY, STATE and DISCONNECT.

Manual check (Phase 5): start the coordinator with
`--set liveness.suspect_after_s=1 --set liveness.dead_after_s=2`
and `--run-job --wait-workers 6`, then
`python scripts/local_cluster.py configs/cluster_profiles/hetero_faulty6.yaml` and, once the job
runs, `python scripts/chaos.py --events runs/latest/events.jsonl --stop slow-phone@2 --cont slow-phone@8`.
Watch SUSPECT/DEAD/RETRY/TIMEOUT lines; `report.json` has `output_correct: true`.

## Phase 6 — Network estimation and adaptive chunking

- `tests/test_netestimator.py` — defaults before any sample, RTT EWMA and minimum, probe sample
  minus the minimum RTT, passive-sample formula on synthetic numbers, noisy samples (short or
  small) ignored, hostile values (NaN, ∞, negative, wrong types) never reaching the estimates,
  bandwidth clamping, compression ratios.
- `tests/test_chunking.py` — the time-target formula, fast stable worker → larger chunk than a
  slow one, low bandwidth → smaller, high λ → smaller and within the loss tolerance, min/max
  respected (also when RTT exceeds the target), row boundary and non-runnable or taken tiles cut
  the chunk, non-adaptive returns the fixed size, non-image tasks never chunked, a chunk's input
  shares one halo.
- `tests/test_policy_fastest.py` — registered as `fastest`; the fast worker wins with the
  maximum chunk; comparison per tile, not per chunk; queue load spreads work and no tile is
  assigned twice; the local worker only with `allow_local`; blocked tiles skipped; no capacity
  → nothing; fixed chunks when adaptive chunking is off.
- `tests/test_probe.py` (integration, raw protocol client) — the probe is 256 KiB and
  incompressible, the worker stays PROBING until the ACK, then ACTIVE with a bandwidth sample and
  a handshake RTT; a falsified echo or a wrong size → ACTIVE without a sample (`bw=rejected`); a
  foreign probe id is ignored, the 3 s timeout activates the worker, a late ACK changes nothing;
  PONGs feed the RTT estimate; the HEARTBEAT line shows `est` and `bw`; the probe timeout
  boundary in the check loop.
- `tests/test_e2e_chunking.py` (e2e) — a fast worker and a slow one (8× slower compute,
  1.5 Mbit/s shaped link) under `fastest` with `target_task_s=0.1` and a blur iteration count
  calibrated from this machine's benchmark (a 128×128 tile ≈ 10 ms on the fast worker): the
  fast worker's average and largest chunks are bigger, and its measured speed is faster.
- Updated: the dispatcher prediction test (`test_coordinator_units.py`) and a new prediction test
  in `test_failure_detection.py` (estimates used, `est_rtt_s`/`est_bw_bytes_per_s` recorded).

Phase check P6 (gate step 17) runs the `hetero5` profile's exact worker flags with the `fastest`
policy through the real CLI: output correct, every worker probed, every `attempt_sent` event has
`n_tiles`, `est_rtt_s` and `est_bw_bytes_per_s`, and the console shows `PROBE`/`PROBE_ACK`.

Manual check (Phase 6): `python -m mdc.coordinator --headless --run-job --wait-workers 5
--set scheduler.policy=fastest`, then `python scripts/local_cluster.py
configs/cluster_profiles/hetero5.yaml`; watch the `PROBE_ACK bw=` values (the shaped
`slow-phone` and `mid-phone` lowest) and compare `n_tiles` per worker in `events.jsonl` and
`avg_rtt_ms`/`bw_kbps` in `report.json`.

## Phase 7 — Reputation and reliability model

- `tests/test_reputation.py` — a new worker has rep 0.5 (priors 1/1) and the default λ;
  successes raise rep; one `wrong_result` lowers it more than three times as much as a timeout;
  decay makes old failures matter less; counts by type and unknown kinds refused; λ stays at the
  default until 3 attempts, increases with failures and matches the Poisson inversion
  (`e^(−λT) = 1 − p`); R decreases with predicted time; trusted → 0.9999, ineligible → 0;
  battery eligibility (unknown level eligible, charging bypasses the floor); hostile predicted
  times (NaN, ±∞, negative) harmless; config weights used; the 0.3 crossing is reported once and
  re-armed after recovery. Property tests (hypothesis): rep always in (0, 1), a success never
  lowers it and a failure never raises it, λ > 0 and R in [0, 1].
- Same file, wired into the system: success and lost attempts feed one λ sample each; a late
  result after a timeout adds a success but no second sample; the `REPUTATION` warning and the
  `reputation_low` event appear exactly once; the line falls back to `lambda=` on an ASCII
  console; `attempt_sent.predicted_R` = rep·e^(−λ·predicted_s), 0.9999 for the local worker, 0
  below the battery floor; the scheduler skips low-battery workers unless charging or trusted;
  scheduler views carry each worker's measured rep and λ; `report.json` has `rep_final` and
  `lambda_final`.
- Updated in place: `test_failure_detection.py::test_reputation_stub` (the snapshot now also has
  rep, λ, s, f and attempts; the counter assertions are unchanged) and
  `test_e2e_failures.py::test_refusing_worker_backs_off` (coordinator floor 0, so the worker's
  own battery floor does the refusing).

Phase check P7 (gate step 17) runs the `hetero_faulty6` profile's exact worker flags with
`round_robin` and single-tile chunks on the 1024×1024 image through the real CLI: output correct,
every `attempt_sent` has `predicted_R`, every worker has `rep_final`/`lambda_final`, and the
dropper ends at least 0.1 below the stable workers.

Manual check (Phase 7): `python -m mdc.coordinator --headless --run-job --wait-workers 6 --set
scheduler.policy=round_robin --set chunking.adaptive=false --set chunking.fixed_chunk_tiles=1`,
then `python scripts/local_cluster.py configs/cluster_profiles/hetero_faulty6.yaml`; compare
`rep_final` and `lambda_final` per worker in `runs/latest/report.json`.

## Phase 8 — Energy model and battery measurement

- `tests/test_energy.py`, model: the formula per device class (unknown class = phone); hostile
  times (NaN, ±∞, negative) count as 0; capacity and budget (`15 Wh · 3600 · pct · 5 %`);
  charging or unknown level → no budget; the budget is fixed at first sight and does not move,
  a late joiner gets one when first considered, a charging worker gets one when it unplugs; a
  new job resets the accounts; `consider` outside a job does nothing.
- Ledger: commit then settle with the measured energy; settling twice charges once; hostile
  amounts ignored; affordability at the exact budget allowed, above refused; the trusted local
  worker and charging workers are never refused; `energy.enabled=false` never refuses.
- Measurement: sample power with the 20 A / 30 V caps, the nominal voltage fallback, charging,
  missing, non-finite, bool and string currents rejected; trapezoid between PONGs; `dt` capped at
  3 × `sample_interval_s`; unusable samples and zero/negative/NaN `dt` add nothing; pre-job
  samples become `idle_baseline_w` and are not counted as measured.
- Wired into the system (fake channels): `attempt_sent.predicted_energy_j` equals the model and
  is committed; a successful attempt is charged its measured energy, a timeout/lost/error its
  prediction, and a late result after a timeout is not charged twice; PONG battery samples feed
  measured energy on the coordinator's clock; the scheduler skips a 15 % worker, announces it
  once (`worker_ineligible_battery` + `ENERGY`), re-arms after recovery, schedules the charging
  one; budget exhaustion is announced once and the work goes elsewhere; the scheduler refuses a
  buggy policy's assignment beyond the budget; with every remote worker unaffordable and
  `allow_local=false` the local worker takes over (`no_affordable_workers`); the local worker is
  never gated or announced.
- Policies (pure): `fastest` routes around an unaffordable worker and respects a worker's
  headroom within one round; `round_robin` passes over an unaffordable worker;
  `SchedulingContext.energy_j` matches the model.
- Report and worker: per-worker `energy_pred_j`, `energy_meas_j`, `battery_start`, `budget_j`,
  `idle_baseline_w`, the top-level `idle_baseline_w`, the snapshot fields, and no energy field
  without the estimators; `--mock-charging` parses and makes the mock report charging.
- E2E (real processes): workers at 80 %, 15 % and 15 % charging with `round_robin` → output
  correct, the 15 % worker gets no attempt and exactly one `worker_ineligible_battery`, the
  charging one gets work and has no budget, and the coordinator console shows `ENERGY`.

Phase check P8 (gate step 17) runs the `hetero5` profile's exact worker flags plus a 15 % worker
and a 15 % charging worker with `fastest` through the real CLI: output correct, every
`attempt_sent` has `predicted_energy_j`, the 15 % worker gets no attempt and one
`worker_ineligible_battery`, the coordinator console shows `ENERGY`, every worker has the
energy report fields and the charging worker has no budget.

## Phase 9 — Scheduling policies: fastest, most_reliable, TESAR (+ offline MILP)

- `tests/test_policies.py`, choice (hand-built contexts): `most_reliable` and `fastest` disagree on
  a fast-but-flaky vs slow-but-reliable pair; `tesar` with α = 1 makes exactly `fastest`'s
  assignments and with α = 0 exactly `most_reliable`'s (fixed 1-tile chunks); α = 0.5 picks the
  balanced device of three while the extremes pick the other two; every tesar assignment has a
  finite cost; `most_reliable` ties go to the shorter prediction, then the worker id; λ makes a
  long prediction less reliable.
- Energy: an unaffordable device is never chosen even when it is the best (tesar,
  most_reliable, tesar with replicas); replicas never go to an unaffordable device; a device that
  can afford one chunk gets one in a round, primary or replica.
- Replication: copies added in cost order until `1 − Π(1 − R)` reaches the target (one copy for
  0.5 + 0.85), at most `max_replicas` copies, never on the primary's device, none for a trusted
  primary, a reliable primary or with `replication=false`; `combined_reliability`.
- `T_loc`: taken from the busy local worker (`local_view`), the mean benchmark without one, and
  scaling the speed term; the scheduler builds `local_view`.
- Hostile values (rep 0, λ = ∞ or 1e300, RTT = ∞, NaN speed): no crash, no NaN cost, never
  chosen; `tesar_cost` guards (∞/negative prediction → ∞, `T_loc` 0, R 0 or NaN); the −ln R term
  is additive across reliabilities, monotone and per tile; the wire-bytes cache is memoized
  within a round and never shared between rounds.
- Wired (fake channels): SUSPECT, QUARANTINED and low-battery workers never get tesar work;
  every `attempt_sent` has `cost` and `purpose`, replicas go to distinct devices, the console
  shows `TASK_ASSIGN purpose=primary|replica` and `REPLICA … < target 0.90 copies=2`; `fastest`
  sends `cost: null`; an orphan replica (primary not sent) and a same-device replica are
  dropped; `report.json` has `replication`, `replicas`, `reliability_target`, `max_replicas`.
- MILP: snapshot loading (DEAD and low-battery workers out, local only with `allow_local`, local
  speed kept for `T_loc`, stage-1 tasks, `--max-tasks`), budgets recomputed when missing,
  unusable snapshots rejected; the greedy rule respects budgets and fails clearly when nothing is
  affordable; the score; the pulp 3/4 shim against fake pulp-3 and pulp-4 objects; MILP ≤ greedy
  for α ∈ {0, 0.5, 1} with status Optimal; the budget constraint holds; the CLI on a generated
  snapshot, exit 3 without pulp, exit 2 on a missing or broken file. The MILP tests skip with
  "pulp not installed" only when pulp is missing (CI installs it on 3.11 = pulp 3 and 3.12 = pulp 4).
- `tests/test_perf_smoke.py` (`perf`, gate step 14): one tesar round for 20 workers × 200 ready
  tasks < 20 ms; encode + decode of a 10 MB array (compression `none`) < 200 ms. Limits are scaled
  by a pure-Python reference loop only on a slower machine than the development one; median of 5.
- Earlier tests updated in place (DECISIONS.md, Phase 9): `tesar` and `most_reliable` are now
  built, the default config runs, and `TASK_ASSIGN` always shows `purpose`. `chunking.py` gained a
  guard for non-finite estimates.

Phase check P9 (gate step 17) runs the `hetero5` profile's exact worker flags with
`scheduler.policy=tesar` and `job.base_tile=64` through the real CLI: output correct, every
`attempt_sent` has `cost` and `purpose` (at least one numeric cost), and `report.json` has the four
replication fields.

Manual check: start the coordinator with `--set scheduler.policy=tesar` on port 50010 and run
`python scripts/local_cluster.py configs/cluster_profiles/hetero_faulty6.yaml` against it (fresh
state dir), then
`python -m mdc.coordinator.policies.milp_offline --snapshot runs/latest/snapshot.json --alpha 0.5`.

## Phase 10 — Result verification and malicious worker detection

- `tests/test_verifier.py` (Harness with fake channels, real `Verifier`, real task kernels for
  honest and one-pixel-wrong results, `SecurityLog.emit` spied so an unknown security event
  fails):
  - What is checked: probation checks the first results, then the probability (`p = 0`: none);
    the formula and its cap; the seeded RNG; random sampling after probation; trusted results
    are never checked and are stored verified; `verification.enabled=false` checks nothing.
  - Who checks: checks wait for the busy local worker, then go out first in the round; without a
    local worker the highest-rep non-claimant; a failed untrusted verifier is not asked again;
    a running check is never sent twice; `verification_skipped` when nobody can check; waiting
    while a SUSPECT worker may come back.
  - Judging: a trusted match marks the tiles verified and counts `verified_ok`/`trusted_verified`;
    a trusted mismatch strikes the producer (`wrong_result` security event), swaps in the trusted
    result and invalidates the dependent row (`task_invalidated` cause `repaired`, `REPAIR`); a
    partly wrong chunk replaces only the wrong tile; a wrong `row_stats` JSON is caught;
    untrusted disagreement goes to a trusted tiebreak (or is skipped without a local worker); an
    untrusted verifier agreeing with a liar is struck too; a vouching verifier confirms alone.
  - Free comparisons: a low-rep replica matching a wrong result still needs a trusted check (both
    struck); a vouching replica counts (`free_replica_matches`), also without a pending check; a
    disagreeing copy forces a tiebreak and only the wrong side is struck (a mismatch is counted
    even when the producer was right); a late copy differing from a verified result is struck.
  - Strikes and quarantine: QUARANTINED after two strikes, in-flight work cancelled and requeued,
    `worker_quarantined` event and security record; retroactive repair takes only the worker's
    unverified results and cascades; two wrong results → quarantine with a detection latency;
    quarantine closes the worker's running check; results from a quarantined worker are ignored
    (`result_from_quarantined`); quarantine is sticky across reconnects; local takeover
    (`no_remote_workers`) when every remote worker is quarantined; unsolicited-result strikes
    share the quarantine rule.
  - Stale and failed checks: a check whose tile was invalidated is dropped; a timed-out check goes
    back to the queue and never re-runs the task as work; a result after a replacement is
    dropped; a work copy finishing never cancels a running check; report fields.
- `tests/test_e2e_malicious.py` (e2e, real worker processes): an always-lying worker with two
  honest ones under `tesar` is quarantined, output correct, and stays quarantined after
  restarting; a 20 % liar with `verification.base_prob=1.0` → output correct; negative control:
  an always-lying worker with verification off → output **incorrect**; two colluders sharing
  `--collude-key` → both struck and quarantined, output correct.

Phase check P10 (gate step 17) runs the `hetero_malicious6` profile's exact worker flags with
`tesar`, `verification.base_prob=1.0` and a 1024×1024 image in 1-tile chunks through the real CLI:
output correct, at least one `worker_quarantined`, and the verification fields in `report.json`.
Phase 10 is a milestone: the gate runs the e2e suite three times.

Manual check: the coordinator with `tesar` and `hetero_malicious6` (default `base_prob`, then
`base_prob=1.0`, then `verification.enabled=false`), plus one worker with
`--lab-mode --malicious-prob 1.0` (M6); fresh state dir per run.

## Phase 11 — Live dashboard: hand-written HTTP/WebSocket server and UI

All network tests talk to the dashboard over raw sockets (`tests/helpers/http_client.py`: its own
request builder, response parser and masked-frame WebSocket client; never `http.client` or
`urllib`). `tests/helpers/dashboard.py` starts a real `Dashboard` on a free port around a
`FakeBackend` (records jobs and controls, emits events like the coordinator) and a security log
spy that rejects any event outside the whitelist. 150 new test functions, 258 cases.

- `tests/test_httpserver.py` (72 cases): request line and header parsing, every rejection status
  (400 bad line/header/duplicate, 405 with `Allow`, 408 slow request, 411, 413, 415, 431, 501
  `Transfer-Encoding`, 505, HTTP/2 preface closed), path normalization and encoded traversal,
  query and cookie parsing, the router (params, HEAD, 405), response encoding (`Date`,
  `Content-Length`, `Connection: close`, security headers), handler exceptions → generic 500,
  `HTTP`/`REFUSE` lines and `http_rejected`, clean stop with open connections.
- `tests/test_websocket.py` (44): the RFC accept-key vector, upgrade checks (400/426), frame
  encoding with all three length forms, unmasked/RSV/fragmented/binary/oversized/bad UTF-8 frames
  closed with the right code, ping/pong, close echo, the server ping and silent-peer drop (also
  while a blocked send holds the write lock), `WS_OPEN`/`WS_CLOSE` lines, 1006 for a vanished
  peer.
- `tests/property/test_fuzz_http.py` (6, hypothesis): random, mutated and truncated requests into
  the parser and random/mutated frames into the decoder; the only outcomes are a parsed request,
  `HttpError` or a close.
- `tests/test_dashboard.py` (42): state schema and the session's CSRF token, job start then 409,
  strict job and control bodies, images, downloads, pages and redirects, logout, demo controls
  forwarded in lab mode, `dashboard_started`, the push loop (snapshot first, then events and
  state; events from worker threads), the per-client bound with `dropped` and the grid resync,
  a browser that stops reading is dropped, 503 over `max_ws_clients`, a failing state update
  does not stop the push, tile codes, image path rules and size limit, and a **real in-process
  coordinator** with real workers running a dashboard-started job watched over WebSocket to
  `finished` with a correct output; coordinator hooks (override validation, the trusted worker
  refused for control) and the CLI banner printing the token file path, never the token.
- `tests/security/test_sec_http.py` (23) and `tests/security/test_sec_dashboard.py` (53): every
  S.9 item: 401 over HTTP and WebSocket, the login limit even with the right token, CSRF missing
  or wrong, foreign and `null` Origin, foreign Host (DNS rebinding), the exact headers and a CSP
  without `unsafe-inline`, cookie flags (and `Secure` on TLS), session expiry and the session cap,
  the token file mode and the token absent from every log, traversal, request smuggling
  (duplicate headers, `Transfer-Encoding`), slowloris, demo controls outside lab mode and for the
  trusted worker, a non-loopback dashboard without TLS refusing to start, no traceback in a 500.
- `tests/test_ui_static.py` (18, marker `ui`; no browser in CI): every id the scripts use exists,
  `theme.js` in `<head>` without `defer`, no inline script/style/handlers, no external URLs, no
  HTML sinks, the login form works without JavaScript, labels and accessible names, landmarks,
  both themes define the same tokens, WCAG AA contrast computed for text and status colours,
  reduced motion, the worker palette and the theme storage key.
- `tests/test_requirements_compliance.py` (+2): the dashboard imports no forbidden package, and
  `HttpServer` uses `asyncio.start_server`.

Phase check P11 (gate step 17) starts the dashboard on a free port with the fake backend and checks
over raw sockets: security headers present, 401 without a session, 403 without the CSRF header,
403 on a foreign Origin, 400 on a foreign Host, the WebSocket upgrade refused without a session
and accepted with one, first message `snapshot`.

Manual check: the coordinator CLI with the dashboard (`security.lab_mode=true`,
`dashboard.demo_controls=true`) and `hetero_faulty6` with `--allow-demo-control`, driven by a
raw-socket script acting as the browser (login, job start, crash, make malicious, downloads,
logout). The real-browser pass (themes, drawer, keyboard, phone width, screenshots) is done by
hand.

## Phase 12 — Android/Termux deployment, diagnostics and calibration

No test needs a phone or this machine's real interfaces: addresses and the OS are injected, ports
come from the OS (port 0) or are occupied on purpose, and beacons go to a loopback listener.
46 new test functions (55 cases).

- `tests/test_deployment.py` (21 functions, 27 cases): the exact entry list (spec contents plus
  `mdc/cli.py`), no `mdc/coordinator/`, `mdc/dashboard/` or `config.py`, fixed timestamps,
  system and modes, two builds byte-identical, a copy with other modification times builds the
  same bytes, the `.sha256` file in `sha256sum` format; the secret scan accepts the real tree and
  refuses a join code (made with `encode_join_code`), PEM private keys and credential file names,
  a refused build writes nothing and `main` exits 1 naming the file but not the secret; the
  printed hash and phone commands, `--quiet`, both shell scripts, the README never suggesting
  HTTP for join codes; and from the **unzipped tree** in a fresh interpreter (`-E -s`, `mdc`
  proven to come from the tree): importing the worker loads no `yaml`, `PIL`, `cryptography`,
  coordinator or dashboard module, `python -m mdc.worker --help` runs and
  `python -m mdc.cli reference --check-hash` prints `MATCH`. The phone menu, with stand-ins for the
  Termux commands: the join code is saved with mode 0600, never shown, and removed from the clipboard;
  other clipboard text changes nothing; the button starts the documented command; a join file copied by
  hand is found.
- `tests/test_coordinator_diag.py` (13, 16): certificate created and then reused with its
  fingerprint, interfaces and advertised address (also explicit), loopback fallback flagged,
  TCP/UDP ports free and in use, an unbindable address, dashboard skipped when disabled,
  firewall hints per OS, the WSL hint and `/proc/version` detection, the test beacon received by a
  listener with the right host, port and fingerprint, empty `beacon_modes`, and the CLI `--diag`
  running instead of the coordinator.
- `tests/test_calibrate.py` (14): exact recovery of known coefficients, a noisy fit, the NNLS clamp
  to the best face, agreement with a brute-force grid, collinear and all-zero data, the
  two-sample minimum, idle-energy subtraction, skipped workers with their counted reasons
  (charging, unmeasured, trusted, malformed, no idle baseline), recursive report discovery and bad
  files, the printout, and the CLI printing suggestions without changing the config or writing a
  file.
- Security: `test_coordinator_diag_never_prints_secrets` (`test_sec_secrets.py`: enrolled device,
  dashboard token and certificate key, every encoding searched in the output),
  `test_diag_without_join_file_listens_and_tests_tcp` (`test_sec_worker_safety.py`), and
  `test_rotated_secret_works_before_the_registry_poll` (`test_sec_auth.py`: the new code works
  at once, the old code and a forged MAC still fail; fails on the Phase 11 server code).

Phase check P12 (gate step 17) builds the worker zip twice, requires identical bytes and a worker
entry point, and scans every entry for laptop-only files, `devices.json`, join codes and private
keys.

Manual check (WSL, no phone; the physical test is Phase 14): `scripts/package_worker.sh` twice
(same SHA-256), download over `http.server` with `curl` and `sha256sum -c`, worker `--diag` from
the unzipped tree against a running coordinator, `coordinator --diag` on a fresh state dir, and
`calibrate-energy` on the mock-battery runs.

## Phase 13 — Experiment framework and plots

30 new test functions. Except for one small real run they use a fake in place of the processes and
synthetic results, so they are fast and do not depend on timing.

- `tests/test_experiments.py` (31 functions, 63 cases):
  - *files:* every shipped experiment parses and all seven exist; malformed files (unknown or missing
    keys, a name that leaves the directory, repeated values, bad worker options) are refused; a bad
    configuration value, reserved key, missing image or profile is found before anything starts.
  - *points:* cartesian product and names, the baseline, `cluster.*` keys as worker options and only
    with a lab-mode profile, `--only`, a dry run that may not start a process.
  - *running:* repetition-major order, the `results.csv` columns, measured speed-up, resume (finished
    runs skipped, a failed run's row replaced, a lost row restored), a changed experiment refused,
    a wrong output kept as a finished run, `unused_attempt_s` from a hand-written event log.
  - *one real run* of coordinator and cluster: correct output, the right seed, and no join code, key
    or device registry left in the results.
  - *statistics:* the t interval against a hand-computed example, no interval for one run, Wilson
    intervals, failed runs counted but not averaged, estimated speed-up labelled as such.
  - *figures:* the exact files of each experiment, E7 with a real MILP solve, a clean error without
    results.
  - *the paper's formula:* its optimum equals a brute-force search over every assignment, plans are judged
    by the configured faults and not by reputation, and the summary is written from saved jobs.
- `tests/test_policies.py` (+2): `per_task` changes only the speed term, the default stays the spec's
  formula, and the optimum is never worse than greedy in either unit.

The figures themselves are checked by eye; the tests only prove that they are written.

## Phase 14 — Final documentation, soak test and manual testing

- `tests/test_soak.py` (marker `soak`, no time limit of its own): `MDC_SOAK_ROUNDS` (default 40) jobs
  one after another on one coordinator, with one honest, one dropping, one flaky, one crashing
  (restarted by the test) and one dishonest worker. Policies alternate between `tesar` and
  `round_robin`. Each job must finish within 90 s with correct output and leave no attempt or check
  open. At the end: the liar is quarantined, memory grew less than 150 MB, and no process, asyncio
  task or open file is left. The test also fails if no crash, timeout, loss or wrong result occurred,
  because it would then prove nothing. Run it with `pytest -m soak -s` to see the summary line.
- `tests/test_code_quality.py` (4): docstrings on modules, classes and public functions, complete
  type hints, no unfinished-work markers.
- `tests/test_docs.py` (6 functions, 16 cases): the documents' references and excerpts are valid; broken ones are
  reported; the quick start is read from the README.
- `tests/test_dashboard.py` (+1): stopping the coordinator ends a job started from the dashboard.
- Gate check P14: the README's three quick-start commands in a clean copy with a fresh `HOME`.

What tests cannot show is in `docs/MANUAL_TEST_PLAN.md`: other machines, phones, a real browser.

## Trust history (after Phase 14)

- `tests/test_trust.py` (14): everything learned survives a restart exactly and goes on from there; quarantine
  is sticky and keeps its date; points only for devices that worked, at most 30; the local worker and
  revoked devices are not kept; private file without secrets; some 30 kinds of damage are refused and the
  file is left alone; the command line reports it in one line; a full disk does not stop the
  coordinator; a second coordinator does not write; `forget`. End to end with real processes: a liar is
  caught, the coordinator restarts, the liar gets no work, the honest devices keep their reputation and their
  first results are checked again.
- `tests/test_experiments.py` (+1): E9 compares jobs of the same round.
- `tests/test_verifier.py` (+10), `tests/test_e2e_malicious.py` (+2), `tests/test_config.py` (+2): after one
  strike everything unchecked of that worker is checked, and nothing already confirmed, replaced or
  finished; such a worker cannot vouch; `check_all` leaves nothing unchecked, waits for the laptop and
  needs it; an honest copy of part of a chunk is not struck and confirms only its part; an outdated check
  neither disturbs the check of a newer result nor drops the tiles that are still valid.
- In a real Chrome: the panel in light, dark and at 360 px, no console errors, before and after a restart
  and after killing the coordinator with SIGKILL.
