# Testing

All tests run through the phase gate: `python scripts/phase_gate.py --phase N` (spec Section G).

| Layer | Location | Marker |
|---|---|---|
| Unit | `tests/test_*.py` | (none) |
| Property / fuzz | `tests/property/` | `property` |
| Integration | `tests/test_*.py` with loopback sockets | `integration` |
| End-to-end | `tests/test_e2e_*.py`, `tests/test_concurrency.py` | `e2e` |
| Security | `tests/security/` | `security` |
| Compliance (R1–R6) | `tests/test_requirements_compliance.py` | `compliance` |
| UI static | `tests/test_ui_static.py` | `ui` |
| Performance smoke | `tests/test_perf_smoke.py` | `perf` |
| Soak | `tests/test_soak.py` | `soak` |

Run one layer: `python -m pytest -m security`. Run everything except slow layers:
`python -m pytest -m "not e2e and not soak and not perf"`.

## Phase 0

- `tests/test_config.py` — defaults equal `configs/default.yaml`, merging, overrides, CLI layer,
  unknown keys with suggestions, type and range checks.
- `tests/test_common.py` — EWMA, ids, event log, logging setup, redaction, names, worker-side import
  isolation, cancellation-safe `wait_event` (300 start/stop cycles).
- `tests/test_netlog.py` — NET line format, arrows (Unicode and ASCII), levels, colour rules,
  redaction, sanitisation, throttling, file output, CLI helpers, the capture helper.
- `tests/test_requirements_compliance.py` — R1/R2/R6 static checks on the tree, every rule fires.
- `tests/security/test_sec_static.py`, `tests/security/test_sec_config.py` — scanners, bandit,
  insecure configuration combinations, state-directory permissions.

## Phase 1

- `tests/test_protocol.py` — round trip of every message type, byte-by-byte delivery, 10 MB over
  an in-memory stream and over real loopback TCP, frame limits checked after 12 bytes, strict JSON
  (NaN, Infinity, `1e999`, duplicate keys, huge integers, deep nesting), array packing, tampered
  payloads, decompression bomb with bounded memory.
- `tests/test_auth.py` — MAC construction, wrong secret/id/fingerprint, swapped nonces, domain
  separation.
- `tests/test_lan_ip.py` — detection order, unusable addresses, loopback fallback warning, the
  `LAN_IP` NET line at each level, the address written into join codes.
- `tests/security/test_sec_tls.py` — pin ok, wrong pin aborts before application data, impostor
  certificate, plaintext client, TLS < 1.2 refused, TLS timeout.
- `tests/security/test_sec_auth.py` — mutual authentication over real TLS, replay, reflection,
  wrong fingerprint, unknown/revoked/rotated devices, rogue coordinator, non-HELLO first message.
- `tests/security/test_sec_enrollment.py` — registry permissions, atomic writes, lock file,
  revoke/rotate, list hides secrets, tampered/oversize join codes, loose join-file permissions,
  certificates, the enrollment CLI.
- `tests/security/test_sec_validation.py` — every message schema, ids, arrays, task parameters,
  result validators, clamping.
- `tests/security/test_sec_secrets.py` — redaction by name components, join codes and PEM keys
  masked, LogRecordFactory catches records sent to foreign handlers, security log rules.
- `tests/property/test_fuzz_protocol.py`, `tests/property/test_fuzz_validation.py` — random bytes
  only ever raise the declared error types, never hang, peak memory bounded.

## Phase 2

- `tests/test_image_pipeline.py` — blur/Sobel against naive double-loop references on random
  images, constant images, shapes, parameter limits and exact types, deadlines, the pinned
  reference hash (and that one changed pixel changes it).
- `tests/test_tiling.py`, `tests/property/test_prop_tiling.py` — tiled output equals the reference
  byte for byte for random images, radii, iteration counts and chunkings (≥ 200 Hypothesis
  examples), grid geometry, invalid chunks.
- `tests/test_synthetic.py` — known digest, definition, determinism, parameter checks, deadline.
- `tests/test_dag.py` — readiness, invalidation cascades, epochs reject stale attempts,
  `replace_result`, final assembly, image loading limits.
- `tests/test_job_builder.py` — jobs from the configuration, task ids and dependencies, cost model,
  task limits, in-process runs on the real test images equal the reference, synthetic seeds and
  XOR, kernel outputs pass the result validators.
- `tests/test_tasks.py`, `tests/security/test_sec_kernels.py` — registry, cost model, benchmark,
  kernels refuse bad parameters even when called directly.
- `tests/test_cli.py` — `reference`, `--check-hash` (match, mismatch, no config, numpy-only run),
  `compare`, `bench`, one-line errors.

## Phase 3

- `tests/test_worker_units.py` — battery parsers (Termux incl. `UNPLUGGED`, sysfs incl. online
  mains = charging, mock drain), corruption (plausible, same shape/dtype, collusion key gives
  identical corruption), shaper math, fault settings, beacon parsing, limit tightening.
- `tests/test_worker_integration.py` — against a stub coordinator over real TLS: handshake,
  PINGs answered while computing, tasks, cancel, busy, limits, integrity, time limit, battery
  floor, probe and shaping, faults, CONTROL, reconnect after a restart, REJECT exit codes.
- `tests/test_worker_netlog.py` — the NET line for every step (normal, verbose, quiet), REJECT,
  PIN_FAIL then RECONNECT, DISCONNECT/RECONNECT, beacon fallback, beacon ignore reasons printed
  once, jittered and capped backoff, CLI flags and banner, a real worker process's console.
- `tests/security/test_sec_worker_safety.py` — join-file permissions, `--join-code` other than `-`
  refused, lab-mode gating, CONTROL ignored, unknown task kinds, oversize/rate-limited beacons,
  no listening TCP socket (Linux `/proc`), only its own logs written, root refusal, SIGTERM,
  `--diag` never prints secrets.
