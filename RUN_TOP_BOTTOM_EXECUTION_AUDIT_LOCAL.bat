@echo off
setlocal EnableExtensions
title Binance 1.0 - Sweep-Reclaim Execution Audit
pushd "%~dp0"

echo ============================================================
echo       BINANCE 1.0 - SWEEP/RECLAIM EXECUTION AUDIT
echo ============================================================
echo.
echo Research-only Replay audit. No orders are placed and no live
echo Entry/SL/TP authority is changed.
echo.

set "REPLAY=binance_replay_reports\BTCUSDT_LATEST_REPLAY.csv"
set "DBROOT=market_database_local"
set "START=2026-11-25T00:00:00Z"
set "END=2026-12-25T23:45:00Z"
set "DATA_CUTOFF=2026-12-25T23:59:59.999Z"
set "OUTPUT=local_replay_reports\TOP_BOTTOM_EXECUTION_AUDIT.json"
set "TRADES=local_replay_reports\TOP_BOTTOM_EXECUTION_TRADES.csv"

if not exist "%REPLAY%" (
  echo [ERROR] Missing Replay CSV: %REPLAY%
  echo Run/export the latest Binance Replay first.
  pause
  popd
  exit /b 2
)

if not exist "%DBROOT%" (
  echo [INFO] Default monthly DB folder not found: %DBROOT%
  set /p "DBROOT=Enter the market_database_local folder or a 1M SQLite DB file: "
)
if not exist "%DBROOT%" (
  echo [ERROR] Database path does not exist: %DBROOT%
  echo Ensure monthly BTCUSDT Futures 1M candles are available locally.
  pause
  popd
  exit /b 3
)

echo Replay: %REPLAY%
echo 1M DB:  %DBROOT%
echo.
set /p "START_INPUT=Start UTC [2026-11-25T00:00:00Z]: "
if defined START_INPUT set "START=%START_INPUT%"
set /p "END_INPUT=Last event UTC [2026-12-25T23:45:00Z]: "
if defined END_INPUT set "END=%END_INPUT%"
echo Market-data cutoff: %DATA_CUTOFF% (inclusive; no Dec 26 candles)

if not exist "local_replay_reports" mkdir "local_replay_reports"

where py >nul 2>&1
if not errorlevel 1 goto run_py
where python >nul 2>&1
if errorlevel 1 goto no_python

echo.
echo Running execution benchmark with Python...
python "audit_top_bottom_shadow.py" --replay-csv "%REPLAY%" --archive-db "%DBROOT%" --start "%START%" --end "%END%" --data-cutoff "%DATA_CUTOFF%" --horizon-hours 6 --stop-buffer-multipliers 1,2,3 --output "%OUTPUT%" --trades-csv "%TRADES%"
set "AUDIT_EXIT=%ERRORLEVEL%"
goto finish

:run_py
echo.
echo Running execution benchmark with Python Launcher...
py -3 "audit_top_bottom_shadow.py" --replay-csv "%REPLAY%" --archive-db "%DBROOT%" --start "%START%" --end "%END%" --data-cutoff "%DATA_CUTOFF%" --horizon-hours 6 --stop-buffer-multipliers 1,2,3 --output "%OUTPUT%" --trades-csv "%TRADES%"
set "AUDIT_EXIT=%ERRORLEVEL%"
goto finish

:no_python
echo [ERROR] Python 3 was not found.
echo Install Python 3 and enable the Python Launcher or PATH option.
set "AUDIT_EXIT=4"
goto finish

:finish
echo.
if "%AUDIT_EXIT%"=="0" (
  echo ============================================================
  echo             EXECUTION AUDIT COMPLETED
  echo ============================================================
  echo JSON: %OUTPUT%
  echo CSV:  %TRADES%
) else (
  echo ============================================================
  echo                EXECUTION AUDIT FAILED
  echo ============================================================
  echo Exit code: %AUDIT_EXIT%
  echo Check the error above and send it for diagnosis.
)
echo.
pause
popd
exit /b %AUDIT_EXIT%
