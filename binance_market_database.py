# -*- coding: utf-8 -*-
"""Monthly SQLite history store for Binance data and sparse CoinGlass Key Levels snapshots.

Only the displayed Key Liquidation Levels rows are persisted; full heatmap images/maps
and other CoinGlass panels are intentionally excluded.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import math
import os
import re
import sqlite3
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

DATABASE_SCHEMA_VERSION = 3
DATABASE_DIRECTORY_NAME = "market_database_local"
DATABASE_REPOSITORY = "dkmbm11-pixel/1"
DATABASE_BRANCH = "main"
DATABASE_MANIFEST_PATH = "database/manifest.json"
DATABASE_RELEASE_TAG_PREFIX = "binance-market-db-"
DATABASE_ASSET_PREFIX = "BINANCE_MARKET_HISTORY_"
EXCLUDED_METRIC_TOKENS = ("heatmap", "liquidation", "key_level", "liquidation_level")


def utc_now_ms():
    return int(time.time() * 1000)


def month_key(timestamp_ms):
    return datetime.fromtimestamp(int(timestamp_ms) / 1000, tz=timezone.utc).strftime("%Y-%m")


def _iso_to_ms(value):
    if value is None or str(value).strip() == "":
        return None
    text = str(value).strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp() * 1000)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _finite_float(value):
    try:
        if value is None or str(value).strip() == "":
            return None
        number = float(str(value).replace(",", "").replace("%", "").strip())
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _safe_json(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return "{}"


def _safe_metric_payload(row):
    allowed = (
        "id", "name", "indicator_value", "last_test_value", "last_test_at",
        "metric_source", "source_basis", "source_status", "source_error",
        "period_status", "period_start_ms", "period_end_ms",
        "period_start_at", "period_end_at", "interval_start_ms",
        "interval_end_ms",
    )
    return {key: row.get(key) for key in allowed if key in row}


class MonthlyMarketDatabase:
    """Append-only-by-observation-time monthly SQLite partitions."""

    def __init__(self, project_root, symbol="BTCUSDT"):
        self.project_root = Path(project_root).resolve()
        self.root = self.project_root / DATABASE_DIRECTORY_NAME
        self.symbol = str(symbol or "BTCUSDT").upper()
        self.root.mkdir(parents=True, exist_ok=True)

    def db_path(self, month):
        month = str(month)
        if not re.fullmatch(r"\d{4}-\d{2}", month):
            raise ValueError("Database month must use YYYY-MM.")
        year = month[:4]
        return self.root / year / f"{self.symbol}_{month}.db"

    def _connect(self, month, create=True):
        path = self.db_path(month)
        if not create and not path.is_file():
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS schema_metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ohlcv_candles (
                symbol TEXT NOT NULL,
                market TEXT NOT NULL,
                interval TEXT NOT NULL,
                open_time_ms INTEGER NOT NULL,
                close_time_ms INTEGER NOT NULL,
                open REAL NOT NULL,
                high REAL NOT NULL,
                low REAL NOT NULL,
                close REAL NOT NULL,
                volume REAL NOT NULL,
                quote_volume REAL,
                trade_count INTEGER,
                taker_buy_base_volume REAL,
                taker_buy_quote_volume REAL,
                source TEXT NOT NULL,
                captured_at_ms INTEGER NOT NULL,
                PRIMARY KEY(symbol, market, interval, open_time_ms, source)
            );
            CREATE INDEX IF NOT EXISTS idx_ohlcv_time
                ON ohlcv_candles(symbol, interval, open_time_ms);
            CREATE TABLE IF NOT EXISTS metric_snapshots (
                symbol TEXT NOT NULL,
                metric_id TEXT NOT NULL,
                market TEXT NOT NULL,
                interval TEXT NOT NULL DEFAULT '',
                observed_at_ms INTEGER NOT NULL,
                captured_at_ms INTEGER NOT NULL,
                value_num REAL,
                value_text TEXT,
                unit TEXT,
                source TEXT NOT NULL,
                status TEXT NOT NULL,
                basis TEXT,
                payload_json TEXT NOT NULL DEFAULT '{}',
                PRIMARY KEY(symbol, metric_id, market, interval, observed_at_ms, source)
            );
            CREATE INDEX IF NOT EXISTS idx_metric_time
                ON metric_snapshots(symbol, metric_id, observed_at_ms);
            CREATE TABLE IF NOT EXISTS key_liquidation_snapshots (
                symbol TEXT NOT NULL,
                range_code TEXT NOT NULL CHECK(range_code IN ('24h','3d','7d')),
                captured_at_ms INTEGER NOT NULL,
                last_seen_at_ms INTEGER NOT NULL,
                observation_count INTEGER NOT NULL DEFAULT 1,
                fingerprint TEXT NOT NULL,
                row_count INTEGER NOT NULL,
                validation_status TEXT NOT NULL,
                range_label_validation TEXT,
                refresh_status TEXT,
                payload_json TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'COINGLASS_LEGEND_KEY_LIQUIDATION_LEVELS',
                PRIMARY KEY(symbol, range_code, captured_at_ms, fingerprint)
            );
            CREATE INDEX IF NOT EXISTS idx_key_liquidation_time
                ON key_liquidation_snapshots(symbol, range_code, captured_at_ms);
            CREATE TABLE IF NOT EXISTS key_liquidation_observations (
                symbol TEXT NOT NULL,
                range_code TEXT NOT NULL CHECK(range_code IN ('24h','3d','7d')),
                observed_at_ms INTEGER NOT NULL,
                snapshot_captured_at_ms INTEGER NOT NULL,
                fingerprint TEXT NOT NULL,
                PRIMARY KEY(symbol, range_code, observed_at_ms, fingerprint)
            );
            CREATE INDEX IF NOT EXISTS idx_key_liquidation_observation_time
                ON key_liquidation_observations(symbol, range_code, observed_at_ms);
            CREATE TABLE IF NOT EXISTS source_watermarks (
                source TEXT NOT NULL,
                dataset TEXT NOT NULL,
                symbol TEXT NOT NULL,
                market TEXT NOT NULL,
                interval TEXT NOT NULL DEFAULT '',
                last_open_time_ms INTEGER,
                last_fetch_at_ms INTEGER NOT NULL,
                status TEXT NOT NULL,
                error TEXT,
                PRIMARY KEY(source, dataset, symbol, market, interval)
            );
            CREATE TABLE IF NOT EXISTS collection_gaps (
                source TEXT NOT NULL,
                dataset TEXT NOT NULL,
                symbol TEXT NOT NULL,
                market TEXT NOT NULL,
                interval TEXT NOT NULL DEFAULT '',
                gap_start_ms INTEGER NOT NULL,
                gap_end_ms INTEGER NOT NULL,
                recovery_status TEXT NOT NULL,
                updated_at_ms INTEGER NOT NULL,
                error TEXT,
                PRIMARY KEY(source, dataset, symbol, market, interval, gap_start_ms, gap_end_ms)
            );
            CREATE TABLE IF NOT EXISTS capture_runs (
                run_id TEXT PRIMARY KEY,
                captured_at_ms INTEGER NOT NULL,
                status TEXT NOT NULL,
                candle_rows_inserted INTEGER NOT NULL DEFAULT 0,
                metric_rows_inserted INTEGER NOT NULL DEFAULT 0,
                details_json TEXT NOT NULL DEFAULT '{}'
            );
        """)
        # Backfill one exact-time observation for each legacy full snapshot. This
        # preserves old Replay coverage while future unchanged reads get their own
        # lightweight observation row without duplicating the full payload.
        conn.execute("""
            INSERT OR IGNORE INTO key_liquidation_observations(
                symbol,range_code,observed_at_ms,snapshot_captured_at_ms,fingerprint
            )
            SELECT symbol,range_code,captured_at_ms,captured_at_ms,fingerprint
            FROM key_liquidation_snapshots
        """)
        conn.execute(
            "INSERT OR REPLACE INTO schema_metadata(key, value) VALUES('schema_version', ?)",
            (str(DATABASE_SCHEMA_VERSION),),
        )
        conn.commit()
        return conn

    def list_months(self):
        months = []
        for path in self.root.glob("*/*.db"):
            match = re.fullmatch(rf"{re.escape(self.symbol)}_(\d{{4}}-\d{{2}})\.db", path.name)
            if match:
                months.append(match.group(1))
        return sorted(set(months))

    def _month_for_timestamp(self, timestamp_ms):
        return month_key(timestamp_ms)

    def save_candles(self, candles, *, source="BINANCE_API", default_market="BINANCE_USDM_FUTURES",
                     captured_at_ms=None):
        captured_at_ms = int(captured_at_ms or utc_now_ms())
        grouped = {}
        rejected = 0
        for raw in candles if isinstance(candles, (list, tuple)) else []:
            if not isinstance(raw, dict):
                rejected += 1
                continue
            try:
                symbol = str(raw.get("symbol") or self.symbol).upper()
                market = str(raw.get("market") or default_market).upper()
                interval = str(raw.get("interval") or "").lower()
                open_ms = int(raw["open_time_ms"])
                close_ms = int(raw["close_time_ms"])
                o, h, low, c, volume = (
                    float(raw[k]) for k in ("open", "high", "low", "close", "volume")
                )
            except (KeyError, TypeError, ValueError, OverflowError):
                rejected += 1
                continue
            optional = {
                "quote_volume": _finite_float(raw.get("quote_volume")),
                "trade_count": (int(raw["trade_count"]) if raw.get("trade_count") is not None else None),
                "taker_buy_base_volume": _finite_float(raw.get("taker_buy_base_volume")),
                "taker_buy_quote_volume": _finite_float(raw.get("taker_buy_quote_volume")),
            }
            if (
                symbol != self.symbol or not interval or open_ms <= 0 or close_ms < open_ms
                or not all(math.isfinite(x) for x in (o, h, low, c, volume))
                or min(o, h, low, c) <= 0 or h < max(o, c, low) or low > min(o, c)
                or volume < 0
            ):
                rejected += 1
                continue
            grouped.setdefault(self._month_for_timestamp(open_ms), []).append((
                symbol, market, interval, open_ms, close_ms, o, h, low, c, volume,
                optional["quote_volume"], optional["trade_count"],
                optional["taker_buy_base_volume"], optional["taker_buy_quote_volume"],
                str(source), captured_at_ms,
            ))

        inserted = 0
        changed_months = []
        sql = """
            INSERT OR IGNORE INTO ohlcv_candles(
                symbol, market, interval, open_time_ms, close_time_ms,
                open, high, low, close, volume, quote_volume, trade_count,
                taker_buy_base_volume, taker_buy_quote_volume, source, captured_at_ms
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """
        for month, rows in grouped.items():
            conn = self._connect(month)
            try:
                before = conn.total_changes
                conn.executemany(sql, rows)
                count = conn.total_changes - before
                conn.commit()
                inserted += count
                if count:
                    changed_months.append(month)
            finally:
                conn.close()
        if grouped:
            latest = max(
                (int(row[3]) for rows in grouped.values() for row in rows),
                default=None,
            )
            if latest is not None:
                self.update_watermark(
                    source=source, dataset="ohlcv", market=default_market,
                    interval="MULTI", last_open_time_ms=latest, status="READY",
                )
        return {"inserted": inserted, "rejected": rejected, "months": sorted(set(changed_months))}

    def save_metrics(self, metrics, *, captured_at_ms=None):
        captured_at_ms = int(captured_at_ms or utc_now_ms())
        grouped = {}
        rejected = 0
        for row in metrics if isinstance(metrics, (list, tuple)) else []:
            if not isinstance(row, dict):
                rejected += 1
                continue
            metric_id = str(row.get("id") or row.get("metric_id") or "").strip().lower()
            if not metric_id or any(token in metric_id for token in EXCLUDED_METRIC_TOKENS):
                continue
            source = str(row.get("metric_source") or row.get("source") or "BINANCE_REST").strip()
            if "binance" not in source.lower() and "api" not in source.lower():
                continue
            observed = (
                _iso_to_ms(row.get("last_test_at") or row.get("observed_at"))
                or _finite_float(row.get("timestamp_ms"))
                or _finite_float(row.get("period_end_ms"))
                or captured_at_ms
            )
            observed = int(observed)
            raw_value = row.get("indicator_value")
            if raw_value in (None, "", "UNAVAILABLE"):
                raw_value = row.get("last_test_value")
            value_text = None if raw_value is None else str(raw_value)
            value_num = _finite_float(raw_value)
            status = str(row.get("source_status") or row.get("status") or "UNKNOWN").upper()
            explicit_market = str(row.get("market") or "").strip().upper()
            source_upper = source.upper()
            if explicit_market:
                market = explicit_market
            elif metric_id.startswith("spot_") or "BINANCE SPOT" in source_upper:
                market = "BINANCE_SPOT"
            elif (
                metric_id.startswith(("futures_", "open_interest_", "funding_", "top_trader_"))
                or metric_id in ("btc_price", "top_trader_positions", "top_trader_accounts")
                or "BINANCE FUT" in source_upper
                or "BINANCE_USDM" in source_upper
            ):
                market = "BINANCE_USDM_FUTURES"
            else:
                market = "BINANCE_SPOT_AND_USDM"
            interval = str(row.get("tf") or row.get("interval") or "").lower()
            basis = row.get("source_basis") or row.get("basis")
            payload = _safe_metric_payload(row)
            item = (
                self.symbol, metric_id, market, interval, observed, captured_at_ms,
                value_num, value_text, row.get("unit"), source, status,
                str(basis or ""), _safe_json(payload),
            )
            grouped.setdefault(self._month_for_timestamp(observed), []).append(item)

        inserted = 0
        changed_months = []
        sql = """
            INSERT OR IGNORE INTO metric_snapshots(
                symbol, metric_id, market, interval, observed_at_ms, captured_at_ms,
                value_num, value_text, unit, source, status, basis, payload_json
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
        """
        for month, rows in grouped.items():
            conn = self._connect(month)
            try:
                before = conn.total_changes
                conn.executemany(sql, rows)
                count = conn.total_changes - before
                conn.commit()
                inserted += count
                if count:
                    changed_months.append(month)
            finally:
                conn.close()
        return {"inserted": inserted, "rejected": rejected, "months": sorted(set(changed_months))}


    def save_key_liquidation_levels(self, liquidation_results, *, captured_at_ms=None):
        """Persist changed full snapshots plus every validated observation timestamp.

        Full level payloads remain deduplicated by consecutive content. Repeated
        unchanged DOM reads create small observation rows that point to the stored
        payload, allowing Replay to use the true observation time without relying
        on last_seen_at_ms or fabricating/interpolating levels.
        """
        captured_at_ms = int(captured_at_ms or utc_now_ms())
        results = liquidation_results if isinstance(liquidation_results, dict) else {}
        inserted = refreshed = unchanged = observations_recorded = rejected = 0
        changed_months = []
        for range_code in ("24h", "3d", "7d"):
            source_payload = results.get(range_code)
            if not isinstance(source_payload, dict):
                continue
            raw_levels = source_payload.get("levels")
            if not isinstance(raw_levels, list) or not raw_levels:
                continue
            levels = [dict(row) if isinstance(row, dict) else {"raw_row": str(row)}
                      for row in raw_levels]
            captured = _iso_to_ms(source_payload.get("captured_at_local")) or captured_at_ms
            if captured <= 0:
                rejected += 1
                continue
            month = month_key(captured)
            levels_json = _safe_json(levels)
            fingerprint = hashlib.sha256(
                (range_code + "|" + levels_json).encode("utf-8")
            ).hexdigest()
            dom_validation = source_payload.get("dom_validation")
            dom_validation = dom_validation if isinstance(dom_validation, dict) else {}
            refresh = source_payload.get("refresh")
            refresh = refresh if isinstance(refresh, dict) else {}
            refresh_status = (
                source_payload.get("refresh_verification")
                or ("CLICKED" if refresh.get("clicked") else "UNKNOWN")
            )
            stored_payload = {
                "schema_version": source_payload.get("schema_version", "1.1"),
                "symbol": source_payload.get("symbol", "BTC"),
                "range_code": range_code,
                "range_label": source_payload.get("range_label"),
                "captured_at_local": source_payload.get("captured_at_local"),
                "capture_batch_id": source_payload.get("capture_batch_id"),
                "capture_mode": source_payload.get("capture_mode"),
                "row_count": len(levels),
                "levels": levels,
                "dom_validation": dom_validation,
                "range_label_validation": source_payload.get("range_label_validation"),
                "expected_range_label": source_payload.get("expected_range_label"),
                "detected_range_label": source_payload.get("detected_range_label"),
                "range_label_checked_at_local": source_payload.get("range_label_checked_at_local"),
                "refresh": refresh,
                "refresh_verification": refresh_status,
                "raw_key_liquidation_levels_text": source_payload.get(
                    "raw_key_liquidation_levels_text"
                ),
                "notes": source_payload.get("notes") or [],
            }
            validation_status = str(dom_validation.get("status") or "UNKNOWN").upper()
            range_label_validation = str(
                source_payload.get("range_label_validation") or "UNKNOWN"
            ).upper()
            conn = self._connect(month)
            try:
                latest = conn.execute("""
                    SELECT captured_at_ms,last_seen_at_ms,observation_count,fingerprint
                    FROM key_liquidation_snapshots
                    WHERE symbol=? AND range_code=?
                    ORDER BY captured_at_ms DESC LIMIT 1
                """, (self.symbol, range_code)).fetchone()
                snapshot_captured_at = captured
                if latest and str(latest[3]) == fingerprint:
                    # Never attach a newly received observation to a snapshot whose
                    # original capture time is later than the observation being stored.
                    if captured < int(latest[0]):
                        rejected += 1
                        continue
                    snapshot_captured_at = int(latest[0])
                    before_observation = conn.total_changes
                    conn.execute("""
                        INSERT OR IGNORE INTO key_liquidation_observations(
                            symbol,range_code,observed_at_ms,snapshot_captured_at_ms,fingerprint
                        ) VALUES(?,?,?,?,?)
                    """, (
                        self.symbol, range_code, captured, snapshot_captured_at, fingerprint,
                    ))
                    observation_added = conn.total_changes > before_observation
                    if observation_added:
                        observations_recorded += 1
                        changed_months.append(month)

                    last_seen = int(latest[1] or latest[0])
                    if captured >= last_seen + 60 * 60 * 1000:
                        conn.execute("""
                            UPDATE key_liquidation_snapshots
                            SET last_seen_at_ms=?, observation_count=observation_count+1
                            WHERE symbol=? AND range_code=? AND captured_at_ms=? AND fingerprint=?
                        """, (
                            captured, self.symbol, range_code, snapshot_captured_at, fingerprint,
                        ))
                        refreshed += 1
                        changed_months.append(month)
                    else:
                        unchanged += 1
                    conn.commit()
                    continue

                conn.execute("""
                    INSERT INTO key_liquidation_snapshots(
                        symbol,range_code,captured_at_ms,last_seen_at_ms,observation_count,
                        fingerprint,row_count,validation_status,range_label_validation,
                        refresh_status,payload_json,source
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                """, (
                    self.symbol, range_code, captured, captured, 1, fingerprint,
                    len(levels), validation_status, range_label_validation,
                    str(refresh_status), _safe_json(stored_payload),
                    "COINGLASS_LEGEND_KEY_LIQUIDATION_LEVELS",
                ))
                conn.execute("""
                    INSERT OR IGNORE INTO key_liquidation_observations(
                        symbol,range_code,observed_at_ms,snapshot_captured_at_ms,fingerprint
                    ) VALUES(?,?,?,?,?)
                """, (self.symbol, range_code, captured, captured, fingerprint))
                conn.commit()
                inserted += 1
                observations_recorded += 1
                changed_months.append(month)
            except sqlite3.Error:
                conn.rollback()
                rejected += 1
            finally:
                conn.close()
        return {
            "inserted": inserted,
            "refreshed": refreshed,
            "unchanged_skipped": unchanged,
            "observations_recorded": observations_recorded,
            "rejected": rejected,
            "ranges_received": sum(
                1 for code in ("24h", "3d", "7d")
                if isinstance(results.get(code), dict)
                and isinstance(results[code].get("levels"), list)
                and bool(results[code].get("levels"))
            ),
            "months": sorted(set(changed_months)),
        }

    def update_watermark(self, *, source, dataset, market, interval="", last_open_time_ms=None,
                         status="READY", error=None, fetched_at_ms=None):
        fetched_at_ms = int(fetched_at_ms or utc_now_ms())
        month = month_key(fetched_at_ms)
        conn = self._connect(month)
        try:
            conn.execute("""
                INSERT INTO source_watermarks(
                    source, dataset, symbol, market, interval,
                    last_open_time_ms, last_fetch_at_ms, status, error
                ) VALUES(?,?,?,?,?,?,?,?,?)
                ON CONFLICT(source, dataset, symbol, market, interval) DO UPDATE SET
                    last_open_time_ms = CASE
                        WHEN excluded.last_open_time_ms IS NULL THEN source_watermarks.last_open_time_ms
                        WHEN source_watermarks.last_open_time_ms IS NULL THEN excluded.last_open_time_ms
                        ELSE MAX(source_watermarks.last_open_time_ms, excluded.last_open_time_ms)
                    END,
                    last_fetch_at_ms = MAX(source_watermarks.last_fetch_at_ms, excluded.last_fetch_at_ms),
                    status = excluded.status,
                    error = excluded.error
            """, (
                str(source), str(dataset), self.symbol, str(market), str(interval or ""),
                int(last_open_time_ms) if last_open_time_ms is not None else None,
                fetched_at_ms, str(status).upper(), str(error)[:1000] if error else None,
            ))
            conn.commit()
        finally:
            conn.close()

    def latest_watermark(self, *, source, dataset, market, interval=""):
        latest = None
        for path in self.root.glob("*/*.db"):
            try:
                conn = sqlite3.connect(str(path))
                row = conn.execute("""
                    SELECT last_open_time_ms FROM source_watermarks
                    WHERE source=? AND dataset=? AND symbol=? AND market=? AND interval=?
                """, (str(source), str(dataset), self.symbol, str(market), str(interval or ""))).fetchone()
                conn.close()
                if row and row[0] is not None:
                    latest = max(int(row[0]), latest or 0)
            except sqlite3.Error:
                continue
        return latest

    def resolve_gaps_through(self, *, source, dataset, market, interval, last_contiguous_ms):
        """Mark previously detected collection gaps as recovered when the watermark passes them."""
        resolved = 0
        for path in self.root.glob("*/*.db"):
            try:
                conn = sqlite3.connect(str(path), timeout=15)
                try:
                    before = conn.total_changes
                    conn.execute("""
                        UPDATE collection_gaps
                        SET recovery_status='RECOVERED_BY_BACKFILL',
                            updated_at_ms=?
                        WHERE source=? AND dataset=? AND symbol=? AND market=? AND interval=?
                          AND gap_end_ms<=? AND recovery_status NOT IN (
                              'RECOVERED_BY_BACKFILL', 'CLOSED'
                          )
                    """, (
                        utc_now_ms(), str(source), str(dataset), self.symbol,
                        str(market), str(interval or ""), int(last_contiguous_ms),
                    ))
                    resolved += conn.total_changes - before
                    conn.commit()
                finally:
                    conn.close()
            except sqlite3.Error:
                continue
        return resolved

    def record_gap(self, *, source, dataset, market, interval, gap_start_ms, gap_end_ms,
                   status, error=None, updated_at_ms=None):
        updated_at_ms = int(updated_at_ms or utc_now_ms())
        conn = self._connect(month_key(updated_at_ms))
        try:
            conn.execute("""
                INSERT INTO collection_gaps(
                    source, dataset, symbol, market, interval, gap_start_ms,
                    gap_end_ms, recovery_status, updated_at_ms, error
                ) VALUES(?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(source, dataset, symbol, market, interval, gap_start_ms, gap_end_ms)
                DO UPDATE SET recovery_status=excluded.recovery_status,
                              updated_at_ms=excluded.updated_at_ms, error=excluded.error
            """, (
                source, dataset, self.symbol, market, interval or "", int(gap_start_ms),
                int(gap_end_ms), str(status).upper(), updated_at_ms, str(error)[:1000] if error else None,
            ))
            conn.commit()
        finally:
            conn.close()

    def record_capture_run(self, *, captured_at_ms, candle_count, metric_count, details, status="ANALYZE_SUCCESS"):
        conn = self._connect(month_key(captured_at_ms))
        run_id = uuid.uuid4().hex
        try:
            conn.execute("""
                INSERT INTO capture_runs(
                    run_id, captured_at_ms, status, candle_rows_inserted,
                    metric_rows_inserted, details_json
                ) VALUES(?,?,?,?,?,?)
            """, (
                run_id, int(captured_at_ms), str(status).upper(),
                int(candle_count), int(metric_count), _safe_json(details),
            ))
            conn.commit()
        finally:
            conn.close()
        return run_id

    def checkpoint(self, month):
        path = self.db_path(month)
        if not path.is_file():
            return
        conn = sqlite3.connect(str(path), timeout=30)
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.commit()
        finally:
            conn.close()

    def pending_path(self):
        return self.root / "pending_sync.json"

    def _read_pending_state(self):
        try:
            value = json.loads(self.pending_path().read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    def pending_months(self):
        value = self._read_pending_state()
        return sorted(set(str(x) for x in value.get("months", []) if re.fullmatch(r"\d{4}-\d{2}", str(x))))

    def pending_version(self, month):
        value = self._read_pending_state()
        versions = value.get("month_versions") if isinstance(value.get("month_versions"), dict) else {}
        return int(versions.get(str(month), 0) or 0)

    def mark_pending(self, months):
        state = self._read_pending_state()
        values = set(self.pending_months())
        values.update(str(x) for x in months if re.fullmatch(r"\d{4}-\d{2}", str(x)))
        versions = state.get("month_versions") if isinstance(state.get("month_versions"), dict) else {}
        stamp = utc_now_ms()
        for month in months:
            month = str(month)
            if re.fullmatch(r"\d{4}-\d{2}", month):
                versions[month] = max(stamp, int(versions.get(month, 0) or 0) + 1)
        payload = {
            "months": sorted(values), "month_versions": versions,
            "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        temp = self.pending_path().with_suffix(".tmp")
        temp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(temp, self.pending_path())

    def clear_pending(self, month, expected_version=None):
        state = self._read_pending_state()
        versions = state.get("month_versions") if isinstance(state.get("month_versions"), dict) else {}
        if expected_version is not None and int(versions.get(str(month), 0) or 0) != int(expected_version):
            return False
        values = [x for x in self.pending_months() if x != str(month)]
        versions.pop(str(month), None)
        temp = self.pending_path().with_suffix(".tmp")
        temp.write_text(json.dumps({
            "months": values, "month_versions": versions,
            "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        }, indent=2), encoding="utf-8")
        os.replace(temp, self.pending_path())
        return True

    def latest_collector_run(self):
        """Return compact, non-secret metadata for the newest persisted collector run."""
        accepted_collectors = {
            "GITHUB_ACTIONS_SCHEDULED", "GITHUB_ACTIONS", "LOCAL_WINDOWS",
        }
        runtime_fields = {
            "github_event_name", "github_run_id", "runner_environment",
            "runner_os", "runner_arch",
        }
        latest = None
        for month in self.list_months():
            path = self.db_path(month)
            if not path.is_file():
                continue
            try:
                uri = path.resolve().as_uri() + "?mode=ro"
                conn = sqlite3.connect(uri, uri=True, timeout=10)
                try:
                    has_table = conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='capture_runs'"
                    ).fetchone()
                    if not has_table:
                        continue
                    rows = conn.execute("""
                        SELECT run_id,captured_at_ms,status,details_json
                        FROM capture_runs
                        ORDER BY captured_at_ms DESC
                    """).fetchall()
                finally:
                    conn.close()
            except sqlite3.Error:
                continue

            # The newest capture may be an ANALYZE_SUCCESS. Walk backward until
            # the newest recognized collector run is found for this partition.
            for row in rows:
                try:
                    details = json.loads(row[3] or "{}")
                except (TypeError, ValueError, json.JSONDecodeError):
                    details = {}
                details = details if isinstance(details, dict) else {}
                collector = str(details.get("collector") or "").strip().upper()
                if collector not in accepted_collectors:
                    continue

                runtime = details.get("runtime") if isinstance(details.get("runtime"), dict) else {}
                diagnostics = (
                    details.get("failure_diagnostics")
                    if isinstance(details.get("failure_diagnostics"), dict) else {}
                )
                failed_datasets = details.get("failed_datasets")
                if not isinstance(failed_datasets, list):
                    failed_datasets = []
                raw_dataset_results = details.get("results")
                compact_dataset_results = []
                if isinstance(raw_dataset_results, list):
                    for result in raw_dataset_results:
                        if not isinstance(result, dict):
                            continue
                        dataset = str(result.get("dataset") or "").strip()
                        if not dataset:
                            continue
                        item = {
                            "dataset": dataset,
                            "status": str(result.get("status") or "UNKNOWN").strip().upper(),
                        }
                        try:
                            inserted = int(result.get("inserted") or 0)
                        except (TypeError, ValueError, OverflowError):
                            inserted = None
                        if inserted is not None and inserted >= 0:
                            item["inserted"] = inserted
                        months = result.get("months")
                        if isinstance(months, list):
                            valid_months = sorted({
                                str(month) for month in months
                                if re.fullmatch(r"\d{4}-\d{2}", str(month))
                            })
                            if valid_months:
                                item["months"] = valid_months
                        compact_dataset_results.append(item)

                restored_months = details.get("restored_months")
                compact_restored_months = (
                    sorted({
                        str(month) for month in restored_months
                        if re.fullmatch(r"\d{4}-\d{2}", str(month))
                    })
                    if isinstance(restored_months, list) else []
                )
                compact_details = {
                    "collector": collector,
                    "runtime": {
                        key: runtime[key] for key in sorted(runtime_fields)
                        if key in runtime and runtime[key] is not None
                    },
                    "failed_datasets": [str(item) for item in failed_datasets],
                    "dataset_results_recorded": isinstance(raw_dataset_results, list),
                    "dataset_results": compact_dataset_results,
                    "restored_months": compact_restored_months,
                    "failure_diagnostics": {
                        "failed_dataset_count": int(
                            diagnostics.get("failed_dataset_count") or len(failed_datasets)
                        ),
                        "api_failure_class_counts": (
                            diagnostics.get("api_failure_class_counts")
                            if isinstance(diagnostics.get("api_failure_class_counts"), dict)
                            else {}
                        ),
                        "failure_pattern_counts": (
                            diagnostics.get("failure_pattern_counts")
                            if isinstance(diagnostics.get("failure_pattern_counts"), dict)
                            else {}
                        ),
                    },
                }
                candidate = {
                    "run_id": str(row[0]),
                    "captured_at_ms": int(row[1]),
                    "status": str(row[2]).upper(),
                    "details": compact_details,
                }
                if latest is None or candidate["captured_at_ms"] > latest["captured_at_ms"]:
                    latest = candidate
                break
        return latest

    def write_local_manifest(self):
        partitions = []
        for month in self.list_months():
            path = self.db_path(month)
            if not path.is_file():
                continue
            self.checkpoint(month)
            partitions.append({
                "month": month,
                "file": str(path.relative_to(self.root)).replace("\\", "/"),
                "size_bytes": path.stat().st_size,
                "sha256": _sha256_file(path),
            })
        manifest = {
            "schema_version": DATABASE_SCHEMA_VERSION,
            "symbol": self.symbol,
            "partitioning": "UTC_CALENDAR_MONTH",
            "heatmap_storage": "KEY_LIQUIDATION_LEVELS_ONLY_NO_FULL_HEATMAP",
            "key_liquidation_levels_storage": "FULL_SNAPSHOTS_DEDUPLICATED_BY_CONSECUTIVE_CONTENT",
            "partitions": partitions,
            "latest_collector_run": self.latest_collector_run(),
            "storage_mode": "LOCAL_ONLY",
            "remote_release_sync_enabled": False,
            "pending_sync_months": [],
            "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        target = self.root / "manifest.json"
        temp = target.with_suffix(".tmp")
        temp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, target)
        return manifest


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def record_analysis_snapshot(project_root, indicators, ohlc_context, liquidation_results=None):
    """Persist Binance API/OHLC plus sparse complete CoinGlass Key Levels snapshots."""
    manager = MonthlyMarketDatabase(project_root)
    captured_at = utc_now_ms()
    context = ohlc_context if isinstance(ohlc_context, dict) else {}
    frames = context.get("timeframes") if isinstance(context.get("timeframes"), dict) else {}
    candles = []
    for interval, frame in frames.items():
        frame = frame if isinstance(frame, dict) else {}
        for candle in frame.get("candles") or []:
            if not isinstance(candle, dict):
                continue
            item = dict(candle)
            item["interval"] = str(interval).lower()
            item["market"] = "BINANCE_USDM_FUTURES"
            candles.append(item)
    candle_result = manager.save_candles(
        candles, source="BINANCE_USDM_PUBLIC_KLINES", default_market="BINANCE_USDM_FUTURES",
        captured_at_ms=captured_at,
    )
    metric_result = manager.save_metrics(indicators or [], captured_at_ms=captured_at)
    key_levels_result = manager.save_key_liquidation_levels(
        liquidation_results or {}, captured_at_ms=captured_at,
    )
    details = {
        "ohlc_status": context.get("status", "UNAVAILABLE"),
        "ohlc_source": context.get("source", "Binance USD-M Futures public Klines"),
        "heatmap_persisted": False,
        "liquidation_results_received": bool(liquidation_results),
        "key_liquidation_levels": {
            "snapshots_inserted": key_levels_result["inserted"],
            "observations_recorded": key_levels_result["observations_recorded"],
            "observations_refreshed": key_levels_result["refreshed"],
            "unchanged_skipped": key_levels_result["unchanged_skipped"],
            "ranges_received": key_levels_result["ranges_received"],
        },
    }
    run_id = manager.record_capture_run(
        captured_at_ms=captured_at,
        candle_count=candle_result["inserted"],
        metric_count=metric_result["inserted"],
        details=details,
    )
    months = sorted(
        set(candle_result["months"]) | set(metric_result["months"])
        | set(key_levels_result["months"]) | {month_key(captured_at)}
    )
    manifest = manager.write_local_manifest()
    return {
        "status": "LOCAL_SAVED_LOCAL_ONLY",
        "storage_mode": "LOCAL_ONLY",
        "run_id": run_id,
        "captured_at_ms": captured_at,
        "months": months,
        "candle_rows_inserted": candle_result["inserted"],
        "metric_rows_inserted": metric_result["inserted"],
        "key_liquidation_snapshots_inserted": key_levels_result["inserted"],
        "key_liquidation_observations_refreshed": key_levels_result["refreshed"],
        "key_liquidation_unchanged_skipped": key_levels_result["unchanged_skipped"],
        "key_liquidation_ranges_received": key_levels_result["ranges_received"],
        "key_liquidation_rejected": key_levels_result["rejected"],
        "key_liquidation_levels_saved": bool(
            key_levels_result["inserted"]
            or key_levels_result["refreshed"]
            or key_levels_result["unchanged_skipped"]
        ),
        "key_liquidation_status": (
            "NEW_SNAPSHOT" if key_levels_result["inserted"] else
            "UNCHANGED_REFRESHED" if key_levels_result["refreshed"] else
            "UNCHANGED_DEDUPLICATED" if key_levels_result["unchanged_skipped"] else
            "NO_LEVEL_ROWS" if not key_levels_result["ranges_received"] else
            "SAVE_ERROR"
        ),
        "rejected_candles": candle_result["rejected"],
        "rejected_metrics": metric_result["rejected"],
        "heatmap_saved": False,
        "local_root": str(manager.root),
        "pending_sync_months": [],
    }


def _github_json(method, url, token, payload=None, allow_404=False, timeout=45):
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + str(token).strip(),
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Binance-1.0-Market-Database",
    }
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:1000]
        if allow_404 and exc.code == 404:
            return None
        raise RuntimeError(f"GitHub API HTTP {exc.code}: {detail}") from None
    except URLError as exc:
        raise RuntimeError(f"GitHub network error: {exc.reason}") from None
    if not raw:
        return {}
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RuntimeError("GitHub API returned an unexpected non-JSON response.") from None
    if not isinstance(value, dict):
        raise RuntimeError("GitHub API returned an unexpected JSON shape.")
    return value


def _github_download_asset(asset, token):
    url = str(asset.get("url") or "")
    if not url:
        raise RuntimeError("Release asset is missing its API URL.")
    request = Request(url, headers={
        "Accept": "application/octet-stream",
        "Authorization": "Bearer " + str(token).strip(),
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Binance-1.0-Market-Database",
    })
    try:
        with urlopen(request, timeout=120) as response:
            data = response.read()
    except (HTTPError, URLError) as exc:
        raise RuntimeError(f"Cannot download existing database release asset: {exc}") from None
    return data


def _release_for_month(repository, token, month, create=False):
    tag = DATABASE_RELEASE_TAG_PREFIX + str(month)
    base = f"https://api.github.com/repos/{repository}/releases"
    release = _github_json("GET", f"{base}/tags/{quote(tag, safe='')}", token, allow_404=True)
    if release is None and create:
        release = _github_json("POST", base, token, {
            "tag_name": tag,
            "name": f"Binance 1.0 Market Database · {month}",
            "body": (
                f"Monthly SQLite partition for BTCUSDT market history ({month} UTC). "
                "Stores Binance API observations, OHLC and sparse full CoinGlass Legend Key Liquidation Levels snapshots; "
                "full Heatmap maps/images and other CoinGlass panels are excluded."
            ),
            "draft": False,
            "prerelease": False,
        })
    return release


def merge_sqlite_databases(target_path, incoming_path):
    """Union records from an incoming archive into a local monthly database."""
    target_path, incoming_path = Path(target_path), Path(incoming_path)
    if not incoming_path.is_file() or target_path.resolve() == incoming_path.resolve():
        return 0
    month_match = re.search(r"_(\d{4}-\d{2})\.db$", target_path.name)
    if not month_match:
        raise ValueError("Target monthly database name is invalid.")
    if not target_path.is_file():
        raise FileNotFoundError(f"Target monthly database does not exist: {target_path}")
    # Upgrade older local partitions before merging; incoming Release assets can predate Key Levels.
    project_root = target_path.parent.parent.parent
    initializer = MonthlyMarketDatabase(project_root)._connect(month_match.group(1))
    initializer.close()
    target = sqlite3.connect(str(target_path), timeout=30)
    target.row_factory = sqlite3.Row
    target.execute("PRAGMA busy_timeout=30000")
    inserted = 0
    try:
        target.execute("ATTACH DATABASE ? AS incoming", (str(incoming_path.resolve()),))
        incoming_tables = {
            row[0] for row in target.execute(
                "SELECT name FROM incoming.sqlite_master WHERE type='table'"
            ).fetchall()
        }
        for table in ("ohlcv_candles", "metric_snapshots", "capture_runs"):
            if table not in incoming_tables:
                continue
            columns = [row[1] for row in target.execute(f"PRAGMA table_info({table})").fetchall()]
            column_sql = ",".join('"' + name + '"' for name in columns)
            before = target.total_changes
            target.execute(f"INSERT OR IGNORE INTO main.{table}({column_sql}) SELECT {column_sql} FROM incoming.{table}")
            inserted += target.total_changes - before

        if "key_liquidation_snapshots" in incoming_tables:
            before = target.total_changes
            target.execute("""
                INSERT INTO main.key_liquidation_snapshots(
                    symbol,range_code,captured_at_ms,last_seen_at_ms,observation_count,
                    fingerprint,row_count,validation_status,range_label_validation,
                    refresh_status,payload_json,source
                )
                SELECT symbol,range_code,captured_at_ms,last_seen_at_ms,observation_count,
                       fingerprint,row_count,validation_status,range_label_validation,
                       refresh_status,payload_json,source
                FROM incoming.key_liquidation_snapshots
                WHERE 1
                ON CONFLICT(symbol,range_code,captured_at_ms,fingerprint) DO UPDATE SET
                    last_seen_at_ms=MAX(key_liquidation_snapshots.last_seen_at_ms,
                                        excluded.last_seen_at_ms),
                    observation_count=MAX(key_liquidation_snapshots.observation_count,
                                          excluded.observation_count)
            """)
            inserted += target.total_changes - before

        rows = target.execute("SELECT source,dataset,symbol,market,interval,last_open_time_ms,last_fetch_at_ms,status,error FROM incoming.source_watermarks").fetchall()
        for row in rows:
            target.execute("""
                INSERT INTO source_watermarks(
                    source,dataset,symbol,market,interval,last_open_time_ms,last_fetch_at_ms,status,error
                ) VALUES(?,?,?,?,?,?,?,?,?)
                ON CONFLICT(source,dataset,symbol,market,interval) DO UPDATE SET
                    last_open_time_ms=CASE
                        WHEN excluded.last_open_time_ms IS NULL THEN source_watermarks.last_open_time_ms
                        WHEN source_watermarks.last_open_time_ms IS NULL THEN excluded.last_open_time_ms
                        ELSE MAX(source_watermarks.last_open_time_ms, excluded.last_open_time_ms) END,
                    last_fetch_at_ms=MAX(source_watermarks.last_fetch_at_ms, excluded.last_fetch_at_ms),
                    status=CASE WHEN excluded.last_fetch_at_ms >= source_watermarks.last_fetch_at_ms
                                THEN excluded.status ELSE source_watermarks.status END,
                    error=CASE WHEN excluded.last_fetch_at_ms >= source_watermarks.last_fetch_at_ms
                               THEN excluded.error ELSE source_watermarks.error END
            """, tuple(row))

        rows = target.execute("""
            SELECT source,dataset,symbol,market,interval,gap_start_ms,gap_end_ms,
                   recovery_status,updated_at_ms,error FROM incoming.collection_gaps
        """).fetchall()
        for row in rows:
            target.execute("""
                INSERT INTO collection_gaps(
                    source,dataset,symbol,market,interval,gap_start_ms,gap_end_ms,
                    recovery_status,updated_at_ms,error
                ) VALUES(?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(source,dataset,symbol,market,interval,gap_start_ms,gap_end_ms)
                DO UPDATE SET recovery_status=CASE WHEN excluded.updated_at_ms >= collection_gaps.updated_at_ms
                    THEN excluded.recovery_status ELSE collection_gaps.recovery_status END,
                    updated_at_ms=MAX(collection_gaps.updated_at_ms,excluded.updated_at_ms),
                    error=CASE WHEN excluded.updated_at_ms >= collection_gaps.updated_at_ms
                    THEN excluded.error ELSE collection_gaps.error END
            """, tuple(row))
        target.commit()
    finally:
        # Closing the connection safely detaches the attached database. SQLite can
        # report SQLITE_LOCKED for an explicit DETACH while an internal cursor remains.
        target.close()
    return inserted


def restore_release_month(project_root, token, repository, month):
    """Download and merge the current monthly Release asset when it already exists."""
    manager = MonthlyMarketDatabase(project_root)
    release = _release_for_month(repository, token, month, create=False)
    if not release:
        return {"restored": False, "reason": "NO_REMOTE_RELEASE"}
    canonical = DATABASE_ASSET_PREFIX + str(month) + ".db.gz"
    assets = release.get("assets") or []
    asset = next((x for x in assets if x.get("name") == canonical), None)
    if asset is None:
        candidates = [x for x in assets if str(x.get("name", "")).startswith(DATABASE_ASSET_PREFIX + str(month) + ".db.gz")]
        asset = max(candidates, key=lambda x: x.get("updated_at") or "", default=None)
    if asset is None:
        return {"restored": False, "reason": "NO_DATABASE_ASSET"}
    raw = _github_download_asset(asset, token)
    try:
        db_bytes = gzip.decompress(raw)
    except OSError:
        raise RuntimeError("Remote monthly database asset is not a valid gzip archive.") from None
    target = manager.db_path(month)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix="binance-db-restore-", suffix=".db", dir=str(target.parent), delete=False) as handle:
        temp_path = Path(handle.name)
        handle.write(db_bytes)
    try:
        check = sqlite3.connect(str(temp_path))
        try:
            result = check.execute("PRAGMA integrity_check").fetchone()
            if not result or result[0] != "ok":
                raise RuntimeError("Remote SQLite integrity check failed.")
        finally:
            check.close()
        if target.exists():
            merge_sqlite_databases(target, temp_path)
        else:
            os.replace(temp_path, target)
    finally:
        if temp_path.exists():
            temp_path.unlink()
    return {"restored": True, "asset": asset.get("name"), "size_bytes": len(raw)}


def _upload_release_asset(repository, release_id, name, payload, token):
    url = (
        f"https://uploads.github.com/repos/{repository}/releases/{int(release_id)}/assets?"
        + urlencode({"name": name})
    )
    request = Request(url, data=payload, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + str(token).strip(),
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Binance-1.0-Market-Database",
        "Content-Type": "application/gzip",
    }, method="POST")
    try:
        with urlopen(request, timeout=180) as response:
            raw = response.read()
    except (HTTPError, URLError) as exc:
        detail = ""
        if isinstance(exc, HTTPError):
            detail = exc.read().decode("utf-8", errors="replace")[:1000]
        raise RuntimeError(f"GitHub Release asset upload failed: {exc} {detail}") from None
    result = json.loads(raw.decode("utf-8"))
    if not isinstance(result, dict) or not result.get("id"):
        raise RuntimeError("GitHub did not confirm the uploaded database asset.")
    return result


def _update_remote_manifest(repository, token, branch, month, partition, latest_collector_run=None):
    path = DATABASE_MANIFEST_PATH
    url = f"https://api.github.com/repos/{repository}/contents/{quote(path, safe='/')}"
    current = _github_json("GET", url + "?" + urlencode({"ref": branch}), token, allow_404=True)
    manifest = {"schema_version": DATABASE_SCHEMA_VERSION, "symbol": "BTCUSDT",
                "partitioning": "UTC_CALENDAR_MONTH",
                "heatmap_storage": "KEY_LIQUIDATION_LEVELS_ONLY_NO_FULL_HEATMAP",
            "key_liquidation_levels_storage": "FULL_SNAPSHOTS_DEDUPLICATED_BY_CONSECUTIVE_CONTENT",
            "partitions": {}, "latest_collector_run": None}
    sha = None
    if current:
        sha = current.get("sha")
        try:
            encoded = current.get("content") or ""
            manifest = json.loads(base64.b64decode(encoded).decode("utf-8"))
        except Exception:
            raise RuntimeError("Remote database manifest exists but cannot be decoded safely.") from None
        if not isinstance(manifest, dict):
            raise RuntimeError("Remote database manifest has an invalid structure.")
    partitions = manifest.setdefault("partitions", {})
    if isinstance(partitions, list):
        partitions = {str(item.get("month")): item for item in partitions if isinstance(item, dict)}
        manifest["partitions"] = partitions
    partitions[str(month)] = partition
    if isinstance(latest_collector_run, dict):
        try:
            candidate_time = int(latest_collector_run.get("captured_at_ms") or 0)
            current_latest = manifest.get("latest_collector_run")
            current_time = (
                int(current_latest.get("captured_at_ms") or 0)
                if isinstance(current_latest, dict) else 0
            )
        except (TypeError, ValueError, OverflowError):
            candidate_time = 0
            current_time = 0
        if candidate_time > current_time:
            # Preserve only the collector summary allowlisted by latest_collector_run().
            manifest["latest_collector_run"] = latest_collector_run
    manifest.update({
        "schema_version": DATABASE_SCHEMA_VERSION,
        "symbol": "BTCUSDT",
        "partitioning": "UTC_CALENDAR_MONTH",
        "heatmap_storage": "KEY_LIQUIDATION_LEVELS_ONLY_NO_FULL_HEATMAP",
            "key_liquidation_levels_storage": "FULL_SNAPSHOTS_DEDUPLICATED_BY_CONSECUTIVE_CONTENT",
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
    })
    payload = {
        "message": f"Update Binance market database manifest {month}",
        "content": base64.b64encode(json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")).decode("ascii"),
        "branch": branch,
    }
    if sha:
        payload["sha"] = sha
    result = _github_json("PUT", url, token, payload)
    commit_sha = (result.get("commit") or {}).get("sha")
    if not commit_sha:
        raise RuntimeError("GitHub did not confirm the database manifest commit.")
    return commit_sha


def sync_month_to_github(project_root, token, repository, month, branch=DATABASE_BRANCH):
    """Merge remote records, then safely replace the single compressed asset for a month."""
    token = str(token or "").strip()
    if not token:
        raise ValueError("GitHub token is missing; database remains queued locally.")
    manager = MonthlyMarketDatabase(project_root)
    local_path = manager.db_path(month)
    if not local_path.is_file():
        return {"month": month, "status": "SKIPPED_NO_LOCAL_DATABASE"}

    expected_pending_version = manager.pending_version(month)
    restored = restore_release_month(project_root, token, repository, month)
    manager.checkpoint(month)
    release = _release_for_month(repository, token, month, create=True)
    if not release or not release.get("id"):
        raise RuntimeError(f"Cannot create or find GitHub Release for {month}.")
    assets = release.get("assets") or []
    canonical = DATABASE_ASSET_PREFIX + str(month) + ".db.gz"
    with open(local_path, "rb") as stream:
        compressed = gzip.compress(stream.read(), compresslevel=6, mtime=0)
    digest = hashlib.sha256(compressed).hexdigest()

    current = next((x for x in assets if x.get("name") == canonical), None)
    if current and str(current.get("digest") or "").lower() in {
        "sha256:" + digest, digest
    }:
        asset = current
        skipped_upload = True
    else:
        temp_name = f"{canonical}.next-{digest[:12]}"
        existing_temp = next((x for x in assets if x.get("name") == temp_name), None)
        if existing_temp:
            _github_json("DELETE", existing_temp["url"], token)
        asset = _upload_release_asset(repository, release["id"], temp_name, compressed, token)
        skipped_upload = False
        # The new asset is verified remotely before the previous canonical asset is removed.
        if int(asset.get("size") or -1) != len(compressed):
            raise RuntimeError("Uploaded Release asset size does not match the local archive.")
        # Optimistic concurrency guard: do not replace a monthly asset if another
        # collector/client changed it after our initial restore.
        latest_release = _release_for_month(repository, token, month, create=False)
        latest_assets = (latest_release or {}).get("assets") or []
        latest_current = next((x for x in latest_assets if x.get("name") == canonical), None)
        initial_identity = (
            (current or {}).get("id"),
            (current or {}).get("digest"),
            (current or {}).get("updated_at"),
        )
        latest_identity = (
            (latest_current or {}).get("id"),
            (latest_current or {}).get("digest"),
            (latest_current or {}).get("updated_at"),
        )
        if latest_identity != initial_identity:
            raise RuntimeError(
                f"Monthly database {month} changed on GitHub during sync; "
                "kept local data queued for a safe merge retry."
            )
        if current:
            deleted = _github_json("DELETE", current["url"], token, allow_404=True)
            if deleted is None:
                raise RuntimeError(
                    f"Monthly database {month} asset changed before replacement; "
                    "kept local data queued for retry."
                )
        rename_result = _github_json("PATCH", asset["url"], token, {
            "name": canonical,
            "label": f"Binance 1.0 monthly SQLite database · {month}",
        })
        asset = rename_result if rename_result.get("id") else asset

    partition = {
        "month": str(month),
        "release_tag": DATABASE_RELEASE_TAG_PREFIX + str(month),
        "asset_name": asset.get("name") or canonical,
        "asset_id": asset.get("id"),
        "asset_size_bytes": asset.get("size"),
        "compressed_sha256": digest,
        "local_db_size_bytes": local_path.stat().st_size,
        "status": "SYNCED",
        "synced_at_utc": datetime.now(timezone.utc).isoformat(),
        "remote_merge": restored,
    }
    latest_collector_run = manager.latest_collector_run()
    manifest_commit = _update_remote_manifest(
        repository, token, branch, month, partition,
        latest_collector_run=latest_collector_run,
    )
    # Keep the local queue until both the Release asset and repository manifest are updated.
    manager.clear_pending(month, expected_version=expected_pending_version)
    local_manifest = manager.write_local_manifest()
    return {
        "month": str(month),
        "status": "SYNCED",
        "asset_name": partition["asset_name"],
        "asset_size_bytes": asset.get("size"),
        "compressed_sha256": digest,
        "upload_skipped_unchanged": skipped_upload,
        "remote_merge": restored,
        "manifest_commit": manifest_commit,
        "local_manifest_partitions": len(local_manifest["partitions"]),
    }


def sync_monthly_databases(project_root, token, repository=DATABASE_REPOSITORY, months=None,
                           branch=DATABASE_BRANCH):
    manager = MonthlyMarketDatabase(project_root)
    requested = set(manager.pending_months())
    requested.update(str(x) for x in (months or []) if re.fullmatch(r"\d{4}-\d{2}", str(x)))
    results = []
    errors = []
    for month in sorted(requested):
        try:
            results.append(sync_month_to_github(project_root, token, repository, month, branch=branch))
        except Exception as exc:
            manager.mark_pending([month])
            errors.append({"month": month, "error": f"{type(exc).__name__}: {exc}"})
    manager.write_local_manifest()
    if errors:
        raise RuntimeError("Some monthly database partitions remain queued: " + json.dumps(errors, ensure_ascii=False))
    return {"status": "SYNCED", "partitions": results, "pending_months": manager.pending_months()}


def read_ohlcv_range(project_root, market, interval, start_ms, end_ms):
    """Read monthly candles for Replay; prefer stored 5m rows, then derive missing 5m from 1m."""
    root = Path(project_root).resolve() / DATABASE_DIRECTORY_NAME
    market = str(market or "").upper()
    interval = str(interval or "").lower()
    db_market = "BINANCE_SPOT" if market == "SPOT" else "BINANCE_USDM_FUTURES"
    start_ms, end_ms = int(start_ms), int(end_ms)
    if start_ms <= 0 or end_ms < start_ms:
        raise ValueError("Invalid database OHLC range.")

    query_start = start_ms - (start_ms % 300_000) if interval == "5m" else start_ms

    def read_rows(stored_interval, query_end):
        rows_by_open = {}
        for path in sorted(root.glob("*/*.db")):
            if not path.is_file():
                continue
            try:
                conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
                try:
                    tables = {
                        str(row[0]) for row in conn.execute(
                            "SELECT name FROM sqlite_master WHERE type='table'"
                        ).fetchall()
                    }
                    if "capture_runs" in tables:
                        rows = conn.execute("""
                            SELECT o.open_time_ms,o.close_time_ms,o.open,o.high,o.low,o.close,o.volume,
                                   o.quote_volume,o.taker_buy_base_volume,o.taker_buy_quote_volume,
                                   o.source,o.captured_at_ms,c.run_id,c.status,c.details_json
                            FROM ohlcv_candles o
                            LEFT JOIN capture_runs c ON c.run_id=(
                                SELECT cr.run_id FROM capture_runs cr
                                WHERE cr.captured_at_ms=o.captured_at_ms
                                ORDER BY cr.rowid DESC LIMIT 1
                            )
                            WHERE o.symbol=? AND o.market=? AND o.interval=?
                              AND o.open_time_ms>=? AND o.open_time_ms<=?
                            ORDER BY o.open_time_ms
                        """, (
                            "BTCUSDT", db_market, stored_interval, query_start, query_end,
                        )).fetchall()
                    else:
                        rows = conn.execute("""
                            SELECT open_time_ms,close_time_ms,open,high,low,close,volume,
                                   quote_volume,taker_buy_base_volume,taker_buy_quote_volume,
                                   source,captured_at_ms,NULL,NULL,NULL
                            FROM ohlcv_candles
                            WHERE symbol=? AND market=? AND interval=?
                              AND open_time_ms>=? AND open_time_ms<=?
                            ORDER BY open_time_ms
                        """, (
                            "BTCUSDT", db_market, stored_interval, query_start, query_end,
                        )).fetchall()
                finally:
                    conn.close()
                for row in rows:
                    try:
                        source_name = str(row[10] or "UNKNOWN")
                        captured_at_ms = int(row[11]) if row[11] is not None else None
                        try:
                            capture_details = json.loads(row[14] or "{}") if row[14] else {}
                        except (TypeError, ValueError, json.JSONDecodeError):
                            capture_details = {}
                        capture_details = capture_details if isinstance(capture_details, dict) else {}
                        expected_dataset = f"{db_market}:{stored_interval}"
                        dataset_result = next((
                            result for result in capture_details.get("results", [])
                            if isinstance(result, dict)
                            and str(result.get("dataset") or "").upper() == expected_dataset
                        ), None)
                        item = {
                            "open_time_ms": int(row[0]), "close_time_ms": int(row[1]),
                            "open": float(row[2]), "high": float(row[3]), "low": float(row[4]),
                            "close": float(row[5]), "volume": float(row[6]),
                            "quote_volume": float(row[7]) if row[7] is not None else 0.0,
                            "taker_buy_volume": float(row[8]) if row[8] is not None else 0.0,
                            "taker_buy_quote_volume": float(row[9]) if row[9] is not None else 0.0,
                            "_source_provenance": {
                                "source": source_name,
                                "captured_at_ms": captured_at_ms,
                                "capture_run_id": str(row[12]) if row[12] else None,
                                "capture_run_status": str(row[13]) if row[13] else None,
                                "collector": str(capture_details.get("collector") or "") or None,
                                "dataset": expected_dataset,
                                "dataset_result_status": (
                                    str(dataset_result.get("status") or "").upper()
                                    if dataset_result else None
                                ),
                                "dataset_result_inserted": (
                                    int(dataset_result.get("inserted") or 0)
                                    if dataset_result and dataset_result.get("inserted") is not None
                                    else None
                                ),
                            },
                        }
                        if all(math.isfinite(item[k]) for k in (
                            "open", "high", "low", "close", "volume", "quote_volume",
                            "taker_buy_volume", "taker_buy_quote_volume",
                        )):
                            rows_by_open[item["open_time_ms"]] = item
                    except (TypeError, ValueError, OverflowError):
                        continue
            except sqlite3.Error:
                continue
        return rows_by_open

    if interval != "5m":
        rows_by_open = read_rows(interval, end_ms)
        return [
            rows_by_open[key] for key in sorted(rows_by_open)
            if start_ms <= key <= end_ms
        ]

    # Collector can persist native 5m klines. Prefer those exact rows and only
    # derive buckets absent from the native archive using five complete 1m rows.
    direct_5m = read_rows("5m", end_ms)
    result_by_open = {
        open_ms: item
        for open_ms, item in direct_5m.items()
        if open_ms % 300_000 == 0
        and item["close_time_ms"] == open_ms + 299_999
        and start_ms <= open_ms <= end_ms
    }

    # Read enough 1m rows to complete the final requested 5m bucket. Missing
    # minutes remain gaps; no volume or flow is interpolated.
    minute_rows = read_rows("1m", end_ms + 4 * 60_000)
    buckets = {}
    for item in minute_rows.values():
        bucket = (item["open_time_ms"] // 300_000) * 300_000
        if bucket in result_by_open or bucket < start_ms or bucket > end_ms:
            continue
        buckets.setdefault(bucket, []).append(item)

    for bucket, minute_group in sorted(buckets.items()):
        minute_group.sort(key=lambda x: x["open_time_ms"])
        if len(minute_group) != 5:
            continue
        expected = [bucket + index * 60_000 for index in range(5)]
        if [item["open_time_ms"] for item in minute_group] != expected:
            continue
        result_by_open[bucket] = {
            "open_time_ms": bucket,
            "close_time_ms": bucket + 299_999,
            "open": minute_group[0]["open"],
            "high": max(item["high"] for item in minute_group),
            "low": min(item["low"] for item in minute_group),
            "close": minute_group[-1]["close"],
            "volume": math.fsum(item["volume"] for item in minute_group),
            "quote_volume": math.fsum(item["quote_volume"] for item in minute_group),
            "taker_buy_volume": math.fsum(item["taker_buy_volume"] for item in minute_group),
            "taker_buy_quote_volume": math.fsum(item["taker_buy_quote_volume"] for item in minute_group),
            "_source_provenance": {
                "kind": "DERIVED_FROM_1M",
                "source_records": [
                    item.get("_source_provenance") or {} for item in minute_group
                ],
            },
        }
    return [result_by_open[key] for key in sorted(result_by_open)]


def read_key_liquidation_snapshots(project_root, start_ms, end_ms):
    """Read complete Key Levels snapshots in a timestamp-bounded Replay window."""
    root = Path(project_root).resolve() / DATABASE_DIRECTORY_NAME
    start_ms, end_ms = int(start_ms), int(end_ms)
    if start_ms <= 0 or end_ms < start_ms:
        return []
    output = []
    for path in sorted(root.glob("*/*.db")):
        if not path.is_file():
            continue
        try:
            conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
            try:
                tables = {
                    str(row[0]) for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                if "key_liquidation_snapshots" not in tables:
                    continue
                if "key_liquidation_observations" in tables:
                    rows = conn.execute("""
                        SELECT s.range_code,o.observed_at_ms,o.snapshot_captured_at_ms,
                               s.last_seen_at_ms,s.observation_count,s.row_count,
                               s.validation_status,s.range_label_validation,
                               s.refresh_status,s.payload_json
                        FROM key_liquidation_observations o
                        JOIN key_liquidation_snapshots s
                          ON s.symbol=o.symbol
                         AND s.range_code=o.range_code
                         AND s.captured_at_ms=o.snapshot_captured_at_ms
                         AND s.fingerprint=o.fingerprint
                        WHERE o.symbol=? AND o.observed_at_ms>=? AND o.observed_at_ms<=?
                        ORDER BY o.observed_at_ms,o.range_code
                    """, ("BTCUSDT", start_ms, end_ms)).fetchall()
                    rows = list(rows)
                    # Preserve the original capture timestamp from older partitions if
                    # an observation row was not backfilled into that database yet.
                    legacy_rows = conn.execute("""
                        SELECT s.range_code,s.captured_at_ms,s.captured_at_ms,
                               s.last_seen_at_ms,s.observation_count,s.row_count,
                               s.validation_status,s.range_label_validation,
                               s.refresh_status,s.payload_json
                        FROM key_liquidation_snapshots s
                        WHERE s.symbol=? AND s.captured_at_ms>=? AND s.captured_at_ms<=?
                          AND NOT EXISTS (
                              SELECT 1 FROM key_liquidation_observations o
                              WHERE o.symbol=s.symbol AND o.range_code=s.range_code
                                AND o.observed_at_ms=s.captured_at_ms
                                AND o.snapshot_captured_at_ms=s.captured_at_ms
                                AND o.fingerprint=s.fingerprint
                          )
                        ORDER BY s.captured_at_ms,s.range_code
                    """, ("BTCUSDT", start_ms, end_ms)).fetchall()
                    rows.extend(legacy_rows)
                else:
                    rows = conn.execute("""
                        SELECT range_code,captured_at_ms,captured_at_ms,last_seen_at_ms,
                               observation_count,row_count,validation_status,
                               range_label_validation,refresh_status,payload_json
                        FROM key_liquidation_snapshots
                        WHERE symbol=? AND captured_at_ms>=? AND captured_at_ms<=?
                        ORDER BY captured_at_ms,range_code
                    """, ("BTCUSDT", start_ms, end_ms)).fetchall()
                for row in rows:
                    try:
                        payload = json.loads(row[9])
                    except (TypeError, ValueError):
                        payload = {}
                    output.append({
                        "range_code": row[0],
                        "captured_at_ms": int(row[1]),
                        "snapshot_captured_at_ms": int(row[2]),
                        "last_seen_at_ms": int(row[3]),
                        "observation_count": int(row[4]),
                        "row_count": int(row[5]),
                        "validation_status": row[6],
                        "range_label_validation": row[7],
                        "refresh_status": row[8],
                        "payload": payload,
                    })
            finally:
                conn.close()
        except sqlite3.Error:
            continue
    return sorted(output, key=lambda item: (item["captured_at_ms"], item["range_code"]))



def inspect_database_inventory(project_root, start_ms=None, end_ms=None):
    """Run SQLite integrity checks and report per-month row counts for Replay audit.

    This inspects only local monthly partitions. Callers should restore the requested
    GitHub Release range first, then attach this result to the Replay report.
    """
    root = Path(project_root).resolve() / DATABASE_DIRECTORY_NAME
    if start_ms is not None or end_ms is not None:
        if start_ms is None or end_ms is None:
            raise ValueError("Both start_ms and end_ms are required for a bounded inventory.")
        start_ms, end_ms = int(start_ms), int(end_ms)
        if start_ms <= 0 or end_ms < start_ms:
            raise ValueError("Invalid database inventory range.")
        start_month = month_key(start_ms)
        end_month = month_key(end_ms)
    else:
        start_month = end_month = None

    table_names = (
        "ohlcv_candles", "metric_snapshots", "key_liquidation_snapshots",
        "key_liquidation_observations", "source_watermarks", "collection_gaps",
        "capture_runs",
    )
    months = []
    for path in sorted(root.glob("*/*.db")):
        if not path.is_file():
            continue
        month = path.stem.rsplit("_", 1)[-1]
        if start_month is not None and (month < start_month or month > end_month):
            continue
        item = {
            "month": month,
            "file_size_bytes": int(path.stat().st_size),
            "integrity_check": "NOT_RUN",
            "schema_version": None,
            "table_counts": {},
            "ohlcv_by_market_interval": {},
            "metrics_by_id": {},
            "key_liquidation_by_range": {},
            "key_liquidation_observations_by_range": {},
            "watermark_status_counts": {},
            "collection_gap_status_counts": {},
            "capture_run_status_counts": {},
            "latest_capture_run": None,
            "latest_collector_run": None,
            "error": None,
        }
        try:
            uri = path.resolve().as_uri() + "?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=10)
            try:
                integrity_rows = conn.execute("PRAGMA integrity_check").fetchall()
                integrity_values = [str(row[0]) for row in integrity_rows]
                item["integrity_check"] = (
                    "ok" if integrity_values == ["ok"] else "; ".join(integrity_values[:10])
                )
                tables = {
                    str(row[0]) for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                for table in table_names:
                    if table in tables:
                        item["table_counts"][table] = int(
                            conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                        )
                    else:
                        item["table_counts"][table] = 0
                if "schema_metadata" in tables:
                    row = conn.execute(
                        "SELECT value FROM schema_metadata WHERE key='schema_version'"
                    ).fetchone()
                    item["schema_version"] = str(row[0]) if row else None
                if "ohlcv_candles" in tables:
                    rows = conn.execute("""
                        SELECT market,interval,COUNT(*)
                        FROM ohlcv_candles
                        WHERE symbol='BTCUSDT'
                        GROUP BY market,interval
                        ORDER BY market,interval
                    """).fetchall()
                    item["ohlcv_by_market_interval"] = {
                        str(market) + ":" + str(interval): int(count)
                        for market, interval, count in rows
                    }
                if "metric_snapshots" in tables:
                    rows = conn.execute("""
                        SELECT metric_id,COUNT(*)
                        FROM metric_snapshots
                        WHERE symbol='BTCUSDT'
                        GROUP BY metric_id
                        ORDER BY metric_id
                    """).fetchall()
                    item["metrics_by_id"] = {
                        str(metric_id): int(count) for metric_id, count in rows
                    }
                if "key_liquidation_snapshots" in tables:
                    rows = conn.execute("""
                        SELECT range_code,COUNT(*),SUM(row_count)
                        FROM key_liquidation_snapshots
                        WHERE symbol='BTCUSDT'
                        GROUP BY range_code
                        ORDER BY range_code
                    """).fetchall()
                    item["key_liquidation_by_range"] = {
                        str(code): {
                            "snapshots": int(count),
                            "level_rows": int(row_count or 0),
                        }
                        for code, count, row_count in rows
                    }
                if "key_liquidation_observations" in tables:
                    rows = conn.execute("""
                        SELECT range_code,COUNT(*)
                        FROM key_liquidation_observations
                        WHERE symbol='BTCUSDT'
                        GROUP BY range_code
                        ORDER BY range_code
                    """).fetchall()
                    item["key_liquidation_observations_by_range"] = {
                        str(code): int(count) for code, count in rows
                    }
                if "source_watermarks" in tables:
                    rows = conn.execute("""
                        SELECT status,COUNT(*) FROM source_watermarks
                        GROUP BY status ORDER BY status
                    """).fetchall()
                    item["watermark_status_counts"] = {
                        str(status): int(count) for status, count in rows
                    }
                if "collection_gaps" in tables:
                    rows = conn.execute("""
                        SELECT recovery_status,COUNT(*) FROM collection_gaps
                        GROUP BY recovery_status ORDER BY recovery_status
                    """).fetchall()
                    item["collection_gap_status_counts"] = {
                        str(status): int(count) for status, count in rows
                    }
                if "capture_runs" in tables:
                    rows = conn.execute("""
                        SELECT status,COUNT(*) FROM capture_runs
                        GROUP BY status ORDER BY status
                    """).fetchall()
                    item["capture_run_status_counts"] = {
                        str(status): int(count) for status, count in rows
                    }
                    capture_rows = conn.execute("""
                        SELECT run_id,captured_at_ms,status,details_json
                        FROM capture_runs
                        ORDER BY captured_at_ms DESC
                    """).fetchall()
                    for capture_row in capture_rows:
                        try:
                            details = json.loads(capture_row[3] or "{}")
                        except (TypeError, ValueError, json.JSONDecodeError):
                            details = {}
                        details = details if isinstance(details, dict) else {}
                        record = {
                            "run_id": str(capture_row[0]),
                            "captured_at_ms": int(capture_row[1]),
                            "status": str(capture_row[2]),
                            "details": details,
                        }
                        if item["latest_capture_run"] is None:
                            item["latest_capture_run"] = record
                        if (
                            item["latest_collector_run"] is None
                            and str(details.get("collector") or "").upper()
                                in {"GITHUB_ACTIONS_SCHEDULED", "GITHUB_ACTIONS", "LOCAL_WINDOWS"}
                        ):
                            item["latest_collector_run"] = record
                            break
            finally:
                conn.close()
        except Exception as exc:
            item["integrity_check"] = "ERROR"
            item["error"] = f"{type(exc).__name__}: {exc}"
        months.append(item)

    total_counts = {
        table: sum(int(month.get("table_counts", {}).get(table) or 0) for month in months)
        for table in table_names
    }
    integrity_ok = bool(months) and all(
        month.get("integrity_check") == "ok" for month in months
    )
    capture_run_status_counts = {}
    latest_capture_run = None
    latest_collector_run = None
    for month in months:
        for status, count in (month.get("capture_run_status_counts") or {}).items():
            capture_run_status_counts[status] = (
                capture_run_status_counts.get(status, 0) + int(count)
            )
        candidate = month.get("latest_capture_run")
        if candidate and (
            latest_capture_run is None
            or int(candidate.get("captured_at_ms") or 0)
               > int(latest_capture_run.get("captured_at_ms") or 0)
        ):
            latest_capture_run = candidate
        collector_candidate = month.get("latest_collector_run")
        if collector_candidate and (
            latest_collector_run is None
            or int(collector_candidate.get("captured_at_ms") or 0)
               > int(latest_collector_run.get("captured_at_ms") or 0)
        ):
            latest_collector_run = collector_candidate
    return {
        "status": "READY" if integrity_ok else ("NO_LOCAL_PARTITIONS" if not months else "PARTIAL"),
        "partition_count": len(months),
        "integrity_ok_count": sum(1 for month in months if month.get("integrity_check") == "ok"),
        "integrity_error_count": sum(1 for month in months if month.get("integrity_check") != "ok"),
        "total_file_size_bytes": sum(int(month.get("file_size_bytes") or 0) for month in months),
        "total_table_counts": total_counts,
        "capture_run_status_counts": capture_run_status_counts,
        "latest_capture_run": latest_capture_run,
        "latest_collector_run": latest_collector_run,
        "months": months,
        "scope": {
            "start_month": start_month,
            "end_month": end_month,
            "integrity_method": "SQLITE_PRAGMA_INTEGRITY_CHECK",
            "row_counts_are_local_restored_partitions": True,
        },
    }


def read_historical_metric_context(project_root, start_ms, end_ms):
    """Read stored OI, funding and Top Trader history without synthesizing missing samples."""
    root = Path(project_root).resolve() / DATABASE_DIRECTORY_NAME
    start_ms, end_ms = int(start_ms), int(end_ms)
    output = {
        "open_interest_15m": [],
        "funding": [],
        "top_trader_positions_1h": [],
        "top_trader_accounts_1h": [],
    }
    # The desktop ANALYZE snapshots and the scheduled collector use different
    # metric IDs/units. Normalize both to the exact Binance historical API shape.
    mappings = (
        # Only the collector's 5m OI series is used for Replay deltas.
        # Desktop 4h-only snapshots are stored but are not relabelled as 5m samples.
        (("open_interest_value_5m",), "open_interest_15m",
         "timestamp", "sumOpenInterestValue"),
        # Only collector rows have the exchange's actual fundingTime. Desktop
        # funding_4h metrics are latest-value observations timestamped at ANALYZE;
        # they must not be relabelled as historical settlement events.
        (("funding_rate",), "funding", "fundingTime", "fundingRate"),
        (("top_trader_positions", "top_trader_1h"), "top_trader_positions_1h",
         "timestamp", "longShortRatio"),
        (("top_trader_accounts", "top_trader_accounts_1h"), "top_trader_accounts_1h",
         "timestamp", "longShortRatio"),
    )
    gathered = {key: {} for _metric_ids, key, _ts, _value in mappings}
    priority = {key: {} for _metric_ids, key, _ts, _value in mappings}
    for path in sorted(root.glob("*/*.db")):
        if not path.is_file():
            continue
        try:
            conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
            try:
                tables = {
                    str(row[0]) for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                for metric_ids, output_key, timestamp_key, value_key in mappings:
                    for metric_id in metric_ids:
                        if "capture_runs" in tables:
                            rows = conn.execute("""
                                SELECT m.observed_at_ms,m.value_num,m.status,m.source,m.captured_at_ms,
                                       c.run_id,c.status,c.details_json
                                FROM metric_snapshots m
                                LEFT JOIN capture_runs c ON c.run_id=(
                                    SELECT cr.run_id FROM capture_runs cr
                                    WHERE cr.captured_at_ms=m.captured_at_ms
                                    ORDER BY cr.rowid DESC LIMIT 1
                                )
                                WHERE m.symbol=? AND m.metric_id=? AND m.market=?
                                  AND m.observed_at_ms>=? AND m.observed_at_ms<=?
                                  AND m.value_num IS NOT NULL
                                  AND UPPER(m.status) NOT IN ('MISSING','UNAVAILABLE','ERROR')
                                ORDER BY m.observed_at_ms
                            """, (
                                "BTCUSDT", metric_id, "BINANCE_USDM_FUTURES",
                                start_ms, end_ms,
                            )).fetchall()
                        else:
                            rows = conn.execute("""
                                SELECT observed_at_ms,value_num,status,source,captured_at_ms,
                                       NULL,NULL,NULL
                                FROM metric_snapshots
                                WHERE symbol=? AND metric_id=? AND market=?
                                  AND observed_at_ms>=? AND observed_at_ms<=?
                                  AND value_num IS NOT NULL
                                  AND UPPER(status) NOT IN ('MISSING','UNAVAILABLE','ERROR')
                                ORDER BY observed_at_ms
                            """, (
                                "BTCUSDT", metric_id, "BINANCE_USDM_FUTURES",
                                start_ms, end_ms,
                            )).fetchall()
                        for row in rows:
                            try:
                                stamp, value, status = int(row[0]), float(row[1]), row[2]
                                if not math.isfinite(value):
                                    continue
                                if output_key == "funding" and metric_id == "funding_4h":
                                    value /= 100.0  # Desktop live metric stores rate * 100.
                                capture_details = {}
                                try:
                                    capture_details = json.loads(row[7] or "{}") if row[7] else {}
                                except (TypeError, ValueError, json.JSONDecodeError):
                                    capture_details = {}
                                capture_details = capture_details if isinstance(capture_details, dict) else {}
                                result_dataset = {
                                    "funding_rate": "funding_rate",
                                    "open_interest_value_5m": "open_interest",
                                    "top_trader_positions": "top_trader_positions",
                                    "top_trader_accounts": "top_trader_accounts",
                                }.get(metric_id)
                                dataset_result = next((
                                    result for result in capture_details.get("results", [])
                                    if isinstance(result, dict)
                                    and str(result.get("dataset") or "").lower() == str(result_dataset or "").lower()
                                ), None)
                                item = {
                                    timestamp_key: stamp,
                                    value_key: value,
                                    "_source_provenance": {
                                        "source": str(row[3] or "UNKNOWN"),
                                        "captured_at_ms": int(row[4]) if row[4] is not None else None,
                                        "capture_run_id": str(row[5]) if row[5] else None,
                                        "capture_run_status": str(row[6]) if row[6] else None,
                                        "collector": str(capture_details.get("collector") or "") or None,
                                        "metric_id": metric_id,
                                        "dataset": result_dataset,
                                        "dataset_result_status": (
                                            str(dataset_result.get("status") or "").upper()
                                            if dataset_result else None
                                        ),
                                        "dataset_result_inserted": (
                                            int(dataset_result.get("inserted") or 0)
                                            if dataset_result and dataset_result.get("inserted") is not None
                                            else None
                                        ),
                                    },
                                }
                                if output_key == "funding":
                                    item["rateType"] = "Regular"
                                # Prefer collector's raw API values over derived/display-scaled
                                # desktop snapshots when both have the same timestamp.
                                row_priority = 2 if metric_id in (
                                    "funding_rate", "open_interest_value_5m",
                                    "top_trader_positions", "top_trader_accounts",
                                ) else 1
                                if (
                                    stamp not in priority[output_key]
                                    or row_priority >= priority[output_key][stamp]
                                ):
                                    gathered[output_key][stamp] = item
                                    priority[output_key][stamp] = row_priority
                            except (TypeError, ValueError, OverflowError):
                                continue
            finally:
                conn.close()
        except sqlite3.Error:
            continue
    for output_key, by_stamp in gathered.items():
        output[output_key] = [by_stamp[stamp] for stamp in sorted(by_stamp)]
    return output


def restore_database_range(project_root, token, repository, start_ms, end_ms):
    """Restore all monthly Release partitions intersecting a Replay window."""
    from datetime import datetime

    start_ms, end_ms = int(start_ms), int(end_ms)
    if start_ms <= 0 or end_ms < start_ms:
        raise ValueError("Invalid monthly database restore range.")
    token = str(token or "").strip()
    if not token:
        return {
            "status": "SKIPPED_NO_GITHUB_TOKEN",
            "months_requested": [],
            "months_restored": [],
            "months_missing": [],
            "errors": [],
        }

    start = datetime.fromtimestamp(start_ms / 1000, tz=timezone.utc)
    end = datetime.fromtimestamp(end_ms / 1000, tz=timezone.utc)
    cursor = datetime(start.year, start.month, 1, tzinfo=timezone.utc)
    last = datetime(end.year, end.month, 1, tzinfo=timezone.utc)
    months = []
    while cursor <= last:
        months.append(cursor.strftime("%Y-%m"))
        if cursor.month == 12:
            cursor = cursor.replace(year=cursor.year + 1, month=1)
        else:
            cursor = cursor.replace(month=cursor.month + 1)

    restored, missing, errors = [], [], []
    for month in months:
        try:
            result = restore_release_month(project_root, token, repository, month)
            if result.get("restored"):
                restored.append(month)
            else:
                missing.append(month)
        except Exception as exc:
            errors.append({
                "month": month,
                "error": f"{type(exc).__name__}: {exc}",
            })
    manager = MonthlyMarketDatabase(project_root)
    manager.write_local_manifest()
    if errors:
        status = "PARTIAL" if restored or missing else "UNAVAILABLE"
    elif missing:
        status = "PARTIAL" if restored else "NO_REMOTE_PARTITIONS"
    else:
        status = "READY"
    return {
        "status": status,
        "months_requested": months,
        "months_restored": restored,
        "months_missing": missing,
        "errors": errors,
    }


def restore_recent_months(project_root, token, repository=DATABASE_REPOSITORY, count=2):
    """Restore the current and preceding monthly release partitions before backfill."""
    manager = MonthlyMarketDatabase(project_root)
    now = datetime.now(timezone.utc)
    cursor = datetime(now.year, now.month, 1, tzinfo=timezone.utc)
    months = []
    for _ in range(max(1, int(count))):
        months.append(cursor.strftime("%Y-%m"))
        if cursor.month == 1:
            cursor = cursor.replace(year=cursor.year - 1, month=12)
        else:
            cursor = cursor.replace(month=cursor.month - 1)
    restored = []
    for month in sorted(months):
        result = restore_release_month(project_root, token, repository, month)
        if result.get("restored"):
            restored.append(month)
    manager.write_local_manifest()
    return restored
