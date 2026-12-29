# Running workers on Android phones (Termux)

How to turn an Android phone into a TESAR-Live worker, how to find out why it does not connect,
and the checklist for the real-device test session (Phase 14). The phone runs only the worker:
Python, numpy and the code in `mdc-worker.zip`. The laptop runs the coordinator.

Two rules hold throughout:

- **Join codes never travel over HTTP.** A join code is the phone's password. Transfer it only by
  scanning the QR code on the laptop screen, or over USB (`adb push`). Only the code zip, which
  holds no secrets, is served over HTTP, and only while the phone downloads it.
- **The pinned fingerprint protects the connection.** Even when you give the phone an address by
  hand (`--coordinator`), it refuses any machine whose certificate does not match the fingerprint
  in its join code.

## 1. Install Termux and Termux:API

1. Install **F-Droid** (https://f-droid.org) on the phone, then install **Termux** and
   **Termux:API** from F-Droid. Do not use the Play Store builds: they are outdated, and both apps
   must come from the same source or they cannot talk to each other.
2. Open Termux once and allow notifications. Keep the Termux notification while the worker runs:
   it is what keeps Android from killing the process.
3. Grant Termux:API its permissions (Android Settings → Apps → Termux:API → Permissions).
4. Disable battery optimization for Termux: Android Settings → Apps → Termux → Battery →
   **Unrestricted** (the wording differs between vendors: "No restrictions", "Don't optimize").

## 2. Build the worker zip and copy it to the phone

On the laptop, in the repository:

```bash
scripts/package_worker.sh
```

This writes `dist/mdc-worker.zip` and `dist/mdc-worker.zip.sha256`, and prints the SHA-256 and
the exact commands below with the laptop's address filled in. The zip is deterministic: the same
sources always give the same SHA-256, so the hash printed on the laptop is the hash the phone
checks. The build refuses to package anything that looks like a credential (join codes,
`devices.json`, private keys).

Serve the zip for the download only:

```bash
python -m http.server 8000 --directory dist        # laptop
```

On the phone (Termux):

```bash
pkg install -y curl                                  # if curl is missing
curl -O http://LAPTOP_IP:8000/mdc-worker.zip
curl -O http://LAPTOP_IP:8000/mdc-worker.zip.sha256
sha256sum -c mdc-worker.zip.sha256                   # must print: mdc-worker.zip: OK
```

Then **stop the HTTP server** on the laptop (Ctrl+C). If `curl` cannot connect, go to the
network checklist in section 6: the same problem would stop the worker.

## 3. Enroll the phone (QR code or USB)

On the laptop:

```bash
python -m mdc.cli enroll --name phone-rafi --qr
```

This prints an ASCII QR code (it needs the optional `qrcode` package, in `requirements.txt`) and
writes `phone-rafi.join` (mode 0600). The join code contains the coordinator's address as seen
from the laptop; if that address is wrong (VPN, WSL, several adapters), pass the right one with
`--host 192.168.x.y`.

On the phone, scan the QR code with any QR scanner app, copy the text, and in Termux:

```bash
termux-clipboard-get > phone-rafi.join && chmod 600 phone-rafi.join
```

Alternative over USB (with USB debugging on): `adb push phone-rafi.join /sdcard/Download/`, then
in Termux `termux-setup-storage` once and
`cp ~/storage/downloads/phone-rafi.join . && chmod 600 phone-rafi.join && rm ~/storage/downloads/phone-rafi.join`.

Never email, chat, or serve a join file.

## 4. Set up and start the worker

```bash
unzip -o mdc-worker.zip -d mdc-worker && cd mdc-worker
mv ../phone-rafi.join .                              # wherever you saved it
sh scripts/termux_setup.sh                           # Python, numpy, Termux:API, wake lock
python -m mdc.worker --join-file phone-rafi.join --device-class phone --battery termux
```

The worker listens for the coordinator's UDP beacon. If discovery fails (section 6), give the
address directly; the pinned fingerprint still protects the connection:

```bash
python -m mdc.worker --join-file phone-rafi.join --device-class phone --battery termux \
    --coordinator 192.168.0.10:50010
```

`termux_setup.sh` runs `termux-wake-lock`; release it after the session with
`termux-wake-unlock`. Stop the worker with Ctrl+C.

### The easy way: a menu and a home-screen button

Steps 3 and 4 also work from a menu. It runs the same worker with the same checks; the commands above
keep working, and you can switch between the two at any time.

```bash
sh scripts/termux_setup.sh                           # once, as above
sh scripts/termux_menu.sh install                    # once: creates the button
sh scripts/termux_menu.sh                            # opens the menu
```

1. In the menu choose **2 Add this phone**, scan the QR code from the laptop, copy the text and press
   Enter. The menu saves the join code readable only by Termux and then empties the clipboard. A single
   `*.join` file that you copied into the worker folder by hand is found as well.
2. For the button, install **Termux:Widget** from F-Droid (the same source as Termux). Long-press the
   home screen → Widgets → Termux:Widget, and place it. If Android asks, allow Termux to appear on top.
3. Tap **TESAR**: the phone connects at once, or shows the menu if it has not been added yet. To stop,
   press CTRL, then C; the menu follows.
   Tapping again while it runs replaces the running worker. Do not also start one by hand with the same
   join code: two workers with one code keep replacing each other ("replaced by a new session").

If the laptop is not found by itself, enter its address once with **3**. **4** runs the diagnostics of
section 5. The menu keeps the CPU awake only while the worker runs.

*Tried on 2026-12-29 on a Samsung Galaxy A14 (Android 15) over a guest Wi-Fi: added by QR code, connected
with the button, and computed 152 of 272 tasks of one job; output correct. A second tap then started a
second worker; fixed the same day and checked on a laptop.*

**Lost or stolen phone:** on the laptop run `python -m mdc.cli revoke --name phone-rafi`. It takes
effect immediately: the active session is closed and the join code stops working.

## 5. Diagnostics on both sides

On the laptop:

```bash
python -m mdc.coordinator --diag
```

It prints the certificate fingerprint (creating the certificate on first use), the detected LAN
address and how it was found, every usable IPv4 address, whether TCP 50010, the dashboard port
and UDP 50000 are free, firewall hints for this OS, and the result of one test beacon per
destination. Run it while no coordinator is running, or the ports show "in use".

On the phone:

```bash
python -m mdc.worker --diag --join-file phone-rafi.join --coordinator LAPTOP_IP:50010
```

It prints platform, the battery reading (`termux-battery-status`), a benchmark, whether a beacon
was heard within 5 s, and a TLS connect with the pin check. Without a join file it still listens
for beacons (fingerprint not checked) and tests a plain TCP connection to `--coordinator`.
Neither `--diag` ever prints a join code, a device secret or the dashboard token.

Same results as the laptop? `python -m mdc.cli reference --check-hash` must print `MATCH`.

## 6. Network troubleshooting checklist

Work down the list; each step names the symptom it explains.

- **(a) The laptop firewall blocks the coordinator.** Symptom: `curl` from the phone and the
  worker's TLS connect both time out. Windows Defender Firewall: allow Python on **Private**
  networks (accept the prompt on first start, or Settings → Firewall → Allow an app), and make sure
  the Wi-Fi profile is Private. Linux: `sudo ufw allow 50010/tcp` (and the dashboard port only if
  you deliberately serve it on the LAN with TLS). Workers that use discovery need UDP 50000
  allowed on their side (`ufw allow 50000/udp` on a Linux worker). `coordinator --diag` prints the
  hints for the laptop's OS.
- **(b) The Wi-Fi isolates clients.** Campus and public Wi-Fi often block device-to-device traffic.
  Test with `curl http://LAPTOP_IP:8000` from the phone while the HTTP server of section 2 runs;
  if that fails although the firewall is open, use a personal router or a phone hotspot. The
  hotspot phone can itself be a worker.
- **(c) Beacons are blocked** (common on managed networks). Symptom: `--diag` says "No beacon
  heard". Start the worker with `--coordinator LAPTOP_IP:50010`.
- **(d) The laptop detects the wrong interface** (VPN, Docker, Hyper-V and other virtual adapters).
  Symptom: the coordinator banner and `--diag` show an address the phone cannot reach. Set
  `network.advertise_host` (`--advertise 192.168.x.y`) and enroll with `--host 192.168.x.y`.
- **WSL2.** Inside WSL the coordinator sees WSL's virtual NAT address (often `172.x`), which is
  correct for WSL but unreachable from phones, and beacons do not leave the NAT network. Either
  switch WSL to **mirrored networking** (Windows 11 22H2 or later: put `[wsl2]` and
  `networkingMode=mirrored` in `%USERPROFILE%\.wslconfig`, run `wsl --shutdown`, restart), or
  forward the port on Windows
  (`netsh interface portproxy add v4tov4 listenport=50010 connectaddress=<WSL address> connectport=50010`)
  and start workers with `--coordinator <Windows Wi-Fi address>:50010`. In both cases allow TCP
  50010 in the Windows firewall.

## 7. Measured energy and calibration

The coordinator integrates each phone's battery current (from `termux-battery-status`) into
`energy_meas_j` per worker in `report.json`, next to the model's prediction `energy_pred_j`.

- The phone must be **unplugged**: while charging, the current says nothing about the work, and
  those samples are skipped.
- Screen state dominates a phone's drain. Keep screens **off** during runs, and write down the
  screen state of every run in `OBSERVATIONS.md`.
- The idle baseline (`idle_baseline_w`, from the samples before the job starts) is recorded, not
  subtracted. The calibration subtracts it.

After several runs with real phones:

```bash
python -m mdc.cli calibrate-energy --runs runs/
```

For each device class this fits
`measured − idle_W·makespan ≈ p_compute·compute_s + p_tx·transfer_s` by non-negative least
squares and prints suggested `energy.p_compute_w_<class>` and `energy.p_tx_w_<class>` next to the
current values. It needs at least 2 samples per class, skips the trusted local worker and charging
devices, and **never edits the configuration**. The team chooses the values, puts them in the
config, and records them (with the runs used) in `DECISIONS.md`.

## 8. Real-device checklist (final manual test session, Phase 14)

Tick each item and write the results into `OBSERVATIONS.md` (one entry per surprise) and the
Phase 14 manual test plan.

**Before the session (laptop)**

- [ ] `python scripts/phase_gate.py --phase "$(cat .phase)"` passes on the laptop used.
- [ ] Network chosen and written down: router or hotspot name, whether clients are isolated.
- [ ] WSL users: mirrored networking on (section 6), or the port forward set up.
- [ ] `python -m mdc.coordinator --diag`: a reachable LAN address, ports free, firewall hints
      applied, test beacon sent. Write down the fingerprint.
- [ ] `scripts/package_worker.sh`: write down the SHA-256.

**Each phone**

- [ ] Termux and Termux:API from F-Droid; Termux:API permissions; battery Unrestricted.
- [ ] Zip downloaded with `curl`, `sha256sum -c` prints OK and the hash matches the one written
      down; HTTP server stopped afterwards.
- [ ] Enrolled by QR (`enroll --name phone-X --qr`, `termux-clipboard-get > phone-X.join && chmod 600 phone-X.join`).
- [ ] `sh scripts/termux_setup.sh` ran; `termux-battery-status` returns JSON.
- [ ] `python -m mdc.cli reference --check-hash` prints `MATCH` on the phone's ARM CPU (same
      pinned hash as the laptop). A `MISMATCH` stops the session: record the phone model,
      Android version, Python and numpy versions.
- [ ] `python -m mdc.worker --diag --join-file phone-X.join`: battery read, beacon heard (or note
      that `--coordinator` is needed), TLS pin ok.
- [ ] Phone model, Android version, battery level and screen state written down.

**Run (watch both consoles)**

- [ ] Start the coordinator, then each worker with
      `--join-file phone-X.join --device-class phone --battery termux`.
- [ ] Coordinator console: `ACCEPT`, `HELLO` with `cls=phone` and a battery %, `WELCOME`,
      `PROBE`/`PROBE_ACK` with a plausible bandwidth, `STATE PROBING→ACTIVE`, then regular
      `HEARTBEAT` lines with the RTT.
- [ ] Phone console: `CONNECT`, `TLS pin=ok`, `HELLO`, `WELCOME`, then `TASK_ASSIGN` and
      `TASK_RESULT` lines while the job runs.
- [ ] Run a job (`--run-job --wait-workers N`, or from the dashboard on the laptop). Output
      correct; `report.json` has `energy_meas_j` for the unplugged phones.
- [ ] **Walk a phone out of range** during a job: the coordinator shows `STATE …→SUSPECT` (after
      about 3 s without a pong) and `→DEAD` (about 6 s), `DISCONNECT … requeue=N` and `RETRY`
      lines; the job still finishes with correct output. Walk back: the phone reconnects by
      itself and is ACTIVE again. Note the distance, the times and the reconnect delay.
- [ ] Turn a phone's screen on for one run and off for the next; compare `energy_meas_j`.
- [ ] Lock one phone (screen off, notification kept): it keeps working. Then swipe Termux away
      and see what the vendor's battery manager does; record it.
- [ ] Revoke one phone mid-session (`python -m mdc.cli revoke --name phone-X`): its session closes
      at once and it cannot reconnect.

**What to record in OBSERVATIONS.md**

- [ ] Every connection problem and the fix (firewall, isolation, beacons, wrong interface).
- [ ] RTT and bandwidth per phone at different distances; behaviour at the edge of range.
- [ ] Measured vs predicted energy, screen state, idle baseline.
- [ ] Android killing or throttling Termux (vendor, setting that fixed it).
- [ ] Whether the paper's model captures each effect (see the template at the top of the file).

**After the session**

- [ ] `python -m mdc.cli calibrate-energy --runs runs/`; chosen values recorded in `DECISIONS.md`.
- [ ] `termux-wake-unlock` on every phone; join files deleted from phones that are not kept as
      workers, and those devices revoked.
