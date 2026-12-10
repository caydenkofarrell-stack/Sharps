#!/bin/bash
# Uncommon Hours Clip Engine - one-time Mac setup
# Double-click this file in Finder, or from Terminal:  ./setup.command
set -e
cd "$(dirname "$0")"

echo "=== Uncommon Hours setup (Mac) ==="

# 1. Homebrew (used to install Python and FFmpeg)
if ! command -v brew >/dev/null 2>&1; then
    for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do
        [ -x "$b" ] && eval "$("$b" shellenv)"
    done
fi
have_brew() { command -v brew >/dev/null 2>&1; }

# 2. Python 3.11+ (the python3 that ships with macOS is too old)
find_python() {
    for c in python3.13 python3.12 python3.11 python3; do
        if command -v "$c" >/dev/null 2>&1 && \
           "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
            echo "$c"; return 0
        fi
    done
    return 1
}
PY="$(find_python || true)"
if [ -z "$PY" ] && have_brew; then
    echo "Python 3.11+ not found - installing with Homebrew..."
    brew install python@3.12
    PY="$(find_python || true)"
fi
if [ -z "$PY" ]; then
    echo "Python 3.11+ not found."
    echo "Install Homebrew from https://brew.sh (one command), then run this again."
    exit 1
fi
echo "Using $("$PY" --version)"

# 3. FFmpeg
if command -v ffmpeg >/dev/null 2>&1; then
    echo "FFmpeg found."
elif have_brew; then
    echo "FFmpeg not found - installing with Homebrew..."
    brew install ffmpeg
else
    echo "FFmpeg not found. Install Homebrew from https://brew.sh, then run this again."
    exit 1
fi

# 4. Virtual environment + packages
if [ ! -d ".venv" ]; then
    echo "Creating virtual environment (.venv)..."
    "$PY" -m venv .venv
fi
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt

# 5. Initialize database + run the health check
.venv/bin/python db.py
.venv/bin/python orchestrator.py --check || true

echo ""
echo "Setup done. Start the dashboard by double-clicking run_dashboard.command"
echo "Then drag a video onto http://localhost:5050"
