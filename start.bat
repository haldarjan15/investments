@echo off
REM ============================================================
REM  Portfolio Dashboard - one-click launcher
REM  Double-click this file to start the app and open it.
REM ============================================================
title Portfolio Dashboard
cd /d "%~dp0"

REM Ensure dependencies are installed (first run only).
python -c "import flask, yfinance" 2>nul
if errorlevel 1 (
  echo Installing dependencies ^(first run only^)...
  python -m pip install -r requirements.txt
)

REM Open the browser a few seconds after the server starts.
start "" cmd /c "timeout /t 3 /nobreak >nul & start """" http://127.0.0.1:5000"

echo.
echo   Portfolio Dashboard running at http://127.0.0.1:5000
echo   Keep this window open. Press Ctrl+C to stop.
echo.
python app.py
