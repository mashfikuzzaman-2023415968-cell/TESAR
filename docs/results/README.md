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
- **TESAR is much faster with devices it knows** (E9, added later): about a third on the unreliable cluster.
- **Checking everything from a device after its first lie** (added later): jobs after a restart with two
  cheaters went from 58 % to 78 % correct, for the same number of checks. See "One lie, recheck everything".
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
- These numbers are from before the recheck after a first lie; the comparison is further down.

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

## E8: when are backup copies worth it?

A follow-up to E1, on 29 December 2026: 340 runs, none failed, on another laptop (Dell G15, 16 threads,
Ubuntu 25.04), so its times cannot be compared with those above. 10 runs per point in step 1. Policy
`tesar`; today's default is a target of 0.9 and at most 2 copies.

**The rule, written before the full runs:** change the default only if, run by run, (1) jobs on the
unreliable cluster are faster and the interval excludes 0, (2) jobs are not clearly slower without or
with 20 % drops, and (3) not clearly fewer outputs are correct with two cheaters.

**Step 1: copying less often** (mean job time in seconds, at most 2 copies)

| `reliability_target` | Unreliable cluster | Reliable devices | 20 % drops | Correct with two cheaters |
|---|---|---|---|---|
| 0.9 (default) | 7.79 [6.23, 9.35] | 0.85 [0.78, 0.93] | **1.61** [0.68, 2.54] | 3 of 10 |
| 0.7 | 6.78 [6.11, 7.45] | 0.73 [0.64, 0.82] | 3.88 [3.23, 4.53] | 1 of 10 |
| 0.45 (no copies were sent) | **5.70** [4.73, 6.67] | **0.51** [0.49, 0.52] | 4.82 [3.64, 6.01] | 3 of 10 |
| 0.01 (practically never) | 5.75 [5.07, 6.43] | 0.51 [0.49, 0.54] | 3.89 [2.98, 4.81] | 2 of 10 |

- Without copies, jobs were 2.1 s faster on the unreliable cluster [1.0, 3.1], but with 20 % drops they
  took 3.2 s longer [1.9, 4.5], about three times as long. A lost task costs a timeout of at least 3 s;
  a copy hides it.
- So replication is an insurance: it costs a little when devices behave and saves much when many tasks
  get lost. **Condition 2 fails, the target stays at 0.9.**

**Step 2: at most one copy instead of two** (target 0.9; 20 new runs per point, 10 with cheaters)

| Scenario | 1 copy | 2 copies (default) | Difference, run by run |
|---|---|---|---|
| Unreliable cluster | 5.72 s | 6.10 s | −0.38 [−1.12, 0.35] |
| Reliable devices | 0.76 s | 0.85 s | −0.09 [−0.16, −0.02] |
| 20 % drops | 2.16 s | 2.58 s | −0.42 [−1.09, 0.26] |
| Correct with two cheaters | 4 of 10 | 2 of 10 | too few runs to tell |

- One copy was tried because step 1 hinted at it (−1.82 s [−3.67, 0.02]). With new runs most of that
  gain disappeared. No harm was found, but **condition 1 fails, so the default stays at 2.**
- The default itself took 7.8 s in step 1 and 6.1 s in step 2: ten runs are not many here.
- All 280 outputs without cheaters were correct at every setting.
- The runs with cheaters were repeated after the recheck was added: the default gave 7 and 5 correct jobs of 10
  in the two steps, one copy 3 of 10. The decision stays the same.

## The paper's formula against ours

At equal speed both formulas chose equally reliable plans. Table, method and limits:
[`../TESAR_ALIGNMENT.md`](../TESAR_ALIGNMENT.md), section "The two formulas compared"; all values:
[`paper_formula/summary.csv`](paper_formula/summary.csv).

## E9: known devices

29 December 2026, a laptop with 16 threads, 102 jobs, all correct. Means over 9 jobs; the last column is
the difference within the same round. How it was measured: [`../EXPERIMENTS.md`](../EXPERIMENTS.md).

| Cluster | Variant | Makespan (s) | Copies | `restarted` minus this (s) |
|---|---|---|---|---|
| Unreliable | `known` | 3.81 [3.21, 4.40] | 11 | 0.04 [−0.98, 1.06] |
| | **`restarted`** | 3.85 [3.25, 4.44] | 13 | |
| | `forgotten` | 5.75 [4.38, 7.12] | 31 | **−1.90 [−3.27, −0.54]** |
| | `round_robin` | 4.23 [3.47, 4.98] | 0 | −0.38 [−0.73, −0.03] |
| | `fastest` | 4.33 [3.62, 5.03] | 0 | −0.48 [−0.89, −0.07] |
| Reliable | `known` | 2.76 [2.57, 2.95] | 1 | 0.70 [0.47, 0.94] |
| | **`restarted`** | 3.46 [3.30, 3.62] | 1 | |
| | `forgotten` | 4.38 [4.17, 4.58] | 31 | **−0.92 [−1.21, −0.62]** |
| | `round_robin` | 1.72 [1.68, 1.77] | 0 | 1.74 [1.58, 1.90] |
| | `fastest` | 2.77 [2.62, 2.91] | 0 | 0.69 [0.47, 0.92] |

- **Remembering devices makes TESAR about a third faster on the unreliable cluster and a fifth on the
  reliable one.** The gain is the copies it no longer sends. This is what the trust history does.
- **On the unreliable cluster TESAR was then also ahead of the simpler policies,** by about 0.4 s. That is
  a small margin: both intervals end close to zero. An earlier run of the same experiment without `restarted`
  gave 3.95 s for `known`, 4.79 s for `round_robin` and 5.08 s for `fastest`.
- **On reliable devices `round_robin` stays clearly faster.** There is nothing to be careful about.
- The new checks after a restart cost 0.7 s on the reliable cluster. That is the price for not trusting an old
  record blindly.

**Do cheaters profit?** 30 sequences of four coordinator runs, two cheaters among six devices, default checks:

| `trust.json` | Correct jobs after a restart | Checks per job | Copies per job |
|---|---|---|---|
| kept | 59 of 90 (66 %) [55, 75] | 27 | 3 |
| deleted | 45 of 90 (50 %) [40, 60] | 55 | 71 |

- **No, they lose.** Strikes add up over restarts, so a cheater is out for good after the second one. An earlier
  trial gave 64 and 43 of 90. No honest device was quarantined. Runs of one sequence are not
  independent, so the true intervals are wider.
- **One job in three was still wrong.** That is why the recheck below was added.

## One lie, recheck everything

29 December 2026, same laptop. Until then a device caught lying once kept its other unchecked results in the job;
only a second strike threw them away. Now the laptop checks all of them at the first strike, and everything the
device sends later. The same runs with the same seeds, before and after the change:

| Jobs after a restart, two cheaters (60 sequences) | Correct before | Correct after | Checks per job |
|---|---|---|---|
| `trust.json` kept | 105 of 180 (58 %) [51, 65] | **141 of 180 (78 %)** [72, 84] | 27 → 27 |
| `trust.json` deleted | 95 of 180 (53 %) [46, 60] | 124 of 180 (69 %) [62, 75] | 55 → 61 |

| E5 with 20 runs per point | 0 | 0.05 (default) | 0.2 | 0.5 | 1 |
|---|---|---|---|---|---|
| Correct before | 1 | 1 | 9 | 13 | 20 |
| Correct after | 1 | 3 | 13 | **20** | 20 |
| Mean job time (s) | 0.20 → 0.21 | 0.21 → 0.23 | 0.27 → 0.28 | 0.35 → 0.37 | 0.46 → 0.47 |

- **The recheck and the trust history help each other.** A strike is remembered, so after a restart everything
  from that device is checked from its first result on.
- **The very first meeting stays hard.** At the default rate only 3 of 20 E5 jobs were correct: many lies are never
  noticed, and then there is nothing to react to. Checking half of the results was enough here, 20 of 20
  (the interval reaches down to 84 %).
- No honest device was quarantined in any of the 960 jobs of the first table.
- An earlier trial, before the last corrections to the code, gave 149 and 114 of 180. So the gain over the old
  behaviour is clear, but how much the history itself adds is not (9 or 19 points); it does halve the checks.
- The change also corrected two faults: an honest device that returned a copy of only part of a chunk got a
  strike, and such a copy marked the whole chunk as confirmed.
- The E5 rows and E10 were measured just before the last corrections, which concern rare overlaps of two checks.
- Values: [`e5_recheck/`](e5_recheck), [`e9_known_devices/`](e9_known_devices).

## E10: what does certainty cost?

`verification.check_all`: the job ends only when the laptop has confirmed every result. 60 runs on 29 December 2026,
the job of E1, 10 runs per value, all outputs correct:

| Cluster | Laptop alone | Default checks | Every result checked | Unchecked results (default / all) |
|---|---|---|---|---|
| Reliable | 6.53 s | **4.54 s** | 6.64 s | 152 / 0 |
| Two cheaters | 6.45 s | **5.52 s** | 7.45 s | 137 / 0 |

- **Full certainty takes as long as working alone**, or a second longer with cheaters [0.8, 1.2], because the
  laptop repeats all the work. It is a mode for being sure, not for being fast. The gain in speed exists
  only as long as something is taken on trust, and the trust history is there to decide where.
- In 20 of 20 runs nothing was left unchecked.
- Also tried: letting proven devices confirm each other. It was not clearly faster (reliable cluster 7.35 s
  against 7.80 s, with cheaters 8.62 s against 8.14 s, 10 runs each) and a weaker promise, so it was dropped.
- Values: [`e10_check_all/`](e10_check_all).

## Limits of this run

- **The laptop got slower during the session.** The same local job took 16.3 s in E1 and 22.6 s in E2,
  with the same configuration; its pure compute time rose as well. We do not know the cause (heat
  or other programs are possible). Do not compare absolute times between experiments. Within one,
  every repetition visits all points, and speed-ups use the local run of the same repetition.
- Five runs per point leave wide intervals: "not shown" above does not mean "no effect".
- Every job starts with unknown devices at reputation 0.5, below the 0.9 target, so TESAR replicates
  a lot at first. Known devices were tested later, in E9.
- All limits listed in `../EXPERIMENTS.md` apply. Real phones come in Phase 14.

## Questions for the team

No default was changed because of these results. They suggested looking at:

1. `verification.base_prob`: 0.05 is cheap but weak if several workers may be malicious; 0.5 did well after the
   recheck was added.
2. Replication while devices are still unknown: a lower `reliability_target` or a better starting
   reputation might keep the protection at less cost. **Answered by E8:** a lower target does not; the
   default stays. **And by E9:** remembering devices does; hence the trust history.
