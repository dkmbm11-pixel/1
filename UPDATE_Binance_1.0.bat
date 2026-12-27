@echo off
setlocal EnableExtensions
title Binance 1.0 - Update
pushd "%~dp0"

echo ============================================================
echo                    BINANCE 1.0 - UPDATE
echo ============================================================
echo.
echo Update folder:
echo %CD%
echo.
echo Downloading the verified standalone updater...
echo The application will NOT be started.
echo Close every running Binance 1.0 window before continuing.
echo.

powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; $url='https://raw.githubusercontent.com/dkmbm11-pixel/1/main/UPDATE_Binance_1.0.ps1'; $dest=Join-Path $env:TEMP 'Binance_1.0_Update.bootstrap.ps1'; $headers=@{'Cache-Control'='no-cache';'Pragma'='no-cache';'User-Agent'='Binance-1.0-Updater'}; try { try { Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $dest -TimeoutSec 60 -Headers $headers; $script=[IO.File]::ReadAllText($dest); if(-not $script.Contains('BINANCE_1_0_UPDATER_SCRIPT_V1')){throw 'Raw updater script failed marker validation'} } catch { $meta=Invoke-RestMethod -Method Get -Uri 'https://api.github.com/repos/dkmbm11-pixel/1/contents/UPDATE_Binance_1.0.ps1?ref=main' -Headers $headers -TimeoutSec 60; if(-not $meta.git_url){throw 'GitHub Contents API returned no blob URL'}; $blob=Invoke-RestMethod -Method Get -Uri ([string]$meta.git_url) -Headers $headers -TimeoutSec 60; if(-not $blob.content){throw 'GitHub Blob API returned no content'}; [IO.File]::WriteAllBytes($dest,[Convert]::FromBase64String(($blob.content -replace '\s',''))); $script=[IO.File]::ReadAllText($dest) }; if(-not $script.Contains('BINANCE_1_0_UPDATER_SCRIPT_V1')){throw 'Downloaded updater script failed source validation'}; & powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File $dest; $rc=$LASTEXITCODE; Remove-Item -LiteralPath $dest -Force -ErrorAction SilentlyContinue; exit $rc } catch { Write-Host ('UPDATE BOOTSTRAP FAILED: '+$_.Exception.Message) -ForegroundColor Red; exit 1 }"
if errorlevel 1 (
  echo.
  echo [ERROR] Update failed. No Replay should be run with this installation.
  echo Keep this error message and send it for diagnosis.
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
echo The updater verified downloaded and installed source files.
echo The app was NOT opened.
echo Next: run RUN_TOP_BOTTOM_EXECUTION_AUDIT_LOCAL.bat, then RUN_PREBREAKOUT_WATCH_1M_AUDIT_LOCAL.bat, then RUN_PREBREAKOUT_SEQUENCE_AUDIT_LOCAL.bat.
echo.
echo Press any key to exit...
pause >nul
popd
exit /b 0
