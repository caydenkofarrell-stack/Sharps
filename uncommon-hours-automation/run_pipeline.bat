@echo off
REM Run one full pull -> cut pass. Point Windows Task Scheduler at this file.
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" orchestrator.py --once
) else (
    python orchestrator.py --once
)
