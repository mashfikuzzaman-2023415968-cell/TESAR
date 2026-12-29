# Contributing

Bug reports, questions and small improvements are welcome. For a larger change, please open an issue
first. Report security problems privately: see [SECURITY.md](SECURITY.md).

## Set up

```bash
python3 -m venv .venv && source .venv/bin/activate      # Python 3.11 or newer
pip install -r requirements-dev.txt
python scripts/make_test_images.py
pip install pre-commit && pre-commit install          # optional: quick checks before every commit
```

## Before you open a pull request

```bash
ruff format . && ruff check . && mypy                   # seconds
pytest -m "not e2e and not soak and not perf"           # a few minutes
python scripts/phase_gate.py --phase "$(cat .phase)"    # everything CI runs, 10 to 15 minutes
```

The gate updates `PROGRESS.md` and `tests/gate_baseline.json`; leave those two out of your commit
unless the change is about them.

## Rules

- **Networking uses the standard library only,** and the worker needs nothing but Python and numpy. The
  gate checks both.
- **Every behaviour change needs a test.** Tests are never skipped or weakened to make the gate pass.
- **Never commit join files, keys, tokens, or packet captures.**
- **Record choices that are not obvious** in [DECISIONS.md](DECISIONS.md), with the reason.
- **Report results honestly:** the number of runs, the spread, and what did not work.

How the parts fit together: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). What each test covers:
[docs/TESTING.md](docs/TESTING.md).
