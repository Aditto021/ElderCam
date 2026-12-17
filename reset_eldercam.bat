@echo off
rem Double-click to reset ElderCam accounts (forgotten login) or everything. Close ElderCam first.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo ElderCam is not installed yet. See README.md, section "Install".
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m eldercam reset
pause
