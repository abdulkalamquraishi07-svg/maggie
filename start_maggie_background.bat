@echo off
rem Runs Maggie with no console window, logging to maggie.log. Used by the login shortcut.
cd /d "%~dp0"
rem Keep the log small: past 5 MB, the old log becomes maggie.old.log
if exist maggie.log for %%A in (maggie.log) do if %%~zA GTR 5000000 move /y maggie.log maggie.old.log >nul
set COQUI_TOS_AGREED=1
set PYTHONIOENCODING=utf-8
set PYTHONUNBUFFERED=1
echo ===== Maggie started %date% %time% ===== >> maggie.log
".venv\Scripts\python.exe" -m maggie.main >> maggie.log 2>&1
