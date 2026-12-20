@echo off
setlocal EnableExtensions
title Binance 1.0 - Verified Update
pushd "%~dp0"

echo ============================================================
echo              BINANCE 1.0 - VERIFIED UPDATE
echo ============================================================
echo.
echo Update folder:
echo %CD%
echo.
echo This updater ALWAYS downloads both files, even when old files exist.
echo It checks the exact SHA-256 before replacing either file.
echo It does NOT start Binance 1.0.
echo.
echo IMPORTANT: Close every running Binance 1.0 window before continuing.
echo.

powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; $root=(Get-Location).Path; $appUrl='https://raw.githubusercontent.com/dkmbm11-pixel/1/main/'+[Uri]::EscapeDataString('binance 1.0.py'); $items=@(@{Name='Decision Engine V2';Url='https://raw.githubusercontent.com/dkmbm11-pixel/1/main/binance_decision_engine.py';File='binance_decision_engine.py';Expected='09e489e09b35d3583b737922ad2c19b36dce20d7565c401ab1744bc74cad3cd7';Markers=@('ENGINE_ID','class DecisionEngineV2')},@{Name='Binance 1.0 app';Url=$appUrl;File='binance 1.0.py';Expected='ebab3926748ee2232d2e4797d8f688c1491591fa353f76409fc73b117d4738d9';Markers=@('APP_VERSION =','from binance_decision_engine import')}); try { foreach($x in $items){ $x.Target=Join-Path $root $x.File; $x.Temp=Join-Path $root ($x.File+'.download.tmp'); $x.Backup=Join-Path $root ($x.File+'.pre_update.bak'); $x.HadOriginal=Test-Path -LiteralPath $x.Target; Write-Host ('Downloading '+$x.Name+'...'); Invoke-WebRequest -UseBasicParsing -Uri $x.Url -OutFile $x.Temp; $actual=(Get-FileHash -LiteralPath $x.Temp -Algorithm SHA256).Hash.ToLowerInvariant(); if($actual -ne $x.Expected){ throw ($x.Name+' SHA-256 mismatch. Expected '+$x.Expected+' but received '+$actual) }; $source=[System.IO.File]::ReadAllText($x.Temp); foreach($marker in $x.Markers){ if(-not $source.Contains($marker)){ throw ($x.Name+' failed source validation: '+$marker) } }; Write-Host ($x.Name+' download verified: '+$actual) -ForegroundColor Green }; foreach($x in $items){ if($x.HadOriginal){ Copy-Item -LiteralPath $x.Target -Destination $x.Backup -Force } }; try { foreach($x in $items){ Move-Item -LiteralPath $x.Temp -Destination $x.Target -Force }; foreach($x in $items){ $actual=(Get-FileHash -LiteralPath $x.Target -Algorithm SHA256).Hash.ToLowerInvariant(); if($actual -ne $x.Expected){ throw ($x.Name+' installed SHA-256 mismatch: '+$actual) }; Write-Host ($x.Name+' installed OK: '+$actual) -ForegroundColor Green } } catch { foreach($x in $items){ if(Test-Path -LiteralPath $x.Backup){ Move-Item -LiteralPath $x.Backup -Destination $x.Target -Force } elseif((-not $x.HadOriginal) -and (Test-Path -LiteralPath $x.Target)){ Remove-Item -LiteralPath $x.Target -Force } }; throw }; Write-Host ''; Write-Host 'UPDATE COMPLETED: app and V2 module hashes are correct.' -ForegroundColor Green } catch { foreach($x in $items){ if($x.Temp -and (Test-Path -LiteralPath $x.Temp)){ Remove-Item -LiteralPath $x.Temp -Force } }; Write-Host ''; Write-Host ('UPDATE FAILED: '+$_.Exception.Message) -ForegroundColor Red; exit 1 }"
if errorlevel 1 (
  echo.
  echo [ERROR] Update failed. No Replay should be run with this installation.
  echo Check the error above and try again in the correct tool folder.
  echo.
  pause
  popd
  exit /b 1
)

echo.
echo ============================================================
echo             UPDATE COMPLETED SUCCESSFULLY
echo ============================================================
echo.
echo Verified files:
echo   binance 1.0.py
echo   binance_decision_engine.py
echo.
echo Backup files, when previous files existed:
echo   *.pre_update.bak
echo.
echo The app was NOT opened.
echo Next: run START_Binance_1.0.bat from THIS SAME folder.
echo.
echo Press any key to exit...
pause >nul
popd
exit /b 0
