# TESAR-Live

**Reliability-aware compute offloading in a Mobile Device Cloud, over real sockets.**

A coordinator (laptop) splits a compute-intensive image job into tiles and offloads them to nearby
donor devices (Android phones via Termux, other laptops) over TLS-protected TCP connections that we
implement ourselves on the Python standard library. For every task it chooses where to run it by
trading **execution speed-up** against **reliability** (device reputation) while keeping each
device's **energy** use within limits — the idea of the TESAR framework:

> S. Saha, M. A. Habib, T. Adhikary, M. A. Razzaque, M. M. Rahman, "Tradeoff between execution
> speedup and reliability for compute-intensive code offloading in mobile device cloud,"
> *Multimedia Systems* 25, 577–589 (2019), DOI 10.1007/s00530-017-0563-8.

Workers may crash, leave Wi-Fi range, slow down, run out of battery or even return wrong results;
the system detects this, recovers and still produces a correct output.

## Team

| Member | Phases | Scope |
|---|---|---|
| Taeen | 0–7 | Skeleton and tooling, wire protocol and security, compute kernels, worker, coordinator, failure recovery, network estimation, reputation |
| Sara | 8–14 | Energy model, TESAR scheduling policies, result verification, dashboard, Android deployment, experiments, documentation |

## Lab requirements

| # | Requirement | How |
|---|---|---|
| R1 | Real sockets, no networking frameworks | stdlib `socket`/`ssl`/`asyncio` only; our own protocol, HTTP and WebSocket code |
| R2 | Real network, configurable IP/port | `--bind`/`--port` on the coordinator, `--coordinator HOST:PORT` on workers, UDP discovery |
| R3 | Several simultaneous clients | one asyncio event loop, per-connection tasks and write locks |
| R4 | Clear application protocol | length-prefixed `MDC1` frames, 13 message types, documented handshake |
| R5 | Reliability/control mechanisms | heartbeats, timeouts, retries, reconnects, integrity checks, verification, rate limits |
| R6 | Timestamped console logs | `NET` lines on the coordinator and every worker (`mdc/common/netlog.py`) |

Full evidence: `docs/REQUIREMENTS_COMPLIANCE.md` (Phase 14).

## Quick start

The system is built phase by phase; the laptop-only quick start is completed in Phase 14. For now:

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
python scripts/make_test_images.py
python scripts/phase_gate.py --phase "$(cat .phase)"
```

Enrolling devices (available from Phase 1; the join file is the phone's credential, keep it private):

```bash
python -m mdc.cli enroll --name phone-a        # writes ./phone-a.join (mode 0600)
python -m mdc.cli list-devices                 # never prints secrets
python -m mdc.cli show-fingerprint             # the pinned certificate fingerprint
python -m mdc.cli revoke --name phone-a        # its secret stops working at once
```

Compute commands (from Phase 2):

```bash
python -m mdc.cli reference --image data/images/test_512.png --out ref.png   # ground truth
python -m mdc.cli compare ref.png other.png    # "identical" or the number of differing pixels
python -m mdc.cli bench                        # this machine's ms per work unit
python -m mdc.cli reference --check-hash       # MATCH on every correct platform (phones too)
```

Running a job (from Phase 4). The default policy is `tesar` (Phase 9): it balances speed and
reliability per tile with `scheduler.alpha` (1 = speed only, like `fastest`; 0 = reliability
only, like `most_reliable`) and sends replicas when a device's reliability is below
`scheduler.reliability_target`. Other policies: `fastest` (Phase 6: network estimates and
adaptive chunking), `most_reliable`, `round_robin`, `local`. From Phase 7 `report.json` shows each
device's reputation (`rep_final`) and failure rate (`lambda_final`):

```bash
python -m mdc.cli enroll --name w1 --out w1.join
python -m mdc.cli enroll --name w2 --out w2.join
# terminal 1: the coordinator prints its LAN address and the exact worker command
python -m mdc.coordinator --headless --run-job --wait-workers 2 --set scheduler.policy=round_robin
# terminals 2 and 3 (or other machines on the same Wi-Fi):
python -m mdc.worker --join-file w1.join                            # finds the coordinator by beacon
python -m mdc.worker --join-file w2.join --coordinator 192.168.0.10:50010
python -m mdc.worker --join-file w1.join --diag                     # diagnostics, never secrets
```

Local cluster and failure injection (from Phase 5; emulated devices on one laptop):

```bash
python scripts/local_cluster.py configs/cluster_profiles/hetero_faulty6.yaml --seed 1
python scripts/chaos.py --events runs/latest/events.jsonl --stop slow-phone@3 --cont slow-phone@12 \
    --random-kills 1 --window 5-15 --seed 7
```

Energy (from Phase 8): every attempt's predicted energy is committed against the device's job
budget (`energy.max_job_energy_pct` of its battery, fixed when first seen; no limit while
charging); devices below `workers.min_battery_pct` (unless charging) or out of budget get no new
tasks (`ENERGY` console line). `report.json` shows per device `energy_pred_j`, `energy_meas_j`
(integrated from the battery current, when reported), `battery_start`/`battery_end` and
`budget_j`. Emulated batteries: `--battery mock --mock-battery-pct 15 [--mock-charging]`.

TESAR trade-off and its offline optimum (Phase 9): `attempt_sent` events carry each copy's
`purpose` and TESAR `cost`, `report.json` counts `replicas`, and the MILP (needs `pulp` +
`highspy`, both in `requirements.lock`) compares the greedy rule with the optimum on a run's
snapshot:

```bash
python -m mdc.coordinator --headless --run-job --wait-workers 2 --set scheduler.alpha=0.8
python -m mdc.coordinator.policies.milp_offline --snapshot runs/latest/snapshot.json --alpha 0.5
```

Verification (Phase 10): a new device's first 3 results and then a sample of the rest
(`verification.base_prob`, more often for low reputation) are re-executed on the trusted local
worker. A device caught twice returning wrong results is quarantined, and everything it
produced that was not yet confirmed is recomputed. Try it with one dishonest emulated worker:

```bash
python -m mdc.worker --join-file w1.join --lab-mode --malicious-prob 1.0   # VERIFY, STRIKE, QUARANTINED
python scripts/local_cluster.py configs/cluster_profiles/hetero_malicious6.yaml
```

`report.json` gains `verifications`, `verification_overhead_pct`, `tiebreaks`,
`free_replica_matches`, `repaired_tasks`, `quarantined` and `detection_latency_s`.

Live dashboard (Phase 11): the coordinator also serves a browser dashboard at
`http://127.0.0.1:8080/` (`--dashboard-port N`, off with `--headless` or
`dashboard.enabled: false`). Sign in with the admin token; the banner prints only the file it is
in (`<state_dir>/admin_token`, readable only by you), never the token. The dashboard shows a live
tile map coloured by device, the devices with their state, reputation, battery and energy, the
event stream, and the result with downloads; jobs start from **New job** (policy, α, image, blur
iterations, verification, adaptive chunks). Light and dark mode follow the system or the toggle.
It is our own HTTP/1.1 and WebSocket code (no web framework, R1) with token login, sessions,
CSRF and Origin/Host checks and a strict CSP (`docs/SECURITY_DESIGN.md`). Demo controls
(crash, leave, make malicious, slow down, drop) appear only in lab mode:

```bash
python -m mdc.coordinator --set security.lab_mode=true --set dashboard.demo_controls=true
python scripts/local_cluster.py configs/cluster_profiles/hetero_faulty6.yaml --extra-args=--allow-demo-control
```

Open the URL on the coordinator's own machine; a dashboard on a LAN address needs TLS (it refuses
to start otherwise). Screenshots of both themes: `docs/images/dashboard_light.png`, `docs/images/dashboard_dark.png`.

Phones (Phase 12): workers run on Android in Termux. `scripts/package_worker.sh` builds a
deterministic `dist/mdc-worker.zip` (worker code only, no secrets) and prints its SHA-256 and the
phone-side `curl` / `sha256sum -c` commands; join codes go to the phone only by QR
(`enroll --qr`) or USB, never over HTTP. Step-by-step guide, network troubleshooting (firewall,
client isolation, beacons, wrong interface, WSL) and the real-device checklist:
`docs/DEPLOYMENT_TERMUX.md`.

```bash
python -m mdc.coordinator --diag                 # certificate, addresses, ports, firewall hints, test beacon
python -m mdc.worker --diag --join-file phone-a.join --coordinator 192.168.0.10:50010
python -m mdc.cli calibrate-energy --runs runs/  # suggested energy constants from measured runs
```

Experiments (Phase 13): six experiments measure the policies, the α trade-off, failures, chunking,
verification and the distance to the MILP optimum, with 95 % confidence intervals. What they ask
and how to read them: `docs/EXPERIMENTS.md`; first results: `docs/results/README.md`.

```bash
python experiments/run_matrix.py configs/experiments/e1_baselines.yaml   # --dry-run lists the runs
python experiments/plots.py runs/e1_baselines                            # figures and summary.csv
```

Coordinator flags: `--bind HOST`, `--port N`, `--advertise HOST`, `--net-log quiet|normal|verbose`,
`--no-color`, `--log-level`, `--output-dir DIR`, `--exit-after-job`, `--wait-timeout-s S`,
`--dashboard-port N`, `--headless`, `--diag`. Results
go to `runs/latest/` (`output.png`, `reference.png`, `report.json`, `events.jsonl`,
`coordinator.log`, `coordinator-net.log`). Exit status: 0 correct output, 1 incorrect or failed
job, 2 configuration error.

## Development

- Specification: `TESAR_BUILD_SPEC.md` (single source of truth).
- Progress and gate results: `PROGRESS.md`; deviations: `DECISIONS.md`; field findings: `OBSERVATIONS.md`.
- Every phase ends with `python scripts/phase_gate.py --phase N` printing `PHASE N GATE: PASS`.

## Licence

MIT — see `LICENSE`.
