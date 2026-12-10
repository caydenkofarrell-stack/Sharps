#!/bin/bash
# Run one full pull -> cut pass (Mac). Double-click, or schedule it with launchd/cron.
cd "$(dirname "$0")"
PY=".venv/bin/python"; [ -x "$PY" ] || PY="python3"
exec "$PY" orchestrator.py --once
