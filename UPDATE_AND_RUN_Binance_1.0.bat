@echo off
setlocal
title Binance 1.0 - Update Only
cd /d "%~dp0"

echo ==========================================
echo   BINANCE 1.0 - UPDATE ONLY
echo ==========================================
echo.
echo Folder: %~dp0
echo Downloading the Binance 1.0 app and Decision Engine V2...
echo.

powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $base='https://raw.githubusercontent.com/dkmbm11-pixel/1/main/'; $items=@(@{url=($base+'binance_decision_engine.py');tmp='binance_decision_engine.download.tmp';dst='binance_decision_engine.py';must='class DecisionEngineV2'},@{url=($base+'binance%%201.0.py');tmp='binance 1.0.download.tmp';dst='binance 1.0.py';must='from binance_decision_engine import DecisionEngineV2'}); try { foreach($x in $items){ Invoke-WebRequest -UseBasicParsing -Uri $x.url -OutFile $x.tmp; $s=[System.IO.File]::ReadAllText((Join-Path (Get-Location) $x.tmp)); if(-not $s.Contains($x.must)){ throw ('Downloaded file failed verification: '+$x.dst) } }; $engine=[System.IO.File]::ReadAllText((Join-Path (Get-Location) 'binance_decision_engine.download.tmp')); if(-not $engine.Contains('BINANCE_DECISION_ENGINE_V2')){throw 'Decision Engine V2 identity was not found.'}; Move-Item -LiteralPath 'binance_decision_engine.download.tmp' -Destination 'binance_decision_engine.py' -Force; Move-Item -LiteralPath 'binance 1.0.download.tmp' -Destination 'binance 1.0.py' -Force; Write-Host 'Updated app and Decision Engine V2 successfully.' -ForegroundColor Green } catch { foreach($tmp in @('binance_decision_engine.download.tmp','binance 1.0.download.tmp')){if(Test-Path $tmp){Remove-Item -LiteralPath $tmp -Force}}; Write-Host ('UPDATE FAILED: '+$_.Exception.Message) -ForegroundColor Red; exit 1 }"
if errorlevel 1 (
  echo.
  echo Could not update the files. Check your internet connection and try again.
  pause
  exit /b 1
)

echo.
echo Verifying the installed V2 module...
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; if(-not (Test-Path 'binance_decision_engine.py')){throw 'Decision Engine V2 module is missing'}; if(-not (Select-String -Path 'binance 1.0.py' -Pattern 'from binance_decision_engine import DecisionEngineV2' -Quiet)){throw 'Main app is not connected to Decision Engine V2'}; Write-Host 'V2 module and app connection verified.' -ForegroundColor Green"
if errorlevel 1 (
  echo.
  echo ERROR: V2 installation verification failed.
  pause
  exit /b 1
)

echo.
echo ==========================================
echo   UPDATE COMPLETED SUCCESSFULLY
echo ==========================================
echo.
echo Updated files:
echo   binance 1.0.py
echo   binance_decision_engine.py
echo.
echo The app was NOT opened. Launch Binance 1.0 normally after this update.
echo.
echo Press any key to exit...
pause >nul
exit /b 0
