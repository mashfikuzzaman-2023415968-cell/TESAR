# Security design

Written from spec Section S during Phase 1 and kept up to date by every phase.

## Phase 0 controls (in place)

- **Fail-closed configuration** (`mdc/common/config.py`): unknown keys (with a "did you mean"
  suggestion), wrong types and out-of-range values are errors. Insecure combinations are refused:
  `security.tls: false` without `--insecure-dev` or on a non-loopback bind; `dashboard.demo_controls`
  without `security.lab_mode`; a non-loopback dashboard while `security.tls` is false.
- **Private state directory** (`mdc/common/statedir.py`): `0700` directories, atomic `0600` secret
  files, refusal of group/world-readable secret files, symlinked or foreign-owned state directories.
- **Secret hygiene** (`mdc/common/redact.py`, `mdc/common/safe_names.py`): secret-named fields
  (matched by name components), join codes and PEM private keys are masked in logs, config dumps
  and console network lines; peer-supplied strings are stripped of control characters and truncated.
- **Console network log** (`mdc/common/netlog.py`): never prints payload bytes or secrets; repeated
  warnings are collapsed so a flood cannot spam the console.
- **Static gates**: forbidden-pattern scanner (`scripts/check_forbidden.py`), worker isolation
  (`scripts/check_worker_isolation.py`), lab requirements check (`scripts/check_requirements.py`),
  bandit, ruff security rules, pinned and hashed dependencies audited with pip-audit.
