@echo off
rem Keep this file ASCII-only: cmd.exe mis-parses UTF-8 multibyte text in .bat files.
rem All messages (in Chinese) are printed by fetcher\bootstrap.py instead.
setlocal
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY goto nopython
%PY% fetcher\bootstrap.py %*
if errorlevel 1 goto failed
start "" "%~dp0index.html"
exit /b 0

:nopython
echo [ERROR] Python 3.9+ not found. Install it from https://www.python.org/downloads/
echo         and check "Add python.exe to PATH" during installation.
pause
exit /b 1

:failed
pause
exit /b 1
