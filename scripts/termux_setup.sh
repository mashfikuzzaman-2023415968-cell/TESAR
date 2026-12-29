#!/bin/sh
# Run inside Termux on the phone, from the unzipped worker folder: installs what a worker needs
# (Python and numpy only) and keeps the CPU awake while the worker runs.
set -e
pkg update -y && pkg upgrade -y
pkg install -y python python-numpy termux-api unzip
termux-wake-lock            # keep CPU awake while worker runs
set +e                      # the battery check is informative only
echo "Install the Termux:API app (F-Droid) if termux-battery-status fails"
termux-battery-status || true
echo "Next: python -m mdc.worker --diag --join-file phone-a.join"
echo "Or use the menu:  sh scripts/termux_menu.sh   (home-screen button: add the word install)"
