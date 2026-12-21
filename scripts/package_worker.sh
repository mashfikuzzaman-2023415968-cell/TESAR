#!/bin/sh
# Thin wrapper around scripts/package_worker.py (the logic lives in Python so it is unit-tested).
# Builds dist/mdc-worker.zip deterministically and prints its SHA-256 and the phone commands.
set -e
cd "$(dirname "$0")/.."
if [ -x .venv/bin/python ]; then PY=.venv/bin/python; else PY=python3; fi
exec "$PY" scripts/package_worker.py "$@"
