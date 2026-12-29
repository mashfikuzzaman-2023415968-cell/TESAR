# Experiments

How the system's claims are measured, how to repeat the measurements and how to read them.
The results of the first full run are in [`results/README.md`](results/README.md).

## Running

```bash
source .venv/bin/activate
python scripts/make_test_images.py                                       # once
python experiments/run_matrix.py configs/experiments/e1_baselines.yaml --dry-run
python experiments/run_matrix.py configs/experiments/e1_baselines.yaml
python experiments/plots.py runs/e1_baselines
```

- Results go to `runs/<name>/`: `results.csv` (one row per run), a directory per run with its
  `report.json`, `events.jsonl` and logs, then `summary.csv` and `figures/` from `plots.py`.
- Running the same command again **resumes**: finished runs are skipped, failed ones retried. If
  the experiment file was changed in between, the runner refuses to mix the two; move the old
  directory away or use `--runs-dir`.
- Nothing else heavy should run on the laptop meanwhile. Never run two experiments at once.
- A quick trial: `--repetitions 1 --set job.image_path=data/images/test_512.png --runs-dir /tmp/try`.
- The runtime measured on our laptop is at the top of each file in `configs/experiments/`.

### Experiment files

`matrix` is a cartesian product. A key is a configuration key, or `cluster.<flag>`, which becomes an
option of every remote worker (`cluster.drop-prob: [0.1]` → `--drop-prob 0.1`; lab-mode profiles
only). `local_baseline: true` adds one `policy=local` run per repetition.

### What one run is

A real coordinator process and real worker processes over TLS on loopback, with a fresh port and a
fresh temporary state directory, so no reputation carries over between runs. Coordinator and
cluster use the seed `42 + repetition`. Every point runs once before any point runs a second time,
so slow drift of the laptop is spread over all points.

## Statistics

- Points are means over the repetitions; bars are 95 % confidence intervals,
  `mean ± t(0.975, n−1) · s / √n`. A single run has no bar.
- The correct-output *rate* in E5 uses the Wilson interval. If all ten runs are correct, `s` is 0
  and the t interval would claim certainty; Wilson gives 72–100 %.
- A **failed** run produced no report. It is left out of the means, counted in `summary.csv`, and
  counts as incorrect in the rate. A run with wrong pixels is a finished run with
  `output_correct = False`.
- **Speed-up** is the makespan of the `policy=local` run of the same repetition divided by the
  run's makespan. The report's own `speedup` uses a prediction instead, which varied from 1.1 to
  2.0 s for one and the same job in our trials; it is used only where no local run exists, and the
  axis then says "estimated".

Two measures of wasted effort:

- `wasted_work_s` (spec 11.3) is compute time *reported* by workers for results that were not used.
  A dropped, crashed or cancelled attempt never reports any, so this is 0 in most runs.
- `unused_attempt_s` is added by the runner from `events.jsonl`: how long devices were held by
  attempts whose result was not used, including replicas that lost the race. It is wall time with
  queueing and transfer, not compute time. The figures use this one.

## The experiments

The hypotheses were written before the full runs.

### E1: Which policy finishes first? (`e1_baselines`)

Five policies on `hetero_faulty6`, which has three unreliable phones out of six devices.

- **Hypothesis:** `fastest` and `tesar` beat `round_robin`, which keeps feeding slow and faulty
  devices; `most_reliable` and `tesar` have fewer failed attempts than `fastest`. Offloading may not
  beat `local`, because all emulated devices share the laptop's CPU.
- **Figures:** `e1_makespan_by_policy` (lower is better) and `e1_failures_by_policy` (stacked by
  kind; the bar is the interval of the total).

### E2: What does α trade? (`e2_alpha_sweep`)

`tesar` with α from 0 (pure reliability) to 1 (pure speed), with and without replication. The local
worker may not compute here: it is the most reliable device by definition, so at α = 0 it would
simply take every tile and the experiment would not be about choosing donor devices.

- **Hypothesis:** a larger α gives a higher speed-up and more failed attempts. Replication hides part
  of the effect, because new devices start at reputation 0.5 and nearly every chunk gets copies.
- **Figures:** `e2_tradeoff_curve` (speed-up on the left axis, failed attempts on the right; the two
  axes have different units, so where the lines cross means nothing) and `e2_pareto` (up and to the
  right is better; a point is dominated if another one is better on both axes).

### E3: What happens as devices get less reliable? (`e3_failure_sweep`)

Every remote worker of `hetero5` silently drops a task with probability 0 to 0.3.

- **Hypothesis:** makespan and unused device time grow with the drop probability for every policy,
  and most slowly for `tesar`, which moves work to devices with a good record and replicates.
- **Figures:** `e3_makespan_vs_failures`, `e3_wasted_vs_failures`.

### E4: Do adaptive chunks pay? (`e4_chunking`)

Adaptive chunks against one tile per message on `hetero5`, whose devices have different bandwidths,
with 0, 20 or 80 ms of added delay. Policy `fastest`, remote workers only, so neither replicas nor
the undelayed local worker blur the comparison.

- **Hypothesis:** adaptive chunks need far fewer messages, and their time advantage grows with delay.
- **Figure:** `e4_chunking`.

### E5: What does verification buy, and cost? (`e5_malicious`)

`hetero_malicious6` has one worker that falsifies 30 % of its results and one that falsifies 5 %.
`verification.base_prob` goes from 0 to 1. At 0 there are still checks: every new device's first
three results, and a share that grows as reputation falls. Replication is off, because comparing
replicas is a second, free check that would mix with the one under study.

- **Hypothesis:** the share of correct outputs rises with `base_prob` and reaches 1 at full
  verification; the overhead rises too; detection gets faster.
- **Figure:** `e5_verification`. The numbers above the latency points say how many workers were
  caught; a latency from few detections means little, and workers never caught are not in it.

### E7: How far is greedy from the optimum? (`e7_milp_small`)

Ordinary small jobs run first. Then the first 24 tiles of each saved `snapshot.json` are solved
exactly (`milp_offline.py`, HiGHS) and compared with the greedy rule on the same predictions.

The online cost and the spec's MILP objective weight speed differently: the first measures time per
tile against one tile's local time, the second divides the makespan by the local time of *all*
tiles. Compared like that, the gap mostly measures the difference in units. The main result
therefore uses `--speed-ref per_task`, which divides the makespan by the *mean* local time of a
tile. The spec's version is shown beside it. This choice is ours, not the paper's.

Both are solved twice: with the reputations of the snapshot (job start, all devices equal at 0.5)
and with those learned by the end of the run.

- **Hypothesis:** the gap is 0 at α = 0, small at α = 1 and largest in between; it is much smaller in
  the per-task unit and with learned reputations.
- **Figure:** `e7_milp_gap` (box: quartiles, line: median). The two panels have different scales.
- **What remains is not only greedy's fault:** the greedy rule adds up queue-inclusive times, the
  MILP takes the largest device load. `gaps.csv` lists every instance.

### E8: When are backup copies worth it? (`e8_replication_*`, `e8_one_copy_*`)

E1 suggested that TESAR loses time on copies for devices it does not know yet. Step 1 varies
`scheduler.reliability_target` (0.9 to 0.01, where no copies are sent) and, on the unreliable cluster,
the number of copies. Step 2 compares one copy with two at the default target. Both run in three
scenarios: `_faulty` (the cluster of E1), `_drops` (reliable devices, then 20 % silent drops) and
`_malicious` (two cheaters). The rule for changing the default was written before the full runs and is
in the results. There is no figure, only `summary.csv`.

- **Hypothesis:** fewer copies are faster when little is lost and slower when much is lost.
- **Runtime:** 340 runs, about 27 min on a 16-thread laptop.

### E9: Does it help to know the devices? (`experiments/known_devices.py`)

In all other experiments every job starts a new coordinator, so every device is unknown. Here one
coordinator runs many jobs with the same workers. After two warm-up jobs, five variants take turns:
`known` (TESAR with all it has learned), `restarted` (as after a restart with the trust history: the
reputations are kept, the first results are checked again), `forgotten` (reputations wiped), `round_robin`
and `fastest`. Three sessions of three rounds on `hetero5` and `hetero_faulty6`, with the job of E1. Differences
are taken within a round.

- **Hypothesis:** `known` and `restarted` send fewer copies than `forgotten` and finish earlier.
  `round_robin` stays ahead on reliable devices.
- **Runtime:** 102 jobs, about 8 min on a 16-thread laptop.

`--restarts 30` asks a second question. A known device is checked less often, so does the history help
cheaters? 30 sequences of four real coordinator runs with two cheaters, with `trust.json` kept or
deleted between them (240 jobs, about 2 min).

- **Hypothesis:** none was fixed before; it could go either way.

After the recheck at the first strike was added, this part was repeated with `--restarts 60` before and after the
change, and E5 with `--repetitions 20`.

One worker of `hetero_faulty6` crashes for good during the warm-up, so the compared jobs run with five
remote devices, two of them unreliable.

### E10: What does certainty cost? (`e10_check_all_cheaters`, `e10_check_all_honest`)

The job of E1 with default checks, with `verification.check_all`, and on the laptop alone, once with two
cheaters and once with reliable devices only. There is no figure, only the summaries.

- **Hypothesis:** every output is correct and nothing stays unchecked; the job is not faster than the laptop
  alone, because the laptop repeats all the work.
- **Runtime:** 60 runs, about 8 min on a 16-thread laptop.

### The paper's formula against ours (`experiments/paper_formula.py`)

After E7, `python experiments/paper_formula.py runs/e7_milp_small` lets both formulas plan the same
saved jobs and judges the plans by the configured failure rates (about 35 s). Method and result:
[`TESAR_ALIGNMENT.md`](TESAR_ALIGNMENT.md).

There is no E6 in the specification.

## Threats to validity

- **One laptop, not a device cloud.** All emulated devices share one CPU (8 logical cores), one
  memory bus and one loopback interface. Workers slow each other down, and absolute speed-ups do
  not carry over to real devices. Compare points within one figure.
- **Emulated slowness.** `--slowdown` stretches computing time by sleeping. A real slow phone also
  has less memory, throttles when hot and is put to sleep by its system.
- **App-level network shaping.** Delay and bandwidth limits are applied by the worker program, and
  only to what it sends. There is no radio loss, interference, contention or roaming.
- **Artificial faults.** Drops are independent coin flips. Real failures come in bursts and hit
  several devices at once, which is harder for replication than what is tested here.
- **Energy constants are estimates.** Energy budgets use nominal power values and mock batteries.
  No experiment here makes a claim about energy.
- **Few repetitions.** Five runs (ten in E5) give wide intervals. Overlapping intervals mean "not
  shown to differ", not "equal". Many points are compared and no correction is applied.
- **Seeds do not fix everything.** They fix fault decisions per worker, but timing decides which
  worker gets which tile, so a run cannot be repeated exactly.
- **Short jobs.** Runs last seconds to tens of seconds. Except in E9, reputation starts from nothing
  each time, so results describe a new group of devices, not one with a long history.
