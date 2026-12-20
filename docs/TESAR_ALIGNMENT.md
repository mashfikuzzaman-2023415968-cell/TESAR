# TESAR alignment

How this system relates to Saha et al., *"Tradeoff between execution speedup and reliability for
compute-intensive code offloading in mobile device cloud"* (Multimedia Systems 25, 2019). No
equation here is attributed to the paper unless it is quoted from the paper with its equation
number. Sections marked *to fill in* are completed in Phase 9 (from `docs/paper/saha2019_tesar.pdf`
if present, otherwise by hand).

## Paper's problem statement (to fill in)

## Paper's objective and constraints (to fill in, with equation numbers)

## Our formulation

Reliability model (Phase 7, `mdc/coordinator/reputation.py`). This is the system's own
formulation; it implements the paper's idea of donor reputation but is not copied from it.

- Beta reputation per donor device: `s, f` start at the priors (1, 1); every event multiplies
  both by `decay` (0.98); a success adds 1 to `s`, a failure of kind k adds `weight_k` to `f`
  (timeout 1, disconnect 1, error 1, wrong result 5); `rep = s / (s + f)`.
- Failure rate λ: per finished attempt, EWMAs of `p` (failed: 0/1) and `T` (predicted duration);
  `λ = −ln(1 − p) / T` with `p ≤ 0.999`, `T ≥ 50 ms`, `λ ≥ 1e-6`; the configured default until a
  device has 3 attempts.
- Task reliability: `R(task, d) = rep(d) · e^(−λ(d) · predicted_s(task, d))`; 0 below the battery
  floor (unless charging); 0.9999 for the trusted local worker.

The cost function and MILP are added here in Phase 9.

## Matches (to fill in)

## Differences and why

- **Measured, not assumed, reputation.** `rep` and λ are learned online from what the
  coordinator observes (accepted results, timeouts on its own clock, lost connections, wrong
  results), per enrolled device, persisting across reconnects within a run.
- **Form of λ.** A Poisson failure process with rate λ fails an attempt of length T with
  probability `1 − e^(−λT)`; inverting the observed failure fraction gives `λ = −ln(1 − p)/T`.
  A naive `failures / busy_time` turns λ into "failures per attempt" for sub-second tasks, which
  makes `e^(−λT)` nearly independent of T (see DECISIONS.md, Phase 7).

Online greedy versus offline MILP, network-aware prediction, chunking and verification are
described here in Phase 9.

## Open questions (to fill in)
