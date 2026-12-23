# Binance 1.0 monthly market database

The market history store is partitioned by UTC calendar month. The desktop app writes
successful ANALYZE inputs locally first; a background worker then merges and syncs the
changed monthly partition to a GitHub Release asset.

## Storage

- Local working database: market_database_local/YYYY/BTCUSDT_YYYY-MM.db
- Release tag: binance-market-db-YYYY-MM
- Release asset: BINANCE_MARKET_HISTORY_YYYY-MM.db.gz
- Repository index: database/manifest.json

SQLite partitions contain closed Binance OHLCV, supported Binance API metric
observations, source watermarks, gap records, capture-run metadata, and complete
CoinGlass Legend Key Liquidation Levels rows for 24H/3D/7D. The full heatmap map,
heatmap image and other CoinGlass panels are not persisted.

Key Levels are captured only when a successful desktop ANALYZE has fresh DOM data.
Each changed range stores one complete parsed payload. Every validated DOM read also
writes a lightweight `key_liquidation_observations` row pointing to the stored payload.
Unchanged consecutive content therefore remains deduplicated while its actual
observation timestamps are preserved for as-of Replay. Replay never substitutes
`last_seen_at_ms` for an observation time. There is no minute-by-minute CoinGlass
poll or synthetic/interpolated observation.

## Collection while the desktop app is closed

The GitHub Actions workflow named Collect Binance Market Database runs every 30 minutes.
It restores the current and previous monthly partition, backfills supported Binance
public API datasets from per-source watermarks, then syncs changed monthly partitions.
It collects Spot/Futures 1m klines, Futures 5m/15m/1h/4h/1d klines, funding history,
and attempts historical OI. OI and Top Trader backfills stay inside a 29-day safety
window because the Binance USD-M historical endpoints expose only the latest month.

The Binance historical OI and Top Trader statistics endpoints cap each response at
500 records. Replay and the scheduled Collector split period-based requests into
non-overlapping time windows sized to the period and response limit, then merge by
timestamp. This avoids silently treating a capped response as a complete multi-week
history. Binance may omit periods with no trades; those samples are not synthesized,
and coverage remains subject to the returned observations.
Top Trader endpoints are attempted as public market-data endpoints without requiring
an API key. On 2026-12-21, a Windows-network connectivity check returned HTTP 200 and
one data row for each of these six endpoints: Spot klines, USD-M Futures klines,
funding rate, historical OI, Top Trader positions, and Top Trader accounts. This
confirms access to a sample request from that network, not guaranteed full-range
coverage or uninterrupted future access. An optional API key can still be supplied
for environments that need it.

If an API endpoint is unavailable, the collector records the source as unavailable
and continues attempting the other datasets; the run is marked `COLLECTOR_PARTIAL`
rather than silently terminating. It does not synthesize missing market data.

Environment matters: a 2026-12-21 GitHub-hosted Actions run received HTTP 451 from
the Binance Spot and USD-M Futures API hosts (with the alternate Futures hosts returning
HTTP 202), so that runner could not add new Binance market observations. A successful
GitHub workflow execution therefore does not by itself mean market data was collected.
For reliable collection on this account's tested network, use the local Windows
Collector described below. A trusted self-hosted runner remains an alternative, but
is not required for local collection.


### Selecting a Binance-permitted Collector runner

The Collector workflow defaults to GitHub-hosted `ubuntu-latest`. To use a network
that Binance permits, register a trusted self-hosted GitHub Actions runner for this
repository, keep it online during scheduled collection, then add a repository Actions
variable named `BINANCE_COLLECTOR_RUNNER_LABELS` under **Settings → Secrets and
variables → Actions → Variables**. Set its value to a valid JSON array of the runner's
labels, for example:

```json
["self-hosted", "windows", "x64"]
```

Use the labels actually assigned to the runner; a Linux runner commonly uses
`["self-hosted", "linux", "x64"]`. When the variable is absent, the workflow safely
continues to use `["ubuntu-latest"]`. The runner needs Python 3.14, outbound access
to Binance Spot and USD-M Futures API hosts, and access to GitHub Actions. Keep the
Top Trader API key in the repository Actions secret `BINANCE_API_KEY`; never put it
in the runner variable or source code. Only use a trusted runner for this workflow;
do not expose self-hosted runner credentials to untrusted pull-request jobs.

Each Collector run now records non-identifying runtime metadata in the monthly database:
runner environment (GitHub-hosted/self-hosted), OS, architecture, workflow event, and
run ID. Hostname and secret values are intentionally not persisted.

The Binance historical OI and Top Trader endpoints have limited history/access, so
long outages can create unrecoverable gaps. Spot/Futures flow proxies can be
recalculated from stored 1m klines.

## Official Binance Vision archives · evaluated, not integrated

Binance publishes official Spot and USD-M/COIN-M Futures market archives through
[binance-public-data](https://github.com/binance/binance-public-data) and
[data.binance.vision](https://data.binance.vision/). The archive README describes
daily files becoming available on the next day and monthly files on the first
Monday of the month. USD-M Futures Kline files are derived from the public
`/fapi/v1/klines` endpoint and include OHLCV, trade count, and taker-buy volumes.
The documented daily intervals include 1m, 5m, 15m, 1h, 4h and 1d. This could be a
historical closed-candle recovery source, but it is not a same-day or live Futures
replacement. Check each requested file and its `.CHECKSUM`; do not assume every
date is published. For example, the Binance Public Data issue tracker reported
missing USD-M/COIN-M Futures Kline archives for 2026-10-28:
[issue #525](https://github.com/binance/binance-public-data/issues/525).

**Do not pipe Binance Vision archives into the shared monthly database or public
GitHub Release sync without a separate licensing review.** Binance Vision Terms
Version 1.1, last updated 2026-12-21, grants access for specified non-commercial
uses and personal trading on one's own account, but its personal-use permission
does not authorise making the datasets or derivative historical/real-time feeds
available to others for their own download. This repository's monthly SQLite
partitions are published as GitHub Release assets. A future archive fallback must
therefore use a genuinely local-only cache that is excluded from Release uploads,
or wait for written permission covering the intended storage and sharing model.
See the
[Binance Vision Dataset Terms](https://github.com/binance/binance-public-data/blob/master/TERMS_AND_CONDITIONS.md).

The Futures `metrics` archives are **not approved as an as-of substitute** for the
current OI/Top Trader pipeline. Binance's public issue tracker documents changes
to the `create_time` convention, duplicate boundary labels, and another convention
change from 2026-11-16. A file's timestamp cannot safely be interpreted as a
fixed period-start or period-end without per-file validation against independently
timed source observations. See
[issue #491](https://github.com/binance/binance-public-data/issues/491).
Until a separate audit establishes per-file semantics and duplicate handling, keep
OI, Funding and Top Trader unavailable when the existing permitted API sources fail;
never shift timestamps or synthesize missing observations.

## Local Windows API collection

The repository includes `RUN_LOCAL_COLLECTOR_Binance_1.0.bat`. Run
`UPDATE_Binance_1.0.bat` first, then launch the local Collector BAT from the same
Binance 1.0 folder. It uses the same Python 3.11-3.14 64-bit selection as the desktop
app and reads the existing `github_token.dpapi` file using Windows current-user DPAPI.
The token is decrypted only in process memory; it is not written to a plaintext file
or passed on the command line. The same Windows user account that saved the app's
GitHub token must run the Collector.

A local run restores the current and previous monthly Release partitions, collects
Binance API data using per-dataset watermarks, records its run as
`LOCAL_WINDOWS`, then merges and syncs the changed monthly partitions and
`database/manifest.json` back to GitHub Releases. Initial defaults are 7 days of
1m candles and 30 days of higher timeframes; historical OI and Top Trader remain
limited to the API's latest 29-day safety window. This is a manual one-shot launcher:
run it periodically while the Windows machine is available. A successful process exit
does not by itself guarantee every dataset succeeded; inspect the returned
`status`, `failed_datasets`, and per-dataset statuses.

This local path avoids registering a personal Windows machine as a self-hosted GitHub
runner. That is safer for a public repository because it does not expose runner
credentials to repository-triggered workflows.

## Local desktop synchronization

After a successful ANALYZE, the app stores API-backed metrics, Binance OHLC and the
available complete Key Liquidation Levels rows. It queues the affected monthly
partitions and uploads them in a background thread.
When the GitHub connection or saved DPAPI-protected GitHub token is unavailable,
the SQLite files remain local and their months stay in pending_sync.json for retry
on a later successful ANALYZE.

The local GitHub token requires repository Contents read/write permission so the app
can create/update monthly Releases and database/manifest.json. The scheduled
collector uses GitHub Actions GITHUB_TOKEN with contents: write.

## Recovery and deduplication

- Primary keys deduplicate candles and metric snapshots by source and observation time.
- Key Liquidation Levels store full 24H/3D/7D payloads only when consecutive level
  content changes; every validated read is separately recorded as a lightweight
  timestamped observation linked to the deduplicated payload.
- Watermarks are kept independently per source, dataset, market, and interval.
- Backfill begins after each dataset's last successful watermark. Initial bootstrap
  uses bounded history windows (7 days for 1m klines; 30 days for higher intervals,
  funding, OI, and Top Trader).
- Before each Release update, the collector downloads and merges the existing remote
  monthly partition. A concurrent newer local capture is not removed from the pending
  queue by an older upload.
- database/manifest.json contains each partition's asset name, compressed size,
  checksum, and sync time.
- The same manifest stores the newest compact `latest_collector_run` summary from persisted SQLite capture runs: capture run ID/time/status, collector source, allowlisted non-identifying runner metadata, failed dataset names, and aggregate failure counts/patterns. It deliberately excludes raw endpoint responses, API keys, tokens, hostnames, and full dataset result payloads. A manifest update only replaces this summary when its capture timestamp is newer, so syncing an older partition cannot roll collector health backwards.
- Replay's Collector Freshness Audit prefers this manifest collector record when it is newer than the collector run embedded in the Replay snapshot, and displays the record source. The manifest's latest sync time and collector capture time are separate facts: a newer sync does not prove that Historical Replay consumed new eligible market observations. Replay still needs to be rerun and its source coverage checked before claiming that.

Before Historical Replay, the desktop app downloads and merges monthly Release
partitions covering the selected window plus the 60-day 1D warm-up, then uses those
records alongside Binance API recovery. Missing archive months are reported; they are
not filled with fabricated data.

After restore, Replay runs SQLite PRAGMA integrity_check and records per-month row
counts by OHLC market/interval, metric ID, Key Levels range, watermark, gap, and
capture-run table. The latest Collector capture run (if present) is included in Replay
metadata so an active workflow is not mistaken for successful data collection.

Replay uses sparse historical CoinGlass Key Liquidation Levels only when the snapshot
was captured at or before the current Replay 15M close, its DOM rows are validated,
and the 24H/3D/7D Range label was verified at capture. The as-of lookup never uses
last_seen_at_ms because it can be updated by a later observation. Snapshots expire
after 24 hours, 3 days, or 7 days according to their Range. Missing, invalid, future,
or expired snapshots produce no liquidation zones; no levels are interpolated.

The JSON/CSV Replay latest pair remains separate under binance_replay_reports/.

## Binance Vision Kline archive cache (private/local only)

`binance_vision_archive.py` is a separate downloader and coverage auditor for official
Binance Vision Spot and USD-M Futures Kline ZIP archives. It is intentionally **not**
connected to `MonthlyMarketDatabase`, `market_database_local/`, the database Release
sync, or Historical Replay. This first phase only builds and audits a local verified
cache; it does not claim that Replay has consumed the archive data.

By default, the SQLite cache is stored outside the repository under
`%LOCALAPPDATA%\Binance 1.0\binance_vision_cache\binance_vision_archive.sqlite3`
(on Windows). `BINANCE_VISION_CACHE_DIR` or `--cache-dir` can select another local
folder. To make Historical Replay discover a non-default folder, set
`BINANCE_VISION_CACHE_DIR` in the same Windows user environment before launching
the desktop app. The one-shot `--cache-dir` argument only selects the downloader's
destination; it does not register that path with the app. The module never uploads
archive ZIPs, normalized Klines, or its local SQLite file to GitHub.

Example for Futures OHLC + execution/flow intervals:

```powershell
python binance_vision_archive.py --market FUTURES --intervals 1m,5m,15m,1h,4h,1d --start 2026-01-01 --end 2026-12-22
python binance_vision_archive.py --market SPOT --intervals 5m --start 2026-01-01 --end 2026-12-22
```

The CLI exit code is strict: `0` means every requested interval has complete
coverage (`READY`), `1` means at least one interval is partial or otherwise
not ready (`PARTIAL`), and `2` means no interval dataset was selected.
A `PARTIAL` result must not be treated as a successful complete archive sync by
batch files or other automation.

To inspect an existing cache without contacting Binance Vision or downloading
anything, add `--audit-only` to the same command. For example:

```powershell
python binance_vision_archive.py --market FUTURES --intervals 1m,5m,15m,1h,4h,1d --start 2026-01-01 --end 2026-12-22 --audit-only
```

Audit-only mode reports expected rows, cached unique rows, missing timestamp
samples, and the strict exit code for the requested local cache range. It does
not change the cache and does not establish that Replay has consumed the data.

Use a closed UTC date range. Whole closed months are requested as monthly archives;
partial months use daily archives. A missing monthly archive (HTTP 404) falls back to
daily files. Daily files are expected only after the following UTC day; the current
UTC day is recorded as not yet available. Each ZIP is accepted only after the
published SHA-256 `.CHECKSUM`, ZIP CRC, one-CSV structure, Kline column count, OHLC
invariants, timestamp unit, interval cadence, and archive-period bounds validate.
Spot timestamps at microsecond scale are normalized to milliseconds; USD-M Futures
microsecond timestamps are rejected rather than guessed. The coverage audit reports
expected rows, unique rows and missing open-time samples. It never fills missing
candles.

The cache supports fixed Kline intervals used by Historical Replay as a
third-tier, exact-timestamp OHLC fallback. Replay source priority is Binance REST API
first, the existing monthly SQLite database second, and this private Vision cache only
for any remaining expected candle opens. Complete higher-priority coverage bypasses
the Vision cache. Source counts and the selected source mode are recorded per
market/interval in Replay metadata; missing timestamps are still rejected when the
combined sources cannot cover the full expected range.

If even one Replay candle is supplied by this local archive, the report metadata is
marked `USED_LOCAL_ONLY`. The Replay upload button is disabled, and the uploader
checks the saved JSON again before making any GitHub request. Keep that Replay's JSON,
CSV, and HTML on the local machine; do not upload/share the report or derived outputs.
The underlying V2 Decision Engine, Entry/Stop/TP rules, historical OI, Funding,
Top Trader, and CoinGlass liquidation inputs are unchanged. The cache does not
reconstruct a liquidation heatmap or CoinGlass-anchored CVD.

Binance Vision's current dataset terms (Version 1.1, last updated December 21, 2026)
allow specified personal-trading uses on one's own account and funds, while limiting
sharing of datasets and derived research results with third parties and prohibiting
redistribution/hosting of derivative feeds under the personal-trading permission.
This implementation therefore keeps source data local and outside public Releases.
Review the complete current terms and applicable account/product/geographic
restrictions before changing that storage or sharing model; this technical
implementation is not a legal determination.

