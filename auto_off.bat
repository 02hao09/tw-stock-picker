@echo off
rem Turn off the automatic update.
rem Keep this file ASCII-only (see update.bat).
setlocal
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
if not exist ".venv\Scripts\python.exe" goto noenv
".venv\Scripts\python.exe" fetcher\auto.py off
pause
exit /b 0

:noenv
echo [ERROR] Please run update.bat once first.
pause
exit /b 1
