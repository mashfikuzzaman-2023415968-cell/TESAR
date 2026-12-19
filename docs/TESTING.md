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
