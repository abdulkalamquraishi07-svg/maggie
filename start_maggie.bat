@echo off
cd /d "%~dp0"
set COQUI_TOS_AGREED=1
set PYTHONIOENCODING=utf-8
set PYTHONUNBUFFERED=1
".venv\Scripts\python.exe" -m maggie.main
pause
