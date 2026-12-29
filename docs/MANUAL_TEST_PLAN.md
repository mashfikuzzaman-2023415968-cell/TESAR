# Manual test plan (final session)

For the team to run on real devices. Fill in **Actual**, **P/F** (pass or fail) and **Notes**.
Surprises also go into `OBSERVATIONS.md`, one entry each. A failed step is fixed on the branch
`phase-14-final` with a test, and the phase gate runs again.

| | |
|---|---|
| Date and place | 2026-12-23 (emulated devices); 2026-12-28, at home (real phone); 2026-12-29, university guest Wi-Fi (same phone) |
| Testers | Taeen |
| Commit (`git rev-parse --short HEAD`) | `ad61af0` on 2026-12-28 |
| Laptop A (coordinator): model, OS | Dell G15 5530, Ubuntu 25.04, Python 3.12 |
| Laptop B: model, OS | |
| Phones: model, Android version | Samsung Galaxy A14, Android 15 (one phone) |
| Network: name, router or hotspot | Home router, laptop on 2.4 GHz |

You need two laptops, at least two phones with Termux and Termux:API from F-Droid, and a network that
lets devices talk to each other (a personal router or phone hotspot; campus Wi-Fi often does not).
Allow about two to three hours, most of it for the phones.

M2, M3, M6 and M9 were run on 2026-12-23 on one laptop (Linux, Python 3.12) over loopback with emulated
devices. They say nothing about real phones or Wi-Fi. On 2026-12-28 one real phone was tested over home
Wi-Fi: M2 step 1, M4, M5, M7, and M8 except step 4. Still open: M1 (second laptop), M8 step 4, M10, and a
second phone for M8.

On 2026-12-29 the same phone was enrolled by QR code from the new phone menu and connected with the
home-screen button, over a university guest Wi-Fi. Two `tesar` jobs (`test_2048.png`, 64 blur iterations),
both with correct output: 30.7 s with 152 of 272 tasks on the phone, then 36.6 s with 92. In the second
job the phone lost 5 attempts: two workers with the same join code were running and kept replacing each
other. The button now stops the earlier worker; this fix and matrix jobs still have to be tried on the phone.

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
| 1 | Start the coordinator, then `python scripts/local_cluster.py configs/cluster_profiles/hetero5.yaml`; keep laptop B connected | 6 remote devices ACTIVE | 6 remote devices ACTIVE at once: the phone and 5 emulated devices | P | The sixth device was the phone, not laptop B |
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
| 1 | During a job, turn off Wi-Fi on B | `SUSPECT`, `DEAD`, its tasks go elsewhere, output correct | With the phone: `SUSPECT` after 3.1 s of silence, `DEAD` after 6.1 s; its 2 tiles timed out and went to the laptop; output correct | P | Phone instead of laptop B |
| 2 | Turn Wi-Fi on again | `RECONNECT` lines with growing delays on B, then ACTIVE | Delays grew from 4.8 s to about 14 s; ACTIVE again by itself on attempt 8 | P | Earlier delays had scrolled off the screen |
| 3 | During a job, kill a worker with `kill -9` | `DISCONNECT … requeue=N` at once, `DEAD`, output correct | `DISCONNECT … requeue=1` and `DEAD` at once, `RETRY` 1 ms later; output correct | P | Emulated `mid-phone` |
| 4 | Stop the coordinator with Ctrl+C, wait 5 s, start it again | Workers retry after about 1, 2, 4 s and reconnect | Delays 1.0, 2.1, 4.4 and 8.6 s; `WELCOME` about 17 s after the stop | P | With the phone |
| 5 | `python -m mdc.cli revoke --name laptop-b` while B is connected | B's connection closes within 2 s, and it cannot come back | Session closed 1.9 s after the command; the next try was refused with `REJECT reason=revoked` and the worker stopped | P | With the phone |

After step 5, B needs a new join file under a new name.

## M5 Console logs (R6)

| # | Step | Expected | Actual | P/F | Notes |
|---|---|---|---|---|---|
| 1 | Screenshot the coordinator's console during M1, M2 and M4 | Every line has date, time in ms, direction, peer, event | Date, time in ms, direction, peer and event on every line | P | Screenshot taken during a job with the phone |
| 2 | Screenshot each client's console | The same, on every client | The same on the phone | P | Termux screenshots during M4 and M5 |
| 3 | Compare the time of one task on two machines | The order makes sense; clocks may differ by a little | `att_fb2fd686` followed on both; the order makes sense once the clocks are aligned: the phone is about 0.12 to 0.17 s behind | P | Estimated from three tasks |

## M6 Malicious worker

| # | Step | Expected | Actual | P/F | Notes |
|---|---|---|---|---|---|
| 1 | `python -m mdc.cli enroll --name liar`; start it with `--join-file liar.join --lab-mode --malicious-prob 1.0`, with honest workers connected | It joins like any other device | Joined and ACTIVE | P | |
| 2 | Run a job | `VERIFY mismatch`, `STRIKE` twice, `QUARANTINED`, `REPAIR`; output correct | Two strikes, `QUARANTINED`, 9 tasks repaired after the quarantine; output correct | P | Two honest workers, 16 blur iterations |
| 3 | Restart the liar and run another job | Still quarantined, no tasks | Still quarantined, 0 tasks; output correct | P | |
| 4 | Restart the coordinator, look at **Trust history**, run another job | The devices keep their reputation; the liar is still quarantined, no tasks | | | Added 29 December; so far only tried with emulated devices |

## M7 Dashboard in a real browser

| # | Step | Expected | Actual | P/F | Notes |
|---|---|---|---|---|---|
| 1 | Open the address from the banner; log in with a wrong, then the right token | Error message, then the dashboard | "That token did not match.", then the dashboard with the right token | P | |
| 2 | Theme light, dark, System; reload the page | Choice is kept; no flash; everything readable | Choice kept after reloading; no flash; readable | P | |
| 3 | Open the job drawer, start a job, watch the tile map | Tiles take their device's colour | Laptop tiles grey, phone tiles orange | P | |
| 4 | Look at the **result banner** after a job | Clear text, and only one ✓ or ✗ (changed in Phase 12, not yet seen in a browser) | "Output correct" with one ✓ | P | Seen for correct output only |
| 5 | Download the output and the report | Both files open | Both files open | P | |
| 6 | Coordinator with `--set security.lab_mode=true --set dashboard.demo_controls=true`, cluster with `--extra-args=--allow-demo-control`: crash a device from its card menu | Asks to confirm, then the device is DEAD | `CONTROL … action=crash`, then `DEAD` at once | P | `fast-phone` |
| 7 | Use only the keyboard: Tab, Enter, Esc | Everything reachable; focus visible; Esc closes the drawer | As expected | P | |
| 8 | Window as narrow as a phone | Nothing is cut off, no sideways scrolling | Fits at 375 px. At 320 px the events search and Pause button overflowed; fixed, no overflow at 320, 360 and 375 px | P | 320 and 360 px measured in headless Chrome |
| 9 | Disconnect the laptop from the internet and reload | Works fully | Wi-Fi off, page reloaded, `tesar` job finished in 3.95 s with correct output | P | |

## M8 Real phones

Follow `docs/DEPLOYMENT_TERMUX.md` section 8 for every phone; it is the detailed checklist. At least
two phones.

| # | Step | Expected | Actual | P/F | Notes |
|---|---|---|---|---|---|
| 1 | Install, copy the zip, check its SHA-256, enroll by QR code | `mdc-worker.zip: OK` | `mdc-worker.zip: OK`; enrolled by QR code | P | One phone only |
| 2 | `python -m mdc.cli reference --check-hash` on each phone | `MATCH`. On `MISMATCH` stop and write down phone, Android, Python and numpy versions | `MATCH` | P | |
| 3 | Start the workers and run a job | `cls=phone` and a battery level in `HELLO`; output correct | `cls=phone`, battery 23%; the phone did 16 of 272 tasks; output correct | P | `round_robin`, 7.80 s |
| 4 | Walk one phone out of range during a job, then back | `SUSPECT`, `DEAD`, output correct; it reconnects by itself. Note distance and times | Not run | | Not possible late in the evening; losing the phone during a job was tested by turning off its Wi-Fi (M4 steps 1 and 2) |
| 5 | Run a job with a phone unplugged | `energy_meas_j` in `report.json` is not empty | `energy_meas_j` present in all 6 runs (8.7 to 19.2 J) | P | |
| 6 | The same job once with the screen on and once off | Note both energy values | Mean of 3 runs each, `tesar`: screen on 18.5 J in 6.06 s; off 8.9 J in 7.46 s | P | The phone stayed connected while locked |
| 7 | Compare `local`, `tesar`, `fastest`, three runs each, order mixed | Note the times. Our first measurements with really separate processors | Mean (range) of 3 runs: `tesar` 6.20 s (5.69–6.88), `local` 7.35 s (7.30–7.42), `fastest` 8.00 s (6.19–10.09); all outputs correct | P | Only 3 runs each, on unsteady Wi-Fi |
| 8 | `python -m mdc.cli calibrate-energy --runs runs/` | Suggested values, or a message that there are too few samples | Suggested `p_compute_w_phone` 0.504 and `p_tx_w_phone` 0.000 from 6 samples | P | Not adopted: the runs are too short to separate computing from sending |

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
| 1 | Run `docs/DEMO_SCRIPT.md` with a stopwatch | At most 5 minutes | Not run | | Later, when the demo date is known |
| 2 | Once more with the fallback plan (hotspot or emulated devices only) | At most 5 minutes | Not run | | Later, when the demo date is known |

## Afterwards

- [ ] Results filled in here; surprises in `OBSERVATIONS.md`; a summary in `PROGRESS.md`.
- [ ] Failed steps fixed, with tests, and the gate passed again.
- [ ] Join files deleted from devices that are not kept, and those devices revoked.
