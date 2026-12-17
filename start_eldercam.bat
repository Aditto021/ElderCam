@echo off
rem Starts ElderCam in the background (it keeps running and restarts itself if anything fails),
rem then opens the dashboard. Closing the browser does NOT stop monitoring; use stop_eldercam.bat.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo ElderCam is not installed yet. See README.md, section "Install".
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m eldercam start
echo Opening the dashboard in a few seconds...
timeout /t 6 /nobreak >nul
start "" http://localhost:8000
