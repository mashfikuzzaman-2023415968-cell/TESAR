# TESAR alignment

How this system relates to Saha et al., *"Tradeoff between execution speedup and reliability for
compute-intensive code offloading in mobile device cloud"* (Multimedia Systems 25, 577–589, 2019,
DOI 10.1007/s00530-017-0563-8). No equation here is attributed to the paper unless it is quoted
from the paper with its equation number.

**Status:** compared with the paper's text on 2026-12-29. The PDF is under copyright and is not in the
repository. Numbers in brackets, such as (15), are the paper's equation numbers. The formulas under
"Our formulation" are this system's own; they implement the paper's idea, not its exact equations.

| Paper | This system |
|---|---|
| Donee device: needs the work done, runs what cannot be offloaded | The laptop, with its trusted local worker |
| Cloudlet: collects device information, plans, sends modules, gathers results | The coordinator, on the same laptop |
| Donor device | Remote worker |
| Module `m`, dependency graph `G(M, e)` | Task: a tile, a row statistic, or the final assembly |
| Reputation `Ω_k` | `rep` |
| Associativity time `λ_k`: how long a device stays in range | Not predicted. **Our `λ` is something else: a failure rate** |

## Paper's problem statement

A phone has an application that is too heavy for it. Nearby devices are idle, but differ in speed,
link, battery and dependability, and the fast ones are not always the dependable ones. The paper asks
which device should run each part, so that the application finishes early **and** the parts are run
by devices with a good record, while no device is drained.

**System model (its Section 3.1).** Three tiers: the donee, a cloudlet that acts as broker, and the
donors, all connected through Wi-Fi access points. The application is split into modules with
dependencies; Algorithm 1 finds each module's parents and the leaf modules. Modules whose inputs are
ready can run in parallel on different donors.

**Assumptions we noted**

- Module sizes, device speeds, bandwidths and energy rates are known when the plan is made.
- Initial reputations are chosen at random, and the time a device stays in range comes from an
  earlier method that uses mobility history.
- A failed module is given to another donor. Wrong results are not discussed.

**Its evaluation (Section 4).** An Android application on real devices with a laptop as cloudlet,
computing prime numbers up to 300,000; 4 to 12 modules, 12 devices, 20 repetitions, `α = 0.6`. It is
compared with round robin (OMDC), work stealing (Honeybee) and random assignment.

## Paper's objective and constraints

`y_{m,k} = 1` if module `m` runs on device `k`; `k = 0` is the donee.

**Time.** A module's time on a device is sending + computing + returning the result (3)–(6). Its
completion also waits for its parents (7). The application is finished when its last leaf module is
(8): `T(r)`. The time on the donee alone is `T(l)` (2).

**Speedup factor (9):** `T(f) = 1 − T(r) / T(l)`, the share of time saved. With our speed-up
`S = T(l) / T(r)` this is `1 − 1/S`.

**Reputation (10), (11):** after each application,
`Ω_k ← δ · Ω_k + (1 − δ) · (modules completed by k / modules executed by k)`, with `δ` in [0, 1].
The total is `Ω_t = Σ Ω_k · y_{m,k}`. The paper writes this sum over devices only; we read it as
running over all assignments.

**Energy (12)–(14):** each of the three times is multiplied by the device's rate for that activity.

**Objective (15):** maximize `Z = α · T(f) + (1 − α) · Ω_t`.

| Constraint | Meaning | Here |
|---|---|---|
| (16) | Every module runs on exactly one device | MILP: yes. Online: replicas are allowed |
| (17) `T(r) < T(l)` | Offloading must beat the donee alone | Not enforced; the local worker competes as one more device |
| (18) | Signal strength above a threshold (−80 dB in its tests) | Not read; measured round-trip time and bandwidth enter the time instead |
| (19) | Energy left after a module stays above a threshold `Ψ` (20 % in its tests) | Battery floor of 20 % before each assignment, and a budget per job |
| (20) | The module finishes while the device is still in range | Not predicted; heartbeats and retries react instead |
| (21) | Modules that cannot be offloaded run on the donee | The final assembly runs on the coordinator |

## Our formulation

### Reliability model (Phase 7, `mdc/coordinator/reputation.py`)

- Beta reputation per donor device: `s, f` start at the priors (1, 1); every event multiplies
  both by `decay` (0.98); a success adds 1 to `s`, a failure of kind k adds `weight_k` to `f`
  (timeout 1, disconnect 1, error 1, wrong result 5); `rep = s / (s + f)`.
- Failure rate λ: per finished attempt, EWMAs of `p` (failed: 0/1) and `T` (predicted duration);
  `λ = −ln(1 − p) / T` with `p ≤ 0.999`, `T ≥ 50 ms`, `λ ≥ 1e-6`; the configured default until a
  device has 3 attempts.
- Task reliability: `R(task, d) = rep(d) · e^(−λ(d) · predicted_s(task, d))`; 0 below the battery
  floor (unless charging); 0.9999 for the trusted local worker.

### Energy (Phase 8, `mdc/coordinator/energy.py`)

`E(chunk, d) = p_compute(d) · compute_s + p_tx(d) · transfer_s`. A donor running on battery has a
per-job budget `capacity_j · pct/100 · max_job_energy_pct/100`, fixed at first sight. A live
ledger (spent + committed) is checked before every assignment. Charging devices and the trusted
local worker have no limit.

### Online cost: the `tesar` policy (Phase 9, `mdc/coordinator/policies/tesar.py`)

For each ready task `t` and each allowed, free, affordable device `d` with its adaptive chunk of
`n` tiles:

```
T_loc     = compute time of t on the local device (no transfer)
Ts        = predicted_s(chunk, d) = queue_wait + rtt + bytes/bw + compute
Rd        = R(chunk, d)
speed     = (Ts / n) / T_loc                       # inverse speedup per tile
rel       = −ln(max(Rd, 1e-6)) / n                 # unreliability per tile
cost(t,d) = α · speed + (1 − α) · κ · rel
```

The chunk goes to `argmin_d cost` (ties: worker id). `α = 1` behaves like `fastest`, `α = 0` like
`most_reliable`. `κ` (default 10) brings the two terms to a comparable scale.

**Why `−ln R`.** A job succeeds if all its partitions succeed: `Π R_i`. Maximizing a product is
minimizing `Σ −ln R_i`, which adds up across tasks exactly like time does. That is what lets one
weighted sum combine both criteria, and it keeps the MILP below linear.

**Replication.** If the primary's `R < reliability_target` (0.9) and it is not the trusted local
worker, the same chunk is also sent to the next cheapest affordable devices until
`1 − Π(1 − R_i) ≥ target` or `max_replicas` (2) extra copies. The first verified result wins and
the other copies are cancelled.

### Offline optimum: the MILP (Phase 9, `mdc/coordinator/policies/milp_offline.py`)

From a run's `snapshot.json` (stage-1 tiles, chunk size 1, ACTIVE donors above the battery floor):

```
variables  x[t,d] ∈ {0,1},  M ≥ 0
Σ_d x[t,d] = 1                          ∀ t
Σ_t x[t,d] · c[t,d] ≤ M · slots[d]      ∀ d
Σ_t x[t,d] · e[t,d] ≤ budget[d]         ∀ d with a finite budget
minimize  α · M / M_ref + (1 − α) · κ · Σ_{t,d} x[t,d] · (−ln R[t,d]) / N
```

`c[t,d] = rtt + bytes/bw + compute`, `e[t,d]` from the energy model, `R[t,d]` as above,
`M_ref` = local time of all tasks, `N` = number of tasks. Solved with pulp + HiGHS. The CLI prints
the greedy (TESAR rule simulated on the same predictions) and the optimal objective, and the gap
between them.

**Unit of the speed term.** `M / M_ref` compares the makespan with the local time of *all* tasks,
while the online cost compares each tile's time with *one* tile's local time. For a comparison in
the same unit, `--speed-ref per_task` divides by `M_ref / N` instead. Experiment E7 reports both.
This is our own choice and is not taken from the paper.

## Matches

- **One weighted sum with α.** α = 1 looks only at speed, α = 0 only at reliability, in both.
- **The speed term of our MILP is the paper's.** `M / M_ref` is `T(r) / T(l)`, so minimizing
  `α · M / M_ref` is the same as maximizing `α · T(f)`. This holds for the image tiles the MILP
  covers.
- **Reputation from past results.** Successes raise it, failures lower it, and old results fade.
- **Energy.** Computing and transfer time multiplied by a power per device, and a 20 % battery floor.
- **An exact MILP.** The paper solves one with the NEOS service; ours uses PuLP and HiGHS.

## Differences and why

- **The reliability term.** The paper adds up reputations, `Σ Ω_k`. We add up `−ln R`, which stands for
  the chance that *all* parts succeed, and `R` also falls with the predicted duration. With a plain
  sum, one very unreliable device can be balanced by several good ones; with `−ln R` it weighs
  heavily. In our comparison this made no measurable difference, see "The two formulas compared".
- **Scale.** `T(f)` is at most 1, while `Ω_t` grows with the number of modules, and the paper gives no
  normalization. We divide by the number of tiles and use `κ`. An α from the paper and an α here
  are therefore **not the same setting**.
- **When reputation changes.** The paper updates it when an application ends; we update it after
  every attempt, and new devices start at 0.5 instead of a random value.
- **Dependencies.** The paper handles general graphs and lets a child start before its parent has
  finished. Our graph has fixed stages, and a task starts when its inputs are complete.
- **Online greedy vs offline MILP.** A live coordinator must decide within milliseconds as tasks
  become ready and workers come and go. A small MILP is solved quickly, but its plan is out of date
  as soon as a device slows down, fails or leaves, and it gets slower as tasks and devices grow. `tesar` decides one chunk at a time with the current predictions (including the
  queue built in this round). The MILP is solved offline on a snapshot to measure how far the
  greedy rule is from the optimum on the same predictions. The paper describes no such online rule: it
  solves the MILP, and notes that solving it in real time becomes intractable as modules and devices
  grow.
- **Failure rate and per-attempt measurement.** `rep` and λ are learned online from what the
  coordinator observes (accepted results, timeouts on its own clock, lost connections, wrong
  results), per enrolled device, persisting across reconnects within a run.
- **Form of λ.** A Poisson failure process with rate λ fails an attempt of length T with
  probability `1 − e^(−λT)`; inverting the observed failure fraction gives `λ = −ln(1 − p)/T`.
  A naive `failures / busy_time` turns λ into "failures per attempt" for sub-second tasks, which
  makes `e^(−λT)` nearly independent of T (see DECISIONS.md, Phase 7).
- **Network-aware prediction.** `Ts` includes the measured RTT, bandwidth and compression ratio
  (Phase 6) and the device's queue, not only compute time, because on Wi-Fi the transfer of a
  tile can cost as much as computing it.
- **Chunking.** Tiles are grouped into adaptive chunks per device (Phase 6) to amortize RTT. The
  cost is divided by `n` so devices offered different chunk sizes are compared per tile.
- **Replication.** Extra copies on other devices when one donor's reliability is too low. This
  is this system's extension; the MILP models single assignment only.
- **Verification.** Besides transport integrity (SHA-256 of every payload), sampled results are
  re-executed on the trusted local worker (Phase 10: probation for new devices, then a
  probability that grows as reputation falls). A wrong result is a heavy reputation failure
  (`wrong_result`, weight 5) and a strike; two strikes quarantine the device and its unverified
  results are recomputed. The reputation the cost function uses is therefore backed by
  re-execution, not only by timeouts and disconnects.
- **Energy measured, not only modelled.** Budgets use the model, but each accepted attempt is
  charged from the battery current the worker reports when available (Phase 8).

## The two formulas compared

`experiments/paper_formula.py` gives both formulas the same 25 saved jobs of E7 (first 24 tiles, donor
devices only, same predictions) and judges the plans by the failure rates we *configured* for the
emulated devices: the chance that every tile succeeds at the first attempt. Using either formula's own
score would favour that formula.

**At equal speed they are equally good.** For each job we took the best plan each formula finds, over a
wide range of α, that reaches a given speed-up. Reputations equal to the true success rates:

| Speed-up at least | Paper, exact | Ours, exact | Ours, live rule |
|---|---|---|---|
| 2 | 99.8 % | 100.0 % | 100.0 % |
| 3 | 95.4 % | 95.5 % | 95.6 % |
| 4 (22 jobs) | 76.4 % | 76.6 % | 76.7 % |

With reputations learned in only one short job, the exact plans did not differ measurably either; the
live rule was 6.5 points [0.4, 12.7] behind the paper's at a speed-up of 3.

**At the default settings they choose different points.** With known reputations, the paper's formula at
its α = 0.6 reached a speed-up of 5.7 and 99.8 %; our live rule at α = 0.5 reached 6.9 and 55 %. Our
default leans towards speed and leaves the rest to replicas and retries, which this comparison does not
include.

**Limits.** Speeds are predictions, crashes are approximated by a constant rate, one device group, no
dependencies, and the paper's limits (18) and (20) are left out. All values, with intervals:
[`results/paper_formula/summary.csv`](results/paper_formula/summary.csv).

## Answered by the paper

- *Does it normalize the two terms as we do?* No, see "Scale" above. It uses `α = 0.6`; our default is
  0.5. Because the scales differ, this alone is no reason to change `α` or `κ`.
- *Is its energy rule per task, per job, or a range?* As written, (19) is checked for each module: a
  lower limit on what is left in the battery. Our budget per job is an addition.
- *Does it consider replicas?* No, (16) allows one device per module.
- *What does its trade-off look like?* Completion time was worst at `α = 0`, best at `α = 0.6`, and rose
  again above that, because fast but unreliable devices caused rescheduling. In our E2 we could not
  show an effect of α on speed.

## Open questions

- Would a lower default α make real jobs safer without costing much time, now that replicas and
  retries already repair failures? The comparison above suggests testing it.
- Is there a best α between 0 and 1 in our system too? E2 used five runs per point on one laptop; a
  repeat with real devices is needed.
- How large is the greedy-vs-optimal gap on real snapshots across α? Experiment E7
  measures it (`docs/results/README.md`).
