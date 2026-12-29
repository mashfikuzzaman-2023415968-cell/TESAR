# Five-minute demo

What to type, what to say, and what to do when the room's Wi-Fi does not cooperate. Rehearsed on one
laptop with emulated devices; with real phones the times will differ, so rehearse once on the day
(M10 in the manual test plan).

## Before the audience arrives

Prepare three terminals, each with `source .venv/bin/activate`, and a browser.

```bash
# once: the join code of the dishonest device for step 5
python -m mdc.cli enroll --name liar

# after a rehearsal, with the coordinator stopped: the liar was caught and would stay blocked
python -m mdc.cli forget --name liar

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
   the laptop alone. After one job it knows the devices, and it remembers them after a restart.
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
checked only about 1 time in 20 by default, until it is caught once. In rehearsal that once ended with a wrong output. If you
are asked, say so: it is a real limit, we measured it (experiment E5), and
**Check every result** in the job form closes it at the price of speed.

**The α figure, honestly.** "The paper's idea is a trade-off: a fast device may be unreliable. α
sets the balance. In our measurements, choosing only for speed gave more failed attempts, 5 instead
of 3 per job, as expected. A gain in speed we could not show: our emulated devices share one laptop,
and five runs per point leave wide error bars."

## Extra: "Does it remember?" (trust history)

About 30 seconds, best right after the liar. Scroll to **Trust history**: every device's reputation
after each job, and the liar quarantined. Stop the coordinator with Ctrl+C, start it with the same command and
log in again: the honest devices reconnect by themselves with their reputation, and the liar is
still blocked. Say: "It remembers who deserves trust. That made our policy about a third faster with unreliable
devices, and cheaters cannot wait for a restart." Tried on one laptop with emulated devices.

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

## Extra: "Can it do anything besides images?" (matrix multiplication)

Not part of the five minutes; about 30 seconds. New job, Job *Matrix multiplication*, 1024 × 1024, policy
`tesar`. Say: "The same scheduler and the same checks, another task. Each device makes its numbers from a
seed and sends back one block; the laptop checks the product with a second method." Real phones need the
current worker zip. If asked about speed: question 35 in `docs/VIVA_NOTES.md`.

## Extra: "Is it really encrypted?" (Wireshark)

Not part of the five minutes; about 30 seconds if somebody asks. Wireshark shows what an outsider on
the network sees. Install it before the day, with your user in the `wireshark` group.

1. Double-click the interface: **Loopback: lo** for emulated devices, the Wi-Fi interface for phones.
   Workers on the laptop itself always appear on `lo`, even with the laptop's Wi-Fi address.
2. Type a display filter from the table, press Enter, and start a job.
3. Right-click a packet, **Follow → TCP Stream**: only scrambled bytes.

| Display filter | What appears | Shows |
|---|---|---|
| `tcp.port == 50010` | All traffic between coordinator and workers | Real TCP connections |
| `tcp.flags.syn == 1 && tcp.flags.ack == 0` | The first packet of every connection | One connection per device, plus the local worker |
| `tls.handshake.type == 2` | One `Server Hello` per connection | TLS 1.3 on each of them |
| `tcp contains "TASK_ASSIGN"` | **Nothing**, while the console prints `TASK_ASSIGN` lines | The messages cannot be read |
| `udp contains "MDC_BEACON"` (Wi-Fi interface) | Readable text, once a second | Discovery is public on purpose, see below |

![Wireshark during a job: TCP handshake, TLS 1.3, then only Application Data](images/wireshark_tls.png)

Say: "Our console shows what we send. Wireshark shows what a stranger sees: that two devices talk and
how much, but not what they say."

- **Capture before the devices connect,** or restart a worker; otherwise the handshakes are missing.
- **Do not search for `MDC1`.** Four letters turn up by chance in megabytes of encrypted data, and that
  looks like a leak. It happened in our test.
- **The beacon is not encrypted.** It tells new devices the laptop's address, port, computer name and
  certificate fingerprint, and no secret. A forged beacon does not help an attacker, because workers
  accept only the certificate pinned in their join code. The computer name is visible to everybody on the
  Wi-Fi, and on the projector.
- **Never publish a capture of a Wi-Fi interface:** it can contain the laptop's other traffic.

Tried on 29 December 2026 with Wireshark 4.4.5: five emulated devices on `lo`, one job with correct
output, 6 connections, all TLS 1.3; the beacon on Wi-Fi. A capture with a real phone is still to be done.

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
