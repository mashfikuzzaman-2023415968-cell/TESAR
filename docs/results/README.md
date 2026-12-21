# Results of the first full run

21 December 2026, one laptop (8 threads, WSL2), 245 runs, none failed. What each experiment asks and
how to read its figures is in [`../EXPERIMENTS.md`](../EXPERIMENTS.md). Values are means; brackets
are 95 % confidence intervals over 5 runs (10 in E5). Each directory holds the figures and
`summary.csv`.

## In short

- **TESAR with its default settings was not the fastest policy.** On the unreliable cluster it took
  14.5 s; the three simpler offloading policies took 11.0 to 11.6 s. The likely cause is replication.
- **Replication cost time and did not clearly prevent failures.** It added 3.5 s [1.4, 5.6] to a job
  of about 14 s.
- **α moved the results less than expected.** Without replication, pure speed had 2 more failed
  attempts per job than pure reliability. No effect on speed-up could be shown.
- **TESAR handled growing failure rates much better than round robin**, but not measurably better
  than `fastest`.
- **The default verification rate does not protect against two cheaters in six workers.** Only 1 of
  10 jobs had a correct output. Checking every result gave 10 of 10.
- **Adaptive chunking worked as intended:** 4.5 times fewer messages, and half the job time at 80 ms
  of delay.

## E1: policies

| Policy | Makespan (s) | Measured speed-up | Failed attempts per job |
|---|---|---|---|
| `local` | 16.3 [13.9, 18.6] | 1 | 0 |
| `round_robin` | 11.0 [10.1, 11.8] | 1.49 [1.24, 1.73] | 7.8 [4.6, 11.0] |
| `fastest` | 11.3 [10.2, 12.4] | 1.45 [1.17, 1.72] | 3.8 [2.2, 5.4] |
| `most_reliable` | 11.6 [10.2, 13.0] | 1.41 [1.25, 1.56] | 2.0 [1.1, 2.9] |
| `tesar` | 14.5 [11.5, 17.6] | 1.14 [0.87, 1.42] | 2.2 [0.8, 3.6] |

![Makespan by policy](e1_baselines/e1_makespan_by_policy.png)
![Failed attempts by policy](e1_baselines/e1_failures_by_policy.png)

- Offloading beat local execution for three of the four policies, although all devices share one
  CPU: the emulated devices are separate processes and use cores that a single local worker leaves
  idle. This says nothing about the speed-up on real phones.
- `tesar` had few failures, like `most_reliable`, but no proven speed-up. It started 41 replicas per
  job. Run by run it was 3.5 s slower than `round_robin` [−0.1, 7.2], so with five runs this
  difference is likely but not certain.
- **Hypothesis:** half right. The reliability-aware policies had fewer failures than `round_robin`.
  `fastest` and `tesar` did not beat it on time.

## E2: the α trade-off

![Trade-off](e2_alpha_sweep/e2_tradeoff_curve.png)
![Pareto view](e2_alpha_sweep/e2_pareto.png)

- **Without replication** failed attempts rose from 3.0 (α = 0) to 5.0 (α = 1), a difference of 2.0
  [0.04, 4.0] run by run. The speed-up stayed between 1.5 and 1.7, and the difference between the two
  ends, 0.07 [−0.25, 0.38], cannot be told from zero.
- **With replication** α made no visible difference to either measure.
- **Replication itself** lowered the speed-up by 0.32 [0.13, 0.51]. The number of failed attempts did
  not clearly change (−0.6 [−2.8, 1.5]).
- In the Pareto figure the replicated points lie further right. Most of that is arithmetic: replicas
  add attempts to the denominator, so the same number of failures becomes a smaller share.
- **Hypothesis:** the expected direction appears for failures without replication, not for speed-up.
  A clear trade-off curve was not found in this setting.

The run-by-run comparisons in E1 and E2 were chosen after seeing the data; treat them as
indications.

## E3: growing failure rate

![Makespan](e3_failure_sweep/e3_makespan_vs_failures.png)
![Unused device time](e3_failure_sweep/e3_wasted_vs_failures.png)

| Drop probability | `round_robin` (s) | `fastest` (s) | `tesar` (s) |
|---|---|---|---|
| 0 | 0.98 [0.88, 1.08] | 1.96 [1.43, 2.49] | 2.52 [2.22, 2.81] |
| 0.1 | 6.70 [6.45, 6.95] | 5.63 [0.46, 10.80] | 2.70 [0.95, 4.45] |
| 0.2 | 11.27 [7.81, 14.74] | 5.90 [2.56, 9.23] | 4.96 [3.54, 6.38] |
| 0.3 | 14.25 [8.94, 19.55] | 5.94 [4.12, 7.76] | 4.97 [3.01, 6.92] |

- On a reliable cluster `tesar` was the slowest of the three: it pays for replicas nobody needs.
- From 10 % drops on it was clearly faster than `round_robin`. Its mean was also below that of
  `fastest`, but the intervals overlap.
- Each drop costs a timeout of at least 3 s, long compared with these jobs. That explains the
  steep rise and the wide intervals.
- All 60 outputs were correct: recovery worked at every failure rate.
- **Hypothesis:** confirmed against `round_robin`, open against `fastest`.

## E4: chunking

![Chunking](e4_chunking/e4_chunking.png)

- Adaptive chunks needed 68 to 69 messages, single tiles about 307.
- Without delay there was no measurable difference in time. At 80 ms adaptive chunks took 1.41 s
  [1.32, 1.49] and single tiles 2.96 s [2.84, 3.08].
- **Hypothesis:** confirmed.

## E5: malicious workers

![Verification](e5_malicious/e5_verification.png)

| `base_prob` | Correct jobs | Cheaters caught (of 20) | Overhead |
|---|---|---|---|
| 0 | 1 of 10 | 3 | 4.6 % |
| 0.05 (default) | 1 of 10 | 6 | 6.9 % |
| 0.2 | 2 of 10 | 9 | 10.4 % |
| 0.5 | 5 of 10 | 13 | 15.8 % |
| 1 | 10 of 10 | 18 | 24.0 % |

- One wrong tile makes a job incorrect, so sampling helps little until nearly everything is checked.
- The overhead is the share of compute time. Jobs also took longer: 1.1 s at 0 and 2.3 s at 1.
- **Detection did not get faster** with more checks; the mean time to quarantine rose. The likely
  reason is who gets caught: with few checks only the obvious cheater (30 % wrong), and with many
  also the one that falsifies 5 % and needs longer to collect two strikes. The figure cannot include
  cheaters that were never caught.
- With 10 of 10 correct, the interval still reaches down to 72 %.
- **Hypothesis:** right for correctness and overhead, wrong for detection speed.

## E7: greedy against the optimum

![Gap](e7_milp_small/e7_milp_gap.png)

Median distance of the greedy rule from the optimum (all 100 problems were solved to optimality):

| α | Per-task unit, job start | Per-task unit, learned | Spec formula, job start | Spec formula, learned |
|---|---|---|---|---|
| 0 | 0 % | 0 % | 0 % | 0 % |
| 0.25 | 18.5 % | 36.3 % | 385 % | 226 % |
| 0.5 | 39.7 % | 18.5 % | 316 % | 83 % |
| 0.75 | 26.0 % | 5.2 % | 63 % | 18 % |
| 1 | 1.6 % | 1.6 % | 1.6 % | 1.6 % |

- Greedy is optimal or nearly so at both ends and up to about 40 % (median) worse in between.
- Most of the very large gaps under the spec's formula come from its different unit for speed.
- **Hypothesis:** confirmed except for one point: at α = 0.25 learned reputations made the gap larger.
- This is a static comparison on predictions. It does not say that real jobs would be 40 % faster.

## Limits of this run

- **The laptop got slower during the session.** The same local job took 16.3 s in E1 and 22.6 s in E2,
  with the same configuration; its pure compute time rose as well. We do not know the cause (heat
  or other programs are possible). Do not compare absolute times between experiments. Within one,
  every repetition visits all points, and speed-ups use the local run of the same repetition.
- Five runs per point leave wide intervals: "not shown" above does not mean "no effect".
- Every job starts with unknown devices at reputation 0.5, below the 0.9 target, so TESAR replicates
  a lot at first. Longer jobs or known devices could look better for it. That was not tested.
- All limits listed in `../EXPERIMENTS.md` apply. Real phones come in Phase 14.

## Questions for the team

No default was changed because of these results. They suggest looking at:

1. `verification.base_prob`: 0.05 is cheap but weak if several workers may be malicious.
2. Replication while devices are still unknown: a lower `reliability_target` or a better starting
   reputation might keep the protection at less cost.
