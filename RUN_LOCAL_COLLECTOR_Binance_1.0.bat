@echo off
setlocal EnableExtensions
pushd "%~dp0"
title Binance 1.0 - Market Collector + GitHub DB Backup

echo ============================================================
echo             BINANCE 1.0 - LOCAL MARKET COLLECTOR
echo ============================================================
echo.
echo This runs Binance API collection from this Windows network.
echo It restores recent monthly SQLite partitions from GitHub Releases first.
echo New and updated monthly SQLite partitions are synced back to GitHub Releases.
echo The token is read from github_token.dpapi saved by Binance 1.0.
echo Local SQLite remains the working copy; GitHub Releases is the backup.
echo.
if not exist "%~dp0binance_market_collector.py" (
  echo [ERROR] Missing binance_market_collector.py. Run UPDATE_Binance_1.0.bat first.
  pause
  popd
  exit /b 1
)

set "PYEXE="
where py >nul 2>&1
if not errorlevel 1 (
  for %%V in (3.14 3.13 3.12 3.11) do (
    if not defined PYEXE (
      py -%%V -c "import sys,struct; raise SystemExit(0 if struct.calcsize('P')==8 else 1)" >nul 2>&1
      if not errorlevel 1 (
        for /f "delims=" %%P in ('py -%%V -c "import sys;print(sys.executable)"') do set "PYEXE=%%P"
      )
    )
  )
)
if not defined PYEXE (
  where python >nul 2>&1
  if not errorlevel 1 (
    python -c "import sys,struct; v=sys.version_info; raise SystemExit(0 if struct.calcsize('P')==8 and (3,11)<=v[:2]<(3,15) else 1)" >nul 2>&1
    if not errorlevel 1 (
      for /f "delims=" %%P in ('python -c "import sys;print(sys.executable)"') do set "PYEXE=%%P"
    )
  )
)
if not defined PYEXE (
  echo [ERROR] Python 3.11-3.14 64-bit was not found.
  pause
  popd
  exit /b 1
)

echo Python: %PYEXE%
"%PYEXE%" --version
echo.
echo Starting collector with GitHub monthly DB restore/sync. First run may backfill 7 days of 1m candles
echo and up to 30 days of higher-timeframe history.
echo OI and Top Trader APIs retain only a limited recent history window.
echo.
"%PYEXE%" "%~dp0binance_market_collector.py" --bootstrap-days-1m 7 --bootstrap-days-ohlc 30
set "COLLECTOR_EXIT=%ERRORLEVEL%"
echo.
if "%COLLECTOR_EXIT%"=="0" (
  echo Collector process completed. Review the JSON above:
  echo   status=SUCCESS means no dataset failures were reported.
  echo   status=PARTIAL means review each dataset status and error.
) else (
  echo [ERROR] Collector exited with code %COLLECTOR_EXIT%.
)
echo.
echo Press any key to close this window...
pause >nul
popd
exit /b %COLLECTOR_EXIT%
