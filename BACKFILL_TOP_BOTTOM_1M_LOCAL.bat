@echo off
setlocal EnableExtensions
title Binance 1.0 - Backfill Top-Bottom 1M
pushd "%~dp0"

echo ============================================================
echo       BINANCE 1.0 - TOP/BOTTOM FUTURES 1M BACKFILL
echo ============================================================
echo.
echo Source: Binance USD-M Futures public Klines (no API key).
echo Database: market_database_local (local monthly SQLite).
echo Existing candles are checked and never overwritten.
echo.
echo Target UTC range (incremental; no Dec 26 candles):
echo   Start inclusive: 2026-12-17 00:46
echo   End exclusive:   2026-12-26 00:00
echo.
echo Close Binance 1.0 before writing to the local database.
echo Press Ctrl+C to cancel, or any key to continue.
pause >nul
echo.
echo Running offline safety self-test...
py -3 "SELF_TEST_top_bottom_1m_backfill.py"
if errorlevel 1 (
  echo.
  echo [ERROR] Backfill self-test failed. No historical data was fetched.
  pause
  popd
  exit /b 1
)
echo.
echo Downloading and validating missing historical 1M candles...
py -3 "backfill_top_bottom_1m.py" --root "%CD%"
if errorlevel 1 (
  echo.
  echo [ERROR] 1M backfill did not complete. Read the error above.
  pause
  popd
  exit /b 1
)
echo.
echo Backfill command finished. Check local_replay_reports\TOP_BOTTOM_1M_BACKFILL_REPORT.json
echo If status is PARTIAL, do not run the Execution Audit yet.
echo.
pause
popd
exit /b 0
