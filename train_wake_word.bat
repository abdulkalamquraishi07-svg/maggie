@echo off
rem Teach Maggie "Hey Maggie" from your voice (about 3 minutes). Quit Maggie first (right-click her, Quit Maggie).
rem To improve "Hey Jarvis" instead:  train_wake_word.bat hey_jarvis
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
".venv\Scripts\python.exe" train_wake.py %1
