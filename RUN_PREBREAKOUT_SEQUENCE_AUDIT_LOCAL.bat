@echo off
setlocal EnableExtensions
title Binance 1.0 - Pre-Breakout Sequence Audit
pushd "%~dp0"

echo ============================================================
echo       PRE-BREAKOUT SEQUENCE AUDIT - OFFLINE
echo ============================================================
echo.
echo Reads the existing 1M Watch audit JSON only.
echo No SQLite access, market download, or live trading logic change.
echo.

if not exist "local_replay_reports\BTCUSDT_PREBREAKOUT_WATCH_1M_AUDIT.json" (
  echo [ERROR] Missing local_replay_reports\BTCUSDT_PREBREAKOUT_WATCH_1M_AUDIT.json
  echo Run RUN_PREBREAKOUT_WATCH_1M_AUDIT_LOCAL.bat first.
  pause
  popd
  exit /b 1
)

echo Running deterministic self-tests...
py -3 SELF_TEST_prebreakout_sequence_audit.py
if errorlevel 1 (
  echo [ERROR] Sequence audit self-test failed. No report was generated.
  pause
  popd
  exit /b 1
)

echo.
echo Building chronological sequence report...
py -3 build_prebreakout_sequence_audit.py --input "local_replay_reports\BTCUSDT_PREBREAKOUT_WATCH_1M_AUDIT.json" --output "local_replay_reports\BTCUSDT_PREBREAKOUT_SEQUENCE_AUDIT.json"
if errorlevel 1 (
  echo [ERROR] Sequence audit failed.
  pause
  popd
  exit /b 1
)

echo.
echo ============================================================
echo                 SEQUENCE AUDIT COMPLETE
echo ============================================================
echo Output:
echo local_replay_reports\BTCUSDT_PREBREAKOUT_SEQUENCE_AUDIT.json
echo.
pause
popd
exit /b 0
