@echo off
setlocal EnableExtensions
title Binance 1.0 - Repair Updater
pushd "%~dp0"

echo ============================================================
echo              BINANCE 1.0 - REPAIR UPDATER
echo ============================================================
echo This replaces an outdated local updater with the current
echo verified version from the official repository.
echo Your app, database, Replay reports and settings are untouched.
echo.

powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; $root=(Get-Location).Path; $target=Join-Path $root 'UPDATE_Binance_1.0.bat'; $temp=Join-Path $root 'UPDATE_Binance_1.0.bat.repair.tmp'; $backup=Join-Path $root 'UPDATE_Binance_1.0.bat.pre_repair.bak'; $url='https://raw.githubusercontent.com/dkmbm11-pixel/1/main/UPDATE_Binance_1.0.bat'; $headers=@{'Cache-Control'='no-cache';'Pragma'='no-cache';'User-Agent'='Binance-1.0-Updater-Repair'}; $backupCreated=$false; try { $downloaded=$false; for($attempt=1;$attempt -le 3;$attempt++){ try { $requestUrl=$url+'?repair='+[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds().ToString()+'-'+$attempt; Invoke-WebRequest -UseBasicParsing -Uri $requestUrl -OutFile $temp -TimeoutSec 45 -Headers $headers; if((-not (Test-Path -LiteralPath $temp)) -or (Get-Item -LiteralPath $temp).Length -le 0){throw 'Downloaded updater is empty'}; $downloaded=$true; break } catch { if(Test-Path -LiteralPath $temp){Remove-Item -LiteralPath $temp -Force}; if($attempt -eq 3){throw ('Could not download current updater: '+$_.Exception.Message)}; Start-Sleep -Seconds (2*$attempt) } }; if(-not $downloaded){throw 'Could not download current updater'}; $source=[System.IO.File]::ReadAllText($temp); $required=@('Name=''51k 1m audit builder''','BTCUSDT_51K_REVERSAL_AUDIT_','LOCAL_ONLY','Name=''Top-bottom shadow detector''','Name=''Chronological top-bottom audit runner'''); foreach($marker in $required){if(-not $source.Contains($marker)){throw ('Downloaded updater failed source validation: '+$marker)}}; if($source.Contains('BTCUSDT_51K_REVERSAL_AUDIT_1.1_LOCAL_ONLY')){throw 'Downloaded updater is obsolete (schema 1.1)'}; if(Test-Path -LiteralPath $target){Copy-Item -LiteralPath $target -Destination $backup -Force; $backupCreated=$true}; Move-Item -LiteralPath $temp -Destination $target -Force; $installed=[System.IO.File]::ReadAllText($target); foreach($marker in $required){if(-not $installed.Contains($marker)){throw ('Installed updater failed validation: '+$marker)}}; Write-Host 'Updater repaired and verified. Starting the standard update now...' -ForegroundColor Green; & $target; exit $LASTEXITCODE } catch { if(Test-Path -LiteralPath $temp){Remove-Item -LiteralPath $temp -Force}; if($backupCreated -and (Test-Path -LiteralPath $backup)){Move-Item -LiteralPath $backup -Destination $target -Force}; Write-Host ('REPAIR FAILED: '+$_.Exception.Message) -ForegroundColor Red; exit 1 }"
if errorlevel 1 (
  echo.
  echo [ERROR] Updater repair failed. No Replay should be run.
  echo Check the error above and verify your network connection.
  echo.
  pause
  popd
  exit /b 1
)

popd
exit /b 0
