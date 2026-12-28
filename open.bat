@echo off
rem Open the page without updating data. Starts the intraday chart helper first.
rem Keep this file ASCII-only (see update.bat).
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" goto noenv
start "" ".venv\Scripts\pythonw.exe" fetcher\minute.py
start "" "%~dp0index.html"
exit /b 0

:noenv
echo [ERROR] Please run update.bat once first.
pause
exit /b 1
