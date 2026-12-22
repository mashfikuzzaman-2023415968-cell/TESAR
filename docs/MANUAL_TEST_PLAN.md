# Manual test plan (final session)

For the team to run on real devices. Fill in **Actual**, **P/F** (pass or fail) and **Notes**.
Surprises also go into `OBSERVATIONS.md`, one entry each. A failed step is fixed on the branch
`phase-14-final` with a test, and the phase gate runs again.

| | |
|---|---|
| Date and place | |
| Testers | |
| Commit (`git rev-parse --short HEAD`) | |
| Laptop A (coordinator): model, OS | |
| Laptop B: model, OS | |
| Phones: model, Android version | |
| Network: name, router or hotspot | |

You need two laptops, at least two phones with Termux and Termux:API from F-Droid, and a network that
lets devices talk to each other (a personal router or phone hotspot; campus Wi-Fi often does not).
Allow about two to three hours, most of it for the phones.

M2, M3, M6 and M9 were run on 2026-12-23 on one laptop (Linux, Python 3.12) over loopback with emulated
devices. They say nothing about real phones or Wi-Fi. The other parts are still open.

## Set up first

Do this before M1 and M8, or no other device can connect.

| # | Step | Expected | Actual | P/F | Notes |
|---|---|---|---|---|---|
| S1 | Coordinator inside WSL: in Windows, put `[wsl2]` and `networkingMode=mirrored` into `%USERPROFILE%\.wslconfig`, run `wsl --shutdown`, open WSL again | `ip -4 addr` in WSL shows the laptop's Wi-Fi address, not `172.…` | | | |
| S2 | Allow TCP 50010 in laptop A's firewall and make the network "Private" (`docs/DEPLOYMENT_TERMUX.md`, section 6) | No error | | | |
| S3 | `python scripts/phase_gate.py --phase 14` on laptop A | `PHASE 14 GATE: PASS` | | | |
| S4 | `python -m mdc.coordinator --diag` | A LAN address the others can reach; ports free; no secret printed | | | |

With mirrored networking the Hyper-V firewall can still block incoming traffic. If S2 is done and M1
fails, run in an administrator PowerShell:
`New-NetFirewallHyperVRule -Name TESAR -DisplayName TESAR -Direction Inbound -VMCreatorId '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}' -Protocol TCP -LocalPorts 50010`.

Unless a step says otherwise, start a job from the dashboard: **New job**, `tesar`, `test_2048.png`,
blur iterations 64 (about 10 s).

## M1 Two laptops on one Wi-Fi (R2)

| # | Step | Expected | Actual | P/F | Notes |
|---|---|---|---|---|---|
| 1 | A: `python -m mdc.cli enroll --name laptop-b`; copy `laptop-b.join` to B by USB; on B `chmod 600 laptop-b.join` | File created; the code itself is not printed | | | |
| 2 | A: `python -m mdc.coordinator --bind 0.0.0.0` | Banner shows A's Wi-Fi address | | | |
| 3 | B: `python -m mdc.worker --join-file laptop-b.join --coordinator <A's address>:50010` | B: `CONNECT`, `TLS pin=ok`, `WELCOME`. A: `ACCEPT` with B's address, then `ACTIVE` | | | |
| 4 | Run a job | B gets `TASK_ASSIGN` lines; output correct | | | |
| 5 | Stop B's worker; start it without `--coordinator` | `BEACON` line on B, then it connects. If no beacon is heard, B says so and uses the address in the join file | | | |
| 6 | Restart A with `--port 50555`; B with `--coordinator <A's address>:50555` | Works on the other port (allow it in the firewall too) | | | |

## M2 Five simultaneous clients (R3)

| # | Step | Expected | Actual | P/F | Notes |
|---|---|---|---|---|---|
| 1 | Start the coordinator, then `python scripts/local_cluster.py configs/cluster_profiles/hetero5.yaml`; keep laptop B connected | 6 remote devices ACTIVE | 5 emulated devices ACTIVE at once | | Laptop B was not connected: repeat with a sixth, real device |
| 2 | Run a job | Lines of different devices are mixed; output correct | Results of five workers (one is the local worker) mixed; output correct | P | |
| 3 | Run a job and at once freeze one device: `kill -STOP <pid of mid-phone>` (`runs/cluster_pids.json`) | `SUSPECT` after about 3 s, `DEAD` after about 6 s; the others keep sending results; output correct | `SUSPECT` after 3.2 s, `DEAD` after 6.2 s; 40 results from the others meanwhile; output correct | P | |
| 4 | `kill -CONT <same pid>` | It reconnects by itself and is ACTIVE again | ACTIVE again 1.2 s after the signal | P | |

## M3 Protocol walk-through (R4)

| # | Step | Expected | Actual | P/F | Notes |
|---|---|---|---|---|---|
| 1 | Coordinator with `--net-log verbose`, one worker with `--net-log verbose` | `SEND`/`RECV` for every frame on both sides | First run: no `SEND` line on the coordinator, and `RECV` only for `HELLO`. Fixed; second run: a line for every frame on both sides | P | `DECISIONS.md`, 2026-12-23 |
| 2 | Run a small job (`test_512.png`, 2 blur iterations) and follow one `attempt=` number through both consoles, next to `docs/PROTOCOL.md` | `TASK_ASSIGN` sent, received, `TASK_RESULT` sent, received; the coordinator shows the first 8 characters of the number | `att_4f591dbe` followed through both consoles; output correct | P | |
| 3 | Compare the connection's first messages with section 4 of `docs/PROTOCOL.md` | `CHALLENGE`, `HELLO`, `WELCOME`, then `PROBE`, `PROBE_ACK` | Same order on both sides | P | `CHALLENGE` was missing on the coordinator before the fix |

## M4 Reliability (R5)

| # | Step | Expected | Actual | P/F | Notes |
|---|---|---|---|---|---|
| 1 | During a job, turn off Wi-Fi on B | `SUSPECT`, `DEAD`, its tasks go elsewhere, output correct | | | |
| 2 | Turn Wi-Fi on again | `RECONNECT` lines with growing delays on B, then ACTIVE | | | |
| 3 | During a job, kill a worker with `kill -9` | `DISCONNECT … requeue=N` at once, `DEAD`, output correct | | | |
| 4 | Stop the coordinator with Ctrl+C, wait 5 s, start it again | Workers retry after about 1, 2, 4 s and reconnect | | | |
| 5 | `python -m mdc.cli revoke --name laptop-b` while B is connected | B's connection closes within 2 s, and it cannot come back | | | |

After step 5, B needs a new join file under a new name.

## M5 Console logs (R6)

| # | Step | Expected | Actual | P/F | Notes |
|---|---|---|---|---|---|
| 1 | Screenshot the coordinator's console during M1, M2 and M4 | Every line has date, time in ms, direction, peer, event | | | |
| 2 | Screenshot each client's console | The same, on every client | | | |
| 3 | Compare the time of one task on two machines | The order makes sense; clocks may differ by a little | | | |

## M6 Malicious worker

| # | Step | Expected | Actual | P/F | Notes |
|---|---|---|---|---|---|
| 1 | `python -m mdc.cli enroll --name liar`; start it with `--join-file liar.join --lab-mode --malicious-prob 1.0`, with honest workers connected | It joins like any other device | Joined and ACTIVE | P | |
| 2 | Run a job | `VERIFY mismatch`, `STRIKE` twice, `QUARANTINED`, `REPAIR`; output correct | Two strikes, `QUARANTINED`, 9 tasks repaired after the quarantine; output correct | P | Two honest workers, 16 blur iterations |
| 3 | Restart the liar and run another job | Still quarantined, no tasks | Still quarantined, 0 tasks; output correct | P | |

## M7 Dashboard in a real browser

| # | Step | Expected | Actual | P/F | Notes |
|---|---|---|---|---|---|
| 1 | Open the address from the banner; log in with a wrong, then the right token | Error message, then the dashboard | | | |
| 2 | Theme light, dark, System; reload the page | Choice is kept; no flash; everything readable | | | |
| 3 | Open the job drawer, start a job, watch the tile map | Tiles take their device's colour | | | |
| 4 | Look at the **result banner** after a job | Clear text, and only one ✓ or ✗ (changed in Phase 12, not yet seen in a browser) | | | |
| 5 | Download the output and the report | Both files open | | | |
| 6 | Coordinator with `--set security.lab_mode=true --set dashboard.demo_controls=true`, cluster with `--extra-args=--allow-demo-control`: crash a device from its card menu | Asks to confirm, then the device is DEAD | | | |
| 7 | Use only the keyboard: Tab, Enter, Esc | Everything reachable; focus visible; Esc closes the drawer | | | |
| 8 | Window as narrow as a phone | Nothing is cut off, no sideways scrolling | | | |
| 9 | Disconnect the laptop from the internet and reload | Works fully | | | |

## M8 Real phones

Follow `docs/DEPLOYMENT_TERMUX.md` section 8 for every phone; it is the detailed checklist. At least
two phones.

| # | Step | Expected | Actual | P/F | Notes |
|---|---|---|---|---|---|
| 1 | Install, copy the zip, check its SHA-256, enroll by QR code | `mdc-worker.zip: OK` | | | |
| 2 | `python -m mdc.cli reference --check-hash` on each phone | `MATCH`. On `MISMATCH` stop and write down phone, Android, Python and numpy versions | | | |
| 3 | Start the workers and run a job | `cls=phone` and a battery level in `HELLO`; output correct | | | |
| 4 | Walk one phone out of range during a job, then back | `SUSPECT`, `DEAD`, output correct; it reconnects by itself. Note distance and times | | | |
| 5 | Run a job with a phone unplugged | `energy_meas_j` in `report.json` is not empty | | | |
| 6 | The same job once with the screen on and once off | Note both energy values | | | |
| 7 | Compare `local`, `tesar`, `fastest`, three runs each, order mixed | Note the times. Our first measurements with really separate processors | | | |
| 8 | `python -m mdc.cli calibrate-energy --runs runs/` | Suggested values, or a message that there are too few samples | | | |

## M9 Security spot checks

| # | Step | Expected | Actual | P/F | Notes |
|---|---|---|---|---|---|
| 1 | Copy a join file, change one character in its middle, start a worker with it | `error: join code …`, exit status 2 | `error: join code payload is not valid JSON`, exit status 2 | P | |
| 2 | `chmod 644` on a join file, start a worker with it | Refused: accessible by other users | Refused: accessible by other users (mode 644), exit status 2 | P | |
| 3 | `python -m mdc.cli enroll --name x --out x.join --set security.state_dir=/tmp/other-state`, then a worker with `--join-file x.join` and this coordinator's address | `PIN_FAIL certificate does not match the join code`; never joins. The address is banned for 5 minutes after 5 failures, so stop it soon | `PIN_FAIL`; retries with growing delays; never joined | P | Stopped before the 5-failure ban |
| 4 | `curl -i http://127.0.0.1:8080/api/state` | `401 Unauthorized` | `401 Unauthorized`, also with an invented cookie | P | |

## M10 Demo rehearsal

| # | Step | Expected | Actual | P/F | Notes |
|---|---|---|---|---|---|
| 1 | Run `docs/DEMO_SCRIPT.md` with a stopwatch | At most 5 minutes | | | |
| 2 | Once more with the fallback plan (hotspot or emulated devices only) | At most 5 minutes | | | |

## Afterwards

- [ ] Results filled in here; surprises in `OBSERVATIONS.md`; a summary in `PROGRESS.md`.
- [ ] Failed steps fixed, with tests, and the gate passed again.
- [ ] Join files deleted from devices that are not kept, and those devices revoked.
