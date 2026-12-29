# Observations from real devices and networks

Real-world problems found while testing on phones, laptops and Wi-Fi networks. These are research
material: each one says whether the paper's model captures the effect.

Template:

```
## <date> — <short title>
- Environment: (network name/type, devices, OS versions)
- What happened:
- How we detected it:
- Fix/workaround:
- Research relevance (does the paper's model capture this?):
```

<!-- Add observations below, newest last. -->

## 2026-12-20 — WSL2 in NAT mode hides the coordinator from the LAN
- Environment: Windows laptop, coordinator inside WSL2 (Ubuntu 26.04), default WSL networking.
- What happened: the coordinator's `LAN_IP` line showed `172.27.148.67` (`eth0` of the WSL
  virtual NAT network), not the laptop's Wi-Fi address. Phones cannot reach that address, and
  UDP beacons sent inside WSL do not leave the NAT network.
- How we detected it: `ip -4 addr` in WSL and the coordinator's startup `LAN_IP`/`LISTEN` lines
  during the Phase 8 handover demo (loopback-only local clusters were unaffected).
- Fix/workaround: before real-device tests (Phase 12) switch WSL to mirrored networking
  (`[wsl2]` + `networkingMode=mirrored` in `%UserProfile%\.wslconfig`, `wsl --shutdown`) and
  allow TCP 50010 / UDP 50000 in the Windows firewall; otherwise start workers with
  `--coordinator <laptop-ip>:50010` and forward the port.
- Research relevance: not modelled by the paper; a deployment detail of laptop-hosted MDCs that
  shows why discovery must stay optional (spec 4.1 item 2).

## 2026-12-28 — A phone on home Wi-Fi has short silences
- Environment: home router, laptop on 2.4 GHz (signal 57%), Samsung Galaxy A14 (Android 15) as worker.
- What happened: the phone went `SUSPECT` for 0.4 to 1.5 s several times and recovered. Once, for about
  30 s, replies took up to 3.2 s; it was marked `DEAD` and rejoined by itself 15 s later.
- How we detected it: `STATE` and `HEARTBEAT` lines on the coordinator's console.
- Fix/workaround: none needed; the 3 s and 6 s limits absorbed the short silences, and reconnecting
  handled the long one. The cause is not known.
- Research relevance: not checked against the paper yet.

## 2026-12-28 — The screen uses more energy than the work
- Environment: the same phone, unplugged, three `tesar` jobs with the screen on and three with it off.
- What happened: about 18.5 J per job with the screen on (3.05 W) and 8.9 J with it off (1.19 W). With
  the screen off, idle round trips rose to about 250 to 400 ms on average and jobs took longer (7.46 s
  against 6.06 s). Android did not stop Termux while the phone was locked for about two minutes.
- How we detected it: `energy_meas_j` in `report.json` and the `HEARTBEAT` lines.
- Fix/workaround: keep the screen off in energy runs and note its state. The energy constants were not
  changed: the runs are too short to separate computing from sending.
- Research relevance: the idle and screen power is outside our model's compute and transfer terms.

## 2026-12-29 — Two workers with one join code replace each other
- Environment: Samsung Galaxy A14 in Termux, university guest Wi-Fi, home-screen button.
- What happened: a second worker started on the phone while the first was still running. The coordinator
  accepts the newest session of a device and closes the older one; the closed worker reconnected, and so
  on, about 150 times in 40 minutes. Five attempts of one job were lost; its output was still correct.
- How we detected it: `DISCONNECT replaced by a new session` lines in `coordinator-net.log`.
- Fix/workaround: the button stops the earlier worker before it starts a new one. By hand, start only one.
- Research relevance: a repeated reconnect looks like an unreliable device, although the device is fine.
