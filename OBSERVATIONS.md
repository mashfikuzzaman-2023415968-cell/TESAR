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
