# TESAR alignment

How this system relates to Saha et al., *"Tradeoff between execution speedup and reliability for
compute-intensive code offloading in mobile device cloud"* (Multimedia Systems 25, 577–589, 2019,
DOI 10.1007/s00530-017-0563-8). No equation here is attributed to the paper unless it is quoted
from the paper with its equation number.

**Status (Phase 14):** `docs/paper/saha2019_tesar.pdf` is not in the repository, so the sections
marked *to fill in* were left for the team to complete by hand from the paper (spec 0.2). Every
formula below is this system's own. It implements the paper's published core idea as the spec
summarizes it: choose the donor device for each offloaded code partition by trading execution
speedup against reliability (reputation), while keeping device energy within a set range. There
is an exact MILP formulation and an online heuristic.

Vocabulary: the coordinator is the **offloader**; workers are **donor devices**; a tile or chunk
is an offloaded **code partition**; a policy decision is the **donor selection**; `rep` is the
donor's **reputation**; `R` is its **reliability** for a task; the per-job energy budget is the
**energy range** constraint.

## Paper's problem statement (to fill in)

*To fill in from the paper: the system model (offloader, donors, mobile device cloud), the
assumptions about tasks/code partitions and devices, and the problem as the paper states it.*

## Paper's objective and constraints (to fill in, with equation numbers)

*To fill in from the paper with its own symbols and equation numbers: the speedup term, the
reliability term, how they are weighted, the energy constraint and any other constraints. Then
compare each with "Our formulation" below and, where the spec allows, adjust the configurable
defaults (`scheduler.alpha`, `scheduler.kappa`, normalization) to match. Record each adjustment
in DECISIONS.md.*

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

These match the paper's core idea as the spec summarizes it (section 0.2). The paper's own
equations have not been compared yet; see "to fill in" above.

- **Donor selection trades execution speedup against reliability.** `speed` is a normalized
  inverse speedup (`Ts / T_loc`), `rel` comes from reputation, and α sets the trade-off.
- **Reputation drives reliability.** `R` is built from each donor's reputation.
- **Energy kept within a range.** No donor on battery is assigned more than its per-job budget,
  and devices below the battery floor get nothing. This holds in the online policy (live ledger)
  and in the MILP (budget constraint).
- **An exact MILP formulation alongside a fast heuristic.** `milp_offline` gives the optimum for
  small instances, and `tesar` is the online rule that runs every scheduling round.

## Differences and why

- **Online greedy vs offline MILP.** A live coordinator must decide within milliseconds as tasks
  become ready and workers come and go; an exact MILP per round is too slow and needs future
  knowledge. `tesar` decides one chunk at a time with the current predictions (including the
  queue built in this round). The MILP is solved offline on a snapshot to measure how far the
  greedy rule is from the optimum on the same predictions.
- **Measured, not assumed, reputation.** `rep` and λ are learned online from what the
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

## Open questions

- Does the paper normalize speedup and reliability the same way (`Ts/T_loc` and `−ln R`), and
  what are its weights? This decides whether `κ = 10` and `α = 0.5` should change (to fill in
  from the paper).
- Does the paper's energy constraint apply per task, per device over a job, or as a range
  (lower and upper bound)? We use an upper bound per device per job.
- Does the paper consider replication, or only single assignment? Our replication rule is an
  extension and may change the trade-off curve (experiment E2).
- How large is the greedy-vs-optimal gap on real snapshots across α? Experiment E7
  measures it (`docs/results/README.md`).
