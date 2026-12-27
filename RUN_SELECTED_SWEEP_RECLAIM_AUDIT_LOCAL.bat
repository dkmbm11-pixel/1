@echo off
setlocal EnableExtensions
title Binance 1.0 - Selected Five Setup Sweep-Reclaim Audit
pushd "%~dp0"

echo ============================================================
echo       BTCUSDT - SELECTED FIVE SETUP SWEEP/RECLAIM AUDIT
echo ============================================================
echo.
echo This report includes five preselected setup groups and six episode records:
echo   SHORT 2026-11-27
echo   SHORT 2026-11-30 (04:14 UTC reference)
echo   SHORT 2026-11-30 (13:44 UTC reference)
echo   LONG  2026-12-05
echo   LONG  2026-12-16 (16:44 and 18:29 UTC kept as separate episodes)
echo.
echo No Dec 26 data or setup is included.
echo Explicit LONG 16/12 UTC anchors are preserved separately under one setup group.
echo The other setup groups use UTC date, side and proximity to the fixed
echo reference Entry price. TP/SL outcomes do not select the event.
echo.

set "AUDIT=local_replay_reports\TOP_BOTTOM_EXECUTION_AUDIT.json"
set "CONFIG=BTCUSDT_SELECTED_SWEEP_RECLAIM_COHORT.json"
set "SCRIPT=summarize_selected_sweep_reclaim.py"
set "OUTPUT=local_replay_reports\BTCUSDT_SELECTED_SETUP_AUDIT.json"
set "TRADES=local_replay_reports\BTCUSDT_SELECTED_SETUP_TRADES.csv"

if not exist "%AUDIT%" (
  echo [ERROR] Missing broad Execution Audit: %AUDIT%
  echo Run RUN_TOP_BOTTOM_EXECUTION_AUDIT_LOCAL.bat first.
  pause
  popd
  exit /b 2
)
if not exist "%CONFIG%" (
  echo [ERROR] Missing selected cohort config: %CONFIG%
  pause
  popd
  exit /b 3
)
if not exist "%SCRIPT%" (
  echo [ERROR] Missing selected cohort report builder: %SCRIPT%
  pause
  popd
  exit /b 4
)

where py >nul 2>&1
if not errorlevel 1 goto run_py
where python >nul 2>&1
if errorlevel 1 goto no_python

echo Building selected five-setup report...
python "%SCRIPT%" --audit-json "%AUDIT%" --config "%CONFIG%" --output "%OUTPUT%" --trades-csv "%TRADES%"
set "REPORT_EXIT=%ERRORLEVEL%"
goto finish

:run_py
echo Building selected five-setup report...
py -3 "%SCRIPT%" --audit-json "%AUDIT%" --config "%CONFIG%" --output "%OUTPUT%" --trades-csv "%TRADES%"
set "REPORT_EXIT=%ERRORLEVEL%"
goto finish

:no_python
echo [ERROR] Python 3 was not found.
set "REPORT_EXIT=5"

:finish
echo.
if "%REPORT_EXIT%"=="0" (
  echo ============================================================
  echo     SELECTED REPORT COMPLETED - 5 SETUPS / 6 EPISODES
  echo ============================================================
  echo JSON: %OUTPUT%
  echo CSV:  %TRADES%
) else (
  echo ============================================================
  echo              SELECTED REPORT FAILED
  echo ============================================================
  echo Exit code: %REPORT_EXIT%
  echo Read the error above and send it for diagnosis.
)
echo.
pause
popd
exit /b %REPORT_EXIT%
