@echo off
REM Double-click to run setup-windows.ps1 as Administrator, window kept open.
REM Uses the integrity-level check (reliable) instead of "net session", and a
REM one-shot guard so it can NEVER loop-relaunch itself.

REM Are we elevated? (S-1-16-12288 = High Mandatory Level = running as admin)
whoami /groups | find "S-1-16-12288" >nul 2>&1
if not errorlevel 1 goto :run

REM Not elevated. If we already tried once, stop instead of looping.
if "%~1"=="/elevated" (
    echo.
    echo Could not obtain administrator rights automatically.
    echo Right-click this file and choose "Run as administrator" instead.
    echo.
    pause
    exit /b 1
)

REM Relaunch elevated exactly once, passing the guard flag.
powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -ArgumentList '/elevated' -Verb RunAs"
exit /b

:run
powershell -NoProfile -ExecutionPolicy Bypass -NoExit -File "%~dp0setup-windows.ps1"
