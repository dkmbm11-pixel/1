@echo off
setlocal
title Binance 1.0 - Update and Launch
cd /d "%~dp0"

echo ==========================================
echo   BINANCE 1.0 - UPDATE AND LAUNCH
echo ==========================================
echo.
echo Folder: %~dp0
echo Downloading the latest main script from GitHub...
echo.

powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $u='https://raw.githubusercontent.com/dkmbm11-pixel/1/main/binance%%201.0.py'; $tmp=Join-Path (Get-Location) 'binance 1.0.download.tmp'; $dst=Join-Path (Get-Location) 'binance 1.0.py'; try { Invoke-WebRequest -UseBasicParsing -Uri $u -OutFile $tmp; $s=[System.IO.File]::ReadAllText($tmp); if($s -match 'from\s+binance_replay\s+import') { throw 'Downloaded file still contains the obsolete replay import.' }; if($s -notmatch 'class\s+ReplayCancelled') { throw 'Downloaded file does not contain the embedded replay classes.' }; Move-Item -LiteralPath $tmp -Destination $dst -Force; Write-Host ('Updated exact file: ' + $dst) -ForegroundColor Green } catch { if(Test-Path $tmp) { Remove-Item -LiteralPath $tmp -Force }; Write-Host ('UPDATE FAILED: ' + $_.Exception.Message) -ForegroundColor Red; exit 1 }"
if errorlevel 1 (
  echo.
  echo Could not update the file. Check your internet connection and try again.
  pause
  exit /b 1
)

echo.
echo Verifying the exact file to be launched...
findstr /c:"from binance_replay import" "binance 1.0.py" >nul
if not errorlevel 1 (
  echo ERROR: obsolete replay import is still present.
  pause
  exit /b 1
)
findstr /c:"class ReplayCancelled" "binance 1.0.py" >nul
if errorlevel 1 (
  echo ERROR: embedded Replay code was not found.
  pause
  exit /b 1
)

echo.
echo Launching: %~dp0binance 1.0.py
echo If another error appears, this window will remain open.
echo.

where py >nul 2>&1
if not errorlevel 1 (
  py -3 "binance 1.0.py"
) else (
  python "binance 1.0.py"
)

echo.
echo App closed. Exit code: %errorlevel%
pause
