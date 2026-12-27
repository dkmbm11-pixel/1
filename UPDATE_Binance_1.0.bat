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
echo This updater downloads all required application and database files.
echo It checks that each downloaded and installed file contains
echo the required source markers.
echo It does NOT start Binance 1.0.
echo.
echo IMPORTANT: Close every running Binance 1.0 window before continuing.
echo.

powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; $root=(Get-Location).Path; function Get-RemoteFile { param([string]$Url,[string]$File,[string]$Destination); $headers=@{'Cache-Control'='no-cache';'Pragma'='no-cache';'User-Agent'='Binance-1.0-Updater'}; $lastError='unknown'; for($attempt=1;$attempt -le 3;$attempt++){ try { if(Test-Path -LiteralPath $Destination){Remove-Item -LiteralPath $Destination -Force}; $requestUrl=$Url; if($attempt -gt 1){$separator='?'; if($Url.Contains('?')){$separator='&'}; $requestUrl=$Url+$separator+'cb='+[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds().ToString()+'-'+$attempt}; Invoke-WebRequest -UseBasicParsing -Uri $requestUrl -OutFile $Destination -TimeoutSec 45 -Headers $headers; if((-not (Test-Path -LiteralPath $Destination)) -or (Get-Item -LiteralPath $Destination).Length -le 0){throw 'Downloaded file is empty'}; return } catch { $lastError=$_.Exception.Message; if(Test-Path -LiteralPath $Destination){Remove-Item -LiteralPath $Destination -Force}; if($attempt -lt 4){Start-Sleep -Seconds ([Math]::Min(3*$attempt,6))} } }; try { $encodedPath=[Uri]::EscapeDataString($File); $metadataUrl='https://api.github.com/repos/dkmbm11-pixel/1/contents/'+$encodedPath+'?ref=main'; $metadata=Invoke-RestMethod -Method Get -Uri $metadataUrl -Headers $headers -TimeoutSec 90; if(-not $metadata.git_url){throw 'GitHub Contents API did not return a blob URL'}; $blob=Invoke-RestMethod -Method Get -Uri ([string]$metadata.git_url) -Headers $headers -TimeoutSec 90; if(-not $blob.content){throw 'GitHub Blob API returned no content'}; $bytes=[Convert]::FromBase64String(($blob.content -replace '\\s','')); [System.IO.File]::WriteAllBytes($Destination,$bytes); if((Get-Item -LiteralPath $Destination).Length -le 0){throw 'GitHub API fallback produced an empty file'}; Write-Host ('Downloaded '+$File+' through GitHub API fallback') -ForegroundColor Yellow; return } catch { $apiError=$_.Exception.Message; if(Test-Path -LiteralPath $Destination){Remove-Item -LiteralPath $Destination -Force}; throw ('All download routes failed for '+$File+'. Raw endpoint: '+$lastError+'. GitHub API fallback: '+$apiError) } };
function Add-FlatMarker {
  param([object]$Value,[System.Collections.Generic.List[string]]$Output)
  if($null -eq $Value){ return }
  if($Value -is [string]){
    if(-not [string]::IsNullOrWhiteSpace($Value)){ [void]$Output.Add($Value) }
    return
  }
  if($Value -is [System.Collections.IEnumerable]){
    foreach($part in $Value){ Add-FlatMarker -Value $part -Output $Output }
    return
  }
  [void]$Output.Add([string]$Value)
}
function Get-SourceValidation {
  param([string]$Source,[object]$Markers)
  $flat=New-Object 'System.Collections.Generic.List[string]'
  Add-FlatMarker -Value $Markers -Output $flat
  $missing=New-Object 'System.Collections.Generic.List[string]'
  foreach($marker in $flat){
    if(-not $Source.Contains($marker)){ [void]$missing.Add($marker) }
  }
  return [pscustomobject]@{Markers=$flat.ToArray();Missing=$missing.ToArray()}
}
$running=@(Get-CimInstance -ClassName Win32_Process | Where-Object { $_.Name -in @('python.exe','pythonw.exe','py.exe') -and $_.CommandLine -and $_.CommandLine.IndexOf($root,[StringComparison]::OrdinalIgnoreCase) -ge 0 -and $_.CommandLine -match 'binance 1\.0\.py' }); if($running.Count -gt 0){ throw 'Binance 1.0 is still running from this folder. Close every Binance 1.0 window, then run the updater again.' }; $appUrl='https://raw.githubusercontent.com/dkmbm11-pixel/1/main/'+[Uri]::EscapeDataString('binance 1.0.py'); $items=@(@{Name='Decision Engine V2';Url='https://raw.githubusercontent.com/dkmbm11-pixel/1/main/binance_decision_engine.py';File='binance_decision_engine.py';Markers=@('ENGINE_ID','class DecisionEngineV2','ENGINE_VERSION = ','2.0.5','TOP_BOTTOM_RECOGNITION_SHADOW_1.0','_top_bottom_recognition_shadow')},@{Name='Monthly Market Database';Url='https://raw.githubusercontent.com/dkmbm11-pixel/1/main/binance_market_database.py';File='binance_market_database.py';Markers=@('class MonthlyMarketDatabase','def record_analysis_snapshot','def read_key_liquidation_snapshots','def inspect_database_inventory','def restore_database_range','def sync_monthly_databases')},@{Name='Binance Market Collector';Url='https://raw.githubusercontent.com/dkmbm11-pixel/1/main/binance_market_collector.py';File='binance_market_collector.py';Markers=@('def load_github_token_from_dpapi_file','def _collect_top_trader','collector_source')},@{Name='Local Collector launcher';Url='https://raw.githubusercontent.com/dkmbm11-pixel/1/main/RUN_LOCAL_COLLECTOR_Binance_1.0.bat';File='RUN_LOCAL_COLLECTOR_Binance_1.0.bat';Markers=@('binance_market_collector.py','This runs Binance API collection from this Windows network.','--bootstrap-days-1m 7 --bootstrap-days-ohlc 30')},@{Name='Binance 1.0 app';Url=$appUrl;File='binance 1.0.py';Markers=@('APP_VERSION =','from binance_decision_engine import','class App:','def main():','def _summarize_top_bottom_recognition_shadow','data-event-category=','TOP_BOTTOM','TOP/BOTTOM SHADOW')},@{Name='51k 1m audit builder';Url='https://raw.githubusercontent.com/dkmbm11-pixel/1/main/build_51k_reversal_audit.py';File='build_51k_reversal_audit.py';Markers=@('def fetch_candles_from_api','BTCUSDT_51K_REVERSAL_AUDIT_','LOCAL_ONLY','/fapi/v1/klines','HTML_ONLY_LOCAL_NO_DATABASE_WRITE_NO_GITHUB_UPLOAD')},@{Name='51k local audit launcher';Url='https://raw.githubusercontent.com/dkmbm11-pixel/1/main/RUN_51K_REVERSAL_AUDIT_LOCAL.bat';File='RUN_51K_REVERSAL_AUDIT_LOCAL.bat';Markers=@('build_51k_reversal_audit.py','local_replay_reports')},@{Name='Updater self-repair helper';Url='https://raw.githubusercontent.com/dkmbm11-pixel/1/main/REPAIR_UPDATE_Binance_1.0.bat';File='REPAIR_UPDATE_Binance_1.0.bat';Markers=@('UPDATE_Binance_1.0.bat','BTCUSDT_51K_REVERSAL_AUDIT_','pre_repair.bak','Updater repaired and verified','REPAIR FAILED','backupCreated -and (Test-Path -LiteralPath $backup)')},@{Name='Top-bottom shadow detector';Url='https://raw.githubusercontent.com/dkmbm11-pixel/1/main/top_bottom_detector_shadow.py';File='top_bottom_detector_shadow.py';Markers=@('class ReversalWatch','def run_self_test','reclaimed setup has')},@{Name='Chronological top-bottom audit runner';Url='https://raw.githubusercontent.com/dkmbm11-pixel/1/main/audit_top_bottom_shadow.py';File='audit_top_bottom_shadow.py';Markers=@('def run_audit','def load_1m_archive','def range_location_context','def simulate_confirmed_trade','def summarize_execution_tests','execution_summary','fixed_R_benchmark')},@{Name='Top-bottom audit integration test';Url='https://raw.githubusercontent.com/dkmbm11-pixel/1/main/SELF_TEST_top_bottom_shadow.py';File='SELF_TEST_top_bottom_shadow.py';Markers=@('def run()','chronological_shadow_and_execution_audit_integration','chronological_shadow_audit_integration','no_lookahead_location_diagnostics','monthly_market_database_loader','conservative_same_1m_ohlc_ambiguity')},@{Name='Top-bottom shadow self-test launcher';Url='https://raw.githubusercontent.com/dkmbm11-pixel/1/main/SELF_TEST_top_bottom_shadow.bat';File='SELF_TEST_top_bottom_shadow.bat';Markers=@('SELF_TEST_top_bottom_shadow.py','py -3','SELF-TEST PASSED','SELF-TEST FAILED')},@{Name='Local Sweep-Reclaim execution audit launcher';Url='https://raw.githubusercontent.com/dkmbm11-pixel/1/main/RUN_TOP_BOTTOM_EXECUTION_AUDIT_LOCAL.bat';File='RUN_TOP_BOTTOM_EXECUTION_AUDIT_LOCAL.bat';Markers=@('audit_top_bottom_shadow.py','market_database_local','--stop-buffer-multipliers','TOP_BOTTOM_EXECUTION_AUDIT.json','TOP_BOTTOM_EXECUTION_TRADES.csv')}); try { foreach($x in $items){ $x.Target=Join-Path $root $x.File; $x.Temp=Join-Path $root ($x.File+'.download.tmp'); $x.Backup=Join-Path $root ($x.File+'.pre_update.bak'); $x.HadOriginal=Test-Path -LiteralPath $x.Target; Write-Host ('Downloading '+$x.Name+'...'); Get-RemoteFile -Url $x.Url -File $x.File -Destination $x.Temp; $source=[System.IO.File]::ReadAllText($x.Temp); $validation=Get-SourceValidation -Source $source -Markers $x.Markers; $missing=@($validation.Missing); if($x.File -eq 'binance_decision_engine.py' -and $source -notmatch 'ENGINE_VERSION\s*=\s*[\x22]2\.0\.5[\x22]'){ $missing+= 'ENGINE_VERSION value 2.0.5' }; if($missing.Count -gt 0){ try { $encodedPath=[Uri]::EscapeDataString($x.File); $metadataUrl='https://api.github.com/repos/dkmbm11-pixel/1/contents/'+$encodedPath+'?ref=main'; $metadata=Invoke-RestMethod -Method Get -Uri $metadataUrl -Headers $headers -TimeoutSec 90; if(-not $metadata.git_url){throw 'GitHub Contents API did not return a blob URL'}; $blob=Invoke-RestMethod -Method Get -Uri ([string]$metadata.git_url) -Headers $headers -TimeoutSec 90; if(-not $blob.content){throw 'GitHub Blob API returned no content'}; $bytes=[Convert]::FromBase64String(($blob.content -replace '\s','')); [System.IO.File]::WriteAllBytes($x.Temp,$bytes); $source=[System.IO.File]::ReadAllText($x.Temp); $validation=Get-SourceValidation -Source $source -Markers $x.Markers; $missing=@($validation.Missing); if($x.File -eq 'binance_decision_engine.py' -and $source -notmatch 'ENGINE_VERSION\s*=\s*[\x22]2\.0\.5[\x22]'){ $missing+= 'ENGINE_VERSION value 2.0.5' }; Write-Host ('Re-fetched '+$x.Name+' through GitHub API after raw-source validation mismatch') -ForegroundColor Yellow } catch { throw ($x.Name+' raw download failed source validation and GitHub API fallback failed: '+$_.Exception.Message) } }; if($missing.Count -gt 0){ $preview=$source.Substring(0,[Math]::Min(180,$source.Length)) -replace '[\r\n]+',' '; throw ($x.Name+' failed downloaded-source validation after raw and GitHub API download. Missing: '+($missing -join ', ')+'; bytes='+$source.Length+'; preview='+$preview) }; Write-Host ($x.Name+' download and source checks passed') -ForegroundColor Green }; foreach($x in $items){ if($x.HadOriginal){ Copy-Item -LiteralPath $x.Target -Destination $x.Backup -Force } }; try { foreach($x in $items){ Move-Item -LiteralPath $x.Temp -Destination $x.Target -Force }; foreach($x in $items){ $installed=[System.IO.File]::ReadAllText($x.Target); $installedValidation=Get-SourceValidation -Source $installed -Markers $x.Markers; if($installedValidation.Missing.Count -gt 0){ throw ($x.Name+' failed installed-source validation: '+($installedValidation.Missing -join ', ')) }; Write-Host ($x.Name+' installed and source-checked') -ForegroundColor Green } } catch { foreach($x in $items){ if(Test-Path -LiteralPath $x.Backup){ Move-Item -LiteralPath $x.Backup -Destination $x.Target -Force } elseif((-not $x.HadOriginal) -and (Test-Path -LiteralPath $x.Target)){ Remove-Item -LiteralPath $x.Target -Force } }; throw }; Write-Host ''; Write-Host 'UPDATE COMPLETED: app and V2 module source checks passed.' -ForegroundColor Green } catch { foreach($x in $items){ if($x.Temp -and (Test-Path -LiteralPath $x.Temp)){ Remove-Item -LiteralPath $x.Temp -Force } }; Write-Host ''; Write-Host ('UPDATE FAILED: '+$_.Exception.Message) -ForegroundColor Red; exit 1 }"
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
echo Verified companion database APIs:
echo   read_key_liquidation_snapshots
echo   inspect_database_inventory
echo.
echo ============================================================
echo             UPDATE COMPLETED SUCCESSFULLY
echo ============================================================
echo.
echo Updated files:
echo   binance 1.0.py
echo   binance_decision_engine.py
echo   binance_market_database.py
echo   binance_market_collector.py
echo   RUN_LOCAL_COLLECTOR_Binance_1.0.bat
echo   build_51k_reversal_audit.py
echo   RUN_51K_REVERSAL_AUDIT_LOCAL.bat
echo   REPAIR_UPDATE_Binance_1.0.bat
echo   top_bottom_detector_shadow.py
echo   audit_top_bottom_shadow.py
echo   SELF_TEST_top_bottom_shadow.py
echo   SELF_TEST_top_bottom_shadow.bat
echo   RUN_TOP_BOTTOM_EXECUTION_AUDIT_LOCAL.bat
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
