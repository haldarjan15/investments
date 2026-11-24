@echo off
REM ============================================================
REM  Portfolio Dashboard - one-click launcher
REM  Double-click this file to start the app and open it.
REM ============================================================
title Portfolio Dashboard
cd /d "%~dp0"

REM Use the Windows Python launcher when available; some machines expose
REM python only through the Microsoft Store alias, which does not work here.
set "PY_CMD="
where py >nul 2>nul
if not errorlevel 1 set "PY_CMD=py"
if not defined PY_CMD (
  where python >nul 2>nul
  if not errorlevel 1 set "PY_CMD=python"
)
if not defined PY_CMD (
  echo Python was not found on this machine.
  echo Install Python 3 and make sure the Windows launcher is available,
  echo or run this manually from a terminal: py app.py
  pause
  exit /b 1
)

REM Ensure dependencies are installed (first run only).
%PY_CMD% -c "import flask, yfinance, pdfplumber" 2>nul
if errorlevel 1 (
  echo Installing dependencies ^(first run only^)...
  %PY_CMD% -m pip install -r requirements.txt
)

REM Find this PC's LAN IP so the URL printed below works from a phone too.
set "LAN_IP="
for /f "tokens=2 delims=:" %%A in ('ipconfig ^| findstr /r /c:"IPv4 Address"') do (
  if not defined LAN_IP set "LAN_IP=%%A"
)
if defined LAN_IP set "LAN_IP=%LAN_IP:~1%"

REM Open the browser a few seconds after the server starts.
start "" cmd /c "timeout /t 3 /nobreak >nul & start """" http://127.0.0.1:5000"

echo.
echo   Portfolio Dashboard running at http://127.0.0.1:5000
if defined LAN_IP (
  echo   On your phone ^(same WiFi^): http://%LAN_IP%:5000
  echo   Open that link in Chrome, then menu ^> "Add to Home screen" to install it
  echo   like an app.
)
echo   Keep this window open. Press Ctrl+C to stop.
echo.
%PY_CMD% app.py --lan
