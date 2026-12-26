#!/usr/bin/env bash
# Jaw Crusher Monitor - Linux runner.
#   ./run_linux.sh            backend + kiosk screen (launcher, fullscreen Chromium)
#   ./run_linux.sh --windowed backend + normal window (for testing)
#   ./run_linux.sh --backend  backend only (open http://127.0.0.1:8000 yourself)
cd "$(dirname "$(readlink -f "$0")")" || exit 1
PY=./venv/bin/python; [ -x "$PY" ] || PY=python3
case "$1" in
  --backend) exec "$PY" start.py ;;
  --windowed) exec "$PY" launcher/launcher.py --windowed ;;
  *) exec "$PY" launcher/launcher.py ;;
esac
