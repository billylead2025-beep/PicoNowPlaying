@echo off
REM PicoNowPlaying PC bridge launcher (uses the venv setup.ps1 created).
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" now_playing_bridge.py %*
) else (
    echo No venv found - running setup first...
    powershell -NoProfile -ExecutionPolicy Bypass -File ".\setup.ps1"
    ".venv\Scripts\python.exe" now_playing_bridge.py %*
)
pause
