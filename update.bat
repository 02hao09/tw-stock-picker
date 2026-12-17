@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8

if not exist ".venv\Scripts\python.exe" (
  echo [首次執行] 建立 Python 環境並安裝套件...
  python -m venv .venv || (echo 找不到 Python，請先安裝 Python 3.9 以上 & pause & exit /b 1)
  ".venv\Scripts\python.exe" -m pip install -q -r requirements.txt || (echo 套件安裝失敗 & pause & exit /b 1)
)

echo ============================================
echo  台股選股系統 資料更新
echo  建議在交易日 16:30 以後執行（三大法人資料公布後）
echo  第一次執行會補抓 3 年歷史，約 40 分鐘；中斷後重跑會接續
echo ============================================
".venv\Scripts\python.exe" fetcher\main.py %*
if errorlevel 1 (
  echo.
  echo 更新失敗，請查看上方訊息。
  pause
  exit /b 1
)
echo.
echo 更新完成，開啟 index.html ...
start "" "%~dp0index.html"
