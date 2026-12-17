@echo off
rem Troubleshooting: runs ElderCam in this window so you can read its messages.
rem Stop the background ElderCam first (stop_eldercam.bat), otherwise port 8000 is busy.
cd /d "%~dp0"
".venv\Scripts\python.exe" -m eldercam
pause
