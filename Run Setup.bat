@echo off
REM Double-click this to run setup-windows.ps1 as Administrator with the window
REM kept open. It self-elevates (you'll get a UAC "Yes?" prompt) and stays open
REM so you can read the output or any error.

REM Are we already elevated?
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Requesting administrator rights...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

REM Elevated: run the PowerShell setup from this same folder, window stays open.
powershell -NoProfile -ExecutionPolicy Bypass -NoExit -File "%~dp0setup-windows.ps1"
