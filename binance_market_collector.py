# -*- coding: utf-8 -*-
"""Scheduled Binance public-API collector for the Binance 1.0 monthly database."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import os
import platform
import sys
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from pathlib import Path

from binance_market_database import (
    DATABASE_REPOSITORY,
    MonthlyMarketDatabase,
    restore_recent_months,
    sync_monthly_databases,
    utc_now_ms,
)

SYMBOL = "BTCUSDT"
GITHUB_TOKEN_FILE_MAGIC = b"CGL1-GITHUB-TOKEN-DPAPI\\x01"


def _dpapi_unprotect(payload):
    """Decrypt the app's current-user DPAPI token file without writing plaintext."""
    if os.name != "nt":
        raise OSError("DPAPI token files can only be opened on Windows.")
    import ctypes

    crypt32 = ctypes.WinDLL("Crypt32.dll", use_last_error=True)
    kernel32 = ctypes.WinDLL("Kernel32.dll", use_last_error=True)

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", ctypes.c_uint32),
            ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
        ]

    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(DATA_BLOB), ctypes.POINTER(ctypes.c_wchar_p),
        ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_uint32, ctypes.POINTER(DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    source = bytes(payload)
    source_buffer = ctypes.create_string_buffer(source)
    source_blob = DATA_BLOB(
        len(source),
        ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_ubyte)),
    )
    output_blob = DATA_BLOB()
    description = ctypes.c_wchar_p()
    if not crypt32.CryptUnprotectData(
        ctypes.byref(source_blob), ctypes.byref(description),
        None, None, None, 0x1, ctypes.byref(output_blob),
    ):
        raise ctypes.WinError(ctypes.get_last_error(), "Could not decrypt the saved GitHub token.")
    try:
        if not output_blob.pbData or not output_blob.cbData:
            raise RuntimeError("DPAPI returned an empty GitHub token.")
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        if output_blob.pbData:
            kernel32.LocalFree(ctypes.cast(output_blob.pbData, ctypes.c_void_p))
        if description:
            kernel32.LocalFree(ctypes.cast(description, ctypes.c_void_p))


def load_github_token_from_dpapi_file(path=None, *, unprotect=None):
    """Read the app's DPAPI-encrypted GitHub token for a local Collector run."""
    target = Path(path) if path is not None else Path(__file__).resolve().with_name("github_token.dpapi")
    if not target.is_file():
        return None
    raw = target.read_bytes()
    if not raw.startswith(GITHUB_TOKEN_FILE_MAGIC):
        raise RuntimeError("Saved GitHub token file is not in the Binance 1.0 DPAPI format.")
    decrypt = unprotect or _dpapi_unprotect
    try:
        token = decrypt(raw[len(GITHUB_TOKEN_FILE_MAGIC):]).decode("utf-8").strip()
    except UnicodeDecodeError:
        raise RuntimeError("Decrypted GitHub token is not valid UTF-8.") from None
    return token or None


def collector_runtime_metadata(env=None, collector="GITHUB_ACTIONS"):
    """Return non-identifying runner details for database audit."""
    source = dict(os.environ if env is None else env)
    if str(collector).upper() == "LOCAL_WINDOWS":
        source.setdefault("RUNNER_ENVIRONMENT", "LOCAL")
        source.setdefault("RUNNER_OS", platform.system())
        source.setdefault("RUNNER_ARCH", platform.machine())
        source.setdefault("GITHUB_EVENT_NAME", "LOCAL_RUN")

    def read(name):
        value = str(source.get(name) or "").strip()
        return value[:120] if value else "UNAVAILABLE"

    # Deliberately omit RUNNER_NAME and other host-specific identifiers because
    # the monthly database can be published in a public repository.
    return {
        "runner_environment": read("RUNNER_ENVIRONMENT"),
        "runner_os": read("RUNNER_OS"),
        "runner_arch": read("RUNNER_ARCH"),
        "github_event_name": read("GITHUB_EVENT_NAME"),
        "github_run_id": read("GITHUB_RUN_ID"),
    }


# Official Spot REST alternatives + dedicated public-market-data host.
# data-api.binance.vision is only used for unauthenticated Spot Klines.
SPOT_BASES = (
    "https://data-api.binance.vision",
    "https://api-gcp.binance.com",
    "https://api.binance.com",
    "https://api1.binance.com",
    "https://api2.binance.com",
    "https://api3.binance.com",
    "https://api4.binance.com",
)
# Keep USD-M Futures on the currently documented REST family; do not infer
# undocumented fapi aliases from the Spot hostname list.
FUTURES_BASES = ("https://fapi.binance.com", "https://fapi1.binance.com", "https://fapi2.binance.com")

# A 451 is host-wide geo/policy blocking for this collection run. Remember the
# host so each interval/dataset does not repeat a request that cannot succeed.
GEO_BLOCKED_BASES_THIS_RUN = set()
BINANCE_LOCATION_RESTRICTION_CONFIRMED_THIS_RUN = False


def _reset_collector_request_state():
    """Clear host-level failure memory at the start of every collection run."""
    global BINANCE_LOCATION_RESTRICTION_CONFIRMED_THIS_RUN
    GEO_BLOCKED_BASES_THIS_RUN.clear()
    BINANCE_LOCATION_RESTRICTION_CONFIRMED_THIS_RUN = False
INTERVAL_MS = {
    "1m": 60_000, "5m": 300_000, "15m": 900_000,
    "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000,
}

# Single registry for every dataset the Collector is configured to persist.
# SPOT:5m is a Replay flow input; SPOT:1m is retained for higher-resolution
# spot flow research but is not itself consumed by the current Replay engine.
COLLECTOR_KLINE_DATASETS = (
    ("SPOT", "1m", "1m"),
    ("SPOT", "5m", "ohlc"),
    ("FUTURES", "1m", "1m"),
    ("FUTURES", "5m", "ohlc"),
    ("FUTURES", "15m", "ohlc"),
    ("FUTURES", "1h", "ohlc"),
    ("FUTURES", "4h", "ohlc"),
    ("FUTURES", "1d", "ohlc"),
)
COLLECTOR_METRIC_DATASETS = (
    "funding_rate",
    "open_interest",
    "top_trader_positions",
    "top_trader_accounts",
)


def configured_collector_dataset_ids():
    """Return dataset IDs configured by the Collector, regardless of last-run outcome."""
    kline_ids = tuple(
        ("BINANCE_SPOT:" if market == "SPOT" else "BINANCE_USDM_FUTURES:") + interval
        for market, interval, _bootstrap_profile in COLLECTOR_KLINE_DATASETS
    )
    return kline_ids + COLLECTOR_METRIC_DATASETS



class BinanceAPIRequestError(RuntimeError):
    """Binance endpoint failure with sanitized failover diagnostics."""

    def __init__(self, message, *, failure_class, endpoint_attempts):
        super().__init__(message)
        self.failure_class = str(failure_class or "ALL_ENDPOINTS_FAILED")
        self.endpoint_attempts = [dict(item) for item in (endpoint_attempts or [])]


def _binance_http_failure_class(status_code):
    status = int(status_code or 0)
    if status in (418, 429):
        return "IP_RATE_LIMITED"
    if status == 451:
        return "GEO_RESTRICTED"
    if status == 202:
        return "NON_FINAL_HTTP_RESPONSE"
    if 500 <= status < 600:
        return "HTTP_SERVER_ERROR"
    if 400 <= status < 500:
        return "HTTP_CLIENT_ERROR"
    return "UNEXPECTED_HTTP_STATUS"


def _endpoint_failure_diagnostic(endpoint_attempts):
    """Describe observed endpoint response patterns without guessing unless Binance says so."""
    all_attempts = [
        item for item in (endpoint_attempts or []) if isinstance(item, dict)
    ]
    attempts = [item for item in all_attempts if not item.get("skipped")]
    statuses = [int(item.get("http_status") or 0) for item in attempts]
    classes = {str(item.get("failure_class") or "") for item in all_attempts}
    restriction_confirmed = any(
        item.get("location_restriction_confirmed")
        or item.get("skip_reason") == "BINANCE_LOCATION_RESTRICTION_CONFIRMED_EARLIER_IN_THIS_RUN"
        for item in all_attempts
    )
    if restriction_confirmed:
        pattern = "BINANCE_LOCATION_RESTRICTION_CONFIRMED"
        interpretation = (
            "A Binance API response body explicitly stated service unavailable from a restricted "
            "location under Binance Eligibility. All configured USD-M Futures API bases were "
            "skipped for the remainder of this collection run; no Futures market data was accepted."
        )
    elif 451 in statuses and 202 in statuses:
        pattern = "GEO_RESTRICTED_AND_NON_FINAL_HOST_RESPONSES"
        interpretation = (
            "At least one configured host returned HTTP 451 and another returned HTTP 202 "
            "instead of a completed market-data response. The HTTP 202 payload was not accepted "
            "as market data; the exact cause of that response is not established."
        )
    elif statuses and all(status == 451 for status in statuses):
        pattern = "ALL_ATTEMPTED_HOSTS_GEO_RESTRICTED"
        interpretation = "Every attempted configured host returned HTTP 451."
    elif 202 in statuses:
        pattern = "NON_FINAL_HTTP_202_RESPONSES"
        interpretation = (
            "At least one configured host returned HTTP 202, which is not accepted as a completed "
            "market-data response."
        )
    else:
        pattern = "OTHER_ENDPOINT_FAILURE_PATTERN"
        interpretation = (
            "Configured endpoints failed without a recognized 451/202 combination; inspect "
            "endpoint_attempts for the observed HTTP/network classes."
        )
    return {
        "pattern": pattern,
        "attempted_endpoint_count": len(attempts),
        "skipped_endpoint_count": len(all_attempts) - len(attempts),
        "location_restriction_confirmed": restriction_confirmed,
        "http_statuses": statuses,
        "failure_classes": sorted(value for value in classes if value),
        "interpretation": interpretation,
        "market_data_accepted": False,
    }


def _request_failure_metadata(exc):
    """Return safe, structured endpoint diagnostics for collector run reports."""
    if not isinstance(exc, BinanceAPIRequestError):
        return {}
    attempts = [dict(item) for item in exc.endpoint_attempts]
    return {
        "api_failure_class": exc.failure_class,
        "endpoint_attempts": attempts,
        "endpoint_failure_diagnostic": _endpoint_failure_diagnostic(attempts),
    }


def _collector_failure_diagnostics(results):
    """Aggregate failed dataset diagnostics for the persisted collector-run record."""
    failed = [
        item for item in (results or [])
        if isinstance(item, dict) and str(item.get("status") or "").upper()
        in {"UNAVAILABLE", "GAP_DETECTED"}
    ]
    patterns, classes = {}, {}
    for item in failed:
        diagnostic = item.get("endpoint_failure_diagnostic") or {}
        pattern = str(diagnostic.get("pattern") or "NO_ENDPOINT_PATTERN_RECORDED")
        patterns[pattern] = patterns.get(pattern, 0) + 1
        failure_class = str(item.get("api_failure_class") or "UNKNOWN")
        classes[failure_class] = classes.get(failure_class, 0) + 1
    confirmed_restrictions = sum(
        1 for item in failed
        if (item.get("endpoint_failure_diagnostic") or {}).get("location_restriction_confirmed")
    )
    return {
        "status": "READY" if failed else "NO_FAILED_DATASETS",
        "failed_dataset_count": len(failed),
        "location_restriction_confirmed_dataset_count": confirmed_restrictions,
        "failure_pattern_counts": patterns,
        "api_failure_class_counts": classes,
        "interpretation": (
            "Pattern counts summarize endpoint responses. When a response body explicitly "
            "contains Binance's restricted-location Eligibility message, the cause is classified "
            "as a location restriction; otherwise HTTP 202 remains an unclassified non-final response."
        ),
    }


SAFE_RESPONSE_HEADER_NAMES = (
    "server", "via", "content-type", "content-length", "date",
    "retry-after", "x-cache", "cf-ray", "x-amz-cf-pop",
    "x-request-id", "x-correlation-id",
)


def _safe_http_response_diagnostics(response, body_limit=1024):
    """Capture proxy/edge diagnostics from a failed HTTP response without secrets."""
    headers_out = {}
    headers = getattr(response, "headers", None)
    if headers is not None:
        for name in SAFE_RESPONSE_HEADER_NAMES:
            try:
                value = headers.get(name)
                if value is None and hasattr(headers, "items"):
                    value = next(
                        (item_value for item_name, item_value in headers.items()
                         if str(item_name).lower() == name),
                        None,
                    )
            except Exception:
                value = None
            if value is not None:
                headers_out[name] = str(value).strip()[:160]

    body = b""
    try:
        raw = response.read(int(body_limit))
        body = raw if isinstance(raw, bytes) else str(raw).encode("utf-8", "replace")
    except TypeError:
        try:
            raw = response.read()
            body = raw if isinstance(raw, bytes) else str(raw).encode("utf-8", "replace")
        except Exception:
            body = b""
    except Exception:
        body = b""

    result = {"response_headers": headers_out}
    if body:
        preview = re.sub(r"\s+", " ", body.decode("utf-8", "replace")).strip()
        preview = re.sub(
            r"""(?i)(["']?(?:api[_-]?key|signature|authorization|access[_-]?token|token)["']?\s*[:=]\s*)("[^"]*"|[^,\s}]+)""",
            r'\1"[REDACTED]"',
            preview,
        )
        result.update({
            "response_body_preview": preview[:240],
            "response_body_prefix_sha256": hashlib.sha256(body).hexdigest(),
            "response_body_prefix_bytes": len(body),
            "response_body_preview_truncated": len(body) >= int(body_limit),
        })
    return result


def _is_explicit_binance_location_restriction(response_diagnostics):
    """Recognize only Binance's explicit restricted-location eligibility response."""
    preview = str((response_diagnostics or {}).get("response_body_preview") or "").lower()
    return (
        "restricted location" in preview
        and "eligibility" in preview
        and "service unavailable" in preview
    )


def _get_json(bases, path, params, api_key=None, timeout=20):
    global BINANCE_LOCATION_RESTRICTION_CONFIRMED_THIS_RUN
    query = urlencode(params)
    errors = []
    attempts = []
    for base in bases:
        endpoint = str(base).split("://", 1)[-1].split("/", 1)[0]
        if base in GEO_BLOCKED_BASES_THIS_RUN:
            skip_reason = (
                "BINANCE_LOCATION_RESTRICTION_CONFIRMED_EARLIER_IN_THIS_RUN"
                if BINANCE_LOCATION_RESTRICTION_CONFIRMED_THIS_RUN
                else "HOST_RETURNED_HTTP_451_EARLIER_IN_THIS_RUN"
            )
            attempts.append({
                "endpoint": endpoint,
                "http_status": 451,
                "failure_class": "GEO_RESTRICTED",
                "skipped": True,
                "skip_reason": skip_reason,
            })
            errors.append(
                f"{endpoint}: skipped after confirmed Binance location restriction"
                if BINANCE_LOCATION_RESTRICTION_CONFIRMED_THIS_RUN
                else f"{endpoint}: skipped after earlier HTTP 451 in this collection run"
            )
            continue
        headers = {
            "Accept": "application/json",
            "User-Agent": "Binance-1.0-Scheduled-Market-Collector",
        }
        if api_key:
            headers["X-MBX-APIKEY"] = str(api_key).strip()
        request = Request(base + path + "?" + query, headers=headers)
        try:
            with urlopen(request, timeout=timeout) as response:
                status = int(getattr(response, "status", getattr(response, "code", 200)) or 200)
                if status != 200:
                    failure_class = _binance_http_failure_class(status)
                    if status == 451:
                        GEO_BLOCKED_BASES_THIS_RUN.add(base)
                    attempt = {
                        "endpoint": endpoint,
                        "http_status": status,
                        "failure_class": failure_class,
                    }
                    response_diagnostics = _safe_http_response_diagnostics(response)
                    attempt.update(response_diagnostics)
                    location_restricted = _is_explicit_binance_location_restriction(
                        response_diagnostics,
                    )
                    if location_restricted:
                        BINANCE_LOCATION_RESTRICTION_CONFIRMED_THIS_RUN = True
                        GEO_BLOCKED_BASES_THIS_RUN.update(str(item) for item in bases)
                        attempt["failure_class"] = "GEO_RESTRICTED"
                        attempt["location_restriction_confirmed"] = True
                    attempts.append(attempt)
                    errors.append(f"{endpoint}: HTTP {status} ({attempt['failure_class']})")
                    if location_restricted:
                        break
                    # A 202 response without Binance's explicit Eligibility message
                    # remains non-final and the next documented host is tried.
                    continue
                try:
                    payload = json.loads(response.read().decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    detail = f"{type(exc).__name__}: {exc}"
                    attempts.append({
                        "endpoint": endpoint,
                        "failure_class": "INVALID_JSON",
                        "error": detail[:240],
                    })
                    errors.append(f"{endpoint}: INVALID_JSON: {detail}")
                    continue
                if not isinstance(payload, list):
                    response_type = type(payload).__name__
                    attempts.append({
                        "endpoint": endpoint,
                        "failure_class": "INVALID_RESPONSE",
                        "response_type": response_type,
                    })
                    errors.append(
                        f"{endpoint}: INVALID_RESPONSE: expected JSON array, got {response_type}"
                    )
                    continue
                return payload
        except HTTPError as exc:
            status = int(getattr(exc, "code", 0) or 0)
            failure_class = _binance_http_failure_class(status)
            attempt = {
                "endpoint": endpoint,
                "http_status": status,
                "failure_class": failure_class,
            }
            retry_after = None
            try:
                retry_after = exc.headers.get("Retry-After")
            except Exception:
                retry_after = None
            if retry_after:
                attempt["retry_after"] = str(retry_after)[:80]
            response_diagnostics = _safe_http_response_diagnostics(exc)
            attempt.update(response_diagnostics)
            location_restricted = _is_explicit_binance_location_restriction(
                response_diagnostics,
            )
            if location_restricted:
                BINANCE_LOCATION_RESTRICTION_CONFIRMED_THIS_RUN = True
                GEO_BLOCKED_BASES_THIS_RUN.update(str(item) for item in bases)
                attempt["failure_class"] = "GEO_RESTRICTED"
                attempt["location_restriction_confirmed"] = True
            attempts.append(attempt)
            if status == 451 and not location_restricted:
                GEO_BLOCKED_BASES_THIS_RUN.add(base)
            detail = f"{endpoint}: HTTP {status} ({attempt['failure_class']})"
            if retry_after:
                detail += f"; Retry-After={retry_after}s"
            errors.append(detail)
            if location_restricted:
                break
            # Binance 418/429 usually indicate an IP-level ban/rate limit. Do not
            # fan out the same request to alternate hosts and worsen the ban.
            if status in (418, 429):
                raise BinanceAPIRequestError(
                    " | ".join(errors),
                    failure_class="IP_RATE_LIMITED",
                    endpoint_attempts=attempts,
                ) from exc
        except Exception as exc:
            failure_class = (
                "NETWORK_ERROR"
                if isinstance(exc, (URLError, TimeoutError, OSError))
                else "REQUEST_ERROR"
            )
            detail = f"{type(exc).__name__}: {exc}"
            attempts.append({
                "endpoint": endpoint,
                "failure_class": failure_class,
                "error": detail[:240],
            })
            errors.append(f"{endpoint}: {detail}")
    if not errors:
        errors.append("No Binance endpoints were configured.")
    failure_classes = {str(item.get("failure_class")) for item in attempts}
    failure_class = (
        next(iter(failure_classes))
        if len(failure_classes) == 1
        else "MIXED_ENDPOINT_FAILURE"
    )
    raise BinanceAPIRequestError(
        " | ".join(errors),
        failure_class=failure_class,
        endpoint_attempts=attempts,
    )


def _fetch_paged(bases, path, params, *, api_key=None, timestamp_field=0, limit=1000,
                 max_pages=250):
    cursor = int(params.get("startTime") or 0)
    end_ms = int(params.get("endTime") or utc_now_ms())
    period = str(params.get("period") or "").strip()
    period_ms_by_code = {
        "1m": 60_000, "3m": 180_000, "5m": 300_000,
        "15m": 900_000, "30m": 1_800_000, "1h": 3_600_000,
        "2h": 7_200_000, "4h": 14_400_000, "6h": 21_600_000,
        "12h": 43_200_000, "1d": 86_400_000,
    }
    cadence_ms = period_ms_by_code.get(period)

    if cadence_ms:
        # Binance historical OI/Top Trader responses are capped at 500 rows.
        # Query bounded non-overlapping time windows so long ranges cannot be
        # silently truncated to the latest 500 samples. Empty windows are skipped
        # only for that window; later windows are still requested.
        chunk_limit = max(1, min(500, int(limit)))
        by_timestamp = {}
        pages = 0
        while cursor <= end_ms and pages < max_pages:
            window_end = min(end_ms, cursor + cadence_ms * chunk_limit - 1)
            query = dict(params)
            query.update({
                "startTime": cursor, "endTime": window_end, "limit": chunk_limit,
            })
            rows = _get_json(bases, path, query, api_key=api_key)
            pages += 1
            if not isinstance(rows, list):
                raise RuntimeError("Binance historical metric endpoint returned a non-list response.")
            for row in rows:
                try:
                    if isinstance(row, (list, tuple)):
                        stamp = int(row[int(timestamp_field)])
                    else:
                        field = str(timestamp_field) if isinstance(timestamp_field, str) else "timestamp"
                        stamp_value = row.get(field)
                        if stamp_value is None and field == "timestamp":
                            stamp_value = row.get("fundingTime")
                        stamp = int(stamp_value)
                except (TypeError, ValueError, KeyError, IndexError, AttributeError):
                    continue
                if cursor <= stamp <= window_end:
                    by_timestamp[stamp] = row
            cursor = window_end + 1
            if cursor <= end_ms:
                time.sleep(0.12)
        if cursor <= end_ms:
            raise RuntimeError(
                f"Binance historical metric pagination exceeded max_pages={max_pages}."
            )
        return [by_timestamp[stamp] for stamp in sorted(by_timestamp)], pages

    # Legacy cursor paging is retained for endpoints without a period cadence
    # (for example funding settlements).
    rows_all = []
    pages = 0
    while cursor < end_ms and pages < max_pages:
        query = dict(params)
        query.update({"startTime": cursor, "endTime": end_ms, "limit": limit})
        rows = _get_json(bases, path, query, api_key=api_key)
        if not isinstance(rows, list) or not rows:
            break
        rows_all.extend(rows)
        pages += 1
        stamps = []
        for row in rows:
            try:
                if isinstance(row, (list, tuple)):
                    stamp = int(row[int(timestamp_field)])
                else:
                    field = str(timestamp_field) if isinstance(timestamp_field, str) else "timestamp"
                    stamp_value = row.get(field)
                    if stamp_value is None and field == "timestamp":
                        stamp_value = row.get("fundingTime")
                    stamp = int(stamp_value)
                stamps.append(stamp)
            except (TypeError, ValueError, KeyError, IndexError):
                continue
        if not stamps:
            break
        next_cursor = max(stamps) + 1
        if next_cursor <= cursor:
            break
        cursor = next_cursor
        if len(rows) < limit:
            break
        time.sleep(0.12)
    return rows_all, pages


def _normalize_kline(row, market, interval):
    try:
        if not isinstance(row, (list, tuple)) or len(row) < 11:
            return None
        return {
            "symbol": SYMBOL,
            "market": market,
            "interval": interval,
            "open_time_ms": int(row[0]),
            "open": float(row[1]),
            "high": float(row[2]),
            "low": float(row[3]),
            "close": float(row[4]),
            "volume": float(row[5]),
            "close_time_ms": int(row[6]),
            "quote_volume": float(row[7]),
            "trade_count": int(row[8]),
            "taker_buy_base_volume": float(row[9]),
            "taker_buy_quote_volume": float(row[10]),
        }
    except (TypeError, ValueError, OverflowError):
        return None


def _collect_klines(manager, market, interval, now_ms, bootstrap_days):
    market_key = "BINANCE_SPOT" if market == "SPOT" else "BINANCE_USDM_FUTURES"
    source = "BINANCE_SPOT_PUBLIC_KLINES" if market == "SPOT" else "BINANCE_USDM_PUBLIC_KLINES"
    watermark = manager.latest_watermark(
        source=source, dataset="klines", market=market_key, interval=interval,
    )
    step = INTERVAL_MS[interval]
    raw_start = int(watermark + step) if watermark is not None else int(now_ms - bootstrap_days * 86_400_000)
    start = max(0, ((raw_start + step - 1) // step) * step)
    latest_expected_open = (int(now_ms) // step) * step - step
    if start >= now_ms:
        return {"dataset": f"{market_key}:{interval}", "inserted": 0, "status": "UP_TO_DATE", "months": []}

    bases = SPOT_BASES if market == "SPOT" else FUTURES_BASES
    path = "/api/v3/klines" if market == "SPOT" else "/fapi/v1/klines"
    rows, pages = _fetch_paged(
        bases, path, {"symbol": SYMBOL, "interval": interval, "startTime": start,
                      "endTime": now_ms, "limit": 1000},
        timestamp_field=0, limit=1000,
    )
    normalized = []
    for raw in rows:
        candle = _normalize_kline(raw, market_key, interval)
        if candle and candle["close_time_ms"] < now_ms and candle["open_time_ms"] >= start:
            normalized.append(candle)
    normalized.sort(key=lambda item: item["open_time_ms"])

    # Persist all valid rows, including rows after a gap. Keep the source watermark
    # at the last fully contiguous candle so the next run retries the first missing bar.
    saved = manager.save_candles(
        normalized, source=source, default_market=market_key, captured_at_ms=now_ms,
    )
    expected = start
    last_contiguous = watermark
    gaps = []
    previous = None
    for candle in normalized:
        opened = int(candle["open_time_ms"])
        if opened < expected:
            continue
        if opened > expected:
            gaps.append((expected, opened - step))
            break
        last_contiguous = opened
        expected = opened + step
        previous = candle

    # If no earlier hole was found, record an empty or truncated response
    # through the latest fully closed candle.
    if not gaps:
        if last_contiguous is None:
            if latest_expected_open >= start:
                gaps.append((start, latest_expected_open))
        elif latest_expected_open > int(last_contiguous):
            next_expected = int(last_contiguous) + step
            if latest_expected_open >= next_expected:
                gaps.append((next_expected, latest_expected_open))

    for gap_start, gap_end in gaps:
        if gap_end < gap_start:
            continue
        manager.record_gap(
            source=source, dataset="klines", market=market_key, interval=interval,
            gap_start_ms=gap_start, gap_end_ms=gap_end,
            status="GAP_DETECTED_RETRY_FROM_WATERMARK",
            error="The API response did not provide a complete contiguous candle sequence.",
            updated_at_ms=now_ms,
        )

    if last_contiguous is not None:
        manager.resolve_gaps_through(
            source=source, dataset="klines", market=market_key, interval=interval,
            last_contiguous_ms=last_contiguous,
        )
    manager.update_watermark(
        source=source, dataset="klines", market=market_key, interval=interval,
        last_open_time_ms=last_contiguous, status=(
            "GAP_DETECTED" if gaps else ("READY" if normalized else "NO_NEW_ROWS")
        ),
        error="A candle gap remains; the next collection will retry from the last contiguous watermark." if gaps else None,
        fetched_at_ms=now_ms,
    )
    return {
        "dataset": f"{market_key}:{interval}", "inserted": saved["inserted"],
        "rejected": saved["rejected"], "pages": pages,
        "status": "GAP_DETECTED" if gaps else ("READY" if normalized else "NO_NEW_ROWS"),
        "months": saved["months"], "last_open_time_ms": last_contiguous,
        "gap_count": len(gaps),
    }


def _collect_klines_safely(manager, market, interval, now_ms, bootstrap_days):
    """Keep one Binance market/interval outage from aborting the whole collector run."""
    market_key = "BINANCE_SPOT" if market == "SPOT" else "BINANCE_USDM_FUTURES"
    source = "BINANCE_SPOT_PUBLIC_KLINES" if market == "SPOT" else "BINANCE_USDM_PUBLIC_KLINES"
    try:
        return _collect_klines(manager, market, interval, now_ms, bootstrap_days)
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        manager.update_watermark(
            source=source, dataset="klines", market=market_key, interval=interval,
            status="UNAVAILABLE", error=detail, fetched_at_ms=now_ms,
        )
        return {
            "dataset": f"{market_key}:{interval}",
            "inserted": 0,
            "status": "UNAVAILABLE",
            "error": detail,
            **_request_failure_metadata(exc),
            "months": [],
        }


def _collect_funding(manager, now_ms):
    source = "BINANCE_USDM_FUNDING_RATE"
    market = "BINANCE_USDM_FUTURES"
    watermark = manager.latest_watermark(
        source=source, dataset="funding_rate", market=market, interval="8h",
    )
    start = int(watermark + 1) if watermark is not None else int(now_ms - 30 * 86_400_000)
    if start >= now_ms:
        return {"dataset": "funding_rate", "inserted": 0, "status": "UP_TO_DATE", "months": []}
    rows, pages = _fetch_paged(
        FUTURES_BASES, "/fapi/v1/fundingRate",
        {"symbol": SYMBOL, "startTime": start, "endTime": now_ms, "limit": 1000},
        timestamp_field="fundingTime", limit=1000,
    )
    metrics = []
    latest = watermark
    for row in rows:
        try:
            stamp = int(row["fundingTime"])
            rate = float(row["fundingRate"])
            if not math.isfinite(rate):
                continue
            metrics.append({
                "id": "funding_rate",
                "metric_source": "Binance USD-M Futures Funding Rate API",
                "source_basis": "fapi/v1/fundingRate historical record",
                "source_status": "READY",
                "timestamp_ms": stamp,
                "last_test_value": rate,
                "market": market,
                "tf": "8h",
                "unit": "rate",
            })
            latest = max(stamp, latest or 0)
        except (TypeError, ValueError, KeyError):
            continue
    saved = manager.save_metrics(metrics, captured_at_ms=now_ms)
    manager.update_watermark(
        source=source, dataset="funding_rate", market=market, interval="8h",
        last_open_time_ms=latest, status="READY" if metrics else "NO_NEW_ROWS",
        fetched_at_ms=now_ms,
    )
    return {"dataset": "funding_rate", "inserted": saved["inserted"], "pages": pages,
            "status": "READY" if metrics else "NO_NEW_ROWS", "months": saved["months"]}


def _collect_open_interest(manager, now_ms):
    source = "BINANCE_USDM_HISTORICAL_OI"
    market = "BINANCE_USDM_FUTURES"
    interval = "5m"
    watermark = manager.latest_watermark(
        source=source, dataset="open_interest", market=market, interval=interval,
    )
    # Binance exposes OI history only for the latest month. Use a 29-day
    # safety window to avoid inclusive-boundary and local/server clock-skew 400s.
    api_window_start_ms = int(now_ms - 29 * 86_400_000)
    watermark_start = int(watermark + 1) if watermark is not None else api_window_start_ms
    history_window_truncated = watermark is not None and watermark_start < api_window_start_ms
    start = max(watermark_start, api_window_start_ms)
    if start >= now_ms:
        return {
            "dataset": "open_interest", "inserted": 0, "status": "UP_TO_DATE",
            "api_window_start_ms": api_window_start_ms,
            "history_window_truncated": history_window_truncated, "months": [],
        }
    try:
        rows, pages = _fetch_paged(
            FUTURES_BASES, "/futures/data/openInterestHist",
            {"symbol": SYMBOL, "period": interval, "startTime": start,
             "endTime": now_ms, "limit": 500},
            timestamp_field="timestamp", limit=500, max_pages=100,
        )
        metrics = []
        latest = watermark
        for row in rows:
            try:
                stamp = int(row["timestamp"])
                for metric_id, field in (
                    ("open_interest_5m", "sumOpenInterest"),
                    ("open_interest_value_5m", "sumOpenInterestValue"),
                ):
                    value = float(row[field])
                    if math.isfinite(value):
                        metrics.append({
                            "id": metric_id, "metric_source": source,
                            "source_basis": "Binance futures/data/openInterestHist",
                            "source_status": "READY", "timestamp_ms": stamp,
                            "last_test_value": value, "market": market,
                            "tf": interval,
                        })
                latest = max(stamp, latest or 0)
            except (TypeError, ValueError, KeyError):
                continue
        saved = manager.save_metrics(metrics, captured_at_ms=now_ms)
        manager.update_watermark(
            source=source, dataset="open_interest", market=market, interval=interval,
            last_open_time_ms=latest, status="READY" if metrics else "NO_NEW_ROWS",
            fetched_at_ms=now_ms,
        )
        return {
            "dataset": "open_interest", "inserted": saved["inserted"], "pages": pages,
            "status": "READY" if metrics else "NO_NEW_ROWS", "months": saved["months"],
            "api_window_start_ms": api_window_start_ms,
            "requested_start_ms": start,
            "history_window_truncated": history_window_truncated,
        }
    except Exception as exc:
        manager.update_watermark(
            source=source, dataset="open_interest", market=market, interval=interval,
            status="UNAVAILABLE", error=f"{type(exc).__name__}: {exc}", fetched_at_ms=now_ms,
        )
        return {
            "dataset": "open_interest", "inserted": 0, "status": "UNAVAILABLE",
            "error": f"{type(exc).__name__}: {exc}",
            **_request_failure_metadata(exc),
            "api_window_start_ms": api_window_start_ms,
            "requested_start_ms": start, "history_window_truncated": history_window_truncated,
            "months": [],
        }


def _collect_top_trader(manager, now_ms, api_key=None):
    """Collect public Top Trader statistics; an API key remains optional."""
    market = "BINANCE_USDM_FUTURES"
    results = []
    specs = (
        ("top_trader_positions", "/futures/data/topLongShortPositionRatio"),
        ("top_trader_accounts", "/futures/data/topLongShortAccountRatio"),
    )
    for dataset, endpoint in specs:
        source = "BINANCE_USDM_TOP_TRADER"
        watermark = manager.latest_watermark(
            source=source, dataset=dataset, market=market, interval="1h",
        )
        start = int(watermark + 1) if watermark is not None else int(now_ms - 29 * 86_400_000)
        if start >= now_ms:
            results.append({"dataset": dataset, "status": "UP_TO_DATE", "inserted": 0, "months": []})
            continue
        try:
            rows, pages = _fetch_paged(
                FUTURES_BASES, endpoint,
                {"symbol": SYMBOL, "period": "1h", "startTime": start,
                 "endTime": now_ms, "limit": 500},
                api_key=api_key, timestamp_field="timestamp", limit=500, max_pages=100,
            )
            metrics = []
            latest = watermark
            for row in rows:
                try:
                    stamp = int(row["timestamp"])
                    ratio = float(row["longShortRatio"])
                    if not math.isfinite(ratio):
                        continue
                    metrics.append({
                        "id": dataset, "metric_source": source,
                        "source_basis": endpoint, "source_status": "READY",
                        "timestamp_ms": stamp, "last_test_value": ratio,
                        "market": market, "tf": "1h",
                        "unit": "long_short_ratio",
                    })
                    latest = max(stamp, latest or 0)
                except (TypeError, ValueError, KeyError):
                    continue
            saved = manager.save_metrics(metrics, captured_at_ms=now_ms)
            manager.update_watermark(
                source=source, dataset=dataset, market=market, interval="1h",
                last_open_time_ms=latest, status="READY" if metrics else "NO_NEW_ROWS",
                fetched_at_ms=now_ms,
            )
            results.append({"dataset": dataset, "status": "READY" if metrics else "NO_NEW_ROWS",
                            "inserted": saved["inserted"], "pages": pages, "months": saved["months"]})
        except Exception as exc:
            manager.update_watermark(
                source=source, dataset=dataset, market=market, interval="1h",
                status="UNAVAILABLE", error=f"{type(exc).__name__}: {exc}", fetched_at_ms=now_ms,
            )
            results.append({"dataset": dataset, "status": "UNAVAILABLE", "inserted": 0,
                            "error": f"{type(exc).__name__}: {exc}", "months": [],
                            **_request_failure_metadata(exc)})
    return results


def collect(project_root, token=None, repository=DATABASE_REPOSITORY, api_key=None,
            bootstrap_days_1m=7, bootstrap_days_ohlc=30,
            collector_source="GITHUB_ACTIONS", local_only=None):
    # A new run gets fresh attempts in case the runner location or API routing changed.
    _reset_collector_request_state()
    now_ms = utc_now_ms()
    manager = MonthlyMarketDatabase(project_root)
    if local_only is None:
        local_only = str(collector_source or "").upper() in {"LOCAL", "LOCAL_WINDOWS"}
    local_only = bool(local_only)
    if local_only:
        # Do not fetch monthly Release assets: local SQLite is the sole archive.
        restored = []
    else:
        token = str(token or "").strip()
        if not token:
            raise ValueError("GitHub token is required when remote database sync mode is enabled.")
        restored = restore_recent_months(project_root, token, repository, count=2)
    results = []
    changed_months = set()

    # Collect every registered OHLCV fallback independently. SPOT:5m is an
    # explicit Replay flow input and must be archived alongside FUTURES:5m.
    # A restricted endpoint must not prevent attempts against other datasets.
    for market, interval, bootstrap_profile in COLLECTOR_KLINE_DATASETS:
        bootstrap_days = (
            bootstrap_days_1m if bootstrap_profile == "1m" else bootstrap_days_ohlc
        )
        result = _collect_klines_safely(
            manager, market, interval, now_ms, bootstrap_days,
        )
        results.append(result)
        changed_months.update(result.get("months") or [])

    try:
        funding = _collect_funding(manager, now_ms)
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        manager.update_watermark(
            source="BINANCE_USDM_FUNDING_RATE", dataset="funding_rate",
            market="BINANCE_USDM_FUTURES", interval="8h",
            status="UNAVAILABLE", error=detail, fetched_at_ms=now_ms,
        )
        funding = {
            "dataset": "funding_rate", "status": "UNAVAILABLE",
            "inserted": 0, "error": detail, **_request_failure_metadata(exc), "months": [],
        }
    results.append(funding)
    changed_months.update(funding.get("months") or [])

    oi = _collect_open_interest(manager, now_ms)
    results.append(oi)
    changed_months.update(oi.get("months") or [])

    top = _collect_top_trader(manager, now_ms, api_key)
    results.extend(top)
    for item in top:
        changed_months.update(item.get("months") or [])

    partial_statuses = {"UNAVAILABLE", "GAP_DETECTED"}
    failed_datasets = [
        str(item.get("dataset") or "UNKNOWN")
        for item in results
        if str(item.get("status") or "").upper() in partial_statuses
    ]
    capture_status = "COLLECTOR_PARTIAL" if failed_datasets else "COLLECTOR_SUCCESS"
    run_id = manager.record_capture_run(
        captured_at_ms=now_ms,
        candle_count=sum(int(x.get("inserted") or 0) for x in results if "FUTURES" in x.get("dataset", "") or "SPOT" in x.get("dataset", "")),
        metric_count=sum(int(x.get("inserted") or 0) for x in results if x.get("dataset") in {"funding_rate", "open_interest", "top_trader_positions", "top_trader_accounts"}),
        status=capture_status,
        details={
            "collector": str(collector_source or "GITHUB_ACTIONS").upper(),
            "runtime": collector_runtime_metadata(collector=str(collector_source or "GITHUB_ACTIONS").upper()),
            "database_storage_mode": "LOCAL_ONLY" if local_only else "GITHUB_RELEASE_SYNC",
            "restored_months": restored,
            "heatmap_stored": False,
            "partial": bool(failed_datasets),
            "failed_datasets": failed_datasets,
            "failure_diagnostics": _collector_failure_diagnostics(results),
            "results": results,
        },
    )
    changed_months.add(datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).strftime("%Y-%m"))
    if not local_only:
        manager.mark_pending(changed_months)
    manager.write_local_manifest(remote_release_sync_enabled=not local_only)

    if local_only:
        sync_result = {
            "status": "LOCAL_ONLY",
            "partitions": [],
            "pending_months": [],
            "remote_restore_attempted": False,
            "remote_sync_attempted": False,
        }
    else:
        sync_result = sync_monthly_databases(
            project_root, token, repository=repository, months=sorted(changed_months),
        )
    return {
        "status": "PARTIAL" if failed_datasets else "SUCCESS",
        "run_id": run_id,
        "capture_status": capture_status,
        "failed_datasets": failed_datasets,
        "restored_months": restored,
        "database_storage_mode": "LOCAL_ONLY" if local_only else "GITHUB_RELEASE_SYNC",
        "updated_months": sorted(changed_months),
        "datasets": results,
        "sync": sync_result,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Collect and archive Binance BTCUSDT API history.")
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", DATABASE_REPOSITORY))
    parser.add_argument("--root", default=str(Path(__file__).resolve().parent))
    parser.add_argument("--token", default=os.environ.get("GITHUB_TOKEN"))
    parser.add_argument("--api-key", default=os.environ.get("BINANCE_API_KEY"))
    parser.add_argument(
        "--local", action="store_true",
        help="Run on Windows using local SQLite only; do not restore or sync database data through GitHub.",
    )
    parser.add_argument("--bootstrap-days-1m", type=int, default=7)
    parser.add_argument("--bootstrap-days-ohlc", type=int, default=30)
    args = parser.parse_args(argv)
    token = None
    if not args.local:
        try:
            token = (
                args.token
                or os.environ.get("GITHUB_TOKEN")
                or load_github_token_from_dpapi_file(
                    path=Path(args.root).resolve() / "github_token.dpapi"
                )
            )
        except Exception as exc:
            parser.error(f"Could not read saved GitHub DPAPI token: {type(exc).__name__}: {exc}")
        if not token:
            parser.error(
                "GitHub token is required for monthly database restore/sync. "
                "Open Binance 1.0, save the GitHub token, or use --local for explicit local-only mode."
            )
    collector_source = (
        "LOCAL_WINDOWS" if args.local and os.name == "nt"
        else "GITHUB_ACTIONS" if str(os.environ.get("GITHUB_ACTIONS") or "").lower() == "true"
        else "LOCAL_WINDOWS" if os.name == "nt" else "LOCAL"
    )
    result = collect(
        args.root, token, repository=args.repository, api_key=args.api_key,
        bootstrap_days_1m=max(1, args.bootstrap_days_1m),
        bootstrap_days_ohlc=max(7, args.bootstrap_days_ohlc),
        collector_source=collector_source,
        local_only=bool(args.local),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if str(result.get("status") or "").upper() == "PARTIAL":
        failed = result.get("failed_datasets") or []
        print(
            "Collector persisted partial data but did not complete all required datasets: "
            + ", ".join(str(item) for item in failed),
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
