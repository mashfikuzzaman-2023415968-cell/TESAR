# Five-minute demo

What to type, what to say, and what to do when the room's Wi-Fi does not cooperate. Rehearsed on one
laptop with emulated devices; with real phones the times will differ, so rehearse once on the day
(M10 in the manual test plan).

## Before the audience arrives

Prepare three terminals, each with `source .venv/bin/activate`, and a browser.

```bash
# once: the join code of the dishonest device for step 5
python -m mdc.cli enroll --name liar

# terminal 1: coordinator with demo controls
python -m mdc.coordinator --set security.lab_mode=true --set dashboard.demo_controls=true

# terminal 2: five devices that accept demo controls
python scripts/local_cluster.py configs/cluster_profiles/hetero5.yaml --extra-args=--allow-demo-control
```

1. Real phones: start their workers now as well (`docs/DEPLOYMENT_TERMUX.md`, section 4). Start fewer
   emulated devices then: at most 8 connections may come from one address.
2. Log in to the dashboard. The banner in terminal 1 names the file with the token. **Do not show
   that file on the projector.**
3. **Run one warm-up job:** New job, policy `tesar`, α 0.5, `test_2048.png`, blur iterations 64. This
   matters: at first every device is unknown, so TESAR sends safety copies and may be no faster than
   the laptop alone. After one job it knows the devices.
4. Open `docs/results/e2_alpha_sweep/e2_tradeoff_curve.png` in another tab.

## The demo

Every job uses `test_2048.png` with 64 blur iterations.

| Time | Do | Point at | Say |
|---|---|---|---|
| 0:00 | Show terminal 1 and the dashboard | `LISTEN`, `BEACON`, then `ACCEPT`, `HELLO`, `WELCOME`; the device cards | "Each device made one encrypted TCP connection. We wrote the protocol ourselves, without a networking library." |
| 0:40 | New job, policy `local` | The timer: about 11 s | "This is the laptop alone." |
| 1:10 | New job, policy `tesar`, α 0.5 | Tiles coloured by device; matching `TASK_ASSIGN` and `TASK_RESULT` lines | "Now the tiles go to nearby devices: about 7 s. For each piece it weighs speed against reliability." |
| 1:40 | New job `tesar`; after 2 s, card menu of `fast-phone`: **Crash** (or walk a phone out of range) | `DISCONNECT … requeue=N`, `DEAD`, tiles changing colour | "A device died with work in hand. Its tiles went to others, and the output is still correct." |
| 2:30 | Terminal 3: start the liar (below). When its card is ACTIVE, New job `tesar` | `VERIFY mismatch`, `STRIKE`, `QUARANTINED`, `REPAIR`; its tiles are redone | "This one returns believable but wrong pictures. The first results of every new device are recomputed, so it was caught, excluded, and its work redone." |
| 3:40 | Show the α figure | The curves and their error bars | See below. |
| 4:30 | Back to the result banner | "Output correct" | "Devices failed and lied, and the picture is identical to the reference, pixel by pixel." |

```bash
# terminal 3, step 5
python -m mdc.worker --join-file liar.join --coordinator 127.0.0.1:50010 --battery mock \
    --lab-mode --malicious-prob 1.0
```

A walk out of range is silent at first: `SUSPECT` after 3 s, `DEAD` after 6 s.

**Why a new liar and not "Make malicious" on a trusted device?** A device that has earned trust is
checked only about 1 time in 20 by default. In rehearsal that once ended with a wrong output. If you
are asked, say so: it is a real limit, we measured it (experiment E5), and
`verification.base_prob=1.0` closes it at the price of speed.

**The α figure, honestly.** "The paper's idea is a trade-off: a fast device may be unreliable. α
sets the balance. In our measurements, choosing only for speed gave more failed attempts, 5 instead
of 3 per job, as expected. A gain in speed we could not show: our emulated devices share one laptop,
and five runs per point leave wide error bars."

## What rehearsal showed

One laptop, 21 December 2026, driven through the dashboard's own API.

| Step | Runs | Result |
|---|---|---|
| `local` after the warm-up | 6 | 10.8–11.2 s |
| `tesar` after the warm-up | 6 | 6.3–7.7 s |
| `tesar` as the very first job, without a warm-up | 3 after `local` | 9.2–13.4 s: once slower than `local` |
| Crash during a job, after the warm-up | 6 | 5.9–6.5 s, always correct |
| New liar | 3 | Caught and quarantined each time, output correct |
| "Make malicious" on a trusted device | 6 | Caught 5 times; once **not caught, output wrong** |

## If something goes wrong

| Problem | Do this |
|---|---|
| The room's Wi-Fi blocks device-to-device traffic | Use a personal router or a phone hotspot: connect the laptop, restart the coordinator, start the workers with `--coordinator <new address>:50010` |
| Phones still do not connect | Continue with the emulated devices; the demo above needs no network at all |
| The dashboard does not open | Add `--run-job --wait-workers 5 --set job.blur_iterations=64` to the coordinator's command and explain from the console |
| A crashed device should come back | Stop terminal 2 with Ctrl+C and start it again |
| Nothing works | Show the dashboard screenshots in `docs/images/` and the figures in `docs/results/` |

## One line per lab requirement

- **R1 sockets:** "Only Python's own `socket`, `ssl` and `asyncio`; the protocol, HTTP and WebSocket
  code is ours."
- **R2 real network:** "It listens on every interface; address and port are options on both sides,
  and workers can find the laptop by UDP."
- **R3 several clients:** "One event loop with a task per connection; you just saw six at once."
- **R4 protocol:** "Four letters `MDC1`, two lengths, a JSON header, binary data; 13 message types."
- **R5 reliability:** "Heartbeats, timeouts, retries, checksums and re-checked results; you saw a
  crash and a liar."
- **R6 logs:** "Every line you see has a millisecond timestamp, on the laptop and on every device."
