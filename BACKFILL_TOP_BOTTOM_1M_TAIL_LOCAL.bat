@echo off
setlocal EnableExtensions
title Binance 1.0 - Backfill Top-Bottom 1M Tail
pushd "%~dp0"

echo ============================================================
echo       BINANCE 1.0 - TOP/BOTTOM FUTURES 1M TAIL BACKFILL
echo ============================================================
echo.
echo Source: Binance USD-M Futures public Klines (no API key).
echo Database: market_database_local (local monthly SQLite).
echo Existing candles are checked and never overwritten.
echo.
echo Tail coverage required by the current 6-hour Replay audit:
echo   Start inclusive: 2026-12-26 13:07 UTC
echo   End exclusive:   2026-12-26 21:38 UTC
echo   Expected candles: 511
echo.
echo This completes 1M coverage through the latest possible 6-hour
echo execution window after the final closed Replay 15M candle.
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
echo Downloading and validating missing 1M tail candles...
py -3 "backfill_top_bottom_1m.py" --root "%CD%" --start "2026-12-26T13:07:00Z" --end-exclusive "2026-12-26T21:38:00Z" --report "local_replay_reports\TOP_BOTTOM_1M_TAIL_BACKFILL_REPORT.json"
if errorlevel 1 (
  echo.
  echo [ERROR] 1M tail backfill did not complete. Read the error above.
  pause
  popd
  exit /b 1
)

echo.
echo Tail backfill completed. Verify:
echo   local_replay_reports\TOP_BOTTOM_1M_TAIL_BACKFILL_REPORT.json
echo Continue only when status is COMPLETE and missing_minutes_after_backfill is 0.
echo Then run SELF_TEST_top_bottom_shadow.bat and RUN_TOP_BOTTOM_EXECUTION_AUDIT_LOCAL.bat.
echo.
pause
popd
exit /b 0
