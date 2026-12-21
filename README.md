# TESAR-Live

**Reliability-aware compute offloading in a mobile device cloud, over real sockets.**

A laptop (the *coordinator*) splits a heavy image job into tiles and sends them to nearby devices
(*workers*: Android phones through Termux, other laptops). Workers may crash, freeze, leave the
Wi-Fi, run low on battery or even return wrong results. The coordinator notices, gives the work to
someone else and still assembles the output.

All networking is our own code on the Python standard library: a binary protocol over TLS, UDP
discovery, and an HTTP and WebSocket server for the live dashboard.

![Dashboard, light theme](docs/images/dashboard_light.png)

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
**New job** and set blur iterations to 64. Ctrl+C stops each terminal.

## Research basis

> S. Saha, M. A. Habib, T. Adhikary, M. A. Razzaque, M. M. Rahman, "Tradeoff between execution
> speedup and reliability for compute-intensive code offloading in mobile device cloud,"
> *Multimedia Systems* 25, 577–589 (2019), DOI 10.1007/s00530-017-0563-8.

TESAR is about choosing *which* nearby device should run each piece of a program. The fastest device
may be one that often fails, so TESAR weighs speed-up against reliability, based on each device's
reputation, and keeps each device's energy use within limits. This project implements that idea as a
running system: a cost per tile with a slider α (1 = only speed, 0 = only reliability), a reputation
learned from what each device really does, an energy budget per device and job, and an exact offline
optimum to compare with. The formulas are our own; how they relate to the paper, and what is
still open, is in [docs/TESAR_ALIGNMENT.md](docs/TESAR_ALIGNMENT.md).

## Features

- **Scheduling:** five policies (`local`, `round_robin`, `fastest`, `most_reliable`, `tesar`),
  chunk sizes that adapt to each link, replicas for unreliable devices.
- **Failure recovery:** heartbeats, timeouts, retries, reconnects, a trusted local worker as the last
  resort.
- **Wrong results:** results are re-checked by sampling; a device caught twice is quarantined and
  its unverified work redone.
- **Energy:** a battery floor and an energy budget per device and job.
- **Security:** TLS with a pinned certificate, mutual authentication, enrollment by QR code or
  file, strict input checks, rate limits.
- **Visibility:** timestamped console lines on every machine, a live dashboard, a report per run.

What we measured, including what did not work as hoped, is in
[docs/results/README.md](docs/results/README.md).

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

The dashboard follows the system theme or its own switch:

![Dashboard, dark theme](docs/images/dashboard_dark.png)

## Architecture

```
                 ┌───────────────── coordinator (laptop) ─────────────────┐
 UDP beacon ◄────│ Beacon                                                 │
                 │ Server ─ one connection per worker ─► Failure detector  │
 workers ─TLS──► │   │                                                    │
 (phones,        │   ▼                                                    │
  laptops)       │ Scheduler ─ policy ─► Dispatcher ─► Verifier            │
                 │   │  network, reputation and energy estimates          │
                 │   ▼                                                    │
 browser ─HTTP─► │ Dashboard        Assembler ─► output.png, report.json  │
                 │ trusted local worker (own process, over loopback)      │
                 └────────────────────────────────────────────────────────┘
```

Details, state machines and one task's full journey: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Repository map

| Path | Content |
|---|---|
| `mdc/common/` | Protocol, TLS, authentication, validation, configuration, console log |
| `mdc/tasks/` | Image kernels and tiling |
| `mdc/worker/` | The worker; needs only Python and numpy |
| `mdc/coordinator/` | Server, scheduler, policies, failure detection, verification, estimates |
| `mdc/dashboard/` | HTTP and WebSocket server, web page |
| `scripts/` | Phase gate, checks, local cluster, fault injection, worker package |
| `experiments/`, `configs/experiments/` | Experiment runner, figures, definitions |
| `tests/` | Unit, property, integration, end-to-end, security and soak tests |
| `docs/` | See below |

## Tests, gate and experiments

```bash
pytest -m "not e2e and not soak and not perf"                             # the fast tests
pytest -m soak -s                                                         # 40 jobs with failing devices, about 1 min
python scripts/phase_gate.py --phase "$(cat .phase)"                      # everything CI runs
python experiments/run_matrix.py configs/experiments/e1_baselines.yaml    # --dry-run lists the runs
python experiments/plots.py runs/e1_baselines
```

## Documentation

| Read this | For |
|---|---|
| [USAGE](docs/USAGE.md) | Every command and option |
| [ARCHITECTURE](docs/ARCHITECTURE.md), [PROTOCOL](docs/PROTOCOL.md) | How it works |
| [SECURITY](SECURITY.md), [SECURITY_DESIGN](docs/SECURITY_DESIGN.md) | Protections and remaining risks |
| [EXPERIMENTS](docs/EXPERIMENTS.md), [results](docs/results/README.md) | Questions and measurements |
| [MANUAL_TEST_PLAN](docs/MANUAL_TEST_PLAN.md), [DEMO_SCRIPT](docs/DEMO_SCRIPT.md), [VIVA_NOTES](docs/VIVA_NOTES.md) | Final tests and presentation |
| [TESTING](docs/TESTING.md), [PROGRESS](PROGRESS.md), [DECISIONS](DECISIONS.md), [OBSERVATIONS](OBSERVATIONS.md) | How it was built and checked |
| [TESAR_BUILD_SPEC](TESAR_BUILD_SPEC.md) | The specification |

## Team

| Member | Phases | Built |
|---|---|---|
| Taeen | 0–7 | Tooling, protocol and security, compute kernels, worker, coordinator, failure recovery, network estimates, reputation |
| Sara | 8–14 | Energy model, TESAR policies and offline optimum, verification, dashboard, phone deployment, experiments, final documentation |

## AI assistance

*To be completed by the team according to the course's rules.*

## Licence

MIT, see [LICENSE](LICENSE).
