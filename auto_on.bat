@echo off
rem Turn on the weekday 20:30 automatic update (Windows Task Scheduler).
rem Keep this file ASCII-only (see update.bat).
setlocal
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
if not exist ".venv\Scripts\python.exe" goto noenv
".venv\Scripts\python.exe" fetcher\auto.py on
pause
exit /b 0

:noenv
echo [ERROR] Please run update.bat once first.
pause
exit /b 1
