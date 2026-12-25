@echo off
setlocal
cd /d "%~dp0"

echo ============================================
echo BTCUSDT 51k reversal audit - local 1m chart
echo ============================================
echo Fetching closed 1m candles from Binance USD-M public API.
echo No API key is required. No database write or GitHub upload is performed.
echo.

where py >nul 2>nul
if not errorlevel 1 (
    py -3 build_51k_reversal_audit.py
) else (
    python build_51k_reversal_audit.py
)

if errorlevel 1 (
    echo.
    echo Audit failed. Check Binance API connectivity and the message above.
    pause
    exit /b 1
)

if exist "%~dp0local_replay_reports\BTCUSDT_51K_REVERSAL_AUDIT.html" (
    echo.
    echo Opening local HTML report...
    start "" "%~dp0local_replay_reports\BTCUSDT_51K_REVERSAL_AUDIT.html"
) else (
    echo Report file was not created at the expected location.
    pause
    exit /b 1
)
exit /b 0
