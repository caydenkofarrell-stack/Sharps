# Registers a daily Windows Task Scheduler job that runs the clip pipeline.
# Usage (from a terminal in this folder):
#   powershell -ExecutionPolicy Bypass -File register_daily_task.ps1 -Time "06:00"

param(
    [string]$Time = "06:00",
    [string]$TaskName = "UncommonHoursClips"
)

$ErrorActionPreference = "Stop"
$bat = Join-Path $PSScriptRoot "run_pipeline.bat"

$action = New-ScheduledTaskAction -Execute $bat
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -Description "Uncommon Hours: pull sources and cut clips daily" -Force

Write-Host "Registered task '$TaskName' to run daily at $Time." -ForegroundColor Green
Write-Host "Remove it later with:  Unregister-ScheduledTask -TaskName $TaskName" -ForegroundColor Yellow
