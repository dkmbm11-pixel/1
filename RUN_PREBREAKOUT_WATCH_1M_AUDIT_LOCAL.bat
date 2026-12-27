@echo off
setlocal EnableExtensions
title Binance 1.0 - Pre-Breakout Watch 1M Audit
pushd "%~dp0"

echo ============================================================
echo       BINANCE 1.0 - PRE-BREAKOUT WATCH 1M AUDIT
echo ============================================================
echo.
echo Offline research only. Reads the monthly 1M SQLite DB in read-only mode.
echo No live detector, Entry, Stop, TP, alert, or order behaviour is changed.
echo.
set "REPLAY=binance_replay_reports\BTCUSDT_LATEST_REPLAY.csv"
set "DBROOT=market_database_local"
set "EXECUTION_AUDIT=local_replay_reports\TOP_BOTTOM_EXECUTION_AUDIT.json"
set "OUTPUT=local_replay_reports\BTCUSDT_PREBREAKOUT_WATCH_1M_AUDIT.json"

if not exist "%REPLAY%" (
  echo [ERROR] Missing Replay CSV: %REPLAY%
  echo Run/export the latest Binance Replay first.
  pause
  popd
  exit /b 2
)
if not exist "%DBROOT%" (
  echo [ERROR] Missing local monthly database: %DBROOT%
  echo Restore the 2026-11 and 2026-12 partitions or enter the correct DB path.
  set /p "DBROOT=1M SQLite DB folder or file: "
)
if not exist "%DBROOT%" (
  echo [ERROR] 1M database path not found: %DBROOT%
  pause
  popd
  exit /b 3
)
if not exist "%EXECUTION_AUDIT%" (
  echo [ERROR] Missing cutoff audit: %EXECUTION_AUDIT%
  echo Run RUN_TOP_BOTTOM_EXECUTION_AUDIT_LOCAL.bat first.
  pause
  popd
  exit /b 4
)

echo Replay: %REPLAY%
echo 1M DB:  %DBROOT%
echo Cutoff source: %EXECUTION_AUDIT%
echo Output: %OUTPUT%
echo.
echo Close Binance 1.0 before running to avoid simultaneous database activity.
echo Press Ctrl+C to cancel or any key to run the self-test and audit.
pause >nul

echo.
echo Running synthetic no-lookahead tests...
py -3 "SELF_TEST_prebreakout_watch_1m_audit.py"
if errorlevel 1 (
  echo [ERROR] Self-test failed. No audit report was written.
  pause
  popd
  exit /b 5
)

if not exist "local_replay_reports" mkdir "local_replay_reports"
echo.
echo Reading existing 1M candles and measuring Watch breakout paths...
py -3 "build_prebreakout_watch_1m_audit.py" --replay-csv "%REPLAY%" --archive-db "%DBROOT%" --execution-audit "%EXECUTION_AUDIT%" --output "%OUTPUT%"
if errorlevel 1 (
  echo [ERROR] 1M Watch audit failed. Check the diagnostic above.
  pause
  popd
  exit /b 6
)
echo.
echo PRE-BREAKOUT WATCH 1M AUDIT COMPLETED
echo JSON: %OUTPUT%
echo.
pause
popd
exit /b 0
