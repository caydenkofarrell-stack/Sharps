#!/bin/bash
# Start the Uncommon Hours review dashboard (Mac). Double-click in Finder.
# Uses port 5050 because macOS AirPlay Receiver already sits on port 5000.
cd "$(dirname "$0")"
export UH_PORT="${UH_PORT:-5050}"
PY=".venv/bin/python"; [ -x "$PY" ] || PY="python3"
(sleep 2 && open "http://localhost:$UH_PORT") &
exec "$PY" dashboard.py
