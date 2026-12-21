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
Top Trader history requires an optional repository Actions secret named
BINANCE_API_KEY, restricted to read-only market-data permissions.

If an API endpoint is unavailable, the collector records the source as unavailable
and continues attempting the other datasets; the run is marked `COLLECTOR_PARTIAL`
rather than silently terminating. It does not synthesize missing market data.

Environment matters: a 2026-12-21 GitHub-hosted Actions run received HTTP 451 from
the Binance Spot and USD-M Futures API hosts (with the alternate Futures hosts returning
HTTP 202), so that runner could not add new Binance market observations. A successful
GitHub workflow execution therefore does not by itself mean market data was collected.
For continuous Binance history, the collector needs to run from a network/runner that
Binance permits, such as a suitable self-hosted runner. The scheduled Top Trader
datasets also require the optional `BINANCE_API_KEY` Actions secret with read-only
market-data permissions; without it they are explicitly marked `MISSING_API_KEY`.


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
