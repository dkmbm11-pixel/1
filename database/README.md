# Binance 1.0 Market Database

The market database stores Binance API market history only. CoinGlass, Heatmap, and Key Liquidation Levels are not collected, stored, restored, or used by Replay.

## Storage layout

Local SQLite partitions use UTC calendar months:

```text
market_database_local/
  2026/
    BTCUSDT_2026-06.db
    BTCUSDT_2026-07.db
    ...
  manifest.json
  pending_sync.json
```

A matching compressed monthly backup may be stored as a GitHub Release asset named `BINANCE_MARKET_HISTORY_YYYY-MM.db.gz`.

## Schema version 5

A newly created partition contains only these six tables:

| Table | Purpose |
|---|---|
| `schema_metadata` | Schema version and database metadata |
| `ohlcv_candles` | Binance Spot and USD-M Futures OHLCV candles |
| `metric_snapshots` | Timestamped Binance REST metrics such as CVD inputs, OI, Funding and Top Trader |
| `source_watermarks` | Per-source collection progress |
| `collection_gaps` | Known collection gaps and recovery state |
| `capture_runs` | Collector/analysis run summaries and provenance |

There are no Heatmap or Key Liquidation tables. New metric writes reject metric IDs associated with Heatmap/liquidation and sources that are not Binance/API sources.

## Rebuilding an existing database

When Binance 1.0 opens the database manager, it runs the schema-5 cleanup across every local monthly `.db` partition. The cleanup is idempotent and:

1. Drops legacy `key_liquidation_snapshots` and `key_liquidation_observations` tables.
2. Deletes legacy Heatmap/Key Liquidation metric rows, watermarks, and collection-gap rows.
3. Removes retired Heatmap metadata from capture-run JSON and schema metadata.
4. Writes schema version 5, checkpoints the WAL, and compacts changed partitions with `VACUUM`.

Binance OHLC candles, Binance metric snapshots, collector run IDs, and valid Binance provenance are preserved. The same cleanup runs after a monthly Release asset is restored or merged, so a legacy backup cannot reintroduce Heatmap data into the active local database.

## Capture and Replay rules

- OHLC and metric rows retain their source and observation/capture timestamps.
- Spot and USD-M Futures candles remain separate by market.
- Historical data is read only at or before each Replay timestamp; no missing candles or metrics are interpolated.
- A partial candle interval stays a gap. Five-minute flow may be derived from one-minute data only when all five contiguous one-minute candles exist.
- Historical OI, Funding, and Top Trader coverage is reported separately. Missing history is not fabricated.
- Replay and Entry do not consume Heatmap or Key Liquidation context.

## GitHub backup

Monthly partitions are compressed and uploaded to matching GitHub Releases. The repository manifest records schema version 5 and `database_scope: BINANCE_API_ONLY_NO_HEATMAP`. The local `pending_sync.json` queue is cleared only after the asset and remote manifest have both been updated successfully.

The database manager uses the linked repository token supplied by the application. Tokens are not written into SQLite rows, manifests, or capture-run details.
