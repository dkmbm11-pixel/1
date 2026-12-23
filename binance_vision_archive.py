# -*- coding: utf-8 -*-
"""Private local cache for Binance Vision Kline archives.

This module is deliberately isolated from MonthlyMarketDatabase and GitHub Releases.
It downloads only official ZIP archives, verifies the published SHA-256 checksum,
normalizes Spot microsecond timestamps to milliseconds, and keeps coverage gaps
explicit. It does not feed Historical Replay automatically.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import csv
import hashlib
import io
import json
import math
import os
import re
import sqlite3
import time
import zipfile
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

BINANCE_VISION_BASE = "https://data.binance.vision/data"
DEFAULT_SYMBOL = "BTCUSDT"
MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
MAX_CSV_BYTES = 512 * 1024 * 1024
SUPPORTED_INTERVALS_MS = {
    "1m": 60_000,
    "3m": 180_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "2h": 7_200_000,
    "4h": 14_400_000,
    "6h": 21_600_000,
    "8h": 28_800_000,
    "12h": 43_200_000,
    "1d": 86_400_000,
    "3d": 259_200_000,
}
MARKET_PATHS = {"SPOT": "spot", "FUTURES": "futures/um"}


class BinanceVisionArchiveError(RuntimeError):
    """Raised when an archive cannot be safely verified or parsed."""


def default_cache_directory() -> Path:
    """Return a per-user path outside the checked-out project and public database."""
    override = os.environ.get("BINANCE_VISION_CACHE_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        return Path(local_app_data) / "Binance 1.0" / "binance_vision_cache"
    return Path.home() / ".binance_1_0" / "binance_vision_cache"


def _as_date(value) -> date:
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value).strip())


def _period_bounds(period_type: str, period_key: str) -> tuple[date, date]:
    if period_type == "daily":
        start = date.fromisoformat(period_key)
        return start, start + timedelta(days=1)
    if period_type == "monthly":
        start = date.fromisoformat(period_key + "-01")
        if start.month == 12:
            end = date(start.year + 1, 1, 1)
        else:
            end = date(start.year, start.month + 1, 1)
        return start, end
    raise BinanceVisionArchiveError("Archive period_type must be daily or monthly.")


def archive_url(market: str, symbol: str, interval: str,
                period_type: str, period_key: str) -> str:
    market = str(market).upper()
    if market not in MARKET_PATHS:
        raise BinanceVisionArchiveError("Market must be SPOT or FUTURES (USD-M).")
    if interval not in SUPPORTED_INTERVALS_MS:
        raise BinanceVisionArchiveError("Unsupported fixed Kline interval: " + str(interval))
    symbol = str(symbol).upper()
    if not re.fullmatch(r"[A-Z0-9_]{2,30}", symbol):
        raise BinanceVisionArchiveError("Invalid Binance symbol.")
    start, _ = _period_bounds(period_type, period_key)
    suffix = start.strftime("%Y-%m-%d" if period_type == "daily" else "%Y-%m")
    filename = f"{symbol}-{interval}-{suffix}.zip"
    folder = f"{MARKET_PATHS[market]}/{period_type}/klines/{quote(symbol, safe='')}/{quote(interval, safe='')}"
    return f"{BINANCE_VISION_BASE}/{folder}/{quote(filename, safe='-._')}"


def _sha256_text(checksum_text: str) -> str:
    match = re.search(r"(?i)\b([0-9a-f]{64})\b", str(checksum_text or ""))
    if not match:
        raise BinanceVisionArchiveError("Official .CHECKSUM file does not contain a SHA-256 digest.")
    return match.group(1).lower()


def _normalize_timestamp(raw_value, market: str) -> int:
    try:
        stamp = int(raw_value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise BinanceVisionArchiveError("Kline timestamp is not an integer.") from exc
    # Official Binance Public Data documentation specifies Spot timestamps in
    # microseconds from 2025-01-01; USD-M Futures klines remain milliseconds.
    if stamp >= 100_000_000_000_000:
        if market != "SPOT":
            raise BinanceVisionArchiveError("Unexpected microsecond timestamp in USD-M Futures archive.")
        stamp //= 1000
    if stamp < 100_000_000_000 or stamp >= 100_000_000_000_000:
        raise BinanceVisionArchiveError("Kline timestamp unit is not recognized.")
    return stamp


def parse_kline_archive(zip_bytes: bytes, market: str, interval: str,
                        period_type: str, period_key: str) -> list[dict]:
    """Parse and validate the archive without extracting files to disk."""
    market = str(market).upper()
    if market not in MARKET_PATHS:
        raise BinanceVisionArchiveError("Market must be SPOT or FUTURES.")
    if interval not in SUPPORTED_INTERVALS_MS:
        raise BinanceVisionArchiveError("Unsupported fixed Kline interval: " + str(interval))
    period_start, period_end = _period_bounds(period_type, period_key)
    start_ms = int(datetime.combine(period_start, datetime.min.time(), tzinfo=timezone.utc).timestamp() * 1000)
    end_ms = int(datetime.combine(period_end, datetime.min.time(), tzinfo=timezone.utc).timestamp() * 1000)
    interval_ms = SUPPORTED_INTERVALS_MS[interval]
    if not isinstance(zip_bytes, (bytes, bytearray)) or not zip_bytes:
        raise BinanceVisionArchiveError("Archive ZIP is empty.")
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as archive:
            bad_member = archive.testzip()
            if bad_member:
                raise BinanceVisionArchiveError("ZIP CRC test failed for " + str(bad_member))
            csv_members = [
                item for item in archive.infolist()
                if not item.is_dir() and item.filename.lower().endswith(".csv")
            ]
            if len(csv_members) != 1:
                raise BinanceVisionArchiveError("Archive must contain exactly one CSV file.")
            info = csv_members[0]
            if info.file_size <= 0 or info.file_size > MAX_CSV_BYTES:
                raise BinanceVisionArchiveError("CSV uncompressed size is outside the safety limit.")
            raw_csv = archive.read(info)
    except BinanceVisionArchiveError:
        raise
    except (zipfile.BadZipFile, OSError, RuntimeError, KeyError) as exc:
        raise BinanceVisionArchiveError("Invalid Kline ZIP archive: " + str(exc)) from exc

    rows = []
    seen = set()
    try:
        reader = csv.reader(io.StringIO(raw_csv.decode("utf-8-sig")))
        for line_number, raw in enumerate(reader, start=1):
            if not raw or all(not str(cell).strip() for cell in raw):
                continue
            if line_number == 1 and raw and not str(raw[0]).strip().lstrip("-").isdigit():
                # Defensive support for an optional header row.
                continue
            if len(raw) < 12:
                raise BinanceVisionArchiveError(f"CSV row {line_number} has fewer than 12 Kline columns.")
            open_ms = _normalize_timestamp(raw[0], market)
            close_ms = _normalize_timestamp(raw[6], market)
            try:
                opn, high, low, close = (float(raw[index]) for index in (1, 2, 3, 4))
                volume = float(raw[5])
                quote_volume = float(raw[7])
                trade_count = int(float(raw[8]))
                taker_buy_volume = float(raw[9])
                taker_buy_quote_volume = float(raw[10])
            except (TypeError, ValueError, OverflowError) as exc:
                raise BinanceVisionArchiveError(f"CSV row {line_number} contains an invalid numeric value.") from exc
            values = (opn, high, low, close, volume, quote_volume, taker_buy_volume, taker_buy_quote_volume)
            if not all(math.isfinite(value) for value in values):
                raise BinanceVisionArchiveError(f"CSV row {line_number} contains NaN or infinity.")
            if min(opn, high, low, close) <= 0 or high < max(opn, close, low) or low > min(opn, close):
                raise BinanceVisionArchiveError(f"CSV row {line_number} violates OHLC price invariants.")
            if min(volume, quote_volume, taker_buy_volume, taker_buy_quote_volume, trade_count) < 0:
                raise BinanceVisionArchiveError(f"CSV row {line_number} contains a negative volume/trade count.")
            if open_ms % interval_ms != 0 or close_ms + 1 != open_ms + interval_ms:
                raise BinanceVisionArchiveError(f"CSV row {line_number} timestamps do not match {interval}.")
            if not start_ms <= open_ms < end_ms:
                raise BinanceVisionArchiveError(f"CSV row {line_number} is outside the archive period.")
            if open_ms in seen:
                raise BinanceVisionArchiveError(f"Duplicate Kline open timestamp {open_ms}.")
            seen.add(open_ms)
            rows.append({
                "open_time_ms": open_ms,
                "close_time_ms": close_ms,
                "open": opn,
                "high": high,
                "low": low,
                "close": close,
                "volume": volume,
                "quote_volume": quote_volume,
                "number_of_trades": trade_count,
                "taker_buy_volume": taker_buy_volume,
                "taker_buy_quote_volume": taker_buy_quote_volume,
            })
    except UnicodeDecodeError as exc:
        raise BinanceVisionArchiveError("Kline CSV is not UTF-8.") from exc
    if not rows:
        raise BinanceVisionArchiveError("Kline archive contains no valid candles.")
    rows.sort(key=lambda item: item["open_time_ms"])
    return rows


class BinanceVisionLocalCache:
    """Verified Klines stored in a private SQLite file, never in public monthly DB."""

    def __init__(self, cache_directory=None):
        self.directory = Path(cache_directory) if cache_directory is not None else default_cache_directory()
        self.directory = self.directory.expanduser().resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.db_path = self.directory / "binance_vision_archive.sqlite3"
        self._initialize()

    @contextmanager
    def _connect(self):
        # sqlite3.Connection.__exit__ commits/rolls back but does not close the
        # connection. Explicit closure is required on Windows before a local
        # cache directory can be removed or its database can be replaced.
        connection = sqlite3.connect(str(self.db_path), timeout=30.0)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self):
        with self._connect() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS archive_files (
                    market TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    interval TEXT NOT NULL,
                    period_type TEXT NOT NULL,
                    period_key TEXT NOT NULL,
                    archive_url TEXT NOT NULL,
                    status TEXT NOT NULL,
                    sha256 TEXT,
                    row_count INTEGER NOT NULL DEFAULT 0,
                    verified_at_ms INTEGER,
                    error TEXT,
                    PRIMARY KEY (market, symbol, interval, period_type, period_key)
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS klines (
                    market TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    interval TEXT NOT NULL,
                    open_time_ms INTEGER NOT NULL,
                    close_time_ms INTEGER NOT NULL,
                    open REAL NOT NULL,
                    high REAL NOT NULL,
                    low REAL NOT NULL,
                    close REAL NOT NULL,
                    volume REAL NOT NULL,
                    quote_volume REAL NOT NULL,
                    number_of_trades INTEGER NOT NULL,
                    taker_buy_volume REAL NOT NULL,
                    taker_buy_quote_volume REAL NOT NULL,
                    source_period_type TEXT NOT NULL,
                    source_period_key TEXT NOT NULL,
                    PRIMARY KEY (market, symbol, interval, open_time_ms)
                )
            """)
            connection.execute("""
                CREATE INDEX IF NOT EXISTS idx_vision_klines_time
                ON klines (market, symbol, interval, open_time_ms)
            """)

    def _record_status(self, market, symbol, interval, period_type, period_key,
                       url, status, error=None, sha256=None, row_count=0, now_ms=None):
        stamp = int(now_ms if now_ms is not None else time.time() * 1000)
        with self._connect() as connection:
            connection.execute("""
                INSERT INTO archive_files (
                    market, symbol, interval, period_type, period_key, archive_url,
                    status, sha256, row_count, verified_at_ms, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(market, symbol, interval, period_type, period_key)
                DO UPDATE SET archive_url=excluded.archive_url, status=excluded.status,
                    sha256=excluded.sha256, row_count=excluded.row_count,
                    verified_at_ms=excluded.verified_at_ms, error=excluded.error
            """, (
                market, symbol, interval, period_type, period_key, url,
                status, sha256, int(row_count), stamp if status == "READY" else None,
                str(error)[:1200] if error else None,
            ))

    def ingest_archive_bytes(self, market, symbol, interval, period_type, period_key,
                             archive_bytes, checksum_text, url=None, now_ms=None):
        """Verify checksum + ZIP + schema, then atomically replace that period's rows."""
        market = str(market).upper()
        symbol = str(symbol).upper()
        target_url = url or archive_url(market, symbol, interval, period_type, period_key)
        if len(archive_bytes) > MAX_ARCHIVE_BYTES:
            raise BinanceVisionArchiveError("Archive ZIP exceeds the configured download limit.")
        expected_sha = _sha256_text(checksum_text)
        actual_sha = hashlib.sha256(archive_bytes).hexdigest()
        if actual_sha.lower() != expected_sha:
            raise BinanceVisionArchiveError("SHA-256 checksum mismatch; archive was not imported.")
        rows = parse_kline_archive(archive_bytes, market, interval, period_type, period_key)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            start_date, end_date = _period_bounds(period_type, period_key)
            start_ms = int(datetime.combine(start_date, datetime.min.time(), tzinfo=timezone.utc).timestamp() * 1000)
            end_ms = int(datetime.combine(end_date, datetime.min.time(), tzinfo=timezone.utc).timestamp() * 1000)
            connection.execute("""
                DELETE FROM klines
                WHERE market=? AND symbol=? AND interval=?
                  AND open_time_ms>=? AND open_time_ms<?
            """, (market, symbol, interval, start_ms, end_ms))
            connection.executemany("""
                INSERT INTO klines (
                    market, symbol, interval, open_time_ms, close_time_ms,
                    open, high, low, close, volume, quote_volume, number_of_trades,
                    taker_buy_volume, taker_buy_quote_volume, source_period_type, source_period_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, [(
                market, symbol, interval, row["open_time_ms"], row["close_time_ms"],
                row["open"], row["high"], row["low"], row["close"], row["volume"],
                row["quote_volume"], row["number_of_trades"], row["taker_buy_volume"],
                row["taker_buy_quote_volume"], period_type, period_key,
            ) for row in rows])
            connection.execute("""
                INSERT INTO archive_files (
                    market, symbol, interval, period_type, period_key, archive_url,
                    status, sha256, row_count, verified_at_ms, error
                ) VALUES (?, ?, ?, ?, ?, ?, 'READY', ?, ?, ?, NULL)
                ON CONFLICT(market, symbol, interval, period_type, period_key)
                DO UPDATE SET archive_url=excluded.archive_url, status='READY',
                    sha256=excluded.sha256, row_count=excluded.row_count,
                    verified_at_ms=excluded.verified_at_ms, error=NULL
            """, (
                market, symbol, interval, period_type, period_key, target_url,
                actual_sha, len(rows), int(now_ms if now_ms is not None else time.time() * 1000),
            ))
        return {"status": "READY", "row_count": len(rows), "sha256": actual_sha, "archive_url": target_url}

    def read_ohlcv_range(self, market, interval, start_ms, end_ms, symbol=DEFAULT_SYMBOL):
        market = str(market).upper()
        if market not in MARKET_PATHS or interval not in SUPPORTED_INTERVALS_MS:
            raise BinanceVisionArchiveError("Invalid market or interval for local cache read.")
        with self._connect() as connection:
            records = connection.execute("""
                SELECT open_time_ms, close_time_ms, open, high, low, close,
                       volume, quote_volume, number_of_trades,
                       taker_buy_volume, taker_buy_quote_volume
                FROM klines
                WHERE market=? AND symbol=? AND interval=?
                  AND open_time_ms>=? AND open_time_ms<=?
                ORDER BY open_time_ms
            """, (market, str(symbol).upper(), interval, int(start_ms), int(end_ms))).fetchall()
        return [dict(row) for row in records]

    def coverage_report(self, market, interval, start_ms, end_ms, symbol=DEFAULT_SYMBOL, now_ms=None):
        """Count exact expected opens; gaps remain explicit instead of being synthesized."""
        market = str(market).upper()
        if market not in MARKET_PATHS or interval not in SUPPORTED_INTERVALS_MS:
            raise BinanceVisionArchiveError("Invalid market or interval for coverage audit.")
        interval_ms = SUPPORTED_INTERVALS_MS[interval]
        now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
        first = ((int(start_ms) + interval_ms - 1) // interval_ms) * interval_ms
        last = min(int(end_ms) // interval_ms * interval_ms, (now_ms - interval_ms) // interval_ms * interval_ms)
        expected = max(0, (last - first) // interval_ms + 1) if last >= first else 0
        rows = self.read_ohlcv_range(market, interval, first, last, symbol=symbol) if expected else []
        stamps = {int(row["open_time_ms"]) for row in rows}
        missing = []
        if expected:
            cursor = first
            for _ in range(expected):
                if cursor not in stamps and len(missing) < 25:
                    missing.append(cursor)
                cursor += interval_ms
        gap_count = max(0, expected - len(stamps))
        with self._connect() as connection:
            archive_rows = connection.execute("""
                SELECT status, COUNT(*) AS count
                FROM archive_files
                WHERE market=? AND symbol=? AND interval=?
                GROUP BY status ORDER BY status
            """, (market, str(symbol).upper(), interval)).fetchall()
        archive_status_counts = {str(row["status"]): int(row["count"]) for row in archive_rows}
        if expected == 0:
            status = "EMPTY_WINDOW"
        elif gap_count == 0:
            status = "READY"
        else:
            status = "PARTIAL"
        return {
            "status": status,
            "market": market,
            "symbol": str(symbol).upper(),
            "interval": interval,
            "requested_start_ms": int(start_ms),
            "requested_end_ms": int(end_ms),
            "first_expected_open_ms": first if expected else None,
            "last_expected_open_ms": last if expected else None,
            "expected_rows": expected,
            "actual_unique_rows": len(stamps),
            "gap_count": gap_count,
            "missing_open_time_samples_ms": missing,
            "archive_status_counts": archive_status_counts,
            "cache_database": self.db_path.name,
            "storage_scope": "LOCAL_USER_CACHE_NOT_GITHUB_RELEASE",
        }

    def _download_bytes(self, url, max_bytes):
        request = Request(url, headers={
            "User-Agent": "Binance-1.0-Private-Archive-Cache/1.0",
            "Accept": "application/octet-stream,text/plain",
        })
        try:
            with urlopen(request, timeout=30.0) as response:
                if int(getattr(response, "status", 200)) != 200:
                    raise BinanceVisionArchiveError("HTTP " + str(getattr(response, "status", "unknown")))
                payload = response.read(int(max_bytes) + 1)
        except HTTPError:
            raise
        if len(payload) > int(max_bytes):
            raise BinanceVisionArchiveError("Download exceeded the configured size limit.")
        return payload

    def _download_period(self, market, symbol, interval, period_type, period_key, force=False):
        url = archive_url(market, symbol, interval, period_type, period_key)
        with self._connect() as connection:
            old = connection.execute("""
                SELECT status, sha256, row_count FROM archive_files
                WHERE market=? AND symbol=? AND interval=? AND period_type=? AND period_key=?
            """, (market, symbol, interval, period_type, period_key)).fetchone()
        if old and old["status"] == "READY" and not force:
            return {"status": "CACHED_VERIFIED", "row_count": int(old["row_count"] or 0), "archive_url": url}
        try:
            archive_bytes = self._download_bytes(url, MAX_ARCHIVE_BYTES)
        except HTTPError as exc:
            if int(getattr(exc, "code", 0) or 0) == 404:
                self._record_status(market, symbol, interval, period_type, period_key, url, "NOT_FOUND", "HTTP 404")
                return {"status": "NOT_FOUND", "archive_url": url}
            message = f"HTTP {getattr(exc, 'code', 'ERROR')}: {exc}"
            self._record_status(market, symbol, interval, period_type, period_key, url, "ERROR", message)
            return {"status": "ERROR", "error": message, "archive_url": url}
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            self._record_status(market, symbol, interval, period_type, period_key, url, "ERROR", message)
            return {"status": "ERROR", "error": message, "archive_url": url}
        try:
            checksum = self._download_bytes(url + ".CHECKSUM", 4096).decode("utf-8", errors="strict")
            result = self.ingest_archive_bytes(
                market, symbol, interval, period_type, period_key,
                archive_bytes, checksum, url=url,
            )
            return result
        except HTTPError as exc:
            message = f"Checksum HTTP {getattr(exc, 'code', 'ERROR')}: {exc}"
            self._record_status(market, symbol, interval, period_type, period_key, url, "CHECKSUM_ERROR", message)
            return {"status": "CHECKSUM_ERROR", "error": message, "archive_url": url}
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            self._record_status(market, symbol, interval, period_type, period_key, url, "INVALID", message)
            return {"status": "INVALID", "error": message, "archive_url": url}

    def sync_range(self, market, interval, start_date, end_date, symbol=DEFAULT_SYMBOL,
                   force=False, pause_seconds=0.15):
        """Prefer whole-month archives, fall back to daily archives only on monthly 404."""
        market = str(market).upper()
        symbol = str(symbol).upper()
        if market not in MARKET_PATHS or interval not in SUPPORTED_INTERVALS_MS:
            raise BinanceVisionArchiveError("Invalid market or interval.")
        start = _as_date(start_date)
        end = _as_date(end_date)
        if end < start:
            raise BinanceVisionArchiveError("End date must be on or after start date.")
        today_utc = datetime.now(timezone.utc).date()
        last_daily_available = today_utc - timedelta(days=1)
        results = []

        cursor = date(start.year, start.month, 1)
        while cursor <= end:
            month_end = date(cursor.year, cursor.month, monthrange(cursor.year, cursor.month)[1])
            segment_start = max(start, cursor)
            segment_end = min(end, month_end)
            full_month = segment_start == cursor and segment_end == month_end and month_end <= last_daily_available
            if segment_start > last_daily_available:
                for day in range((segment_end - segment_start).days + 1):
                    key_date = segment_start + timedelta(days=day)
                    key = key_date.isoformat()
                    url = archive_url(market, symbol, interval, "daily", key)
                    self._record_status(market, symbol, interval, "daily", key, url, "NOT_YET_AVAILABLE",
                                        "Daily files are published the next UTC day.")
                    results.append({"status": "NOT_YET_AVAILABLE", "period_type": "daily", "period_key": key})
            elif full_month:
                month_key = cursor.strftime("%Y-%m")
                monthly = self._download_period(
                    market, symbol, interval, "monthly", month_key, force=force,
                )
                monthly.update({"period_type": "monthly", "period_key": month_key})
                results.append(monthly)
                if monthly.get("status") == "NOT_FOUND":
                    day = segment_start
                    while day <= segment_end and day <= last_daily_available:
                        daily = self._download_period(
                            market, symbol, interval, "daily", day.isoformat(), force=force,
                        )
                        daily.update({"period_type": "daily", "period_key": day.isoformat()})
                        results.append(daily)
                        if pause_seconds > 0:
                            time.sleep(float(pause_seconds))
                        day += timedelta(days=1)
            else:
                day = segment_start
                while day <= segment_end and day <= last_daily_available:
                    daily = self._download_period(
                        market, symbol, interval, "daily", day.isoformat(), force=force,
                    )
                    daily.update({"period_type": "daily", "period_key": day.isoformat()})
                    results.append(daily)
                    if pause_seconds > 0:
                        time.sleep(float(pause_seconds))
                    day += timedelta(days=1)
            if pause_seconds > 0 and full_month:
                time.sleep(float(pause_seconds))
            if cursor.month == 12:
                cursor = date(cursor.year + 1, 1, 1)
            else:
                cursor = date(cursor.year, cursor.month + 1, 1)

        start_ms = int(datetime.combine(start, datetime.min.time(), tzinfo=timezone.utc).timestamp() * 1000)
        end_exclusive_ms = int(datetime.combine(end + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc).timestamp() * 1000)
        coverage = self.coverage_report(market, interval, start_ms, end_exclusive_ms - 1, symbol=symbol)
        return {
            "market": market,
            "symbol": symbol,
            "interval": interval,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "archive_attempt_count": len(results),
            "archive_results": results,
            "coverage": coverage,
            "storage_scope": "LOCAL_USER_CACHE_NOT_GITHUB_RELEASE",
        }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Download and audit official Binance Vision Kline archives into a private local cache."
    )
    parser.add_argument("--market", choices=("SPOT", "FUTURES"), required=True,
                        help="SPOT or USD-M FUTURES")
    parser.add_argument("--intervals", required=True,
                        help="Comma-separated fixed intervals, e.g. 1m,5m,15m,1h,4h,1d")
    parser.add_argument("--start", required=True, help="Inclusive UTC date YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="Inclusive UTC date YYYY-MM-DD")
    parser.add_argument("--symbol", default=DEFAULT_SYMBOL)
    parser.add_argument("--cache-dir", default=None,
                        help="Optional private local cache folder; default is under LOCALAPPDATA.")
    parser.add_argument("--force", action="store_true",
                        help="Re-download archives even when a checksum-verified copy is cached.")
    parser.add_argument("--audit-only", action="store_true",
                        help="Inspect local cache coverage without downloading or making network requests.")
    args = parser.parse_args(argv)
    cache = BinanceVisionLocalCache(args.cache_dir)
    intervals = [item.strip() for item in args.intervals.split(",") if item.strip()]
    summaries = []
    if args.audit_only:
        start_date = _as_date(args.start)
        end_date = _as_date(args.end)
        if end_date < start_date:
            parser.error("--end must be on or after --start.")
        start_ms = int(datetime.combine(
            start_date, datetime.min.time(), tzinfo=timezone.utc,
        ).timestamp() * 1000)
        end_ms = int(datetime.combine(
            end_date + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc,
        ).timestamp() * 1000) - 1
        for interval in intervals:
            coverage = cache.coverage_report(
                args.market, interval, start_ms, end_ms, symbol=args.symbol,
            )
            summaries.append({
                "market": args.market,
                "symbol": str(args.symbol).upper(),
                "interval": interval,
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat(),
                "coverage": coverage,
                "mode": "AUDIT_ONLY",
            })
    else:
        for interval in intervals:
            summaries.append(cache.sync_range(
                args.market, interval, args.start, args.end,
                symbol=args.symbol, force=args.force,
            ))
    dataset_statuses = [
        str((item.get("coverage") or {}).get("status") or "UNKNOWN")
        for item in summaries
    ]
    if not summaries:
        overall_status = "NO_DATASETS"
    elif all(status == "READY" for status in dataset_statuses):
        overall_status = "READY"
    else:
        overall_status = "PARTIAL"
    print(json.dumps({
        "status": overall_status,
        "mode": "AUDIT_ONLY" if args.audit_only else "SYNC",
        "storage_scope": "LOCAL_USER_CACHE_NOT_GITHUB_RELEASE",
        "cache_database": str(cache.db_path),
        "datasets": summaries,
    }, ensure_ascii=False, indent=2))
    # Automation must not mistake incomplete archive coverage for a successful sync.
    return 0 if overall_status == "READY" else 1 if overall_status == "PARTIAL" else 2


if __name__ == "__main__":
    raise SystemExit(main())
