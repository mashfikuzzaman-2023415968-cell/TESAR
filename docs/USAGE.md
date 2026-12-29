# Using TESAR-Live

Every command in one place. Start with the quick start in `README.md`; all commands need the
virtual environment (`source .venv/bin/activate`).

## Enrolling devices

The join file is the device's credential: keep it private.

```bash
python -m mdc.cli enroll --name phone-a        # writes ./phone-a.join (mode 0600)
python -m mdc.cli list-devices                 # never prints secrets
python -m mdc.cli show-fingerprint             # the pinned certificate fingerprint
python -m mdc.cli revoke --name phone-a        # its secret stops working at once
```

## Compute commands

```bash
python -m mdc.cli reference --image data/images/test_512.png --out ref.png   # ground truth
python -m mdc.cli compare ref.png other.png    # "identical" or the number of differing pixels
python -m mdc.cli bench                        # this machine's ms per work unit
python -m mdc.cli reference --check-hash       # MATCH on every correct platform (phones too)
```

## Running a job

The default policy is `tesar`. It balances speed and
reliability per tile with `scheduler.alpha` (1 = speed only, like `fastest`; 0 = reliability
only, like `most_reliable`) and sends replicas when a device's reliability is below
`scheduler.reliability_target`. Other policies: `fastest` (network estimates and
adaptive chunking), `most_reliable`, `round_robin`, `local`. `report.json` shows each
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

Multiply two matrices instead of filtering an image (`job.matrix_size`: a multiple of 128 up to 2048). The
numbers come from `experiment.seed`; the product is saved as `product.npy`:

```bash
python -m mdc.coordinator --headless --run-job --wait-workers 2 --set job.type=matrix --set job.matrix_size=1024
```

## Local cluster and failure injection

Emulated devices on one laptop:

```bash
python scripts/local_cluster.py configs/cluster_profiles/hetero_faulty6.yaml --seed 1
python scripts/chaos.py --events runs/latest/events.jsonl --stop slow-phone@3 --cont slow-phone@12 \
    --random-kills 1 --window 5-15 --seed 7
```

## Energy

Every attempt's predicted energy is committed against the device's job
budget (`energy.max_job_energy_pct` of its battery, fixed when first seen; no limit while
charging); devices below `workers.min_battery_pct` (unless charging) or out of budget get no new
tasks (`ENERGY` console line). `report.json` shows per device `energy_pred_j`, `energy_meas_j`
(integrated from the battery current, when reported), `battery_start`/`battery_end` and
`budget_j`. Emulated batteries: `--battery mock --mock-battery-pct 15 [--mock-charging]`.

## The trade-off and its offline optimum

`attempt_sent` events carry each copy's
`purpose` and TESAR `cost`, `report.json` counts `replicas`, and the MILP (needs `pulp` +
`highspy`, both in `requirements.lock`) compares the greedy rule with the optimum on a run's
snapshot:

```bash
python -m mdc.coordinator --headless --run-job --wait-workers 2 --set scheduler.alpha=0.8
python -m mdc.coordinator.policies.milp_offline --snapshot runs/latest/snapshot.json --alpha 0.5
```

## Verification

A new device's first 3 results and then a sample of the rest
(`verification.base_prob`, more often for low reputation) are re-executed on the trusted local
worker. After **one** wrong result everything of that device is checked: what it already
delivered to this job and all it sends later, also after a restart. After the second it is
quarantined, and everything it produced that was not yet confirmed is recomputed. Try it with one dishonest emulated worker:

```bash
python -m mdc.worker --join-file w1.join --lab-mode --malicious-prob 1.0   # VERIFY, STRIKE, QUARANTINED
python scripts/local_cluster.py configs/cluster_profiles/hetero_malicious6.yaml
```

**Check every result.** When a wrong answer is worse than a slow one, switch on **Check every
result** in the job form or use `--set verification.check_all=true`. The job then ends only when
the laptop has confirmed every single result. The laptop repeats all the work, so this is slower
than not sharing at all; use it to be sure, not to be fast. It needs the local worker.

`report.json` gains `verifications`, `verification_overhead_pct`, `tiebreaks`,
`free_replica_matches`, `repaired_tasks`, `quarantined`, `detection_latency_s` and `unverified_results` (results nobody
confirmed; 0 with `check_all`).

## Trust history

The coordinator remembers every enrolled device in `<state_dir>/trust.json`: reputation, strikes, quarantine and
the reputation after each of its last 30 jobs. It is saved after every job and at every strike. The
dashboard shows it under **Trust history**.

- Quarantine is permanent. To give a device another chance, stop the coordinator and run:

  ```bash
  python -m mdc.cli forget --name liar
  ```

- After a restart the first three results of every device are checked again, however good its past.
- Revoking a device also erases its history.
- A damaged file stops the coordinator with a message. Deleting the file forgets every device,
  including the quarantined ones.

## Dashboard

The coordinator also serves a browser dashboard at
`http://127.0.0.1:8080/` (`--dashboard-port N`, off with `--headless` or
`dashboard.enabled: false`). Sign in with the admin token; the banner prints only the file it is
in (`<state_dir>/admin_token`, readable only by you), never the token. The dashboard shows a live
tile map coloured by device, the devices with their state, reputation, battery and energy, the
event stream, and the result with downloads; jobs start from **New job** (policy, α, image and blur
iterations or matrix size, verification, adaptive chunks). Light and dark mode follow the system or the toggle.
It is our own HTTP/1.1 and WebSocket code (no web framework, R1) with token login, sessions,
CSRF and Origin/Host checks and a strict CSP (`docs/SECURITY_DESIGN.md`). Demo controls
(crash, leave, make malicious, slow down, drop) appear only in lab mode:

```bash
python -m mdc.coordinator --set security.lab_mode=true --set dashboard.demo_controls=true
python scripts/local_cluster.py configs/cluster_profiles/hetero_faulty6.yaml --extra-args=--allow-demo-control
```

Open the URL on the coordinator's own machine; a dashboard on a LAN address needs TLS (it refuses
to start otherwise). Screenshots of both themes: `docs/images/dashboard_light.png`, `docs/images/dashboard_dark.png`.

## Phones and diagnostics

Workers run on Android in Termux. `scripts/package_worker.sh` builds a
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

## Experiments

Seven experiments measure the policies, the α trade-off, failures, chunking, backup copies,
verification and the distance to the MILP optimum, with 95 % confidence intervals. What they ask
and how to read them: `docs/EXPERIMENTS.md`; first results: `docs/results/README.md`.

```bash
python experiments/run_matrix.py configs/experiments/e1_baselines.yaml   # --dry-run lists the runs
python experiments/plots.py runs/e1_baselines                            # figures and summary.csv
```

## Coordinator flags and output files

Flags: `--bind HOST`, `--port N`, `--advertise HOST`, `--net-log quiet|normal|verbose`,
`--no-color`, `--log-level`, `--output-dir DIR`, `--exit-after-job`, `--wait-timeout-s S`,
`--dashboard-port N`, `--headless`, `--diag`. Results
go to `runs/latest/` (`output.png` and `reference.png`, or `product.npy` for a matrix job, `report.json`, `events.jsonl`,
`coordinator.log`, `coordinator-net.log`). Exit status: 0 correct output, 1 incorrect or failed
job, 2 configuration error.
