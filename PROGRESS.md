# Progress

One section per phase: owner, branch, what was built, what was tested, the gate table and known
issues. The gate appends/replaces its summary block for each phase automatically.

| Phase | Owner | Branch | Status |
|---|---|---|---|
| 0 | Taeen | `phase-00-skeleton` | done |
| 1 | Taeen | `phase-01-protocol-auth` | — |
| 2 | Taeen | `phase-02-tasks-dag` | — |
| 3 | Taeen | `phase-03-worker` | — |
| 4 | Taeen | `phase-04-coordinator-core` | — |
| 5 | Taeen | `phase-05-failure-recovery` | — |
| 6 | Taeen | `phase-06-netest-chunking` | — |
| 7 | Taeen | `phase-07-reputation` | — |
| 8 | Sara | `phase-08-energy` | — |
| 9 | Sara | `phase-09-tesar-policies` | — |
| 10 | Sara | `phase-10-verification` | — |
| 11 | Sara | `phase-11-dashboard` | — |
| 12 | Sara | `phase-12-deployment` | — |
| 13 | Sara | `phase-13-experiments` | — |
| 14 | Sara | `phase-14-final` | — |

---

## Phase 0 — Project skeleton, config, logging, quality and security tooling

**Owner:** Taeen · **Branch:** `phase-00-skeleton`

### Built
- Full repository layout (Section 3) with a docstring placeholder for every later module.
- `configs/default.yaml` and `mdc/common/config.py`: dataclass defaults equal to the YAML, deep
  merge, `--set` overrides, a CLI-flag layer (`--bind`/`--port`/...), unknown-key errors with
  "did you mean" suggestions, type and range validation, `check_security`, `dump_effective`.
- `mdc/common/netlog.py`: the console network logger for lab requirement R6 (timestamped NET lines,
  arrows with ASCII fallback, quiet/normal/verbose, colour rules incl. `NO_COLOR`, throttling of
  repeated warnings, redaction and sanitisation, optional rotating file, CLI helpers).
- Shared modules: `events.py` (JSONL events, 1000-event ring, subscribers), `ewma.py`, `ids.py`,
  `timeutil.py` (`wait_event`), `statedir.py`, `logging_setup.py`, `redact.py`, `safe_names.py`.
- Tooling: `scripts/phase_gate.py` (all 18 steps), `check_forbidden.py`, `check_worker_isolation.py`,
  `check_requirements.py` (R1/R2/R6), `make_test_images.py`; pre-commit; CI on Python 3.11 and 3.12;
  hashed universal lock files.
- Test helpers: `tests/conftest.py` (state dir, free port, LAN IP, asyncio leak guard, gate results
  writer), `tests/helpers/netlog_capture.py`, `tests/helpers/procs.py`.

### Tested
See `docs/TESTING.md` (Phase 0). Manual check: a coloured and a plain NET line printed by
`NetLog('coord', 'normal', 'always')` / `'never'`.

### Known issues
None.

<!-- gate:phase-0 -->
#### Gate run — Phase 0

**PHASE 0 GATE: PASS** — 2026-12-19T17:17:38+00:00 — branch `phase-00-skeleton` — Python 3.12.15

| Step | Status | Time | Notes |
|---|---|---|---|
| 1 environment | PASS | 0.6s | Python 3.12.15; tools ok; branch phase-00-skeleton |
| 2 compile | PASS | 0.0s | mdc, scripts, experiments, tests |
| 3 format | PASS | 0.0s | formatted |
| 4 lint | PASS | 0.0s | E,F,W,I,B,UP,S,SIM,C4,RUF,ASYNC,PL clean |
| 5 types | PASS | 0.1s | mypy clean |
| 6 sast | PASS | 0.2s | no medium/high findings |
| 7 forbidden | PASS | 0.1s | clean; 1 reviewed exemption(s) |
| 8 isolation | PASS | 0.0s | worker side = stdlib + numpy |
| 9 requirements | PASS | 0.1s | R1 R2 R6 PASS (R3-R5 by tests) |
| 10 dep-audit | PASS | 0.3s | no known vulnerabilities |
| 11 unit+prop+integ | PASS | 5.6s | coverage 98.3% (threshold 70%) |
| 12 security | PASS | 1.4s | security suite green |
| 13 e2e | SKIP | 0.0s | e2e tests start at Phase 4 |
| 14 perf/soak | SKIP | 0.0s | perf from Phase 9, soak at Phase 14 |
| 15 critical-cov | SKIP | 0.0s | no security-critical module due yet (first ones in Phase 1) |
| 16 skip-guard | PASS | 0.0s | 458 test cases, 0 skipped (all known); 208 test functions, +208 this phase (min 80) |
| 17 phase-checks | PASS | 0.0s | P0: config ok; 4 images; state dir 0700 / files 0600; NetLog format ok |

- Coverage: 98.3%
- Test functions: 208 (+208 this phase); test cases run: 458
<!-- /gate:phase-0 -->
