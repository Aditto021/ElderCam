@echo off
rem Stops background monitoring. Fall detection and alerts are OFF until ElderCam is started again.
cd /d "%~dp0"
".venv\Scripts\python.exe" -m eldercam stop
pause
