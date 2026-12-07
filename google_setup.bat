@echo off
rem Connect Maggie to Google Calendar and Gmail (one time). See README.md, "Google Calendar and Gmail".
cd /d "%~dp0"
".venv\Scripts\python.exe" google_setup.py
