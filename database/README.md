# Binance 1.0 monthly market database

The market history store is partitioned by UTC calendar month. The desktop app writes
successful ANALYZE inputs locally first; a background worker then merges and syncs the
changed monthly partition to a GitHub Release asset.

## Storage

- Local working database: market_database_local/YYYY/BTCUSDT_YYYY-MM.db
- Release tag: binance-market-db-YYYY-MM
- Release asset: BINANCE_MARKET_HISTORY_YYYY-MM.db.gz
- Repository index: database/manifest.json

SQLite partitions contain Binance API data only: closed OHLCV, supported API metric
observations, source watermarks, gap records, and capture-run metadata. CoinGlass
Liquidation Heatmap/Key Levels are used only by live ANALYZE and are intentionally not
persisted in this database.

## Collection while the desktop app is closed

The GitHub Actions workflow named Collect Binance Market Database runs every 30 minutes.
It restores the current and previous monthly partition, backfills supported Binance
public API datasets from per-source watermarks, then syncs changed monthly partitions.
It collects Spot/Futures 1m klines, Futures 5m/15m/1h/4h/1d klines, funding history,
and attempts historical OI. Top Trader history requires an optional repository Actions
secret named BINANCE_API_KEY, restricted to read-only market-data permissions.

If an API endpoint is unavailable, the collector records the source as unavailable;
it does not synthesize missing market data. The Binance historical OI and Top Trader
endpoints have limited history/access, so long outages can create unrecoverable gaps.
Spot/Futures flow proxies can be recalculated from stored 1m klines.

## Local desktop synchronization

After a successful ANALYZE, the app stores API-backed metrics and Binance OHLC only.
It queues the affected monthly partitions and uploads them in a background thread.
When the GitHub connection or saved DPAPI-protected GitHub token is unavailable,
the SQLite files remain local and their months stay in pending_sync.json for retry
on a later successful ANALYZE.

The local GitHub token requires repository Contents read/write permission so the app
can create/update monthly Releases and database/manifest.json. The scheduled
collector uses GitHub Actions GITHUB_TOKEN with contents: write.

## Recovery and deduplication

- Primary keys deduplicate candles and metric snapshots by source and observation time.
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

The JSON/CSV Replay latest pair remains separate under binance_replay_reports/.
