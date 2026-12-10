# Uncommon Hours Clip Engine - one-time Windows setup
# Right-click this file -> "Run with PowerShell", or from a terminal:
#   powershell -ExecutionPolicy Bypass -File setup.ps1

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

Write-Host "=== Uncommon Hours setup ===" -ForegroundColor Yellow

# 1. Check Python
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    Write-Host "Python not found. Install Python 3.11+ from https://python.org and check 'Add Python to PATH'." -ForegroundColor Red
    exit 1
}
python --version

# 2. Check / install FFmpeg
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    Write-Host "FFmpeg not found - installing via winget..." -ForegroundColor Yellow
    winget install --id Gyan.FFmpeg -e --source winget
    Write-Host "You may need to open a NEW terminal for ffmpeg to appear on PATH." -ForegroundColor Yellow
} else {
    Write-Host "FFmpeg found." -ForegroundColor Green
}

# 3. Virtual environment + packages
if (-not (Test-Path ".venv")) {
    Write-Host "Creating virtual environment (.venv)..." -ForegroundColor Yellow
    python -m venv .venv
}
& ".\.venv\Scripts\python.exe" -m pip install --upgrade pip
& ".\.venv\Scripts\python.exe" -m pip install -r requirements.txt

# 4. Initialize database + run the health check
& ".\.venv\Scripts\python.exe" db.py
& ".\.venv\Scripts\python.exe" orchestrator.py --check

Write-Host ""
Write-Host "Setup done. Start the dashboard with:  .\run_dashboard.bat" -ForegroundColor Green
Write-Host "Then drag a video onto http://localhost:5000" -ForegroundColor Green
