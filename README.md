<div align="center">

# TESAR-Live

**Reliability-aware compute offloading in a mobile device cloud, over real sockets.**

**[Homepage](https://mashfikuzzaman-2023415968-cell.github.io/TESAR/)** · [Release v1.0.0](https://github.com/mashfikuzzaman-2023415968-cell/TESAR/releases/tag/v1.0.0)

[![gate](https://github.com/mashfikuzzaman-2023415968-cell/TESAR/actions/workflows/ci.yml/badge.svg)](https://github.com/mashfikuzzaman-2023415968-cell/TESAR/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12-3776AB?logo=python&logoColor=white)
![License](https://img.shields.io/badge/license-MIT-green)
![Tests](https://img.shields.io/badge/tests-2100%2B%20passing-brightgreen)
![Networking](https://img.shields.io/badge/networking-stdlib%20sockets%20only-informational)
![Security](https://img.shields.io/badge/TLS-pinned%20%2B%20mutual%20auth-blue)
![Worker](https://img.shields.io/badge/worker-stdlib%20%2B%20numpy-orange)

![Dashboard during a job: tiles coloured by the device that computed them, hatched tiles still running](docs/images/dashboard_running.png)

</div>

A laptop (the *coordinator*) splits a heavy job, an image filter or a matrix multiplication, into small
pieces and sends them to nearby devices (*workers*: Android phones through Termux, other laptops). Workers may crash, freeze, leave the
Wi-Fi, run low on battery or even return wrong results. The coordinator notices, gives the work to
someone else and still assembles the output, then checks it byte for byte against a local
reference.

All networking is our own code on the Python standard library: a binary protocol over TLS, UDP
discovery, and an HTTP and WebSocket server for the live dashboard.

---

## Contents

- [Why](#why)
- [How it works](#how-it-works)
- [Quick start (one laptop)](#quick-start-one-laptop)
- [Features](#features)
- [Screenshots](#screenshots)
- [Lab requirements](#lab-requirements)
- [Two laptops](#two-laptops) · [Phones](#phones)
- [What the consoles show](#what-the-consoles-show)
- [Tested on a real phone](#tested-on-a-real-phone)
- [Results](#results)
- [System architecture](#system-architecture) · [Repository map](#repository-map)
- [Tests, gate and experiments](#tests-gate-and-experiments)
- [Documentation](#documentation)
- [Roadmap](#roadmap)
- [Research basis](#research-basis) · [Team](#team) · [Contributing](#contributing) · [Licence](#licence)

## Why

Most people have one busy computer and several idle phones within reach. Using those phones as
extra compute sounds easy until four kinds of mess show up:

| Problem | What TESAR-Live does |
|---|---|
| **Uneven speed:** an old phone is several times slower than a new one | Measures each device's round-trip time, bandwidth and compute speed, and sizes the work it gets (adaptive chunks) |
| **Battery:** a phone at 12 % should not drain itself for you | A battery floor and an energy budget per device and job that every policy obeys |
| **They leave:** Wi-Fi drops, apps get killed | Heartbeats, timeouts, retries, reconnects, replicas and a trusted local worker as the last resort. A job never hangs. |
| **Some lie:** a buggy or malicious device returns plausible wrong results with valid checksums | Re-execution of sampled results, strikes, quarantine, and recomputation of everything the liar produced |

## How it works

1. **Split.** The image becomes a task graph: tiles, then per-row statistics, then the final
   assembly. A matrix product becomes blocks, then the final assembly.
2. **Estimate.** For every device the coordinator keeps a reputation learned from what the device
   really does, a failure rate λ, network estimates and an energy model. Together they predict, for
   each device and chunk of tiles, the finish time `T` and the chance of success
   `R = rep · e^(−λT)`.
3. **Decide.** The `tesar` policy gives each chunk to the device with the lowest cost per tile,
   `α · speed + (1 − α) · κ · (−ln R)`. α is the slider: 1 means only speed, 0 means only
   reliability. If even the best device is too risky, extra copies go to other devices until the
   combined reliability reaches a target.
4. **Verify.** Results from new devices, and a sample of the rest, are recomputed on the trusted
   local worker. A mismatch is a strike, and from then on everything from that device is
   checked, including what it already delivered; two strikes put the device in quarantine, and everything
   it produced that was not yet confirmed is recomputed, together with everything built on it.
5. **Assemble.** The output is compared byte for byte with a reference computed locally, and a
   `report.json` records every measurement.

The design in detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). How the formulas relate to the
paper: [docs/TESAR_ALIGNMENT.md](docs/TESAR_ALIGNMENT.md).

## Quick start (one laptop)

You need Python 3.11 or newer. Install once:

```bash
git clone https://github.com/mashfikuzzaman-2023415968-cell/TESAR.git && cd TESAR
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
```

Then run three commands. Start the third one in a **second terminal** (activate the environment
there too) once the second has printed its banner; it starts five emulated devices.

<!-- quick-start:begin -->
```bash
python scripts/make_test_images.py
python -m mdc.coordinator --run-job --wait-workers 5 --wait-timeout-s 120   # terminal 1
python scripts/local_cluster.py configs/cluster_profiles/hetero5.yaml       # terminal 2
```
<!-- quick-start:end -->

Terminal 1 shows the devices joining, tiles going out and results coming back, and ends with:

```
  Job job_248378309c6fe185 finished in 1.30 s (speedup 0.6916): output correct
```

This first job is tiny, so sending it away does not pay off yet (a speedup below 1). For one that
does, open the dashboard: its address and the file with the login token are in the banner. Choose
**New job** and set blur iterations to 64, or choose *Matrix multiplication*. Ctrl+C stops each terminal.

## Features

**Networking and security**
- Length-prefixed binary protocol (`MDC1`, 13 message types) over asyncio TCP, TLS 1.2+ with the
  coordinator's certificate **pinned** in every join code, and **mutual HMAC authentication**
- Enrollment per device by QR code or file, instant revocation, secret rotation
- Discovery by UDP broadcast and multicast, or a direct `--coordinator HOST:PORT`
- Strict input validation, size limits, decompression guards, rate limits per address

**Scheduling**
- Five policies: `local`, `round_robin`, `fastest`, `most_reliable` and **`tesar`**
- Chunk sizes that adapt to each device and link; replicas up to a reliability target
- An exact offline optimum (MILP, PuLP + HiGHS) to measure how far the online rule is from it

**Two kinds of work**
- An image filter (blur and edge detection), and **matrix multiplication** up to 2048 × 2048: each
  device computes blocks of the product. Both use the same scheduling, recovery and verification

**Failures and trust**
- Heartbeats (ACTIVE → SUSPECT → DEAD), timeouts per attempt, late results, retries, reconnects
- Result verification with probation, sampling, tie-breaks, strikes and permanent quarantine; one lie, and
  everything from that device is checked
- **Check every result:** a mode for jobs where a wrong answer is worse than a slow one
- **Trust history:** reputation, strikes and quarantine survive a restart, and the dashboard shows how each
  device earned or lost its trust
- Recomputation of a quarantined device's unconfirmed work and of everything derived from it
- Colluding devices that agree on the same wrong answer are caught together

**Energy**
- `E = p_compute · t_compute + p_tx · t_transfer`, a budget per device and job, a battery floor
- Energy measured from the phone's current and voltage, and a calibration command for real runs

**Live dashboard**
- Our own HTTP/1.1 and WebSocket server (RFC 6455), no web framework
- A tile map coloured by device, worker cards and table, live metrics, a filterable event log,
  the result with downloads; light and dark themes; keyboard accessible
- Token login, sessions, CSRF protection, Host and Origin checks, a strict Content Security Policy;
  works offline

**Engineering**
- More than 2,100 tests: unit, property and fuzz, security, integration, end to end with real processes,
  performance, and a soak test of 40 jobs with failing devices
- One gate script for formatting, lint, types, static security analysis, a forbidden-pattern
  scan, dependency audit, coverage thresholds per module and the tests; CI runs it on 3.11 and 3.12
- A reproducible worker package: deterministic zip with SHA-256, scanned for secrets

## Screenshots

**Catching liars.** `bad-phone` and `sneaky-phone` (profile `hetero_malicious6`) return wrong
results with valid checksums. Here every result was re-checked (`verification.base_prob=1.0`):
`bad-phone` was caught twice, quarantined, and its unconfirmed tiles were recomputed by others. The
output is still correct.

![A device quarantined for wrong results; the output is still correct](docs/images/dashboard_quarantine.png)

**Remembering who deserves trust.** After a restart the laptop still knows its devices. `bad-phone` got one
strike before the restart and the second one after it.

![Trust history: each device's reputation after every job, its results, strikes and a verdict](docs/images/dashboard_trust.png)

**Seen from outside.** Wireshark shows the TCP and TLS 1.3 handshakes and then only encrypted data. How to
try it: [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md#extra-is-it-really-encrypted-wireshark).

![Wireshark during a job: TCP handshake, TLS 1.3, then only Application Data](docs/images/wireshark_tls.png)

**Matrix multiplication.** The same scheduling for a job without a picture: 2048 × 2048, in 256 blocks,
shared by the laptop and three emulated devices.

![A matrix job: each square is one block of the product, coloured by the device that computed it](docs/images/dashboard_matrix.png)

**Light and dark.** The dashboard follows the system theme or its own switch.

| Light | Dark |
|---|---|
| ![Dashboard, light theme](docs/images/dashboard_light.png) | ![Dashboard, dark theme](docs/images/dashboard_dark.png) |

## Lab requirements

| # | Requirement | How |
|---|---|---|
| R1 | Real sockets, no networking frameworks | Standard library `socket`, `ssl`, `asyncio` only |
| R2 | Real network, configurable IP and port | `--bind`/`--port`, `--coordinator HOST:PORT`, UDP discovery |
| R3 | Several simultaneous clients | One event loop, one task and write lock per connection |
| R4 | Clear application protocol | Length-prefixed `MDC1` frames, 13 message types |
| R5 | Reliability mechanisms | Heartbeats, timeouts, retries, integrity checks, verification |
| R6 | Timestamped console logs | `NET` lines on the coordinator and every worker |

Code, tests and a one-minute demonstration for each:
[docs/REQUIREMENTS_COMPLIANCE.md](docs/REQUIREMENTS_COMPLIANCE.md).

## Two laptops

Both must be on the same Wi-Fi, with TCP port 50010 allowed through laptop A's firewall.

```bash
# laptop A (coordinator)
python -m mdc.cli enroll --name laptop-b          # writes laptop-b.join
python -m mdc.coordinator                         # the banner prints its address
```

Copy `laptop-b.join` to laptop B on a USB stick. It is B's password: never send it by chat or email.

```bash
# laptop B (worker): the repository, a virtual environment, and numpy
pip install -r requirements-worker.txt
chmod 600 laptop-b.join
python -m mdc.worker --join-file laptop-b.join                                   # finds A by itself
python -m mdc.worker --join-file laptop-b.join --coordinator 192.168.0.10:50010  # or give A's address
```

If they cannot connect, `python -m mdc.coordinator --diag` and `python -m mdc.worker --diag` say
why; the checklist is in [docs/DEPLOYMENT_TERMUX.md](docs/DEPLOYMENT_TERMUX.md), section 6. **WSL
users:** other machines cannot reach the default WSL network, so do the WSL step there first.

## Phones

Workers run on Android in Termux, without root. The guide covers installation, enrolling by QR code
and battery readings: [docs/DEPLOYMENT_TERMUX.md](docs/DEPLOYMENT_TERMUX.md).

Type the commands, or use the menu (`sh scripts/termux_menu.sh`): add the phone with a QR code once, then
connect with one tap on a home-screen button. Both start the same worker.

## What the consoles show

Coordinator (long lines shortened):

```
2026-12-21 14:14:10.461  NET  coord         →  fast-phone@127.0.0.1   TASK_ASSIGN   attempt=att_7382e380 tiles=4 bytes=68.1KB …
2026-12-21 14:14:10.512  NET  coord         ←  fast-phone@127.0.0.1   TASK_RESULT   attempt=att_7382e380 status=ok bytes=21.8KB …
2026-12-21 14:14:57.397  NET  coord         ↔  mid-phone@127.0.0.1    STATE         ACTIVE→SUSPECT reason=silent_3.1s
2026-12-21 14:15:00.497  NET  coord         ↔  mid-phone@127.0.0.1    STATE         SUSPECT→DEAD reason=silent_6.2s
```

Worker:

```
2026-12-21 14:14:10.286  NET  worker:fast-phone  ↔  127.0.0.1:50110        TLS           pin=ok version=TLSv1.3
2026-12-21 14:14:10.476  NET  worker:fast-phone  ←  127.0.0.1:50110        TASK_ASSIGN   attempt=att_7382e38099bcd4fc task=s1_r02_c00 …
2026-12-21 14:14:10.508  NET  worker:fast-phone  →  127.0.0.1:50110        TASK_RESULT   attempt=att_7382e38099bcd4fc status=ok …
```

## Tested on a real phone

Besides the automated tests, we work through a [manual test plan](docs/MANUAL_TEST_PLAN.md). On
28 December 2026 a Samsung Galaxy A14 (Android 15, Termux) worked for a Dell G15 laptop over home
Wi-Fi. **38 of the plan's 47 steps have passed, none is failing, and 9 are still open.**

![The first job shared with the phone: its tiles are orange, every output pixel is correct](docs/images/phone_job.png)

| What we did | What happened |
|---|---|
| Computed the pinned reference on the phone's ARM processor | The same hash as on the laptop, bit for bit |
| Shared 20 jobs with the phone, one of them cut off on purpose | Every output correct; no wrong result from the phone |
| Turned off the phone's Wi-Fi during a job | `SUSPECT` after 3.1 s of silence, `DEAD` after 6.1 s; the laptop redid its tiles, output correct |
| Turned the Wi-Fi on again | The phone reconnected by itself |
| Stopped and restarted the coordinator | The phone retried after 1.0, 2.1, 4.4 and 8.6 s and was back |
| Connected the phone together with five emulated devices | Six remote devices active at once, output correct |
| Ran jobs on battery, with the screen on and off | 18.5 J and 8.9 J per job: the screen costs more than the work |
| Revoked the phone while it was connected | Cut off in 1.9 s and refused when it came back |
| 29 December, a guest Wi-Fi at the university: enrolled by QR code from the phone menu, connected with the home-screen button | 152 of the 272 tasks of one job on the phone, output correct |

With the real phone, `tesar` was the fastest of three policies. Same job, three runs each, in mixed
order:

| Policy | Mean time | Range |
|---|---|---|
| **`tesar`** | **6.20 s** | 5.69–6.88 s |
| `local` (laptop alone) | 7.35 s | 7.30–7.42 s |
| `fastest` | 8.00 s | 6.19–10.09 s |

Three runs on unsteady home Wi-Fi are a first indication, not proof.

<details>
<summary>The phone's own console while it reconnects</summary>

![Termux on the phone: growing delays between attempts, then TLS pin=ok and WELCOME](docs/images/phone_reconnect.png)

</details>

| Part of the plan | Passed | Tested with |
|---|---|---|
| M2 Five clients at once | 4 of 4 | Phone and emulated devices |
| M3 Protocol walk-through | 3 of 3 | Emulated devices |
| M4 Reliability | 5 of 5 | Phone; one step with an emulated device |
| M5 Console logs | 3 of 3 | Phone and laptop |
| M6 Malicious worker | 3 of 3 | Emulated devices |
| M7 Dashboard in a real browser | 9 of 9 | Laptop |
| M8 Real phones | 7 of 8 | One phone; the walk out of range is open |
| M9 Security spot checks | 4 of 4 | Laptop |
| M1 Two laptops | 0 of 6 | Needs a second laptop |
| M10 Demo rehearsal | 0 of 2 | Before the demo |

The sessions also found two small layout faults in the dashboard, and that a second tap on the button
started a second worker; all are fixed. Matrix jobs have not run on a real phone yet. What surprised us is in
[OBSERVATIONS.md](OBSERVATIONS.md).

## Results

Eight experiments with emulated devices, 927 jobs, each experiment on a single laptop, means with 95 %
confidence intervals. As devices drop more results, `round_robin` slows from 1.0 s to 14.3 s while `tesar` stays near 5 s; every one of the 60
outputs was correct.

![E3: job time as the drop probability grows, one line per policy](docs/results/e3_failure_sweep/e3_makespan_vs_failures.png)

**Are backup copies worth it?** They cost a little when devices behave and save much when tasks get
lost, so they stay on. Mean job time, 10 runs each:

| | With copies (default) | Without |
|---|---|---|
| Reliable devices | 0.85 s | **0.51 s** |
| Unreliable cluster (E1) | 7.8 s | **5.7 s** |
| 20 % of tasks silently lost | **1.6 s** | 4.8 s |

**Does remembering devices help?** Yes. With devices it knows, TESAR sends few copies. Mean job time after a
restart (E9), 9 jobs each:

| | TESAR with trust history | TESAR without | `round_robin` | `fastest` |
|---|---|---|---|---|
| Unreliable cluster | **3.8 s** | 5.8 s | 4.2 s | 4.3 s |
| Reliable devices | 3.5 s | 4.4 s | **1.7 s** | 2.8 s |

**Does TESAR stop cheaters?** More often than not, and memory halves the checks it needs. Two of six devices cheat, 180 jobs after a restart for each
value:

| Correct jobs | With trust history | Without |
|---|---|---|
| A second lie needed before anything is redone | 58 % | 53 % |
| **One lie, everything is checked** (now) | **78 %** | 69 % |

Against cheaters it has never met, the default rate is weak: 3 of 20 jobs were correct, and 20 of 20 when half of the
results were checked. **Check every result** left nothing unchecked in 20 of 20 jobs, but took as long as the laptop
alone (6.6 s against 6.5 s; the default took 4.5 s). Certainty costs the whole speed-up (E10).

**Is our formula better than the paper's?** No, and not worse: on 25 saved jobs, with devices whose
track record is known, both chose equally reliable plans at equal speed. What this project adds is the running system: decisions during the job,
recovery and verification. Method and limits:
[docs/TESAR_ALIGNMENT.md](docs/TESAR_ALIGNMENT.md#the-two-formulas-compared).

What did not work as hoped is reported too: on a reliable cluster `tesar` is
slower than the simpler policies, and the default sampling rate does not stop two cheaters it has never met. All results and their honest
reading: [docs/results/README.md](docs/results/README.md); the design of the experiments:
[docs/EXPERIMENTS.md](docs/EXPERIMENTS.md).

## System architecture

![System architecture: phones and laptops talk to the coordinator over TLS; inside it, the scheduler assigns ready tiles, the dispatcher sends them, the verifier recomputes samples and the assembler checks the final image](docs/images/architecture.png)

The trusted local worker is a separate process that connects over loopback like any other worker.

Details, state machines and one task's full journey: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Repository map

| Path | Content |
|---|---|
| `mdc/common/` | Protocol, TLS, authentication, validation, configuration, console log |
| `mdc/tasks/` | Image kernels, matrix multiplication, tiling |
| `mdc/worker/` | The worker; needs only Python and numpy |
| `mdc/coordinator/` | Server, scheduler, policies, failure detection, verification, estimates |
| `mdc/dashboard/` | HTTP and WebSocket server, web page |
| `configs/` | Default configuration, cluster profiles, experiment definitions |
| `scripts/` | Phase gate, checks, local cluster, fault injection, worker package |
| `experiments/` | Experiment runner, figures, comparison with the paper's formula |
| `tests/` | Unit, property, integration, end-to-end, security and soak tests |
| `docs/` | See below |
| `site/` | The homepage (built static files), published by `.github/workflows/pages.yml` |

## Tests, gate and experiments

```bash
pytest -m "not e2e and not soak and not perf"                             # the fast tests
pytest -m soak -s                                                         # 40 jobs with failing devices, about 1 min
python scripts/phase_gate.py --phase "$(cat .phase)"                      # everything CI runs
python experiments/run_matrix.py configs/experiments/e1_baselines.yaml    # --dry-run lists the runs
python experiments/plots.py runs/e1_baselines
python experiments/paper_formula.py runs/e7_milp_small                    # the paper's formula against ours, after E7
python experiments/known_devices.py                                       # E9: known against unknown devices
```

## Documentation

| Read this | For |
|---|---|
| [USAGE](docs/USAGE.md) | Every command and option |
| [ARCHITECTURE](docs/ARCHITECTURE.md), [PROTOCOL](docs/PROTOCOL.md) | How it works |
| [SECURITY](SECURITY.md), [SECURITY_DESIGN](docs/SECURITY_DESIGN.md) | Protections and remaining risks |
| [DEPLOYMENT_TERMUX](docs/DEPLOYMENT_TERMUX.md) | Workers on Android phones, network troubleshooting |
| [EXPERIMENTS](docs/EXPERIMENTS.md), [results](docs/results/README.md) | Questions and measurements |
| [TESAR_ALIGNMENT](docs/TESAR_ALIGNMENT.md) | The scheduling model and the paper |
| [MANUAL_TEST_PLAN](docs/MANUAL_TEST_PLAN.md), [DEMO_SCRIPT](docs/DEMO_SCRIPT.md), [VIVA_NOTES](docs/VIVA_NOTES.md) | Final tests and presentation |
| [TESTING](docs/TESTING.md), [PROGRESS](PROGRESS.md), [DECISIONS](DECISIONS.md), [OBSERVATIONS](OBSERVATIONS.md) | How it was built and checked |
| [TESAR_BUILD_SPEC](TESAR_BUILD_SPEC.md) | The specification |

## Roadmap

- The open manual tests: two laptops, a second phone, walking out of range, and a matrix job on a phone
  ([docs/MANUAL_TEST_PLAN.md](docs/MANUAL_TEST_PLAN.md))
- Energy constants calibrated from longer battery measurements
- Better starting reputations for devices that were never seen before; simply sending fewer copies did not
  pass our test (E8), remembering known devices did (E9)
- A lower default α, tested in complete jobs
- Persistent job state, so a job survives a coordinator restart
- More task types behind a versioned interface
- A native Android worker app in place of Termux

## Research basis

> S. Saha, M. A. Habib, T. Adhikary, M. A. Razzaque, M. M. Rahman, "Tradeoff between execution
> speedup and reliability for compute-intensive code offloading in mobile device cloud,"
> *Multimedia Systems* 25, 577–589 (2019), DOI 10.1007/s00530-017-0563-8.

TESAR is about choosing *which* nearby device should run each piece of a program. The fastest device
may be one that often fails, so TESAR weighs speed-up against reliability, based on each device's
reputation, and keeps each device's energy use within limits. This project implements that idea as a
running system: a cost per tile with a slider α (1 = only speed, 0 = only reliability), a reputation
learned from what each device really does, an energy budget per device and job, and an exact offline
optimum to compare with. The formulas are our own; in our comparison they were as good as the paper's at
equal speed, not better. How they relate to the paper, and what is still open, is in [docs/TESAR_ALIGNMENT.md](docs/TESAR_ALIGNMENT.md).

## Team

| Member | Phases | Built |
|---|---|---|
| Taeen | 0–7 | Tooling, protocol and security, compute kernels, worker, coordinator, failure recovery, network estimates, reputation |
| Sara | 8–14 | Energy model, TESAR policies and offline optimum, verification, dashboard, phone deployment, experiments, final documentation |

## Contributing

How to set up, test and propose a change: [CONTRIBUTING.md](CONTRIBUTING.md). Security problems:
[SECURITY.md](SECURITY.md).

## Licence

MIT, see [LICENSE](LICENSE).
