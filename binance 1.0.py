# -*- coding: utf-8 -*-
"""Binance 1.0
Binance Spot + USD-M Futures REST metrics with CoinGlass Liquidation Heatmap only.
The existing BTC structure, reversal, continuation and Sideway Breakout engine is retained.
No metric OCR is used in this variant; CoinGlass is used only for 24H/3D/7D Key Levels.
"""
from __future__ import annotations

import json
import os
import sys
import ctypes
import queue
import threading
import asyncio
from concurrent.futures import ThreadPoolExecutor
import time
import traceback
import re
import csv
import math
import shutil
from datetime import datetime, timezone
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, quote
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog

APP_VERSION = "1.0"
APP_NAME = "Binance 1.0"
CHART_URL = "https://www.coinglass.com/legend/qnXuVckQ"
LIQUIDATION_URL = "https://www.coinglass.com/LiquidationHeatMap/BTC?mode=coin&model=2"
CHART_WINDOW_MARKER = "CG_LEGEND_CHART_MONITOR_2215"
LIQUIDATION_WINDOW_MARKER = "CG_BTC_KEY_LIQUIDATION_LEVELS_2217"
ROOT_DIR = Path(__file__).resolve().parent
PROFILE_DIR = ROOT_DIR / "binance_browser_profile"
LIQUIDATION_PROFILE_DIR = ROOT_DIR / "binance_heatmap_profile"
CAPTURE_DIR = ROOT_DIR / "binance_captures"
LIQUIDATION_CAPTURE_DIR = ROOT_DIR / "binance_heatmap_captures"
ANALYSIS_REPORT_DIR = ROOT_DIR / "binance_analysis_reports"
TRADE_LOG_DIR = ROOT_DIR / "binance_trade_entry_logs"
ENGINE_HISTORY_FILE = TRADE_LOG_DIR / "engine_entry_history.csv"
LEGACY_FILLED_ENTRIES_FILE = TRADE_LOG_DIR / "trade_entries.csv"
APP_SETTINGS_FILE = ROOT_DIR / "binance_app_settings.json"
BINANCE_API_KEY_FILE = ROOT_DIR / "binance_api_key.dpapi"
DEFAULT_AUTO_INTERVAL_MINUTES = 5
MIN_AUTO_INTERVAL_MINUTES = 1
MAX_AUTO_INTERVAL_MINUTES = 1440
KEY_LEVELS_REGION_FILE = ROOT_DIR / "binance_key_levels_region.json"
LIQUIDATION_RANGES = (("24 hour", "24h"), ("3 day", "3d"), ("1 week", "7d"))
STARTUP_AUTO_OPEN_DELAY_MS = 3000  # Delay between Chart window creation and Liquidation window creation.
CONFIG_FILE = ROOT_DIR / "binance_metric_config.json"
LEGACY_MAPPING_BACKUP_FILE = ROOT_DIR / "binance_retired_mapping_backup.json"
RETIRED_INDICATOR_IDS = {"order_book_depth_4h", "spot_bid_ask_delta_1h", "futures_bid_ask_delta_1h", "order_book_depth_delta_1h", "order_book_depth_ratio_1h"}
PREVIEW_SIZE = (96, 34)
RESIZE_GRIP = 8
RESIZE_HANDLE_SIZE = 12
EDGE_MOVE_HIT = 12
MIN_OVERLAY_WIDTH = 40
MIN_OVERLAY_HEIGHT = 28
DEFAULT_OVERLAY_FRACTION = 0.90
# Keep Tk coordinates and OS screenshot coordinates aligned on high-DPI Windows displays.
try:
    # Prefer per-monitor DPI awareness; fall back to system awareness on older Windows.
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        ctypes.windll.user32.SetProcessDPIAware()
except Exception:
    pass

HEADER_H = 0
# Persistent thread-local RapidOCR engines. Each pool worker initializes its own engine once.
_OCR_THREAD_LOCAL = threading.local()
_LIQUIDATION_OCR_THREAD_LOCAL = threading.local()
# Keep this fixed wait by design: CoinGlass needs its refresh control activated for a full 2 seconds.
LIQUIDATION_FIXED_WAIT_MS = 2000
# Faster DOM stability polling starts only AFTER the fixed 2-second Liquidation wait.
LIQUIDATION_STABILITY_POLL_MS = 300
INDICATOR_SCROLL_SETTLE_MS = 200
BTC_PRICE_INITIAL_SETTLE_MS = 200
BTC_PRICE_DOM_RETRY_MS = 100
BTC_PRICE_DOM_RETRY_MAX_MS = 1000
KEY_COLOR = "#ff00ff"

# Exact indicator set and order from the supplied CoinGlass Legend three-column screenshot.
# BTC price is the first/global header item, followed by the actual badges visible per timeframe.
DEFAULT_INDICATORS = [
    {"id": "btc_price", "name": "BTC Price", "tf": "LIVE", "group": "Price"},

    # 15M: short-term executed flow + position change for sweep/exhaustion detection.
    {"id": "futures_cvd_15m", "name": "CVD (BTCUSDT Perpetual)", "tf": "15m", "group": "Futures Flow"},
    {"id": "spot_cvd_15m", "name": "Aggregated Spot Cumulative Volume Delta", "tf": "15m", "group": "Spot Flow"},
    {"id": "futures_taker_delta_15m", "name": "Aggregated Futures Taker Buy/Sell Delta", "tf": "15m", "group": "Futures Flow"},
    {"id": "spot_taker_delta_15m", "name": "Aggregated Spot Taker Buy/Sell Delta", "tf": "15m", "group": "Spot Flow"},
    {"id": "open_interest_delta_15m", "name": "Open Interest Delta", "tf": "15m", "group": "Open Interest"},

    # 1H: directional flow, trader positioning and OI confirmation.
    {"id": "futures_cvd_1h", "name": "CVD (BTCUSDT Perpetual)", "tf": "1H", "group": "Futures Flow"},
    {"id": "spot_cvd_1h", "name": "Aggregated Spot Cumulative Volume Delta", "tf": "1H", "group": "Spot Flow"},
    {"id": "top_trader_1h", "name": "Top Trader Long/Short (Positions)", "tf": "1H", "group": "Top Trader"},
    {"id": "top_trader_accounts_1h", "name": "Top Trader Long/Short (Accounts)", "tf": "1H", "group": "Top Trader"},
    {"id": "open_interest_delta_1h", "name": "Open Interest Delta", "tf": "1H", "group": "Open Interest"},

    # 4H: larger-timeframe spot flow and position regime.
    {"id": "spot_cvd_4h", "name": "Aggregated Spot Cumulative Volume Delta", "tf": "4H", "group": "Spot Flow"},
    {"id": "open_interest_delta_4h", "name": "Open Interest Delta", "tf": "4H", "group": "Open Interest"},
    {"id": "open_interest_4h", "name": "Open Interest", "tf": "4H", "group": "Open Interest"},
    {"id": "funding_4h", "name": "Funding Rate", "tf": "4H", "group": "Funding"},
]
EXPECTED_INDICATOR_COUNT = len(DEFAULT_INDICATORS)  # 15 active metrics; passive order-book panels are not in the reversal core.


def now_stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def backup_retired_indicator_mappings(saved_rows, backup_path=None):
    """Persist retired indicator mappings once, without changing the active config."""
    backup_path = Path(backup_path or LEGACY_MAPPING_BACKUP_FILE)
    retired = [dict(row) for row in (saved_rows or [])
               if isinstance(row, dict) and row.get("id") in RETIRED_INDICATOR_IDS]
    if not retired:
        return False
    existing = {"schema_version": "1", "retired_indicators": []}
    if backup_path.exists():
        try:
            loaded = json.loads(backup_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing.update(loaded)
        except Exception:
            # Never overwrite a corrupt backup silently; use a recovery sidecar.
            backup_path = backup_path.with_name(backup_path.stem + "_recovery" + backup_path.suffix)
    existing_rows = existing.get("retired_indicators", [])
    if not isinstance(existing_rows, list):
        existing_rows = []
    rows = {row.get("id"): row for row in existing_rows if isinstance(row, dict)}
    changed = False
    for row in retired:
        if row.get("id") not in rows:
            rows[row.get("id")] = row
            changed = True
    if changed or not backup_path.exists():
        payload = {
            "schema_version": "1",
            "created_at": existing.get("created_at") or datetime.now().astimezone().isoformat(timespec="seconds"),
            "source_config": CONFIG_FILE.name,
            "note": "Retired ROI/mapping retained for optional manual recovery; not captured or analyzed by v2.30.0.",
            "retired_indicators": list(rows.values()),
        }
        backup_path.parent.mkdir(parents=True, exist_ok=True)
        temp = backup_path.with_name(backup_path.name + ".tmp")
        temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, backup_path)
    return True


def safe_filename(value: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in value).strip("_") or "indicator"

def compose_full_report_text(summary_text, engine_report_text) -> str:
    """Join the BTC Decision Summary and full Analysis Engine report in copy order."""
    sections = []
    for part in (summary_text, engine_report_text):
        if part is None:
            continue
        section = str(part).strip()
        if section:
            sections.append(section)
    return "\n\n".join(sections)


GITHUB_REPORT_REPOSITORY = "dkmbm11-pixel/1"
GITHUB_REPORT_BRANCH = "main"
GITHUB_REPORT_PATH = "binance_report"
GITHUB_TOKEN_CREDENTIAL_TARGET = "CoinGlassLegend1.0/GitHubReportToken"
GITHUB_TOKEN_FILE = ROOT_DIR / "github_token.dpapi"
GITHUB_TOKEN_FILE_MAGIC = b"CGL1-GITHUB-TOKEN-DPAPI\\x01"
CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
WINDOWS_ERROR_NOT_FOUND = 1168


def _windows_credential_manager_api():
    """Return the Windows Credential Manager API and its CREDENTIALW structure."""
    if os.name != "nt":
        raise OSError("Windows Credential Manager chỉ khả dụng trên Windows.")
    advapi = ctypes.WinDLL("Advapi32.dll", use_last_error=True)

    class FILETIME(ctypes.Structure):
        _fields_ = [
            ("dwLowDateTime", ctypes.c_uint32),
            ("dwHighDateTime", ctypes.c_uint32),
        ]

    class CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", ctypes.c_uint32),
            ("Type", ctypes.c_uint32),
            ("TargetName", ctypes.c_wchar_p),
            ("Comment", ctypes.c_wchar_p),
            ("LastWritten", FILETIME),
            ("CredentialBlobSize", ctypes.c_uint32),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", ctypes.c_uint32),
            ("AttributeCount", ctypes.c_uint32),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", ctypes.c_wchar_p),
            ("UserName", ctypes.c_wchar_p),
        ]

    credential_pointer = ctypes.POINTER(CREDENTIALW)
    advapi.CredWriteW.argtypes = [credential_pointer, ctypes.c_uint32]
    advapi.CredWriteW.restype = ctypes.c_int
    advapi.CredReadW.argtypes = [
        ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.POINTER(credential_pointer),
    ]
    advapi.CredReadW.restype = ctypes.c_int
    advapi.CredFree.argtypes = [ctypes.c_void_p]
    advapi.CredFree.restype = None
    advapi.CredDeleteW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32]
    advapi.CredDeleteW.restype = ctypes.c_int
    return advapi, CREDENTIALW


def save_github_token_to_credential_manager(token, *, target=GITHUB_TOKEN_CREDENTIAL_TARGET):
    """Persist a GitHub PAT in the current Windows user's encrypted credential vault."""
    token = str(token or "").strip()
    if not token:
        raise ValueError("GitHub token đang trống.")
    target = str(target or "").strip()
    if not target:
        raise ValueError("Windows Credential Manager target đang trống.")
    advapi, credential_type = _windows_credential_manager_api()
    encoded = token.encode("utf-8")
    blob = ctypes.create_string_buffer(encoded)
    credential = credential_type()
    credential.Flags = 0
    credential.Type = CRED_TYPE_GENERIC
    credential.TargetName = target
    credential.Comment = "CoinGlass Legend 1.0 GitHub report upload token"
    credential.CredentialBlobSize = len(encoded)
    credential.CredentialBlob = ctypes.cast(blob, ctypes.POINTER(ctypes.c_ubyte))
    credential.Persist = CRED_PERSIST_LOCAL_MACHINE
    credential.AttributeCount = 0
    credential.Attributes = None
    credential.TargetAlias = None
    credential.UserName = "GitHub Personal Access Token"
    if not advapi.CredWriteW(ctypes.byref(credential), 0):
        error_code = ctypes.get_last_error()
        raise ctypes.WinError(error_code, "Không lưu được GitHub token vào Windows Credential Manager.")
    return True


def load_github_token_from_credential_manager(*, target=GITHUB_TOKEN_CREDENTIAL_TARGET):
    """Load the saved GitHub PAT; return None when no credential exists."""
    if os.name != "nt":
        return None
    target = str(target or "").strip()
    if not target:
        raise ValueError("Windows Credential Manager target đang trống.")
    advapi, credential_type = _windows_credential_manager_api()
    credential_pointer = ctypes.POINTER(credential_type)()
    found = advapi.CredReadW(
        target, CRED_TYPE_GENERIC, 0,
        ctypes.byref(credential_pointer),
    )
    if not found:
        error_code = ctypes.get_last_error()
        if error_code == WINDOWS_ERROR_NOT_FOUND:
            return None
        raise ctypes.WinError(error_code, "Không đọc được GitHub token từ Windows Credential Manager.")
    try:
        credential = credential_pointer.contents
        if not credential.CredentialBlob or not credential.CredentialBlobSize:
            return None
        raw = ctypes.string_at(credential.CredentialBlob, credential.CredentialBlobSize)
        try:
            return raw.decode("utf-8").strip() or None
        except UnicodeDecodeError:
            raise RuntimeError("GitHub token đã lưu không có định dạng UTF-8 hợp lệ.") from None
    finally:
        advapi.CredFree(ctypes.cast(credential_pointer, ctypes.c_void_p))


def delete_github_token_from_credential_manager(*, target=GITHUB_TOKEN_CREDENTIAL_TARGET):
    """Delete the saved token from the current Windows user's credential vault."""
    target = str(target or "").strip()
    if not target:
        raise ValueError("Windows Credential Manager target đang trống.")
    advapi, _credential_type = _windows_credential_manager_api()
    deleted = advapi.CredDeleteW(target, CRED_TYPE_GENERIC, 0)
    if not deleted:
        error_code = ctypes.get_last_error()
        if error_code == WINDOWS_ERROR_NOT_FOUND:
            return False
        raise ctypes.WinError(error_code, "Không xóa được GitHub token khỏi Windows Credential Manager.")
    return True



def _windows_dpapi_api():
    """Return Windows DPAPI functions and DATA_BLOB for current-user encryption."""
    if os.name != "nt":
        raise OSError("Mã hóa GitHub token bằng DPAPI chỉ khả dụng trên Windows.")
    crypt32 = ctypes.WinDLL("Crypt32.dll", use_last_error=True)
    kernel32 = ctypes.WinDLL("Kernel32.dll", use_last_error=True)

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", ctypes.c_uint32),
            ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
        ]

    blob_pointer = ctypes.POINTER(DATA_BLOB)
    crypt32.CryptProtectData.argtypes = [
        blob_pointer, ctypes.c_wchar_p, blob_pointer, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_uint32, blob_pointer,
    ]
    crypt32.CryptProtectData.restype = ctypes.c_int
    crypt32.CryptUnprotectData.argtypes = [
        blob_pointer, ctypes.POINTER(ctypes.c_wchar_p), blob_pointer,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, blob_pointer,
    ]
    crypt32.CryptUnprotectData.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    return crypt32, kernel32, DATA_BLOB


def _github_token_dpapi_transform(data, *, protect):
    """Encrypt/decrypt bytes using Windows DPAPI, scoped to the current Windows user."""
    crypt32, kernel32, DATA_BLOB = _windows_dpapi_api()
    payload = bytes(data)
    if not payload:
        raise ValueError("Dữ liệu token rỗng.")
    input_buffer = ctypes.create_string_buffer(payload)
    input_blob = DATA_BLOB(
        len(payload),
        ctypes.cast(input_buffer, ctypes.POINTER(ctypes.c_ubyte)),
    )
    output_blob = DATA_BLOB()
    description = ctypes.c_wchar_p()
    flags = 0x1  # CRYPTPROTECT_UI_FORBIDDEN
    if protect:
        ok = crypt32.CryptProtectData(
            ctypes.byref(input_blob),
            "CoinGlass Legend 1.0 GitHub token",
            None, None, None, flags, ctypes.byref(output_blob),
        )
    else:
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(input_blob),
            ctypes.byref(description),
            None, None, None, flags, ctypes.byref(output_blob),
        )
    if not ok:
        error_code = ctypes.get_last_error()
        raise ctypes.WinError(error_code, "DPAPI không thể mã hóa/giải mã GitHub token.")
    try:
        if not output_blob.pbData or not output_blob.cbData:
            raise RuntimeError("DPAPI trả về dữ liệu token rỗng.")
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        if output_blob.pbData:
            kernel32.LocalFree(ctypes.cast(output_blob.pbData, ctypes.c_void_p))
        if description:
            kernel32.LocalFree(ctypes.cast(description, ctypes.c_void_p))


def save_github_token_to_file(token, *, path=GITHUB_TOKEN_FILE):
    """Save a GitHub PAT to a separate DPAPI-encrypted local file, never plaintext."""
    token = str(token or "").strip()
    if not token:
        raise ValueError("GitHub token đang trống.")
    encrypted = _github_token_dpapi_transform(token.encode("utf-8"), protect=True)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    try:
        with temporary.open("wb") as handle:
            handle.write(GITHUB_TOKEN_FILE_MAGIC + encrypted)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        try:
            if temporary.exists():
                temporary.unlink()
        except OSError:
            pass
    return True


def load_github_token_from_file(*, path=GITHUB_TOKEN_FILE):
    """Load a DPAPI-encrypted GitHub PAT; return None when the file does not exist."""
    target = Path(path)
    if not target.exists():
        return None
    raw = target.read_bytes()
    if not raw.startswith(GITHUB_TOKEN_FILE_MAGIC):
        raise RuntimeError("File GitHub token không đúng định dạng DPAPI.")
    decrypted = _github_token_dpapi_transform(
        raw[len(GITHUB_TOKEN_FILE_MAGIC):], protect=False,
    )
    try:
        return decrypted.decode("utf-8").strip() or None
    except UnicodeDecodeError:
        raise RuntimeError("GitHub token trong file không có định dạng UTF-8 hợp lệ.") from None


def delete_github_token_file(*, path=GITHUB_TOKEN_FILE):
    """Delete the separate encrypted GitHub token file."""
    target = Path(path)
    try:
        target.unlink()
        return True
    except FileNotFoundError:
        return False


def load_github_token():
    """Load the encrypted file first and migrate an older Credential Manager token once."""
    try:
        token = load_github_token_from_file()
        if token:
            return token
    except Exception:
        # Continue to the legacy vault in case an older saved token is still available.
        pass
    try:
        legacy_token = load_github_token_from_credential_manager()
    except Exception:
        return None
    if not legacy_token:
        return None
    try:
        save_github_token_to_file(legacy_token)
        delete_github_token_from_credential_manager()
    except Exception:
        # Preserve the usable token in memory if migration cannot be completed.
        pass
    return legacy_token


class GitHubAPIError(RuntimeError):
    """GitHub Contents API failure with an HTTP status suitable for UI handling."""
    def __init__(self, status_code, message):
        super().__init__(f"GitHub API HTTP {status_code}: {message}")
        self.status_code = int(status_code)


def _github_api_json_request(method, url, token, payload=None, *, opener=None, allow_not_found=False):
    """Make one authenticated GitHub JSON API request without persisting credentials."""
    request_headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {str(token).strip()}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": APP_NAME.replace(" ", "-"),
    }
    body = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    request = Request(url, data=body, headers=request_headers, method=method.upper())
    send = opener or urlopen
    try:
        with send(request, timeout=30) as response:
            raw = response.read()
    except HTTPError as exc:
        try:
            error_body = exc.read().decode("utf-8", errors="replace")
            detail = json.loads(error_body).get("message", error_body[:400]) if error_body else exc.reason
        except Exception:
            detail = str(exc.reason or "Request rejected")
        if allow_not_found and exc.code == 404:
            return None
        raise GitHubAPIError(exc.code, str(detail)) from None
    except URLError as exc:
        raise RuntimeError(f"Không kết nối được GitHub: {exc.reason}") from None
    except TimeoutError:
        raise RuntimeError("Kết nối GitHub quá thời gian chờ 30 giây.") from None
    try:
        decoded = json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RuntimeError("GitHub trả về phản hồi không phải JSON hợp lệ.") from None
    if not isinstance(decoded, dict):
        raise RuntimeError("GitHub trả về kiểu dữ liệu phản hồi không hợp lệ.")
    return decoded


def upload_report_to_github(token, report_text, *, repository=GITHUB_REPORT_REPOSITORY,
                            path=GITHUB_REPORT_PATH, branch=GITHUB_REPORT_BRANCH, opener=None):
    """Create or update the repository's report file through GitHub's Contents API."""
    token = str(token or "").strip()
    content = str(report_text or "").strip()
    if not token:
        raise ValueError("GitHub token đang trống.")
    if not content:
        raise ValueError("Không có nội dung report để upload.")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", str(repository)):
        raise ValueError("Tên GitHub repository không hợp lệ.")
    if not str(path).strip() or str(path).startswith("/") or ".." in Path(str(path)).parts:
        raise ValueError("Đường dẫn report trên GitHub không hợp lệ.")
    api_url = (
        f"https://api.github.com/repos/{repository}/contents/"
        f"{quote(str(path), safe='/')}"
    )
    current = _github_api_json_request(
        "GET", api_url + "?" + urlencode({"ref": branch}), token,
        opener=opener, allow_not_found=True,
    )
    current_sha = current.get("sha") if isinstance(current, dict) else None
    if current is not None and not current_sha:
        raise RuntimeError("GitHub tìm thấy report nhưng không trả về blob SHA để cập nhật an toàn.")
    payload = {
        "message": "Upload Binance Decision Summary + Full Analysis Engine report "
                   + datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z"),
        "content": __import__("base64").b64encode(content.encode("utf-8")).decode("ascii"),
        "branch": branch,
    }
    if current_sha:
        payload["sha"] = current_sha
    updated = _github_api_json_request("PUT", api_url, token, payload, opener=opener)
    commit_sha = (updated.get("commit") or {}).get("sha")
    content_sha = (updated.get("content") or {}).get("sha")
    if not commit_sha:
        raise RuntimeError("GitHub không xác nhận commit sau khi upload report.")
    return {
        "commit_sha": commit_sha,
        "content_sha": content_sha,
        "created": not bool(current_sha),
        "url": f"https://github.com/{repository}/blob/{quote(str(branch), safe='')}/{quote(str(path), safe='/')}",
    }



def pre_reversal_candle_evidence_score(rejection, absorption, exhaustion):
    """Cap overlapping 15M candle observations to one evidence family.

    Rejection, absorption and exhaustion can describe the same candle/auction event;
    only the strongest qualifying observation is counted, not their sum.
    """
    return max(20 if absorption else 0, 15 if rejection else 0, 15 if exhaustion else 0)


def calculate_directional_flow_score(spot_share, futures_share, spot_coverage, futures_coverage, trader_supports):
    """Score directional evidence from executed Spot/Futures flow and positioning only.

    OI expansion/contraction is intentionally excluded: it measures participation,
    not which side is initiating the move.
    """
    def bounded_ratio(value):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return 0.0
        if not math.isfinite(number):
            return 0.0
        return min(1.0, max(0.0, number))

    components = {
        "spot_weighted_flow_45": round(45 * bounded_ratio(spot_share) * bounded_ratio(spot_coverage)),
        "futures_weighted_flow_45": round(45 * bounded_ratio(futures_share) * bounded_ratio(futures_coverage)),
        "top_trader_alignment_10": 10 if trader_supports else 0,
    }
    return min(100, sum(components.values())), components


def classify_flow_confirmation_label(full_alignment, spot_scenario_confirmed, futures_scenario_confirmed):
    """Return an explicit distinction between partial and full flow confirmation."""
    if full_alignment:
        return "FULL_SPOT_FUTURES_ALIGNMENT"
    if spot_scenario_confirmed and futures_scenario_confirmed:
        return "PARTIAL_SCENARIO_CONFIRMATION"
    return "NOT_CONFIRMED"


def major_reversal_score_breakdown(components, pressure_exhaustion_zone_specific=False):
    """Separate precursor/location context from evidence observed at the actual zone.

    Pressure exhaustion away from the candidate liquidity zone remains context.
    Once the same exhaustion condition is observed on a candle touching that zone,
    its points are moved into actual zone-reaction evidence. Total radar points and
    all original component weights remain unchanged.
    """
    values = components if isinstance(components, dict) else {}

    def points(key):
        try:
            value = float(values.get(key, 0) or 0)
        except (TypeError, ValueError, OverflowError):
            return 0
        return max(0, int(round(value))) if math.isfinite(value) else 0

    location = points("proximity") + points("liquidity_confluence")
    rejection = points("closed_15m_rejection")
    exhaustion = points("pressure_exhaustion")
    zone_exhaustion = exhaustion if pressure_exhaustion_zone_specific else 0
    context_exhaustion = exhaustion - zone_exhaustion
    flow = points("spot_futures_context")
    positioning = points("oi_context") + points("crowding_context")
    structure = points("4h_swing_overlap")
    precursor_context = location + context_exhaustion + flow + positioning + structure
    actual_reversal_evidence = rejection + zone_exhaustion
    raw_total = precursor_context + actual_reversal_evidence
    return {
        "precursor_context_points": precursor_context,
        "actual_reversal_evidence_points": actual_reversal_evidence,
        "location_points": location,
        "proximity_points": points("proximity"),
        "liquidity_confluence_points": points("liquidity_confluence"),
        "at_zone_rejection_points": rejection,
        "pressure_exhaustion_points": exhaustion,
        "pressure_exhaustion_context_points": context_exhaustion,
        "pressure_exhaustion_at_zone_points": zone_exhaustion,
        "flow_context_points": flow,
        "positioning_context_points": positioning,
        "structure_4h_context_points": structure,
        "uncapped_total_points": raw_total,
        "total_points": min(100, raw_total),
        "cap_applied": raw_total > 100,
    }


def classify_reversal_radar_flow_support(spot_ok, futures_ok):
    """Label Radar vote support without implying full metric-level alignment."""
    if spot_ok and futures_ok:
        return "DUAL_VENUE_SCENARIO_SUPPORT"
    if spot_ok or futures_ok:
        return "PARTIAL_SCENARIO_SUPPORT"
    return "NOT_CONFIRMED"


def calculate_setup_priority_urgency(expiry, next_action, base_tier, base_score):
    """Demote pending plans with only one eligible 15M close remaining."""
    expiry = expiry if isinstance(expiry, dict) else {}
    expiry_state = str(expiry.get("display_state") or expiry.get("state") or "").upper()
    action = str(next_action or "").upper()
    candle_actions = {
        "EARLY_RETEST", "CONFIRMED_RETEST", "CONFIRMED_TRIGGER",
        "WAIT_CONFIRMATION", "ENTRY_PERMISSION",
    }
    last_bar = (
        expiry_state == "LAST_ELIGIBLE_BAR"
        or bool(expiry.get("expires_on_next_15m_close"))
    )
    imminent = bool(last_bar and action in candle_actions)
    try:
        tier = max(0, int(base_tier))
    except (TypeError, ValueError, OverflowError):
        tier = 0
    try:
        score = float(base_score)
    except (TypeError, ValueError, OverflowError):
        score = 0.0
    if not math.isfinite(score):
        score = 0.0
    penalty = 15 if imminent else 0
    return {
        "urgency_state": "EXPIRY_IMMINENT" if imminent else "NORMAL",
        "base_tier": tier,
        "effective_tier": max(0, tier - 1) if imminent else tier,
        "base_score": round(score, 1),
        "priority_score": round(max(0.0, score - penalty), 1),
        "expiry_priority_penalty": penalty,
        "expiry_state": expiry_state or "UNKNOWN",
        "bars_remaining": expiry.get(
            "eligible_closed_bars_remaining", expiry.get("bars_remaining")
        ),
        "expires_on_next_15m_close": bool(expiry.get("expires_on_next_15m_close") or imminent),
    }


def audit_target_before_entry(direction, target, candles_after_event, *,
                                entry_ready=False, entry_candle_offset=None,
                                live_price=None, live_quote_valid=False):
    """Detect whether TP1 was reached before an actionable Entry existed."""
    direction = str(direction or "").upper()
    if direction not in ("LONG", "SHORT") or target is None:
        return {"target_touched_before_entry": False,
                "state": "NO_TARGET" if target is None else "INVALID_DIRECTION",
                "target": target, "source": None, "observed_price": None,
                "candle_offset": None, "candle_close_time_ms": None}
    try:
        target_value = float(target)
    except (TypeError, ValueError, OverflowError):
        target_value = None
    if target_value is None or not math.isfinite(target_value) or target_value <= 0:
        return {"target_touched_before_entry": False, "state": "INVALID_TARGET",
                "target": target, "source": None, "observed_price": None,
                "candle_offset": None, "candle_close_time_ms": None}
    candles = list(candles_after_event or [])
    if entry_ready:
        try:
            end_offset = (len(candles) - 1 if entry_candle_offset is None
                          else max(-1, min(len(candles) - 1, int(entry_candle_offset))))
        except (TypeError, ValueError, OverflowError):
            end_offset = len(candles) - 1
    else:
        end_offset = len(candles) - 1
    for index, candle in enumerate(candles[:end_offset + 1]):
        try:
            high, low = float(candle.get("high")), float(candle.get("low"))
        except (TypeError, ValueError, OverflowError, AttributeError):
            continue
        if not math.isfinite(high) or not math.isfinite(low):
            continue
        touched = high >= target_value if direction == "LONG" else low <= target_value
        if touched:
            return {"target_touched_before_entry": True, "state": "TARGET_REACHED_BEFORE_ENTRY",
                    "target": round(target_value, 2), "source": "CLOSED_15M_HIGH_LOW",
                    "observed_price": round(high if direction == "LONG" else low, 2),
                    "candle_offset": index, "candle_close_time_ms": candle.get("close_time_ms")}
    if not entry_ready and live_quote_valid:
        try:
            live = float(live_price)
        except (TypeError, ValueError, OverflowError):
            live = None
        if live is not None and math.isfinite(live):
            touched = live >= target_value if direction == "LONG" else live <= target_value
            if touched:
                return {"target_touched_before_entry": True, "state": "TARGET_REACHED_BEFORE_ENTRY",
                        "target": round(target_value, 2), "source": "FRESH_LIVE_TICKER",
                        "observed_price": round(live, 2), "candle_offset": None,
                        "candle_close_time_ms": None}
    return {"target_touched_before_entry": False, "state": "NOT_REACHED_BEFORE_ENTRY",
            "target": round(target_value, 2), "source": None, "observed_price": None,
            "candle_offset": None, "candle_close_time_ms": None}


def classify_pre_reversal_flow_context(side, flow_snapshot, price_rejection=False,
                                       price_exhaustion=False):
    """Separate cross-venue disagreement from same-venue HTF/LTF reversal divergence.

    CVD supplies the higher-timeframe pressure. The 15M CVD + Taker pair is treated
    as one short-term execution-flow bucket; conflicting readings within that pair
    are MIXED, not two votes. A reversal divergence needs:
      1) higher-timeframe pressure in the prior direction,
      2) counterflow on the same venue at 15M,
      3) a closed-candle rejection or exhaustion response, and
      4) no opposing Spot-vs-Futures venue bias.
    """
    side = str(side or "").upper()
    if side not in ("LONG", "SHORT"):
        return {
            "state": "INSUFFICIENT_DIRECTION", "venue_disagreement": False,
            "reversal_divergence": False, "counterflow_vs_htf": False,
            "score_points": 0, "venue_bias": {"spot": "UNKNOWN", "futures": "UNKNOWN"},
            "counterflow_venues": [],
        }

    prior_direction = "BEARISH" if side == "LONG" else "BULLISH"
    reversal_direction = "BULLISH" if side == "LONG" else "BEARISH"
    snapshot = flow_snapshot if isinstance(flow_snapshot, dict) else {}

    def valid_directions(values):
        if not isinstance(values, dict):
            return []
        return [str(value).upper() for value in values.values()
                if str(value).upper() in ("BULLISH", "BEARISH")]

    def consensus(values):
        directions = valid_directions(values)
        bullish = directions.count("BULLISH")
        bearish = directions.count("BEARISH")
        if bullish == bearish:
            return "MIXED" if directions else "UNKNOWN"
        return "BULLISH" if bullish > bearish else "BEARISH"

    def short_term_consensus(group, cvd_key, taker_key):
        values = group if isinstance(group, dict) else {}
        pair = {
            "cvd_15m": values.get(cvd_key),
            "taker_15m": values.get(taker_key),
        }
        return consensus(pair)

    spot = snapshot.get("spot") if isinstance(snapshot.get("spot"), dict) else {}
    futures = snapshot.get("futures") if isinstance(snapshot.get("futures"), dict) else {}
    venue_bias = {
        "spot": consensus(spot),
        "futures": consensus(futures),
    }
    venue_disagreement = bool(
        venue_bias["spot"] in ("BULLISH", "BEARISH")
        and venue_bias["futures"] in ("BULLISH", "BEARISH")
        and venue_bias["spot"] != venue_bias["futures"]
    )

    counterflow_venues = []
    htf_pressure_venues = []
    for name, group, htf_keys, cvd_key, taker_key in (
        ("spot", spot, ("spot_cvd_1h", "spot_cvd_4h"),
         "spot_cvd_15m", "spot_taker_delta_15m"),
        ("futures", futures, ("futures_cvd_1h",),
         "futures_cvd_15m", "futures_taker_delta_15m"),
    ):
        htf_values = {key: group.get(key) for key in htf_keys}
        htf_bias = consensus(htf_values)
        short_bias = short_term_consensus(group, cvd_key, taker_key)
        if htf_bias == prior_direction:
            htf_pressure_venues.append(name)
            if short_bias == reversal_direction:
                counterflow_venues.append(name)

    counterflow_vs_htf = bool(counterflow_venues)
    price_response = bool(price_rejection or price_exhaustion)
    reversal_divergence = bool(
        counterflow_vs_htf and price_response and not venue_disagreement
    )

    if venue_disagreement:
        state = "FLOW_DISAGREEMENT"
    elif reversal_divergence:
        state = "REVERSAL_DIVERGENCE"
    elif counterflow_vs_htf:
        state = "COUNTERFLOW_WAIT_PRICE_RESPONSE"
    elif htf_pressure_venues:
        state = "HTF_PRESSURE_WITHOUT_COUNTERFLOW"
    else:
        state = "FLOW_UNRESOLVED"

    return {
        "state": state,
        "venue_disagreement": venue_disagreement,
        "venue_bias": venue_bias,
        "htf_pressure_venues": htf_pressure_venues,
        "counterflow_venues": counterflow_venues,
        "counterflow_vs_htf": counterflow_vs_htf,
        "price_response": price_response,
        "reversal_divergence": reversal_divergence,
        "score_points": 10 if reversal_divergence else 0,
        "prior_direction": prior_direction,
        "reversal_direction": reversal_direction,
    }


def daily_setup_suppression_reason(side, daily_alerts):
    """Return the execution gate reason; observation/pre-alert visibility is preserved."""
    side = str(side or "").upper()
    if side not in ("LONG", "SHORT"):
        return ""
    alerts = daily_alerts if isinstance(daily_alerts, dict) else {}
    active = {
        key: value for key, value in alerts.items()
        if isinstance(value, dict) and value.get("active", True) is not False
    }

    # Major 1D turning warnings have priority over continuation context.
    has_top = "top" in active
    has_bottom = "bottom" in active
    if has_top and has_bottom:
        return "DAILY TURN CONFLICT"
    if has_top:
        alert = active.get("top") or {}
        reason = str(alert.get("gate_reason") or "1D TOP").strip() or "1D TOP"
        return reason if side == "LONG" else ""
    if has_bottom:
        alert = active.get("bottom") or {}
        reason = str(alert.get("gate_reason") or "1D BOTTOM").strip() or "1D BOTTOM"
        return reason if side == "SHORT" else ""

    directions = {}
    unresolved = False
    for key, alert in active.items():
        direction = str(alert.get("direction") or "").upper()
        state = str(alert.get("state") or "").upper()
        gate_reason = str(alert.get("gate_reason") or "").strip()
        if (alert.get("direction_unresolved") or direction == "UNRESOLVED"
                or "TWO-SIDED" in state or "FAILED 1D BREAKOUT" in state):
            unresolved = True
            continue
        if direction not in ("BULLISH", "BEARISH"):
            # Backward compatibility for stored/constructed snapshots without metadata.
            if key == "bull_continue":
                direction = "BULLISH"
            elif key == "bear_continue":
                direction = "BEARISH"
            elif key == "breakout":
                marker = f"{state} {str(alert.get('detail') or '').upper()}"
                if "BREAK ABOVE" in marker or "BULLISH" in marker:
                    direction = "BULLISH"
                elif "BREAK BELOW" in marker or "BEARISH" in marker:
                    direction = "BEARISH"
        if direction in ("BULLISH", "BEARISH"):
            directions.setdefault(direction, []).append(gate_reason)

    if unresolved:
        return "DAILY BREAKOUT DIRECTION UNRESOLVED"
    if len(directions) > 1:
        return "DAILY DIRECTION CONFLICT"
    if side == "LONG" and "BEARISH" in directions:
        return next((reason for reason in directions["BEARISH"] if reason), "1D BEARISH DAILY ALERT")
    if side == "SHORT" and "BULLISH" in directions:
        return next((reason for reason in directions["BULLISH"] if reason), "1D BULLISH DAILY ALERT")
    return ""


def daily_reversal_entry_gate_reason(side, daily_bias, daily_alerts=None, phase=None):
    """Fail closed when Daily is mixed; counter-trend entries require Daily turn evidence."""
    side = str(side or "").upper()
    if side not in ("LONG", "SHORT"):
        return "DAILY_GATE_INVALID_SIDE"
    bias = str(daily_bias or "UNAVAILABLE").upper()
    if bias not in ("BULLISH", "BEARISH"):
        return "DAILY_BIAS_MIXED" if bias == "MIXED" else "DAILY_BIAS_UNAVAILABLE"

    alerts = daily_alerts if isinstance(daily_alerts, dict) else {}
    existing_conflict = daily_setup_suppression_reason(side, alerts)
    if existing_conflict:
        return existing_conflict

    side_direction = "BULLISH" if side == "LONG" else "BEARISH"
    if side_direction == bias:
        return ""

    # Counter-trend entry requires a Daily top/bottom candidate that actually touched its zone.
    # Generic precursor / near-zone-only watches remain alerts, not entry permission.
    key = "bottom" if side == "LONG" else "top"
    alert = alerts.get(key) if isinstance(alerts.get(key), dict) else {}
    expected_gate = "1D BOTTOM" if side == "LONG" else "1D TOP"
    if alert.get("active", True) is False or str(alert.get("gate_reason") or "").upper() != expected_gate:
        return "DAILY_COUNTER_TREND_NO_TURN_PERMISSION"

    state = str(alert.get("state") or "").upper()
    early_candidate = ("EARLY BOTTOM CANDIDATE" in state if side == "LONG"
                       else "EARLY TOP CANDIDATE" in state)
    confirmed_turn = "REVERSAL SETUP" in state
    phase_key = str(phase or "").lower()
    if phase_key == "confirmed" and not confirmed_turn:
        return "DAILY_TURN_NOT_CONFIRMED_FOR_CONFIRMED_ENTRY"
    if phase_key == "early" and not (early_candidate or confirmed_turn):
        return "DAILY_TURN_NOT_CONFIRMED_FOR_EARLY_ENTRY"
    if phase_key not in ("", "early", "confirmed") and phase is not None:
        return "DAILY_GATE_INVALID_PHASE"
    if not (early_candidate or confirmed_turn):
        return "DAILY_COUNTER_TREND_NO_TURN_PERMISSION"
    return ""


def daily_observation_zone_audit_label(side, daily_alerts):
    """Keep counter-direction observations visible while explicitly locking Entry promotion."""
    reason = daily_setup_suppression_reason(side, daily_alerts)
    return f" · COUNTER-TREND WATCH · ENTRY GATE LOCKED BY {reason}" if reason else ""


def classify_major_reversal_maturity(score, distance_pct, rejection, flow_points,
                                     exhaustion, reaction_at_zone, zone_touched,
                                     invalidation_closed=False, invalidation_live_touched=False):
    """Separate proximity warnings from reversal evidence observed at the actual zone."""
    if invalidation_closed:
        return "INVALIDATED_BY_CLOSED_15M"
    if invalidation_live_touched:
        return "LIVE_INVALIDATION_TOUCHED_WAIT_15M_CLOSE"
    qualifies_for_building = (
        score >= 55 and distance_pct <= 1.50
        and zone_touched and reaction_at_zone
        and ((rejection and flow_points >= 5) or (exhaustion and flow_points == 10))
    )
    # "Building" requires a closed-candle response at the actual zone.
    # Exhaustion away from the zone remains a precursor/context warning.
    if zone_touched:
        if reaction_at_zone and qualifies_for_building:
            return "AT_ZONE_REVERSAL_BUILDING"
        if reaction_at_zone:
            return "AT_ZONE_REACTION_WATCH"
        return "AT_ZONE_NO_REACTION_WATCH"
    if score >= 35 and distance_pct <= 2.00:
        return "PRECURSOR_WATCH"
    return "LOCATION_ONLY"


def derive_daily_structure_context(confirmed_turns, daily_close=None, atr=None):
    """Classify confirmed 1D swing sequence; moving averages are fallback/context only."""
    def number(value):
        try:
            value=float(value)
            return value if math.isfinite(value) else None
        except (TypeError,ValueError,OverflowError):
            return None
    turns=[]
    for pivot in confirmed_turns or []:
        if not isinstance(pivot,dict):
            continue
        kind=str(pivot.get("type") or "").upper()
        price=number(pivot.get("price"))
        if kind in ("HIGH","LOW") and price is not None and price>0:
            turns.append({"type":kind,"price":price})
    highs=[x for x in turns if x["type"]=="HIGH"][-2:]
    lows=[x for x in turns if x["type"]=="LOW"][-2:]
    base={
        "bias":"MIXED","effective_bias":"MIXED","pattern":"INSUFFICIENT_CONFIRMED_SWINGS",
        "status":"INSUFFICIENT_CONFIRMED_SWINGS","broken":False,"break_direction":None,
        "invalidation_level":None,"last_two_highs":[round(x["price"],2) for x in highs],
        "last_two_lows":[round(x["price"],2) for x in lows],
        "higher_high_pct":None,"higher_low_pct":None,"comparison_tolerance_pct":0.15,
        "note":"Cần ít nhất 2 swing HIGH và 2 swing LOW đã xác nhận để phân loại HH/HL hoặc LH/LL.",
    }
    if len(highs)<2 or len(lows)<2:
        return base
    high_change=(highs[-1]["price"]-highs[-2]["price"])/highs[-2]["price"]*100.0
    low_change=(lows[-1]["price"]-lows[-2]["price"])/lows[-2]["price"]*100.0
    tolerance=base["comparison_tolerance_pct"]
    if high_change>tolerance and low_change>tolerance:
        bias,pattern="BULLISH","BULLISH_HH_HL"
    elif high_change<-tolerance and low_change<-tolerance:
        bias,pattern="BEARISH","BEARISH_LH_LL"
    else:
        bias,pattern="MIXED","MIXED_SWING_STRUCTURE"
    result=dict(base)
    result.update({"bias":bias,"effective_bias":bias,"pattern":pattern,"status":pattern,
        "higher_high_pct":round(high_change,3),"higher_low_pct":round(low_change,3),
        "note":"Xu hướng 1D được xác định bằng hai swing HIGH và hai swing LOW đã xác nhận gần nhất; SMA chỉ là bối cảnh."})
    close,atr_value=number(daily_close),number(atr)
    protected=lows[-1]["price"] if bias=="BULLISH" else highs[-1]["price"]
    buffer=max((atr_value or 0.0)*0.12,protected*0.001)
    if bias=="BULLISH" and close is not None and close<lows[-1]["price"]-buffer:
        result.update({"status":"BULLISH_STRUCTURE_BROKEN","broken":True,"break_direction":"BEARISH",
            "invalidation_level":round(lows[-1]["price"],2),"effective_bias":"MIXED",
            "note":"Daily close đã phá swing LOW tạo higher-low; xu hướng tăng cũ BROKEN, chưa tự động xác nhận xu hướng giảm mới."})
    elif bias=="BEARISH" and close is not None and close>highs[-1]["price"]+buffer:
        result.update({"status":"BEARISH_STRUCTURE_BROKEN","broken":True,"break_direction":"BULLISH",
            "invalidation_level":round(highs[-1]["price"],2),"effective_bias":"MIXED",
            "note":"Daily close đã phá swing HIGH tạo lower-high; xu hướng giảm cũ BROKEN, chưa tự động xác nhận xu hướng tăng mới."})
    return result


def daily_cycle_context_label(daily_swing, assessment=None):
    """Describe the cycle classifier without presenting a legacy phase as an active Daily trend."""
    daily = daily_swing if isinstance(daily_swing, dict) else {}
    state = str(daily.get("state") or "UNKNOWN").upper()
    daily_bias = str(daily.get("daily_bias") or "UNKNOWN").upper()
    daily_direction = str(daily.get("direction") or "UNRESOLVED").upper()
    structure_bias = str(daily.get("daily_structure_bias") or "").upper()
    structure_broken = bool(daily.get("daily_structure_broken"))
    if structure_broken:
        result = assessment if isinstance(assessment, dict) else (
            daily.get("market_assessment")
            if isinstance(daily.get("market_assessment"), dict)
            else build_trend_reversal_assessment(daily)
        )
        macro = str(result.get("macro_regime_direction") or "UNRESOLVED").upper()
        prior = structure_bias if structure_bias in ("BULLISH", "BEARISH") else daily_direction
        turn_map = daily.get("turning_points") if isinstance(daily.get("turning_points"), dict) else {}
        leg = str(turn_map.get("current_leg") or "").upper()
        leg_direction = "BULLISH" if leg == "UP" else "BEARISH" if leg == "DOWN" else "UNRESOLVED"
        return (
            f"DAILY STRUCTURE BROKEN · PRIOR STRUCTURE {prior} INVALIDATED · "
            f"MACRO CONTEXT {macro} · CURRENT LEG {leg_direction}"
        )
    if structure_bias == "MIXED":
        result = assessment if isinstance(assessment, dict) else (
            daily.get("market_assessment")
            if isinstance(daily.get("market_assessment"), dict)
            else build_trend_reversal_assessment(daily)
        )
        macro = str(result.get("macro_regime_direction") or "UNRESOLVED").upper()
        turn_map = daily.get("turning_points") if isinstance(daily.get("turning_points"), dict) else {}
        leg = str(turn_map.get("current_leg") or "").upper()
        if leg not in ("UP", "DOWN"):
            swing = str(daily.get("swing_direction") or "").upper()
            leg = "UP" if swing == "BULLISH" else "DOWN" if swing == "BEARISH" else "UNRESOLVED"
        leg_direction = "BULLISH" if leg == "UP" else "BEARISH" if leg == "DOWN" else "UNRESOLVED"
        return (
            f"DAILY CYCLE CONTEXT ONLY · CLASSIFIER PHASE {state} · MACRO REGIME {macro} · "
            f"ACTIONABLE 1D STRUCTURE MIXED · CURRENT LEG {leg_direction}"
        )
    return (
        f"DAILY SWING CYCLE: {state} · {daily_direction} · "
        f"1D STRUCTURE {structure_bias or 'UNAVAILABLE'} · DAILY BIAS {daily_bias}"
    )


def build_trend_reversal_assessment(daily_swing, major_reversal=None):
    """Separate continuation strength from reversal risk and return one coherent action.

    Scores rank evidence only; they are not probabilities. Heatmap proximity alone is
    deliberately excluded from reversal risk. A reversal is CONFIRMED only after Daily
    reversal state, aligned 4H/1H structure, and Spot+Futures support all agree.
    """
    daily = daily_swing if isinstance(daily_swing, dict) else {}
    majors = major_reversal if isinstance(major_reversal, dict) else {}
    state = str(daily.get("state") or "UNKNOWN").upper()
    daily_bias = str(daily.get("daily_bias") or "UNKNOWN").upper()
    daily_direction = str(daily.get("direction") or "UNRESOLVED").upper()
    directional = ("BULLISH", "BEARISH")

    # Confirmed 1D HH/HL or LH/LL is the primary trend definition; the active ZigZag leg may be a pullback.
    turn_map = daily.get("turning_points") if isinstance(daily.get("turning_points"), dict) else {}
    swing_direction = str(daily.get("swing_direction") or "").upper()
    if swing_direction not in directional:
        current_leg = str(turn_map.get("current_leg") or "").upper()
        swing_direction = "BULLISH" if current_leg == "UP" else "BEARISH" if current_leg == "DOWN" else "UNRESOLVED"
    structure = daily.get("structure") if isinstance(daily.get("structure"), dict) else {}
    daily_structure_bias = str(daily.get("daily_structure_bias") or "").upper()
    daily_structure_broken = bool(daily.get("daily_structure_broken"))
    has_structure_context = "daily_structure_bias" in daily
    if state == "REVERSAL_CONFIRMED" and daily_direction in directional:
        trend_direction = daily_direction
    elif daily_structure_broken and daily_structure_bias in directional:
        trend_direction = daily_structure_bias
    elif daily_structure_bias in directional:
        trend_direction = daily_structure_bias
    elif has_structure_context and daily_structure_bias == "MIXED":
        # A mixed 1D swing sequence cannot inherit direction from an older Daily cycle.
        trend_direction = "UNRESOLVED"
    elif has_structure_context and daily_bias in directional:
        trend_direction = daily_bias
    elif (has_structure_context and daily_direction in directional and state in {
        "DAILY_BREAKOUT_CONFIRMED", "REVERSAL_CONFIRMED", "TREND_ACTIVE",
        "CONTINUATION", "SECOND_LEG", "RETEST_HOLD_CONTINUATION", "PULLBACK_WATCH",
    }):
        trend_direction = daily_direction
    elif has_structure_context:
        trend_direction = "UNRESOLVED"
    else:
        trend_direction = (
            swing_direction if swing_direction in directional
            else daily_bias if daily_bias in directional
            else daily_direction if daily_direction in directional
            else "UNRESOLVED"
        )
    macro_regime_direction = (
        daily_bias if daily_bias in directional
        else daily_direction if state in {
            "TREND_ACTIVE", "CONTINUATION", "SECOND_LEG",
            "RETEST_HOLD_CONTINUATION", "DAILY_BREAKOUT_CONFIRMED",
        } and daily_direction in directional
        else "UNRESOLVED"
    )
    current_leg_direction = (
        swing_direction if swing_direction in directional
        else "BULLISH" if str(turn_map.get("current_leg") or "").upper() == "UP"
        else "BEARISH" if str(turn_map.get("current_leg") or "").upper() == "DOWN"
        else "UNRESOLVED"
    )
    if daily_structure_broken:
        trend_direction_basis = "DAILY_STRUCTURE_BROKEN"
    elif daily_structure_bias in directional:
        trend_direction_basis = "CONFIRMED_1D_STRUCTURE"
    elif daily_structure_bias == "MIXED" and macro_regime_direction in directional:
        trend_direction_basis = "MACRO_CYCLE_CONTEXT_ONLY"
    elif daily_bias in directional:
        trend_direction_basis = "DAILY_BIAS"
    else:
        trend_direction_basis = "UNRESOLVED"
    trend_context_label = (
        f"MACRO REGIME {macro_regime_direction} · DAILY STRUCTURE {daily_structure_bias or 'UNAVAILABLE'} "
        f"· CURRENT LEG {current_leg_direction}"
    )
    has_mixed_daily_structure = (
        has_structure_context and daily_structure_bias == "MIXED" and not daily_structure_broken
    )
    # In mixed Daily structure, reversal risk is measured against the currently active swing leg,
    # not against the older macro-cycle direction.
    risk_reference_direction = (
        trend_direction if trend_direction in directional
        else current_leg_direction if has_mixed_daily_structure and current_leg_direction in directional
        else "UNRESOLVED"
    )
    risk_reference_basis = (
        "DAILY_TREND" if trend_direction in directional
        else "CURRENT_LEG_WHILE_DAILY_MIXED" if risk_reference_direction in directional
        else "UNRESOLVED"
    )

    flow_support = (
        daily.get("trend_flow_support")
        if isinstance(daily.get("trend_flow_support"), dict)
        else daily.get("flow_support")
        if isinstance(daily.get("flow_support"), dict)
        else {}
    )
    pullback_flow_support = (
        daily.get("pullback_flow_support")
        if isinstance(daily.get("pullback_flow_support"), dict)
        else daily.get("swing_flow_support")
        if isinstance(daily.get("swing_flow_support"), dict)
        else {}
    )
    liquidity_turn_radar = daily.get("liquidity_turn_radar") if isinstance(daily.get("liquidity_turn_radar"), dict) else {}
    turn_candidate = turn_map.get("candidate") if isinstance(turn_map.get("candidate"), dict) else {}
    trend_evidence = []
    reversal_evidence = []

    def direction_of(value):
        value = str(value or "").upper()
        if value.startswith("BULLISH"):
            return "BULLISH"
        if value.startswith("BEARISH"):
            return "BEARISH"
        return "UNKNOWN"

    def side_for(direction):
        return "LONG" if direction == "BULLISH" else "SHORT" if direction == "BEARISH" else None

    def safe_int(value, default=0):
        try:
            return int(float(value))
        except (TypeError, ValueError, OverflowError):
            return default

    if trend_direction not in directional and risk_reference_direction not in directional:
        return {
            "trend_direction": "UNRESOLVED",
            "trend_strength": "UNRESOLVED",
            "trend_strength_score": 0,
            "reversal_side": None,
            "reversal_reference_direction": "UNRESOLVED",
            "reversal_reference_basis": "UNRESOLVED",
            "reversal_risk": "UNAVAILABLE",
            "reversal_risk_score": 0,
            "reversal_risk_scope": "DAILY_SWING_MAJOR_RADAR_MTF_FLOW",
            "pre_reversal_alert_scope": "SEPARATE_INTRADAY_15M_EARLY_WARNING_NOT_ADDED",
            "decision_code": "WAIT_DAILY_CONTEXT",
            "decision_label": "CHƯA ĐỦ DỮ LIỆU DAILY / SWING",
            "next_action": "Cần Daily structure hoặc active swing leg đủ rõ; không suy diễn xu hướng từ Heatmap.",
            "trend_evidence": [],
            "reversal_evidence": ["Chưa có hướng Daily/active leg đủ điều kiện để định lượng rủi ro đảo chiều."],
            "score_note": "Điểm là thước đo bằng chứng, không phải xác suất.",
        }

    trend_score = 0
    daily_ma_bias = str(daily.get("daily_ma_bias") or "").upper()
    daily_bias_basis = str(daily.get("daily_bias_basis") or "").upper()
    if daily_structure_bias in directional and daily_structure_bias == trend_direction and not daily_structure_broken:
        trend_score += 25
        trend_evidence.append(f"Confirmed 1D structure {daily.get('daily_structure_status') or daily_structure_bias} xác định hướng nền {trend_direction}.")
    elif daily_bias == trend_direction:
        trend_score += 12 if "FALLBACK" in daily_bias_basis else 20
        trend_evidence.append(f"Daily bias {daily_bias} đồng thuận hướng hiện tại ({'SMA provisional fallback' if 'FALLBACK' in daily_bias_basis else 'Daily context'}).")
    elif daily_bias == "MIXED":
        trend_score += 10
        trend_evidence.append("Daily bias MIXED; chưa có cấu trúc 1D đủ rõ để xác định xu hướng mới.")
    elif daily_bias in directional:
        trend_score += 12
        trend_evidence.append(f"Nhịp swing {trend_direction} đang ngược Daily bias {daily_bias}; đánh giá là leg đối ứng.")
    elif state == "REVERSAL_CONFIRMED":
        trend_score += 10
        trend_evidence.append("Daily vừa xác nhận hướng đảo chiều mới; cần kiểm tra follow-through.")
    if daily_ma_bias in directional:
        if daily_ma_bias == trend_direction:
            trend_score += 5
            trend_evidence.append(f"SMA20/SMA50 backdrop đồng thuận {trend_direction}; chỉ là xác nhận phụ.")
        elif daily_structure_bias in directional:
            trend_score -= 5
            trend_evidence.append(f"SMA backdrop {daily_ma_bias} còn ngược cấu trúc 1D {daily_structure_bias}; MA có độ trễ, không ghi đè swing structure.")
    if daily_structure_broken:
        trend_evidence.append(f"Daily close phá swing invalidation {daily.get('daily_structure_invalidation')}; cấu trúc {daily_structure_bias} đã BROKEN.")

    cycle_direction = daily_direction
    continuation_states = {"TREND_ACTIVE", "CONTINUATION", "SECOND_LEG", "RETEST_HOLD_CONTINUATION"}
    if state in continuation_states and cycle_direction == trend_direction:
        trend_score += 20
        trend_evidence.append(f"Daily cycle {state} đồng thuận swing direction.")
    elif state in continuation_states:
        trend_score += 10
        trend_evidence.append(f"Daily cycle {state} thuộc hướng {cycle_direction}; nhịp swing hiện tại là {trend_direction}.")
    elif state == "DAILY_BREAKOUT_CONFIRMED":
        trend_score += 15 if cycle_direction == trend_direction else 8
        trend_evidence.append("Daily breakout đã đóng nến xác nhận; retest vẫn cần theo dõi.")
    elif state == "PULLBACK_WATCH":
        trend_score += 12
        trend_evidence.append("Đang là pullback trong cấu trúc breakout, chưa đồng nghĩa đảo chiều.")
    elif state == "REVERSAL_PREPARE":
        trend_score += 5
        trend_evidence.append("Có chuyển động ngược Daily; hướng cũ cần thận trọng.")
    elif state == "EXHAUSTION_WATCH":
        trend_evidence.append("Daily có cảnh báo exhaustion; không đuổi theo sóng.")

    structure_points = {"4h": 15, "1h": 10, "15m": 5}
    opposing_structure_points = {"4h": 8, "1h": 5, "15m": 0}
    for timeframe, points in structure_points.items():
        observed = direction_of(structure.get(timeframe))
        if observed == trend_direction:
            trend_score += points
            trend_evidence.append(f"{timeframe.upper()} structure đồng thuận {trend_direction}.")
        elif observed in directional and observed != trend_direction:
            trend_score -= opposing_structure_points[timeframe]
            trend_evidence.append(f"{timeframe.upper()} structure đang ngược {trend_direction}.")

    spot_ok = flow_support.get("spot") is True
    futures_ok = flow_support.get("futures") is True
    if spot_ok and futures_ok:
        trend_score += 15
        trend_evidence.append("Spot và Futures cùng hỗ trợ hướng xu hướng Daily nền.")
    elif spot_ok or futures_ok:
        trend_score += 7
        trend_evidence.append("Chỉ một trong Spot/Futures hỗ trợ xu hướng Daily nền; flow chưa đồng thuận đầy đủ.")
    pullback_spot_ok = pullback_flow_support.get("spot") is True
    pullback_futures_ok = pullback_flow_support.get("futures") is True
    pullback_direction = str(pullback_flow_support.get("direction") or swing_direction).upper()
    if pullback_spot_ok or pullback_futures_ok:
        trend_evidence.append(
            f"Flow của nhịp hiện tại/pullback {pullback_direction}: "
            f"Spot {pullback_spot_ok} · Futures {pullback_futures_ok}; "
            "chỉ là timing context, không được cộng vào sức mạnh xu hướng 1D nền."
        )

    if daily.get("retest_detected"):
        trend_score += 8
        trend_evidence.append("Đã ghi nhận retest giữ vùng breakout.")
    if daily.get("exhaustion_warning") or state == "EXHAUSTION_WATCH":
        trend_score -= 18
        trend_evidence.append("Exhaustion làm giảm sức mạnh tiếp diễn; không dùng để kết luận đảo chiều ngay.")

    radar_top = liquidity_turn_radar.get("TOP") if isinstance(liquidity_turn_radar.get("TOP"), dict) else {}
    radar_bottom = liquidity_turn_radar.get("BOTTOM") if isinstance(liquidity_turn_radar.get("BOTTOM"), dict) else {}
    trend_opposite_radar = radar_top if trend_direction == "BULLISH" else radar_bottom if trend_direction == "BEARISH" else {}
    trend_radar_state = str(trend_opposite_radar.get("state") or "").upper()
    if trend_radar_state in ("EARLY_TOP_CANDIDATE", "EARLY_BOTTOM_CANDIDATE"):
        trend_score -= 12
        trend_evidence.append(
            f"Daily Liquidity Turn Radar {trend_radar_state}: lực tiếp diễn {trend_direction} suy yếu tại vùng thanh khoản; "
            "early warning, chưa phải pivot 1D."
        )
    elif trend_radar_state in ("TOP_REVERSAL_SETUP_CONFIRMED", "BOTTOM_REVERSAL_SETUP_CONFIRMED"):
        trend_score -= 20
        trend_evidence.append(
            f"Daily Liquidity Turn Radar {trend_radar_state}: reversal setup đã hình thành; "
            "pivot 1D cuối cùng vẫn cần cấu trúc/đóng nến xác nhận."
        )
    if trend_direction not in directional:
        trend_score = 0
        trend_strength = "UNRESOLVED"
        trend_evidence = [
            "Daily structure MIXED; Macro regime chỉ là bối cảnh, không được dùng để chấm Trend Strength theo hướng cycle cũ."
        ]
    elif state == "FAILED_BREAKOUT":
        trend_score = 0
        trend_strength = "BROKEN"
        trend_evidence.append("Daily breakout thất bại; giả thuyết breakout cũ bị vô hiệu.")
    elif daily_structure_broken:
        trend_score = 0
        trend_strength = "BROKEN"
        trend_evidence.append("Daily close đã phá swing HIGH/LOW bảo vệ cấu trúc; không tiếp tục gọi trend cũ là ACTIVE.")
    else:
        trend_score = max(0, min(100, trend_score))
        trend_strength = (
            "STRONG" if trend_score >= 70 else
            "ACTIVE" if trend_score >= 50 else
            "WEAKENING"
        )

    # Reversal risk is measured on the side opposite the still-active trend.
    # A Daily-confirmed reversal instead reports the newly confirmed trade direction.
    reversal_side = (
        side_for(trend_direction) if state == "REVERSAL_CONFIRMED" and trend_direction in directional
        else ("SHORT" if risk_reference_direction == "BULLISH" else "LONG")
    )
    major = majors.get(reversal_side) if isinstance(majors.get(reversal_side), dict) else {}
    major_state = str(major.get("state") or "UNKNOWN").upper()
    if major_state in ("AT_ZONE_REVERSAL_BUILDING", "REVERSAL_BUILDING"):
        reversal_score = 30
        reversal_evidence.append(
            f"{reversal_side} major-reversal radar AT-ZONE BUILDING: nến 15M đã tương tác với vùng và có phản ứng."
        )
    elif major_state == "NEAR_ZONE_REVERSAL_BUILDING":
        reversal_score = 10
        reversal_evidence.append(
            f"{reversal_side} major-reversal radar NEAR-ZONE BUILDING: chưa có nến 15M chạm vùng; "
            "chỉ là cảnh báo sớm, chưa phải phản ứng đảo chiều tại vùng."
        )
    elif major_state == "AT_ZONE_NO_REACTION_WATCH":
        reversal_score = 5
        reversal_evidence.append(
            f"{reversal_side} đã chạm vùng nhưng chưa có rejection/exhaustion hợp lệ; chưa gọi là reversal building."
        )
    elif major_state == "AT_ZONE_REACTION_WATCH":
        reversal_score = 10
        reversal_evidence.append(
            f"{reversal_side} có phản ứng 15M tại vùng nhưng chưa đủ tổng hợp bằng chứng để gọi reversal building."
        )
    elif major_state == "PRECURSOR_WATCH":
        reversal_score = 15
        reversal_evidence.append(f"{reversal_side} major-reversal radar mới ở mức precursor.")
    else:
        reversal_score = 0

    liquidity_side_key = "TOP" if reversal_side == "SHORT" else "BOTTOM"
    liquidity_side = liquidity_turn_radar.get(liquidity_side_key) if isinstance(liquidity_turn_radar.get(liquidity_side_key), dict) else {}
    liquidity_state = str(liquidity_side.get("state") or "").upper()
    if liquidity_state in ("EARLY_TOP_CANDIDATE", "EARLY_BOTTOM_CANDIDATE"):
        reversal_score += 22
        reversal_evidence.append(
            f"Daily Liquidity Turn Radar {liquidity_state} tại vùng {liquidity_side.get('level')}; "
            "15M effort/result tương tác trực tiếp với vùng. Early warning, chưa phải pivot 1D."
        )
    elif liquidity_state in ("TOP_REVERSAL_SETUP_CONFIRMED", "BOTTOM_REVERSAL_SETUP_CONFIRMED"):
        reversal_score += 32
        reversal_evidence.append(
            f"Daily Liquidity Turn Radar {liquidity_state}: Daily reaction + 15M absorption + 4H/1H + Spot/Futures; "
            "đây là reversal setup confirmed, chưa phải final confirmed 1D pivot."
        )

    candidate_side = str(turn_candidate.get("side") or "").upper()
    candidate_state = str(turn_candidate.get("state") or "NO_ACTIVE_TURN").upper()
    if candidate_side == reversal_side and candidate_state == "EARLY_REVERSAL_CANDIDATE":
        reversal_score += 22
        reversal_evidence.append("Daily turn map có Early Reversal Candidate cùng phía.")
    elif candidate_side == reversal_side and candidate_state == "PRECURSOR_WATCH":
        reversal_score += 12
        reversal_evidence.append("Daily turn map có Precursor Watch cùng phía.")

    if daily.get("exhaustion_warning") or state == "EXHAUSTION_WATCH":
        reversal_score += 20
        reversal_evidence.append("Daily expansion/rejection + opposite-flow exhaustion warning.")
    if state == "REVERSAL_CONFIRMED":
        reversal_score += 55
        reversal_evidence.append("Daily đã đóng xác nhận hướng đảo chiều; nếu 4H/1H và Spot/Futures chưa đồng thuận thì vẫn chỉ là rủi ro cao, chưa phải xác nhận đa khung.")
    if state == "REVERSAL_PREPARE":
        reversal_score += 15
        reversal_evidence.append("Có breakout intraday ngược xu hướng Daily; vẫn cần Daily/4H xác nhận.")
    if state == "FAILED_BREAKOUT":
        reversal_score += 15
        reversal_evidence.append("Breakout Daily thất bại; cần đánh giá hướng đối diện.")
    if daily_structure_broken:
        reversal_score += 20
        reversal_evidence.append("Cấu trúc swing 1D cũ đã BROKEN; tăng rủi ro đổi xu hướng nhưng chưa tự xác nhận hướng mới.")

    opposite_direction = "BEARISH" if risk_reference_direction == "BULLISH" else "BULLISH"
    for timeframe, points in (("4h", 10), ("1h", 8)):
        if direction_of(structure.get(timeframe)) == opposite_direction:
            reversal_score += points
            reversal_evidence.append(f"{timeframe.upper()} structure đã chuyển ngược hướng swing hiện tại.")

    spot_opposed = safe_int(turn_candidate.get("spot_opposing_votes")) > 0
    futures_opposed = safe_int(turn_candidate.get("futures_opposing_votes")) > 0
    if spot_opposed and futures_opposed:
        reversal_score += 10
        reversal_evidence.append("Turn map ghi nhận Spot và Futures đều có vote ngược swing hiện tại.")
    elif spot_opposed or futures_opposed:
        reversal_score += 5
        reversal_evidence.append("Một nhóm flow đã có vote ngược swing hiện tại; chưa đủ đồng thuận.")

    reversal_score = min(100, max(0, reversal_score))
    reversal_confirmed = (
        state == "REVERSAL_CONFIRMED"
        and direction_of(structure.get("4h")) == trend_direction
        and direction_of(structure.get("1h")) == trend_direction
        and spot_ok and futures_ok
    )
    if reversal_confirmed:
        reversal_score = 100
        reversal_risk = "CONFIRMED"
        reversal_evidence.append("Daily reversal + 4H/1H structure + Spot/Futures đồng thuận: xác nhận hướng mới.")
    else:
        reversal_risk = "HIGH" if reversal_score >= 55 else "ELEVATED" if reversal_score >= 28 else "LOW"
        if not reversal_evidence:
            reversal_evidence.append("Chưa có tổ hợp sweep/rejection, exhaustion, cấu trúc và flow đủ mạnh.")

    if reversal_confirmed:
        decision_code = "CONFIRMED_REVERSAL"
        decision_label = f"ĐẢO CHIỀU ĐÃ XÁC NHẬN · {trend_direction}"
        next_action = (
            f"Ưu tiên theo hướng {reversal_side} mới; chờ 4H hold/1H retest và trigger 15M theo quy trình Entry. "
            "Daily xác nhận hướng không thay thế điều kiện Entry."
        )
    elif state == "FAILED_BREAKOUT":
        decision_code = "REASSESS_OPPOSITE_DIRECTION"
        decision_label = f"BREAKOUT GÃY · ĐÁNH GIÁ {reversal_side}"
        next_action = (
            f"Bỏ giả thuyết breakout cũ; đánh giá {reversal_side} nhưng chỉ kích hoạt sau cấu trúc 15M/1H "
            "và Spot/Futures xác nhận."
        )
    elif daily_structure_broken:
        decision_code = "DAILY_STRUCTURE_BROKEN"
        decision_label = f"1D STRUCTURE {trend_direction} BROKEN · WATCH {reversal_side}"
        next_action = (
            f"Cấu trúc 1D {trend_direction} đã bị phá; không coi hướng cũ còn ACTIVE và chưa tự động đảo sang {reversal_side}. "
            "Chờ chuỗi swing mới, 4H/1H và Spot/Futures xác nhận; TOP/BOTTOM Radar vẫn chạy độc lập."
        )
    elif trend_direction not in directional:
        decision_code = "WAIT_DAILY_CONTEXT"
        decision_label = f"DAILY STRUCTURE UNRESOLVED · WATCH {reversal_side} REVERSAL RISK SEPARATELY"
        next_action = (
            "Daily structure chưa xác định được xu hướng nền; không chấm Trend Strength theo Macro Cycle cũ. "
            f"Giữ cảnh báo {reversal_side} theo active swing leg ở mức radar riêng; chờ Daily structure và flow xác nhận."
        )
    elif reversal_risk == "HIGH":
        decision_code = (
            "TREND_STRONG_REVERSAL_RISK_HIGH" if trend_strength == "STRONG" else
            "TREND_ACTIVE_REVERSAL_RISK_HIGH" if trend_strength == "ACTIVE" else
            "PREPARE_REVERSAL_CONFIRMATION"
        )
        decision_label = f"RỦI RO {reversal_side} CAO · CHƯA XÁC NHẬN ĐẢO CHIỀU"
        next_action = (
            f"Không đuổi theo hướng {trend_direction}; chuẩn bị kịch bản {reversal_side}. "
            "Chưa vào lệnh ngược xu hướng khi thiếu CHoCH 15M đóng, retest riêng, 1H/4H và Spot/Futures xác nhận."
        )
        if trend_strength == "STRONG":
            next_action = (
                f"Xu hướng {trend_direction} vẫn STRONG nhưng rủi ro {reversal_side} cao: không đuổi giá, "
                "chưa Short/Long ngược xu hướng trước CHoCH 15M đóng + retest + 1H/4H + Spot/Futures xác nhận."
            )
    elif reversal_risk == "ELEVATED":
        decision_code = "TREND_CONTINUES_WITH_CAUTION" if trend_strength in ("STRONG", "ACTIVE") else "WAIT_FOR_CONFIRMATION"
        decision_label = f"XU HƯỚNG {trend_direction} CÒN HIỆU LỰC · REVERSAL RISK ELEVATED"
        next_action = (
            f"Ưu tiên {trend_direction} nhưng không đuổi nến; chờ pullback và theo dõi vùng {reversal_side}. "
            "Chỉ chuyển hướng khi có CHoCH/retest và flow xác nhận."
        )
    elif trend_strength in ("STRONG", "ACTIVE"):
        decision_code = "CONTINUE_TREND"
        decision_label = f"TIẾP DIỄN {trend_direction} · REVERSAL RISK LOW"
        next_action = f"Xu hướng {trend_direction} còn được hỗ trợ; chờ pullback 4H/1H và trigger 15M, không đuổi giá."
    elif trend_strength == "WEAKENING":
        decision_code = "TREND_WEAKENING_WAIT_CONFIRMATION"
        decision_label = f"XU HƯỚNG {trend_direction} SUY YẾU · CHƯA CÓ ĐẢO CHIỀU"
        next_action = "Giảm ưu tiên đuổi theo xu hướng; chờ 4H/1H xác định giữ trend hay chuyển cấu trúc."
    else:
        decision_code = "WAIT_MARKET_RESOLUTION"
        decision_label = "CHỜ THỊ TRƯỜNG XÁC ĐỊNH HƯỚNG"
        next_action = "Chưa có cấu trúc tiếp diễn đủ mạnh; chờ Daily và flow đồng thuận."

    mixed_daily_context = (
        has_mixed_daily_structure
        and macro_regime_direction in directional
        and state in {
            "TREND_ACTIVE", "CONTINUATION", "SECOND_LEG",
            "RETEST_HOLD_CONTINUATION", "DAILY_BREAKOUT_CONFIRMED",
        }
    )
    if mixed_daily_context:
        decision_code = "MACRO_REGIME_CONTEXT_ONLY_DAILY_STRUCTURE_MIXED"
        decision_label = (
            f"{trend_context_label} · REVERSAL RISK {reversal_risk} {reversal_side}"
        )
        next_action = (
            f"Macro regime {macro_regime_direction} là bối cảnh từ Daily cycle trước; "
            f"cấu trúc swing 1D hiện MIXED và leg hiện tại {current_leg_direction}. "
            f"Không coi {macro_regime_direction} là xu hướng Daily mới được tái xác nhận. "
            "Chờ chuỗi 1D HH/HL hoặc LH/LL rõ hơn; dùng 4H/1H/15M và Spot/Futures để xác nhận, không đuổi lệnh."
        )

    return {
        "trend_direction": trend_direction,
        "macro_regime_direction": macro_regime_direction,
        "current_leg_direction": current_leg_direction,
        "trend_direction_basis": trend_direction_basis,
        "trend_context_label": trend_context_label,
        "reversal_reference_direction": risk_reference_direction,
        "reversal_reference_basis": risk_reference_basis,
        "daily_bias": daily_bias,
        "daily_structure_bias": daily_structure_bias or "UNAVAILABLE",
        "daily_structure_status": str(daily.get("daily_structure_status") or "UNAVAILABLE"),
        "daily_ma_bias": daily_ma_bias or "UNAVAILABLE",
        "daily_bias_basis": daily_bias_basis or "LEGACY_SNAPSHOT",
        "trend_strength": trend_strength,
        "trend_strength_score": trend_score,
        "reversal_side": reversal_side,
        "reversal_risk": reversal_risk,
        "reversal_risk_score": reversal_score,
        "reversal_risk_scope": "DAILY_SWING_MAJOR_RADAR_MTF_FLOW",
        "pre_reversal_alert_scope": "SEPARATE_INTRADAY_15M_EARLY_WARNING_NOT_ADDED",
        "decision_code": decision_code,
        "decision_label": decision_label,
        "next_action": next_action,
        "trend_evidence": trend_evidence[:8],
        "reversal_evidence": reversal_evidence[:8],
        "score_note": "Điểm xếp hạng bằng chứng, không phải xác suất; Heatmap proximity đơn lẻ không cộng Reversal Risk.",
    }


def breakout_direction_conflict_note(breakout_radar, breakout_lifecycle):
    """Flag opposing active directions from the compression radar and closed-candle lifecycle."""
    radar = breakout_radar if isinstance(breakout_radar, dict) else {}
    lifecycle = breakout_lifecycle if isinstance(breakout_lifecycle, dict) else {}
    radar_status = str(radar.get("status") or "").upper()
    radar_direction = str(radar.get("direction") or "").upper()
    lifecycle_state = str(lifecycle.get("state") or "").upper()
    lifecycle_direction = str(lifecycle.get("direction") or "").upper()
    active_radar = radar_status in ("PRE_BREAKOUT_WATCH", "BREAKOUT_ALREADY_MOVED")
    inactive_lifecycle = lifecycle_state in ("", "UNKNOWN", "WAIT", "FAILED_BREAKOUT", "NO_ACTIVE_BREAKOUT")
    if not active_radar or inactive_lifecycle:
        return ""
    if radar_direction not in ("BULLISH", "BEARISH") or lifecycle_direction not in ("BULLISH", "BEARISH"):
        return ""
    if radar_direction == lifecycle_direction:
        return ""
    timeframe = str(lifecycle.get("timeframe") or "—").upper()
    return (
        f"BREAKOUT CONTEXT CHECK: DIRECTION CONFLICT · PRE-BREAKOUT RADAR {radar_direction} "
        f"vs {timeframe} LIFECYCLE {lifecycle_direction}; hai tín hiệu khác phạm vi/khung xác nhận, "
        "không cộng điểm, không coi là xác nhận đồng thuận và không cấp Entry."
    )


def format_raw_metric_audit_lines(metrics):
    """Return a compact audit row for every active metric, preserving OCR signs."""
    lines = []
    for metric in metrics or []:
        if not isinstance(metric, dict):
            continue
        def clean(value):
            return str(value).replace("\r", " ").replace("\n", " ").strip() if value not in (None, "") else "—"
        metric_id = clean(metric.get("id"))
        name = clean(metric.get("name"))
        raw = clean(metric.get("raw"))
        parsed = clean(metric.get("display"))
        if parsed == "—" and metric.get("value") is not None:
            parsed = clean(metric.get("value"))
        direction = clean(metric.get("direction"))
        status = clean(metric.get("status"))
        freshness = clean(metric.get("freshness"))
        captured = clean(metric.get("captured_at"))
        period_audit = ""
        if metric.get("interval_start_at") and metric.get("interval_end_at"):
            period_audit = (
                f" · window={clean(metric.get('interval_start_at'))}→"
                f"{clean(metric.get('interval_end_at'))}"
            )
        if metric_id == "futures_taker_delta_15m" and metric.get("period_status"):
            period_audit += (
                f" · bucket={clean(metric.get('period_status'))}"
                f" · interval={clean(metric.get('period_start_at'))}→{clean(metric.get('period_end_at'))}"
            )
            if metric.get("period_progress_pct") is not None:
                period_audit += f" · progress={float(metric['period_progress_pct']):.1f}%"
        lines.append(
            f"  {metric_id} [{name}] · raw={raw} · parsed={parsed} · "
            f"direction={direction} · status={status}/{freshness} · as-of={captured}{period_audit}"
        )
    return lines or ["  Không có metric audit trong report."]


IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}

def cleanup_capture_images(directory) -> int:
    """Delete temporary capture images after OCR while preserving JSON/CSV/TXT/audit data."""
    if not directory:
        return 0
    root = Path(directory)
    if not root.exists() or not root.is_dir():
        return 0
    removed = 0
    for path in root.rglob("*"):
        try:
            if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES:
                path.unlink()
                removed += 1
        except (OSError, PermissionError):
            pass
    return removed

def cleanup_previous_session_images(*directories) -> int:
    """At app startup, remove image assets from prior sessions only. Keep OCR/audit data."""
    removed = 0
    for directory in directories:
        if not directory:
            continue
        root = Path(directory)
        if not root.exists() or not root.is_dir():
            continue
        for path in root.rglob("*"):
            try:
                if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES:
                    path.unlink()
                    removed += 1
            except (OSError, PermissionError):
                pass
    return removed


def clear_directory_contents(directory) -> int:
    """Remove files/subfolders from an app-owned data directory, never the directory itself."""
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    removed = 0
    for child in list(root.iterdir()):
        try:
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()
            removed += 1
        except Exception:
            pass
    return removed


def cleanup_previous_session_data(*directories) -> int:
    """Delete all contents of previous-session capture/report folders, preserving the folders."""
    removed = 0
    for directory in directories:
        if directory:
            removed += clear_directory_contents(directory)
    return removed


def append_trade_entry_csv(path, fieldnames, row) -> Path:
    """Legacy helper retained for reading/writing historical confirmed-fill records."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    is_new = not target.exists() or target.stat().st_size == 0
    encoding = "utf-8-sig" if is_new else "utf-8"
    with target.open("a", encoding=encoding, newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        if is_new:
            writer.writeheader()
        writer.writerow(row)
    return target


def engine_setup_signature(setup: dict) -> str:
    """Create a stable identity for an Engine setup so Auto cycles do not spam duplicates."""
    fields = ("direction", "setup_type", "entry", "stop_loss", "take_profit_1", "take_profit_2")
    parts = []
    for key in fields:
        value = setup.get(key)
        if isinstance(value, (int, float)):
            value = round(float(value), 2)
        parts.append(f"{key}={value}")
    return "|".join(parts)


def append_engine_signal_history(path, fieldnames, row, dedupe_minutes=60) -> bool:
    """Append an Engine READY setup, suppressing identical signals repeated within a time window."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    signature = str(row.get("setup_key") or "")
    try:
        now = datetime.fromisoformat(str(row.get("recorded_at_local")))
    except Exception:
        now = datetime.now().astimezone()
    if target.exists() and target.stat().st_size:
        try:
            with target.open("r", encoding="utf-8-sig", newline="") as handle:
                existing = list(csv.DictReader(handle))
            for old in reversed(existing[-2000:]):
                if old.get("setup_key") != signature:
                    continue
                try:
                    old_time = datetime.fromisoformat(str(old.get("recorded_at_local")))
                    if old_time.tzinfo is None and now.tzinfo is not None:
                        old_time = old_time.replace(tzinfo=now.tzinfo)
                    if now.tzinfo is None and old_time.tzinfo is not None:
                        now = now.replace(tzinfo=old_time.tzinfo)
                    age = abs((now - old_time).total_seconds()) / 60.0
                    if age <= max(0, int(dedupe_minutes)):
                        return False
                except Exception:
                    # An unreadable legacy timestamp must not block a valid new signal.
                    continue
        except Exception:
            pass
    is_new = not target.exists() or target.stat().st_size == 0
    with target.open("a", encoding="utf-8-sig" if is_new else "utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        if is_new:
            writer.writeheader()
        writer.writerow(row)
    return True


def read_trade_history_rows(engine_path, legacy_filled_path, limit=500):
    """Merge generated Engine setups with legacy manually confirmed fills for display."""
    rows = []
    for path, source in ((Path(engine_path), "ENGINE"), (Path(legacy_filled_path), "FILLED")):
        if not path.exists() or not path.is_file():
            continue
        try:
            with path.open("r", encoding="utf-8-sig", newline="") as handle:
                for raw in csv.DictReader(handle):
                    stamp = raw.get("recorded_at_local") or raw.get("report_created_at") or ""
                    is_engine = source == "ENGINE"
                    entry = raw.get("entry") if is_engine else (raw.get("actual_entry_price") or raw.get("setup_entry"))
                    normalized = {
                        "recorded_at_local": stamp,
                        "source": source,
                        "direction": raw.get("direction") or raw.get("setup_direction") or "",
                        "entry": entry or "",
                        "stop_loss": raw.get("stop_loss") or "",
                        "take_profit_1": raw.get("take_profit_1") or "",
                        "risk_reward_1": raw.get("risk_reward_1") or "",
                        "status": raw.get("setup_status") or ("READY_CONDITIONAL_ENTRY" if is_engine else "ACTUAL_FILL"),
                    }
                    try:
                        normalized["_sort"] = datetime.fromisoformat(str(stamp)).timestamp()
                    except Exception:
                        normalized["_sort"] = 0.0
                    rows.append(normalized)
        except Exception:
            continue
    rows.sort(key=lambda item: item.get("_sort", 0), reverse=True)
    return rows[:max(1, int(limit))]


def find_colored_value_badges(image):
    """Find orange/green numeric badges anywhere in a vertical chart strip.

    The scan is color/shape based, not tied to a fixed Y coordinate. It supports
    both solid colored pills and short colored numeric labels. Returned boxes
    are local to the supplied image and preserve the exact horizontal scan band.
    """
    import numpy as np

    hsv = np.asarray(image.convert("HSV"), dtype=np.uint8)
    hue = hsv[:, :, 0].astype(np.int16)       # PIL hue: 0..255
    sat = hsv[:, :, 1].astype(np.int16)
    val = hsv[:, :, 2].astype(np.int16)
    height, width = hue.shape
    if width < 12 or height < 8:
        return {"orange": [], "green": []}

    masks = {
        # Orange / amber marker (e.g. #ff9800); green marker (e.g. #00c853).
        "orange": (hue >= 7) & (hue <= 42) & (sat >= 95) & (val >= 70),
        "green": (hue >= 48) & (hue <= 132) & (sat >= 80) & (val >= 55),
    }

    found = {"orange": [], "green": []}
    for color, mask in masks.items():
        row_counts = mask.sum(axis=1)
        min_row_pixels = max(2, int(width * 0.018))
        active_rows = [i for i, count in enumerate(row_counts) if count >= min_row_pixels]
        if not active_rows:
            continue

        # Group neighboring colored rows; allow tiny gaps between glyph rows.
        row_groups = []
        start = prev = active_rows[0]
        for y in active_rows[1:]:
            if y - prev <= 3:
                prev = y
            else:
                row_groups.append((start, prev + 1))
                start = prev = y
        row_groups.append((start, prev + 1))

        for y1, y2 in row_groups:
            band_h = y2 - y1
            if band_h < 7 or band_h > 64:
                continue
            band = mask[y1:y2, :]
            col_counts = band.sum(axis=0)
            active_cols = [i for i, count in enumerate(col_counts) if count >= max(1, int(band_h * 0.10))]
            if not active_cols:
                continue
            # Merge small gaps between individual text glyphs into one badge.
            col_groups = []
            x_start = x_prev = active_cols[0]
            for x in active_cols[1:]:
                if x - x_prev <= 6:
                    x_prev = x
                else:
                    col_groups.append((x_start, x_prev + 1))
                    x_start = x_prev = x
            col_groups.append((x_start, x_prev + 1))

            for x1, x2 in col_groups:
                sub = band[:, x1:x2]
                ys, xs = np.where(sub)
                if len(xs) < max(18, int((x2 - x1) * band_h * 0.025)):
                    continue
                bx1 = x1 + int(xs.min())
                bx2 = x1 + int(xs.max()) + 1
                by1 = y1 + int(ys.min())
                by2 = y1 + int(ys.max()) + 1
                bw, bh = bx2 - bx1, by2 - by1
                ratio = bw / max(1, bh)
                # Exclude thin chart lines, isolated ticks and large filled panels.
                if bw < 18 or bh < 7 or ratio < 1.35 or ratio > 12.0:
                    continue
                found[color].append({"box": (bx1, by1, bx2, by2),
                                     "pixels": int(len(xs)), "area": int(bw * bh)})

        # One best matching value badge per color in the mapped horizontal strip.
        found[color].sort(key=lambda item: (item["pixels"], item["area"]), reverse=True)
        if found[color]:
            found[color] = found[color][:1]
    return found


async def new_background_page_async(context):
    """Create a background tab when supported by Playwright >= 1.66; remain compatible with older builds."""
    try:
        return await context.new_page(background=True)
    except TypeError:
        return await context.new_page()


def new_background_page_sync(context):
    """Sync Playwright compatibility helper for tabs that must not activate."""
    try:
        return context.new_page(background=True)
    except TypeError:
        return context.new_page()


def keep_chromium_window_background(title_marker: str) -> bool:
    """Show a Chromium window without activating it, then place it at the bottom of z-order."""
    if os.name != "nt":
        return False
    try:
        user32 = ctypes.windll.user32
        found = []
        callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def enum_callback(hwnd, _):
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            title = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, title, length + 1)
            if str(title_marker).casefold() in title.value.casefold():
                found.append(hwnd)
            return True
        user32.EnumWindows(callback_type(enum_callback), 0)
        if not found:
            return False
        hwnd = found[0]
        # SW_SHOWNOACTIVATE + SWP_NOACTIVATE prevent the browser from stealing focus.
        user32.ShowWindow(hwnd, 4)
        flags = 0x0001 | 0x0002 | 0x0010 | 0x0040  # NOSIZE | NOMOVE | NOACTIVATE | SHOWWINDOW
        return bool(user32.SetWindowPos(hwnd, 1, 0, 0, 0, 0, flags))  # HWND_BOTTOM
    except Exception:
        return False


class OHLCDataProvider:
    """Fetch closed BTCUSDT USD-M futures candles from Binance public market data."""
    SYMBOL = "BTCUSDT"
    BASE_URLS = ("https://fapi.binance.com", "https://fapi1.binance.com", "https://fapi2.binance.com")
    REQUIRED_INTERVALS = ("15m", "1h", "4h")
    CONFIG = {
        "15m": {"limit": 150, "minimum": 80, "interval_ms": 15 * 60 * 1000, "max_lag_ms": 25 * 60 * 1000},
        "1h":  {"limit": 120, "minimum": 60, "interval_ms": 60 * 60 * 1000, "max_lag_ms": 90 * 60 * 1000},
        "4h":  {"limit": 90,  "minimum": 40, "interval_ms": 4 * 60 * 60 * 1000, "max_lag_ms": 5 * 60 * 60 * 1000},
        # Optional daily context; failure does not block the intraday analysis.
        "1d":  {"limit": 365, "minimum": 80, "interval_ms": 24 * 60 * 60 * 1000, "max_lag_ms": 27 * 60 * 60 * 1000},
    }

    @classmethod
    def _parse_rows(cls, raw_rows, interval, now_ms=None):
        cfg = cls.CONFIG[interval]
        now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
        parsed = []
        seen = set()
        for row in raw_rows if isinstance(raw_rows, list) else []:
            if not isinstance(row, (list, tuple)) or len(row) < 7:
                continue
            try:
                open_ms = int(row[0]); close_ms = int(row[6])
                o, h, low, c = (float(row[i]) for i in (1, 2, 3, 4))
                volume = float(row[5]) if len(row) > 5 else 0.0
            except (TypeError, ValueError, OverflowError):
                continue
            if open_ms in seen or close_ms >= now_ms:
                continue  # Never analyze an in-progress candle.
            if not all(math.isfinite(v) for v in (o, h, low, c, volume)):
                continue
            if min(o, h, low, c) <= 0 or h < max(o, c, low) or low > min(o, c):
                continue
            seen.add(open_ms)
            parsed.append({"open_time_ms": open_ms, "close_time_ms": close_ms,
                           "open": o, "high": h, "low": low, "close": c, "volume": volume})
        parsed.sort(key=lambda x: x["open_time_ms"])
        if len(parsed) < cfg["minimum"]:
            raise ValueError(f"{interval}: chỉ có {len(parsed)} nến đã đóng, cần tối thiểu {cfg['minimum']}.")
        lag_ms = now_ms - parsed[-1]["close_time_ms"]
        if lag_ms < 0 or lag_ms > cfg["max_lag_ms"]:
            raise ValueError(f"{interval}: nến gần nhất quá cũ ({lag_ms/60000:.1f} phút).")
        return parsed[-cfg["limit"]:], lag_ms

    @classmethod
    def _fetch_interval(cls, interval):
        cfg = cls.CONFIG[interval]
        params = urlencode({"symbol": cls.SYMBOL, "interval": interval, "limit": cfg["limit"]})
        errors = []
        for base in cls.BASE_URLS:
            url = f"{base}/fapi/v1/klines?{params}"
            try:
                request = Request(url, headers={"User-Agent": "CoinGlass-Legend-Local-Analyzer/2.28.1", "Accept": "application/json"})
                with urlopen(request, timeout=4.5) as response:
                    if int(getattr(response, "status", 200)) != 200:
                        raise RuntimeError(f"HTTP {getattr(response, 'status', 'unknown')}")
                    raw_rows = json.loads(response.read().decode("utf-8"))
                candles, lag_ms = cls._parse_rows(raw_rows, interval)
                return {"interval": interval, "candles": candles, "count": len(candles),
                        "last_closed_at_ms": candles[-1]["close_time_ms"], "last_closed_lag_ms": lag_ms,
                        "endpoint": base, "status": "READY"}
            except Exception as exc:
                errors.append(f"{base}: {type(exc).__name__}: {exc}")
        raise RuntimeError(f"Không lấy được OHLC {interval} từ Binance public futures market data. " + " | ".join(errors))

    @classmethod
    def _fetch_latest_price(cls):
        """Fetch a fresh Binance USD-M Futures last price for post-capture revalidation.

        The local midpoint timestamp bounds request latency; Binance's public ticker
        response does not include a server event timestamp. This quote is not used to
        rewrite historical OHLC candles or captured liquidation levels.
        """
        errors = []
        params = urlencode({"symbol": cls.SYMBOL})
        for base in cls.BASE_URLS:
            started_ms = int(time.time() * 1000)
            try:
                url = f"{base}/fapi/v2/ticker/price?{params}"
                request = Request(url, headers={"User-Agent": "CoinGlass-Legend-Local-Analyzer/1.0", "Accept": "application/json"})
                with urlopen(request, timeout=4.5) as response:
                    if int(getattr(response, "status", 200)) != 200:
                        raise RuntimeError(f"HTTP {getattr(response, 'status', 'unknown')}")
                    payload = json.loads(response.read().decode("utf-8"))
                ended_ms = int(time.time() * 1000)
                price = float(payload.get("price"))
                if payload.get("symbol") != cls.SYMBOL or not math.isfinite(price) or price <= 0:
                    raise ValueError("Binance ticker trả symbol/price không hợp lệ.")
                midpoint_ms = (started_ms + ended_ms) // 2
                return {
                    "status": "READY", "symbol": cls.SYMBOL,
                    "market": "BINANCE_USDM_FUTURES", "price_type": "LAST_PRICE",
                    "price": price, "request_started_at_ms": started_ms,
                    "request_ended_at_ms": ended_ms, "fetched_at_ms": midpoint_ms,
                    "fetched_at_local": datetime.fromtimestamp(midpoint_ms / 1000).astimezone().isoformat(timespec="milliseconds"),
                    "request_latency_ms": max(0, ended_ms - started_ms),
                    "source": "Binance USDⓈ-M Futures ticker/price v2 · BTCUSDT",
                }
            except Exception as exc:
                errors.append(f"{base}: {type(exc).__name__}: {exc}")
        return {"status": "UNAVAILABLE", "symbol": cls.SYMBOL,
                "source": "Binance USDⓈ-M Futures ticker/price v2 · BTCUSDT",
                "errors": errors}

    @classmethod
    def fetch_all(cls):
        started = time.perf_counter()
        started_local = datetime.now().astimezone().isoformat(timespec="milliseconds")
        frames, errors, optional_errors = {}, [], []
        latest_price = {"status": "UNAVAILABLE", "symbol": cls.SYMBOL}
        with ThreadPoolExecutor(max_workers=len(cls.CONFIG), thread_name_prefix="OHLCFetch") as pool:
            futures = {interval: pool.submit(cls._fetch_interval, interval) for interval in cls.CONFIG}
            for interval, future in futures.items():
                try:
                    frames[interval] = future.result(timeout=16)
                except Exception as exc:
                    message = f"{interval}: {type(exc).__name__}: {exc}"
                    if interval in cls.REQUIRED_INTERVALS:
                        errors.append(message)
                    else:
                        optional_errors.append(message)
        # Fetch ticker AFTER all OHLC requests finish. This makes the execution
        # reference as close as possible to analysis completion, not the start
        # of a potentially slow multi-timeframe data pull.
        try:
            latest_price = cls._fetch_latest_price()
        except Exception as exc:
            latest_price = {"status": "UNAVAILABLE", "symbol": cls.SYMBOL,
                            "errors": [f"{type(exc).__name__}: {exc}"]}
        ready = all(interval in frames for interval in cls.REQUIRED_INTERVALS)
        fetched_local = datetime.now().astimezone().isoformat(timespec="milliseconds")
        return {"status": "READY" if ready else "UNAVAILABLE", "symbol": cls.SYMBOL,
                "source": "Binance USDⓈ-M Futures public Klines · BTCUSDT · no API key",
                "fetch_started_at_local": started_local,
                "fetched_at_local": fetched_local,
                "timeframes": frames, "latest_price": latest_price,
                "daily_context_status": "READY" if "1d" in frames else "UNAVAILABLE",
                "optional_timeframe_errors": optional_errors,
                "price_quote_warning": None if latest_price.get("status") == "READY" else "Không lấy được ticker mới; Entry cần dùng giá snapshot còn fresh hoặc chờ refresh.",
                "errors": errors,
                "fetch_duration_ms": round((time.perf_counter() - started) * 1000, 1)}


class BinanceMetricDataProvider:
    """Fetch the 15 analysis metrics directly from Binance Spot and USD-M Futures.

    CVD metric values are explicitly period-flow proxies calculated from closed 1m
    klines, not CoinGlass's anchored cumulative CVD series. The formula is
    2 * taker-buy quote volume - total quote volume, summed over the target window.
    """

    SYMBOL = "BTCUSDT"
    SPOT_BASES = ("https://api.binance.com", "https://api1.binance.com", "https://api2.binance.com")
    FUTURES_BASES = ("https://fapi.binance.com", "https://fapi1.binance.com", "https://fapi2.binance.com")

    @classmethod
    def _get_json(cls, bases, path, params=None, api_key=None):
        query = urlencode(params or {})
        headers = {"User-Agent": "Binance-Local-BTC-Analyzer/1.0", "Accept": "application/json"}
        if api_key:
            headers["X-MBX-APIKEY"] = str(api_key).strip()
        errors = []
        for base in bases:
            url = base + path + (("?" + query) if query else "")
            try:
                request = Request(url, headers=headers)
                with urlopen(request, timeout=6.0) as response:
                    if int(getattr(response, "status", 200)) != 200:
                        raise RuntimeError("HTTP " + str(getattr(response, "status", "unknown")))
                    return json.loads(response.read().decode("utf-8"))
            except Exception as exc:
                errors.append(base + ": " + type(exc).__name__ + ": " + str(exc))
        raise RuntimeError(" | ".join(errors) or "Không có Binance endpoint khả dụng.")

    @classmethod
    def _fetch_klines(cls, market):
        if market == "SPOT":
            bases, path = cls.SPOT_BASES, "/api/v3/klines"
        else:
            bases, path = cls.FUTURES_BASES, "/fapi/v1/klines"
        return cls._get_json(bases, path, {"symbol": cls.SYMBOL, "interval": "1m", "limit": 260})

    @staticmethod
    def flow_delta_from_klines(raw_rows, window_bars, now_ms=None, volume_unit="base",
                               interval_start_ms=None, interval_end_ms=None):
        """Compute signed delta from closed 1m klines, optionally for an exact fixed interval."""
        now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
        if volume_unit not in ("base", "quote"):
            raise ValueError("volume_unit phải là 'base' hoặc 'quote'.")
        total_index, taker_index = (5, 9) if volume_unit == "base" else (7, 10)
        unit_name = "baseAssetVolume" if volume_unit == "base" else "quoteAssetVolume"
        closed, seen = [], set()
        for row in raw_rows if isinstance(raw_rows, list) else []:
            if not isinstance(row, (list, tuple)) or len(row) < 11:
                continue
            try:
                open_ms, close_ms = int(row[0]), int(row[6])
                total_volume, taker_buy_volume = float(row[total_index]), float(row[taker_index])
            except (TypeError, ValueError, OverflowError):
                continue
            if open_ms in seen or close_ms >= now_ms:
                continue
            if not all(math.isfinite(v) for v in (total_volume, taker_buy_volume)):
                continue
            if total_volume < 0 or taker_buy_volume < 0 or taker_buy_volume > total_volume * 1.000001:
                continue
            seen.add(open_ms)
            closed.append((open_ms, close_ms, total_volume, taker_buy_volume))
        closed.sort(key=lambda item: item[0])
        count = int(window_bars)
        if count <= 0:
            raise ValueError("window_bars phải lớn hơn 0.")

        fixed_window = interval_start_ms is not None or interval_end_ms is not None
        if fixed_window:
            if interval_start_ms is None or interval_end_ms is None:
                raise ValueError("Cần truyền đủ interval_start_ms và interval_end_ms.")
            interval_start_ms, interval_end_ms = int(interval_start_ms), int(interval_end_ms)
            if interval_start_ms <= 0 or interval_end_ms <= interval_start_ms:
                raise ValueError("Khoảng thời gian Kline không hợp lệ.")
            if interval_end_ms > now_ms:
                raise ValueError("Khoảng 15m chưa đóng; không dùng nến chưa hoàn tất để đồng bộ Flow.")
            sample = [row for row in closed if interval_start_ms <= row[0] < interval_end_ms]
            sample.sort(key=lambda item: item[0])
            if len(sample) != count:
                raise ValueError(
                    f"Kline 1m không đủ cho interval {interval_start_ms}->{interval_end_ms}: "
                    f"có {len(sample)}, cần {count}."
                )
            expected_open = interval_start_ms
            for open_ms, close_ms, _total, _buy in sample:
                if open_ms != expected_open or close_ms + 1 != open_ms + 60_000:
                    raise ValueError("Kline 1m bị thiếu/lệch timestamp trong interval Flow.")
                expected_open += 60_000
            if expected_open != interval_end_ms or sample[-1][1] + 1 != interval_end_ms:
                raise ValueError("Kline 1m không phủ kín toàn bộ interval Flow.")
        else:
            if len(closed) < count:
                raise ValueError("Kline 1m thiếu nến đóng: có " + str(len(closed)) + ", cần " + str(count) + ".")
            sample = closed[-count:]
            interval_start_ms = int(sample[0][0])
            interval_end_ms = int(sample[-1][1]) + 1

        delta = sum(2.0 * buy_volume - total_volume for _open, _close, total_volume, buy_volume in sample)
        if not math.isfinite(delta):
            raise ValueError("Flow delta không hữu hạn.")
        return {
            "value": float(delta),
            "timestamp_ms": int(sample[-1][1]),
            "bars": len(sample),
            "interval_start_ms": int(interval_start_ms),
            "interval_end_ms": int(interval_end_ms),
            "basis": (
                "SUM(2*takerBuy" + unit_name + " - " + unit_name + "), closed 1m klines"
                + (" · exact fixed 15m interval" if fixed_window else " · rolling closed 1m window")
            ),
        }

    @staticmethod
    def _timestamp_iso(timestamp_ms):
        return datetime.fromtimestamp(
            float(timestamp_ms) / 1000.0, tz=timezone.utc
        ).astimezone().isoformat(timespec="milliseconds")

    @staticmethod
    def _latest_hist_value(rows, field, require_two=False):
        if not isinstance(rows, list) or not rows:
            raise ValueError("Binance không trả histogram.")
        normalized = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            try:
                value = float(item[field])
                stamp = int(item["timestamp"])
            except (TypeError, ValueError, KeyError, OverflowError):
                continue
            if math.isfinite(value) and value > 0:
                normalized.append((stamp, value))
        normalized.sort(key=lambda item: item[0])
        if require_two:
            if len(normalized) < 2:
                raise ValueError("Cần ít nhất 2 snapshot OI để tính Delta.")
            old_stamp, old_value = normalized[-2]
            new_stamp, new_value = normalized[-1]
            return {
                "value": new_value - old_value,
                "timestamp_ms": new_stamp,
                "basis": "Delta sumOpenInterestValue giữa hai snapshot " + str(old_stamp) + " -> " + str(new_stamp),
            }
        if not normalized:
            raise ValueError("Không có OI value hợp lệ.")
        stamp, value = normalized[-1]
        return {"value": value, "timestamp_ms": stamp, "basis": "Latest sumOpenInterestValue snapshot"}

    @classmethod
    def _make_row(cls, spec, result):
        result = result if isinstance(result, dict) else {}
        value, stamp = result.get("value"), result.get("timestamp_ms")
        raw, captured = "UNAVAILABLE", None
        if value is not None and stamp is not None:
            try:
                value = float(value)
                if math.isfinite(value):
                    if spec["id"] == "btc_price":
                        raw = f"{value:.2f}"
                    elif spec["id"] in ("top_trader_1h", "top_trader_accounts_1h", "open_interest_4h"):
                        raw = f"{value:.8f}"
                    else:
                        raw = f"{value:+.8f}"
                    captured = cls._timestamp_iso(stamp)
            except (TypeError, ValueError, OverflowError, OSError):
                raw, captured = "UNAVAILABLE", None
        row = dict(spec)
        row.update({
            "mapped": True,
            "box": None,
            "scroll_state": None,
            "indicator_value": raw,
            "last_test_value": raw,
            "last_test_at": captured,
            "preview_captured_at": captured,
            "last_test_path": None,
            "preview_path": None,
            "metric_source": result.get("source") or "BINANCE",
            "source_basis": result.get("basis") or "Binance REST market data",
            "source_status": "FRESH_CANDIDATE" if captured else "UNAVAILABLE",
            "source_error": result.get("error"),
            "period_status": result.get("period_status"),
            "period_start_ms": result.get("period_start_ms"),
            "period_end_ms": result.get("period_end_ms"),
            "period_start_at": result.get("period_start_at"),
            "period_end_at": result.get("period_end_at"),
            "period_progress_pct": result.get("period_progress_pct"),
            "age_from_period_end_ms": result.get("age_from_period_end_ms"),
            "interval_start_ms": result.get("interval_start_ms"),
            "interval_end_ms": result.get("interval_end_ms"),
            "interval_start_at": (
                cls._timestamp_iso(result.get("interval_start_ms"))
                if result.get("interval_start_ms") is not None else None
            ),
            "interval_end_at": (
                cls._timestamp_iso(result.get("interval_end_ms"))
                if result.get("interval_end_ms") is not None else None
            ),
        })
        return row

    @classmethod
    def build_rows(cls, values):
        values = values or {}
        return [cls._make_row(spec, values.get(spec["id"])) for spec in DEFAULT_INDICATORS]

    TAKER_15M_PERIOD_MS = 15 * 60 * 1000
    TAKER_15M_MAX_AGE_MS = 30 * 60 * 1000

    @classmethod
    def taker_delta_from_ratio_rows(cls, rows, now_ms=None, max_age_ms=None, require_closed=False):
        """Parse Binance 15m taker delta; optionally ignore the current incomplete bucket.

        The endpoint timestamp is the bucket START. For aligned 15m Flow comparisons,
        callers should require a completed bucket and use [start, end) on all 1m klines.
        """
        now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
        max_age_ms = int(max_age_ms if max_age_ms is not None else cls.TAKER_15M_MAX_AGE_MS)
        if not isinstance(rows, list) or not rows:
            raise ValueError("Endpoint không trả buyVol/sellVol.")
        valid = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            if item.get("symbol") not in (None, "", cls.SYMBOL):
                continue
            try:
                period_start_ms = int(item["timestamp"])
                buy, sell = float(item["buyVol"]), float(item["sellVol"])
            except (TypeError, ValueError, KeyError, OverflowError):
                continue
            if (period_start_ms <= 0 or period_start_ms > now_ms + 30_000
                    or not all(math.isfinite(v) and v >= 0 for v in (buy, sell))
                    or buy + sell <= 0):
                continue
            period_end_ms = period_start_ms + cls.TAKER_15M_PERIOD_MS
            if require_closed and period_end_ms > now_ms:
                continue
            effective_stamp_ms = min(period_end_ms, now_ms)
            age_ms = max(0, now_ms - effective_stamp_ms)
            valid.append((period_start_ms, period_end_ms, effective_stamp_ms, age_ms, buy, sell))
        if not valid:
            raise ValueError(
                "Không có bucket Taker Ratio 15m đã đóng hợp lệ."
                if require_closed else "Không có bản ghi Taker Ratio hợp lệ."
            )
        period_start_ms, period_end_ms, effective_stamp_ms, age_ms, buy, sell = max(
            valid, key=lambda row: row[0]
        )
        period_status = "CLOSED" if period_end_ms <= now_ms else "IN_PROGRESS"
        period_progress_pct = (
            100.0 if period_status == "CLOSED" else
            min(100.0, max(0.0, (now_ms - period_start_ms) / cls.TAKER_15M_PERIOD_MS * 100.0))
        )
        if age_ms > max_age_ms:
            raise ValueError(
                f"Taker Ratio stale: bucket end age {age_ms / 60000:.1f} phút "
                f"> {max_age_ms / 60000:.0f} phút."
            )
        return {
            "value": buy - sell,
            "timestamp_ms": effective_stamp_ms,
            "period_start_ms": period_start_ms,
            "period_end_ms": period_end_ms,
            "interval_start_ms": period_start_ms,
            "interval_end_ms": period_end_ms,
            "period_start_at": cls._timestamp_iso(period_start_ms),
            "period_end_at": cls._timestamp_iso(period_end_ms),
            "period_status": period_status,
            "period_progress_pct": round(period_progress_pct, 1),
            "age_from_period_end_ms": age_ms,
            "source": "BINANCE FUT",
            "basis": (
                "buyVol - sellVol from /futures/data/takerlongshortRatio; units BTC; "
                "timestamp interpreted as 15m bucket START"
            ),
        }

    @classmethod
    def taker_delta_with_fallback(cls, ratio_rows, futures_1m, now_ms=None):
        """Use a completed fixed 15m ratio bucket; otherwise use the latest 15 closed 1m candles."""
        now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
        ratio_error = None
        try:
            return cls.taker_delta_from_ratio_rows(
                ratio_rows, now_ms=now_ms, require_closed=True
            )
        except Exception as exc:
            ratio_error = f"{type(exc).__name__}: {exc}"
        try:
            fallback = cls.flow_delta_from_klines(
                futures_1m, 15, now_ms, volume_unit="base"
            )
            fallback["source"] = "BINANCE_USDM_FUTURES_1M_KLINE_FALLBACK"
            fallback["fallback_reason"] = ratio_error
            fallback["period_start_ms"] = fallback["interval_start_ms"]
            fallback["period_end_ms"] = fallback["interval_end_ms"]
            fallback["period_start_at"] = cls._timestamp_iso(fallback["interval_start_ms"])
            fallback["period_end_at"] = cls._timestamp_iso(fallback["interval_end_ms"])
            fallback["period_status"] = "CLOSED"
            fallback["period_progress_pct"] = 100.0
            fallback["age_from_period_end_ms"] = max(0, now_ms - fallback["interval_end_ms"])
            fallback["basis"] += (
                " · fallback for Taker Delta because no fresh completed 15m ratio bucket: "
                + ratio_error
            )
            return fallback
        except Exception as fallback_exc:
            raise RuntimeError(
                "Taker Ratio unavailable/stale (" + str(ratio_error)
                + "); 1m Kline fallback failed: "
                + type(fallback_exc).__name__ + ": " + str(fallback_exc)
            ) from fallback_exc

    @classmethod
    def fetch_all(cls, api_key=None):
        started = time.perf_counter()
        jobs, results, errors = {}, {}, []
        with ThreadPoolExecutor(max_workers=10, thread_name_prefix="BinanceMetric") as pool:
            jobs["spot_1m"] = pool.submit(cls._fetch_klines, "SPOT")
            jobs["futures_1m"] = pool.submit(cls._fetch_klines, "FUTURES")
            for period in ("15m", "1h", "4h"):
                jobs["oi_" + period] = pool.submit(
                    cls._get_json, cls.FUTURES_BASES, "/futures/data/openInterestHist",
                    {"symbol": cls.SYMBOL, "period": period, "limit": 2},
                )
            jobs["funding"] = pool.submit(
                cls._get_json, cls.FUTURES_BASES, "/fapi/v1/premiumIndex", {"symbol": cls.SYMBOL}
            )
            jobs["price"] = pool.submit(
                cls._get_json, cls.FUTURES_BASES, "/fapi/v2/ticker/price", {"symbol": cls.SYMBOL}
            )
            jobs["taker_15m"] = pool.submit(
                cls._get_json, cls.FUTURES_BASES, "/futures/data/takerlongshortRatio",
                {"symbol": cls.SYMBOL, "period": "15m", "limit": 2},
            )
            if api_key:
                jobs["top_positions"] = pool.submit(
                    cls._get_json, cls.FUTURES_BASES, "/futures/data/topLongShortPositionRatio",
                    {"symbol": cls.SYMBOL, "period": "1h", "limit": 2}, api_key,
                )
                jobs["top_accounts"] = pool.submit(
                    cls._get_json, cls.FUTURES_BASES, "/futures/data/topLongShortAccountRatio",
                    {"symbol": cls.SYMBOL, "period": "1h", "limit": 2}, api_key,
                )
            else:
                errors.append("Top Trader Positions/Accounts: cần Binance API Key header X-MBX-APIKEY.")
            for name, future in jobs.items():
                try:
                    results[name] = future.result(timeout=20)
                except Exception as exc:
                    results[name] = None
                    errors.append(name + ": " + type(exc).__name__ + ": " + str(exc))

        now_ms = int(time.time() * 1000)
        values = {}

        def set_value(metric_id, data, source):
            if isinstance(data, dict):
                item = dict(data)
                item.setdefault("source", source)
                values[metric_id] = item

        # Resolve Futures Taker's completed 15m bucket first. Every 15m flow metric
        # is then measured over this same exact [start, end) interval.
        try:
            futures_taker = cls.taker_delta_with_fallback(
                results.get("taker_15m"), results.get("futures_1m"), now_ms=now_ms
            )
            values["futures_taker_delta_15m"] = futures_taker
        except Exception as exc:
            futures_taker = None
            values["futures_taker_delta_15m"] = {
                "error": str(exc), "source": "BINANCE FUT",
            }
        common_start_ms = (
            futures_taker.get("interval_start_ms")
            if isinstance(futures_taker, dict) else None
        )
        common_end_ms = (
            futures_taker.get("interval_end_ms")
            if isinstance(futures_taker, dict) else None
        )
        common_window = (
            {"interval_start_ms": common_start_ms, "interval_end_ms": common_end_ms}
            if common_start_ms is not None and common_end_ms is not None else {}
        )

        for market, raw_rows, mapping in (
            ("BINANCE SPOT", results.get("spot_1m"), (
                ("spot_cvd_15m", 15, "base"), ("spot_cvd_1h", 60, "base"),
                ("spot_cvd_4h", 240, "base"), ("spot_taker_delta_15m", 15, "quote"),
            )),
            ("BINANCE FUT", results.get("futures_1m"), (
                ("futures_cvd_15m", 15, "base"), ("futures_cvd_1h", 60, "base"),
            )),
        ):
            for metric_id, bars, unit in mapping:
                try:
                    window_args = common_window if bars == 15 and common_window else {}
                    flow_result = cls.flow_delta_from_klines(
                        raw_rows, bars, now_ms, volume_unit=unit, **window_args
                    )
                    if bars == 15 and common_window:
                        flow_result["basis"] += " · synchronized to Futures Taker 15m bucket"
                    set_value(metric_id, flow_result, market)
                except Exception as exc:
                    values[metric_id] = {"error": str(exc), "source": market}


        for period, metric_id in (
            ("15m", "open_interest_delta_15m"),
            ("1h", "open_interest_delta_1h"),
            ("4h", "open_interest_delta_4h"),
        ):
            try:
                set_value(metric_id, cls._latest_hist_value(results.get("oi_" + period), "sumOpenInterestValue", True),
                          "BINANCE_USDM_FUTURES")
            except Exception as exc:
                values[metric_id] = {"error": str(exc), "source": "BINANCE FUT"}

        try:
            set_value("open_interest_4h",
                      cls._latest_hist_value(results.get("oi_4h"), "sumOpenInterestValue", False),
                      "BINANCE_USDM_FUTURES")
        except Exception as exc:
            values["open_interest_4h"] = {"error": str(exc), "source": "BINANCE FUT"}

        try:
            item = results.get("funding")
            rate = float(item["lastFundingRate"])
            stamp = int(item.get("time") or now_ms)
            if not math.isfinite(rate):
                raise ValueError("Funding không hữu hạn.")
            values["funding_4h"] = {
                "value": rate * 100.0, "timestamp_ms": stamp, "source": "BINANCE FUT",
                "basis": "lastFundingRate * 100 to retain engine percent units",
            }
        except Exception as exc:
            values["funding_4h"] = {"error": str(exc), "source": "BINANCE FUT"}

        try:
            item = results.get("price")
            price = float(item["price"])
            if item.get("symbol") != cls.SYMBOL or not math.isfinite(price) or price <= 0:
                raise ValueError("BTCUSDT ticker price không hợp lệ.")
            values["btc_price"] = {
                "value": price, "timestamp_ms": now_ms, "source": "BINANCE FUT",
                "basis": "GET /fapi/v2/ticker/price · BTCUSDT LAST_PRICE",
            }
        except Exception as exc:
            values["btc_price"] = {"error": str(exc), "source": "BINANCE FUT"}

        for key, metric_id in (
            ("top_positions", "top_trader_1h"),
            ("top_accounts", "top_trader_accounts_1h"),
        ):
            try:
                rows = results.get(key)
                if not isinstance(rows, list) or not rows:
                    raise ValueError("Endpoint Top Trader không trả dữ liệu.")
                latest = max(rows, key=lambda item: int(item.get("timestamp", 0)))
                ratio, stamp = float(latest["longShortRatio"]), int(latest["timestamp"])
                if not math.isfinite(ratio) or ratio <= 0:
                    raise ValueError("Top Trader ratio không hợp lệ.")
                values[metric_id] = {
                    "value": ratio, "timestamp_ms": stamp, "source": "BINANCE FUT",
                    "basis": "Binance Top Trader " +
                             ("Position" if key == "top_positions" else "Account") + " Long/Short Ratio 1h",
                }
            except Exception as exc:
                values[metric_id] = {"error": str(exc), "source": "BINANCE FUT"}

        rows = cls.build_rows(values)
        available = sum(1 for row in rows if row.get("source_status") == "FRESH_CANDIDATE")
        return {
            "status": "READY" if available == len(DEFAULT_INDICATORS) else "PARTIAL",
            "source": "Binance Spot + Binance USD-M Futures REST API",
            "symbol": cls.SYMBOL,
            "started_at_local": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "fetched_at_local": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "available_metrics": available,
            "expected_metrics": len(DEFAULT_INDICATORS),
            "rows": rows,
            "values": values,
            "errors": errors,
            "flow_calculation_note": (
                "CVD là period-flow proxy theo base asset từ nến 1m đã đóng, không phải anchored cumulative CVD của CoinGlass. "
                "Spot Taker Delta dùng quote asset (USDT); Futures Taker Delta dùng buyVol-sellVol (BTC)."
            ),
            "fetch_duration_ms": round((time.perf_counter() - started) * 1000, 1),
        }


class BTCAnalysisEngine:
    """Rule-based BTC analysis for 15 active CoinGlass metrics + 24H/3D/7D Key Levels.

    Separates data quality, directional flow, positioning risk and liquidation targets.
    Scores are rule-confluence rankings, NOT probabilities or trade recommendations.
    It only publishes conditional Entry/SL/TP when closed OHLC, flow confirmation and risk gates pass.
    """
    RULES_VERSION = "2.19.1"
    LIVE_QUOTE_MAX_AGE_SECONDS = 90
    CHART_SNAPSHOT_MAX_AGE_SECONDS = 180
    OPPOSING_PRE_ALERT_OVERLAP_PCT = 0.25
    MAX_METRIC_AGE_MIN = 120  # Fallback only for unknown / legacy metric IDs.
    METRIC_MAX_AGE_MIN = {
        "btc_price": 3,
        "futures_cvd_15m": 30, "spot_cvd_15m": 30,
        "futures_taker_delta_15m": 30, "spot_taker_delta_15m": 30,
        "open_interest_delta_15m": 30,
        "futures_cvd_1h": 90, "spot_cvd_1h": 90,
        "top_trader_1h": 90, "top_trader_accounts_1h": 90,
        "open_interest_delta_1h": 90,
        "spot_cvd_4h": 300, "open_interest_delta_4h": 300,
        "open_interest_4h": 300, "funding_4h": 300,
    }
    MAX_LIQUIDATION_AGE_MIN = 60
    MAX_SAMPLE_SPREAD_MIN = 45  # Applied only to the 24H/3D/7D CoinGlass capture-time spread.
    # Groups with less than a 10% weighted edge are reported as MIXED, not Lean.
    MIXED_DIRECTIONAL_EDGE_PCT = 10.0
    # A liquidity zone must fit entirely inside the same 0.30% band used for
    # cross-range overlap checks. This prevents transitive chaining of distant levels.
    CONFLUENCE_EPS_PCT = 0.30
    ZONE_MAX_GAP_PCT = CONFLUENCE_EPS_PCT
    ZONE_MAX_SPAN_PCT = CONFLUENCE_EPS_PCT
    NEAR_LIQUIDITY_ALERT_PCT = 0.50  # Alert when a major/confluent pool is within 0.5% of BTC.
    NEAR_LIQUIDITY_WATCH_PCT = 1.00  # Keep the next level visible as a watch candidate.
    # One setup remains eligible for four CLOSED 15M candles, including its event candle.
    MAX_REVERSAL_EVENT_LIFETIME_BARS = 4
    NUMERIC_STATUSES = {"PARSED", "PARSED_COLOR", "MULTI_VALUE"}
    DIRECTIONAL_STATUSES = {"PARSED", "PARSED_COLOR"}
    # CoinGlass OI Delta is treated as a per-candle change for each panel.
    # Use UTC candle boundaries (15m / 1h / 4h) and a short opening grace
    # period to distinguish a just-reset zero from a genuine zero mid-candle.
    OI_DELTA_INTERVAL_SECONDS = {
        "open_interest_delta_15m": 15 * 60,
        "open_interest_delta_1h": 60 * 60,
        "open_interest_delta_4h": 4 * 60 * 60,
    }
    OI_DELTA_RESET_GRACE_SECONDS = {
        "open_interest_delta_15m": 90,
        "open_interest_delta_1h": 120,
        "open_interest_delta_4h": 180,
    }

    @staticmethod
    def _coordinate_audit_passed(status, matched_rows, dom_rows, parsed_rows):
        """Accept legacy ROI MATCH and screenshot-free DOM_VALIDATED with exact row parity."""
        try:
            matched_rows, dom_rows, parsed_rows = int(matched_rows), int(dom_rows), int(parsed_rows)
        except (TypeError, ValueError, OverflowError):
            return False
        return (
            str(status or "").upper() in {"MATCH", "DOM_VALIDATED"}
            and dom_rows > 0
            and matched_rows == dom_rows == parsed_rows
        )

    @classmethod
    def _timing_quality_audit(cls, metric_observation_spread_minutes, range_capture_spread_minutes):
        """Metric timestamps span different candle cadences; only range-capture spread gates quality."""
        try:
            metric_spread = (float(metric_observation_spread_minutes)
                             if metric_observation_spread_minutes is not None else None)
        except (TypeError, ValueError, OverflowError):
            metric_spread = None
        try:
            range_spread = (float(range_capture_spread_minutes)
                            if range_capture_spread_minutes is not None else None)
        except (TypeError, ValueError, OverflowError):
            range_spread = None
        return {
            "metric_observation_spread_minutes": round(metric_spread, 1) if metric_spread is not None else None,
            "range_capture_spread_minutes": round(range_spread, 1) if range_spread is not None else None,
            "metric_observation_spread_is_diagnostic": True,
            "warning": bool(range_spread is not None and range_spread > cls.MAX_SAMPLE_SPREAD_MIN),
            "warning_basis": "COINGLASS_RANGE_CAPTURE_SPREAD_ONLY",
        }

    METRIC_NAMES = {
        "btc_price": "BTC Price",
        "futures_cvd_15m": "Futures CVD 15m",
        "spot_cvd_15m": "Spot CVD 15m",
        "futures_taker_delta_15m": "Futures Taker Delta 15m",
        "spot_taker_delta_15m": "Spot Taker Delta 15m",
        "open_interest_delta_15m": "Open Interest Delta 15m",
        "futures_cvd_1h": "Futures CVD 1H",
        "spot_cvd_1h": "Spot CVD 1H",
        "top_trader_1h": "Top Trader L/S Positions 1H",
        "top_trader_accounts_1h": "Top Trader L/S Accounts 1H",
        "open_interest_delta_1h": "Open Interest Delta 1H",
        "spot_cvd_4h": "Spot CVD 4H",
        "open_interest_delta_4h": "Open Interest Delta 4H",
        "open_interest_4h": "Open Interest 4H",
        "funding_4h": "Funding Rate 4H",
    }
    SIGNED_FLOW_IDS = {
        "futures_cvd_15m", "spot_cvd_15m", "futures_taker_delta_15m",
        "spot_taker_delta_15m", "futures_cvd_1h", "spot_cvd_1h", "spot_cvd_4h",
        "open_interest_delta_15m", "open_interest_delta_1h", "open_interest_delta_4h",
    }
    FLOW_WEIGHTS = {
        "spot_cvd_15m": 0.8, "spot_cvd_1h": 1.3, "spot_cvd_4h": 1.7, "spot_taker_delta_15m": 0.9,
        "futures_cvd_15m": 0.8, "futures_cvd_1h": 1.3, "futures_taker_delta_15m": 0.9,
    }

    @staticmethod
    def _timestamp(value):
        if not value:
            return None
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            return dt.astimezone() if dt.tzinfo is None else dt
        except Exception:
            return None

    @classmethod
    def _price_sync_context(cls, price_metric, ohlc_data):
        """Assess capture-time skew without treating normal market movement as a source mismatch.

        CoinGlass Legend's chart is Binance-sourced. The BTC screenshot price may be
        captured 1–2 minutes before the OHLC fetch finishes, so numeric comparison with
        the last *closed* 15m candle is not a valid source-integrity test. Prefer a fresh
        Binance USD-M Futures last-price quote for execution revalidation; otherwise use
        the chart snapshot only while its capture age remains bounded.
        """
        ohlc_data = ohlc_data or {}
        metric = price_metric if isinstance(price_metric, dict) else {}
        snapshot_at = metric.get("captured_at") or ohlc_data.get("chart_price_captured_at")
        snapshot_price = metric.get("value")
        if snapshot_price is None:
            snapshot_price = ohlc_data.get("chart_price_snapshot")
        snapshot_dt = cls._timestamp(snapshot_at)
        fetch_start_dt = cls._timestamp(ohlc_data.get("fetch_started_at_local"))
        fetch_end_dt = cls._timestamp(ohlc_data.get("fetched_at_local"))
        now_dt = datetime.now().astimezone()
        snapshot_age = ((now_dt - snapshot_dt).total_seconds() if snapshot_dt else None)
        snapshot_skew = (abs((fetch_start_dt - snapshot_dt).total_seconds())
                         if fetch_start_dt and snapshot_dt else None)

        quote = ohlc_data.get("latest_price") or {}
        quote_price = quote.get("price") if quote.get("status") == "READY" else None
        try:
            quote_price = float(quote_price) if quote_price is not None else None
        except (TypeError, ValueError, OverflowError):
            quote_price = None
        quote_stamp_ms = quote.get("fetched_at_ms")
        quote_age = None
        if quote_stamp_ms is not None:
            try:
                quote_age = time.time() - (float(quote_stamp_ms) / 1000.0)
            except (TypeError, ValueError, OverflowError):
                quote_age = None
        quote_fresh = bool(
            quote.get("status") == "READY" and quote.get("symbol") == "BTCUSDT"
            and quote.get("market") == "BINANCE_USDM_FUTURES"
            and quote.get("price_type") == "LAST_PRICE"
            and quote_price is not None and math.isfinite(quote_price) and quote_price > 0
            and quote_age is not None and -5 <= quote_age <= cls.LIVE_QUOTE_MAX_AGE_SECONDS
        )
        snapshot_fresh = bool(
            snapshot_price is not None and snapshot_dt is not None
            and -5 <= snapshot_age <= cls.CHART_SNAPSHOT_MAX_AGE_SECONDS
        )
        live_quote_valid = bool(quote_fresh)
        if quote_fresh:
            execution_price = float(quote_price)
            execution_source = "BINANCE_USDM_FUTURES_LAST_PRICE"
            execution_age = max(0.0, float(quote_age))
            execution_valid = True
            execution_reference_status = "LIVE_TICKER_FRESH"
        elif snapshot_fresh:
            execution_price = float(snapshot_price)
            execution_source = "BINANCE_CHART_CAPTURE"
            execution_age = max(0.0, float(snapshot_age))
            execution_valid = True
            execution_reference_status = "CHART_SNAPSHOT_FALLBACK"
        else:
            execution_price = None
            execution_source = None
            execution_age = None
            execution_valid = False
            execution_reference_status = "UNAVAILABLE"

        last_15m_close = None
        try:
            last_15m_candles = ((ohlc_data.get("timeframes") or {}).get("15m") or {}).get("candles") or []
            if last_15m_candles:
                last_15m_close = float(last_15m_candles[-1].get("close"))
        except (TypeError, ValueError, OverflowError, AttributeError):
            last_15m_close = None
        live_vs_last_close_pct = None
        if execution_price is not None and last_15m_close is not None and last_15m_close > 0:
            live_vs_last_close_pct = (execution_price - last_15m_close) / last_15m_close * 100.0
        snapshot_to_quote_pct = None
        try:
            if execution_price is not None and snapshot_price is not None and float(snapshot_price) > 0:
                snapshot_to_quote_pct = (execution_price - float(snapshot_price)) / float(snapshot_price) * 100.0
        except (TypeError, ValueError, OverflowError):
            snapshot_to_quote_pct = None

        if not snapshot_fresh and not quote_fresh:
            sync_status = "STALE_SNAPSHOT"
        elif not snapshot_fresh and quote_fresh:
            sync_status = "STALE_SNAPSHOT_REVALIDATED"
        elif snapshot_skew is None:
            sync_status = "TIME_UNKNOWN"
        elif snapshot_skew <= 30:
            sync_status = "SYNCHRONIZED"
        elif snapshot_skew <= 180:
            sync_status = "TIME_SKEW_ACCEPTED"
        elif quote_fresh:
            sync_status = "STALE_SNAPSHOT_REVALIDATED"
        else:
            sync_status = "STALE_SNAPSHOT"
        if quote_fresh:
            quote_status = "FRESH"
        elif quote.get("status") == "READY" and quote_age is not None:
            quote_status = "STALE"
        else:
            quote_status = str(quote.get("status") or "UNAVAILABLE")

        return {
            "status": sync_status,
            "chart_price_captured_at": snapshot_dt.isoformat(timespec="milliseconds") if snapshot_dt else None,
            "ohlc_fetch_started_at": fetch_start_dt.isoformat(timespec="milliseconds") if fetch_start_dt else None,
            "ohlc_fetch_completed_at": fetch_end_dt.isoformat(timespec="milliseconds") if fetch_end_dt else None,
            "capture_to_ohlc_skew_seconds": round(snapshot_skew, 1) if snapshot_skew is not None else None,
            "chart_snapshot_age_seconds": round(snapshot_age, 1) if snapshot_age is not None else None,
            "latest_quote_age_seconds": round(quote_age, 1) if quote_age is not None else None,
            "latest_quote_status": quote_status,
            "latest_quote_price": float(quote_price) if quote_fresh else None,
            "latest_quote_request_latency_ms": quote.get("request_latency_ms"),
            "last_closed_15m_close": last_15m_close,
            "live_vs_last_closed_15m_pct": round(live_vs_last_close_pct, 3) if live_vs_last_close_pct is not None else None,
            "snapshot_to_execution_quote_pct": round(snapshot_to_quote_pct, 3) if snapshot_to_quote_pct is not None else None,
            "execution_price": execution_price,
            "execution_price_source": execution_source,
            "execution_price_age_seconds": round(execution_age, 1) if execution_age is not None else None,
            "execution_price_valid": execution_valid,
            "live_quote_valid": live_quote_valid,
            "execution_reference_status": execution_reference_status,
            "execution_reference_is_live": live_quote_valid,
            "entry_revalidation_required": not live_quote_valid,
            "comparison_policy": "OHLC sync chỉ xác thực timestamp/cùng market. Chart snapshot fallback chỉ dùng tham chiếu; ENTRY_READY cần Binance USD-M Futures Last Price ticker còn fresh.",
        }

    @staticmethod
    def _num_tokens(raw):
        text = str(raw or "").replace("−", "-").replace("－", "-").replace("–", "-").replace("—", "-").replace("﹣", "-").replace("＋", "+")
        if not text or re.search(r"OCR\s*(?:ERROR|không|khong)|không đọc được|khong doc duoc", text, re.I):
            return []
        text = re.sub(r"\b(?:15\s*m|1\s*h|4\s*h|LIVE)\b", " ", text, flags=re.I)
        pattern = re.compile(r"(?<![A-Za-z0-9])([+\-]?)\s*((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*([KMBkmb]?)\s*(%)?")
        tokens = []
        for m in pattern.finditer(text):
            try:
                base = float(m.group(2).replace(",", ""))
            except Exception:
                continue
            suffix = (m.group(3) or "").upper()
            number = base * {"": 1.0, "K": 1e3, "M": 1e6, "B": 1e9}.get(suffix, 1.0)
            if m.group(1) == "-":
                number = -number
            tokens.append({"number": number, "base": base, "suffix": suffix,
                           "sign": m.group(1) or "", "percent": bool(m.group(4)),
                           "display": m.group(0).strip()})
        return tokens

    @classmethod
    def _is_suspicious_oi_delta_integer(cls, metric_id, raw):
        """Reject unformatted long OI Delta integers that may have lost sign/decimal OCR glyphs.

        Example: a source badge showing -100.01 can be misread as 10001 when the
        tiny minus and decimal point disappear. Without explicit grouping,
        decimal, or K/M/B suffix, a 5+ digit bare integer is held for review
        instead of being assigned a potentially false positive/negative direction.
        """
        if not str(metric_id or "").startswith("open_interest_delta_"):
            return False
        tokens = cls._num_tokens(raw)
        if len(tokens) != 1:
            return False
        token = tokens[0]
        display = str(token.get("display") or "")
        if token.get("suffix") or token.get("percent"):
            return False
        if "." in display or "," in display:
            return False
        digits = re.sub(r"\D", "", display)
        return len(digits) >= 5

    @classmethod
    def _single_number(cls, raw):
        tokens = cls._num_tokens(raw)
        if len(tokens) != 1:
            return None, "AMBIGUOUS" if tokens else "UNREADABLE"
        return tokens[0], "PARSED"

    @classmethod
    def _validated_btc_price_candidate(cls, raw):
        """Accept exactly one plausible BTC spot-price token from a labelled DOM candidate."""
        tokens = [t for t in cls._num_tokens(raw) if not t.get("percent") and 1000 <= t["number"] <= 10_000_000]
        if len(tokens) != 1:
            return None
        return tokens[0]["display"]

    @classmethod
    def _direction_from_signed_value(cls, raw):
        token, status = cls._single_number(raw)
        if token is None:
            return None, status, None
        number = token["number"]
        if number == 0:
            return "NEUTRAL", "PARSED", token
        # Project rule: a visible minus means negative; no minus means positive.
        return ("BEARISH" if number < 0 else "BULLISH"), "PARSED", token

    @classmethod
    def _parse_metric_base(cls, row):
        metric_id = row.get("id", "")
        raw = str(row.get("indicator_value") or row.get("last_test_value") or "").strip()
        stamp = cls._timestamp(row.get("last_test_at") or row.get("preview_captured_at"))
        age = max(0.0, (datetime.now().astimezone() - stamp.astimezone()).total_seconds() / 60.0) if stamp else None
        max_age_minutes = int(cls.METRIC_MAX_AGE_MIN.get(metric_id, cls.MAX_METRIC_AGE_MIN))
        stale = age is not None and age > max_age_minutes
        parsed = {
            "id": metric_id, "name": cls.METRIC_NAMES.get(metric_id, row.get("name", metric_id)),
            "raw": raw, "captured_at": row.get("last_test_at") or row.get("preview_captured_at"),
            "age_minutes": round(age, 1) if age is not None else None,
            "max_age_minutes": max_age_minutes,
            "freshness": "STALE" if stale else ("FRESH" if age is not None else "AGE_UNKNOWN"),
            "value": None, "direction": None, "status": "MISSING", "interpretation": "Chưa có dữ liệu.",
            "period_status": row.get("period_status"),
            "period_start_at": row.get("period_start_at"),
            "period_end_at": row.get("period_end_at"),
            "period_progress_pct": row.get("period_progress_pct"),
            "age_from_period_end_ms": row.get("age_from_period_end_ms"),
        }
        if not raw or raw.lower().startswith(("chưa test", "ocr error", "ocr không", "ocr khong")):
            return parsed
        if stale:
            parsed["status"] = "STALE"
            parsed["interpretation"] = (
                f"Dữ liệu cũ {age:.0f} phút, vượt ngưỡng {max_age_minutes} phút của timeframe; "
                "chỉ lưu tham khảo, không dùng cho bias / Entry hiện tại."
            )
            return parsed

        # Fail closed on likely OI Delta OCR punctuation loss, e.g. -100.01 -> 10001.
        # Do not convert an unformatted long integer into a directional signal.
        if cls._is_suspicious_oi_delta_integer(metric_id, raw):
            parsed["status"] = "OCR_SUSPECT"
            parsed["interpretation"] = (
                "OI Delta có số nguyên dài không có dấu thập phân/dấu phân tách; "
                "có nguy cơ OCR làm mất dấu âm hoặc dấu chấm (ví dụ -100.01 bị đọc thành 10001). "
                "Tạm loại khỏi phân tích; cần kiểm tra lại ảnh ROI."
            )
            return parsed

        # Numeric-only dual-color format remains visible but is not assigned a direction
        # because the app cannot infer which of the two values is semantically primary.
        if ";" in raw:
            pair = cls._num_tokens(raw)
            if len(pair) == 2:
                parsed.update(status="MULTI_VALUE", color_values={
                    "first": {"value": pair[0]["number"], "display": pair[0]["display"]},
                    "second": {"value": pair[1]["number"], "display": pair[1]["display"]},
                }, interpretation="Đọc được hai giá trị số; giữ riêng, không tự chọn một giá trị để suy ra hướng.")
                return parsed

        color_match = re.search(r"(?:COLOR_BOXES\[)?(?:Ô\s*)?CAM\s*[:=]\s*([^|\]]+)\s*\|\s*(?:Ô\s*)?XANH\s*[:=]\s*([^\]]+)\]?", raw, re.I)
        if color_match:
            orange = cls._num_tokens(color_match.group(1))
            green = cls._num_tokens(color_match.group(2))
            vals = {"orange": ({"value": orange[0]["number"], "display": orange[0]["display"]} if len(orange) == 1 else None),
                    "green": ({"value": green[0]["number"], "display": green[0]["display"]} if len(green) == 1 else None)}
            good = [v for v in vals.values() if v is not None]
            if len(good) == 1:
                chosen = good[0]
                parsed.update(status="PARSED_COLOR", value=chosen["value"], display=chosen["display"],
                              color_values=vals, interpretation="Một giá trị màu đọc được; dùng đúng số đã nhận diện.")
                if metric_id in cls.SIGNED_FLOW_IDS:
                    direction, _, _ = cls._direction_from_signed_value(chosen["display"])
                    if metric_id.startswith("open_interest_delta_"):
                        direction = "EXPANDING" if chosen["value"] > 0 else ("CONTRACTING" if chosen["value"] < 0 else "FLAT")
                        parsed["interpretation"] = "OI Delta dương: OI mở rộng; cần đối chiếu với CVD/Taker." if chosen["value"] > 0 else ("OI Delta âm: OI co lại/đóng vị thế, không tự xác nhận xu hướng." if chosen["value"] < 0 else "OI Delta bằng 0.")
                    elif metric_id == "order_book_depth_delta_1h":
                        parsed["interpretation"] = (
                            "Depth Delta dương: Bid depth lớn hơn Ask depth; thanh khoản chờ nghiêng Bid, không phải taker buy."
                            if chosen["value"] > 0 else "Depth Delta âm: Ask depth lớn hơn Bid depth; thanh khoản chờ nghiêng Ask, không phải taker sell."
                            if chosen["value"] < 0 else "Depth Delta bằng 0."
                        )
                    elif metric_id in ("spot_bid_ask_delta_1h", "futures_bid_ask_delta_1h"):
                        market = "Spot" if metric_id.startswith("spot_") else "Futures"
                        parsed["interpretation"] = (
                            f"{market} Bid/Ask Delta dương: taker buy chiếm ưu thế trong kỳ 1H."
                            if direction == "BULLISH" else f"{market} Bid/Ask Delta âm: taker sell chiếm ưu thế trong kỳ 1H."
                        )
                    parsed["direction"] = direction
                elif metric_id == "order_book_depth_ratio_1h":
                    ratio = chosen["value"]
                    if ratio < -1.0001 or ratio > 1.0001:
                        parsed.update(status="OUT_OF_RANGE", value=None, direction=None,
                                      interpretation="Depth Ratio nằm ngoài [-1,+1]; không dùng làm xác nhận.")
                    else:
                        tilt = "LEAN_BULLISH" if ratio >= 0.10 else ("LEAN_BEARISH" if ratio <= -0.10 else "BALANCED")
                        direction = "BULLISH" if ratio >= 0.20 else ("BEARISH" if ratio <= -0.20 else "BALANCED")
                        parsed.update(direction=direction, depth_tilt=tilt,
                                      interpretation=f"Depth Ratio {ratio:+.4f}: {tilt.lower().replace('_',' ')}; thang chuẩn hóa Bid/Ask, chỉ là thanh khoản chờ.")
                elif metric_id in ("top_trader_1h", "top_trader_accounts_1h"):
                    parsed["direction"] = "LONG_BIAS" if chosen["value"] > 1 else ("SHORT_BIAS" if chosen["value"] < 1 else "BALANCED")
                elif metric_id == "funding_4h":
                    value = chosen["value"]
                    level = "NEUTRAL"
                    if value >= 0.03: level = "EXTREME_POSITIVE"
                    elif value >= 0.01: level = "ELEVATED_POSITIVE"
                    elif value > 0: level = "MILD_POSITIVE"
                    elif value <= -0.03: level = "EXTREME_NEGATIVE"
                    elif value <= -0.01: level = "ELEVATED_NEGATIVE"
                    elif value < 0: level = "MILD_NEGATIVE"
                    parsed.update(direction="POSITIVE" if value > 0 else ("NEGATIVE" if value < 0 else "NEUTRAL"),
                                  funding_level=level,
                                  interpretation=f"Funding {level.lower().replace('_', ' ')}; chỉ là bối cảnh lệch phí/crowding, không dùng làm hướng độc lập.")
            elif len(good) == 2:
                parsed.update(status="MULTI_VALUE", color_values=vals,
                              interpretation="Đọc được hai giá trị màu; giữ riêng, không tự gộp.")
            else:
                parsed.update(status="COLOR_VALUE_UNREADABLE", color_values=vals,
                              interpretation="Không đọc được số trong ROI; không suy đoán.")
            return parsed

        if metric_id in cls.SIGNED_FLOW_IDS:
            direction, status, token = cls._direction_from_signed_value(raw)
            parsed["status"] = status
            if token:
                parsed["value"] = token["number"]
                parsed["display"] = token["display"]
            parsed["direction"] = direction
            if metric_id.startswith("open_interest_delta_"):
                if token and token["number"] > 0:
                    parsed.update(direction="EXPANDING", interpretation="OI đang tăng: vị thế mở rộng; phải ghép với flow để biết bên chủ động.")
                elif token and token["number"] < 0:
                    parsed.update(direction="CONTRACTING", interpretation="OI đang giảm: đóng vị thế/deleveraging; không xem là xác nhận xu hướng mới.")
                elif token:
                    parsed.update(direction="FLAT", interpretation="OI Delta bằng 0: chưa thấy mở rộng/thu hẹp rõ.")
            elif metric_id == "order_book_depth_delta_1h":
                parsed["interpretation"] = (
                    "Depth Delta dương: Bid depth lớn hơn Ask depth trong vùng đo; đây là thanh khoản chờ, không phải lệnh mua đã khớp."
                    if token and token["number"] > 0 else
                    "Depth Delta âm: Ask depth lớn hơn Bid depth trong vùng đo; đây là thanh khoản chờ, không phải lệnh bán đã khớp."
                    if token and token["number"] < 0 else
                    "Depth Delta bằng 0 hoặc chưa đọc được hướng."
                )
            elif metric_id in ("spot_bid_ask_delta_1h", "futures_bid_ask_delta_1h"):
                market = "Spot" if metric_id.startswith("spot_") else "Futures"
                parsed["interpretation"] = (
                    f"{market} Bid/Ask Delta dương: taker buy chiếm ưu thế trong kỳ 1H."
                    if direction == "BULLISH" else
                    f"{market} Bid/Ask Delta âm: taker sell chiếm ưu thế trong kỳ 1H."
                    if direction == "BEARISH" else f"{market} Bid/Ask Delta trung tính."
                )
            elif direction == "BULLISH":
                parsed["interpretation"] = "Giá trị dương: lực mua chủ động chiếm ưu thế trong chỉ báo này."
            elif direction == "BEARISH":
                parsed["interpretation"] = "Giá trị âm: lực bán chủ động chiếm ưu thế trong chỉ báo này."
            else:
                parsed["interpretation"] = "Giá trị bằng 0 hoặc chưa đọc được hướng."
            return parsed

        if metric_id in ("top_trader_1h", "top_trader_accounts_1h"):
            token, status = cls._single_number(raw)
            parsed["status"] = status
            if token:
                ratio = token["number"]
                parsed.update(value=ratio, display=token["display"])
                if ratio > 1.0:
                    parsed.update(direction="LONG_BIAS", interpretation=f"L/S {ratio:.3g} > 1: nhóm này nghiêng Long; tỷ lệ cao cũng có thể là rủi ro crowded Long.")
                elif ratio < 1.0:
                    parsed.update(direction="SHORT_BIAS", interpretation=f"L/S {ratio:.3g} < 1: nhóm này nghiêng Short; tỷ lệ thấp cũng có thể là rủi ro crowded Short.")
                else:
                    parsed.update(direction="BALANCED", interpretation="Long/Short cân bằng quanh 1.")
            return parsed

        if metric_id == "funding_4h":
            token, status = cls._single_number(raw)
            parsed["status"] = status
            if token:
                value = token["number"]
                level = "NEUTRAL"
                if value >= 0.03: level = "EXTREME_POSITIVE"
                elif value >= 0.01: level = "ELEVATED_POSITIVE"
                elif value > 0: level = "MILD_POSITIVE"
                elif value <= -0.03: level = "EXTREME_NEGATIVE"
                elif value <= -0.01: level = "ELEVATED_NEGATIVE"
                elif value < 0: level = "MILD_NEGATIVE"
                parsed.update(value=value, display=token["display"], direction="POSITIVE" if value > 0 else ("NEGATIVE" if value < 0 else "NEUTRAL"),
                              funding_level=level,
                              interpretation=f"Funding {level.lower().replace('_', ' ')}; đo lệch phí/crowding, không dùng làm hướng độc lập.")
            return parsed

        if metric_id == "order_book_depth_ratio_1h":
            token, status = cls._single_number(raw)
            parsed["status"] = status
            if token:
                ratio = token["number"]
                if ratio < -1.0001 or ratio > 1.0001:
                    parsed.update(status="OUT_OF_RANGE", interpretation="Depth Ratio nằm ngoài [-1,+1]; kiểm tra lại OCR hoặc đơn vị, không dùng làm xác nhận.")
                    return parsed
                # CoinGlass ratio is normalized (Bid - Ask) / (Bid + Ask).
                # A modest +/-10% tilt is only a lean; +/-20% is treated as a clearer imbalance.
                tilt = "LEAN_BULLISH" if ratio >= 0.10 else ("LEAN_BEARISH" if ratio <= -0.10 else "BALANCED")
                direction = "BULLISH" if ratio >= 0.20 else ("BEARISH" if ratio <= -0.20 else "BALANCED")
                parsed.update(value=ratio, display=token["display"], direction=direction, depth_tilt=tilt,
                              interpretation=(
                                  f"Depth Ratio {ratio:+.4f}: Bid depth nghiêng rõ hơn Ask (>{0.20:.2f}); xác nhận thụ động, không phải taker flow."
                                  if direction == "BULLISH" else
                                  f"Depth Ratio {ratio:+.4f}: Ask depth nghiêng rõ hơn Bid (<{-0.20:.2f}); xác nhận thụ động, không phải taker flow."
                                  if direction == "BEARISH" else
                                  f"Depth Ratio {ratio:+.4f}: {tilt.lower().replace('_',' ')}; chưa đủ ngưỡng mất cân bằng mạnh để xác nhận hướng."
                              ))
            return parsed

        if metric_id == "order_book_depth_4h":
            text = raw.replace(",", "")
            bid = re.search(r"\b(?:bid|bids|buy|buy\s*wall)\b[^0-9+\-]{0,16}([+\-]?\s*\d+(?:\.\d+)?\s*[KMBkmb]?)", text, re.I)
            ask = re.search(r"\b(?:ask|asks|sell|sell\s*wall)\b[^0-9+\-]{0,16}([+\-]?\s*\d+(?:\.\d+)?\s*[KMBkmb]?)", text, re.I)
            if bid and ask:
                bt, at = cls._num_tokens(bid.group(1)), cls._num_tokens(ask.group(1))
                if bt and at and bt[0]["number"] >= 0 and at[0]["number"] > 0:
                    ratio = bt[0]["number"] / at[0]["number"]
                    direction = "BULLISH" if ratio >= 1.05 else ("BEARISH" if ratio <= 0.95 else "BALANCED")
                    parsed.update(status="PARSED", value=ratio, bid_value=bt[0]["number"], ask_value=at[0]["number"],
                                  display=f"Bid {bt[0]['display']} / Ask {at[0]['display']}", direction=direction,
                                  interpretation=f"Bid/Ask={ratio:.3f}; {direction.lower()} depth tương đối. Chỉ là snapshot orderbook.")
                    return parsed
            tokens = cls._num_tokens(raw)
            if tokens:
                # A one-number or unlabeled multi-number depth read is valid raw context,
                # but it is NOT a Bid/Ask split and must never be treated as a ratio.
                parsed.update(
                    status="RAW_ONLY",
                    raw_value=tokens[0]["number"] if len(tokens) == 1 else None,
                    raw_values=[token["number"] for token in tokens],
                    display=raw,
                    interpretation=(
                        "Đọc được Order Book Depth thô nhưng chưa tách chắc chắn Bid/Ask. "
                        "Giữ để theo dõi thay đổi giữa các snapshot; không suy ra hướng, "
                        "không đưa vào Directional Score hoặc Entry Confirmation."
                    ),
                )
            else:
                parsed.update(status="UNREADABLE", interpretation="Không đọc được Order Book Depth.")
            return parsed

        token, status = cls._single_number(raw)
        parsed["status"] = status
        if token:
            parsed.update(value=token["number"], display=token["display"])
            if metric_id == "btc_price":
                parsed["interpretation"] = "Giá BTC tham chiếu tại thời điểm capture."
            elif metric_id == "open_interest_4h":
                parsed["interpretation"] = "OI tuyệt đối 4H; cần so với snapshot trước mới biết tăng/giảm."
        return parsed

    @classmethod
    def _parse_metric(cls, row):
        """Parse a metric and annotate OI Delta with its own timeframe cycle.

        A zero immediately after a timeframe boundary is a bar reset, not a
        neutral/flat OI reading. It remains a valid numeric capture for data
        completeness, but is withheld from OI context interpretation until it
        starts accumulating.
        """
        parsed = cls._parse_metric_base(row)
        metric_id = parsed.get("id")
        interval = cls.OI_DELTA_INTERVAL_SECONDS.get(metric_id)
        if interval is None:
            return parsed

        stamp = cls._timestamp(parsed.get("captured_at"))
        parsed["oi_delta_timeframe"] = {
            "open_interest_delta_15m": "15m",
            "open_interest_delta_1h": "1h",
            "open_interest_delta_4h": "4h",
        }.get(metric_id)
        if stamp is None:
            parsed["oi_delta_cycle_state"] = "TIME_UNKNOWN"
            parsed["oi_delta_bar_elapsed_seconds"] = None
            parsed["oi_delta_bar_open_utc"] = None
            return parsed

        stamp_utc = stamp.astimezone(timezone.utc)
        epoch = stamp_utc.timestamp()
        bar_open_epoch = int(epoch // interval) * interval
        elapsed = max(0.0, epoch - bar_open_epoch)
        bar_open = datetime.fromtimestamp(bar_open_epoch, tz=timezone.utc)
        grace = cls.OI_DELTA_RESET_GRACE_SECONDS[metric_id]
        parsed["oi_delta_bar_open_utc"] = bar_open.isoformat(timespec="seconds")
        parsed["oi_delta_bar_elapsed_seconds"] = round(elapsed, 1)
        parsed["oi_delta_reset_grace_seconds"] = grace

        value = parsed.get("value")
        numeric_ok = (parsed.get("status") in cls.DIRECTIONAL_STATUSES
                      and value is not None and parsed.get("freshness") == "FRESH")
        in_opening_window = elapsed <= grace
        if not numeric_ok:
            parsed["oi_delta_cycle_state"] = "WAIT_DATA"
            return parsed

        is_zero = abs(float(value)) <= 1e-12
        if in_opening_window and is_zero:
            parsed["oi_delta_cycle_state"] = "RESET_ZERO"
            parsed["direction"] = None
            parsed["interpretation"] = (
                f"OI Delta {parsed['oi_delta_timeframe']} vừa sang chu kỳ nến mới và đang ở 0; "
                "đánh dấu RESET_INITIALIZING, không xem là OI trung tính hoặc tín hiệu đảo chiều."
            )
        elif in_opening_window:
            parsed["oi_delta_cycle_state"] = "NEW_BAR_ACTIVE"
            parsed["interpretation"] = (parsed.get("interpretation", "") +
                f" · Nến {parsed['oi_delta_timeframe']} mới ({elapsed:.0f}s từ lúc mở).")
        elif is_zero:
            parsed["oi_delta_cycle_state"] = "ZERO_NO_CHANGE"
            parsed["direction"] = "FLAT"
            parsed["interpretation"] = (
                f"OI Delta {parsed['oi_delta_timeframe']} bằng 0 ngoài cửa sổ reset; "
                "không thấy thay đổi ròng trong chu kỳ hiện tại."
            )
        else:
            parsed["oi_delta_cycle_state"] = "IN_BAR_ACTIVE"
        return parsed

    @classmethod
    def check_indicator(cls, row):
        """Return PASS/CHECK for one captured indicator before any directional analysis.

        This gate is intentionally conservative: it validates freshness, unambiguous
        parsing, and a few metric-specific mathematical bounds. It does not impose
        arbitrary magnitude limits on volatile CVD/Taker/OI values.
        """
        metric_id = str(row.get("id", ""))
        parsed = cls._parse_metric(row)
        status = parsed.get("status", "MISSING")
        name = parsed.get("name", cls.METRIC_NAMES.get(metric_id, metric_id))
        raw = str(row.get("indicator_value") or row.get("last_test_value") or "").strip()

        if parsed.get("freshness") != "FRESH":
            freshness = parsed.get("freshness", "AGE_UNKNOWN")
            if freshness == "STALE":
                age = parsed.get("age_minutes")
                return {"status": "CHECK", "reason": f"Dữ liệu cũ ({age:.0f} phút)" if age is not None else "Dữ liệu cũ", "parsed": parsed}
            return {"status": "CHECK", "reason": "Thiếu thời điểm capture để xác minh độ mới", "parsed": parsed}

        # Depth 4H is intentionally allowed as raw context when it is numeric,
        # even if CoinGlass did not expose a trustworthy Bid/Ask split.
        if metric_id == "order_book_depth_4h" and status == "RAW_ONLY":
            if cls._num_tokens(raw):
                return {"status": "PASS", "reason": "RAW_ONLY hợp lệ · không dùng làm tín hiệu hướng", "parsed": parsed}
            return {"status": "CHECK", "reason": "Order Book Depth 4H không có token số", "parsed": parsed}

        if status == "MULTI_VALUE":
            return {"status": "CHECK", "reason": "Có nhiều giá trị OCR cùng lúc · chưa xác định được số chính", "parsed": parsed}
        if status == "OUT_OF_RANGE":
            return {"status": "CHECK", "reason": parsed.get("interpretation") or "Giá trị ngoài miền hợp lệ", "parsed": parsed}
        if status not in ("PARSED", "PARSED_COLOR") or parsed.get("value") is None:
            return {"status": "CHECK", "reason": f"Không xác minh được số duy nhất ({status})", "parsed": parsed}

        value = float(parsed["value"])
        if not math.isfinite(value):
            return {"status": "CHECK", "reason": "Giá trị không hữu hạn", "parsed": parsed}
        if metric_id == "btc_price" and not (1000 <= value <= 10_000_000):
            return {"status": "CHECK", "reason": "BTC Price ngoài miền hợp lý 1,000–10,000,000", "parsed": parsed}
        if metric_id in ("top_trader_1h", "top_trader_accounts_1h") and value <= 0:
            return {"status": "CHECK", "reason": "Tỷ lệ Long/Short phải lớn hơn 0", "parsed": parsed}
        if metric_id == "order_book_depth_ratio_1h" and not (-1.0001 <= value <= 1.0001):
            return {"status": "CHECK", "reason": "Depth Ratio ngoài miền chuẩn [-1,+1]", "parsed": parsed}
        if metric_id == "open_interest_4h" and value <= 0:
            return {"status": "CHECK", "reason": "Open Interest phải lớn hơn 0", "parsed": parsed}
        if parsed.get("oi_delta_cycle_state") == "RESET_ZERO":
            tf = parsed.get("oi_delta_timeframe", "?")
            return {"status": "PASS", "reason": f"OI Delta {tf} vừa reset theo nến mới · giữ dữ liệu nhưng không diễn giải số 0", "parsed": parsed}
        return {"status": "PASS", "reason": "Đọc được một giá trị số và dữ liệu còn mới", "parsed": parsed}

    @classmethod
    def cross_metric_check_issues(cls, rows):
        """Check legacy raw Order Book/Depth Delta duplication only.

        OI Delta values are not cross-compared because their 15m/1h/4h candle
        cycles reset independently; equal readings alone are not a QC failure.
        """
        by_id = {row.get("id"): row for row in rows}
        issues = {}

        # Legacy retired-panel check retained for older configs/capture rows.
        raw_row = by_id.get("order_book_depth_4h")
        delta_row = by_id.get("order_book_depth_delta_1h")
        if raw_row and delta_row:
            raw_parsed = cls._parse_metric(raw_row)
            delta_parsed = cls._parse_metric(delta_row)
            raw_value = raw_parsed.get("raw_value") if raw_parsed.get("status") == "RAW_ONLY" else None
            delta_value = delta_parsed.get("value") if delta_parsed.get("status") in cls.DIRECTIONAL_STATUSES else None
            if (raw_value is not None and delta_value is not None
                    and raw_parsed.get("freshness") == "FRESH"
                    and delta_parsed.get("freshness") == "FRESH"):
                tolerance = max(1e-8, abs(float(delta_value)) * 1e-9)
                if abs(float(raw_value) - float(delta_value)) <= tolerance:
                    issues["order_book_depth_4h"] = (
                        f"DUPLICATE_VALUE_CHECK: RAW_ONLY trùng chính xác Order Book Depth Delta 1H "
                        f"({float(raw_value):g}); kiểm tra lại ROI/DOM của hai panel."
                    )

        # Do NOT flag identical numeric values across OI Delta 15m/1h/4h as a
        # duplicate: each panel resets on its own candle boundary, and equal
        # snapshots alone do not prove that the ROI/DOM mapping is wrong.
        return issues

    @classmethod
    def check_indicators(cls, rows):
        """Run per-row and cross-row CHECK gates; returns checks keyed by metric id."""
        checks = {row.get("id"): cls.check_indicator(row) for row in rows}
        for metric_id, reason in cls.cross_metric_check_issues(rows).items():
            base = checks.get(metric_id, {"parsed": None})
            checks[metric_id] = {"status": "CHECK", "reason": reason, "parsed": base.get("parsed")}
        return checks

    @classmethod
    def _group_flow(cls, metric_rows):
        valid = []
        expected_weight = sum(cls.FLOW_WEIGHTS.get(x.get("id"), 1.0) for x in metric_rows)
        bulls = bears = neutrals = 0
        bull_weight = bear_weight = neutral_weight = 0.0
        for item in metric_rows:
            weight = cls.FLOW_WEIGHTS.get(item.get("id"), 1.0)
            ok = item.get("status") in cls.DIRECTIONAL_STATUSES and item.get("freshness") == "FRESH"
            direction = item.get("direction") if ok else None
            if direction not in ("BULLISH", "BEARISH", "NEUTRAL"):
                continue
            valid.append(item)
            if direction == "BULLISH": bulls += 1; bull_weight += weight
            elif direction == "BEARISH": bears += 1; bear_weight += weight
            else: neutrals += 1; neutral_weight += weight
        active_weight = bull_weight + bear_weight
        directional_ratio = abs(bull_weight - bear_weight) / active_weight if active_weight else 0.0
        coverage = sum(cls.FLOW_WEIGHTS.get(x.get("id"), 1.0) for x in valid) / expected_weight if expected_weight else 0.0
        bullish_share = (100.0 * bull_weight / active_weight) if active_weight else None
        bearish_share = (100.0 * bear_weight / active_weight) if active_weight else None
        if active_weight == 0:
            state = "NEUTRAL" if neutrals and len(valid) == len(metric_rows) else "UNKNOWN"
        elif directional_ratio * 100.0 < cls.MIXED_DIRECTIONAL_EDGE_PCT:
            # A tiny weighted edge is not enough to label the group Lean Bull/Bear.
            state = "MIXED"
        elif bull_weight > bear_weight:
            state = "BULLISH" if directional_ratio >= 0.60 and len(valid) >= 2 else "LEAN_BULLISH"
        elif bear_weight > bull_weight:
            state = "BEARISH" if directional_ratio >= 0.60 and len(valid) >= 2 else "LEAN_BEARISH"
        else:
            state = "MIXED"
        direction = "BULLISH" if state in ("BULLISH", "LEAN_BULLISH") else ("BEARISH" if state in ("BEARISH", "LEAN_BEARISH") else None)
        return {
            "state": state, "direction": direction,
            "bullish_count": bulls, "bearish_count": bears, "neutral_count": neutrals,
            "bullish_weight": round(bull_weight, 2), "bearish_weight": round(bear_weight, 2),
            "bullish_weight_share_pct": round(bullish_share, 1) if bullish_share is not None else None,
            "bearish_weight_share_pct": round(bearish_share, 1) if bearish_share is not None else None,
            "available_count": len(valid), "total_count": len(metric_rows),
            "coverage_pct": round(coverage * 100, 1), "directional_agreement_pct": round(directional_ratio * 100, 1),
            "complete": len(valid) == len(metric_rows),
            "missing_metrics": [x.get("name", x.get("id", "?")) for x in metric_rows if x not in valid],
        }

    @staticmethod
    def _fmt_price(value):
        if value is None: return "—"
        return f"${value:,.1f}" if value < 100000 else f"${value:,.0f}"

    @classmethod
    def _parse_level_row(cls, row, code, btc_price):
        side = str(row.get("side", "UNKNOWN")).upper().strip()
        price_raw = row.get("price") or row.get("price_display")
        distance_raw = row.get("distance_pct") or row.get("distance_display")
        value_raw = row.get("value_display") or row.get("value")
        pt, dt, vt = cls._num_tokens(price_raw), cls._num_tokens(distance_raw), cls._num_tokens(value_raw)
        price = pt[0]["number"] if len(pt) == 1 else None
        distance = dt[0]["number"] if len(dt) == 1 else None
        value = vt[0]["number"] if len(vt) == 1 else None
        if price is None:
            return None
        derived_side = "SHORT" if btc_price is not None and price > btc_price else ("LONG" if btc_price is not None and price < btc_price else "UNKNOWN")
        if side not in ("SHORT", "LONG"):
            side = derived_side
        mismatch = bool(derived_side in ("SHORT", "LONG") and side in ("SHORT", "LONG") and side != derived_side)
        source_distance = distance
        source_distance_display = distance_raw or (f"{source_distance:+.2f}%" if source_distance is not None else "")
        # One ANALYZE run uses exactly one BTC Price reference for every Key Level
        # and every liquidity zone. Preserve the source percentage for audit only.
        if btc_price is not None and math.isfinite(float(btc_price)) and float(btc_price) > 0:
            distance = (price / float(btc_price) - 1.0) * 100.0
        row_coord = str(row.get("coordinate_status", "")).upper()
        complete = bool(side in ("SHORT", "LONG") and value is not None and distance is not None and not mismatch)
        return {
            "side": side, "price": price, "price_display": row.get("price_display") or str(price),
            "value_display": value_raw or "", "value_num": value, "distance_pct": distance,
            "source_distance_pct": source_distance, "source_distance_display": source_distance_display,
            "distance_display": f"{distance:+.2f}%" if distance is not None else source_distance_display,
            "coordinate_status": row_coord or "NOT MAPPED", "range": code,
            "row_complete": complete, "side_price_mismatch": mismatch,
            "raw_row": row.get("raw_row", ""),
        }

    @classmethod
    def _cluster_levels(cls, levels, btc_price):
        """Create compact price bands. Both adjacent gap and total band spread are capped at 0.30%.

        The total-span cap prevents transitive clustering (A near B, B near C) from
        merging A and C when the overall zone is too wide. No USD values are summed.
        """
        zones = []
        for side in ("SHORT", "LONG"):
            # A liquidation pool is a forward target only while it remains on the
            # appropriate side of the current BTC price. Crossed levels stay in the
            # per-range audit table but are not ranked as future magnets.
            rows = sorted([
                x for x in levels
                if x.get("side") == side and x.get("price") is not None
                and (btc_price is None or (side == "SHORT" and x["price"] > btc_price)
                     or (side == "LONG" and x["price"] < btc_price))
            ], key=lambda x: x["price"])
            groups, current = [], []
            for item in rows:
                if not current:
                    current = [item]; continue
                prev = current[-1]
                gap = (item["price"] - prev["price"]) / max(prev["price"], 1) * 100.0
                span = (item["price"] - current[0]["price"]) / max(current[0]["price"], 1) * 100.0
                if gap <= cls.ZONE_MAX_GAP_PCT and span <= cls.ZONE_MAX_SPAN_PCT:
                    current.append(item)
                else:
                    groups.append(current); current = [item]
            if current: groups.append(current)
            for group in groups:
                prices = [x["price"] for x in group]
                low, high = min(prices), max(prices)
                center = sorted(prices)[len(prices)//2] if len(prices) % 2 else (sorted(prices)[len(prices)//2-1] + sorted(prices)[len(prices)//2]) / 2
                near_edge = low if side == "SHORT" else high
                signed_dist = ((near_edge / btc_price) - 1.0) * 100.0 if btc_price else None
                range_codes = sorted(set(x["range"] for x in group), key=lambda x: ("24h", "3d", "7d").index(x))
                value_by_range = {}
                for code in range_codes:
                    vals = [x["value_num"] for x in group if x["range"] == code and x.get("value_num") is not None]
                    if vals: value_by_range[code] = max(vals)
                strongest = max(group, key=lambda x: x.get("value_num") or 0)
                zones.append({
                    "side": side, "min_price": round(low, 2), "max_price": round(high, 2),
                    "center_price": round(center, 2), "nearest_edge_price": round(near_edge, 2),
                    "distance_pct": round(signed_dist, 3) if signed_dist is not None else None,
                    "distance_abs_pct": abs(signed_dist) if signed_dist is not None else None,
                    "span_pct": round((high-low)/max(low, 1)*100, 3),
                "cluster_tolerance_pct": cls.ZONE_MAX_SPAN_PCT,
                    "ranges": range_codes, "range_count": len(range_codes), "row_count": len(group),
                    "value_by_range": value_by_range,
                    "max_value_num": max(value_by_range.values()) if value_by_range else None,
                    "max_value_display": strongest.get("value_display"),
                    "strongest_level_price": strongest.get("price"),
                    "levels": group,
                })
        # Within each source range, normalize levels to that range's visible maximum.
        max_by_range = {}
        for code in ("24h", "3d", "7d"):
            vals = [x.get("value_num") for x in levels if x.get("range") == code and x.get("value_num") is not None]
            max_by_range[code] = max(vals) if vals else None
        for zone in zones:
            relative_scores = []
            for code in zone["ranges"]:
                val = zone["value_by_range"].get(code)
                ceiling = max_by_range.get(code)
                if val is not None and ceiling and ceiling > 0:
                    relative_scores.append(min(1.0, max(0.0, val / ceiling)))
            strength = sum(relative_scores)/len(relative_scores) if relative_scores else 0.0
            coverage = zone["range_count"] / 3.0
            density = min(1.0, max(0.0, (zone["row_count"]-1)/4.0))
            dist = zone.get("distance_abs_pct")
            proximity = math.exp(-dist/5.0) if dist is not None else 0.0
            verified_ranges = len({x["range"] for x in zone["levels"] if x.get("range_verified")})
            verification = verified_ranges / max(1, zone["range_count"])
            zone["verified_range_count"] = verified_ranges
            score = 30*coverage + 25*strength + 15*density + 20*proximity + 10*verification
            zone["score"] = round(score, 1)
            zone["score_components"] = {"timeframe_coverage": round(30*coverage,1), "relative_value_strength": round(25*strength,1),
                                        "level_density": round(15*density,1), "proximity": round(20*proximity,1),
                                        "data_coverage": round(10*verification,1)}
            zone["confluence_label"] = "3 KHUNG" if zone["range_count"] == 3 else ("2 KHUNG" if zone["range_count"] == 2 else "1 KHUNG")
        zones.sort(key=lambda z: (z["side"], z.get("distance_abs_pct") if z.get("distance_abs_pct") is not None else 999, -z["score"]))
        return zones

    @classmethod
    def _exact_overlap_clusters(cls, levels):
        found = []
        for side in ("SHORT", "LONG"):
            rows = sorted([x for x in levels if x.get("side") == side], key=lambda x: x["price"])
            used = set()
            for i, seed in enumerate(rows):
                if i in used: continue
                group = [seed]; used.add(i)
                for j in range(i+1, len(rows)):
                    candidate = rows[j]
                    if abs(candidate["price"]-seed["price"])/max(seed["price"],1)*100 <= cls.CONFLUENCE_EPS_PCT:
                        group.append(candidate); used.add(j)
                ranges = sorted(set(x["range"] for x in group), key=lambda x:("24h","3d","7d").index(x))
                if len(ranges) >= 2:
                    found.append({"side":side,"price":round(sum(x["price"] for x in group)/len(group),2),
                                  "min_price":min(x["price"] for x in group),"max_price":max(x["price"] for x in group),
                                  "ranges":ranges,"count":len(group)})
        found.sort(key=lambda x:(-len(x["ranges"]),-x["count"],x["price"]))
        return found

    @classmethod
    def _liquidation_map(cls, liquidation_results, btc_price):
        per_range, all_levels, range_timestamps = {}, [], []
        now = datetime.now().astimezone()
        def as_int(value, default=0):
            try: return int(value)
            except Exception: return default
        for label, code in (("24H","24h"),("3D","3d"),("7D","7d")):
            payload = liquidation_results.get(code) or {}
            stamp = cls._timestamp(payload.get("captured_at_local"))
            age = max(0.0,(now-stamp.astimezone()).total_seconds()/60.0) if stamp else None
            fresh = stamp is not None and age is not None and age <= cls.MAX_LIQUIDATION_AGE_MIN
            if stamp: range_timestamps.append(stamp)
            levels = payload.get("levels") or []
            normalized = [x for x in (cls._parse_level_row(row, code, btc_price) for row in levels) if x]
            dom_check = payload.get("dom_validation")
            coord = dom_check or payload.get("coordinate_match") or {}
            coord_state = str(coord.get("status","NOT MAPPED")).upper()
            matched = as_int(coord.get("valid_row_count", coord.get("matched_rows",0)))
            dom = as_int(coord.get("row_count", coord.get("dom_rows",len(levels))))
            ocr = as_int(coord.get("ocr_rows",len(payload.get("coordinate_ocr_rows") or [])))
            dom_validated = bool(dom_check and coord_state == "DOM_VALIDATED"
                                 and matched == dom == len(levels) and dom > 0)
            legacy_coord_full = bool(not dom_check and coord_state == "MATCH"
                                     and dom > 0 and matched == dom == len(levels))
            coord_full = bool(dom_validated or legacy_coord_full)
            refresh = payload.get("refresh") or {}
            refresh_clicked = bool(refresh.get("clicked"))
            if not refresh:
                refresh_clicked = str(payload.get("refresh_verification"," ")).upper() in ("VERIFIED","CLICKED_STABLE_PANEL_TIMESTAMP_UNCHANGED")
            usable = [x for x in normalized if x.get("row_complete")]
            sides = {x.get("side") for x in usable}
            rows_usable = bool(usable and {"SHORT","LONG"}.issubset(sides))
            dom_gate = (dom_validated if dom_check is not None else True)
            eligible = bool(fresh and refresh_clicked and rows_usable and dom_gate)
            # Fresh DOM rows remain available for context even when refresh/coordinate
            # audit is not fully verified. Scoring and report visibly penalize that range.
            analysis_rows = usable if fresh else []
            for analysis_row in analysis_rows:
                analysis_row["range_verified"] = bool(eligible)
                analysis_row["range_fresh"] = bool(fresh)
            reasons = []
            if not fresh: reasons.append("STALE" if stamp else "AGE_UNKNOWN")
            if not refresh_clicked: reasons.append("REFRESH_NOT_CONFIRMED")
            if not rows_usable: reasons.append("ROWS_INCOMPLETE")
            if dom_check is not None and not dom_validated: reasons.append("DOM_VALIDATION_FAILED")
            if eligible: validation = "READY" if len(usable)==len(normalized) else f"PARTIAL_ROWS_USED:{len(usable)}/{len(normalized)}"
            else: validation = ",".join(reasons) or "CHECK"
            short = [x for x in analysis_rows if x["side"]=="SHORT" and (btc_price is None or x["price"]>btc_price)]
            long = [x for x in analysis_rows if x["side"]=="LONG" and (btc_price is None or x["price"]<btc_price)]
            short.sort(key=lambda x:abs(x["distance_pct"]) if x["distance_pct"] is not None else abs(x["price"]-(btc_price or x["price"])))
            long.sort(key=lambda x:abs(x["distance_pct"]) if x["distance_pct"] is not None else abs(x["price"]-(btc_price or x["price"])))
            strongest_short = max(short,key=lambda x:x.get("value_num") if x.get("value_num") is not None else -1,default=None)
            strongest_long = max(long,key=lambda x:x.get("value_num") if x.get("value_num") is not None else -1,default=None)
            per_range[code] = {
                "label":label,"freshness":"FRESH" if fresh else ("STALE" if stamp else "AGE_UNKNOWN"),
                "age_minutes":round(age,1) if age is not None else None,"row_count":len(levels),
                "usable_row_count":len(analysis_rows),
                "coordinate_status":"DOM_VALIDATED" if dom_validated else ("MATCH" if legacy_coord_full else coord_state),
                "coordinate_matched_rows":matched,"coordinate_dom_rows":dom,"coordinate_ocr_rows":ocr,
                "dom_validation_status":coord_state if dom_check is not None else "LEGACY_OCR_AUDIT",
                "refresh_confirmed":refresh_clicked,"rows_complete":bool(normalized and all(x["row_complete"] for x in normalized)),
                "side_price_mismatch_rows":sum(1 for x in normalized if x.get("side_price_mismatch")),
                "analysis_eligible":eligible,"validation_status":validation,
                "nearest_short":short[0] if short else None,"nearest_long":long[0] if long else None,
                "strongest_short":strongest_short,"strongest_long":strongest_long,
                "raw_rows":normalized,"analysis_rows":analysis_rows,
            }
            all_levels.extend(analysis_rows)
        range_spread = ((max(range_timestamps)-min(range_timestamps)).total_seconds()/60.0 if len(range_timestamps)==3 else None)
        zones = cls._cluster_levels(all_levels, btc_price)
        overlap = cls._exact_overlap_clusters(all_levels)
        short_zones = sorted([z for z in zones if z["side"]=="SHORT"],key=lambda z:(z.get("distance_abs_pct") if z.get("distance_abs_pct") is not None else 999,-z["score"]))
        long_zones = sorted([z for z in zones if z["side"]=="LONG"],key=lambda z:(z.get("distance_abs_pct") if z.get("distance_abs_pct") is not None else 999,-z["score"]))
        return {
            "per_range":per_range,"zones":zones,"short_zones":short_zones,"long_zones":long_zones,
            "nearest_short_zones":short_zones[:3],"nearest_long_zones":long_zones[:3],
            "strongest_short_zones":sorted([z for z in zones if z["side"]=="SHORT"],key=lambda z:-z["score"])[:3],
            "strongest_long_zones":sorted([z for z in zones if z["side"]=="LONG"],key=lambda z:-z["score"])[:3],
            "overlap_clusters":overlap[:12],"sample_spread_minutes":round(range_spread,1) if range_spread is not None else None,
            "eligible_range_count":sum(1 for x in per_range.values() if x["analysis_eligible"]),
            "fresh_range_count":sum(1 for x in per_range.values() if x["freshness"]=="FRESH" and x["usable_row_count"]>0),
            "total_usable_levels":len(all_levels),
            "scoring_note":"Zone score is a relative rule ranking, not a probability; cross-window liquidation values are not summed.",
        }

    @classmethod
    def _near_liquidity_watch(cls, price, liquidation):
        """Flag high-confluence liquidation pools near the current BTC price.

        This is an attention alert, not a directional signal: a LONG pool below
        price can lead to either a bullish sweep/reclaim or bearish breakdown;
        a SHORT pool above price can lead to either bearish rejection or bullish
        breakout/acceptance.
        """
        if price is None or not math.isfinite(float(price)) or float(price) <= 0:
            return {
                "state": "NO_PRICE", "threshold_pct": cls.NEAR_LIQUIDITY_ALERT_PCT,
                "watch_threshold_pct": cls.NEAR_LIQUIDITY_WATCH_PCT,
                "near_zones": [], "watch_zones": [],
                "message": "Chưa có BTC Price hợp lệ để tính khoảng cách tới cụm thanh khoản.",
            }

        candidates = []
        for side, key in (("LONG", "long_zones"), ("SHORT", "short_zones")):
            for zone in (liquidation.get(key) or []):
                try:
                    lo = float(zone.get("min_price"))
                    hi = float(zone.get("max_price"))
                    edge = float(zone.get("nearest_edge_price") or (hi if side == "LONG" else lo))
                    score = float(zone.get("score") or 0.0)
                    range_count = int(zone.get("range_count") or len(zone.get("ranges") or []))
                except (TypeError, ValueError):
                    continue
                # Only surface major pools: cross-window confluence or a strong
                # relative score. A single weak row must not create noisy alerts.
                major = range_count >= 2 or score >= 60.0
                if not major:
                    continue
                # Keep only forward pools on the correct side of current price.
                if side == "LONG" and not edge < float(price):
                    continue
                if side == "SHORT" and not edge > float(price):
                    continue
                distance = abs((edge / float(price) - 1.0) * 100.0)
                item = {
                    "side": side,
                    "min_price": round(lo, 2), "max_price": round(hi, 2),
                    "nearest_edge_price": round(edge, 2),
                    "distance_pct": round(distance, 3),
                    "range_count": range_count,
                    "ranges": list(zone.get("ranges") or []),
                    "score": round(score, 1),
                    "max_value_display": zone.get("max_value_display"),
                    "confluence_label": zone.get("confluence_label") or f"{range_count} RANGE(S)",
                    "sweep_scenario": (
                        "LONG pool below: nếu quét xuống rồi reclaim và có CHoCH tăng 15M, theo dõi Long; "
                        "nếu đóng dưới pool và retest thất bại, theo dõi Short tiếp diễn."
                    ) if side == "LONG" else (
                        "SHORT pool above: nếu quét lên rồi bị từ chối và có CHoCH giảm 15M, theo dõi Short; "
                        "nếu đóng trên pool và retest giữ được, theo dõi Long tiếp diễn."
                    ),
                }
                candidates.append(item)

        candidates.sort(key=lambda item: (item["distance_pct"], -item["score"]))
        near = [item for item in candidates if item["distance_pct"] <= cls.NEAR_LIQUIDITY_ALERT_PCT]
        watch = [item for item in candidates if item["distance_pct"] <= cls.NEAR_LIQUIDITY_WATCH_PCT]
        if near:
            state = "NEAR_LIQUIDITY"
            descriptions = [
                f"{item['side']} pool {cls._fmt_price(item['min_price'])}–{cls._fmt_price(item['max_price'])} "
                f"({item['distance_pct']:.2f}%, {item['confluence_label']})"
                for item in near[:2]
            ]
            scenario_text = near[0].get("sweep_scenario") or "Chờ phản ứng giá và xác nhận dòng tiền."
            message = "NEAR LIQUIDITY · " + " | ".join(descriptions) + " · " + scenario_text
        elif watch:
            state = "WATCHING"
            item = watch[0]
            message = (f"WATCHING · cụm {item['side']} gần nhất {cls._fmt_price(item['min_price'])}–"
                       f"{cls._fmt_price(item['max_price'])}, cách {item['distance_pct']:.2f}% "
                       f"({item['confluence_label']}); chưa vào ngưỡng cảnh báo 0.50%.")
        elif candidates:
            state = "CLEAR"
            item = candidates[0]
            message = (f"Chưa có cụm hội tụ trong 1.00%; cụm gần nhất {item['side']} cách "
                       f"{item['distance_pct']:.2f}%.")
        else:
            state = "NO_QUALIFYING_ZONE"
            message = "Chưa có cụm thanh khoản hội tụ đủ điều kiện để Near Liquidity Watch."
        return {
            "state": state,
            "threshold_pct": cls.NEAR_LIQUIDITY_ALERT_PCT,
            "watch_threshold_pct": cls.NEAR_LIQUIDITY_WATCH_PCT,
            "near_zones": near,
            "watch_zones": watch[:4],
            "message": message,
        }

    @classmethod
    def _flow_direction(cls, group):
        return group.get("direction")

    @classmethod
    def analyze(cls, indicators, liquidation_results, ohlc_data=None):
        # Ignore the retired 4H Order Book Depth even when an older config/report supplies it.
        active_rows = [row for row in indicators if row.get("id") not in RETIRED_INDICATOR_IDS]
        rows_by_id = {row.get("id"):row for row in active_rows}
        metrics = [cls._parse_metric(rows_by_id.get(metric_id,{"id":metric_id})) for metric_id in cls.METRIC_NAMES]
        by_id = {m["id"]:m for m in metrics}
        spot = cls._group_flow([by_id[x] for x in ("spot_cvd_15m", "spot_cvd_1h", "spot_cvd_4h", "spot_taker_delta_15m")])
        futures = cls._group_flow([by_id[x] for x in ("futures_cvd_15m", "futures_cvd_1h", "futures_taker_delta_15m")])
        spot_dir, fut_dir = cls._flow_direction(spot), cls._flow_direction(futures)
        def group_match_count(group, direction):
            return group["bullish_count"] if direction == "BULLISH" else (group["bearish_count"] if direction == "BEARISH" else 0)
        if spot_dir and fut_dir and spot_dir == fut_dir:
            candidate = spot_dir
            aligned = True  # weighted direction matches; this is not necessarily full alignment.
            spot_strong = (spot["state"] == candidate and spot["available_count"] == 4 and group_match_count(spot, candidate) == 4)
            futures_strong = (futures["state"] == candidate and futures["available_count"] == 3 and group_match_count(futures, candidate) == 3)
            full_alignment = bool(spot_strong and futures_strong)
            alignment = ("SPOT_FUTURES_FULL_ALIGNMENT" if full_alignment
                         else f"WEAK_WEIGHTED_{candidate}_ALIGNMENT")
            bias = candidate
        elif spot_dir and fut_dir and spot_dir != fut_dir:
            candidate, aligned, full_alignment, alignment, bias = "CONFLICT", False, False, "SPOT_FUTURES_CONFLICT", "CONFLICT"
        elif (spot["state"] == "MIXED" and fut_dir) or (futures["state"] == "MIXED" and spot_dir):
            # A mixed group cannot confirm the other group's lean. Treat as a
            # weak conflict and keep the directional trade gate closed.
            candidate, aligned, full_alignment, bias = "CONFLICT", False, False, "CONFLICT"
            alignment = f"WEAK_FLOW_CONFLICT_SPOT_{spot['state']}_FUTURES_{futures['state']}"
        elif spot_dir or fut_dir:
            candidate = spot_dir or fut_dir
            aligned, full_alignment = False, False
            alignment = "ONE_SIDE_ONLY"
            bias = "PRELIMINARY_"+candidate
        else:
            candidate = "UNKNOWN" if "UNKNOWN" in (spot["state"],futures["state"]) else "MIXED"
            aligned, full_alignment = False, False
            alignment = "INSUFFICIENT_FLOW_DATA" if candidate=="UNKNOWN" else "INTERNAL_FLOW_MIXED"
            bias = candidate

        price_metric = by_id["btc_price"]
        price = price_metric.get("value") if price_metric.get("status") in cls.NUMERIC_STATUSES and price_metric.get("freshness")=="FRESH" else None
        ohlc_context = dict(ohlc_data or {})
        ohlc_context["chart_price_captured_at"] = price_metric.get("captured_at")
        ohlc_context["chart_price_snapshot"] = price
        price_sync = cls._price_sync_context(price_metric, ohlc_context)
        ohlc_context["price_sync"] = price_sync
        liq = cls._liquidation_map(liquidation_results or {},price)
        near_liquidity_watch = cls._near_liquidity_watch(price, liq)
        oi = by_id["open_interest_delta_1h"]
        oi_state = oi.get("direction") if oi.get("status") in cls.DIRECTIONAL_STATUSES and oi.get("freshness")=="FRESH" else None
        oi_15m = by_id["open_interest_delta_15m"]
        oi_4h = by_id["open_interest_delta_4h"]
        oi_15m_state = oi_15m.get("direction") if oi_15m.get("status") in cls.DIRECTIONAL_STATUSES and oi_15m.get("freshness")=="FRESH" else "UNKNOWN"
        oi_4h_state = oi_4h.get("direction") if oi_4h.get("status") in cls.DIRECTIONAL_STATUSES and oi_4h.get("freshness")=="FRESH" else "UNKNOWN"
        def fresh_metric_value(metric_id):
            metric = by_id[metric_id]
            return metric.get("value") if metric.get("status") in cls.NUMERIC_STATUSES and metric.get("freshness")=="FRESH" else None
        def fresh_metric_direction(metric_id):
            metric = by_id[metric_id]
            return metric.get("direction") if metric.get("status") in cls.DIRECTIONAL_STATUSES and metric.get("freshness")=="FRESH" else None
        trader_pos = fresh_metric_direction("top_trader_1h")
        trader_acc = fresh_metric_direction("top_trader_accounts_1h")
        if trader_pos in ("LONG_BIAS","SHORT_BIAS") and trader_acc == trader_pos: trader_state = trader_pos
        elif trader_pos in ("LONG_BIAS","SHORT_BIAS") and trader_acc in ("LONG_BIAS","SHORT_BIAS") and trader_acc != trader_pos: trader_state = "DIVERGENT"
        elif trader_pos in ("LONG_BIAS","SHORT_BIAS"): trader_state = "LEAN_"+trader_pos
        elif trader_acc in ("LONG_BIAS","SHORT_BIAS"): trader_state = "LEAN_"+trader_acc
        else: trader_state = "UNKNOWN"
        funding = by_id["funding_4h"]
        funding_value = funding.get("value") if funding.get("status") in cls.NUMERIC_STATUSES and funding.get("freshness")=="FRESH" else None
        funding_state = funding.get("direction") if funding_value is not None else "UNKNOWN"
        # Passive Order Book Depth is excluded from the reversal core: queued liquidity can be pulled.
        ob_delta_1h = {"display": None}
        ob_delta_state = "NOT_USED"
        ob_ratio_1h = {"display": None}
        ob_ratio_state = "NOT_USED"
        ob_ratio_tilt = "NOT_USED"
        orderbook_supports = False
        price_fresh = price is not None

        # OI/positioning context: OI expansion confirms participation, contraction
        # signals closing/deleveraging, not a fresh directional build by itself.
        if oi.get("oi_delta_cycle_state") == "RESET_ZERO":
            oi_read = "OI Delta 1H vừa reset ở đầu nến mới; 0 được giữ làm dữ liệu nhưng tạm không diễn giải là OI trung tính."
        elif oi_state == "EXPANDING" and candidate in ("BULLISH","BEARISH"):
            oi_read = f"OI mở rộng trong lúc flow nghiêng {candidate}; xác nhận có thêm vị thế tham gia nhưng không tự xác định bên thắng."
        elif oi_state == "CONTRACTING":
            oi_read = "OI co lại: khả năng đóng vị thế/deleveraging; nhịp chạy có thể do short-cover hoặc long-liquidation, độ bền xu hướng thấp hơn."
        elif oi_state == "EXPANDING": oi_read = "OI tăng nhưng flow chưa thống nhất; có vị thế mới tham gia, chưa rõ phía chủ động."
        elif oi_state == "FLAT": oi_read = "OI Delta 1H bằng 0 ngoài cửa sổ reset; chưa thấy thay đổi OI ròng trong chu kỳ hiện tại."
        else: oi_read = "OI Delta chưa đủ dữ liệu fresh để xác nhận mở rộng/thu hẹp; có thể đang ở giai đoạn reset đầu nến."

        pos_ratio = fresh_metric_value("top_trader_1h")
        acc_ratio = fresh_metric_value("top_trader_accounts_1h")
        crowd_long = bool((pos_ratio is not None and pos_ratio >= 1.5) or (acc_ratio is not None and acc_ratio >= 1.5))
        crowd_short = bool((pos_ratio is not None and pos_ratio <= (1/1.5)) or (acc_ratio is not None and acc_ratio <= (1/1.5)))
        if trader_state == "DIVERGENT":
            crowding_risk = "TRADER_DIVERGENCE"
            crowding_text = "Positions và Accounts không đồng thuận; giảm trọng số positioning."
        elif crowd_long and funding_value is not None and funding_value >= 0.01:
            crowding_risk = "LONG_CROWDING_RISK"
            crowding_text = "Top Trader nghiêng Long mạnh và Funding dương cao: rủi ro crowded Long/long squeeze nếu Spot flow suy yếu."
        elif crowd_short and funding_value is not None and funding_value <= -0.01:
            crowding_risk = "SHORT_CROWDING_RISK"
            crowding_text = "Top Trader nghiêng Short mạnh và Funding âm sâu: rủi ro crowded Short/short squeeze nếu Spot flow đảo mua."
        elif crowd_long and funding_value is not None and funding_value > 0:
            crowding_risk = "LONG_LEAN_MILD_FUNDING"
            crowding_text = "Top Trader nghiêng Long rõ, Funding dương nhưng chưa cao; ghi nhận long-lean, chưa xác nhận crowded cực đoan."
        elif crowd_short and funding_value is not None and funding_value < 0:
            crowding_risk = "SHORT_LEAN_MILD_FUNDING"
            crowding_text = "Top Trader nghiêng Short rõ, Funding âm nhưng chưa sâu; ghi nhận short-lean, chưa xác nhận crowded cực đoan."
        elif (crowd_long and funding_value is not None and funding_value < 0) or (crowd_short and funding_value is not None and funding_value > 0):
            crowding_risk = "POSITIONING_FUNDING_DIVERGENCE"
            crowding_text = "Top Trader ratio và Funding trái dấu; không kết luận crowded một phía, cần ưu tiên hành vi Spot/Futures."
        else:
            crowding_risk = "NO_EXTREME_CROWDING_DETECTED"
            crowding_text = "Chưa có đồng thuận ratio/Funding đủ mạnh để xác định crowded Long hoặc Short."

        trader_supports = ((candidate=="BULLISH" and trader_state in ("LONG_BIAS","LEAN_LONG_BIAS")) or
                           (candidate=="BEARISH" and trader_state in ("SHORT_BIAS","LEAN_SHORT_BIAS")))
        # Passive book confirms only when the 1H depth delta and normalized ratio
        # agree with the candidate, or when 1H depth delta agrees with the 4H book.
        spot_1h = fresh_metric_direction("spot_cvd_1h")
        spot_4h = fresh_metric_direction("spot_cvd_4h")
        futures_1h = fresh_metric_direction("futures_cvd_1h")
        spot_taker = fresh_metric_direction("spot_taker_delta_15m")
        futures_taker = fresh_metric_direction("futures_taker_delta_15m")
        spot_direction_map = {
            "spot_cvd_15m": fresh_metric_direction("spot_cvd_15m"),
            "spot_cvd_1h": spot_1h,
            "spot_cvd_4h": spot_4h,
            "spot_taker_delta_15m": spot_taker,
        }
        futures_direction_map = {
            "futures_cvd_15m": fresh_metric_direction("futures_cvd_15m"),
            "futures_cvd_1h": futures_1h,
            "futures_taker_delta_15m": futures_taker,
        }
        spot_match_count = (sum(1 for value in spot_direction_map.values() if value == candidate)
                            if candidate in ("BULLISH", "BEARISH") else None)
        futures_match_count = (sum(1 for value in futures_direction_map.values() if value == candidate)
                               if candidate in ("BULLISH", "BEARISH") else None)
        # Reversal confirmation is less restrictive than the old 4/4 + 3/4 gate,
        # but higher-timeframe CVD must participate to avoid a 15m-only false signal.
        spot_scenario_confirmed = bool(
            candidate in ("BULLISH", "BEARISH") and spot_match_count is not None
            and spot_match_count >= 2 and (spot_1h == candidate or spot_4h == candidate)
        )
        futures_scenario_confirmed = bool(
            candidate in ("BULLISH", "BEARISH") and futures_match_count is not None
            and futures_match_count >= 2 and futures_1h == candidate
        )
        scenario_gate_status = ("N/A_FLOW_CONFLICT" if candidate == "CONFLICT" else
                                ("N/A_INSUFFICIENT_DIRECTION" if candidate not in ("BULLISH", "BEARISH") else
                                 ("PASS" if spot_scenario_confirmed and futures_scenario_confirmed else "NOT_CONFIRMED")))
        scenario_flow_confirmed = bool(spot_scenario_confirmed and futures_scenario_confirmed)
        flow_confirmation_label = classify_flow_confirmation_label(
            full_alignment, spot_scenario_confirmed, futures_scenario_confirmed
        )

        score = None
        score_components = {}
        if candidate in ("BULLISH", "BEARISH"):
            # Score independent buckets only once: Spot flow, Futures flow, OI participation and positioning.
            # Passive orderbook is excluded because displayed depth can be cancelled.
            def direction_share(group, direction):
                total = group.get("bullish_weight", 0.0) + group.get("bearish_weight", 0.0)
                matched = group.get("bullish_weight", 0.0) if direction == "BULLISH" else group.get("bearish_weight", 0.0)
                return (matched / total) if total > 0 else 0.0
            spot_share = direction_share(spot, candidate)
            futures_share = direction_share(futures, candidate)
            spot_coverage = spot.get("available_count", 0) / max(1, spot.get("total_count", 4))
            futures_coverage = futures.get("available_count", 0) / max(1, futures.get("total_count", 4))
            score, score_components = calculate_directional_flow_score(
                spot_share, futures_share, spot_coverage, futures_coverage, trader_supports
            )
        # Defensive guard: never expose a negative sentinel (for example -1) as a
        # real score. A score exists only when a directional candidate was scoreable.
        if score is not None and (not math.isfinite(float(score)) or float(score) < 0):
            score = None
            score_components = {}
        def _group_shares(group):
            total_weight = group.get("bullish_weight", 0.0) + group.get("bearish_weight", 0.0)
            if total_weight <= 0:
                return None, None
            return (round(100.0 * group.get("bullish_weight", 0.0) / total_weight, 1),
                    round(100.0 * group.get("bearish_weight", 0.0) / total_weight, 1))
        spot_bull_share, spot_bear_share = _group_shares(spot)
        futures_bull_share, futures_bear_share = _group_shares(futures)
        if candidate in ("BULLISH", "BEARISH"):
            spot_weighted_bias_share_pct = spot_bull_share if candidate == "BULLISH" else spot_bear_share
            futures_weighted_bias_share_pct = futures_bull_share if candidate == "BULLISH" else futures_bear_share
        else:
            spot_weighted_bias_share_pct = None
            futures_weighted_bias_share_pct = None
        if score is not None:
            if full_alignment:
                score_label = "HIGH CONFLUENCE" if score >= 75 else ("MODERATE CONFLUENCE" if score >= 55 else "LOW CONFLUENCE")
            else:
                score_label = ("HIGH FLOW SCORE · WEAK ALIGNMENT" if score >= 75 else
                               "MODERATE FLOW SCORE · WEAK ALIGNMENT" if score >= 55 else
                               "LOW FLOW SCORE · WEAK ALIGNMENT")
            score_display = f"{score:.0f}/100"
        else:
            score_label = "NOT SCORED · SPOT/FUTURES CONFLICT" if bias == "CONFLICT" else "NOT SCORED · INSUFFICIENT DIRECTION"
            score_display = "N/A"

        # Data quality is reported independently. Missing Orderbook/positioning or
        # one missing timeframe does not erase valid Spot/Futures directional evidence.
        numeric_fresh = sum(1 for m in metrics if m.get("status") in cls.DIRECTIONAL_STATUSES and m.get("value") is not None and m.get("freshness")=="FRESH")
        parsed_numeric = sum(1 for m in metrics if m.get("status") in cls.DIRECTIONAL_STATUSES and m.get("value") is not None)
        expected_metric_count = len(cls.METRIC_NAMES)
        stale_count = sum(1 for m in metrics if m.get("freshness")=="STALE" or m.get("status")=="STALE")
        ranges_ok = liq["eligible_range_count"]
        flow_core_ready = price_fresh and spot["available_count"]>=2 and futures["available_count"]>=2
        metric_captured_times = [cls._timestamp(m.get("captured_at")) for m in metrics if m.get("captured_at")]
        metric_captured_times = [x for x in metric_captured_times if x]
        # Diagnostic only: 15m/1h/4h observations naturally sit on different interval boundaries.
        sample_spread = ((max(metric_captured_times)-min(metric_captured_times)).total_seconds()/60.0
                         if len(metric_captured_times)>=2 else None)
        range_spread = liq.get("sample_spread_minutes")
        timing_audit = cls._timing_quality_audit(sample_spread, range_spread)
        timing_bad = timing_audit["warning"]
        if not price_fresh or (spot["available_count"]==0 and futures["available_count"]==0): data_quality="INCOMPLETE"
        elif flow_core_ready and numeric_fresh == len(metrics) and ranges_ok == 3 and not timing_bad: data_quality="READY"
        else: data_quality="PARTIAL"

        cross_metric_issues = cls.cross_metric_check_issues(active_rows)
        if cross_metric_issues and data_quality == "READY":
            data_quality = "PARTIAL"

        metric_issues=[]
        context_only_metrics=[]
        for m in metrics:
            # RAW_ONLY is an intentional non-directional context reading, not a bad
            # capture. Keep it visible but separate from missing/ambiguous metrics.
            if m.get("status") == "RAW_ONLY" and m.get("freshness") == "FRESH":
                context_only_metrics.append(m["name"])
                continue
            if m.get("status") not in cls.DIRECTIONAL_STATUSES or m.get("value") is None or m.get("freshness")!="FRESH":
                reason=m.get("status") if (m.get("status") not in cls.DIRECTIONAL_STATUSES or m.get("value") is None) else m.get("freshness")
                metric_issues.append(f"{m['name']} ({reason})")
        range_issues=[]
        coordinate_issues=[]
        coordinate_audit_ok = True
        for code in ("24h","3d","7d"):
            r=liq["per_range"][code]
            if not r["analysis_eligible"]:
                range_issues.append(f"Key Levels {r['label']} ({r['validation_status']})")
            coord_ok = cls._coordinate_audit_passed(
                r.get("coordinate_status"),
                r.get("coordinate_matched_rows", 0),
                r.get("coordinate_dom_rows", 0),
                r.get("row_count", 0),
            )
            if not coord_ok:
                coordinate_audit_ok = False
                coordinate_issues.append(
                    f"Key Levels {r['label']} coordinate audit {r.get('coordinate_status')} "
                    f"{r.get('coordinate_matched_rows', 0)}/{r.get('coordinate_dom_rows', 0)}"
                )
        for metric_id, issue in cross_metric_issues.items():
            metric_issues.append(f"{cls.METRIC_NAMES.get(metric_id, metric_id)} ({issue})")
        missing=metric_issues+range_issues+coordinate_issues
        if timing_bad: missing.append("Thời gian các mẫu quá cách nhau; hạ độ tin cậy")
        data_complete = bool(numeric_fresh == expected_metric_count and ranges_ok == 3)
        data_validated = bool(data_complete and not metric_issues and not range_issues
                              and not coordinate_issues and not timing_bad and not cross_metric_issues)
        completeness_state = "DATA_COMPLETE" if data_complete else "DATA_INCOMPLETE"
        validation_state = "DATA_VALIDATED" if data_validated else "DATA_WARNING"

        reversal_setups = cls._detect_reversal_setups(
            price=price, ohlc_data=ohlc_context, liquidation=liq, metrics=metrics)
        daily_swing_context = (
            (reversal_setups.get("prediction_radar") or {}).get("daily_swing_cycle") or {}
        )
        daily_bias = str(daily_swing_context.get("daily_bias") or "UNAVAILABLE").upper()
        # Keep reversal plans in their own lane. A counter-Daily plan remains possible
        # only through the independent Sweep/CHoCH reversal engine and is labelled.
        for side in ("LONG", "SHORT"):
            side_direction = "BULLISH" if side == "LONG" else "BEARISH"
            reversal_item = reversal_setups.get(side) or {}
            if daily_bias not in ("BULLISH", "BEARISH"):
                daily_alignment = "DAILY_BIAS_MIXED" if daily_bias == "MIXED" else "DAILY_BIAS_UNAVAILABLE"
            elif side_direction == daily_bias:
                daily_alignment = "WITH_DAILY_TREND"
            else:
                daily_alignment = "COUNTER_TREND_REVERSAL"
            reversal_item["daily_bias"] = daily_bias
            reversal_item["daily_alignment"] = daily_alignment
            if daily_bias not in ("BULLISH", "BEARISH"):
                reversal_item["daily_entry_permission"] = False
                reversal_item["daily_gate_reason"] = "DAILY_BIAS_MIXED" if daily_bias == "MIXED" else "DAILY_BIAS_UNAVAILABLE"
            reversal_item["execution_lane"] = (
                "DAILY_GATE_BLOCKED" if reversal_item.get("daily_entry_permission") is False
                else "COUNTER_TREND_REVERSAL_ONLY" if daily_alignment == "COUNTER_TREND_REVERSAL"
                else "REVERSAL_WITH_DAILY_TREND" if daily_alignment == "WITH_DAILY_TREND"
                else "REVERSAL_DAILY_CONTEXT_UNAVAILABLE"
            )
            for phase in ("early", "confirmed"):
                plan = reversal_item.get(phase)
                if isinstance(plan, dict):
                    plan["daily_bias"] = daily_bias
                    plan["daily_alignment"] = daily_alignment
                    plan["daily_entry_permission"] = plan.get(
                        "daily_entry_permission", reversal_item.get("daily_entry_permission", True)
                    )
                    plan["daily_gate_reason"] = plan.get("daily_gate_reason") or reversal_item.get("daily_gate_reason")
                    plan["execution_lane"] = reversal_item["execution_lane"]
        trade_setup = cls._build_trade_setup(
            candidate=candidate, bias=bias, price=price, ohlc_data=ohlc_context,
            liquidation=liq, spot_confirmed=spot_scenario_confirmed,
            futures_confirmed=futures_scenario_confirmed, data_quality=data_quality,
            daily_bias=daily_bias, flow_confirmation_label=flow_confirmation_label,
            full_flow_alignment=full_alignment)
        trend_status = trade_setup.get("status")
        if trend_status == "READY_CONDITIONAL_ENTRY":
            trade_setup["lifecycle"] = "SETUP_ARMED"
        elif trend_status == "WAIT_RETEST":
            trade_setup["lifecycle"] = "TRIGGERED_WAIT_RETEST"
        elif "INVALIDATED" in str(trend_status):
            trade_setup["lifecycle"] = "INVALIDATED"
        else:
            trade_setup["lifecycle"] = "WAIT_SETUP"

        if bias in ("BULLISH", "PRELIMINARY_BULLISH"):
            upside = liq["nearest_short_zones"][0] if liq["nearest_short_zones"] else None
            second = liq["nearest_short_zones"][1] if len(liq["nearest_short_zones"]) > 1 else None
            primary = (f"Bias nghiêng tăng theo trọng số (Spot {spot_match_count}/4; Futures {futures_match_count}/3). "
                       f"Thanh khoản phía trên là mục tiêu tham chiếu: {cls._zone_text(upside)}; kế tiếp {cls._zone_text(second)}. "
                       + ("Spot + Futures FULL ALIGNMENT." if full_alignment else "Spot và Futures đạt PARTIAL SCENARIO CONFIRMATION, chưa phải full alignment." if scenario_flow_confirmed else "Flow confirmation NOT CONFIRMED: Spot cần ít nhất 2/4 và CVD 1H hoặc 4H cùng hướng; Futures cần ít nhất 2/3 và CVD 1H cùng hướng. Không coi là xác nhận quét lên."))
            alt = (f"Kịch bản giảm chỉ được xem xét khi Spot và Futures cùng xác nhận giảm; vùng Long liquidation gần nhất: {cls._zone_text(liq['nearest_long_zones'][0] if liq['nearest_long_zones'] else None)}.")
        elif bias in ("BEARISH", "PRELIMINARY_BEARISH"):
            downside = liq["nearest_long_zones"][0] if liq["nearest_long_zones"] else None
            second = liq["nearest_long_zones"][1] if len(liq["nearest_long_zones"]) > 1 else None
            primary = (f"Bias nghiêng giảm theo trọng số (Spot {spot_match_count}/4; Futures {futures_match_count}/3). "
                       f"Thanh khoản phía dưới là mục tiêu tham chiếu: {cls._zone_text(downside)}; kế tiếp {cls._zone_text(second)}. "
                       + ("Spot + Futures FULL ALIGNMENT." if full_alignment else
                          "Spot và Futures đạt PARTIAL SCENARIO CONFIRMATION; chưa phải full alignment." if scenario_flow_confirmed else
                          "Flow confirmation NOT CONFIRMED: Spot cần ít nhất 2/4 và CVD 1H hoặc 4H cùng hướng; Futures cần ít nhất 2/3 và CVD 1H cùng hướng. Không coi là xác nhận quét xuống."))
            alt = (f"Kịch bản hồi cần được chú ý nếu Spot và Futures xác nhận tăng; vùng Short liquidation gần nhất: {cls._zone_text(liq['nearest_short_zones'][0] if liq['nearest_short_zones'] else None)}.")
        elif bias == "CONFLICT":
            primary = (f"Spot và Futures đang đối nghịch; không ép hướng. Hai bể thanh khoản cần theo dõi: phía trên {cls._zone_text(liq['nearest_short_zones'][0] if liq['nearest_short_zones'] else None)}; phía dưới {cls._zone_text(liq['nearest_long_zones'][0] if liq['nearest_long_zones'] else None)}.")
            alt = "Chưa có kịch bản đối lập ưu tiên; chờ dòng tiền hai nhóm giảm xung đột."
        else:
            primary = (f"Chưa đủ đồng thuận dòng tiền để chọn hướng. Vùng thanh khoản gần nhất phía trên {cls._zone_text(liq['nearest_short_zones'][0] if liq['nearest_short_zones'] else None)}; phía dưới {cls._zone_text(liq['nearest_long_zones'][0] if liq['nearest_long_zones'] else None)}.")
            alt = "Chờ bổ sung CVD/Taker fresh và xác nhận lại ba khung Key Levels."

        if data_quality=="INCOMPLETE": stage="WAIT_CORE_DATA"
        elif bias=="CONFLICT": stage="WAIT_FLOW_CONFLICT"
        elif bias in ("BULLISH", "BEARISH"):
            stage = ("FLOW_FULL_ALIGNMENT_WAIT_PRICE_CONFIRMATION" if full_alignment and score is not None and score >= 55
                     else "WEAK_WEIGHTED_ALIGNMENT_WAIT_CONFIRMATION")
        elif bias.startswith("PRELIMINARY_"): stage="PRELIMINARY_WAIT_CONFIRMATION"
        else: stage="NO_DIRECTIONAL_SIGNAL"

        result={
            "schema_version":"2.16","app_version":APP_VERSION,"rules_version":cls.RULES_VERSION,
            "created_at_local":datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "source":{"instrument":"BTC","market_scope":"Coin","chart_url":CHART_URL,"liquidation_model":"Model 2 (user-selected; not independently verified by this capture app)",
                      "ranges":["24H","3D","7D"],"indicators_expected":expected_metric_count,
                      "retired_indicators": sorted(RETIRED_INDICATOR_IDS)},
            "data_quality":{"status":data_quality,"raw_indicators":sum(1 for m in metrics if m.get("raw")),
                            "parsed_indicators":parsed_numeric,"fresh_parsed_indicators":numeric_fresh,
                            "fresh_directional_indicators":numeric_fresh,
                            "expected_directional_indicators":expected_metric_count,
                            "fresh_metrics":numeric_fresh,"expected_metrics":expected_metric_count,
                            "fresh_context_only_indicators":0,
                            "expected_indicators":expected_metric_count,"stale_indicators":stale_count,
                            "fresh_liquidation_ranges":liq["fresh_range_count"],"verified_liquidation_ranges":ranges_ok,
                            "missing_or_ambiguous":missing,"metric_issues":metric_issues,"context_only_metrics":context_only_metrics,"range_issues":range_issues,
                            "cross_metric_issues":cross_metric_issues,
                            "data_complete":data_complete,"data_validated":data_validated,
                            "completeness_state":completeness_state,"validation_state":validation_state,
                            "coordinate_audit_ok":coordinate_audit_ok,
                            "coordinate_issues":coordinate_issues,
                            "spot_flow_coverage_pct":spot["coverage_pct"],"futures_flow_coverage_pct":futures["coverage_pct"],
                            "flow_groups_complete":spot["complete"] and futures["complete"],
                            "sample_spread_minutes":round(sample_spread,1) if sample_spread is not None else None,
                            "liquidation_sample_spread_minutes":range_spread,
                            "sample_spread_warning":bool(timing_bad),
                            "metric_observation_spread_is_diagnostic":True,
                            "timing_audit":timing_audit,
                            "analysis_gate_note":"Directional flow is not hard-blocked by missing non-core indicators or one unverified Key Levels range; quality and confidence are shown separately."},
            "btc_price":price,
            "flow":{"bias":bias,"preliminary_bias":candidate,"confluence":alignment,"stage":stage,
                    "spot":spot,"futures":futures,"directional_flow_agrees":aligned,
                    "spot_weighted_bias_share_pct":spot_weighted_bias_share_pct,
                    "futures_weighted_bias_share_pct":futures_weighted_bias_share_pct,
                    "spot_bullish_weight_share_pct":spot_bull_share,"spot_bearish_weight_share_pct":spot_bear_share,
                    "futures_bullish_weight_share_pct":futures_bull_share,"futures_bearish_weight_share_pct":futures_bear_share,
                    "full_flow_alignment":full_alignment,
                    "scenario_gate_status":scenario_gate_status,
                    "spot_scenario_match_count":spot_match_count,"futures_scenario_match_count":futures_match_count,
                    "spot_scenario_confirmed":spot_scenario_confirmed,
                    "futures_scenario_confirmed":futures_scenario_confirmed,
                    "scenario_flow_confirmed":scenario_flow_confirmed,
                    "flow_confirmation_label":flow_confirmation_label,
                    "signal_score":score,"signal_score_display":score_display,
                    "signal_score_label":score_label,"score_components":score_components,
                    "score_note":"Directional score 0–100; not a probability. Spot flow 45 + Futures flow 45 + Top Trader positioning 10. OI expansion/contraction remains participation/risk context and contributes zero directional points. Passive Order Book is excluded.",
                    "score_method":"Spot flow 45 + Futures flow 45 + Top Trader positioning 10; OI is context-only and contributes 0 directional points.",
                    "oi_participation_context":{"15m":oi_15m_state,"1h":oi_state or "UNKNOWN","4h":oi_4h_state,
                                                "directional_score_contribution":0,"interpretation":oi_read}},
            "positioning":{"top_trader":trader_state,"positions_ratio":pos_ratio,"accounts_ratio":acc_ratio,
                           "top_trader_supports_bias":trader_supports,"open_interest_delta":oi_state,
                           "open_interest_delta_value":oi.get("display"),"open_interest_interpretation":oi_read,
                           "open_interest_delta_1h_state":oi_state,
                           "open_interest_delta_15m":oi_15m.get("display"),"open_interest_delta_15m_state":oi_15m_state,
                           "open_interest_delta_4h":oi_4h.get("display"),"open_interest_delta_4h_state":oi_4h_state,
                           "oi_delta_cycles":{
                               "15m":{"state":oi_15m.get("oi_delta_cycle_state", "UNKNOWN"),"bar_open_utc":oi_15m.get("oi_delta_bar_open_utc"),"elapsed_seconds":oi_15m.get("oi_delta_bar_elapsed_seconds")},
                               "1h":{"state":oi.get("oi_delta_cycle_state", "UNKNOWN"),"bar_open_utc":oi.get("oi_delta_bar_open_utc"),"elapsed_seconds":oi.get("oi_delta_bar_elapsed_seconds")},
                               "4h":{"state":oi_4h.get("oi_delta_cycle_state", "UNKNOWN"),"bar_open_utc":oi_4h.get("oi_delta_bar_open_utc"),"elapsed_seconds":oi_4h.get("oi_delta_bar_elapsed_seconds")},
                           },
                           "spot_cvd_4h":by_id["spot_cvd_4h"].get("display"),
                           "open_interest_4h":by_id["open_interest_4h"].get("display"),
                           "funding":funding_state,"funding_value":funding.get("display"),"funding_level":funding.get("funding_level"),
                           "crowding_risk":crowding_risk,"crowding_interpretation":crowding_text,
                           "order_book_depth_delta_1h":ob_delta_1h.get("display"),
                           "order_book_depth_delta_1h_state":ob_delta_state,
                           "order_book_depth_ratio_1h":ob_ratio_1h.get("display"),
                           "order_book_depth_ratio_1h_state":ob_ratio_state,
                           "order_book_depth_ratio_1h_tilt":ob_ratio_tilt,
                           "orderbook_supports_bias":orderbook_supports},
            "liquidation":liq,
            "near_liquidity_watch":near_liquidity_watch,
            "scenarios":{"primary":primary,"alternative":alt,
                          "entry_status":trade_setup.get("status"),
                          "structure_status":trade_setup.get("structure_status")},
            "trade_setup":trade_setup,
            "reversal_setups":reversal_setups,
            "ohlc_data_status": {"status": (ohlc_context or {}).get("status", "NOT_REQUESTED"),
                                 "source": (ohlc_context or {}).get("source"),
                                 "fetch_started_at_local": (ohlc_context or {}).get("fetch_started_at_local"),
                                 "fetched_at_local": (ohlc_context or {}).get("fetched_at_local"),
                                 "fetch_duration_ms": (ohlc_context or {}).get("fetch_duration_ms"),
                                 "latest_price": (ohlc_context or {}).get("latest_price"),
                                 "price_sync": price_sync,
                                 "errors": (ohlc_context or {}).get("errors", [])},
            "metrics":metrics,
            "rules_notes":[
                "CVD/Taker signed values: visible minus is negative; no minus is positive, consistent with the configured OCR rule.",
                "Single detected color value is parsed; two values are retained separately and not arbitrarily selected.",
                "Spot flow uses CVD 15M/1H/4H plus Spot Taker 15M; Futures flow uses CVD 15M/1H plus Futures Taker 15M. Higher timeframe CVD is weighted more heavily.",
                "OI expansion/contraction is participation and risk context only; it contributes zero points to the directional Flow score because OI alone does not identify the initiating side.",
                "Top Trader ratios and Funding are positioning/crowding context, not standalone directional signals.",
                "Order Book Depth and Bid/Ask Delta are not part of the active reversal score; passive liquidity can be cancelled and overlaps with executed flow data.",
                "Liquidation zones combine price-nearby Key Levels; values across 24H/3D/7D are not added because windows overlap.",
                "Zone score ranks multi-range confluence, relative displayed value, density, proximity and data coverage; it is not probability.",
                "Fresh parsed coverage counts only one usable numeric value per indicator; dual-color values without an identified primary value remain MULTI_VALUE and do not inflate directional coverage.",
                "Coordinate MATCH/CHECK is audit metadata; complete fresh DOM rows are not discarded solely due to OCR coordinate mismatch.",
                "OHLC and live execution ticker are fetched from Binance USD-M Futures BTCUSDT public endpoints (no API key); only closed 15m/1H/4H candles are used.",
                "Price synchronization uses capture timestamps and a fresh Binance ticker; live-vs-last-closed-15m numeric deviation is not a source-mismatch gate because the quote and candle close represent different times.",
                "Confirmed flow requires Spot >=2/4 with Spot CVD 1H or 4H aligned, and Futures >=2/3 with Futures CVD 1H aligned; price structure and risk gates remain separate.",
                "Pre-Reversal Alert is independent of trend bias: it ranks proximity to major liquidity/swing zones plus closed-candle rejection, body contraction, flow divergence and OI context; it is a watch alert, not an Entry or probability.",
                "Absorption/Exhaustion are directional OHLC + signed-flow proxies; Taker has no retained historical magnitude baseline, so labels are candidate evidence, not direct order-flow absorption measurements. Sweep/Reclaim or CHoCH and the Daily gate remain mandatory before Entry.",
                "Spring/UTAD labels are candidate-like sweep/reclaim patterns, not claims of a complete Wyckoff accumulation/distribution structure.",
                "Reversal scanner remains independent of trend bias: 15m sweep/reclaim or CHoCH can publish an early retest zone; confirmed entry additionally requires aligned 1H structure, 4H non-opposition and fresh Spot+Futures flow support.",
                "Prediction Radar adds separate Major Reversal and Pre-Breakout watches from closed 15M/1H/4H candles, verified Coin liquidity zones and fresh flow/OI context; it never grants Entry/SL/TP.",
                "Major Reversal Radar ranks proximity, closed-candle rejection/exhaustion, flow participation, OI and positioning context; scores are not probabilities.",
                "Breakout Radar evaluates independent 24/48/72 closed 1H rolling ranges; it selects the shortest qualified compression window, reports all available windows, and requires matching edge pressure plus Spot/Futures flow for directional pre-alerts. 4H is context, not a delay gate.",
                "Prediction Radar levels are observation triggers and hypothesis invalidations only; the structural Entry/SL/TP gates remain unchanged.",
                "Liquidity levels are targets only; a conditional Entry is not an executed order and must be revalidated at trigger time.",
            ]}
        result["report_text"]=cls.format_report(result)
        return result

    @staticmethod
    def _atr(candles, period=14):
        if not candles or len(candles) < period + 1:
            return None
        tr = []
        for i in range(1, len(candles)):
            cur, prev = candles[i], candles[i-1]
            tr.append(max(cur["high"] - cur["low"], abs(cur["high"] - prev["close"]), abs(cur["low"] - prev["close"])))
        sample = tr[-period:]
        return sum(sample) / len(sample) if sample else None

    @staticmethod
    def _confirmed_swings(candles, left=2, right=2):
        highs, lows = [], []
        for i in range(left, max(left, len(candles) - right)):
            window = candles[i-left:i+right+1]
            current = candles[i]
            if all(current["high"] > x["high"] for j, x in enumerate(window) if j != left):
                highs.append({"index": i, "price": current["high"], "time": current.get("close_time_ms")})
            if all(current["low"] < x["low"] for j, x in enumerate(window) if j != left):
                lows.append({"index": i, "price": current["low"], "time": current.get("close_time_ms")})
        return highs, lows

    @classmethod
    def _market_structure(cls, candles):
        if not isinstance(candles, list) or len(candles) < 40:
            return {"state": "INSUFFICIENT", "swing_highs": [], "swing_lows": [], "atr": None}
        highs, lows = cls._confirmed_swings(candles)
        state = "RANGE_OR_MIXED"
        if len(highs) >= 2 and len(lows) >= 2:
            if highs[-1]["price"] > highs[-2]["price"] and lows[-1]["price"] > lows[-2]["price"]:
                state = "BULLISH_HH_HL"
            elif highs[-1]["price"] < highs[-2]["price"] and lows[-1]["price"] < lows[-2]["price"]:
                state = "BEARISH_LH_LL"
        return {"state": state, "swing_highs": highs[-4:], "swing_lows": lows[-4:],
                "atr": cls._atr(candles), "last_closed_candle": candles[-1]}

    @staticmethod
    def _trigger_confirmation_audit(direction, trigger_price, live_price,
                                    closed_candles, event_index):
        """Separate a live-price touch from a trigger confirmed by a CLOSED 15m candle.

        The first qualifying post-event closed candle is retained for audit. The live
        quote is diagnostic only and can never substitute for the candle-close rule.
        """
        direction = str(direction).upper()
        trigger_price = float(trigger_price)
        live_price = float(live_price)
        closed_candles = closed_candles if isinstance(closed_candles, list) else []
        is_long = direction == "LONG"
        crossed_live = (live_price >= trigger_price) if is_long else (live_price <= trigger_price)
        first_index = None
        first_candle = None
        for idx in range(max(0, int(event_index) + 1), len(closed_candles)):
            close_value = float(closed_candles[idx].get("close", 0))
            passed = close_value > trigger_price if is_long else close_value < trigger_price
            if passed:
                first_index, first_candle = idx, closed_candles[idx]
                break
        closed_confirmed = first_candle is not None
        state = ("CLOSED_15M_CONFIRMED" if closed_confirmed else
                 "LIVE_CROSSED_WAIT_15M_CLOSE" if crossed_live else "NOT_CROSSED")
        latest_close = (float(closed_candles[-1].get("close"))
                        if closed_candles else None)
        return {
            "state": state,
            "trigger_price": round(trigger_price, 2),
            "live_price": round(live_price, 2),
            "live_price_crossed": bool(crossed_live),
            "closed_15m_confirmed": bool(closed_confirmed),
            "first_break_index": first_index,
            "confirmation_candle_close": (round(float(first_candle.get("close")), 2)
                                           if first_candle is not None else None),
            "confirmation_candle_close_time_ms": (first_candle.get("close_time_ms")
                                                    if first_candle is not None else None),
            "latest_closed_15m_close": round(latest_close, 2) if latest_close is not None else None,
            "rule": "Live touch is diagnostic; confirmation requires a post-event 15M candle close beyond trigger.",
        }

    @staticmethod
    def _evaluate_setup_lifecycle(direction, level, stop_loss, live_price,
                                  candles_after_event, event_age_15m_bars,
                                  atr, max_age_bars=4, *,
                                  live_quote_valid=False,
                                  execution_price_source=None):
        """Resolve event validity using closed-candle evidence and a verified live ticker.

        The three invalidation causes stay separate:
        - CANDLE_SL_BREACH: a CLOSED 15M candle's high/low touched the hard stop.
        - STRUCTURE_INVALIDATED: a CLOSED 15M close broke the event level by 0.20 ATR.
        - LIVE_SL_BREACH: a fresh Binance USD-M Futures last-price ticker is at/beyond SL.

        A chart snapshot fallback is never treated as a live SL breach. Closed-candle
        invalidations are sticky and take precedence over the current live quote.
        """
        direction = str(direction).upper()
        level = float(level)
        stop_loss = float(stop_loss)
        live_price = float(live_price)
        atr = max(float(atr), 0.0)
        age = max(0, int(event_age_15m_bars))
        invalidation_buffer = atr * 0.20
        closed_stop_breach_candle = None
        structure_break_candle = None

        for candle in (candles_after_event or []):
            candle_close = float(candle.get("close", 0))
            if direction == "LONG":
                stop_touched = float(candle.get("low", float("inf"))) <= stop_loss
                structure_broken = candle_close < level - invalidation_buffer
            else:
                stop_touched = float(candle.get("high", float("-inf"))) >= stop_loss
                structure_broken = candle_close > level + invalidation_buffer

            # A hard-stop touch in a completed candle is the most actionable cause.
            if stop_touched:
                closed_stop_breach_candle = candle
                break
            if structure_broken:
                structure_break_candle = candle
                break

        verified_live_ticker = bool(
            live_quote_valid and
            str(execution_price_source or "").upper() == "BINANCE_USDM_FUTURES_LAST_PRICE"
        )
        if direction == "LONG":
            live_stop_breached = verified_live_ticker and live_price <= stop_loss
            live_reason = "Ticker Binance USD-M Futures còn fresh đã chạm/vượt SL Long."
            candle_reason = "Nến 15M đã đóng có Low chạm/vượt SL Long."
            structure_reason = "Nến 15M đã đóng dưới vùng sự kiện Long quá 0.20 ATR."
        else:
            live_stop_breached = verified_live_ticker and live_price >= stop_loss
            live_reason = "Ticker Binance USD-M Futures còn fresh đã chạm/vượt SL Short."
            candle_reason = "Nến 15M đã đóng có High chạm/vượt SL Short."
            structure_reason = "Nến 15M đã đóng trên vùng sự kiện Short quá 0.20 ATR."

        invalidation_type = None
        invalidation_source = None
        invalidation_reason = None
        invalidation_candle = None
        invalidation_price = None

        if closed_stop_breach_candle is not None:
            invalidation_type = "CANDLE_SL_BREACH"
            invalidation_source = "CLOSED_15M_HIGH_LOW"
            invalidation_reason = candle_reason
            invalidation_candle = closed_stop_breach_candle
            invalidation_price = (float(invalidation_candle.get("low")) if direction == "LONG"
                                  else float(invalidation_candle.get("high")))
        elif structure_break_candle is not None:
            invalidation_type = "STRUCTURE_INVALIDATED"
            invalidation_source = "CLOSED_15M_CLOSE"
            invalidation_reason = structure_reason
            invalidation_candle = structure_break_candle
            invalidation_price = float(invalidation_candle.get("close"))
        elif live_stop_breached:
            invalidation_type = "LIVE_SL_BREACH"
            invalidation_source = str(execution_price_source)
            invalidation_reason = live_reason
            invalidation_price = live_price

        if invalidation_type is not None:
            return {
                "state": "INVALIDATED",
                "reason": invalidation_reason,
                "invalidation_type": invalidation_type,
                "invalidation_source": invalidation_source,
                "legacy_invalidation_type": ("STRUCTURE_BREAK" if invalidation_type == "STRUCTURE_INVALIDATED" else
                                             "STOP_BREACH" if invalidation_type == "LIVE_SL_BREACH" else None),
                "invalidation_close": (round(float(invalidation_candle.get("close")), 2)
                                       if invalidation_candle is not None else None),
                "invalidation_price_observed": round(float(invalidation_price), 2)
                                              if invalidation_price is not None else None,
                "invalidation_candle_close_time_ms": (invalidation_candle.get("close_time_ms")
                                                      if invalidation_candle is not None else None),
                "live_ticker_validated": verified_live_ticker,
                "event_age_15m_bars": age, "max_age_15m_bars": int(max_age_bars),
                "event_age_definition": "number_of_closed_15m_bars_after_event_candle; event_candle_age_is_zero",
                "closed_bars_including_event": age + 1,
                "bars_remaining": 0, "eligible_closed_bars_remaining": 0,
            }

        if age >= int(max_age_bars):
            return {
                "state": "EXPIRED",
                "reason": f"Event age đã đạt {int(max_age_bars)} nến 15M đóng sau nến sự kiện; setup hết hạn, cần chờ sự kiện mới.",
                "invalidation_type": None, "invalidation_source": None,
                "legacy_invalidation_type": None, "invalidation_close": None,
                "invalidation_price_observed": None, "invalidation_candle_close_time_ms": None,
                "live_ticker_validated": verified_live_ticker,
                "event_age_15m_bars": age, "max_age_15m_bars": int(max_age_bars),
                "event_age_definition": "number_of_closed_15m_bars_after_event_candle; event_candle_age_is_zero",
                "closed_bars_including_event": age + 1,
                "bars_remaining": 0, "eligible_closed_bars_remaining": 0,
            }

        last_eligible_bar = age == int(max_age_bars) - 1
        return {
            "state": "ACTIVE",
            "display_state": "LAST_ELIGIBLE_BAR" if last_eligible_bar else "ACTIVE",
            "reason": ("Đây là nến 15M hợp lệ cuối cùng; nếu chưa có retest/trigger trước khi nến 15M kế tiếp đóng, setup sẽ EXPIRED."
                       if last_eligible_bar else "Sự kiện còn hiệu lực; tiếp tục chờ điều kiện Entry."),
            "invalidation_type": None, "invalidation_source": None,
            "legacy_invalidation_type": None, "invalidation_close": None,
            "invalidation_price_observed": None, "invalidation_candle_close_time_ms": None,
            "live_ticker_validated": verified_live_ticker,
            "event_age_15m_bars": age, "max_age_15m_bars": int(max_age_bars),
            "event_age_definition": "number_of_closed_15m_bars_after_event_candle; event_candle_age_is_zero",
            "closed_bars_including_event": age + 1,
            "bars_remaining": max(0, int(max_age_bars) - age - 1),
            "eligible_closed_bars_remaining": max(0, int(max_age_bars) - age - 1),
            "expires_on_next_15m_close": bool(last_eligible_bar),
        }

    @staticmethod
    def _build_no_retest_continuation_plan(
        direction, trigger_price, live_price, latest_candle, atr, stop_loss,
        take_profit_1, take_profit_2=None, *, target_source=None, trigger_confirmed=False,
        retest_confirmed=False, retest_zone_touched=False,
        follow_through_candle_seen=False, setup_invalidated=False,
        setup_expired=False, structure_flow_permission=False,
        daily_permission=True, live_quote_valid=False,
        target_reached_before_entry=False, min_rr=1.20,
        min_extension_atr=0.12, max_extension_atr=0.85,
    ):
        """Evaluate a distinct continuation route when a closed trigger never retests.

        Entry uses the current fresh execution quote, never the old trigger price.
        RR is recalculated from that quote. Existing 1H/4H, Spot/Futures and Daily
        permission gates remain mandatory; this route never sends an exchange order.
        """
        direction = str(direction or "").upper()
        if direction not in ("LONG", "SHORT"):
            direction = "SHORT"
        is_long = direction == "LONG"

        def number(value):
            try:
                parsed = float(value)
                return parsed if math.isfinite(parsed) else None
            except (TypeError, ValueError):
                return None

        trigger = number(trigger_price)
        live = number(live_price)
        atr_value = number(atr)
        stop = number(stop_loss)
        target = number(take_profit_1)
        target2 = number(take_profit_2)
        candle = latest_candle if isinstance(latest_candle, dict) else {}
        candle_open = number(candle.get("open"))
        candle_close = number(candle.get("close"))

        plan = {
            "status": "WAIT_TRIGGER", "phase": "CONTINUATION",
            "direction": direction, "entry": None, "entry_reference": live,
            "entry_min": None, "entry_max": None, "stop_loss": stop,
            "take_profit_1": target, "take_profit_2": target2,
            "target_source": target_source,
            "risk_reward_1": None, "progress_atr": None,
            "trigger_price": trigger, "live_execution_reference": live,
            "latest_closed_15m_close": candle_close,
            "trigger_closed_15m_confirmed": bool(trigger_confirmed),
            "trigger_retest_confirmed": bool(retest_confirmed),
            "retest_zone_touched": bool(retest_zone_touched),
            "entry_permission_confirmed": bool(structure_flow_permission),
            "daily_entry_permission": bool(daily_permission),
            "daily_gate_reason": None if daily_permission else "DAILY_ENTRY_PERMISSION_BLOCKED",
            "plan_quality": "NO_VALID_TP_RR", "entry_readiness": "WAIT_TRIGGER",
            "execution_reason": "",
        }

        def resolved(state, reason):
            plan["status"] = state
            plan["entry_readiness"] = state
            plan["execution_reason"] = reason
            plan["trigger"] = reason
            return plan

        if setup_invalidated:
            return resolved("INVALIDATED", "Setup đã bị vô hiệu bởi nến đóng hoặc SL; không dùng lại.")
        if not trigger_confirmed:
            if setup_expired:
                return resolved("EXPIRED_NO_TRIGGER", "Setup hết hạn trước khi có nến 15M đóng xác nhận trigger.")
            return resolved("WAIT_TRIGGER", "Chờ nến 15M đóng xác nhận trigger; live touch không đủ.")
        if retest_confirmed:
            return resolved("RETEST_ROUTE_CONFIRMED", "Đã có retest hợp lệ; sử dụng đường Confirmed Entry, không dùng Continuation.")
        if target_reached_before_entry:
            return resolved("MISSED_CONTINUATION", "TP1 đã bị chạm trước khi Entry hợp lệ; không đuổi theo nhịp đã chạy.")
        if setup_expired:
            state = "EXPIRED_RETEST_NO_HOLD" if retest_zone_touched else "EXPIRED_NO_RETEST"
            return resolved(state, "Hết cửa sổ setup mà chưa có retest/Entry hợp lệ; ghi nhận nhịp bị bỏ lỡ, chờ sự kiện mới.")
        if not structure_flow_permission:
            return resolved("WAIT_STRUCTURE_FLOW", "Trigger đã đóng xác nhận nhưng cấu trúc 1H/4H và Spot/Futures chưa cùng hỗ trợ.")
        if not daily_permission:
            return resolved("BLOCKED_DAILY_PERMISSION", "Daily bias/turn gate chưa cấp quyền cho hướng giao dịch này.")
        if not live_quote_valid or live is None:
            return resolved("WAIT_LIVE_PRICE", "Chưa có Binance USD-M Futures ticker còn fresh để tính Entry thực tế.")
        if retest_zone_touched:
            return resolved("RETEST_TOUCHED_NO_HOLD", "Giá đã chạm lại vùng retest nhưng chưa đóng giữ đúng hướng; chờ xác nhận mới.")
        if (not follow_through_candle_seen or candle_open is None or candle_close is None
                or trigger is None or atr_value is None or atr_value <= 0):
            return resolved("WAIT_FOLLOW_THROUGH", "Cần thêm ít nhất một nến 15M đóng sau trigger để xác nhận continuation.")
        candle_continues = (
            candle_close < candle_open and candle_close < trigger if not is_long
            else candle_close > candle_open and candle_close > trigger
        )
        if not candle_continues:
            return resolved("WAIT_FOLLOW_THROUGH", "Nến 15M gần nhất chưa đóng tiếp diễn theo hướng trigger.")
        progress = (trigger - live) / atr_value if not is_long else (live - trigger) / atr_value
        plan["progress_atr"] = round(progress, 3)
        if progress < float(min_extension_atr):
            return resolved("WAIT_EXTENSION", "Giá mới rời trigger chưa đủ xa; tránh vào trước khi có continuation rõ.")
        if progress > float(max_extension_atr):
            return resolved("OVEREXTENDED_NO_CHASE", "Giá đã chạy quá xa trigger theo ATR; không đuổi giá, chờ pullback/setup mới.")
        if stop is None or target is None:
            return resolved("NO_VALID_TP_RR", "Thiếu Stop Loss hoặc TP1 ở phía trước Entry thực tế.")
        risk = (stop - live) if not is_long else (live - stop)
        reward = (live - target) if not is_long else (target - live)
        if risk <= 0 or reward <= 0:
            return resolved("NO_VALID_TP_RR", "Entry thực tế không còn nằm giữa Stop Loss và TP1; không tạo kế hoạch.")
        rr = reward / risk
        plan["risk_reward_1"] = round(rr, 2)
        if rr < float(min_rr):
            return resolved("NO_VALID_TP_RR", f"RR tại giá live chỉ {rr:.2f}R, thấp hơn ngưỡng {float(min_rr):.2f}R; không đuổi.")
        plan.update({
            "status": "CONTINUATION_ENTRY_READY",
            "entry_readiness": "ENTRY_READY",
            "entry": round(live, 2),
            "entry_min": round(live, 2),
            "entry_max": round(live, 2),
            "plan_quality": "PLAN_VALID",
            "execution_reason": "Continuation 15M đã đóng theo hướng trigger, không chạm lại vùng retest; Entry/RR đã tính lại theo live ticker. Kiểm tra spread trước khi thực hiện.",
            "trigger": "CONTINUATION ENTRY · trigger 15M đã đóng xác nhận + follow-through riêng + không retest + Daily/MTF/flow permission + live RR đạt chuẩn.",
        })
        return plan

    @staticmethod
    def _resolve_signal_lifecycle(*, invalidated=False, expired=False,
                                  trigger_closed=False, retest_confirmed=False,
                                  entry_ready=False, permission_confirmed=False,
                                  confirmed_status=None, early_status=None):
        """Resolve structural signal lifecycle independently from Entry Permission.

        A closed trigger advances the signal even when HTF/flow permission is still
        blocked. Retest completion with a blocked gate becomes WAIT_PERMISSION.
        """
        if invalidated:
            return "INVALIDATED"
        if expired:
            return "EXPIRED"
        if entry_ready:
            return "ENTRY_READY"
        if trigger_closed and not retest_confirmed:
            return "TRIGGERED_WAIT_RETEST"
        if trigger_closed and retest_confirmed and not permission_confirmed:
            return "TRIGGERED_WAIT_PERMISSION"
        if (trigger_closed and retest_confirmed and permission_confirmed and
                confirmed_status == "CONFIRMED_ENTRY_WAIT_LIVE_PRICE"):
            return "TRIGGERED_WAIT_LIVE_PRICE"
        if confirmed_status == "CONFIRMED_ENTRY_WAIT_RETEST":
            return "TRIGGERED_WAIT_RETEST"
        if (early_status == "EARLY_ENTRY_WAIT_LIVE_PRICE" or
                confirmed_status == "CONFIRMED_ENTRY_WAIT_LIVE_PRICE"):
            return "SETUP_ARMED"
        if (confirmed_status == "CONFIRMED_ENTRY_WAIT_TRIGGER" or
                early_status in ("EARLY_ENTRY_ARMED", "EARLY_ENTRY_WAIT_RETEST")):
            return "SETUP_ARMED"
        if confirmed_status == "CONFIRMED_ENTRY_READY" or early_status == "EARLY_ENTRY_READY":
            return "SETUP_ARMED"
        return "WAIT_SETUP"

    @staticmethod
    def _pre_alert_display_label(pre_alert):
        """Render location-only watches distinctly from evidence-backed reversal alerts."""
        state = str((pre_alert or {}).get("state") or "WAIT").upper()
        if state == "PRE_REVERSAL_ALERT":
            return "PRE-REVERSAL ALERT"
        if state == "OBSERVATION_ZONE":
            return "OBSERVATION ZONE"
        if state == "WATCHING":
            return "WATCH ZONE"
        return "PRE-ALERT"

    @staticmethod
    def _pre_alert_candidate_explanation(pre_alert, candidate):
        """Explain the distinction between observation, micro-break and reversal alert."""
        pre_alert = pre_alert if isinstance(pre_alert, dict) else {}
        candidate = candidate if isinstance(candidate, dict) else {}
        pre_state = str(pre_alert.get("state") or "WAIT").upper()
        candidate_state = str(candidate.get("state") or "WAIT").upper()
        candidate_gate = str(candidate.get("candidate_gate_state") or candidate_state).upper()
        score = int(pre_alert.get("score") or 0)
        trigger = candidate.get("entry_trigger")
        trigger_text = (f"{chr(36)}{float(trigger):,.2f}" if trigger is not None else "micro trigger")

        if candidate_state == "OBSERVATION_ZONE" and candidate_gate == "WAIT_MICRO_TRIGGER":
            return (f"OBSERVATION ZONE · candidate chưa được nâng cấp; đang chờ nến 15M đóng vượt {trigger_text}. "
                    "Live touch hoặc râu nến đơn lẻ không đủ để chuyển thành Early Candidate.")
        if pre_state == "OBSERVATION_ZONE":
            return (f"OBSERVATION ZONE · {pre_alert.get('score', 0)}/100 chỉ phản ánh vị trí/thanh khoản và bối cảnh flow; "
                    "không xác nhận đảo chiều hoặc quyền Entry.")
        if pre_state == "WATCHING":
            return "WATCH ZONE chỉ là mức theo dõi vị trí; không có tín hiệu đảo chiều hoặc quyền Entry."
        if pre_state == "PRE_REVERSAL_ALERT" and candidate_gate == "WAIT_MICRO_TRIGGER":
            return (f"PRE-ALERT {score}/100 là cảnh báo vị trí + bằng chứng sớm; "
                    f"candidate vẫn là OBSERVATION ZONE cho đến khi nến 15M đóng vượt {trigger_text}. "
                    "PRE-ALERT không phải Entry và không tự kích hoạt lệnh.")
        if pre_state == "PRE_REVERSAL_ALERT" and candidate_state == "EARLY_CANDIDATE_TRIGGERED":
            return (f"PRE-ALERT {score}/100 là cảnh báo; Early Candidate đã có nến 15M đóng vượt micro trigger. "
                    "Đây vẫn là candidate sớm, chưa thay thế xác nhận cấu trúc xu hướng lớn hoặc retest.")
        return ("PRE-ALERT đánh giá vị trí và bằng chứng cảnh báo; Early Candidate chỉ xuất hiện sau phản ứng 15M đã đóng "
                "và micro-range break. Retest/Entry vẫn là bước xác nhận riêng.")

    @staticmethod
    def _nearest_pre_alert(pre_alerts):
        """Return the nearest valid location/flow alert, independently of armed setups."""
        candidates = []
        for side in ("LONG", "SHORT"):
            item = (pre_alerts or {}).get(side) or {}
            state = str(item.get("state") or "WAIT").upper()
            distance = item.get("distance_pct")
            level = item.get("level")
            if distance is None or level is None or state in {
                "WAIT", "WAIT_LOCATION", "WAIT_DATA", "WAIT_ENTRY_VALIDATION", "NONE"
            }:
                continue
            try:
                candidates.append({
                    "side": side, "state": state, "level": float(level),
                    "distance_pct": float(distance), "score": int(item.get("score") or 0),
                    "pattern": item.get("spring_utad_watch"),
                })
            except (TypeError, ValueError):
                continue
        if not candidates:
            return {"side": None, "state": "NONE", "level": None,
                    "distance_pct": None, "score": 0, "pattern": None}
        # Nearest location first; higher alert score breaks an equal-distance tie.
        return min(candidates, key=lambda x: (x["distance_pct"], -x["score"]))

    @classmethod
    def _apply_setup_priority(cls, result, price, daily_alerts=None, daily_bias=None):
        """Rank only Daily-permitted plans; keep counter-direction events for audit.

        A PLAN_VALID label only means TP1/RR are mathematically acceptable. It does
        not mean the retest/trigger has happened or that an order may be placed.
        Opposite-side PRE-ALERTs overlapping a structural setup are surfaced as a
        zone conflict, but are not promoted into a second trade setup.
        """
        candidates = []
        watch_only = []
        daily_suppressed = []
        price_value = float(price) if price is not None else None
        pre_alerts = result.get("pre_alerts") or {}
        daily_alerts = daily_alerts or result.get("daily_alerts") or {}

        def valid_plan(plan):
            tp1 = plan.get("take_profit_1")
            rr = plan.get("risk_reward_1")
            try:
                return tp1 is not None and rr is not None and math.isfinite(float(rr)) and float(rr) >= 1.20
            except (TypeError, ValueError):
                return False

        for side in ("LONG", "SHORT"):
            item = result.get(side) or {}
            lifecycle = item.get("lifecycle", "WAIT_SETUP")
            expiry = item.get("expiry") or {}
            item["opposing_pre_alert_overlap"] = None
            suppression_reason = (
                daily_reversal_entry_gate_reason(side, daily_bias, daily_alerts)
                if daily_bias is not None else daily_setup_suppression_reason(side, daily_alerts)
            )
            active_lifecycles = (
                "SETUP_ARMED", "TRIGGERED_WAIT_RETEST", "TRIGGERED_WAIT_PERMISSION",
                "TRIGGERED_WAIT_LIVE_PRICE", "ENTRY_READY",
            )
            if suppression_reason and item.get("signal") and lifecycle in active_lifecycles:
                item["daily_entry_permission"] = False
                item["daily_gate_reason"] = suppression_reason
                item["daily_turn_gate"] = suppression_reason
                item["daily_turn_gate_state"] = f"AUDIT_ONLY_SUPPRESSED_BY_{suppression_reason.replace(' ', '_')}"
                for phase_name in ("early", "confirmed", "continuation"):
                    plan = item.get(phase_name)
                    if isinstance(plan, dict):
                        plan["daily_entry_permission"] = False
                        plan["daily_gate_reason"] = suppression_reason
                        if phase_name == "continuation" and plan.get("status") == "CONTINUATION_ENTRY_READY":
                            plan["status"] = "BLOCKED_DAILY_PERMISSION"
                            plan["entry_readiness"] = "BLOCKED_DAILY_PERMISSION"
                            plan["execution_reason"] = "Daily gate chặn Continuation Entry: " + suppression_reason
                item["raw_entry_readiness"] = item.get("entry_readiness")
                item["raw_execution_eligibility"] = item.get("execution_eligibility")
                item["raw_plan_quality"] = item.get("plan_quality")
                item["priority_rank"] = None
                item["priority_role"] = "AUDIT_ONLY_SUPPRESSED"
                item["distance_to_next_action_pct"] = None
                item["execution_eligibility"] = "AUDIT_ONLY"
                item["entry_readiness"] = f"SUPPRESSED_BY_{suppression_reason.replace(' ', '_')}"
                item["opposing_pre_alert_overlap"] = None
                daily_suppressed.append({
                    "side": side, "reason": suppression_reason,
                    "signal": item.get("signal"), "lifecycle": lifecycle,
                    "event_age_15m_bars": expiry.get("event_age_15m_bars", item.get("event_age_15m_bars")),
                })
                continue
            item.pop("daily_turn_gate", None)
            item.pop("daily_turn_gate_state", None)
            item["daily_entry_permission"] = True
            item["daily_gate_reason"] = None
            if (not item.get("signal") or lifecycle not in
                    ("SETUP_ARMED", "TRIGGERED_WAIT_RETEST", "TRIGGERED_WAIT_PERMISSION", "TRIGGERED_WAIT_LIVE_PRICE", "ENTRY_READY")):
                item["priority_rank"] = None
                item["priority_role"] = "INACTIVE"
                item["distance_to_next_action_pct"] = None
                missed_move = lifecycle == "TARGET_REACHED_BEFORE_ENTRY"
                item["plan_quality"] = "TARGET_REACHED_BEFORE_ENTRY" if missed_move else "INACTIVE"
                item["execution_eligibility"] = "INACTIVE"  # backward-compatible alias
                item["entry_readiness"] = "TARGET_REACHED_BEFORE_ENTRY" if missed_move else "INACTIVE"
                if missed_move:
                    item["watch_only_reason"] = "TP1 đã bị chạm trước khi Entry hợp lệ; setup cũ bị khóa, không dùng lại vùng Entry/SL/TP."
                item["opposing_pre_alert_overlap"] = None
                continue

            early = item.get("early") or {}
            confirmed = item.get("confirmed") or {}
            continuation = item.get("continuation") or {}
            early_status = early.get("status")
            confirmed_status = confirmed.get("status")
            early_gate_reason = (
                daily_reversal_entry_gate_reason(side, daily_bias, daily_alerts, "early")
                if daily_bias is not None else daily_setup_suppression_reason(side, daily_alerts)
            )
            confirmed_gate_reason = (
                daily_reversal_entry_gate_reason(side, daily_bias, daily_alerts, "confirmed")
                if daily_bias is not None else daily_setup_suppression_reason(side, daily_alerts)
            )
            continuation_gate_reason = (
                daily_reversal_entry_gate_reason(side, daily_bias, daily_alerts, "confirmed")
                if daily_bias is not None else daily_setup_suppression_reason(side, daily_alerts)
            )
            for plan, gate_reason in (
                (early, early_gate_reason),
                (confirmed, confirmed_gate_reason),
                (continuation, continuation_gate_reason),
            ):
                if isinstance(plan, dict):
                    plan["daily_entry_permission"] = not bool(gate_reason)
                    plan["daily_gate_reason"] = gate_reason or None
            if continuation.get("status") == "CONTINUATION_ENTRY_READY" and continuation_gate_reason:
                continuation["status"] = "BLOCKED_DAILY_PERMISSION"
                continuation["entry_readiness"] = "BLOCKED_DAILY_PERMISSION"
                continuation["execution_reason"] = (
                    "Daily gate chặn Continuation Entry: " + continuation_gate_reason
                )

            early_math_valid = valid_plan(early)
            confirmed_math_valid = valid_plan(confirmed)
            continuation_math_valid = valid_plan(continuation)
            early_valid = bool(early_math_valid and not early_gate_reason)
            confirmed_valid = bool(confirmed_math_valid and not confirmed_gate_reason)
            continuation_valid = bool(continuation_math_valid and not continuation_gate_reason)
            continuation_ready = bool(
                continuation_valid and continuation.get("status") == "CONTINUATION_ENTRY_READY"
            )

            # Keep all three execution paths visible; continuation is priced at the
            # current execution quote, not the old breakout trigger.
            item["plan_quality"] = "PLAN_VALID" if (early_valid or confirmed_valid or continuation_valid) else "NO_VALID_TP_RR"
            item["execution_eligibility"] = ("PLAN_VALID" if item["plan_quality"] == "PLAN_VALID"
                                             else "WATCH_ONLY_NO_VALID_TP")  # backward-compatible alias

            early_readiness = early.get("entry_readiness") or early_status or "NOT_AVAILABLE"
            confirmed_readiness = confirmed.get("entry_readiness") or confirmed_status or "NOT_AVAILABLE"
            item["early_entry_readiness"] = early_readiness if early_status else "NOT_APPLICABLE"
            item["confirmed_entry_readiness"] = confirmed_readiness if confirmed_status else "NOT_APPLICABLE"
            item["continuation_entry_readiness"] = continuation.get("entry_readiness") or continuation.get("status") or "NOT_APPLICABLE"

            any_path_ready = bool(
                (early_valid and (early_status == "EARLY_ENTRY_READY" or early_readiness == "ENTRY_READY")) or
                (confirmed_valid and (confirmed_status == "CONFIRMED_ENTRY_READY" or confirmed_readiness == "ENTRY_READY")) or
                continuation_ready
            )
            if any_path_ready:
                item["entry_readiness"] = "ENTRY_READY"
            elif early_valid or confirmed_valid:
                item["entry_readiness"] = "WAIT_CONDITIONS"
            else:
                item["entry_readiness"] = "WATCH_ONLY_NO_VALID_TP"
            item["entry_path_summary"] = (
                f"EARLY {item['early_entry_readiness']} · CONFIRMED {item['confirmed_entry_readiness']} · "
                f"CONTINUATION {item['continuation_entry_readiness']}"
            )

            item["watch_only_reason"] = (None if item["plan_quality"] == "PLAN_VALID" else
                "Không có TP1/RR hợp lệ (RR tối thiểu 1.20R); chỉ theo dõi, không coi là kế hoạch Entry có thể thực hiện.")

            if not early_valid and not confirmed_valid and not continuation_valid:
                blocked_plan_reason = (
                    early_gate_reason if early_math_valid and early_gate_reason else
                    confirmed_gate_reason if confirmed_math_valid and confirmed_gate_reason else
                    continuation_gate_reason if continuation_math_valid and continuation_gate_reason else None
                )
                if blocked_plan_reason:
                    item["daily_entry_permission"] = False
                    item["daily_gate_reason"] = blocked_plan_reason
                    item["daily_turn_gate"] = blocked_plan_reason
                    item["daily_turn_gate_state"] = f"AUDIT_ONLY_SUPPRESSED_BY_{blocked_plan_reason.replace(' ', '_')}"
                    item["raw_entry_readiness"] = item.get("entry_readiness")
                    item["raw_execution_eligibility"] = item.get("execution_eligibility")
                    item["raw_plan_quality"] = item.get("plan_quality")
                    item["priority_rank"] = None
                    item["priority_role"] = "AUDIT_ONLY_SUPPRESSED"
                    item["distance_to_next_action_pct"] = None
                    item["execution_eligibility"] = "AUDIT_ONLY"
                    item["entry_readiness"] = f"SUPPRESSED_BY_{blocked_plan_reason.replace(' ', '_')}"
                    daily_suppressed.append({
                        "side": side, "reason": blocked_plan_reason,
                        "signal": item.get("signal"), "lifecycle": lifecycle,
                        "event_age_15m_bars": expiry.get("event_age_15m_bars", item.get("event_age_15m_bars")),
                    })
                    continue
                item["priority_rank"] = None
                item["priority_role"] = "WATCH_ONLY"
                item["distance_to_next_action_pct"] = None
                watch_only.append({
                    "side": side, "role": "WATCH_ONLY_NO_VALID_TP",
                    "reason": item["watch_only_reason"],
                    "event_age_15m_bars": int(item.get("event_age_15m_bars", 0) or 0),
                    "bars_remaining": expiry.get("bars_remaining"),
                })
                continue

            # Build valid plan routes, ranking maturity before proximity.
            route_options = []
            if early_valid:
                if early_status == "EARLY_ENTRY_READY":
                    route_options.append((3, "EARLY", "ENTRY_READY_CHECK_SPREAD", price_value, price_value))
                else:
                    route_options.append((1, "EARLY", "EARLY_RETEST",
                                          early.get("entry_min"), early.get("entry_max")))
            if continuation_ready:
                route_options.append((
                    3, "CONTINUATION", "CONTINUATION_ENTRY_READY",
                    continuation.get("entry"), continuation.get("entry"),
                ))
            if confirmed_valid:
                if confirmed_status == "CONFIRMED_ENTRY_READY":
                    route_options.append((3, "CONFIRMED", "ENTRY_READY_CHECK_SPREAD", price_value, price_value))
                elif confirmed.get("trigger_closed_15m_confirmed") and not confirmed.get("trigger_retest_confirmed"):
                    route_options.append((2, "CONFIRMED", "CONFIRMED_RETEST",
                                          confirmed.get("retest_min"), confirmed.get("retest_max")))
                elif (confirmed.get("trigger_closed_15m_confirmed") and confirmed.get("trigger_retest_confirmed")
                      and not confirmed.get("entry_permission_confirmed")):
                    route_options.append((2, "CONFIRMED", "ENTRY_PERMISSION", price_value, price_value))
                elif confirmed_status == "CONFIRMED_ENTRY_WAIT_LIVE_PRICE":
                    route_options.append((2, "CONFIRMED", "LIVE_PRICE_REVALIDATION", price_value, price_value))
                elif confirmed_status == "CONFIRMED_ENTRY_WAIT_RETEST":
                    route_options.append((2, "CONFIRMED", "CONFIRMED_RETEST",
                                          confirmed.get("retest_min"), confirmed.get("retest_max")))
                elif confirmed_status == "CONFIRMED_ENTRY_WAIT_TRIGGER":
                    route_options.append((1, "CONFIRMED", "CONFIRMED_TRIGGER",
                                          confirmed.get("entry"), confirmed.get("entry")))
                else:
                    route_options.append((0, "CONFIRMED", "WAIT_CONFIRMATION",
                                          confirmed.get("entry"), confirmed.get("entry")))

            scored_routes = []
            for route_tier, route_path, route_action, route_min, route_max in route_options:
                route_distance = None
                if price_value is not None and route_min is not None and route_max is not None and price_value > 0:
                    lo, hi = sorted((float(route_min), float(route_max)))
                    route_distance = 0.0 if lo <= price_value <= hi else min(abs(price_value-lo), abs(price_value-hi)) / price_value * 100.0
                scored_routes.append((route_tier, route_distance, route_path, route_action))
            scored_routes.sort(key=lambda r: (r[0], -(r[1] if r[1] is not None else 999.0)), reverse=True)
            tier, distance_pct, path, action = scored_routes[0]
            proximity_score = (max(0.0, 20.0 - min(20.0, distance_pct * 20.0))
                                if distance_pct is not None else 0.0)
            base_priority_score = round(tier * 25.0 + proximity_score, 1)
            urgency = calculate_setup_priority_urgency(
                expiry, action, tier, base_priority_score
            )
            age = int(item.get("event_age_15m_bars", 0) or 0)
            item["priority_urgency"] = urgency["urgency_state"]
            item["priority_score"] = urgency["priority_score"]
            item["expiry_priority_penalty"] = urgency["expiry_priority_penalty"]
            candidates.append({
                "side": side, "path": path, "tier": urgency["effective_tier"],
                "base_tier": urgency["base_tier"],
                "priority_score": urgency["priority_score"],
                "base_priority_score": urgency["base_score"],
                "expiry_priority_penalty": urgency["expiry_priority_penalty"],
                "urgency_state": urgency["urgency_state"],
                "expiry_state": urgency["expiry_state"],
                "expires_on_next_15m_close": urgency["expires_on_next_15m_close"],
                "distance_to_next_action_pct": round(distance_pct, 3) if distance_pct is not None else None,
                "next_action": action, "event_age_15m_bars": age,
                "bars_remaining": urgency["bars_remaining"],
            })

        candidates.sort(key=lambda x: (x["tier"], x["priority_score"],
                                       -x["event_age_15m_bars"]), reverse=True)
        conflicting = len(candidates) > 1
        for index, candidate in enumerate(candidates, start=1):
            side = candidate["side"]
            item = result[side]
            item["priority_rank"] = index
            item["priority_role"] = "PRIORITY_CANDIDATE" if index == 1 else "SECONDARY"
            item["priority_path"] = candidate["path"]
            item["distance_to_next_action_pct"] = candidate["distance_to_next_action_pct"]
            candidate["rank"] = index
            candidate["role"] = item["priority_role"]

        if candidates:
            first = candidates[0]
            priority = {
                "side": first["side"], "role": first["role"], "score": first["priority_score"],
                "base_score": first["base_priority_score"],
                "expiry_priority_penalty": first["expiry_priority_penalty"],
                "urgency_state": first["urgency_state"],
                "expiry_state": first["expiry_state"],
                "bars_remaining": first["bars_remaining"],
                "expires_on_next_15m_close": first["expires_on_next_15m_close"],
                "distance_to_next_action_pct": first["distance_to_next_action_pct"],
                "next_action": first["next_action"], "path": first["path"],
            }
        else:
            priority = {
                "side": None,
                "role": "WATCH_ONLY" if watch_only else "AUDIT_ONLY_SUPPRESSED" if daily_suppressed else "NONE",
                "score": 0, "base_score": 0, "expiry_priority_penalty": 0,
                "urgency_state": "NONE", "expiry_state": "UNKNOWN",
                "bars_remaining": None, "expires_on_next_15m_close": False,
                "distance_to_next_action_pct": None,
                "next_action": ("WATCH_ONLY" if watch_only else
                                "WAIT_DAILY_GATE_RELEASE" if daily_suppressed else "WAIT_NEW_EVENT"),
                "path": None,
            }

        if conflicting:
            status = "CONFLICTING_SETUPS"
            conflict_text = ("LONG và SHORT đều có kế hoạch TP/RR hợp lệ; thứ hạng chỉ xác định setup cần chú ý trước, "
                             "không phải tín hiệu chọn hướng hoặc mở đồng thời hai lệnh.")
        elif len(candidates) == 1:
            status = "SINGLE_ACTIVE_SETUP"
            conflict_text = "Chỉ có một setup có kế hoạch TP/RR hợp lệ; Entry vẫn phụ thuộc trigger/retest."
        elif watch_only:
            status = "WATCH_ONLY_SETUPS"
            conflict_text = "Có setup cấu trúc còn hiệu lực nhưng thiếu TP/RR hợp lệ; chỉ theo dõi, không xếp như Entry plan."
        elif daily_suppressed:
            status = ("DAILY_TURN_CONFLICT_NO_ACTIVE_SETUP"
                      if any(x["reason"] == "DAILY TURN CONFLICT" for x in daily_suppressed)
                      else "DAILY_DIRECTION_SUPPRESSED")
            conflict_text = (
                "Không có Active Setup được phép: setup ngược hướng Daily bị hạ xuống AUDIT ONLY "
                + " · ".join(f"{x['side']} suppressed by {x['reason']}" for x in daily_suppressed)
                + "; dữ liệu CHoCH và kế hoạch gốc vẫn được giữ trong Full Report."
            )
        else:
            status = "NO_ACTIVE_SETUP"
            conflict_text = "Không có setup đang Armed; chờ sự kiện mới."

        # Surface an opposite-side PRE-ALERT that points to the same structural zone.
        # It is an alert overlap, not a confirmed opposing setup.
        overlap_rows = []
        opposite_side = {"LONG": "SHORT", "SHORT": "LONG"}
        for candidate in candidates:
            setup_side = candidate["side"]
            setup_item = result.get(setup_side) or {}
            setup_level = setup_item.get("level")
            alert_side = opposite_side[setup_side]
            alert = pre_alerts.get(alert_side) or {}
            alert_state = str(alert.get("state") or "WAIT").upper()
            alert_level = alert.get("level")
            if setup_level is None or alert_level is None or alert_state in {
                "WAIT", "WAIT_LOCATION", "WAIT_DATA", "WAIT_ENTRY_VALIDATION", "NONE"
            }:
                continue
            try:
                setup_level_f = float(setup_level)
                alert_level_f = float(alert_level)
                gap_pct = abs(alert_level_f - setup_level_f) / setup_level_f * 100.0 if setup_level_f else None
            except (TypeError, ValueError):
                continue
            if gap_pct is not None and gap_pct <= cls.OPPOSING_PRE_ALERT_OVERLAP_PCT:
                overlap = {
                    "setup_side": setup_side, "setup_level": setup_level_f,
                    "alert_side": alert_side, "alert_state": alert_state,
                    "alert_level": alert_level_f, "gap_pct": round(gap_pct, 3),
                    "threshold_pct": cls.OPPOSING_PRE_ALERT_OVERLAP_PCT,
                    "classification": "OPPOSING_PRE_ALERT_AT_ACTIVE_SETUP_ZONE",
                }
                overlap_rows.append(overlap)
                setup_item["opposing_pre_alert_overlap"] = overlap

        nearest_pre_alert = cls._nearest_pre_alert(pre_alerts)
        result["active_directions"] = [x["side"] for x in candidates]
        result["watch_only_directions"] = [x["side"] for x in watch_only]
        result["daily_suppressed_directions"] = [x["side"] for x in daily_suppressed]
        result["setup_management"] = {
            "status": status, "active_setup_priority": priority,
            "ranking": candidates, "watch_only": watch_only,
            "daily_suppressed": daily_suppressed,
            "conflicting_setups": conflicting, "conflict_text": conflict_text,
            "nearest_pre_alert": nearest_pre_alert,
            "opposing_pre_alert_overlaps": overlap_rows,
            "expiry_policy": f"Event age window {cls.MAX_REVERSAL_EVENT_LIFETIME_BARS}: event candle age 0; ages 0–{cls.MAX_REVERSAL_EVENT_LIFETIME_BARS-1} eligible; age {cls.MAX_REVERSAL_EVENT_LIFETIME_BARS} EXPIRED",
        }
        result["conflicting_setups"] = conflicting
        return result

    @classmethod
    def _pre_alerts_without_ohlc(cls, price, liquidation, metrics, block_reason):
        """Build conservative CoinGlass-only observation/alert watches when OHLC is unavailable.

        This path intentionally uses the captured Binance chart price, verified liquidation
        zones and fresh parsed Spot/Futures/OI metrics. It NEVER infers wick rejection,
        absorption, exhaustion, Sweep, CHoCH or an Entry without valid closed candle data.
        It preserves location/flow warnings when the OHLC fetch itself is unavailable.
        """
        price_value = float(price) if price is not None else None
        metric_map = {m.get("id"): m for m in (metrics or []) if isinstance(m, dict)}

        def direction(metric_id):
            item = metric_map.get(metric_id) or {}
            if item.get("freshness") != "FRESH" or item.get("status") not in cls.DIRECTIONAL_STATUSES:
                return None
            return item.get("direction")

        spot_ids = ("spot_cvd_15m", "spot_cvd_1h", "spot_cvd_4h", "spot_taker_delta_15m")
        futures_ids = ("futures_cvd_15m", "futures_cvd_1h", "futures_taker_delta_15m")
        spot = {key: direction(key) for key in spot_ids}
        futures = {key: direction(key) for key in futures_ids}
        oi_15m = direction("open_interest_delta_15m")
        long_zones = list((liquidation or {}).get("long_zones") or (liquidation or {}).get("nearest_long_zones") or [])
        short_zones = list((liquidation or {}).get("short_zones") or (liquidation or {}).get("nearest_short_zones") or [])

        def build(side):
            zones = long_zones if side == "LONG" else short_zones
            candidates = []
            if price_value is not None and price_value > 0:
                for zone in zones:
                    # Do not promote unverified coordinates into a PRE-ALERT.
                    # A fresh row is not sufficient if the CoinGlass ROI audit failed.
                    if int(zone.get("verified_range_count") or 0) <= 0:
                        continue
                    lo, hi = zone.get("min_price"), zone.get("max_price")
                    if lo is None or hi is None:
                        continue
                    lo, hi = sorted((float(lo), float(hi)))
                    # A future magnet must remain on its expected side of the live price.
                    if side == "LONG":
                        if lo > price_value:
                            continue
                        edge = min(hi, price_value)
                        dist = max(0.0, (price_value-edge) / price_value * 100.0)
                    else:
                        if hi < price_value:
                            continue
                        edge = max(lo, price_value)
                        dist = max(0.0, (edge-price_value) / price_value * 100.0)
                    if dist <= 1.50:
                        candidates.append((dist, edge, zone))
            if not candidates:
                return {
                    "state": "WAIT_LOCATION", "side": side, "level": None,
                    "level_source": "COINGLASS_LIQUIDATION_ONLY", "distance_pct": None,
                    "score": 0, "absorption": None, "exhaustion": None,
                    "rejection": None, "candle_evidence_available": False,
                    "spring_utad_watch": None, "evidence": [block_reason,
                        "Không có cụm thanh khoản cùng phía trong phạm vi 1.50% để tạo cảnh báo."],
                    "message": "Chưa có vị trí thanh khoản phù hợp; Entry vẫn bị khóa.",
                }
            distance, level, zone = min(candidates, key=lambda x: x[0])
            coverage = int(zone.get("range_count") or len(zone.get("ranges") or []) or 1)
            zone_score = float(zone.get("score") or 0)
            flow_context = classify_pre_reversal_flow_context(
                side, {"spot": spot, "futures": futures},
                price_rejection=False, price_exhaustion=False,
            )
            # Without closed OHLC there can be flow disagreement/context, but never
            # price-confirmed reversal divergence or candle/absorption evidence.
            divergence = False
            evidence = [f"Giá CoinGlass cách cụm thanh khoản {distance:.2f}%"]
            if coverage >= 3:
                evidence.append("Heatmap hội tụ 3 khung")
            elif coverage == 2:
                evidence.append("Heatmap hội tụ 2 khung")
            if zone_score >= 70:
                evidence.append(f"Zone score {zone_score:.0f}/100")
            if flow_context["state"] == "FLOW_DISAGREEMENT":
                evidence.append(
                    f"FLOW DISAGREEMENT: Spot {flow_context['venue_bias']['spot']} vs Futures "
                    f"{flow_context['venue_bias']['futures']}; không phải Reversal Divergence."
                )
            else:
                evidence.append(
                    f"Flow context {flow_context['state']}; chưa có nến đóng nên không xác nhận phân kỳ đảo chiều."
                )
            if oi_15m == "CONTRACTING":
                evidence.append("OI Delta 15m co lại; chưa xác định bên đóng vị thế")
            elif oi_15m == "EXPANDING":
                evidence.append("OI Delta 15m mở rộng; chưa xác định bên mở vị thế")
            evidence.append(block_reason)
            evidence.append("Không có OHLC cùng nền giá: không kết luận wick, absorption, exhaustion, Sweep hay CHoCH.")
            approach_score = (35 if distance <= .50 else 27 if distance <= .75 else
                              18 if distance <= 1.00 else 8)
            if coverage >= 3:
                approach_score += 15
            elif coverage == 2:
                approach_score += 10
            if zone_score >= 70:
                approach_score += 5
            # Flow disagreement and OI are descriptive only in this fallback path.
            # No OHLC means no reversal-flow points and no directional OI points.
            flow_context_score = 0
            reversal_evidence_score = 0
            score = min(55, approach_score)
            if distance <= 1.00:
                state = "OBSERVATION_ZONE"
            else:
                state = "WATCHING"
            display_label = cls._pre_alert_display_label({"state": state})
            return {
                "state": state, "classification": state, "side": side,
                "level": round(float(level), 2),
                "level_source": "COINGLASS_LIQUIDATION_ONLY",
                "distance_pct": round(distance, 3), "score": score,
                "approach_score": min(100, approach_score),
                "reversal_evidence_score": reversal_evidence_score,
                "flow_context_score": min(100, flow_context_score),
                "score_type": "SEPARATED_APPROACH_ONLY_NO_CANDLE_OR_REVERSAL_FLOW_POINTS",
                "absorption": None, "exhaustion": None, "rejection": None,
                "candle_evidence_available": False, "spring_utad_watch": None,
                "confluence_ranges": list(zone.get("ranges") or []),
                "confluence_count": coverage, "evidence": evidence,
                "flow_divergence": False,
                "flow_disagreement": bool(flow_context["venue_disagreement"]),
                "flow_context_state": flow_context["state"],
                "flow_venue_bias": dict(flow_context["venue_bias"]),
                "oi_15m_state": oi_15m,
                "message": (f"{display_label} {side}: vùng thanh khoản CoinGlass "
                            f"{cls._fmt_price(level)} cách giá {distance:.2f}% · "
                            f"approach {approach_score}/55 · flow {flow_context_score}/10; "
                            "chưa có bằng chứng nến đảo chiều, chưa phải Entry."),
                "score_note": "Fallback không có OHLC: chỉ chấm vị trí. Flow disagreement và OI chỉ là bối cảnh, không cộng điểm đảo chiều; không phải xác suất.",
            }

        return {"LONG": build("LONG"), "SHORT": build("SHORT")}

    @classmethod
    def _set_pre_alert_only_mode(cls, result, status, entry_status, reason, price, liquidation, metrics):
        """Set explicit non-entry state while preserving CoinGlass-only observation/pre-alert zones."""
        pre_alerts = cls._pre_alerts_without_ohlc(price, liquidation, metrics, reason)
        for side in ("LONG", "SHORT"):
            result[side] = {
                "status": "WAIT_ENTRY_VALIDATION", "lifecycle": "WAIT_SETUP",
                "signal": None, "level": pre_alerts[side].get("level"),
                "early": None, "confirmed": None,
                "reason": ("Observation Zone / Pre-Alert vẫn hoạt động từ chart/Heatmap; không xác nhận Sweep/CHoCH/Entry "
                           "khi OHLC thiếu hoặc không hợp lệ."),
            }
        result.update(
            prediction_radar=cls._build_prediction_radar([], [], [], price, [], [], {}, {}, []),
            data_status=status, pre_alerts=pre_alerts,
            entry_validation_status=entry_status,
            early_reversal_candidates={side: {
                "state": "BLOCKED_NO_COMMON_OHLC", "side": side, "score": 0,
                "entry_trigger": None, "invalidation": None, "take_profit_1": None,
                "risk_reward_1": None, "execution_eligibility": "BLOCKED",
                "reason": "Chưa có OHLC 15M trên cùng nền giá; chỉ duy trì CoinGlass Pre-Alert, không tạo trigger nến giả."
            } for side in ("LONG", "SHORT")},
            setup_management={
                "status": "NO_ACTIVE_SETUP", "active_setup_priority": {
                    "side": None, "role": "NONE", "score": 0,
                    "distance_to_next_action_pct": None, "next_action": "WAIT_ENTRY_VALIDATION"},
                "ranking": [], "watch_only": [], "conflicting_setups": False,
                "conflict_text": "Không tạo setup Entry khi OHLC thiếu/lệch; Observation Zone / Pre-Alert CoinGlass được hiển thị riêng.",
                "nearest_pre_alert": cls._nearest_pre_alert(pre_alerts),
                "expiry_policy": f"Event age window {cls.MAX_REVERSAL_EVENT_LIFETIME_BARS}: event candle age 0; ages 0–{cls.MAX_REVERSAL_EVENT_LIFETIME_BARS-1} eligible; age {cls.MAX_REVERSAL_EVENT_LIFETIME_BARS} EXPIRED",
            },
            active_directions=[], conflicting_setups=False,
            reason=reason + " Observation Zone / Pre-Alert CoinGlass vẫn hoạt động; CHoCH/Sweep candle và Entry chính thức bị khóa.",
        )
        return result

    @classmethod
    def _build_early_reversal_candidates(cls, candles, atr, live_price, long_zones, short_zones,
                                         swing_levels, flow_snapshot, oi_snapshot, max_age_bars=2):
        """Find pre-CHoCH reversal candidates from a liquidity reaction + micro trigger.

        This lane is independent of global Directional Flow Score and formal Sweep/CHoCH
        setups. It may publish a conditional trigger before a full swing CHoCH, but never
        calls it a confirmed reversal. It requires same-basis closed OHLC, a touched
        liquidity/swing level, a directional reaction, independent flow/OI context, and
        a forward target with >=1.20R to be considered an actionable candidate.
        """
        def empty(side, state="WAIT", reason="Chưa có phản ứng thanh khoản đủ điều kiện."):
            return {
                "state": state, "side": side, "score": 0, "level": None,
                "distance_pct": None, "entry_trigger": None, "invalidation": None,
                "take_profit_1": None, "take_profit_2": None, "risk_reward_1": None,
                "target_source": None, "execution_eligibility": "WATCH_ONLY",
                "event_age_15m_bars": None, "max_age_15m_bars": int(max_age_bars),
                "trigger_type": "MICRO_RANGE_BREAK_BEFORE_FULL_CHOCH",
                "reason": reason, "evidence": [], "requires_full_choch": False,
            }

        out = {"LONG": empty("LONG"), "SHORT": empty("SHORT")}
        if not candles or len(candles) < 4 or not atr or float(atr) <= 0:
            for side in out:
                out[side] = empty(side, "WAIT_OHLC_WARMUP",
                                  "Không đủ nến 15M đóng hoặc ATR hợp lệ để tìm micro-reversal.")
            return out

        atr = float(atr)
        price_now = float(live_price) if live_price is not None else float(candles[-1]["close"])
        flow_snapshot = flow_snapshot or {}
        spot_values = list((flow_snapshot.get("spot") or {}).values())
        futures_values = list((flow_snapshot.get("futures") or {}).values())
        spot_bull = sum(v == "BULLISH" for v in spot_values)
        spot_bear = sum(v == "BEARISH" for v in spot_values)
        futures_bull = sum(v == "BULLISH" for v in futures_values)
        futures_bear = sum(v == "BEARISH" for v in futures_values)
        divergence = ((spot_bull > 0 and futures_bear > 0) or
                      (spot_bear > 0 and futures_bull > 0))
        oi_state = (oi_snapshot or {}).get("15m")
        oi_contracting = oi_state == "CONTRACTING"
        oi_expanding = oi_state == "EXPANDING"
        touch_tol = max(atr * 0.25, price_now * 0.0010)
        trigger_buffer = max(atr * 0.05, price_now * 0.00015)

        def level_candidates(side, candle):
            zones = long_zones if side == "LONG" else short_zones
            found = []
            candle_close = float(candle["close"])
            for zone in zones or []:
                lo, hi = zone.get("min_price"), zone.get("max_price")
                if lo is None or hi is None:
                    continue
                lo, hi = sorted((float(lo), float(hi)))
                verified = zone.get("verified_range_count")
                if verified is not None and int(verified or 0) <= 0:
                    continue
                if side == "LONG":
                    touched = float(candle["low"]) <= hi + touch_tol and candle_close >= lo - touch_tol
                    level = hi
                else:
                    touched = float(candle["high"]) >= lo - touch_tol and candle_close <= hi + touch_tol
                    level = lo
                if not touched:
                    continue
                distance = abs(candle_close - level) / max(candle_close, 1.0) * 100.0
                if distance > 1.25:
                    continue
                coverage = int(zone.get("range_count") or len(zone.get("ranges") or []) or 1)
                zone_score = float(zone.get("score") or 0)
                loc_score = (20 if distance <= .50 else 14 if distance <= .75 else
                             8 if distance <= 1.00 else 4)
                loc_score += 5 if coverage >= 3 else 3 if coverage == 2 else 0
                loc_score += 3 if zone_score >= 70 else 0
                found.append({"level": level, "distance": distance, "source": "LIQUIDATION_ZONE",
                              "zone": zone, "coverage": coverage, "zone_score": zone_score,
                              "location_score": loc_score})
            for raw in (swing_levels or {}).get(side, []) or []:
                level = float(raw.get("price") if isinstance(raw, dict) else raw)
                if not math.isfinite(level) or level <= 0:
                    continue
                if side == "LONG":
                    touched = float(candle["low"]) <= level + touch_tol and candle_close >= level - touch_tol
                else:
                    touched = float(candle["high"]) >= level - touch_tol and candle_close <= level + touch_tol
                if not touched:
                    continue
                distance = abs(candle_close - level) / max(candle_close, 1.0) * 100.0
                if distance <= 1.25:
                    loc_score = 18 if distance <= .50 else 12 if distance <= .75 else 7
                    found.append({"level": level, "distance": distance, "source": "SWING_LEVEL",
                                  "zone": {}, "coverage": 1, "zone_score": 0,
                                  "location_score": loc_score})
            return found

        def choose_targets(side, entry, stop):
            risk = abs(entry - stop)
            if risk <= 0:
                return None, None, None, None
            raw = []
            if side == "LONG":
                for zone in short_zones or []:
                    value = zone.get("min_price")
                    if value is not None and float(value) > entry:
                        raw.append(float(value))
                raw.extend(float(x.get("price") if isinstance(x, dict) else x)
                           for x in (swing_levels or {}).get("SHORT", [])
                           if float(x.get("price") if isinstance(x, dict) else x) > entry)
                ordered = sorted(set(round(x, 2) for x in raw))
                rr_fn = lambda x: (x - entry) / risk
            else:
                for zone in long_zones or []:
                    value = zone.get("max_price")
                    if value is not None and float(value) < entry:
                        raw.append(float(value))
                raw.extend(float(x.get("price") if isinstance(x, dict) else x)
                           for x in (swing_levels or {}).get("LONG", [])
                           if float(x.get("price") if isinstance(x, dict) else x) < entry)
                ordered = sorted(set(round(x, 2) for x in raw), reverse=True)
                rr_fn = lambda x: (entry - x) / risk
            min_spacing = max(atr * .35, abs(entry) * .0008)
            distinct = []
            for value in ordered:
                if not distinct or abs(value - distinct[-1]) >= min_spacing:
                    distinct.append(value)
            acceptable = [x for x in distinct if 1.20 <= rr_fn(x) <= 3.00]
            if acceptable:
                return (acceptable[0], acceptable[1] if len(acceptable) > 1 else None,
                        "LIQUIDITY_OR_SWING", round(rr_fn(acceptable[0]), 2))
            if not distinct:
                sign = 1 if side == "LONG" else -1
                return (round(entry + sign * 1.5 * risk, 2),
                        round(entry + sign * 2.5 * risk, 2), "R_MULTIPLE_FALLBACK", 1.5)
            return None, None, "TARGETS_OUTSIDE_RR", None

        first_idx = max(1, len(candles) - (int(max_age_bars) + 2))
        for side in ("LONG", "SHORT"):
            selected = None
            for idx in range(len(candles) - 1, first_idx - 1, -1):
                candle, previous = candles[idx], candles[idx - 1]
                recent = candles[max(0, idx - 3):idx + 1]
                opn, high, low, close = (float(candle[k]) for k in ("open", "high", "low", "close"))
                body = max(abs(close - opn), atr * .02)
                candle_range = max(high - low, atr * .02)
                close_loc = (close - low) / candle_range
                lower_wick = max(0.0, min(opn, close) - low)
                upper_wick = max(0.0, high - max(opn, close))
                bodies = [abs(float(c["close"]) - float(c["open"])) for c in recent]
                prior_bodies = bodies[:-1] or bodies
                median_prior = sorted(prior_bodies)[len(prior_bodies)//2] if prior_bodies else body
                body_shrink = body <= max(median_prior * .72, atr * .06)
                down_count = sum(float(c["close"]) < float(c["open"]) for c in recent[-4:])
                up_count = sum(float(c["close"]) > float(c["open"]) for c in recent[-4:])
                failed_long = low < float(previous["low"]) and close > float(previous["low"])
                failed_short = high > float(previous["high"]) and close < float(previous["high"])
                if side == "LONG":
                    rejection = (lower_wick >= body * .65 and close_loc >= .58) or failed_long
                    exhaustion = down_count >= 2 and (body_shrink or rejection)
                    counter_flow = futures_bull > 0 or spot_bull > 0
                    opposing_pressure = spot_bear > 0 or futures_bear > 0
                else:
                    rejection = (upper_wick >= body * .65 and close_loc <= .42) or failed_short
                    exhaustion = up_count >= 2 and (body_shrink or rejection)
                    counter_flow = futures_bear > 0 or spot_bear > 0
                    opposing_pressure = spot_bull > 0 or futures_bull > 0
                contextual_support = divergence or oi_contracting or (counter_flow and opposing_pressure)
                if not (rejection or exhaustion) or not contextual_support:
                    continue
                locations = level_candidates(side, candle)
                if not locations:
                    continue
                location = max(locations, key=lambda x: (x["location_score"], -x["distance"]))
                score = location["location_score"]
                evidence = [f"Phản ứng nến tại {location['source']} {cls._fmt_price(location['level'])}"]
                if rejection:
                    score += 20; evidence.append("Râu từ chối/failed break trên nến 15M đã đóng")
                if exhaustion:
                    score += 12; evidence.append("Áp lực cùng hướng suy yếu/thân nến co lại")
                if divergence:
                    score += 10; evidence.append("Spot/Futures phân kỳ; không cần Directional Flow Score đồng thuận")
                if oi_contracting:
                    score += 5; evidence.append("OI Delta 15M co lại; có thể là đóng vị thế/deleveraging")
                elif oi_expanding:
                    evidence.append("OI Delta 15M mở rộng; chưa xác định bên mở vị thế")
                if counter_flow:
                    evidence.append("Có lực dòng tiền đối ứng; không yêu cầu Spot/Futures đồng thuận toàn phần")
                score = min(100, score)
                if score < 40:
                    continue

                trigger = high + trigger_buffer if side == "LONG" else low - trigger_buffer
                if side == "LONG":
                    support_floor = float(location["zone"].get("min_price", low)) if location["zone"] else low
                    stop = min(low, support_floor) - atr * .10
                else:
                    resistance_ceiling = float(location["zone"].get("max_price", high)) if location["zone"] else high
                    stop = max(high, resistance_ceiling) + atr * .10
                tp1, tp2, target_source, rr = choose_targets(side, trigger, stop)
                actionable = tp1 is not None and rr is not None and rr >= 1.20
                age = len(candles) - 1 - idx
                invalidated = False
                invalid_reason = None
                triggered = False
                for later_candle in candles[idx + 1:]:
                    if side == "LONG":
                        if float(later_candle["low"]) <= stop or float(later_candle["close"]) < float(location["level"]) - atr * .20:
                            invalidated = True
                            invalid_reason = "Nến sau sự kiện phá vùng hỗ trợ/điểm vô hiệu của candidate Long."
                            break
                        if float(later_candle["close"]) > trigger:
                            triggered = True
                    else:
                        if float(later_candle["high"]) >= stop or float(later_candle["close"]) > float(location["level"]) + atr * .20:
                            invalidated = True
                            invalid_reason = "Nến sau sự kiện phá vùng kháng cự/điểm vô hiệu của candidate Short."
                            break
                        if float(later_candle["close"]) < trigger:
                            triggered = True
                if invalidated:
                    state = "INVALIDATED"
                    candidate_gate_state = "INVALIDATED"
                elif age > int(max_age_bars):
                    state = "EXPIRED"
                    candidate_gate_state = "EXPIRED"
                elif not actionable:
                    state = "WATCH_ONLY_NO_VALID_TP"
                    candidate_gate_state = "WATCH_ONLY_NO_VALID_TP"
                elif triggered:
                    state = "EARLY_CANDIDATE_TRIGGERED"
                    candidate_gate_state = "TRIGGER_CONFIRMED"
                else:
                    # Before a CLOSED 15M micro-range break, this is observation only.
                    state = "OBSERVATION_ZONE"
                    candidate_gate_state = "WAIT_MICRO_TRIGGER"
                current_distance = abs(price_now - float(location["level"])) / max(price_now, 1.0) * 100.0
                if invalidated:
                    reason = invalid_reason
                elif age > int(max_age_bars):
                    reason = "Candidate đã quá hạn; chờ phản ứng mới tại vùng thanh khoản."
                elif triggered:
                    reason = "Nến 15M đã đóng vượt micro trigger; candidate sớm được kích hoạt trước full swing CHoCH, vẫn cần quản trị rủi ro và xác nhận tiếp diễn."
                elif actionable:
                    reason = "OBSERVATION ZONE: đã có phản ứng nến 15M và kế hoạch tham chiếu, nhưng chưa nâng thành Early Candidate cho đến khi nến 15M đóng vượt micro trigger."
                else:
                    reason = "Có phản ứng sớm nhưng không có TP1/RR >= 1.20R; chỉ WATCH_ONLY."
                selected = {
                    "state": state, "side": side, "score": score,
                    "level": round(float(location["level"]), 2),
                    "level_source": location["source"],
                    "distance_pct": round(current_distance, 3),
                    "event_close_distance_pct": round(float(location["distance"]), 3),
                    "entry_trigger": round(trigger, 2), "invalidation": round(stop, 2),
                    "take_profit_1": round(tp1, 2) if tp1 is not None else None,
                    "take_profit_2": round(tp2, 2) if tp2 is not None else None,
                    "risk_reward_1": rr, "target_source": target_source,
                    "candidate_gate_state": candidate_gate_state,
                    "micro_trigger_confirmed": bool(triggered),
                    "candidate_qualified": bool(actionable and not invalidated and age <= int(max_age_bars)),
                    "execution_eligibility": ("CONDITIONAL_EARLY_CANDIDATE" if triggered and actionable and not invalidated and age <= int(max_age_bars)
                                              else "OBSERVATION_ONLY" if actionable and not invalidated and age <= int(max_age_bars)
                                              else "WATCH_ONLY"),
                    "event_age_15m_bars": age, "max_age_15m_bars": int(max_age_bars),
                    "trigger_type": "MICRO_RANGE_BREAK_BEFORE_FULL_CHOCH",
                    "triggered": bool(triggered), "requires_full_choch": False,
                    "flow_divergence": bool(divergence), "oi_15m_state": oi_state,
                    "candle_evidence_available": True, "evidence": evidence,
                    "reason": reason,
                    "score_note": "Candidate score là điểm sàng lọc, không phải xác suất đảo chiều.",
                }
                break
            if selected:
                out[side] = selected
            else:
                out[side] = empty(side)
        return out





    @classmethod
    def _build_daily_swing_turn_map(cls, candles_1d, candles_4h=None, candles_1h=None,
                                    flow_snapshot=None, price=None):
        """Detect major 1D turns with a volatility-adaptive, confirmation-only ZigZag."""
        def num(value, default=None):
            try:
                value=float(value)
                return value if math.isfinite(value) else default
            except (TypeError,ValueError,OverflowError):
                return default
        blank={"status":"WAIT_DAILY_OHLC","method":"ADAPTIVE_DAILY_ZIGZAG",
               "threshold_pct":None,"current_leg":"UNRESOLVED","active_extreme":None,
               "retracement_pct":None,"confirmed_turns":[],"confirmed_legs":[],
               "candidate":{"state":"WAIT_DATA","side":None,"score":0,
                            "micro_trigger":None,"invalidation":None},
               "entry_permission":"NEVER_FROM_DAILY_TURN_MAP"}
        rows=list(candles_1d or [])[-365:]
        if len(rows)<40:
            blank["reason"]=f"Chỉ có {len(rows)} nến 1D; cần tối thiểu 40."
            return blank
        h,l,c=[],[],[]
        for row in rows:
            hi,lo,cl=num(row.get("high")),num(row.get("low")),num(row.get("close"))
            if hi is None or lo is None or cl is None or lo<=0 or hi<lo:
                blank["status"]="BLOCKED_INVALID_DAILY_OHLC"
                blank["reason"]="OHLC 1D không hợp lệ trong swing map."
                return blank
            h.append(hi); l.append(lo); c.append(cl)
        tr=[]
        for i in range(len(rows)):
            parts=[h[i]-l[i]]
            if i: parts.extend((abs(h[i]-c[i-1]),abs(l[i]-c[i-1])))
            tr.append(max(parts))
        vol=sorted(tr[i]/max(c[i],1e-9) for i in range(max(1,len(rows)-30),len(rows)))
        mid=len(vol)//2
        atr_pct=vol[mid] if len(vol)%2 else (vol[mid-1]+vol[mid])/2
        threshold=min(.085,max(.045,atr_pct*1.65))
        pivots=[]; direction=0
        hi,hi_i=h[0],0; lo,lo_i=l[0],0
        def add(kind,p,pi,ci):
            rev=((p-l[ci])/p*100) if kind=="HIGH" else ((h[ci]-p)/p*100)
            pivots.append({"type":kind,"price":round(p,2),"index":pi,
                "confirmation_index":ci,"bars_ago":len(rows)-1-pi,
                "confirmation_delay_bars":max(1,ci-pi),
                "confirmation_price":round(c[ci],2),
                "reversal_pct_at_confirmation":round(max(0,rev),2)})
        for i in range(1,len(rows)):
            if direction==0:
                if h[i]>hi: hi,hi_i=h[i],i
                if l[i]<lo: lo,lo_i=l[i],i
                up=lo_i<i and h[i]>=lo*(1+threshold)
                down=hi_i<i and l[i]<=hi*(1-threshold)
                if up and not down:
                    add("LOW",lo,lo_i,i); direction=1; hi,hi_i=h[i],i
                elif down and not up:
                    add("HIGH",hi,hi_i,i); direction=-1; lo,lo_i=l[i],i
            elif direction>0:
                if h[i]>hi: hi,hi_i=h[i],i; continue
                if l[i]<=hi*(1-threshold):
                    add("HIGH",hi,hi_i,i); direction=-1; lo,lo_i=l[i],i
            else:
                if l[i]<lo: lo,lo_i=l[i],i; continue
                if h[i]>=lo*(1+threshold):
                    add("LOW",lo,lo_i,i); direction=1; hi,hi_i=h[i],i
        legs=[]
        for a,b in zip(pivots,pivots[1:]):
            legs.append({"direction":"BULLISH" if b["type"]=="HIGH" else "BEARISH",
                "from_type":a["type"],"to_type":b["type"],"from_price":a["price"],
                "to_price":b["price"],
                "move_pct":round(abs(b["price"]-a["price"])/max(a["price"],1e-9)*100,2),
                "duration_bars":b["index"]-a["index"],
                "confirmation_delay_bars":b["confirmation_delay_bars"]})
        live=num(price,c[-1])
        leg="UP" if direction>0 else "DOWN" if direction<0 else "UNRESOLVED"
        active=hi if direction>0 else lo if direction<0 else None
        active_i=hi_i if direction>0 else lo_i if direction<0 else None
        if direction>0:
            retrace=max(0,(active-live)/active*100); live_extension=max(0,(live-active)/active*100)
            extension_direction="ABOVE" if live_extension>0 else None
            side="SHORT"; opposite="BEARISH"; invalidation=active
        elif direction<0:
            retrace=max(0,(live-active)/active*100); live_extension=max(0,(active-live)/active*100)
            extension_direction="BELOW" if live_extension>0 else None
            side="LONG"; opposite="BULLISH"; invalidation=active
        else:
            retrace=0; live_extension=0; extension_direction=None
            side=None; opposite=None; invalidation=None
        flow=flow_snapshot if isinstance(flow_snapshot,dict) else {}
        spot=flow.get("spot") if isinstance(flow.get("spot"),dict) else {}
        futures=flow.get("futures") if isinstance(flow.get("futures"),dict) else {}
        sv=sum(v==opposite for v in spot.values()) if opposite else 0
        fv=sum(v==opposite for v in futures.values()) if opposite else 0
        try: m4=cls._market_structure(list(candles_4h or []))
        except Exception: m4={}
        try: m1=cls._market_structure(list(candles_1h or []))
        except Exception: m1={}
        s4=m4.get("state","UNKNOWN"); s1=m1.get("state","UNKNOWN")
        opp4=str(s4).startswith(opposite or "NO_SIDE")
        opp1=str(s1).startswith(opposite or "NO_SIDE")
        score=min(100,min(25,int(retrace/max(threshold*100,1e-9)*25))
                  +(20 if opp4 else 0)+(15 if opp1 else 0)
                  +(15 if sv>=2 else 8 if sv else 0)
                  +(15 if fv>=2 else 8 if fv else 0))
        state="NO_ACTIVE_TURN"; trigger=None
        if side and retrace>=max(1.0,threshold*100*.18) and (opp4 or opp1 or (sv and fv)):
            state="EARLY_REVERSAL_CANDIDATE" if opp4 and opp1 and sv and fv else "PRECURSOR_WATCH"
            swings=(m1.get("swing_lows") or []) if side=="SHORT" else (m1.get("swing_highs") or [])
            if swings: trigger=num(swings[-1].get("price"))
        return {"status":"READY","method":"ADAPTIVE_DAILY_ZIGZAG",
            "threshold_pct":round(threshold*100,2),"current_leg":leg,
            "active_extreme":{"type":"HIGH" if direction>0 else "LOW","price":round(active,2),
                "index":active_i,"bars_ago":len(rows)-1-active_i,
                "basis":"LAST_CLOSED_1D_CANDLE"} if active is not None else None,
            "retracement_pct":round(retrace,2),"live_extension_pct":round(live_extension,2),
            "live_extension_direction":extension_direction,
            "last_confirmed_turn":dict(pivots[-1]) if pivots else None,
            "confirmed_turns":[dict(x) for x in pivots[-8:]],"confirmed_legs":legs[-7:],
            "candidate":{"state":state,"side":side,"score":score,"retracement_pct":round(retrace,2),
                "micro_trigger":round(trigger,2) if trigger is not None else None,
                "invalidation":round(invalidation,2) if invalidation is not None and state != "NO_ACTIVE_TURN" else None,
                "reference_level":round(invalidation,2) if invalidation is not None else None,
                "structure_4h":s4,"structure_1h":s1,"spot_opposing_votes":sv,
                "futures_opposing_votes":fv,"entry_permission":"NEVER_FROM_DAILY_TURN_MAP"},
            "entry_permission":"NEVER_FROM_DAILY_TURN_MAP",
            "note":"Pivot xác nhận sau khi đảo chiều đạt ngưỡng volatility; candidate chỉ là radar, không phải Entry."}

    @classmethod
    def _build_daily_liquidity_turn_radar(cls, candles_1d, price, long_zones=None, short_zones=None,
                                          flow_snapshot=None, oi_snapshot=None,
                                          structures=None, metrics=None, candles_15m=None):
        """Detect early 1D liquidity turns using 15m Taker effort vs closed-candle price result.

        Taker Delta is a fresh signed snapshot, not a historical series. Therefore this
        method evaluates its direction against the last three closed 15m candles and
        explicitly does not claim a normalized/absolute aggression-strength reading.
        """
        def num(value, default=None):
            try:
                value = float(str(value).replace(",", "").replace("%", "").strip())
                return value if math.isfinite(value) else default
            except (TypeError, ValueError, OverflowError):
                return default

        def blank(status, reason):
            side_blank = {
                "state": status, "side": None, "level": None, "min_price": None,
                "max_price": None, "distance_pct": None, "zone_ranges": [],
                "daily_reaction": "UNAVAILABLE", "flow_support": {"spot": False, "futures": False},
                "structure_support": {"4h": False, "1h": False}, "effort_result": {"status": "WAIT_DATA"},
                "score": 0, "evidence": [reason],
                "entry_permission": "NEVER_FROM_DAILY_LIQUIDITY_RADAR",
            }
            return {
                "status": status, "TOP": dict(side_blank, side="SHORT"),
                "BOTTOM": dict(side_blank, side="LONG"), "best_side": None,
                "effort_result": {"status": "WAIT_DATA"},
                "entry_permission": "NEVER_FROM_DAILY_LIQUIDITY_RADAR",
                "note": "Liquidation zone là vùng quan sát; cần phản ứng giá, Taker effort/result và cấu trúc.",
            }

        daily = list(candles_1d or [])
        try:
            price_now = float(price)
        except (TypeError, ValueError, OverflowError):
            price_now = None
        if price_now is None or not math.isfinite(price_now) or price_now <= 0:
            return blank("BLOCKED_INVALID_PRICE", "Giá tham chiếu không hợp lệ.")
        if len(daily) < 20:
            return blank("WAIT_DAILY_OHLC", f"Chỉ có {len(daily)} nến 1D; cần tối thiểu 20 nến đóng.")
        for candle in daily[-6:]:
            if any(num(candle.get(key)) is None for key in ("open", "high", "low", "close")):
                return blank("BLOCKED_INVALID_DAILY_OHLC", "OHLC 1D thiếu hoặc không hợp lệ trong 6 nến gần nhất.")

        flow = flow_snapshot if isinstance(flow_snapshot, dict) else {}
        spot = flow.get("spot") if isinstance(flow.get("spot"), dict) else {}
        futures = flow.get("futures") if isinstance(flow.get("futures"), dict) else {}
        oi = oi_snapshot if isinstance(oi_snapshot, dict) else {}
        structure = structures if isinstance(structures, dict) else {}
        metric_map = {str(item.get("id")): item for item in (metrics or []) if isinstance(item, dict)}
        atr = cls._atr(daily) or max(price_now * 0.01, 1.0)
        tolerance = max(atr * 0.12, price_now * 0.001)
        # Daily ATR buffers are intentionally broad for candle acceptance/sweep geometry.
        # Live reclaim is a separate, tightly capped threshold so a high-volatility 1D ATR
        # cannot hide a meaningful ticker reclaim across the liquidation zone.
        live_reclaim_tolerance = max(
            price_now * 0.001,
            min(atr * 0.02, price_now * 0.0025),
        )

        # CVD is kept as a separate confirmation bucket. Taker Delta is not counted
        # again as another independent flow vote because both describe executed flow.
        def flow_status(direction):
            spot_keys = ("spot_cvd_15m", "spot_cvd_1h", "spot_cvd_4h")
            futures_keys = ("futures_cvd_15m", "futures_cvd_1h")
            opposing = "BEARISH" if direction == "BULLISH" else "BULLISH"
            spot_count = sum(spot.get(key) == direction for key in spot_keys)
            futures_count = sum(futures.get(key) == direction for key in futures_keys)
            spot_opposed = sum(spot.get(key) == opposing for key in spot_keys)
            futures_opposed = sum(futures.get(key) == opposing for key in futures_keys)
            spot_htf = spot.get("spot_cvd_1h") == direction or spot.get("spot_cvd_4h") == direction
            futures_htf = futures.get("futures_cvd_1h") == direction
            spot_ok = spot_count >= 2 and spot_htf and spot_count > spot_opposed
            futures_ok = futures_count >= 2 and futures_htf and futures_count > futures_opposed
            spot_requests = any(v == direction for v in spot.values())
            futures_requests = any(v == direction for v in futures.values())
            spot_opposes = any(v == opposing for v in spot.values())
            futures_opposes = any(v == opposing for v in futures.values())
            venue_conflict = (spot_requests and futures_opposes) or (futures_requests and spot_opposes)
            return {
                "spot": bool(spot_ok), "futures": bool(futures_ok),
                "spot_votes": int(spot_count), "futures_votes": int(futures_count),
                "spot_opposing_votes": int(spot_opposed), "futures_opposing_votes": int(futures_opposed),
                "spot_higher_tf": bool(spot_htf), "futures_higher_tf": bool(futures_htf),
                "partial": bool(spot_count or futures_count),
                "conflict": bool(venue_conflict),
            }

        def build_effort_result():
            taker = {}
            for key in ("spot_taker_delta_15m", "futures_taker_delta_15m"):
                item = metric_map.get(key) or {}
                value = num(item.get("value"))
                valid = (
                    item.get("freshness") == "FRESH"
                    and item.get("status") in getattr(cls, "DIRECTIONAL_STATUSES", {"PARSED", "PARSED_COLOR"})
                    and value is not None
                )
                if valid:
                    taker[key] = value

            bars = list(candles_15m or [])[-3:]
            if len(bars) < 3:
                return {
                    "status": "WAIT_15M_OHLC", "timeframe": "15M", "bars": len(bars),
                    "buy_aggression_sources": [], "sell_aggression_sources": [],
                    "buy_exhaustion": False, "sell_exhaustion": False,
                    "sell_absorption": False, "buy_absorption": False,
                    "magnitude_assessment": "DIRECTION_ONLY_NO_HISTORICAL_TAKER_BASELINE",
                    "evidence_quality": "DIRECTIONAL_PROXY_ONLY",
                    "absorption_interpretation": "CANDIDATE_PROXY_NOT_DIRECT_MEASUREMENT",
                    "historical_taker_baseline_available": False,
                    "reason": "Cần 3 nến 15M đã đóng và Taker Delta fresh; chỉ suy luận effort/result theo dấu, không đo magnitude absorption.",
                }
            parsed = []
            for candle in bars:
                values = {key: num(candle.get(key)) for key in ("open", "high", "low", "close")}
                if any(value is None for value in values.values()):
                    return {
                        "status": "BLOCKED_INVALID_15M_OHLC", "timeframe": "15M", "bars": len(bars),
                        "buy_aggression_sources": [], "sell_aggression_sources": [],
                        "buy_exhaustion": False, "sell_exhaustion": False,
                        "sell_absorption": False, "buy_absorption": False,
                        "magnitude_assessment": "DIRECTION_ONLY_NO_HISTORICAL_TAKER_BASELINE",
                        "reason": "OHLC 15M không hợp lệ; không suy diễn absorption/exhaustion.",
                    }
                if values["high"] < max(values["open"], values["close"], values["low"]) or values["low"] > min(values["open"], values["close"]):
                    return {
                        "status": "BLOCKED_INVALID_15M_OHLC", "timeframe": "15M", "bars": len(bars),
                        "buy_aggression_sources": [], "sell_aggression_sources": [],
                        "buy_exhaustion": False, "sell_exhaustion": False,
                        "sell_absorption": False, "buy_absorption": False,
                        "magnitude_assessment": "DIRECTION_ONLY_NO_HISTORICAL_TAKER_BASELINE",
                        "reason": "Hình học OHLC 15M không hợp lệ.",
                    }
                parsed.append(values)

            total_range = sum(max(row["high"] - row["low"], 1e-9) for row in parsed)
            net_move = parsed[-1]["close"] - parsed[0]["open"]
            efficiency = net_move / max(total_range, 1e-9)
            upper_wick = sum(max(0.0, row["high"] - max(row["open"], row["close"])) for row in parsed)
            lower_wick = sum(max(0.0, min(row["open"], row["close"]) - row["low"]) for row in parsed)
            upper_share = upper_wick / max(total_range, 1e-9)
            lower_share = lower_wick / max(total_range, 1e-9)
            last = parsed[-1]
            last_range = max(last["high"] - last["low"], 1e-9)
            last_close_location = (last["close"] - last["low"]) / last_range

            buy_sources = [key for key, value in taker.items() if value > 0]
            sell_sources = [key for key, value in taker.items() if value < 0]
            # Direction-only Taker snapshots have no historical magnitude baseline.
            # Require Spot and Futures to agree; one venue or mixed signs are insufficient.
            buy_aggression_confirmed = (
                "spot_taker_delta_15m" in buy_sources
                and "futures_taker_delta_15m" in buy_sources
                and not sell_sources
            )
            sell_aggression_confirmed = (
                "spot_taker_delta_15m" in sell_sources
                and "futures_taker_delta_15m" in sell_sources
                and not buy_sources
            )
            buy_inefficient = efficiency <= 0.20
            sell_inefficient = efficiency >= -0.20
            top_rejection = upper_share >= 0.18 and last_close_location <= 0.60
            bottom_reclaim = lower_share >= 0.18 and last_close_location >= 0.40
            buy_exhaustion = bool(buy_aggression_confirmed and buy_inefficient)
            sell_exhaustion = bool(sell_aggression_confirmed and sell_inefficient)
            sell_absorption = bool(buy_exhaustion and top_rejection)
            buy_absorption = bool(sell_exhaustion and bottom_reclaim)
            return {
                "status": "READY", "timeframe": "15M", "bars": len(parsed),
                "spot_taker_delta": taker.get("spot_taker_delta_15m"),
                "futures_taker_delta": taker.get("futures_taker_delta_15m"),
                "buy_aggression_sources": buy_sources, "sell_aggression_sources": sell_sources,
                "buy_aggression_confirmed": bool(buy_aggression_confirmed),
                "sell_aggression_confirmed": bool(sell_aggression_confirmed),
                "price_net_change": round(net_move, 4),
                "directional_efficiency": round(efficiency, 4),
                "upper_wick_share": round(upper_share, 4),
                "lower_wick_share": round(lower_share, 4),
                "last_close_location": round(last_close_location, 4),
                "buy_exhaustion": buy_exhaustion,
                "sell_exhaustion": sell_exhaustion,
                "sell_absorption": sell_absorption,
                "buy_absorption": buy_absorption,
                "top_rejection": bool(top_rejection),
                "bottom_reclaim": bool(bottom_reclaim),
                "magnitude_assessment": "DIRECTION_ONLY_NO_HISTORICAL_TAKER_BASELINE",
                "evidence_quality": "DIRECTIONAL_PROXY_ONLY",
                "absorption_interpretation": "CANDIDATE_PROXY_NOT_DIRECT_MEASUREMENT",
                "historical_taker_baseline_available": False,
                "reason": "3 nến 15M đóng: dấu Taker Delta fresh được đối chiếu với hiệu quả giá và wick/reclaim; không có chuỗi Taker lịch sử để đo magnitude hoặc xác nhận absorption trực tiếp.",
            }

        effort = build_effort_result()
        funding = num((metric_map.get("funding_4h") or {}).get("value"))
        trader = str((metric_map.get("top_trader_1h") or {}).get("direction") or "").upper()
        crowding = {
            "SHORT": trader in ("LONG_BIAS", "LEAN_LONG_BIAS") and funding is not None and funding >= 0.01,
            "LONG": trader in ("SHORT_BIAS", "LEAN_SHORT_BIAS") and funding is not None and funding <= -0.01,
        }
        oi_contracting = any(str(oi.get(tf) or "").upper() == "CONTRACTING" for tf in ("15m", "1h", "4h"))

        def build_side(side, zones):
            direction = "BULLISH" if side == "LONG" else "BEARISH"
            reversal_structure = "BULLISH_HH_HL" if side == "LONG" else "BEARISH_LH_LL"
            candidates = []
            recent = daily[-6:]
            for zone in zones or []:
                if not isinstance(zone, dict):
                    continue
                verified = zone.get("verified_range_count")
                try:
                    if verified is None or int(verified) <= 0:
                        continue
                except (TypeError, ValueError):
                    continue
                lo, hi = num(zone.get("min_price")), num(zone.get("max_price"))
                if lo is None or hi is None or lo <= 0 or hi < lo:
                    continue
                coverage = int(zone.get("range_count") or len(zone.get("ranges") or []) or 1)
                zone_score = num(zone.get("score"), 0.0) or 0.0
                if side == "LONG":
                    distance = (max(0.0, price_now-hi) / price_now * 100.0
                                if price_now > hi else
                                max(0.0, lo-price_now) / price_now * 100.0 if price_now < lo else 0.0)
                else:
                    distance = (max(0.0, lo-price_now) / price_now * 100.0
                                if price_now < lo else
                                max(0.0, price_now-hi) / price_now * 100.0 if price_now > hi else 0.0)

                event = None
                touched_index = None
                for offset, candle in enumerate(recent):
                    opn, high = num(candle.get("open")), num(candle.get("high"))
                    low, close = num(candle.get("low")), num(candle.get("close"))
                    if None in (opn, high, low, close):
                        continue
                    if high < lo-tolerance or low > hi+tolerance:
                        continue
                    touched_index = offset
                    candle_range = max(high-low, 1e-9)
                    body = max(abs(close-opn), atr*0.02, 1e-9)
                    close_loc = (close-low)/candle_range
                    upper_wick = max(0.0, high-max(opn, close))
                    lower_wick = max(0.0, min(opn, close)-low)
                    if side == "SHORT":
                        sweep = high > hi+tolerance and close < lo
                        rejection = upper_wick >= body*0.65 and close_loc <= 0.45 and close <= hi+tolerance
                    else:
                        sweep = low < lo-tolerance and close > hi
                        rejection = lower_wick >= body*0.65 and close_loc >= 0.55 and close >= lo-tolerance
                    if sweep or rejection:
                        event = {
                            "index": len(daily)-len(recent)+offset,
                            "close_time_ms": candle.get("close_time_ms"),
                            "sweep_reclaim": bool(sweep), "rejection": bool(rejection),
                            "high": high, "low": low, "close": close,
                        }

                latest_close = num(daily[-1].get("close"))
                accepted = bool(
                    latest_close > hi+tolerance if side == "SHORT"
                    else latest_close < lo-tolerance
                )
                live_reclaimed_after_acceptance = bool(
                    accepted and (
                        (side == "LONG" and price_now > hi+live_reclaim_tolerance)
                        or (side == "SHORT" and price_now < lo-live_reclaim_tolerance)
                    )
                )
                touched = touched_index is not None
                touch_age_1d = (len(recent) - 1 - touched_index) if touched else None
                event_age_1d = (len(daily) - 1 - event["index"]) if event else None
                # Daily ATR tolerance is intentionally NOT reused for 15M zone-touch checks.
                # Use a tight intraday buffer: 0.03%-0.10% of price, or 25% of zone width,
                # whichever is larger before the 0.10% cap.
                intraday_zone_tolerance = min(
                    price_now * 0.001,
                    max(price_now * 0.0003, max(0.0, hi - lo) * 0.25),
                )
                latest_15m = (list(candles_15m or [])[-1] if candles_15m else {})
                latest_15m_high = num(latest_15m.get("high"))
                latest_15m_low = num(latest_15m.get("low"))
                # Distinguish a true trade-through/overlap from a candle merely
                # approaching the pool inside the small tolerance buffer.
                latest_15m_actual_zone_touch = bool(
                    latest_15m_high is not None and latest_15m_low is not None
                    and latest_15m_high >= lo and latest_15m_low <= hi
                )
                latest_15m_near_zone = bool(
                    latest_15m_high is not None and latest_15m_low is not None
                    and latest_15m_high >= lo - intraday_zone_tolerance
                    and latest_15m_low <= hi + intraday_zone_tolerance
                )
                intraday_zone_touch_count = 0
                intraday_near_zone_count = 0
                for intraday_bar in list(candles_15m or [])[-3:]:
                    bar_high, bar_low = num(intraday_bar.get("high")), num(intraday_bar.get("low"))
                    if bar_high is None or bar_low is None:
                        continue
                    if bar_high >= lo and bar_low <= hi:
                        intraday_zone_touch_count += 1
                    if (bar_high >= lo - intraday_zone_tolerance
                            and bar_low <= hi + intraday_zone_tolerance):
                        intraday_near_zone_count += 1
                effort_at_zone = bool(
                    latest_15m_actual_zone_touch and intraday_zone_touch_count >= 1
                )
                if distance > 3.0 and not touched:
                    continue
                fresh_daily_reaction = bool(
                    event is not None and event_age_1d is not None and event_age_1d <= 1
                )
                nearby_fresh_reaction = bool(fresh_daily_reaction and distance <= 1.5)
                nearby_current_touch = bool(touch_age_1d == 0 and distance <= 1.5)
                # Selection priority is execution relevance first: actual 15M interaction,
                # fresh nearby Daily reaction, proximity, then liquidation coverage/quality.
                # An old touch at a distant zone cannot outrank the nearest live pool.
                rank = (
                    1 if effort_at_zone else 0,
                    1 if nearby_fresh_reaction else 0,
                    1 if distance <= 1.0 else 0,
                    1 if nearby_current_touch else 0,
                    -distance,
                    coverage,
                    zone_score,
                )
                candidates.append({
                    "rank": rank, "level": (lo+hi)/2.0, "min_price": lo, "max_price": hi,
                    "distance": distance, "coverage": coverage, "zone_score": zone_score,
                    "ranges": list(zone.get("ranges") or []), "event": event,
                    "touched": touched, "touch_age_1d_bars": touch_age_1d,
                    "event_age_1d_bars": event_age_1d,
                    "effort_at_zone": effort_at_zone,
                    "actual_zone_touch": bool(latest_15m_actual_zone_touch),
                    "near_zone_interaction": bool(latest_15m_near_zone),
                    "intraday_zone_touch_count": intraday_zone_touch_count,
                    "intraday_near_zone_count": intraday_near_zone_count,
                    "intraday_zone_tolerance": round(intraday_zone_tolerance, 2),
                    # Keep acceptance/reclaim evidence attached to its own zone.
                    # A later loop iteration must never overwrite the chosen zone's state.
                    "accepted": bool(accepted),
                    "daily_acceptance_confirmed": bool(accepted),
                    "live_reclaimed_after_acceptance": bool(live_reclaimed_after_acceptance),
                    "live_price": round(price_now, 2),
                    "live_reclaim_tolerance": round(live_reclaim_tolerance, 2),
                })

            if not candidates:
                return {
                    "state": "NO_VERIFIED_LIQUIDITY_ZONE", "side": side,
                    "level": None, "min_price": None, "max_price": None,
                    "distance_pct": None, "zone_ranges": [], "daily_reaction": "NONE",
                    "flow_support": {"spot": False, "futures": False},
                    "structure_support": {"4h": False, "1h": False},
                    "effort_result": dict(effort),
                    "score": 0, "evidence": ["Không có vùng thanh khoản đã xác minh trong 3.0% hoặc được test trong 6 nến 1D gần nhất."],
                    "entry_permission": "NEVER_FROM_DAILY_LIQUIDITY_RADAR",
                }

            chosen = max(candidates, key=lambda item: item["rank"])
            flow_state = flow_status(direction)
            structure_4h = str(structure.get("4h") or "").upper().startswith(reversal_structure)
            structure_1h = str(structure.get("1h") or "").upper().startswith(reversal_structure)
            event = chosen["event"]
            reaction_age_1d = chosen.get("event_age_1d_bars")
            raw_sweep = bool(event and event.get("sweep_reclaim"))
            raw_rejection = bool(event and event.get("rejection"))
            sweep = bool(raw_sweep and reaction_age_1d is not None and reaction_age_1d <= 1)
            rejection = bool(raw_rejection and reaction_age_1d is not None and reaction_age_1d <= 1)
            historical_reaction = bool(raw_sweep or raw_rejection)
            reaction = sweep or rejection
            accepted = bool(chosen["daily_acceptance_confirmed"])
            live_reclaimed_after_acceptance = bool(chosen["live_reclaimed_after_acceptance"])
            live_price_for_zone = chosen.get("live_price")
            live_reclaim_tolerance_for_zone = chosen.get("live_reclaim_tolerance")
            both_flow = flow_state["spot"] and flow_state["futures"]
            one_flow = flow_state["spot"] or flow_state["futures"]
            structure_both = structure_4h and structure_1h
            effort_at_zone = bool(chosen.get("effort_at_zone"))
            near_zone_interaction = bool(chosen.get("near_zone_interaction"))

            if side == "SHORT":
                raw_exhaustion = bool(effort.get("buy_exhaustion"))
                raw_absorption = bool(effort.get("sell_absorption"))
            else:
                raw_exhaustion = bool(effort.get("sell_exhaustion"))
                raw_absorption = bool(effort.get("buy_absorption"))
            # Only an actual 15M OHLC touch can convert effort into at-zone evidence.
            exhaustion = bool(raw_exhaustion and effort_at_zone)
            absorption = bool(raw_absorption and effort_at_zone)
            near_zone_absorption = bool(
                not effort_at_zone and chosen["distance"] <= 1.0 and raw_absorption
            )
            near_zone_exhaustion = bool(
                not effort_at_zone and chosen["distance"] <= 1.0 and raw_exhaustion
            )
            effort_location = (
                "ACTUAL_ZONE_TOUCH" if effort_at_zone else
                "NEAR_ZONE_ONLY" if chosen["distance"] <= 1.0 else
                "NO_ZONE_INTERACTION"
            )
            # A fresh 15M interaction is mandatory; stale 1D touches are context only.
            at_alert_location = (
                effort_at_zone or chosen["distance"] <= 1.0 or chosen.get("touch_age_1d_bars") == 0
            )
            fresh_reaction = bool(reaction and reaction_age_1d is not None and reaction_age_1d <= 1)
            early_absorption = bool(effort_at_zone and at_alert_location and absorption and not accepted)
            confirmed = bool(
                fresh_reaction and absorption and structure_both and both_flow
                and not flow_state.get("conflict") and not accepted
            )

            proximity_points = (15 if chosen["distance"] <= 0.50 else
                                12 if chosen["distance"] <= 1.00 else
                                8 if chosen["distance"] <= 1.75 else 4)
            coverage_points = 12 if chosen["coverage"] >= 3 else 8 if chosen["coverage"] == 2 else 3
            quality_points = 8 if chosen["zone_score"] >= 70 else 4 if chosen["zone_score"] >= 50 else 0
            reaction_points = 25 if sweep else 16 if rejection else 5 if chosen["touched"] else 0
            flow_points = 18 if both_flow else 10 if one_flow else 0
            structure_points = 12 if structure_both else 6 if structure_4h or structure_1h else 0
            effort_points = 20 if absorption else 10 if exhaustion else 0
            context_points = (3 if oi_contracting else 0) + (3 if crowding[side] else 0)
            score = min(100, proximity_points+coverage_points+quality_points+
                        reaction_points+flow_points+structure_points+effort_points+context_points)
            if near_zone_absorption or near_zone_exhaustion:
                # Near-zone effort is context only until a 15M candle actually touches the pool.
                score = min(score, 45)

            retest_distance_pct = 1.5
            reaction_away_from_zone = bool(
                (sweep or rejection) and not effort_at_zone
                and chosen["distance"] > retest_distance_pct
            )
            historical_reaction_away = bool(
                historical_reaction and reaction_age_1d is not None
                and reaction_age_1d > 1 and chosen["distance"] > retest_distance_pct
            )
            if live_reclaimed_after_acceptance:
                state = (
                    "UPSIDE_ACCEPTANCE_THEN_LIVE_RECLAIM_WAIT_1D_CLOSE"
                    if side == "SHORT" else
                    "DOWNSIDE_ACCEPTANCE_THEN_LIVE_RECLAIM_WAIT_1D_CLOSE"
                )
            elif accepted:
                state = "UPSIDE_ACCEPTANCE_CONTINUATION" if side == "SHORT" else "DOWNSIDE_ACCEPTANCE_CONTINUATION"
            elif confirmed:
                state = "TOP_REVERSAL_SETUP_CONFIRMED" if side == "SHORT" else "BOTTOM_REVERSAL_SETUP_CONFIRMED"
            elif early_absorption:
                state = "EARLY_TOP_CANDIDATE" if side == "SHORT" else "EARLY_BOTTOM_CANDIDATE"
            elif near_zone_absorption:
                state = "NEAR_ZONE_ABSORPTION_WATCH"
            elif near_zone_exhaustion:
                state = "NEAR_ZONE_EXHAUSTION_WATCH"
            elif reaction_away_from_zone:
                if sweep:
                    state = "SWEEP_RECLAIM_WAIT_RETEST"
                else:
                    state = "REJECTION_WAIT_RETEST"
            elif historical_reaction_away:
                if raw_sweep:
                    state = "HISTORICAL_SWEEP_RECLAIM_WAIT_RETEST"
                else:
                    state = "HISTORICAL_REJECTION_WAIT_RETEST"
            elif sweep:
                state = "SWEEP_RECLAIM_WAIT_EFFORT_RESULT" if not absorption else "SWEEP_RECLAIM_WAIT_FLOW"
            elif rejection:
                state = "REJECTION_WAIT_EFFORT_RESULT" if not absorption else "REJECTION_WAIT_FLOW"
            elif chosen["touched"] and chosen.get("touch_age_1d_bars") is not None and chosen.get("touch_age_1d_bars") <= 1:
                state = "LIQUIDITY_TEST"
            elif chosen["touched"]:
                state = "HISTORICAL_LIQUIDITY_TOUCH"
            elif chosen["distance"] <= 2.0 and one_flow:
                state = "LOCATION_FLOW_WATCH"
            elif chosen["distance"] <= 1.0 and exhaustion:
                state = "EXHAUSTION_WATCH"
            else:
                state = "LOCATION_ONLY"

            evidence = [
                f"Vùng CoinGlass {chosen['min_price']:.2f}–{chosen['max_price']:.2f} · "
                f"{','.join(str(x).upper() for x in chosen['ranges']) or 'range không ghi nhãn'} · "
                f"cách giá {chosen['distance']:.2f}%",
            ]
            if effort_location == "ACTUAL_ZONE_TOUCH":
                evidence.append(
                    f"15M ACTUAL ZONE TOUCH · {intraday_zone_touch_count} nến chạm vùng "
                    f"(ngưỡng kỹ thuật ±{chosen.get('intraday_zone_tolerance', 0):.2f})."
                )
            elif effort_location == "NEAR_ZONE_ONLY":
                if near_zone_absorption:
                    evidence.append(
                        f"Có dấu hiệu absorption 15M khi còn cách vùng {chosen['distance']:.2f}%, "
                        "nhưng OHLC 15M chưa chạm pool; chỉ là NEAR-ZONE WATCH, không tính absorption tại vùng."
                    )
                elif near_zone_exhaustion:
                    evidence.append(
                        f"Có dấu hiệu exhaustion 15M khi còn cách vùng {chosen['distance']:.2f}%, "
                        "nhưng OHLC 15M chưa chạm pool; chưa phải phản ứng tại vùng."
                    )
                else:
                    evidence.append(
                        f"Giá ở gần pool ({chosen['distance']:.2f}%) nhưng chưa có nến 15M chạm vùng."
                    )
            if chosen["coverage"] >= 2:
                evidence.append(f"Liquidation hội tụ {chosen['coverage']} khung.")
            if near_zone_interaction and not effort_at_zone:
                evidence.append(
                    f"15M ở gần vùng trong buffer ±{chosen.get('intraday_zone_tolerance', 0):.2f}, "
                    "nhưng chưa giao dịch vào liquidation zone; không tính absorption tại vùng."
                )
            if effort_at_zone:
                evidence.append("Nến 15M đã đóng thực sự giao với liquidation zone.")
            if live_reclaimed_after_acceptance:
                evidence.append(
                    f"Nến 1D đã đóng theo hướng acceptance, nhưng LIVE PRICE {price_now:.2f} "
                    f"đã reclaim qua vùng {chosen['min_price']:.2f}–{chosen['max_price']:.2f} "
                    f"(ngưỡng live ±{chosen.get('live_reclaim_tolerance', live_reclaim_tolerance):.2f}); "
                    "chưa có nến 1D đóng xác nhận reclaim, "
                    "không tiếp tục gọi đây là acceptance đang diễn ra."
                )
            elif accepted:
                evidence.append("Nến 1D đóng vượt hoàn toàn vùng theo hướng tiếp diễn; live price chưa reclaim ngược qua vùng.")
            elif fresh_reaction and sweep:
                evidence.append("Nến 1D gần nhất quét vượt biên vùng thanh khoản rồi đóng reclaim trở lại vùng.")
            elif fresh_reaction and rejection:
                evidence.append("Nến 1D gần nhất có wick rejection tại vùng thanh khoản.")
            elif historical_reaction:
                evidence.append(
                    f"Daily sweep/rejection cũ ({reaction_age_1d} nến trước); chỉ là lịch sử, "
                    "chờ giá quay lại vùng và có 15M reaction mới."
                )
            if reaction_away_from_zone:
                evidence.append(
                    f"Giá hiện cách vùng {chosen['distance']:.2f}% (> {retest_distance_pct:.2f}%); "
                    "chuyển sang WAIT_RETEST, không chờ Taker xác nhận tại nơi giá không còn giao dịch."
                )
            elif chosen["touched"]:
                touch_age = chosen.get("touch_age_1d_bars")
                if touch_age is not None and touch_age <= 1:
                    evidence.append("Giá vừa test vùng thanh khoản trong 1–2 nến Daily gần nhất; chờ phản ứng mới.")
                else:
                    evidence.append(
                        f"Vùng chỉ được test cách đây {touch_age} nến Daily; đây là historical touch, "
                        "không phải phản ứng hiện tại. Chờ giá quay lại vùng để xác nhận mới."
                    )
            if effort.get("status") == "READY":
                evidence.append(
                    f"15M effort/result: Spot Taker Δ {effort.get('spot_taker_delta')} · "
                    f"Futures Taker Δ {effort.get('futures_taker_delta')} · "
                    f"price net {effort.get('price_net_change')} · "
                    f"efficiency {effort.get('directional_efficiency')} · "
                    f"upper wick {effort.get('upper_wick_share')} · lower wick {effort.get('lower_wick_share')}."
                )
                if side == "SHORT" and absorption:
                    evidence.append("TOP candidate proxy: Taker mua dương nhưng giá không tiến lên tương xứng; upper-wick/rejection tại vùng gợi ý bên bán hấp thụ lực mua, chưa phải phép đo trực tiếp.")
                elif side == "LONG" and absorption:
                    evidence.append("BOTTOM candidate proxy: Taker bán âm nhưng giá không giảm tương xứng; lower-wick/reclaim tại vùng gợi ý bên mua hấp thụ lực bán, chưa phải phép đo trực tiếp.")
                elif exhaustion:
                    evidence.append("Có dấu hiệu exhaustion theo Taker effort/result nhưng chưa có wick/reclaim đủ xác nhận absorption.")
            else:
                evidence.append("Chưa có đủ dữ liệu Taker Delta fresh + 3 nến 15M đóng; không suy diễn exhaustion/absorption.")
            if flow_state["conflict"]:
                evidence.append(
                    f"Spot/Futures CVD CONFLICT: Spot {flow_state['spot']} ({flow_state['spot_votes']} votes) · "
                    f"Futures {flow_state['futures']} ({flow_state['futures_votes']} votes); "
                    "không công nhận xác nhận đa venue."
                )
            elif flow_state["spot"] or flow_state["futures"]:
                evidence.append(
                    f"Flow CVD {direction}: Spot {flow_state['spot']} ({flow_state['spot_votes']} votes) · "
                    f"Futures {flow_state['futures']} ({flow_state['futures_votes']} votes)."
                )
            if structure_4h or structure_1h:
                evidence.append(f"Cấu trúc theo hướng đảo chiều: 4H {structure_4h} · 1H {structure_1h}.")
            if oi_contracting:
                evidence.append("OI Delta có khung CONTRACTING; chỉ là bối cảnh đóng vị thế, không xác định bên đóng.")
            if crowding[side]:
                evidence.append("Funding + Top Trader cho thấy vị thế crowded ngược hướng đảo chiều dự kiến.")
            if state in ("EARLY_TOP_CANDIDATE", "EARLY_BOTTOM_CANDIDATE"):
                evidence.append("CẢNH BÁO SỚM: absorption xuất hiện tại/ gần vùng thanh khoản; chưa phải Entry và chưa cần chờ đủ CHoCH 4H.")
            elif state in ("TOP_REVERSAL_SETUP_CONFIRMED", "BOTTOM_REVERSAL_SETUP_CONFIRMED"):
                evidence.append("REVERSAL SETUP CONFIRMED: phản ứng vùng + absorption 15M + CVD Spot/Futures + cấu trúc 4H/1H; chưa phải CONFIRMED_DAILY_PIVOT.")
            return {
                "state": state, "side": side,
                "level": round(chosen["level"], 2),
                "min_price": round(chosen["min_price"], 2),
                "max_price": round(chosen["max_price"], 2),
                "distance_pct": round(chosen["distance"], 3),
                "zone_ranges": chosen["ranges"], "zone_coverage": chosen["coverage"],
                "zone_score": round(chosen["zone_score"], 1),
                "daily_reaction": (
                    "SWEEP_RECLAIM" if sweep else
                    "WICK_REJECTION" if rejection else
                    "HISTORICAL_SWEEP_RECLAIM" if raw_sweep else
                    "HISTORICAL_WICK_REJECTION" if raw_rejection else
                    "DAILY_ACCEPTANCE_LIVE_RECLAIM" if live_reclaimed_after_acceptance else
                    "ACCEPTANCE" if accepted else
                    "TEST" if chosen["touched"] else "NONE"
                ),
                "daily_event_index": event.get("index") if event else None,
                "daily_event_close_time_ms": event.get("close_time_ms") if event else None,
                "reaction_age_1d_bars": reaction_age_1d,
                "daily_reaction_fresh": bool(fresh_reaction),
                "daily_acceptance_confirmed": bool(accepted),
                "live_reclaimed_after_acceptance": bool(live_reclaimed_after_acceptance),
                "live_price": round(live_price_for_zone, 2) if live_price_for_zone is not None else None,
                "live_reclaim_tolerance": round(live_reclaim_tolerance_for_zone, 2) if live_reclaim_tolerance_for_zone is not None else None,
                "effort_at_zone": bool(effort_at_zone),
                "effort_location": effort_location,
                "actual_zone_touch": bool(chosen.get("actual_zone_touch")),
                "near_zone_interaction": bool(chosen.get("near_zone_interaction")),
                "intraday_zone_touch_count": int(chosen.get("intraday_zone_touch_count") or 0),
                "intraday_near_zone_count": int(chosen.get("intraday_near_zone_count") or 0),
                "intraday_zone_tolerance": chosen.get("intraday_zone_tolerance"),
                "near_zone_absorption": bool(near_zone_absorption),
                "near_zone_exhaustion": bool(near_zone_exhaustion),
                "historical_touch_age_1d_bars": chosen.get("touch_age_1d_bars"),
                "flow_support": flow_state,
                "structure_support": {"4h": bool(structure_4h), "1h": bool(structure_1h)},
                "effort_result": dict(effort),
                "exhaustion": bool(exhaustion), "absorption": bool(absorption),
                "oi_contracting_context": bool(oi_contracting),
                "crowding_context": bool(crowding[side]),
                "score": int(score), "score_note": "Điểm xếp hạng bằng chứng, không phải xác suất.",
                "evidence": evidence,
                "entry_permission": "NEVER_FROM_DAILY_LIQUIDITY_RADAR",
            }

        top = build_side("SHORT", short_zones)
        bottom = build_side("LONG", long_zones)
        maturity = {
            "TOP_REVERSAL_SETUP_CONFIRMED": 6, "BOTTOM_REVERSAL_SETUP_CONFIRMED": 6,
            "EARLY_TOP_CANDIDATE": 5, "EARLY_BOTTOM_CANDIDATE": 5,
            "NEAR_ZONE_ABSORPTION_WATCH": 1, "NEAR_ZONE_EXHAUSTION_WATCH": 1,
            "SWEEP_RECLAIM_WAIT_EFFORT_RESULT": 3, "REJECTION_WAIT_EFFORT_RESULT": 3,
            "SWEEP_RECLAIM_WAIT_FLOW": 3, "REJECTION_WAIT_FLOW": 3,
            "SWEEP_RECLAIM_WAIT_RETEST": 2, "REJECTION_WAIT_RETEST": 2,
            "HISTORICAL_SWEEP_RECLAIM_WAIT_RETEST": 0,
            "HISTORICAL_REJECTION_WAIT_RETEST": 0,
            "HISTORICAL_LIQUIDITY_TOUCH": 0,
            "UPSIDE_ACCEPTANCE_THEN_LIVE_RECLAIM_WAIT_1D_CLOSE": 0,
            "DOWNSIDE_ACCEPTANCE_THEN_LIVE_RECLAIM_WAIT_1D_CLOSE": 0,
            "EXHAUSTION_WATCH": 2, "LIQUIDITY_TEST": 2,
            "LOCATION_FLOW_WATCH": 1, "LOCATION_ONLY": 0,
        }
        active = [("SHORT", top), ("LONG", bottom)]
        active = [item for item in active if item[1].get("state") not in (
            "NO_VERIFIED_LIQUIDITY_ZONE", "UPSIDE_ACCEPTANCE_CONTINUATION",
            "DOWNSIDE_ACCEPTANCE_CONTINUATION", "HISTORICAL_SWEEP_RECLAIM_WAIT_RETEST",
            "HISTORICAL_REJECTION_WAIT_RETEST", "HISTORICAL_LIQUIDITY_TOUCH",
            "UPSIDE_ACCEPTANCE_THEN_LIVE_RECLAIM_WAIT_1D_CLOSE",
            "DOWNSIDE_ACCEPTANCE_THEN_LIVE_RECLAIM_WAIT_1D_CLOSE",
        )]
        best = max(active, key=lambda item: (
            maturity.get(item[1].get("state"), 0), item[1].get("score", 0)
        ))[0] if active else None
        return {
            "status": "READY", "TOP": top, "BOTTOM": bottom, "best_side": best,
            "effort_result": effort,
            "entry_permission": "NEVER_FROM_DAILY_LIQUIDITY_RADAR",
            "note": "Liquidation 24H/3D/7D xác định vị trí; radar ưu tiên pool gần giá/đang được 15M tương tác hơn reaction lịch sử ở xa. Sweep/rejection đã rời xa vùng chuyển WAIT_RETEST; chỉ đánh giá absorption khi giá quay lại vùng và 15M đóng phản ứng. Taker magnitude chưa được chuẩn hóa vì chưa lưu lịch sử Taker.",
        }

    @classmethod
    def _build_daily_swing_cycle(cls, candles_1d, candles_4h, candles_1h, candles_15m,
                                 price, flow_snapshot=None, oi_snapshot=None,
                                 breakout_lifecycle=None, long_zones=None, short_zones=None,
                                 metrics=None):
        """Track the full directional 1D swing cycle using closed candles only.

        States cover preparation, early/confirmed breakout, trend continuation,
        pullback, exhaustion, failed break and reversal. Intraday frames refine timing;
        this method is a decision-support radar and never grants automatic Entry.
        """
        def num(value, default=None):
            try:
                value=float(value)
                return value if math.isfinite(value) else default
            except (TypeError,ValueError,OverflowError):
                return default

        def result(state, direction="UNRESOLVED", reason=""):
            return {
                "state":state,"direction":direction,"daily_bias":"UNAVAILABLE",
                "stage":state,"score":0,"daily_close":None,"sma20":None,"sma50":None,
                "daily_atr":None,"compression_ratio":None,
                "range_high":None,"range_low":None,"trigger_long":None,
                "trigger_short":None,"breakout_watch":None,"reference_price":None,
                "breakout_level":None,"invalidation":None,
                "event_age_1d_bars":None,"entry_lane":"BLOCKED_NO_DAILY_CONTEXT",
                "next_action":"Cần OHLC 1D đã đóng hợp lệ.",
                "structure":{"4h":"UNKNOWN","1h":"UNKNOWN","15m":"UNKNOWN"},
                "flow_support":{"spot":False,"futures":False},
                "evidence":[reason] if reason else [],
                "turning_points":{"status":"WAIT_DAILY_OHLC","confirmed_turns":[],"candidate":{"state":"WAIT_DATA"}},
                "liquidity_turn_radar":{"status":"WAIT_DAILY_OHLC","best_side":None},
                "entry_permission":"NEVER_FROM_DAILY_SWING_RADAR",
            }

        daily=list(candles_1d or [])
        c4h=list(candles_4h or [])
        c1h=list(candles_1h or [])
        c15=list(candles_15m or [])
        try:
            price_now=float(price)
        except (TypeError,ValueError,OverflowError):
            price_now=None
        if price_now is None or not math.isfinite(price_now) or price_now<=0:
            return result("BLOCKED_INVALID_PRICE",reason="Giá tham chiếu không hợp lệ.")
        if len(daily)<80:
            return result("WAIT_DAILY_OHLC",reason=f"Chỉ có {len(daily)} nến 1D; cần tối thiểu 80 nến đóng.")
        closes=[num(x.get("close")) for x in daily]
        highs=[num(x.get("high")) for x in daily]
        lows=[num(x.get("low")) for x in daily]
        opens=[num(x.get("open")) for x in daily]
        volumes=[num(x.get("volume"),0.0) for x in daily]
        if any(v is None for v in closes[-60:]) or any(
            highs[i] is None or lows[i] is None or opens[i] is None
            for i in range(len(daily)-60,len(daily))
        ):
            return result("BLOCKED_INVALID_DAILY_OHLC",reason="OHLC 1D thiếu hoặc không hợp lệ trong cửa sổ phân tích.")

        def true_range(i):
            h,l=highs[i],lows[i]
            prev=closes[i-1] if i>0 else None
            parts=[h-l]
            if prev is not None:
                parts.extend((abs(h-prev),abs(l-prev)))
            return max(parts)
        trs=[true_range(i) for i in range(len(daily))]
        last_idx=len(daily)-1
        close=closes[-1]
        high,low,opn=highs[-1],lows[-1],opens[-1]
        sma20=sum(closes[-20:])/20.0
        sma50=sum(closes[-50:])/50.0
        prior_sma20=sum(closes[-25:-5])/20.0
        atr14=sum(trs[-14:])/14.0
        baseline20=sorted(trs[-25:-5])[10]
        recent5=sorted(trs[-5:])[2]
        compression_ratio=recent5/max(baseline20,1e-9)
        prior20_high=max(highs[-21:-1])
        prior20_low=min(lows[-21:-1])
        prior20_width=max(prior20_high-prior20_low,1e-9)
        range_position=(close-prior20_low)/prior20_width
        touch_tol=max(atr14*.25,close*.0015)
        upper_touches=sum(highs[i]>=prior20_high-touch_tol for i in range(len(daily)-20,len(daily)-1))
        lower_touches=sum(lows[i]<=prior20_low+touch_tol for i in range(len(daily)-20,len(daily)-1))
        sma20_rising=sma20>prior_sma20
        sma20_falling=sma20<prior_sma20
        if close>sma20 and (sma20>=sma50 or sma20_rising):
            daily_ma_bias="BULLISH"
        elif close<sma20 and (sma20<=sma50 or sma20_falling):
            daily_ma_bias="BEARISH"
        else:
            daily_ma_bias="MIXED"
        prev_close=closes[-2]
        prior_close_bias=("BULLISH" if prev_close>prior_sma20 and sma20_rising else
                          "BEARISH" if prev_close<prior_sma20 and sma20_falling else "MIXED")

        flow_snapshot=flow_snapshot if isinstance(flow_snapshot,dict) else {}
        spot_map=flow_snapshot.get("spot") if isinstance(flow_snapshot.get("spot"),dict) else {}
        futures_map=flow_snapshot.get("futures") if isinstance(flow_snapshot.get("futures"),dict) else {}
        turning_points=cls._build_daily_swing_turn_map(daily,c4h,c1h,flow_snapshot,price_now)
        daily_structure_context=derive_daily_structure_context(turning_points.get("confirmed_turns"),close,atr14)
        daily_structure_bias=str(daily_structure_context.get("bias") or "MIXED").upper()
        daily_structure_broken=bool(daily_structure_context.get("broken"))
        daily_structure_status=str(daily_structure_context.get("status") or "MIXED_SWING_STRUCTURE")
        daily_bias_conflict=bool(daily_structure_bias in ("BULLISH","BEARISH")
                                  and daily_ma_bias in ("BULLISH","BEARISH")
                                  and daily_structure_bias!=daily_ma_bias)
        if daily_structure_broken:
            daily_bias="MIXED"
            daily_bias_basis="DAILY_STRUCTURE_BROKEN_WAIT_RESEQUENCE"
            daily_bias_confidence="BROKEN"
        elif daily_structure_bias in ("BULLISH","BEARISH"):
            daily_bias=daily_structure_bias
            daily_bias_basis="CONFIRMED_1D_HH_HL" if daily_structure_bias=="BULLISH" else "CONFIRMED_1D_LH_LL"
            daily_bias_confidence="MEDIUM_CONFLICT" if daily_bias_conflict else "HIGH"
        elif daily_structure_status=="INSUFFICIENT_CONFIRMED_SWINGS" and daily_ma_bias in ("BULLISH","BEARISH"):
            daily_bias=daily_ma_bias
            daily_bias_basis="SMA20_50_FALLBACK_INSUFFICIENT_1D_SWINGS"
            daily_bias_confidence="LOW"
        else:
            daily_bias="MIXED"
            daily_bias_basis="MIXED_1D_SWING_STRUCTURE"
            daily_bias_confidence="MIXED"
        def supported(mapping,direction):
            aligned=sum(v==direction for v in mapping.values())
            opposed=sum(v in ("BULLISH","BEARISH") and v!=direction for v in mapping.values())
            return aligned>=2 and aligned>opposed,aligned,opposed
        oi_snapshot=oi_snapshot if isinstance(oi_snapshot,dict) else {}
        oi15=str(oi_snapshot.get("15m") or "UNKNOWN")
        oi1h=str(oi_snapshot.get("1h") or "UNKNOWN")
        oi_expanding=oi15=="EXPANDING" or oi1h=="EXPANDING"
        oi_contracting=oi15=="CONTRACTING" or oi1h=="CONTRACTING"

        # Find the first clean crossing from inside a 20-day range in the recent window.
        daily_events=[]
        scan_start=max(20,len(daily)-61)
        for i in range(scan_start,len(daily)):
            ph=max(highs[i-20:i]); pl=min(lows[i-20:i])
            prior_tr=sorted(trs[max(0,i-20):i])
            if not prior_tr:
                continue
            tr_base=prior_tr[len(prior_tr)//2]
            event_tr=trs[i]
            candle_range=max(highs[i]-lows[i],1e-9)
            body_ratio=abs(closes[i]-opens[i])/candle_range
            close_loc=(closes[i]-lows[i])/candle_range
            buffer=max(tr_base*.05,closes[i]*.0004)
            previous_close=closes[i-1]
            if (closes[i]>ph+buffer and previous_close<=ph+buffer and
                closes[i]>opens[i] and event_tr>=tr_base*1.10 and
                body_ratio>=.38 and close_loc>=.64):
                daily_events.append({"direction":"BULLISH","index":i,"level":ph,
                    "range_high":ph,"range_low":pl,"event_high":highs[i],
                    "event_low":lows[i],"baseline_tr":tr_base,"event_tr":event_tr,
                    "body_ratio":body_ratio,"close_location":close_loc})
            elif (closes[i]<pl-buffer and previous_close>=pl-buffer and
                  closes[i]<opens[i] and event_tr>=tr_base*1.10 and
                  body_ratio>=.38 and close_loc<=.36):
                daily_events.append({"direction":"BEARISH","index":i,"level":pl,
                    "range_high":ph,"range_low":pl,"event_high":highs[i],
                    "event_low":lows[i],"baseline_tr":tr_base,"event_tr":event_tr,
                    "body_ratio":body_ratio,"close_location":close_loc})
        daily_event=daily_events[-1] if daily_events else None

        # Independent 1D pre-breakout radar. It remains available even when an
        # intraday counter-trend event changes the main Daily cycle state.
        daily_trigger_buffer=max(atr14*.08,close*.0005)
        daily_trigger_long=prior20_high+daily_trigger_buffer
        daily_trigger_short=prior20_low-daily_trigger_buffer
        daily_breakout_watch=None
        daily_event_age=(last_idx-daily_event["index"]) if daily_event else None
        recent_daily_breakout=(daily_event_age is not None and daily_event_age<=1)
        daily_close_inside_range=(prior20_low-daily_trigger_buffer<=close<=prior20_high+daily_trigger_buffer)
        if (not recent_daily_breakout and daily_close_inside_range and compression_ratio<=.82):
            upper_pressure=(upper_touches>=2 and range_position>=.65)
            lower_pressure=(lower_touches>=2 and range_position<=.35)
            watch_direction=("BULLISH" if upper_pressure and not lower_pressure else
                             "BEARISH" if lower_pressure and not upper_pressure else "UNRESOLVED")
            watch_status="PRE_BREAKOUT_WATCH"
            if price_now>=daily_trigger_long:
                watch_direction="BULLISH"
                watch_status="TRIGGER_TOUCHED_WAIT_1D_CLOSE"
            elif price_now<=daily_trigger_short:
                watch_direction="BEARISH"
                watch_status="TRIGGER_TOUCHED_WAIT_1D_CLOSE"
            daily_breakout_watch={
                "status":watch_status,
                "direction":watch_direction,
                "trigger_long":round(daily_trigger_long,2),
                "trigger_short":round(daily_trigger_short,2),
                "range_high":round(prior20_high,2),
                "range_low":round(prior20_low,2),
                "distance_long_pct":round((daily_trigger_long-price_now)/price_now*100.0,3),
                "distance_short_pct":round((price_now-daily_trigger_short)/price_now*100.0,3),
                "compression_ratio":round(compression_ratio,3),
                "upper_touches":upper_touches,
                "lower_touches":lower_touches,
                "upper_pressure":upper_pressure,
                "lower_pressure":lower_pressure,
                "requires_daily_close":True,
                "basis":"PRIOR_20D_RANGE_EDGE_PLUS_0.08_ATR_BUFFER",
                "entry_permission":"NEVER_FROM_DAILY_BREAKOUT_RADAR",
            }
        prior_same_direction_event=None
        if daily_event:
            prior_same_direction_events=[x for x in daily_events[:-1]
                                          if x["direction"]==daily_event["direction"]]
            if prior_same_direction_events:
                prior_same_direction_event=prior_same_direction_events[-1]
                prior_level=prior_same_direction_event["level"]
                prior_tol=max(prior_same_direction_event["baseline_tr"]*.65,prior_level*.002)
                between=daily[prior_same_direction_event["index"]+1:daily_event["index"]]
                if daily_event["direction"]=="BULLISH":
                    prior_retest=any(num(x.get("low"),float("inf"))<=prior_level+prior_tol and
                                     num(x.get("close"),0.0)>=prior_level-prior_tol*.25 for x in between)
                else:
                    prior_retest=any(num(x.get("high"),float("-inf"))>=prior_level-prior_tol and
                                     num(x.get("close"),float("inf"))<=prior_level+prior_tol*.25 for x in between)
                daily_event["second_leg_after_retest"]=bool(prior_retest)

        intraday=breakout_lifecycle if isinstance(breakout_lifecycle,dict) else {}
        intra_state=str(intraday.get("state") or "UNKNOWN")
        intra_dir=str(intraday.get("direction") or "UNRESOLVED")
        intra_tf=str(intraday.get("timeframe") or "UNKNOWN")

        state="RANGE_WATCH"
        direction=daily_bias if daily_bias in ("BULLISH","BEARISH") else "UNRESOLVED"
        breakout_level=None
        invalidation=None
        event_age=None
        retest_detected=False
        next_action="Chờ phá range Daily; không đuổi giá giữa vùng."
        evidence=[
            f"1D structure {daily_structure_status} · structure bias {daily_structure_bias} · effective Daily bias {daily_bias} · basis {daily_bias_basis}",
            f"SMA backdrop {daily_ma_bias} · close {close:.2f} · SMA20 {sma20:.2f} · SMA50 {sma50:.2f} · structure/MA conflict {daily_bias_conflict}",
            f"1D range 20 phiên {prior20_low:.2f}–{prior20_high:.2f} · vị trí {range_position:.0%}",
            f"Volatility compression 5D/preceding 20D {compression_ratio:.2f}x",
        ]

        if daily_event:
            direction=daily_event["direction"]
            event_age=last_idx-daily_event["index"]
            breakout_level=float(daily_event["level"])
            event_tol=max(daily_event["baseline_tr"]*.65,breakout_level*.002)
            after=daily[daily_event["index"]+1:]
            if direction=="BULLISH":
                failed=close<breakout_level-event_tol
                retests=[x for x in after if num(x.get("low"),float("inf"))<=breakout_level+event_tol
                         and num(x.get("close"),0.0)>=breakout_level-event_tol*.25]
                extension=close>daily_event["event_high"]+atr14*.10
                latest_pullback=close<closes[-2] and low<=sma20+atr14*.35 and close>=breakout_level-event_tol*.25
                invalidation=breakout_level-event_tol
            else:
                failed=close>breakout_level+event_tol
                retests=[x for x in after if num(x.get("high"),float("-inf"))>=breakout_level-event_tol
                         and num(x.get("close"),float("inf"))<=breakout_level+event_tol*.25]
                extension=close<daily_event["event_low"]-atr14*.10
                latest_pullback=close>closes[-2] and high>=sma20-atr14*.35 and close<=breakout_level+event_tol*.25
                invalidation=breakout_level+event_tol
            retest_detected=bool(retests) or bool(daily_event.get("second_leg_after_retest"))
            if failed:
                state="FAILED_BREAKOUT"
                next_action="Daily đóng trở lại sâu trong range; bỏ giả thuyết breakout, đánh giá cấu trúc ngược chiều."
            elif retest_detected and extension:
                state="SECOND_LEG"
                next_action="Sóng Daily đã retest và tạo extreme mới; giữ bias theo xu hướng, tìm pullback 4H/1H kế tiếp."
            elif retest_detected and latest_pullback:
                state="RETEST_HOLD_CONTINUATION"
                next_action="Retest Daily đã giữ vùng breakout; tìm trigger 1H/15m theo hướng sóng, không mua/bán đuổi."
            elif latest_pullback:
                state="PULLBACK_WATCH"
                next_action="Sóng Daily đang hồi về vùng hỗ trợ/kháng cự; chờ phản ứng 4H rồi trigger 1H/15m."
            elif extension:
                state="CONTINUATION"
                next_action="Sóng Daily đang mở rộng; chờ pullback 4H/1H, không đuổi theo nến tăng tốc."
            elif event_age==0:
                prior_bias_opposes=(prior_close_bias in ("BULLISH","BEARISH") and
                                    prior_close_bias!=daily_event["direction"])
                state=("SECOND_LEG" if daily_event.get("second_leg_after_retest") else
                       "REVERSAL_CONFIRMED" if prior_bias_opposes else "DAILY_BREAKOUT_CONFIRMED")
                next_action=("Daily phá range lần hai sau retest; theo dõi continuation leg và chờ pullback 4H/1H."
                             if state=="SECOND_LEG" else
                             "Daily phá cấu trúc ngược bias trước đó; xác nhận 4H/1H và chờ retest riêng."
                             if state=="REVERSAL_CONFIRMED" else
                             "Daily vừa đóng phá range; xác nhận 4H/1H và chờ retest riêng trước Entry.")
            else:
                state="TREND_ACTIVE"
                next_action="Giữ hướng sóng Daily; dùng 4H/1H xác định pullback và 15m tìm trigger."
            evidence.append(
                f"Daily {direction} range break at {breakout_level:.2f} · age {event_age} daily bars · "
                f"body {daily_event['body_ratio']:.0%} · close location {daily_event['close_location']:.0%}"
            )
            if daily_event.get("second_leg_after_retest"):
                evidence.append("Daily breakout thứ hai xuất hiện sau retest giữ được của leg trước.")
            if retest_detected:
                evidence.append("Đã có nến Daily retest breakout level và đóng giữ phía ngoài range.")
            if extension:
                evidence.append("Daily close đã vượt extreme nến breakout; xác nhận follow-through.")
            if failed:
                evidence.append("Daily close quay lại sâu bên trong range; breakout bị vô hiệu.")
        elif intra_state in ("EARLY_BREAKOUT","CONFIRMED_BREAKOUT","BREAKOUT_HOLDING",
                             "RETEST_IN_PROGRESS","RETEST_HOLD_CONTINUATION",
                             "BREAKOUT_CONTINUATION","SECOND_LEG"):
            direction=intra_dir if intra_dir in ("BULLISH","BEARISH") else direction
            aligned=(daily_bias in ("MIXED",direction) or daily_bias==direction)
            if intra_state=="SECOND_LEG":
                state="SECOND_LEG" if aligned else "COUNTER_TREND_BREAKOUT_WATCH"
            elif intra_state in ("RETEST_IN_PROGRESS","RETEST_HOLD_CONTINUATION"):
                state="RETEST_HOLD_CONTINUATION" if aligned else "COUNTER_TREND_BREAKOUT_WATCH"
            elif intra_state in ("BREAKOUT_CONTINUATION","BREAKOUT_HOLDING"):
                state="CONTINUATION" if aligned else "COUNTER_TREND_BREAKOUT_WATCH"
            else:
                state="EARLY_BREAKOUT" if aligned else "COUNTER_TREND_BREAKOUT_WATCH"
            breakout_level=num(intraday.get("breakout_level"))
            invalidation=num(intraday.get("invalidation"))
            next_action=("4H/1H đã phát hiện breakout trước xác nhận Daily; theo dõi retest và dùng 15m tìm Entry sớm."
                         if state=="EARLY_BREAKOUT" else
                         "Breakout ngược Daily bias; chỉ coi là cảnh báo đảo chiều sớm, cần Daily/4H xác nhận.")
            evidence.append(
                f"Intraday breakout {intra_dir} on {intra_tf} · state {intra_state}; 1D confirmation pending."
            )
        else:
            # Prepare alerts identify a compressed Daily range near a repeatedly tested edge.
            upper_pressure=(upper_touches>=2 and range_position>=.65)
            lower_pressure=(lower_touches>=2 and range_position<=.35)
            spot_up,spot_up_n,_=supported(spot_map,"BULLISH")
            fut_up,fut_up_n,_=supported(futures_map,"BULLISH")
            spot_down,spot_down_n,_=supported(spot_map,"BEARISH")
            fut_down,fut_down_n,_=supported(futures_map,"BEARISH")
            if compression_ratio<=.82 and upper_pressure:
                direction="BULLISH"
                state="PREPARE_BREAKOUT_LONG"
                next_action="Daily co hẹp và ép biên trên; cảnh báo trước breakout, chờ đóng vượt range rồi retest 4H/1H."
            elif compression_ratio<=.82 and lower_pressure:
                direction="BEARISH"
                state="PREPARE_BREAKDOWN_SHORT"
                next_action="Daily co hẹp và ép biên dưới; cảnh báo trước breakdown, chờ đóng dưới range rồi retest 4H/1H."
            elif daily_bias in ("BULLISH","BEARISH"):
                state="TREND_ACTIVE"
                direction=daily_bias
                next_action="Xu hướng Daily đang hoạt động; chờ pullback về vùng 4H/1H để tham gia theo xu hướng."
            else:
                state="RANGE_WATCH"
                direction="UNRESOLVED"
                next_action="Daily chưa có xu hướng hoặc điểm ép biên đủ rõ; chờ tích lũy hoặc phá range."
            if direction=="BULLISH" and (spot_up or fut_up):
                evidence.append(f"Flow supports LONG: Spot {spot_up} ({spot_up_n} votes) · Futures {fut_up} ({fut_up_n} votes)")
            elif direction=="BEARISH" and (spot_down or fut_down):
                evidence.append(f"Flow supports SHORT: Spot {spot_down} ({spot_down_n} votes) · Futures {fut_down} ({fut_down_n} votes)")

        # Exhaustion is an alert against chasing, not an automatic reversal/exit.
        candle_range=max(high-low,1e-9)
        body=max(abs(close-opn),atr14*.02)
        upper_wick=max(0.0,high-max(opn,close))
        lower_wick=max(0.0,min(opn,close)-low)
        close_loc=(close-low)/candle_range
        last_tr=trs[-1]
        opposite_flow=(direction=="BULLISH" and sum(v=="BEARISH" for v in spot_map.values())>=2 and
                       sum(v=="BEARISH" for v in futures_map.values())>=2) or (
                       direction=="BEARISH" and sum(v=="BULLISH" for v in spot_map.values())>=2 and
                       sum(v=="BULLISH" for v in futures_map.values())>=2)
        exhaustion=(direction=="BULLISH" and last_tr>=baseline20*1.35 and upper_wick>=body*.8 and close_loc<=.58 and opposite_flow) or (
                    direction=="BEARISH" and last_tr>=baseline20*1.35 and lower_wick>=body*.8 and close_loc>=.42 and opposite_flow)
        if exhaustion and state not in ("FAILED_BREAKOUT","REVERSAL_CONFIRMED"):
            state="EXHAUSTION_WATCH"
            next_action="Nến Daily mở rộng nhưng bị từ chối và flow ngược chiều; không đuổi sóng, chờ CHoCH 4H/1H."
            evidence.append("Daily expansion + rejection wick + Spot/Futures opposite-flow alignment: exhaustion warning.")
        # If a fresh intraday opposite break occurs against an active Daily trend, elevate to a reversal watch.
        if (daily_bias in ("BULLISH","BEARISH") and intra_dir in ("BULLISH","BEARISH")
            and intra_dir!=daily_bias and intra_state in ("EARLY_BREAKOUT","CONFIRMED_BREAKOUT","BREAKOUT_CONTINUATION","SECOND_LEG")):
            if state not in ("FAILED_BREAKOUT","REVERSAL_CONFIRMED"):
                state="REVERSAL_PREPARE"
                direction=intra_dir
                next_action="Intraday breakout ngược xu hướng Daily; theo dõi như ứng viên đảo chiều, cần 4H structure và Daily close xác nhận."
                evidence.append("Counter-trend intraday breakout against the active Daily bias.")

        # Map the Daily swing into a lower-timeframe execution lane. This is not itself Entry.
        structures={}
        for tf,candles in (("4h",c4h),("1h",c1h),("15m",c15)):
            try:
                structures[tf]=cls._market_structure(candles).get("state","UNKNOWN") if len(candles)>=20 else "UNKNOWN"
            except Exception:
                structures[tf]="UNKNOWN"
        spot_support,spot_votes,_=supported(spot_map,direction) if direction in ("BULLISH","BEARISH") else (False,0,0)
        futures_support,futures_votes,_=supported(futures_map,direction) if direction in ("BULLISH","BEARISH") else (False,0,0)
        active_leg = str((turning_points or {}).get("current_leg") or "UNRESOLVED").upper()
        swing_direction = "BULLISH" if active_leg == "UP" else "BEARISH" if active_leg == "DOWN" else (
            direction if direction in ("BULLISH","BEARISH") else daily_bias
        )
        swing_spot_support, swing_spot_votes, _ = supported(spot_map, swing_direction) if swing_direction in ("BULLISH","BEARISH") else (False,0,0)
        swing_futures_support, swing_futures_votes, _ = supported(futures_map, swing_direction) if swing_direction in ("BULLISH","BEARISH") else (False,0,0)
        trend_flow_direction = (
            direction if state == "REVERSAL_CONFIRMED" and direction in ("BULLISH", "BEARISH")
            else daily_bias if daily_bias in ("BULLISH", "BEARISH") and not daily_structure_broken
            else "UNRESOLVED"
        )
        trend_spot_support, trend_spot_votes, _ = (
            supported(spot_map, trend_flow_direction)
            if trend_flow_direction in ("BULLISH", "BEARISH") else (False, 0, 0)
        )
        trend_futures_support, trend_futures_votes, _ = (
            supported(futures_map, trend_flow_direction)
            if trend_flow_direction in ("BULLISH", "BEARISH") else (False, 0, 0)
        )
        trend_points=(20 if daily_bias==direction and daily_bias_confidence in ("HIGH","MEDIUM_CONFLICT") else
                       10 if daily_bias==direction and daily_bias_confidence=="LOW" else
                       10 if direction in ("BULLISH","BEARISH") and daily_bias=="MIXED" else 0)
        compression_points=15 if compression_ratio<=.65 else 10 if compression_ratio<=.82 else 0
        pressure_points=15 if ((direction=="BULLISH" and upper_touches>=2 and range_position>=.65) or
                               (direction=="BEARISH" and lower_touches>=2 and range_position<=.35)) else 0
        flow_points=20 if spot_support and futures_support else 10 if spot_support or futures_support else 0
        oi_points=5 if oi_expanding else 0
        intraday_points=15 if intra_dir==direction and intra_state not in ("FAILED_BREAKOUT","NO_RECENT_BREAKOUT") else 0
        score=min(100,trend_points+compression_points+pressure_points+flow_points+oi_points+intraday_points)
        if state=="PREPARE_BREAKOUT_LONG":
            entry_lane="WAIT_DAILY_RANGE_BREAK"
        elif state=="PREPARE_BREAKDOWN_SHORT":
            entry_lane="WAIT_DAILY_RANGE_BREAK"
        elif state in ("EARLY_BREAKOUT","COUNTER_TREND_BREAKOUT_WATCH","REVERSAL_PREPARE"):
            entry_lane="WAIT_15M_TRIGGER_AND_1H_HOLD"
        elif state in ("DAILY_BREAKOUT_CONFIRMED","REVERSAL_CONFIRMED"):
            entry_lane="WAIT_4H_HOLD_AND_1H_RETEST"
        elif state in ("PULLBACK_WATCH","RETEST_HOLD_CONTINUATION"):
            entry_lane="WAIT_1H_PULLBACK_REACTION_AND_15M_TRIGGER"
        elif state in ("CONTINUATION","SECOND_LEG","TREND_ACTIVE"):
            entry_lane="WAIT_NEXT_4H_1H_PULLBACK"
        elif state=="EXHAUSTION_WATCH":
            entry_lane="WAIT_COUNTER_TREND_CHOCH"
        elif state=="FAILED_BREAKOUT":
            entry_lane="REASSESS_OPPOSITE_DIRECTION"
        else:
            entry_lane="WAIT_DAILY_RANGE_RESOLUTION"

        liquidity_turn_radar = cls._build_daily_liquidity_turn_radar(
            daily, price_now, long_zones, short_zones, flow_snapshot, oi_snapshot,
            structures, metrics, c15
        )
        return {
            "state":state,"stage":state,"direction":direction,"daily_bias":daily_bias,
            "daily_ma_bias":daily_ma_bias,"daily_structure_bias":daily_structure_bias,
            "daily_structure_status":daily_structure_status,"daily_structure":daily_structure_context,
            "daily_structure_broken":daily_structure_broken,
            "daily_structure_invalidation":daily_structure_context.get("invalidation_level"),
            "daily_bias_basis":daily_bias_basis,"daily_bias_confidence":daily_bias_confidence,
            "daily_bias_conflict":daily_bias_conflict,
            "score":score,"daily_close":round(close,2),"sma20":round(sma20,2),
            "sma50":round(sma50,2),"daily_atr":round(atr14,2),
            "compression_ratio":round(compression_ratio,3),
            "range_high":round(prior20_high,2),"range_low":round(prior20_low,2),
            "trigger_long":round(daily_trigger_long,2),
            "trigger_short":round(daily_trigger_short,2),
            "breakout_watch":daily_breakout_watch,
            "reference_price":round(price_now,2),
            "breakout_level":round(breakout_level,2) if breakout_level is not None else None,
            "invalidation":round(invalidation,2) if invalidation is not None else None,
            "event_age_1d_bars":event_age,"daily_context":"BULLISH" if daily_bias=="BULLISH" else "BEARISH" if daily_bias=="BEARISH" else "MIXED",
            "flow_support":{"spot":spot_support,"futures":futures_support,
                            "spot_aligned_votes":spot_votes,"futures_aligned_votes":futures_votes},
            "swing_direction":swing_direction,
            "swing_flow_support":{"spot":swing_spot_support,"futures":swing_futures_support,
                                  "spot_aligned_votes":swing_spot_votes,"futures_aligned_votes":swing_futures_votes},
            "pullback_flow_support":{"direction":swing_direction,"spot":swing_spot_support,
                                     "futures":swing_futures_support,
                                     "spot_aligned_votes":swing_spot_votes,
                                     "futures_aligned_votes":swing_futures_votes},
            "trend_flow_support":{"direction":trend_flow_direction,"spot":trend_spot_support,
                                  "futures":trend_futures_support,
                                  "spot_aligned_votes":trend_spot_votes,
                                  "futures_aligned_votes":trend_futures_votes},
            "oi_participation":{"expanding":oi_expanding,"contracting":oi_contracting},
            "intraday_breakout":{"state":intra_state,"direction":intra_dir,"timeframe":intra_tf},
            "structure":structures,"entry_lane":entry_lane,"next_action":next_action,
            "turning_points":turning_points,"liquidity_turn_radar":liquidity_turn_radar,
            "retest_detected":retest_detected,"exhaustion_warning":bool(exhaustion),
            "entry_permission":"NEVER_FROM_DAILY_SWING_RADAR",
            "score_note":"Daily swing score xếp hạng bối cảnh và bằng chứng; không phải xác suất.",
            "evidence":evidence,
        }

    @classmethod
    def _build_breakout_lifecycle(cls, candles_15m, candles_1h, candles_4h, candles_1d,
                                  price, flow_snapshot=None, oi_snapshot=None):
        """Detect closed-candle breakouts, retests, continuation legs and failed breaks.

        1D candles provide optional context. Existing 15m/1h/4h detection remains available
        if Binance daily klines cannot be fetched. This radar never grants Entry permission.
        """
        def num(value, default=None):
            try:
                value = float(value)
                return value if math.isfinite(value) else default
            except (TypeError, ValueError, OverflowError):
                return default

        def empty(state, reason):
            return {
                "state": state, "direction": "UNRESOLVED", "timeframe": None,
                "event_age_bars": None, "score": 0, "range_high": None,
                "range_low": None, "breakout_level": None, "trigger": None,
                "invalidation": None, "daily_context": "UNAVAILABLE",
                "flow_support": {"spot": False, "futures": False},
                "entry_permission": "NEVER_FROM_BREAKOUT_RADAR", "evidence": [reason],
            }

        try:
            price_now = float(price)
        except (TypeError, ValueError, OverflowError):
            price_now = None
        c15, c1h, c4h, c1d = (
            list(candles_15m or []), list(candles_1h or []),
            list(candles_4h or []), list(candles_1d or [])
        )
        if price_now is None or not math.isfinite(price_now) or price_now <= 0:
            return empty("BLOCKED_INVALID_PRICE", "Giá tham chiếu không hợp lệ.")
        if min(len(c15), len(c1h), len(c4h)) < 40:
            return empty("BLOCKED_NO_CORE_OHLC", "Thiếu OHLC đóng hợp lệ 15m/1h/4h.")

        def true_ranges(candles):
            result = []
            for index, candle in enumerate(candles):
                high, low = num(candle.get("high")), num(candle.get("low"))
                previous = num(candles[index-1].get("close")) if index else None
                if high is None or low is None or high < low:
                    continue
                parts = [high-low]
                if previous is not None:
                    parts.extend((abs(high-previous), abs(low-previous)))
                result.append(max(parts))
            return result

        daily_context = "UNAVAILABLE"
        daily_evidence = []
        if len(c1d) >= 30:
            daily_closes = [num(x.get("close")) for x in c1d]
            if all(x is not None for x in daily_closes[-25:]):
                sma20 = sum(daily_closes[-20:]) / 20.0
                recent10 = sum(daily_closes[-10:]) / 10.0
                prior10 = sum(daily_closes[-20:-10]) / 10.0
                last_close = daily_closes[-1]
                if last_close > sma20 and recent10 > prior10:
                    daily_ma_context = "BULLISH"
                elif last_close < sma20 and recent10 < prior10:
                    daily_ma_context = "BEARISH"
                else:
                    daily_ma_context = "MIXED"
                daily_structure_context = {"status":"INSUFFICIENT_CONFIRMED_SWINGS","bias":"MIXED","broken":False}
                if len(c1d) >= 40:
                    daily_turn_map = cls._build_daily_swing_turn_map(c1d)
                    daily_structure_context = derive_daily_structure_context(
                        daily_turn_map.get("confirmed_turns"),last_close,cls._atr(c1d)
                    )
                structure_status = str(daily_structure_context.get("status") or "MIXED").upper()
                structure_bias = str(daily_structure_context.get("bias") or "MIXED").upper()
                if daily_structure_context.get("broken"):
                    daily_context = "MIXED"
                elif structure_bias in ("BULLISH","BEARISH"):
                    daily_context = structure_bias
                elif structure_status == "INSUFFICIENT_CONFIRMED_SWINGS":
                    daily_context = daily_ma_context
                else:
                    daily_context = "MIXED"
                daily_evidence.append(
                    f"1D context {daily_context} · structure {structure_status}/{structure_bias} · "
                    f"SMA backdrop {daily_ma_context} · close {last_close:.2f} · SMA20 {sma20:.2f}"
                )
        else:
            daily_evidence.append("1D OHLC chưa sẵn sàng; 4H/1H/15m vẫn hoạt động, không khóa radar.")

        # Higher timeframe events take precedence; within each lane use the newest valid event.
        specs = (
            ("1d", c1d, 20, 7, 1.12, 4),
            ("4h", c4h, 20, 8, 1.18, 3),
            ("1h", c1h, 24, 12, 1.20, 2),
            ("15m", c15, 32, 16, 1.22, 1),
        )
        events = []
        for timeframe, candles, lookback, max_age, expansion_min, priority in specs:
            if len(candles) < lookback + 2:
                continue
            ranges = true_ranges(candles)
            scan_start = max(lookback, len(candles)-max_age-1)
            # Anchor the earliest still-valid breakout in the recent window so later
            # expansions can be classified as continuation/second-leg rather than a new first break.
            for index in range(scan_start, len(candles)):
                candle = candles[index]
                opn, high, low, close = (
                    num(candle.get("open")), num(candle.get("high")),
                    num(candle.get("low")), num(candle.get("close"))
                )
                if None in (opn, high, low, close) or high <= low:
                    continue
                prior_window = candles[index-lookback:index]
                prior_highs = [num(x.get("high")) for x in prior_window]
                prior_lows = [num(x.get("low")) for x in prior_window]
                prior_highs = [x for x in prior_highs if x is not None]
                prior_lows = [x for x in prior_lows if x is not None]
                prior_ranges = [x for x in ranges[:index][-20:] if x is not None and x > 0]
                if not prior_highs or not prior_lows or not prior_ranges:
                    continue
                prior_high, prior_low = max(prior_highs), min(prior_lows)
                prior_ranges.sort()
                baseline_tr = prior_ranges[len(prior_ranges)//2]
                previous_close = num(candles[index-1].get("close"), close)
                event_tr = max(high-low, abs(high-previous_close), abs(low-previous_close))
                buffer = max(baseline_tr*0.05, close*0.0004)
                candle_range = max(high-low, 1e-9)
                body_ratio = abs(close-opn)/candle_range
                close_location = (close-low)/candle_range
                expansion_ratio = event_tr/max(baseline_tr, 1e-9)
                if (close > prior_high+buffer and opn < close and
                        expansion_ratio >= expansion_min and body_ratio >= 0.42 and close_location >= 0.68):
                    direction, level = "BULLISH", prior_high
                elif (close < prior_low-buffer and opn > close and
                        expansion_ratio >= expansion_min and body_ratio >= 0.42 and close_location <= 0.32):
                    direction, level = "BEARISH", prior_low
                else:
                    continue
                events.append({
                    "timeframe": timeframe, "candles": candles, "index": index,
                    "lookback": lookback, "direction": direction, "level": level,
                    "range_high": prior_high, "range_low": prior_low,
                    "event_high": high, "event_low": low, "event_close": close,
                    "baseline_tr": baseline_tr, "expansion_ratio": expansion_ratio,
                    "body_ratio": body_ratio, "close_location": close_location,
                    "age": len(candles)-1-index, "priority": priority, "buffer": buffer,
                    "volume": num(candle.get("volume"), 0.0) or 0.0,
                    "close_time_ms": candle.get("close_time_ms"),
                })
                break

        if not events:
            return {
                **empty("NO_RECENT_BREAKOUT", "Chưa có nến đóng phá range kèm expansion đạt ngưỡng."),
                "daily_context": daily_context,
                "evidence": daily_evidence + ["Không có breakout event hợp lệ trong cửa sổ quét."],
            }

        event = max(events, key=lambda x: (x["priority"], -x["age"]))
        direction, level = event["direction"], float(event["level"])
        candles = event["candles"]
        after = candles[event["index"]+1:]
        latest = candles[-1]
        latest_close = num(latest.get("close"), event["event_close"])
        latest_open = num(latest.get("open"), latest_close)
        latest_high = num(latest.get("high"), latest_close)
        latest_low = num(latest.get("low"), latest_close)
        baseline = max(event["baseline_tr"], 1e-9)
        retest_tolerance = max(baseline*0.45, level*0.0015)
        continuation_buffer = max(baseline*0.12, level*0.0008)

        if direction == "BULLISH":
            failed = latest_close < level-retest_tolerance
            latest_touch = latest_low <= level+retest_tolerance
            latest_hold = latest_close >= level-retest_tolerance*0.25
            retests = [
                i for i, candle in enumerate(after, start=event["index"]+1)
                if num(candle.get("low"), float("inf")) <= level+retest_tolerance
                and num(candle.get("high"), float("-inf")) >= level-retest_tolerance
                and num(candle.get("close"), 0.0) >= level-retest_tolerance*0.25
            ]
            extension = latest_close > event["event_high"]+continuation_buffer
            directional_candle = latest_close > latest_open
            trigger, invalidation = level+event["buffer"], level-retest_tolerance
        else:
            failed = latest_close > level+retest_tolerance
            latest_touch = latest_high >= level-retest_tolerance
            latest_hold = latest_close <= level+retest_tolerance*0.25
            retests = [
                i for i, candle in enumerate(after, start=event["index"]+1)
                if num(candle.get("high"), float("-inf")) >= level-retest_tolerance
                and num(candle.get("low"), float("inf")) <= level+retest_tolerance
                and num(candle.get("close"), float("inf")) <= level+retest_tolerance*0.25
            ]
            extension = latest_close < event["event_low"]-continuation_buffer
            directional_candle = latest_close < latest_open
            trigger, invalidation = level-event["buffer"], level+retest_tolerance

        retest_detected = bool(retests)
        live_retest_hold = (
            price_now >= level + retest_tolerance
            if direction == "BULLISH"
            else price_now <= level - retest_tolerance
        )
        if failed:
            state = "FAILED_BREAKOUT"
        elif retest_detected and extension:
            state = "SECOND_LEG"
        elif retest_detected and latest_hold and directional_candle:
            state = "RETEST_HOLD_CONTINUATION"
        elif latest_touch and latest_hold and after and live_retest_hold:
            # The latest closed candle held the retest and live price has moved beyond
            # the retest band; do not leave a completed hold labeled as still in progress.
            state = "RETEST_HOLD_CONTINUATION"
        elif latest_touch and latest_hold and after:
            state = "RETEST_IN_PROGRESS"
        elif extension and event["age"] >= 1:
            state = "SECOND_LEG"
        elif extension:
            state = "BREAKOUT_CONTINUATION"
        elif event["age"] == 0 and event["timeframe"] in ("15m", "1h"):
            state = "EARLY_BREAKOUT"
        elif event["age"] == 0:
            state = "CONFIRMED_BREAKOUT"
        elif latest_hold:
            state = "BREAKOUT_HOLDING"
        else:
            state = "BREAKOUT_CONTINUATION"

        flow_snapshot = flow_snapshot if isinstance(flow_snapshot, dict) else {}
        spot_map = flow_snapshot.get("spot") if isinstance(flow_snapshot.get("spot"), dict) else {}
        futures_map = flow_snapshot.get("futures") if isinstance(flow_snapshot.get("futures"), dict) else {}
        spot_aligned = sum(v == direction for v in spot_map.values())
        futures_aligned = sum(v == direction for v in futures_map.values())
        spot_opposed = sum(v in ("BULLISH", "BEARISH") and v != direction for v in spot_map.values())
        futures_opposed = sum(v in ("BULLISH", "BEARISH") and v != direction for v in futures_map.values())
        spot_support = spot_aligned >= 2 and spot_aligned > spot_opposed
        futures_support = futures_aligned >= 2 and futures_aligned > futures_opposed
        flow_points = 20 if spot_support and futures_support else 10 if spot_support or futures_support else 0
        oi_snapshot = oi_snapshot if isinstance(oi_snapshot, dict) else {}
        oi_expanding = (str(oi_snapshot.get("15m") or "") == "EXPANDING" or
                        str(oi_snapshot.get("1h") or "") == "EXPANDING")
        oi_points = 5 if oi_expanding else 0  # Participation context only, never directional.
        daily_aligned = daily_context == direction
        daily_points = 10 if daily_aligned else 0
        volume_ratio = None
        prior_volumes = [
            num(x.get("volume")) for x in candles[max(0, event["index"]-20):event["index"]]
        ]
        prior_volumes = [x for x in prior_volumes if x is not None and x > 0]
        if event["volume"] > 0 and prior_volumes:
            prior_volumes.sort()
            volume_ratio = event["volume"]/prior_volumes[len(prior_volumes)//2]
        volume_points = 10 if volume_ratio is not None and volume_ratio >= 1.30 else 0
        continuation_points = 10 if state in (
            "SECOND_LEG", "RETEST_HOLD_CONTINUATION", "BREAKOUT_CONTINUATION"
        ) else 0
        components = {
            "closed_range_break": 25,
            "true_range_expansion": min(20, int(max(0.0, event["expansion_ratio"]-1.0)*20)),
            "candle_body_quality": 10 if event["body_ratio"] >= 0.60 else 6,
            "spot_futures_alignment": flow_points,
            "oi_participation_context": oi_points,
            "daily_trend_alignment": daily_points,
            "volume_expansion_context": volume_points,
            "continuation_follow_through": continuation_points,
        }
        score = min(100, sum(components.values()))
        evidence = [
            f"{event['timeframe']} closed candle broke prior {event['lookback']}-bar range {direction}",
            f"Expansion {event['expansion_ratio']:.2f}x baseline · body {event['body_ratio']:.0%} · age {event['age']} bars",
        ]
        evidence.extend(daily_evidence)
        if spot_support or futures_support:
            evidence.append(f"Flow support {direction}: Spot {spot_support} · Futures {futures_support}")
        else:
            evidence.append("Spot/Futures chưa đồng thuận đủ; breakout vẫn là tín hiệu cấu trúc, không nâng quyền Entry.")
        if oi_expanding:
            evidence.append("OI expanding chỉ là participation context, không tự xác định hướng breakout.")
        if volume_ratio is not None:
            evidence.append(f"Volume ratio {volume_ratio:.2f}x median prior bars")
        if retest_detected:
            evidence.append("Đã có retest sau breakout và nến đóng giữ phía ngoài range.")
        if state == "RETEST_HOLD_CONTINUATION" and latest_touch and live_retest_hold:
            evidence.append("Live price đã rời vùng retest theo hướng breakout sau nến đóng giữ; retest không còn ở trạng thái in-progress.")
        if state == "FAILED_BREAKOUT":
            evidence.append("Giá đóng quay lại phía trong range; breakout hypothesis thất bại.")
        elif state == "SECOND_LEG":
            evidence.append("Giá đã vượt extreme của nến breakout sau nhịp giữ/retest; phát hiện leg tiếp diễn.")
        elif state == "EARLY_BREAKOUT":
            evidence.append("Nến 15m/1H vừa đóng phá range; cảnh báo sớm, chưa tự cấp Entry.")
        return {
            "state": state, "direction": direction, "timeframe": event["timeframe"],
            "event_age_bars": int(event["age"]), "breakout_time_ms": event.get("close_time_ms"),
            "score": score, "score_components": components,
            "daily_context": daily_context, "daily_context_aligned": daily_aligned,
            "flow_support": {"spot": spot_support, "futures": futures_support,
                             "spot_aligned_votes": spot_aligned, "futures_aligned_votes": futures_aligned},
            "oi_expanding_context": oi_expanding,
            "volume_ratio": round(volume_ratio, 3) if volume_ratio is not None else None,
            "range_high": round(float(event["range_high"]), 2),
            "range_low": round(float(event["range_low"]), 2),
            "breakout_level": round(level, 2), "trigger": round(trigger, 2),
            "invalidation": round(invalidation, 2),
            "event_extreme": round(float(event["event_high"] if direction == "BULLISH" else event["event_low"]), 2),
            "distance_pct": round(abs(price_now-level)/price_now*100.0, 3),
            "retest_tolerance": round(retest_tolerance, 2),
            "live_retest_hold": bool(live_retest_hold),
            "retest_detected": retest_detected,
            "entry_permission": "NEVER_FROM_BREAKOUT_RADAR",
            "invalidation_note": "Mốc invalidation của breakout hypothesis, không phải Stop Loss.",
            "score_note": "Điểm xếp hạng breakout/continuation evidence, không phải xác suất.",
            "evidence": evidence,
        }

    @classmethod
    def _build_prediction_radar(cls, candles_15m, candles_1h, candles_4h, price,
                                long_zones, short_zones, flow_snapshot, oi_snapshot, metrics,
                                candles_1d=None):
        """Early reversal and pre-breakout watches; scores are rankings, never probabilities/Entry."""
        def blocked():
            blank = {"state": "BLOCKED_NO_OHLC", "score": 0, "level": None,
                     "distance_pct": None, "trigger": None, "invalidation": None,
                     "evidence": ["Thiếu OHLC đóng hợp lệ 15M/1H/4H."],
                     "entry_permission": "NEVER_FROM_RADAR"}
            return {
                "status": "BLOCKED_NO_OHLC",
                "major_reversal": {"status": "BLOCKED_NO_OHLC", "best_side": None,
                                   "LONG": dict(blank, side="LONG"), "SHORT": dict(blank, side="SHORT")},
                "breakout": {"status": "BLOCKED_NO_OHLC", "direction": "UNRESOLVED",
                             "range_low": None, "range_high": None, "range_mid": None,
                             "trigger_up": None, "trigger_down": None, "invalidation": None,
                             "score": 0, "evidence": list(blank["evidence"]),
                             "entry_permission": "NEVER_FROM_RADAR"},
                "breakout_lifecycle": cls._build_breakout_lifecycle([], [], [], [], price, {}, {}),
                "daily_swing_cycle": cls._build_daily_swing_cycle([], [], [], [], price, {}, {}, {}),
            }

        c15, c1h, c4h = list(candles_15m or []), list(candles_1h or []), list(candles_4h or [])
        try:
            price_now = float(price)
        except (TypeError, ValueError, OverflowError):
            return blocked()
        if price_now <= 0 or min(len(c15), len(c1h), len(c4h)) < 40:
            return blocked()

        def num(value, default=None):
            try:
                value = float(value)
                return value if math.isfinite(value) else default
            except (TypeError, ValueError, OverflowError):
                return default

        def med(values):
            vals = sorted(x for x in (num(v) for v in values) if x is not None)
            if not vals:
                return None
            i = len(vals) // 2
            return vals[i] if len(vals) % 2 else (vals[i-1] + vals[i]) / 2.0

        def true_ranges(candles):
            out = []
            for i, candle in enumerate(candles):
                high, low = num(candle.get("high")), num(candle.get("low"))
                prev = num(candles[i-1].get("close")) if i else None
                if high is None or low is None or high < low:
                    continue
                tr = [high-low]
                if prev is not None:
                    tr.extend((abs(high-prev), abs(low-prev)))
                out.append(max(tr))
            return out

        flow_snapshot = flow_snapshot if isinstance(flow_snapshot, dict) else {}
        spot_map = flow_snapshot.get("spot") or {}
        futures_map = flow_snapshot.get("futures") or {}
        spot_map = spot_map if isinstance(spot_map, dict) else {}
        futures_map = futures_map if isinstance(futures_map, dict) else {}
        sb = sum(v == "BULLISH" for v in spot_map.values())
        ss = sum(v == "BEARISH" for v in spot_map.values())
        fb = sum(v == "BULLISH" for v in futures_map.values())
        fs = sum(v == "BEARISH" for v in futures_map.values())
        oi_snapshot = oi_snapshot if isinstance(oi_snapshot, dict) else {}
        oi15, oi1h = str(oi_snapshot.get("15m") or "UNKNOWN"), str(oi_snapshot.get("1h") or "UNKNOWN")
        metric_map = {str(x.get("id")): x for x in (metrics or []) if isinstance(x, dict)}
        funding = num((metric_map.get("funding_4h") or {}).get("value"))
        trader = str((metric_map.get("top_trader_1h") or {}).get("direction") or "").upper()
        atr15 = cls._atr(c15)
        atr1h = cls._atr(c1h) or 0.0
        s4h = cls._market_structure(c4h)
        swings_hi, swings_lo = s4h.get("swing_highs") or [], s4h.get("swing_lows") or []
        recent15 = c15[-4:]
        bodies = [abs(num(x.get("close"), 0.0)-num(x.get("open"), 0.0)) for x in recent15]
        pressure_down = sum(num(x.get("close"), 0.0) < num(x.get("open"), 0.0) for x in recent15)
        pressure_up = sum(num(x.get("close"), 0.0) > num(x.get("open"), 0.0) for x in recent15)
        prior_body = med(bodies[:-1])
        body_shrink = bool(prior_body and bodies and bodies[-1] <= max(prior_body*0.75, (atr15 or 0)*0.05))

        def reversal_side(side):
            zones = long_zones if side == "LONG" else short_zones
            candidates = []
            for zone in zones or []:
                if not isinstance(zone, dict):
                    continue
                lo, hi = num(zone.get("min_price")), num(zone.get("max_price"))
                if lo is None or hi is None:
                    continue
                lo, hi = sorted((lo, hi))
                verified = zone.get("verified_range_count")
                if verified is not None:
                    try:
                        if int(verified) <= 0:
                            continue
                    except (TypeError, ValueError):
                        continue
                if side == "LONG" and lo <= price_now:
                    edge = min(hi, price_now)
                    dist = max(0.0, (price_now-edge)/price_now*100.0)
                elif side == "SHORT" and hi >= price_now:
                    edge = max(lo, price_now)
                    dist = max(0.0, (edge-price_now)/price_now*100.0)
                else:
                    continue
                if dist <= 2.50:
                    candidates.append({"level": edge, "distance": dist, "source": "COIN_LIQUIDATION_ZONE",
                                       "invalidation_reference": (lo if side == "LONG" else hi),
                                       "coverage": int(zone.get("range_count") or len(zone.get("ranges") or []) or 1),
                                       "zone_score": num(zone.get("score"), 0.0) or 0.0})
            swings = swings_lo if side == "LONG" else swings_hi
            for swing in swings:
                level = num(swing.get("price"))
                if level is None or (side == "LONG" and level > price_now) or (side == "SHORT" and level < price_now):
                    continue
                dist = abs(price_now-level)/price_now*100.0
                if dist <= 2.50:
                    candidates.append({"level": level, "distance": dist, "source": "CONFIRMED_4H_SWING",
                                       "invalidation_reference": level,
                                       "coverage": 1, "zone_score": 0.0})
            if not candidates:
                return {"side": side, "state": "NO_NEAR_MAJOR_LEVEL", "score": 0,
                        "level": None, "distance_pct": None, "trigger": None, "invalidation": None,
                        "score_components": {}, "evidence": ["Không có cụm Coin/swing 4H trong 2.50%."],
                        "entry_permission": "NEVER_FROM_RADAR"}
            loc = min(candidates, key=lambda x: (x["distance"], -x["coverage"], -x["zone_score"]))
            dist, level = loc["distance"], loc["level"]
            proximity = 30 if dist <= .50 else 24 if dist <= 1.0 else 16 if dist <= 1.5 else 8
            confluence = 15 if loc["coverage"] >= 3 else 10 if loc["coverage"] == 2 else 4 if loc["source"] == "COIN_LIQUIDATION_ZONE" else 0
            if loc["zone_score"] >= 70:
                confluence = min(18, confluence+3)
            rejection = False
            rejection_candle = None
            zone_touch_candle = None
            for candle in recent15:
                opn, high = num(candle.get("open"), 0), num(candle.get("high"), 0)
                low, close = num(candle.get("low"), 0), num(candle.get("close"), 0)
                body = max(abs(close-opn), (atr15 or 0)*.02, 1e-9)
                crange = max(high-low, 1e-9)
                close_loc = (close-low)/crange
                lower_wick = max(0.0, min(opn, close)-low)
                upper_wick = max(0.0, high-max(opn, close))
                tol = max((atr15 or 0)*.35, price_now*.001)
                if side == "LONG":
                    zone_touched = low <= level+tol and high >= level-tol
                    rejected = zone_touched and lower_wick >= body*.65 and close_loc >= .58 and close >= level-tol
                else:
                    zone_touched = high >= level-tol and low <= level+tol
                    rejected = zone_touched and upper_wick >= body*.65 and close_loc <= .42 and close <= level+tol
                if zone_touched:
                    zone_touch_candle = candle
                if rejected:
                    rejection = True
                    rejection_candle = candle
            exhaustion = bool((pressure_down if side == "LONG" else pressure_up) >= 2 and body_shrink)
            # A radar trigger is meaningful only after a closed candle has interacted
            # with the candidate liquidity/swing level and shown rejection/exhaustion.
            # Do not derive a stale "trigger" from unrelated candles before price reaches the zone.
            reaction_candle = rejection_candle or (zone_touch_candle if exhaustion else None)
            side_name = "BULLISH" if side == "LONG" else "BEARISH"
            opposite_name = "BEARISH" if side == "LONG" else "BULLISH"
            spot_side_count = sum(v == side_name for v in spot_map.values())
            spot_opp_count = sum(v == opposite_name for v in spot_map.values())
            futures_side_count = sum(v == side_name for v in futures_map.values())
            futures_opp_count = sum(v == opposite_name for v in futures_map.values())
            spot_htf_ok = (spot_map.get("spot_cvd_1h") == side_name or
                           spot_map.get("spot_cvd_4h") == side_name)
            futures_htf_ok = futures_map.get("futures_cvd_1h") == side_name
            # A single counter-directional metric is not enough to say a whole venue supports a side.
            spot_ok = bool(spot_side_count >= 2 and spot_side_count > spot_opp_count and spot_htf_ok)
            futures_ok = bool(futures_side_count >= 2 and futures_side_count > futures_opp_count and futures_htf_ok)
            flow_points = 10 if spot_ok and futures_ok else 5 if spot_ok or futures_ok else 0
            flow_support_label = classify_reversal_radar_flow_support(spot_ok, futures_ok)
            oi_points = 5 if oi15 == "CONTRACTING" or oi1h == "CONTRACTING" else 0
            crowd_points = 0
            if side == "SHORT" and trader in ("LONG_BIAS", "LEAN_LONG_BIAS") and funding is not None and funding >= .01:
                crowd_points = 7
            elif side == "LONG" and trader in ("SHORT_BIAS", "LEAN_SHORT_BIAS") and funding is not None and funding <= -.01:
                crowd_points = 7
            swing_points = 5 if any(abs(num(x.get("price"), level)-level)/price_now*100 <= .35 for x in swings) else 0
            components = {"proximity": proximity, "liquidity_confluence": confluence,
                          "closed_15m_rejection": 20 if rejection else 0,
                          "pressure_exhaustion": 10 if exhaustion else 0,
                          "spot_futures_context": flow_points, "oi_context": oi_points,
                          "crowding_context": crowd_points, "4h_swing_overlap": swing_points}
            score = min(100, sum(components.values()))
            evidence = [f"{loc['source']} {cls._fmt_price(level)} · cách {dist:.2f}%"]
            if loc["coverage"] >= 2:
                evidence.append(f"Coin Heatmap hội tụ {loc['coverage']} khung")
            if rejection:
                evidence.append("Nến 15M đã đóng có wick rejection gần vùng")
            if exhaustion:
                evidence.append("Thân nến co lại sau chuỗi áp lực cùng hướng")
            if flow_points:
                evidence.append(
                    f"Flow context {side}: {flow_support_label} · "
                    f"Spot votes {spot_side_count}/{len(spot_map)} (opposing {spot_opp_count}) · "
                    f"Futures votes {futures_side_count}/{len(futures_map)} (opposing {futures_opp_count}) · "
                    "FULL METRIC ALIGNMENT NOT ESTABLISHED BY RADAR."
                )
            if oi_points:
                evidence.append("OI co lại: bối cảnh đóng vị thế, không xác định bên đóng")
            if crowd_points:
                evidence.append("Funding/Top Trader có dấu hiệu crowded ngược hướng dự kiến")
            if s4h.get("state") == ("BEARISH_LH_LL" if side == "LONG" else "BULLISH_HH_HL"):
                evidence.append("Radar ngược cấu trúc 4H hiện tại; cần thận trọng")
            buffer = max((atr15 or 0)*.05, price_now*.00015)
            invalidation_buffer = max((atr15 or 0)*.15, price_now*.0005)
            invalidation_reference = num(loc.get("invalidation_reference"), level)
            if side == "LONG":
                trigger = (num(reaction_candle.get("high"), price_now) + buffer) if reaction_candle else None
                invalidation = invalidation_reference - invalidation_buffer
                invalidation_touched_live = price_now <= invalidation
                invalidation_closed = num(c15[-1].get("close"), price_now) <= invalidation
            else:
                trigger = (num(reaction_candle.get("low"), price_now) - buffer) if reaction_candle else None
                invalidation = invalidation_reference + invalidation_buffer
                invalidation_touched_live = price_now >= invalidation
                invalidation_closed = num(c15[-1].get("close"), price_now) >= invalidation
            trigger_live_crossed = bool(trigger is not None and
                ((price_now >= trigger) if side == "LONG" else (price_now <= trigger)))
            trigger_closed_crossed = bool(trigger is not None and
                ((num(c15[-1].get("close"), price_now) > trigger) if side == "LONG"
                 else (num(c15[-1].get("close"), price_now) < trigger)))
            trigger_state = ("WAIT_ZONE_REACTION" if trigger is None else
                             "CLOSED_15M_TRIGGER_CROSSED" if trigger_closed_crossed else
                             "LIVE_TRIGGER_CROSSED_WAIT_15M_CLOSE" if trigger_live_crossed else
                             "NOT_CROSSED")
            state = classify_major_reversal_maturity(
                score, dist, rejection, flow_points, exhaustion,
                reaction_candle is not None, zone_touch_candle is not None,
                invalidation_closed=invalidation_closed,
                invalidation_live_touched=invalidation_touched_live,
            )
            if state == "LIVE_INVALIDATION_TOUCHED_WAIT_15M_CLOSE":
                evidence.append("Live price đã chạm mức vô hiệu hóa giả thuyết; chờ nến 15M đóng, không giữ trạng thái Building")
            elif state == "INVALIDATED_BY_CLOSED_15M":
                evidence.append("Nến 15M đóng qua mức vô hiệu hóa; giả thuyết radar đã mất hiệu lực")
            if reaction_candle is None:
                evidence.append("Chưa có nến 15M đóng phản ứng tại vùng; trigger chưa được tạo.")
            evidence.append("Vùng dự báo, chưa phải đảo chiều xác nhận/Entry")
            return {"side": side, "state": state, "score": score, "level": round(level, 2),
                    "level_source": loc["source"], "distance_pct": round(dist, 3),
                    "trigger": round(trigger, 2) if trigger is not None else None,
                    "invalidation": round(invalidation, 2),
                    "invalidation_reference": round(invalidation_reference, 2),
                    "invalidation_live_touched": bool(invalidation_touched_live),
                    "invalidation_closed_confirmed": bool(invalidation_closed),
                    "trigger_state": trigger_state,
                    "zone_reaction_detected": bool(reaction_candle is not None),
                    "zone_touch_detected": bool(zone_touch_candle is not None),
                    "zone_interaction_state": (
                        "AT_ZONE_WITH_REACTION" if reaction_candle is not None else
                        "AT_ZONE_NO_VALID_REACTION" if zone_touch_candle is not None else
                        "NEAR_ZONE_ONLY"
                    ),
                    "score_components": components,
                    "score_breakdown": major_reversal_score_breakdown(
                        components,
                        pressure_exhaustion_zone_specific=bool(exhaustion and zone_touch_candle is not None),
                    ),
                    "evidence": evidence,
                    "rejection_15m": rejection, "exhaustion_15m": exhaustion,
                    "pressure_exhaustion_zone_specific": bool(exhaustion and zone_touch_candle is not None),
                    "flow_support": {
                        "spot": spot_ok, "futures": futures_ok,
                        "scenario_support_label": flow_support_label,
                        "full_metric_alignment_status": "NOT_ESTABLISHED_BY_RADAR",
                        "spot_directional_votes": spot_side_count,
                        "spot_total_votes": len(spot_map),
                        "spot_opposing_votes": spot_opp_count,
                        "futures_directional_votes": futures_side_count,
                        "futures_total_votes": len(futures_map),
                        "futures_opposing_votes": futures_opp_count,
                    },
                    "structure_4h": s4h.get("state"), "entry_permission": "NEVER_FROM_RADAR",
                    "invalidation_note": "Mức vô hiệu hóa cố định ngoài biên swing/Heatmap; KHÔNG phải Stop Loss.",
                    "score_note": "Điểm xếp hạng bằng chứng, không phải xác suất."}

        rev_long, rev_short = reversal_side("LONG"), reversal_side("SHORT")
        rev_candidates = [x for x in (rev_long, rev_short)
                          if x["state"] in (
                              "AT_ZONE_REVERSAL_BUILDING", "NEAR_ZONE_REVERSAL_BUILDING",
                              "AT_ZONE_NO_REACTION_WATCH", "AT_ZONE_REACTION_WATCH",
                              "REVERSAL_BUILDING", "PRECURSOR_WATCH",
                          )]
        best_rev = max(rev_candidates, key=lambda x: (x["score"], -x["distance_pct"])) if rev_candidates else None
        major_status = best_rev["state"] if best_rev else "NO_MAJOR_REVERSAL_PRECURSOR"

        # Multi-horizon sideway radar uses 24/48/72 CLOSED 1H bars.
        # The latest closed candle is tested against prior range edges, not included
        # in those edges, so a breakout candle cannot expand its own trigger range.
        tr1h, tr4h = true_ranges(c1h), true_ranges(c4h)
        prior_tr1h = tr1h[:-1]
        med_r1 = med(prior_tr1h[-12:])
        med_p1 = med(prior_tr1h[-24:-12])
        ratio1 = med_r1/med_p1 if med_r1 and med_p1 else None
        med_r4, med_p4 = med(tr4h[-4:]), med(tr4h[-8:-4])
        ratio4 = med_r4/med_p4 if med_r4 and med_p4 else None
        close1 = num(c1h[-1].get("close"), price_now)
        atr1h = cls._atr(c1h) or med_r1 or max(price_now*.001, 1e-9)
        tol = max(atr1h*.18, price_now*.0007)
        buffer = max(atr1h*.10, price_now*.0003)
        last_tr = tr1h[-1] if tr1h else 0.0
        expansion = bool(med_r1 and last_tr >= med_r1*1.20)

        flow_dir, flow_points = "UNRESOLVED", 0
        if sb > ss and fb > fs:
            flow_dir, flow_points = "BULLISH", (18 if sb >= 2 and fb >= 2 else 12)
        elif ss > sb and fs > fb:
            flow_dir, flow_points = "BEARISH", (18 if ss >= 2 and fs >= 2 else 12)
        elif (sb+fb+ss+fs) > 0:
            flow_dir = "CONFLICT_OR_WEAK"
        oi_points = 7 if oi15 == "EXPANDING" and oi1h == "EXPANDING" else (
            4 if oi15 == "EXPANDING" or oi1h == "EXPANDING" else 0)

        lookback_candidates = []
        lookback_windows = {}
        for lookback in (24, 48, 72):
            key = str(lookback)
            if len(c1h) < lookback + 1:
                lookback_windows[key] = {
                    "lookback_bars": lookback, "status": "DATA_UNAVAILABLE",
                    "range_high": None, "range_low": None, "score": 0,
                    "reason": f"Need {lookback + 1} closed 1H candles; have {len(c1h)}.",
                }
                continue

            # Range is formed from the N bars immediately before the latest closed bar.
            window = c1h[-lookback-1:-1]
            window_tr = true_ranges(window)
            valid_tr = [value for value in window_tr if value is not None and value > 0]
            if len(valid_tr) < lookback - 2:
                lookback_windows[key] = {
                    "lookback_bars": lookback, "status": "INVALID_OHLC",
                    "range_high": None, "range_low": None, "score": 0,
                    "reason": "Missing/invalid true-range values in the selected 1H window.",
                }
                continue

            range_high = max(num(x.get("high"), price_now) for x in window)
            range_low = min(num(x.get("low"), price_now) for x in window)
            width = max(range_high-range_low, 1e-9)
            midpoint = (range_high+range_low)/2.0
            efficiency = width/max(sum(valid_tr), 1e-9)
            range_width_atr = width/max(atr1h, 1e-9)
            # Edge pressure is measured on the candle immediately before the
            # latest closed candle. The latest close is reserved for breakout or
            # invalidation checks so a reversal candle cannot masquerade as pressure.
            pressure_close = num(window[-1].get("close"), close1)
            upper_pos = (pressure_close-range_low)/width
            lower_pos = (range_high-pressure_close)/width
            upper_touches = sum(num(x.get("high"), 0) >= range_high-tol for x in window)
            lower_touches = sum(num(x.get("low"), 0) <= range_low+tol for x in window)
            min_edge_tests = max(3, int(math.ceil(lookback*.06)))
            upper_pressure = upper_touches >= min_edge_tests and upper_pos >= .65
            lower_pressure = lower_touches >= min_edge_tests and lower_pos >= .65

            compression_points, reasons = 0, []
            if ratio1 is not None:
                if ratio1 <= .65:
                    compression_points += 20
                    reasons.append(f"1H true-range co hẹp mạnh {ratio1:.2f}x")
                elif ratio1 <= .80:
                    compression_points += 15
                    reasons.append(f"1H true-range co hẹp {ratio1:.2f}x")
                elif ratio1 <= .90:
                    compression_points += 8
                    reasons.append(f"1H true-range giảm {ratio1:.2f}x")
            if efficiency <= .30:
                compression_points += 15
                reasons.append(f"Range efficiency thấp {efficiency:.2f}")
            elif efficiency <= .45:
                compression_points += 10
                reasons.append(f"Range overlap cao {efficiency:.2f}")
            if ratio4 is not None and ratio4 <= .80:
                compression_points += 8
                reasons.append(f"4H true-range co lại {ratio4:.2f}x")

            boundary_points = 18 if upper_pressure or lower_pressure else (
                12 if ((upper_touches >= 2 and upper_pos >= .70) or
                       (lower_touches >= 2 and lower_pos >= .70)) else 0)
            if upper_pressure:
                reasons.append(f"Giá ép biên trên; {upper_touches}/{lookback} lần test")
            if lower_pressure:
                reasons.append(f"Giá ép biên dưới; {lower_touches}/{lookback} lần test")

            directional_pressure = (
                (flow_dir == "BULLISH" and upper_pressure) or
                (flow_dir == "BEARISH" and lower_pressure)
            )
            directional_points = 8 if (
                (flow_dir == "BULLISH" and upper_pos >= .55) or
                (flow_dir == "BEARISH" and lower_pos >= .55)
            ) else 0
            breakout_score = min(
                100, compression_points + boundary_points + flow_points +
                oi_points + directional_points
            )
            compressed = bool(
                (ratio1 is not None and ratio1 <= .90 and efficiency <= .50) or
                (ratio1 is not None and ratio1 <= .70) or
                (ratio4 is not None and ratio4 <= .80 and efficiency <= .55)
            )
            if compressed and breakout_score >= 45 and directional_pressure:
                window_status = "PRE_BREAKOUT_WATCH"
                window_direction = flow_dir
            elif compressed:
                window_status = "COMPRESSION_DIRECTION_UNRESOLVED"
                window_direction = "UNRESOLVED"
            else:
                window_status = "NO_CLEAR_COMPRESSION"
                window_direction = "UNRESOLVED"

            broke_up = bool(close1 > range_high+buffer and expansion)
            broke_down = bool(close1 < range_low-buffer and expansion)
            if broke_up or broke_down:
                window_status = "BREAKOUT_ALREADY_MOVED"
                window_direction = "BULLISH" if broke_up else "BEARISH"
                reasons.append(
                    "Latest 1H close đã phá biên range với true-range expansion; "
                    "đây là breakout đã xảy ra, không còn là pre-alert."
                )

            candidate = {
                "lookback_bars": lookback, "status": window_status,
                "direction": window_direction, "score": breakout_score,
                "range_high": range_high, "range_low": range_low,
                "range_mid": midpoint, "range_efficiency": efficiency,
                "range_width_atr": range_width_atr,
                "upper_touches": upper_touches, "lower_touches": lower_touches,
                "minimum_edge_tests": min_edge_tests,
                "upper_pressure": upper_pressure, "lower_pressure": lower_pressure,
                "directional_pressure": directional_pressure,
                "compression_1h_ratio": ratio1, "compression_4h_ratio": ratio4,
                "compressed": compressed, "expansion": expansion,
                "breakout_up": broke_up, "breakout_down": broke_down,
                "score_components": {
                    "volatility_compression": compression_points,
                    "range_boundary_pressure": boundary_points,
                    "spot_futures_direction": flow_points,
                    "oi_participation_context": oi_points,
                    "flow_location_alignment": directional_points,
                },
                "evidence": reasons or [
                    f"Chưa đủ compression/overlap và edge pressure trong {lookback} nến 1H."
                ],
            }
            lookback_candidates.append(candidate)
            lookback_windows[key] = {
                "lookback_bars": lookback, "status": window_status,
                "direction": window_direction, "score": breakout_score,
                "range_high": round(range_high, 2), "range_low": round(range_low, 2),
                "range_efficiency": round(efficiency, 3),
                "range_width_atr": round(range_width_atr, 2),
                "upper_touches": upper_touches, "lower_touches": lower_touches,
                "minimum_edge_tests": min_edge_tests,
                "upper_pressure": upper_pressure, "lower_pressure": lower_pressure,
                "compressed": compressed,
            }

        if not lookback_candidates:
            return {
                **empty("BLOCKED_NO_1H_RANGE_WINDOW", "Không có đủ dữ liệu đóng cho cửa sổ range 24/48/72 nến 1H."),
                "daily_context": "UNAVAILABLE",
            }

        # Prioritize an actual closed breakout; otherwise use the shortest qualified
        # directional window, then the shortest unresolved compression window.
        breakout_events = [x for x in lookback_candidates
                           if x.get("breakout_up") or x.get("breakout_down")]
        directional_candidates = [
            x for x in lookback_candidates
            if x["status"] == "PRE_BREAKOUT_WATCH"
        ]
        compressed_candidates = [x for x in lookback_candidates if x["compressed"]]
        if breakout_events:
            selected = min(breakout_events, key=lambda x: x["lookback_bars"])
        elif directional_candidates:
            selected = min(directional_candidates, key=lambda x: x["lookback_bars"])
        elif compressed_candidates:
            selected = min(compressed_candidates, key=lambda x: x["lookback_bars"])
        else:
            selected = max(lookback_candidates, key=lambda x: (x["score"], -x["lookback_bars"]))

        range_high = selected["range_high"]
        range_low = selected["range_low"]
        midpoint = selected["range_mid"]
        efficiency = selected["range_efficiency"]
        range_width_atr = selected["range_width_atr"]
        upper_touches = selected["upper_touches"]
        lower_touches = selected["lower_touches"]
        upper_pressure = selected["upper_pressure"]
        lower_pressure = selected["lower_pressure"]
        breakout_score = selected["score"]
        breakout_direction = selected["direction"]
        breakout_status = selected["status"]
        reasons = list(selected["evidence"])
        if breakout_status == "PRE_BREAKOUT_WATCH":
            # A live quote outside the range is a heads-up only; 1H close remains the
            # structural confirmation. It is not a separate Entry or order instruction.
            if (breakout_direction == "BULLISH" and price_now > range_high+buffer) or (
                breakout_direction == "BEARISH" and price_now < range_low-buffer
            ):
                breakout_status = "LIVE_BREAKOUT_TOUCHED_WAIT_1H_CLOSE"
                reasons.append("Live ticker đã vượt biên; chờ nến 1H đóng để xác nhận breakout, không cấp Entry.")

        if breakout_status in ("PRE_BREAKOUT_WATCH", "LIVE_BREAKOUT_TOUCHED_WAIT_1H_CLOSE") and breakout_direction in ("BULLISH", "BEARISH"):
            live_invalidation_touched = (
                price_now < midpoint-buffer if breakout_direction == "BULLISH"
                else price_now > midpoint+buffer
            )
            closed_1h_invalidation = (
                close1 < midpoint-buffer if breakout_direction == "BULLISH"
                else close1 > midpoint+buffer
            )
        else:
            live_invalidation_touched = False
            closed_1h_invalidation = False
        invalidation_applicable = bool(
            breakout_status in ("PRE_BREAKOUT_WATCH", "LIVE_BREAKOUT_TOUCHED_WAIT_1H_CLOSE")
            and breakout_direction in ("BULLISH", "BEARISH")
        )
        if invalidation_applicable and closed_1h_invalidation:
            invalidation_state = "INVALIDATED_BY_CLOSED_1H"
            breakout_status = "PRE_BREAKOUT_HYPOTHESIS_INVALIDATED"
            reasons.append(
                f"1H candle đã đóng {close1:.2f} vượt midpoint invalidation {midpoint:.2f} "
                f"ngược hướng {breakout_direction}; compression hypothesis bị vô hiệu."
            )
        elif invalidation_applicable and live_invalidation_touched:
            invalidation_state = "LIVE_PRICE_CROSSED_WAIT_1H_CLOSE"
            reasons.append(
                f"Live ticker {price_now:.2f} đã vượt midpoint invalidation {midpoint:.2f} "
                f"ngược hướng {breakout_direction}; chờ nến 1H đóng, chưa xác nhận invalidation."
            )
        elif breakout_direction == "UNRESOLVED":
            invalidation_state = "NOT_APPLICABLE_DIRECTION_UNRESOLVED"
            reasons.append(
                "Chưa xác định hướng breakout; midpoint chỉ là mốc range, chưa thể gọi là invalidation."
            )
        elif breakout_direction not in ("BULLISH", "BEARISH"):
            invalidation_state = "NOT_APPLICABLE_NO_DIRECTION"
            reasons.append("Không có hướng breakout hợp lệ; midpoint chỉ là reference, invalidation chưa áp dụng.")
        elif not invalidation_applicable:
            invalidation_state = "NOT_APPLICABLE_NO_ACTIVE_HYPOTHESIS"
            reasons.append("Không có PRE_BREAKOUT_WATCH đang hoạt động; midpoint chỉ là mốc tham chiếu, không phải invalidation.")
        else:
            invalidation_state = "NOT_CROSSED"

        window_summary = " · ".join(
            f"{item['lookback_bars']}:{item['status']}"
            for item in lookback_candidates
        )
        breakout = {
            "status": breakout_status, "direction": breakout_direction, "score": breakout_score,
            "lookback_bars": selected["lookback_bars"],
            "available_lookbacks": [x["lookback_bars"] for x in lookback_candidates],
            "lookback_windows": lookback_windows, "lookback_summary": window_summary,
            "range_low": round(range_low, 2), "range_high": round(range_high, 2),
            "range_mid": round(midpoint, 2), "trigger_up": round(range_high+buffer, 2),
            "trigger_down": round(range_low-buffer, 2),
            "invalidation": round(midpoint, 2) if invalidation_applicable and not closed_1h_invalidation else None,
            "reference_level": round(midpoint, 2),
            "invalidation_reference": "1H_CLOSED_RANGE_MIDPOINT",
            "range_reference_scope": "SELECTED_24_48_72_CLOSED_1H_RANGE",
            "invalidation_state": invalidation_state,
            "invalidation_live_touched": bool(live_invalidation_touched),
            "invalidation_closed_confirmed": bool(closed_1h_invalidation),
            "invalidation_live_price": round(price_now, 2),
            "invalidation_1h_close": round(close1, 2),
            "compression_1h_ratio": round(ratio1, 3) if ratio1 is not None else None,
            "compression_4h_ratio": round(ratio4, 3) if ratio4 is not None else None,
            "range_efficiency": round(efficiency, 3),
            "range_width_atr": round(range_width_atr, 2),
            "upper_touches": upper_touches, "lower_touches": lower_touches,
            "upper_pressure": upper_pressure, "lower_pressure": lower_pressure,
            "flow_direction": flow_dir,
            "score_components": selected["score_components"],
            "evidence": reasons or ["Chưa đủ bằng chứng co hẹp biến động/range pressure."],
            "entry_permission": "NEVER_FROM_RADAR",
            "invalidation_note": "Midpoint của range 1H được chọn chỉ vô hiệu giả thuyết nén, KHÔNG phải Stop Loss.",
            "score_note": "Điểm xếp hạng compression/pressure/flow, không phải xác suất.",
        }
        breakout_lifecycle = cls._build_breakout_lifecycle(
            c15, c1h, c4h, candles_1d or [], price_now, flow_snapshot, oi_snapshot)
        daily_swing_cycle = cls._build_daily_swing_cycle(
            candles_1d or [], c4h, c1h, c15, price_now,
            flow_snapshot, oi_snapshot, breakout_lifecycle, long_zones, short_zones, metrics)
        daily_swing_cycle["market_assessment"] = build_trend_reversal_assessment(
            daily_swing_cycle, {"LONG": rev_long, "SHORT": rev_short}
        )
        return {
            "status": "READY",
            "major_reversal": {"status": major_status, "best_side": best_rev.get("side") if best_rev else None,
                               "LONG": rev_long, "SHORT": rev_short},
            "breakout": breakout,
            "breakout_lifecycle": breakout_lifecycle,
            "daily_swing_cycle": daily_swing_cycle,
            "data_basis": "CLOSED_BINANCE_USDM_OHLC_15M_1H_4H_1D_OPTIONAL",
            "note": "Prediction Radar độc lập Entry engine; không cấp Entry/SL/TP và không phải xác suất.",
        }

    @classmethod
    def _detect_reversal_setups(cls, price, ohlc_data, liquidation, metrics):
        """Detect early and confirmed reversal plans independently of the directional-flow bias.

        Uses only closed Binance Futures candles plus fresh parsed CoinGlass flow metrics.
        A sweep/reclaim creates an early conditional plan; a 15m structure break supported
        by 1H structure and flow creates a separate confirmation plan. It never sends orders.
        """
        empty_side = {
            "status": "WAIT_PRICE_ACTION", "lifecycle": "WAIT_SETUP", "signal": None, "level": None,
            "early": None, "confirmed": None,
            "reason": "Chưa có sweep/reclaim hoặc CHoCH 15M hợp lệ tại vùng cấu trúc/thanh khoản.",
        }
        empty_pre_alert = {
            "state": "WAIT_DATA", "side": None, "level": None, "level_source": None,
            "distance_pct": None, "score": 0, "absorption": False, "exhaustion": False,
            "spring_utad_watch": None, "evidence": [],
            "message": "Chờ OHLC 15M/1H/4H và Key Levels hợp lệ.",
        }
        result = {"LONG": dict(empty_side), "SHORT": dict(empty_side),
                  "pre_alerts": {"LONG": dict(empty_pre_alert), "SHORT": dict(empty_pre_alert)},
                  "early_reversal_candidates": {"LONG": {"state": "WAIT", "side": "LONG"},
                                                 "SHORT": {"state": "WAIT", "side": "SHORT"}},
                  "source": (ohlc_data or {}).get("source"),
                  "fetched_at_local": (ohlc_data or {}).get("fetched_at_local"),
                  "data_status": "WAIT_OHLC"}
        if not ohlc_data or ohlc_data.get("status") != "READY":
            block_reason = "OHLC không khả dụng; PRE-ALERT chỉ dùng CoinGlass price/Heatmap/metric. Entry và xác nhận cấu trúc bị khóa."
            return cls._set_pre_alert_only_mode(
                result, "PRE_ALERT_ONLY_OHLC_UNAVAILABLE", "WAIT_OHLC", block_reason,
                price, liquidation, metrics)

        frames = ohlc_data.get("timeframes") or {}
        if any(not (frames.get(tf) or {}).get("candles") for tf in ("15m", "1h", "4h")):
            block_reason = "Thiếu OHLC một trong ba khung 15M/1H/4H; PRE-ALERT chỉ dùng CoinGlass. Entry bị khóa."
            return cls._set_pre_alert_only_mode(
                result, "PRE_ALERT_ONLY_OHLC_INCOMPLETE", "WAIT_OHLC_INCOMPLETE", block_reason,
                price, liquidation, metrics)
        c15, c1h, c4h = (frames[tf]["candles"] for tf in ("15m", "1h", "4h"))
        c1d = (frames.get("1d") or {}).get("candles") or []
        if len(c15) < 40 or len(c1h) < 40 or len(c4h) < 40:
            block_reason = "OHLC chưa đủ 40 nến mỗi khung; PRE-ALERT chỉ dùng CoinGlass. Entry bị khóa."
            return cls._set_pre_alert_only_mode(
                result, "PRE_ALERT_ONLY_OHLC_WARMUP", "WAIT_OHLC_WARMUP", block_reason,
                price, liquidation, metrics)
        last_ref = c15[-1]
        # Binance chart snapshot and Binance USD-M Futures OHLC share the BTCUSDT
        # market basis. Their values are captured at different moments; a move since
        # the last closed 15m candle is normal and must not disable structure analysis.
        price_sync = (ohlc_data or {}).get("price_sync") or {}
        execution_price = price_sync.get("execution_price")
        candle_reference_price = float(last_ref["close"])
        live_reference_price = (float(execution_price) if execution_price is not None
                                else candle_reference_price)

        s15, s1h, s4h = (cls._market_structure(candles) for candles in (c15, c1h, c4h))
        atr = s15.get("atr") or cls._atr(c15)
        if not atr or atr <= 0:
            result["reason"] = "Không tính được ATR 15M hợp lệ."
            return result
        last = c15[-1]
        previous = c15[-2]
        # Candle pattern geometry stays on closed OHLC; live quote is used only for
        # distance/lifecycle/entry revalidation, never to rewrite candle evidence.
        close_price = live_reference_price
        body = max(abs(last["close"] - last["open"]), atr * 0.02)
        lower_wick = max(0.0, min(last["open"], last["close"]) - last["low"])
        upper_wick = max(0.0, last["high"] - max(last["open"], last["close"]))
        touch_tolerance = max(atr * 0.25, candle_reference_price * 0.0010)
        buffer = atr * 0.06

        metric_map = {m.get("id"): m for m in (metrics or []) if isinstance(m, dict)}
        def fresh_direction(metric_id):
            item = metric_map.get(metric_id) or {}
            if item.get("freshness") != "FRESH" or item.get("status") not in cls.DIRECTIONAL_STATUSES:
                return None
            return item.get("direction")

        flow_ids = {
            "spot": ("spot_cvd_15m", "spot_cvd_1h", "spot_cvd_4h", "spot_taker_delta_15m"),
            "futures": ("futures_cvd_15m", "futures_cvd_1h", "futures_taker_delta_15m"),
        }
        flow_snapshot = {group: {key: fresh_direction(key) for key in ids} for group, ids in flow_ids.items()}
        oi_snapshot = {
            "15m": fresh_direction("open_interest_delta_15m"),
            "1h": fresh_direction("open_interest_delta_1h"),
            "4h": fresh_direction("open_interest_delta_4h"),
        }

        def flow_support(direction):
            spot_count = sum(1 for value in flow_snapshot["spot"].values() if value == direction)
            futures_count = sum(1 for value in flow_snapshot["futures"].values() if value == direction)
            # For a reversal, both executed Spot and Futures flow must participate;
            # 1H/4H CVD can supply the higher-timeframe confirmation. OI is context,
            # not a directional vote: contraction can mean liquidation/closing on either side.
            higher_tf_support = (flow_snapshot["spot"].get("spot_cvd_1h") == direction or
                                 flow_snapshot["spot"].get("spot_cvd_4h") == direction or
                                 flow_snapshot["futures"].get("futures_cvd_1h") == direction)
            supportive = spot_count >= 1 and futures_count >= 1 and higher_tf_support
            return {"spot_count": spot_count, "futures_count": futures_count,
                    "supportive": bool(supportive), "spot": flow_snapshot["spot"],
                    "futures": flow_snapshot["futures"], "oi_context": dict(oi_snapshot)}

        long_zones = list(liquidation.get("long_zones") or liquidation.get("nearest_long_zones") or [])
        short_zones = list(liquidation.get("short_zones") or liquidation.get("nearest_short_zones") or [])
        s15_high = s15.get("swing_highs") or []
        s15_low = s15.get("swing_lows") or []
        s1h_high = s1h.get("swing_highs") or []
        s1h_low = s1h.get("swing_lows") or []

        def candidate_levels(side):
            levels = []
            if side == "LONG":
                if s1h_low:
                    levels.append((float(s1h_low[-1]["price"]), "1H_SWING_LOW"))
                if s15_low:
                    levels.append((float(s15_low[-1]["price"]), "15M_SWING_LOW"))
                for zone in long_zones:
                    lo, hi = zone.get("min_price"), zone.get("max_price")
                    if lo is not None and hi is not None:
                        levels.append(((float(lo) + float(hi)) / 2.0, "LONG_LIQUIDATION_ZONE"))
                    elif hi is not None:
                        levels.append((float(hi), "LONG_LIQUIDATION_ZONE"))
            else:
                if s1h_high:
                    levels.append((float(s1h_high[-1]["price"]), "1H_SWING_HIGH"))
                if s15_high:
                    levels.append((float(s15_high[-1]["price"]), "15M_SWING_HIGH"))
                for zone in short_zones:
                    lo, hi = zone.get("min_price"), zone.get("max_price")
                    if lo is not None and hi is not None:
                        levels.append(((float(lo) + float(hi)) / 2.0, "SHORT_LIQUIDATION_ZONE"))
                    elif lo is not None:
                        levels.append((float(lo), "SHORT_LIQUIDATION_ZONE"))
            unique = []
            seen = set()
            for level, source in levels:
                if not math.isfinite(level) or level <= 0:
                    continue
                key = round(level, 2)
                if key not in seen:
                    seen.add(key)
                    unique.append((level, source))
            return unique

        def _zone_distance(side, zone):
            lo, hi = zone.get("min_price"), zone.get("max_price")
            if lo is None or hi is None or close_price <= 0:
                return None, None
            lo, hi = float(lo), float(hi)
            if lo <= close_price <= hi:
                return 0.0, (lo + hi) / 2.0
            edge = hi if side == "LONG" else lo
            return abs(close_price - edge) / close_price * 100.0, edge

        def _pre_reversal_alert(side):
            """Early watch only: location + closed-candle rejection/exhaustion + flow context.

            This deliberately does NOT create an Entry. Entry plans still require a real
            Sweep/Reclaim or CHoCH in the separate reversal scanner.
            """
            zones = long_zones if side == "LONG" else short_zones
            candidates = []
            for zone in zones:
                distance, edge = _zone_distance(side, zone)
                if distance is None or distance > 1.25:
                    continue
                candidates.append((distance, edge, zone, "LIQUIDATION_ZONE"))
            # Swing levels provide a secondary location when a displayed liquidation
            # band is not the nearest actionable structure level.
            for level, source in candidate_levels(side):
                # A LONG pre-alert must be anchored to support at/below price;
                # a SHORT pre-alert must be anchored to resistance at/above price.
                if side == "LONG" and level > close_price + touch_tolerance:
                    continue
                if side == "SHORT" and level < close_price - touch_tolerance:
                    continue
                distance = abs(close_price - level) / close_price * 100.0
                if distance <= 1.25:
                    candidates.append((distance, level, {}, source))
            if not candidates:
                return {
                    "state": "WAIT", "side": side, "level": None, "level_source": None,
                    "distance_pct": None, "score": 0, "absorption": False, "exhaustion": False,
                    "spring_utad_watch": None, "evidence": [],
                    "message": "Chưa gần vùng thanh khoản/cấu trúc đủ quan trọng.",
                }
            distance, level, zone, level_source = min(candidates, key=lambda x: x[0])
            is_liquidity = level_source == "LIQUIDATION_ZONE"
            ranges = zone.get("ranges") or []
            coverage = int(zone.get("range_count") or len(ranges) or 1)
            zone_score = float(zone.get("score") or 0)

            recent = c15[-5:]
            candle_bodies = [abs(float(c["close"]) - float(c["open"])) for c in recent]
            prior_bodies = candle_bodies[:-1] or candle_bodies
            prior_sorted = sorted(prior_bodies)
            median_prior_body = prior_sorted[len(prior_sorted)//2] if prior_sorted else body
            current_body = max(abs(float(last["close"]) - float(last["open"])), atr * 0.02)
            candle_range = max(float(last["high"]) - float(last["low"]), atr * 0.02)
            close_location = (float(last["close"]) - float(last["low"])) / candle_range
            down_count = sum(1 for c in recent[-4:] if float(c["close"]) < float(c["open"]))
            up_count = sum(1 for c in recent[-4:] if float(c["close"]) > float(c["open"]))
            lower_wick_ratio = lower_wick / max(current_body, atr * 0.02)
            upper_wick_ratio = upper_wick / max(current_body, atr * 0.02)
            long_wick_rejection = lower_wick_ratio >= 0.65 and close_location >= 0.58
            short_wick_rejection = upper_wick_ratio >= 0.65 and close_location <= 0.42
            body_shrink = current_body <= max(median_prior_body * 0.72, atr * 0.06)
            long_failed_break = float(last["low"]) < float(previous["low"]) and float(last["close"]) > float(previous["low"])
            short_failed_break = float(last["high"]) > float(previous["high"]) and float(last["close"]) < float(previous["high"])

            oi_contracting = oi_snapshot.get("15m") == "CONTRACTING"
            oi_expanding = oi_snapshot.get("15m") == "EXPANDING"

            if side == "LONG":
                pressure_count = down_count
                rejection = bool(long_wick_rejection or long_failed_break)
                exhaustion = bool(pressure_count >= 2 and (body_shrink or long_wick_rejection))
                spring_watch = "SPRING_WATCH" if (float(last["low"]) < level - atr*0.02 and float(last["close"]) >= level) else None
                direction_hint = "LONG"
            else:
                pressure_count = up_count
                rejection = bool(short_wick_rejection or short_failed_break)
                exhaustion = bool(pressure_count >= 2 and (body_shrink or short_wick_rejection))
                spring_watch = "UTAD_WATCH" if (float(last["high"]) > level + atr*0.02 and float(last["close"]) <= level) else None
                direction_hint = "SHORT"

            # A nearby zone is not a touch. Only count a 15M touch when the closed
            # candle actually overlaps the liquidation band (or tightly tests a swing).
            if is_liquidity:
                zone_low = float(zone.get("min_price") if zone.get("min_price") is not None else level)
                zone_high = float(zone.get("max_price") if zone.get("max_price") is not None else level)
                zone_touch_detected = bool(float(last["high"]) >= zone_low and float(last["low"]) <= zone_high)
            else:
                zone_touch_detected = bool(
                    float(last["high"]) >= float(level) - touch_tolerance
                    and float(last["low"]) <= float(level) + touch_tolerance
                )

            flow_context = classify_pre_reversal_flow_context(
                side, flow_snapshot, price_rejection=rejection, price_exhaustion=exhaustion
            )
            flow_divergence = bool(flow_context["reversal_divergence"])
            absorption_candidate = bool(
                distance <= 1.0 and flow_context["counterflow_vs_htf"] and rejection
                and not flow_context["venue_disagreement"]
            )
            # Do not call a near-zone hypothesis absorption at the pool before an
            # actual 15M OHLC touch of that pool.
            absorption = bool(absorption_candidate and zone_touch_detected)

            evidence = []
            approach_score = 0
            reversal_evidence_score = 0
            flow_context_score = 0
            if distance <= 0.50:
                approach_score += 35; evidence.append(f"Giá cách vùng {distance:.2f}%")
            elif distance <= 0.75:
                approach_score += 27; evidence.append(f"Giá cách vùng {distance:.2f}%")
            elif distance <= 1.00:
                approach_score += 18; evidence.append(f"Giá cách vùng {distance:.2f}%")
            else:
                approach_score += 8; evidence.append(f"Giá cách vùng {distance:.2f}%")
            if is_liquidity and coverage >= 3:
                approach_score += 15; evidence.append("Heatmap hội tụ 3 khung")
            elif is_liquidity and coverage == 2:
                approach_score += 10; evidence.append("Heatmap hội tụ 2 khung")
            if zone_score >= 70:
                approach_score += 5; evidence.append(f"Zone confluence score {zone_score:.0f}/100")
            # These are overlapping descriptions of one 15M candle/auction event.
            # Count only the strongest observation in this evidence family.
            reversal_evidence_score = pre_reversal_candle_evidence_score(
                rejection, absorption, exhaustion
            )
            if rejection:
                evidence.append("Nến có râu từ chối/failed break")
            if absorption:
                evidence.append("Có dấu hiệu hấp thụ đối ứng (cần nến xác nhận thêm)")
            if exhaustion:
                evidence.append("Thân nến co lại sau chuỗi áp lực cùng hướng")
            if sum(bool(x) for x in (rejection, absorption, exhaustion)) > 1:
                evidence.append("Các dấu hiệu nến có tương quan; chỉ tính điểm cao nhất trong cùng nhóm")
            if absorption:
                evidence.append("Có phản ứng absorption candidate tại pool sau 15M touch; chưa phải xác nhận Daily.")
            elif absorption_candidate:
                evidence.append("Near-zone absorption hypothesis; 15M chưa chạm pool, không tính là absorption tại vùng.")
            if flow_context["state"] == "FLOW_DISAGREEMENT":
                evidence.append(
                    f"FLOW DISAGREEMENT: Spot {flow_context['venue_bias']['spot']} vs Futures "
                    f"{flow_context['venue_bias']['futures']}; không tính là Reversal Divergence."
                )
            elif flow_divergence:
                evidence.append(
                    "REVERSAL DIVERGENCE: HTF CVD và 15M counterflow đảo chiều trên cùng venue, "
                    "được hỗ trợ bởi nến rejection/exhaustion."
                )
                flow_context_score += flow_context["score_points"]
            elif flow_context["state"] == "COUNTERFLOW_WAIT_PRICE_RESPONSE":
                evidence.append("HTF và 15M có counterflow cùng venue, nhưng chưa có nến phản ứng; chưa tính Reversal Divergence.")
            elif flow_context["state"] == "HTF_PRESSURE_WITHOUT_COUNTERFLOW":
                evidence.append("HTF CVD còn áp lực cũ; chưa thấy counterflow 15M đủ điều kiện.")
            if oi_contracting:
                evidence.append("OI 15M co lại; chỉ là bối cảnh đóng vị thế/deleveraging, không cộng điểm hướng.")
            if oi_expanding:
                evidence.append("OI 15M mở rộng; chưa xác định bên mở vị thế, không cộng điểm hướng.")
            # OI is descriptive context only; it does not add directional/reversal points.
            score = min(100, approach_score + reversal_evidence_score + flow_context_score)
            qualifies_for_early_alert = bool(
                (zone_touch_detected and (rejection or exhaustion)) or flow_divergence
            )

            if score >= 60 and distance <= 1.0 and qualifies_for_early_alert:
                state = "PRE_REVERSAL_ALERT"
                message = f"PRE-REVERSAL ALERT {direction_hint}: vùng {cls._fmt_price(level)} cách giá {distance:.2f}% · total {score}/100; chưa phải Entry."
            elif distance <= 1.00:
                state = "OBSERVATION_ZONE"
                message = (f"OBSERVATION ZONE {direction_hint}: {cls._fmt_price(level)} cách giá {distance:.2f}% · "
                           f"approach {approach_score}/55 · candle reversal evidence {reversal_evidence_score}/50 · "
                           f"flow context {flow_context_score}/10; chưa xác nhận đảo chiều, chưa phải Entry.")
            else:
                state = "WATCHING"
                message = f"WATCH ZONE {direction_hint}: {cls._fmt_price(level)} đang cách giá {distance:.2f}%; chờ phản ứng xác nhận."
            if not evidence:
                evidence.append("Chỉ có vị trí thanh khoản; chưa có bằng chứng nến/dòng tiền đảo chiều.")
            if spring_watch:
                evidence.append("Có hình thái quét/reclaim kiểu Spring/UTAD; cần theo dõi cấu trúc xác nhận.")
            return {
                "state": state, "side": side, "level": round(float(level), 2),
                "level_source": level_source, "distance_pct": round(distance, 3),
                "score": score,
                "approach_score": min(100, approach_score),
                "reversal_evidence_score": min(100, reversal_evidence_score),
                "flow_context_score": min(100, flow_context_score),
                "score_type": "SEPARATED_APPROACH_CANDLE_EVIDENCE_FLOW_CONTEXT",
                "classification": state,
                "absorption": absorption,
                "near_zone_absorption_candidate": absorption_candidate and not zone_touch_detected,
                "absorption_scope": (
                    "AT_ZONE_15M_TOUCH" if absorption else
                    "NEAR_ZONE_HYPOTHESIS_ONLY" if absorption_candidate else "NONE"
                ),
                "zone_touch_detected": zone_touch_detected,
                "exhaustion": exhaustion, "rejection": rejection,
                "flow_divergence": flow_divergence,
                "flow_disagreement": bool(flow_context["venue_disagreement"]),
                "flow_context_state": flow_context["state"],
                "flow_venue_bias": dict(flow_context["venue_bias"]),
                "flow_counterflow_venues": list(flow_context["counterflow_venues"]),
                "oi_15m_state": oi_snapshot.get("15m"), "spring_utad_watch": spring_watch,
                "confluence_ranges": list(ranges), "confluence_count": coverage,
                "evidence": evidence, "message": message,
                "score_note": "Total score là approach + candle evidence (rejection/absorption/exhaustion chỉ lấy điểm cao nhất) + cùng-venue HTF/LTF Reversal Divergence. Spot/Futures disagreement và OI không cộng điểm; OI chỉ là context. Score không phải xác suất đảo chiều.",
            }

        pre_alerts = {
            "LONG": _pre_reversal_alert("LONG"),
            "SHORT": _pre_reversal_alert("SHORT"),
        }

        def targets_for(direction, reference_entry, stop):
            risk = abs(reference_entry - stop)
            if risk <= 0:
                return None, None, None
            raw_targets = []
            if direction == "LONG":
                for zone in short_zones:
                    value = zone.get("min_price")
                    if value is not None and float(value) > reference_entry:
                        raw_targets.append(float(value))
                raw_targets.extend(float(x["price"]) for x in s1h_high if float(x["price"]) > reference_entry)
                ordered = sorted(set(round(x, 2) for x in raw_targets))
            else:
                for zone in long_zones:
                    value = zone.get("max_price")
                    if value is not None and float(value) < reference_entry:
                        raw_targets.append(float(value))
                raw_targets.extend(float(x["price"]) for x in s1h_low if float(x["price"]) < reference_entry)
                ordered = sorted(set(round(x, 2) for x in raw_targets), reverse=True)

            # A liquidity band and a nearby swing price may be two readings of
            # the same pool (e.g. 44,160.4 vs 44,160.0). Keep only one target
            # inside a minimum spacing band; preserve the nearest target first.
            min_spacing = max(atr * 0.35, abs(reference_entry) * 0.0008)
            distinct = []
            for value in ordered:
                if not distinct or abs(value - distinct[-1]) >= min_spacing:
                    distinct.append(value)

            if direction == "LONG":
                acceptable = [x for x in distinct if 1.20 <= (x - reference_entry) / risk <= 3.00]
            else:
                acceptable = [x for x in distinct if 1.20 <= (reference_entry - x) / risk <= 3.00]
            if acceptable:
                tp1 = acceptable[0]
                # TP2 must be a genuinely separate liquidity/swing target.
                # Leave it blank when no second pool exists; never manufacture
                # another target a few dollars away from TP1.
                tp2 = acceptable[1] if len(acceptable) > 1 else None
                return round(tp1, 2), round(tp2, 2) if tp2 is not None else None, "LIQUIDITY_OR_1H_SWING"
            # Clearly labelled R-multiple fallback is used only when no forward
            # candidate target exists at all, not when a nearby pool fails RR.
            if not distinct:
                sign = 1.0 if direction == "LONG" else -1.0
                return (round(reference_entry + sign * 1.5 * risk, 2),
                        round(reference_entry + sign * 2.5 * risk, 2), "R_MULTIPLE_FALLBACK")
            return None, None, "TARGETS_OUTSIDE_RR"

        early_reversal_candidates = cls._build_early_reversal_candidates(
            c15, atr, live_reference_price, long_zones, short_zones,
            {"LONG": list(s1h_low) + list(s15_low),
             "SHORT": list(s1h_high) + list(s15_high)},
            flow_snapshot, oi_snapshot, max_age_bars=2)

        def build_plan(direction, signal_type, level, source, sweep_extreme, flow, confirmed,
                       event_candle=None, event_index=None):
            """Build a plan from a recent 15M event and evaluate subsequent retest candles.

            The event candle is kept separate from the latest candle so a sweep/CHoCH
            remains trackable for several closed 15M bars. A touch alone never marks
            ENTRY_READY: the latest closed candle must reject/hold the retest zone.
            """
            event_candle = event_candle or last
            event_index = len(c15) - 1 if event_index is None else int(event_index)
            after_event = c15[event_index + 1:]
            latest = c15[-1]
            if direction == "LONG":
                early_min = level - atr * 0.01
                early_max = level + atr * 0.16
                early_entry = (early_min + early_max) / 2.0
                stop = min(float(sweep_extreme), float(event_candle["low"]), float(level), early_entry - atr * 0.35) - atr * 0.05
                trigger_entry = float(event_candle["high"]) + buffer
                target1, target2, target_source = targets_for(direction, early_entry, stop)
                trigger_tp1, trigger_tp2, _ = targets_for(direction, trigger_entry, stop)
                early_rr = ((target1 - early_entry) / (early_entry - stop)
                            if target1 is not None and early_entry > stop else None)
                confirmed_rr = ((trigger_tp1 - trigger_entry) / (trigger_entry - stop)
                                if trigger_tp1 is not None and trigger_entry > stop else None)
                early_retest = bool(event_index < len(c15)-1 and
                                    float(latest["low"]) <= early_max + touch_tolerance and
                                    float(latest["close"]) >= level and
                                    float(latest["close"]) > float(latest["open"]))
                early_too_far = close_price > early_max + atr * 0.35
                trigger_audit = cls._trigger_confirmation_audit(
                    direction, trigger_entry, close_price, c15, event_index)
                trigger_passed = bool(trigger_audit["closed_15m_confirmed"])
                retest_tolerance = max(atr * 0.12, abs(trigger_entry) * 0.0006)
                confirmed_retest_index = None
                confirmed_retest = False
                if trigger_passed:
                    break_index = int(trigger_audit["first_break_index"])
                    confirmed_retest_index = next((
                        idx for idx, candle in enumerate(c15[break_index+1:], start=break_index+1)
                        if float(candle["low"]) <= trigger_entry + retest_tolerance and
                           float(candle["close"]) >= trigger_entry and
                           float(candle["close"]) > float(candle["open"])
                    ), None)
                    confirmed_retest = confirmed_retest_index is not None
            else:
                early_min = level - atr * 0.16
                early_max = level + atr * 0.01
                early_entry = (early_min + early_max) / 2.0
                stop = max(float(sweep_extreme), float(event_candle["high"]), float(level), early_entry + atr * 0.35) + atr * 0.05
                trigger_entry = float(event_candle["low"]) - buffer
                target1, target2, target_source = targets_for(direction, early_entry, stop)
                trigger_tp1, trigger_tp2, _ = targets_for(direction, trigger_entry, stop)
                early_rr = ((early_entry - target1) / (stop - early_entry)
                            if target1 is not None and stop > early_entry else None)
                confirmed_rr = ((trigger_entry - trigger_tp1) / (stop - trigger_entry)
                                if trigger_tp1 is not None and stop > trigger_entry else None)
                early_retest = bool(event_index < len(c15)-1 and
                                    float(latest["high"]) >= early_min - touch_tolerance and
                                    float(latest["close"]) <= level and
                                    float(latest["close"]) < float(latest["open"]))
                early_too_far = close_price < early_min - atr * 0.35
                trigger_audit = cls._trigger_confirmation_audit(
                    direction, trigger_entry, close_price, c15, event_index)
                trigger_passed = bool(trigger_audit["closed_15m_confirmed"])
                retest_tolerance = max(atr * 0.12, abs(trigger_entry) * 0.0006)
                confirmed_retest_index = None
                confirmed_retest = False
                if trigger_passed:
                    break_index = int(trigger_audit["first_break_index"])
                    confirmed_retest_index = next((
                        idx for idx, candle in enumerate(c15[break_index+1:], start=break_index+1)
                        if float(candle["high"]) >= trigger_entry - retest_tolerance and
                           float(candle["close"]) <= trigger_entry and
                           float(candle["close"]) < float(candle["open"])
                    ), None)
                    confirmed_retest = confirmed_retest_index is not None

            retest_zone_touched = False
            follow_through_candle_seen = False
            if trigger_passed:
                break_index = int(trigger_audit["first_break_index"])
                post_break_candles = c15[break_index + 1:]
                follow_through_candle_seen = bool(post_break_candles)
                if direction == "LONG":
                    retest_zone_touched = any(
                        float(candle["low"]) <= trigger_entry + retest_tolerance
                        for candle in post_break_candles
                    )
                else:
                    retest_zone_touched = any(
                        float(candle["high"]) >= trigger_entry - retest_tolerance
                        for candle in post_break_candles
                    )

            event_age = len(c15) - 1 - event_index
            live_target_quote_valid = bool(
                price_sync.get("live_quote_valid", False)
                and str(price_sync.get("execution_price_source") or "").upper()
                    == "BINANCE_USDM_FUTURES_LAST_PRICE"
            )
            early_math_plan_valid = bool(
                target1 is not None and early_rr is not None
                and math.isfinite(early_rr) and early_rr >= 1.20
            )
            confirmed_math_plan_valid = bool(
                trigger_tp1 is not None and confirmed_rr is not None
                and math.isfinite(confirmed_rr) and confirmed_rr >= 1.20
            )
            # The event candle itself also precedes any executable Entry: a TP1
            # touched inside that candle is already missed once the signal closes.
            event_window_candles = [event_candle] + after_event
            early_target_audit = audit_target_before_entry(
                direction, target1, event_window_candles, entry_ready=bool(early_retest),
                entry_candle_offset=(len(event_window_candles) - 1 if early_retest else None),
                live_price=close_price, live_quote_valid=live_target_quote_valid)
            confirmed_retest_offset = (
                confirmed_retest_index - event_index
                if confirmed_retest_index is not None else None)
            confirmed_target_audit = audit_target_before_entry(
                direction, trigger_tp1, event_window_candles,
                entry_ready=bool(confirmed and trigger_passed and confirmed_retest),
                entry_candle_offset=confirmed_retest_offset,
                live_price=close_price, live_quote_valid=live_target_quote_valid)
            early_target_missed = bool(
                early_math_plan_valid and early_target_audit["target_touched_before_entry"])
            confirmed_target_missed = bool(
                confirmed_math_plan_valid and confirmed_target_audit["target_touched_before_entry"])
            lifecycle_eval = cls._evaluate_setup_lifecycle(
                direction, level, stop, close_price, after_event, event_age, atr,
                cls.MAX_REVERSAL_EVENT_LIFETIME_BARS,
                live_quote_valid=bool(price_sync.get("live_quote_valid", False)),
                execution_price_source=price_sync.get("execution_price_source"))
            invalidated = lifecycle_eval["state"] == "INVALIDATED"
            expired = lifecycle_eval["state"] == "EXPIRED"
            if invalidated:
                early_status = "EARLY_ENTRY_INVALIDATED"
            elif expired:
                early_status = "EARLY_ENTRY_EXPIRED"
            elif early_target_missed:
                early_status = "EARLY_ENTRY_TARGET_REACHED_BEFORE_ENTRY"
            elif early_retest:
                early_status = "EARLY_ENTRY_READY"
            elif early_too_far:
                early_status = "EARLY_ENTRY_WAIT_RETEST"
            else:
                early_status = "EARLY_ENTRY_ARMED"
            if early_status == "EARLY_ENTRY_READY" and not (ohlc_data or {}).get("price_sync", {}).get("live_quote_valid", False):
                early_status = "EARLY_ENTRY_WAIT_LIVE_PRICE"
            early = {
                "status": early_status, "phase": "EARLY", "direction": direction,
                "target_before_entry_audit": early_target_audit,
                "entry_min": round(early_min, 2), "entry_max": round(early_max, 2),
                "entry": round(early_entry, 2), "stop_loss": round(stop, 2),
                "take_profit_1": round(target1, 2) if target1 is not None else None,
                "take_profit_2": round(target2, 2) if target2 is not None else None,
                "risk_reward_1": round(early_rr, 2) if early_rr is not None and math.isfinite(early_rr) else None,
                "target_source": target_source,
                "event_candle_index": event_index,
                "event_age_15m_bars": len(c15)-1-event_index,
                "trigger": ("Retest vùng Entry đã có nến rejection/hold 15M." if early_retest else
                            "Đã có Sweep/CHoCH; chờ nến 15M quay lại retest và đóng giữ đúng hướng."),
            }
            if invalidated:
                confirmed_status = "CONFIRMED_ENTRY_INVALIDATED"
            elif expired:
                confirmed_status = "CONFIRMED_ENTRY_EXPIRED"
            elif confirmed_target_missed:
                confirmed_status = "CONFIRMED_ENTRY_TARGET_REACHED_BEFORE_ENTRY"
            elif not confirmed:
                confirmed_status = "WAIT_CONFIRMATION"
            elif not trigger_passed:
                confirmed_status = "CONFIRMED_ENTRY_WAIT_TRIGGER"
            elif not confirmed_retest:
                confirmed_status = "CONFIRMED_ENTRY_WAIT_RETEST"
            else:
                confirmed_status = "CONFIRMED_ENTRY_READY"
            if confirmed_status == "CONFIRMED_ENTRY_READY" and not (ohlc_data or {}).get("price_sync", {}).get("live_quote_valid", False):
                confirmed_status = "CONFIRMED_ENTRY_WAIT_LIVE_PRICE"
            confirmed_plan = {
                "status": confirmed_status, "phase": "CONFIRMED", "direction": direction,
                "target_before_entry_audit": confirmed_target_audit,
                "entry": round(trigger_entry, 2),
                "retest_min": round(trigger_entry - retest_tolerance, 2),
                "retest_max": round(trigger_entry + retest_tolerance, 2),
                "stop_loss": round(stop, 2),
                "take_profit_1": round(trigger_tp1, 2) if trigger_tp1 is not None else None,
                "take_profit_2": round(trigger_tp2, 2) if trigger_tp2 is not None else None,
                "risk_reward_1": round(confirmed_rr, 2) if confirmed_rr is not None and math.isfinite(confirmed_rr) else None,
                "target_source": target_source,
                "trigger": (
                    ("Trigger đã được nến 15M đóng xác nhận, nhưng cấu trúc 1H/4H và flow Spot/Futures chưa đồng thuận; tiếp tục WAIT_CONFIRMATION."
                     if trigger_passed else
                     "Giá hiện tại đã chạm/vượt trigger nhưng chưa có nến 15M đóng xác nhận; không tính là breakout. Cấu trúc 1H/4H và flow cũng cần xác nhận."
                     if trigger_audit["live_price_crossed"] else
                     "Cần xác nhận cấu trúc 1H/4H và flow Spot/Futures; trigger chỉ được xác nhận bởi nến 15M đóng vượt ngưỡng.")
                    if not confirmed else
                    ("Giá live đã vượt trigger nhưng nến 15M chưa đóng vượt ngưỡng; tiếp tục WAIT_TRIGGER."
                     if trigger_audit["live_price_crossed"] else
                     "WAIT_TRIGGER: chờ 15M đóng phá ngưỡng. Sau đó phải có nến retest riêng; chạm ngưỡng đơn thuần chưa đủ.") if not trigger_passed else
                    "WAIT_RETEST: trigger đã được nến 15M đóng xác nhận, chờ nến retest riêng và rejection đúng hướng." if not confirmed_retest else
                    "Retest sau breakout đã bị từ chối/giữ đúng hướng; kiểm tra spread trước Entry."),
            }
            confirmed_plan.update({
                "trigger_confirmation_state": trigger_audit["state"],
                "trigger_live_price_crossed": trigger_audit["live_price_crossed"],
                "trigger_closed_15m_confirmed": trigger_audit["closed_15m_confirmed"],
                "trigger_retest_confirmed": bool(confirmed_retest),
                "trigger_progress_state": ("WAIT_RETEST" if trigger_passed and not confirmed_retest else
                                            "RETEST_CONFIRMED" if trigger_passed and confirmed_retest else
                                            trigger_audit["state"]),
                "entry_permission_confirmed": bool(confirmed),
                "entry_permission_status": ("PERMISSION_CONFIRMED" if confirmed else "WAIT_CONFIRMATION"),
                "trigger_confirmation_candle_close": trigger_audit["confirmation_candle_close"],
                "trigger_confirmation_candle_close_time_ms": trigger_audit["confirmation_candle_close_time_ms"],
                "latest_closed_15m_close": trigger_audit["latest_closed_15m_close"],
                "live_execution_reference": round(float(close_price), 2),
                "trigger_confirmation_rule": trigger_audit["rule"],
            })
            early_plan_valid = bool(early_math_plan_valid and not early_target_missed)
            confirmed_plan_valid = bool(confirmed_math_plan_valid and not confirmed_target_missed)
            confirmed_entry_ready = (confirmed_status == "CONFIRMED_ENTRY_READY" and confirmed_plan_valid)

            # Plan quality is independent from whether price has reached the entry trigger.
            early["plan_quality"] = "PLAN_VALID" if early_plan_valid else "NO_VALID_TP_RR"
            early["execution_status"] = "PLAN_VALID" if early_plan_valid else "WATCH_ONLY_NO_VALID_TP"
            early["entry_readiness"] = ("ENTRY_READY" if early_status == "EARLY_ENTRY_READY" and early_plan_valid else
                                         "WAIT_LIVE_PRICE_REVALIDATION" if early_status == "EARLY_ENTRY_WAIT_LIVE_PRICE" and early_plan_valid else
                                         "WAIT_RETEST" if early_plan_valid and early_status in ("EARLY_ENTRY_ARMED", "EARLY_ENTRY_WAIT_RETEST") else
                                         early_status)
            early["execution_reason"] = ("TP1 đã bị chạm trước khi Entry hợp lệ; bỏ kế hoạch Early cũ và chờ setup mới."
                if early_target_missed else
                "Kế hoạch có TP1/RR tối thiểu 1.20R; chưa phải Entry cho tới khi retest/rejection đạt điều kiện."
                if early_plan_valid else
                ("Không có TP1 phía trước đạt RR tối thiểu 1.20R; chỉ theo dõi, không coi là Entry plan."
                 if target_source == "TARGETS_OUTSIDE_RR" or target1 is None else
                 "Thiếu RR hợp lệ; chỉ theo dõi, không coi là Entry plan."))

            confirmed_plan["plan_quality"] = "PLAN_VALID" if confirmed_plan_valid else "NO_VALID_TP_RR"
            confirmed_plan["execution_status"] = "PLAN_VALID" if confirmed_plan_valid else "WATCH_ONLY_NO_VALID_TP"
            confirmed_plan["entry_readiness"] = ("ENTRY_READY" if confirmed_entry_ready else
                "WAIT_CONFIRMATION" if confirmed_status == "WAIT_CONFIRMATION" and confirmed_plan_valid else
                "WAIT_TRIGGER" if confirmed_status == "CONFIRMED_ENTRY_WAIT_TRIGGER" and confirmed_plan_valid else
                "WAIT_RETEST" if confirmed_status == "CONFIRMED_ENTRY_WAIT_RETEST" and confirmed_plan_valid else
                "WAIT_LIVE_PRICE_REVALIDATION" if confirmed_status == "CONFIRMED_ENTRY_WAIT_LIVE_PRICE" and confirmed_plan_valid else
                "WATCH_ONLY_NO_VALID_TP" if not confirmed_plan_valid else confirmed_status)
            confirmed_plan["execution_reason"] = ("TP1 đã bị chạm trước khi Entry hợp lệ; bỏ kế hoạch Confirmed cũ và chờ setup mới."
                if confirmed_target_missed else
                "Kế hoạch có TP1/RR tối thiểu 1.20R và trigger/retest đã xác nhận."
                if confirmed_entry_ready else
                "TP1/RR hợp lệ nhưng còn chờ xác nhận cấu trúc/flow 1H-4H hoặc trigger/retest."
                if confirmed_plan_valid else
                "Không có TP1 phía trước đạt RR tối thiểu 1.20R; chỉ theo dõi, không coi là Entry plan.")

            continuation_tp1, continuation_tp2, continuation_target_source = targets_for(
                direction, close_price, stop
            )
            continuation_target_audit = audit_target_before_entry(
                direction, continuation_tp1, event_window_candles,
                entry_ready=False, live_price=close_price,
                live_quote_valid=live_target_quote_valid,
            )
            continuation_target_missed = bool(
                continuation_target_audit.get("target_touched_before_entry")
            )
            continuation_plan = cls._build_no_retest_continuation_plan(
                direction,
                trigger_entry,
                close_price,
                latest,
                atr,
                stop,
                continuation_tp1,
                continuation_tp2,
                target_source=continuation_target_source,
                trigger_confirmed=trigger_passed,
                retest_confirmed=confirmed_retest,
                retest_zone_touched=retest_zone_touched,
                follow_through_candle_seen=follow_through_candle_seen,
                setup_invalidated=invalidated,
                setup_expired=expired,
                structure_flow_permission=confirmed,
                daily_permission=True,
                live_quote_valid=live_target_quote_valid,
                target_reached_before_entry=bool(confirmed_target_missed or continuation_target_missed),
            )
            continuation_plan.update({
                "event_age_15m_bars": event_age,
                "max_age_15m_bars": cls.MAX_REVERSAL_EVENT_LIFETIME_BARS,
                "target_before_entry_audit": continuation_target_audit,
                "trigger_confirmation_candle_close": trigger_audit["confirmation_candle_close"],
            })

            early_execution_valid = early_plan_valid
            confirmed_execution_valid = confirmed_plan_valid
            execution_eligibility = "PLAN_VALID" if (early_plan_valid or confirmed_plan_valid) else "WATCH_ONLY_NO_VALID_TP"

            lifecycle = cls._resolve_signal_lifecycle(
                invalidated=invalidated, expired=expired,
                trigger_closed=trigger_passed, retest_confirmed=confirmed_retest,
                entry_ready=bool((early_status == "EARLY_ENTRY_READY" and early_plan_valid) or confirmed_entry_ready),
                permission_confirmed=confirmed, confirmed_status=confirmed_status,
                early_status=early_status)
            missed_move = bool(
                (early_target_missed or confirmed_target_missed)
                and not (early_plan_valid or confirmed_plan_valid)
                and not invalidated and not expired)
            if missed_move:
                lifecycle = "TARGET_REACHED_BEFORE_ENTRY"
                lifecycle_eval = dict(lifecycle_eval)
                lifecycle_eval.update({
                    "state": "TARGET_REACHED_BEFORE_ENTRY",
                    "display_state": "TARGET_REACHED_BEFORE_ENTRY",
                    "reason": "TP1 đã bị chạm sau nến sự kiện nhưng trước khi một Entry hợp lệ được xác nhận; kế hoạch cũ đã lỡ nhịp và bị khóa.",
                    "invalidation_type": None, "bars_remaining": 0,
                    "eligible_closed_bars_remaining": 0, "expires_on_next_15m_close": False,
                    "target_before_entry_audit": early_target_audit if early_target_missed else confirmed_target_audit})
            if lifecycle == "SETUP_ARMED" and (early_status == "EARLY_ENTRY_READY" or confirmed_status == "CONFIRMED_ENTRY_READY"):
                # Structurally ready but watch-only when a valid TP/RR is unavailable
                # or live execution price has not been revalidated.
                pass
            lifecycle_reason = lifecycle_eval.get("reason")
            if lifecycle == "TARGET_REACHED_BEFORE_ENTRY":
                lifecycle_reason = lifecycle_eval.get("reason")
            elif lifecycle not in ("INVALIDATED", "EXPIRED"):
                lifecycle_reason = ("Đã phát hiện Sweep/Reclaim hoặc CHoCH; setup còn hiệu lực. "
                                    "Entry sớm cần retest có rejection; Entry xác nhận cần breakout rồi retest riêng.")
            return {"signal": signal_type, "level": round(level, 2), "level_source": source,
                    "lifecycle": lifecycle,
                    "sweep_extreme": round(float(sweep_extreme), 2), "event_age_15m_bars": event_age,
                    "expiry": lifecycle_eval, "invalidation_reason": lifecycle_eval.get("reason") if invalidated else None,
                    "target_before_entry_audit": {"early": early_target_audit, "confirmed": confirmed_target_audit},
                    "flow": flow, "early": early, "confirmed": confirmed_plan, "continuation": continuation_plan,
                    "execution_eligibility": execution_eligibility,
                    "watch_only_reason": ("Không có đường kế hoạch nào có TP1/RR hợp lệ; chỉ theo dõi cho đến khi có mục tiêu phù hợp hoặc sự kiện mới."
                                          if execution_eligibility != "PLAN_VALID" else None),
                    "reason": lifecycle_reason or "Setup có điều kiện; không phải lệnh đã khớp."}

        # Scan the current validity window plus the first expired bar. This lets
        # the engine explicitly label an event EXPIRED instead of silently keeping
        # an old setup Armed or dropping it without an audit trail.
        sweep_search_band = max(atr * 2.5, close_price * 0.02)
        scan_start = max(1, len(c15) - (cls.MAX_REVERSAL_EVENT_LIFETIME_BARS + 1))

        long_sweep = None
        for event_idx in range(len(c15)-1, scan_start-1, -1):
            candle = c15[event_idx]
            candle_body = max(abs(float(candle["close"])-float(candle["open"])), atr*0.02)
            candle_lower_wick = max(0.0, min(float(candle["open"]),float(candle["close"]))-float(candle["low"]))
            if not (float(candle["close"]) > float(candle["open"]) and candle_lower_wick >= candle_body*0.55):
                continue
            event_tolerance = max(atr*0.25, float(candle["close"])*0.0010)
            support_candidates = [(level, source) for level, source in candidate_levels("LONG")
                                  if not (source == "15M_SWING_LOW" and any(
                                      int(sw.get("index", -1)) >= event_idx and abs(float(sw["price"])-level) < 0.01
                                      for sw in s15_low))
                                  and level < float(candle["close"])+event_tolerance
                                  and level >= float(candle["low"])-sweep_search_band]
            support_candidates.sort(key=lambda item: abs(float(candle["low"])-item[0]))
            for level, source in support_candidates:
                if float(candle["low"]) <= level+event_tolerance and float(candle["close"]) >= level:
                    signal = "BULLISH_SPRING_CANDIDATE" if float(candle["low"]) < level-atr*0.02 else "BULLISH_SUPPORT_REJECTION"
                    long_sweep = (level, source, signal, candle, event_idx)
                    break
            if long_sweep:
                break

        bullish_break_level = s15_high[-1]["price"] if s15_high else None
        bullish_choch_event = None
        if bullish_break_level:
            for event_idx in range(len(c15)-1, scan_start-1, -1):
                candle, prior = c15[event_idx], c15[event_idx-1]
                if (float(prior["close"]) <= bullish_break_level and
                    float(candle["close"]) > bullish_break_level and
                    float(candle["close"]) > float(candle["open"])):
                    bullish_choch_event = (bullish_break_level, candle, event_idx)
                    break

        if long_sweep:
            level, source, signal, event_candle, event_idx = long_sweep
            flow = flow_support("BULLISH")
            confirmed = bool(s1h["state"] == "BULLISH_HH_HL" and s4h["state"] != "BEARISH_LH_LL" and flow["supportive"])
            result["LONG"] = build_plan("LONG", signal, level, source, event_candle["low"], flow, confirmed, event_candle, event_idx)
        elif bullish_choch_event:
            level, event_candle, event_idx = bullish_choch_event
            flow = flow_support("BULLISH")
            confirmed = bool(s1h["state"] == "BULLISH_HH_HL" and s4h["state"] != "BEARISH_LH_LL" and flow["supportive"])
            result["LONG"] = build_plan("LONG", "BULLISH_CHOCH_RETEST", float(level), "15M_BULLISH_CHOCH",
                                         min(event_candle["low"], c15[event_idx-1]["low"]), flow, confirmed, event_candle, event_idx)

        # SHORT: symmetric recent-candle scan for UTAD-like rejection and bearish CHoCH.
        short_sweep = None
        for event_idx in range(len(c15)-1, scan_start-1, -1):
            candle = c15[event_idx]
            candle_body = max(abs(float(candle["close"])-float(candle["open"])), atr*0.02)
            candle_upper_wick = max(0.0, float(candle["high"])-max(float(candle["open"]),float(candle["close"])))
            if not (float(candle["close"]) < float(candle["open"]) and candle_upper_wick >= candle_body*0.55):
                continue
            event_tolerance = max(atr*0.25, float(candle["close"])*0.0010)
            resistance_candidates = [(level, source) for level, source in candidate_levels("SHORT")
                                     if not (source == "15M_SWING_HIGH" and any(
                                         int(sw.get("index", -1)) >= event_idx and abs(float(sw["price"])-level) < 0.01
                                         for sw in s15_high))
                                     and level > float(candle["close"])-event_tolerance
                                     and level <= float(candle["high"])+sweep_search_band]
            resistance_candidates.sort(key=lambda item: abs(float(candle["high"])-item[0]))
            for level, source in resistance_candidates:
                if float(candle["high"]) >= level-event_tolerance and float(candle["close"]) <= level:
                    signal = "BEARISH_UTAD_CANDIDATE" if float(candle["high"]) > level+atr*0.02 else "BEARISH_RESISTANCE_REJECTION"
                    short_sweep = (level, source, signal, candle, event_idx)
                    break
            if short_sweep:
                break

        bearish_break_level = s15_low[-1]["price"] if s15_low else None
        bearish_choch_event = None
        if bearish_break_level:
            for event_idx in range(len(c15)-1, scan_start-1, -1):
                candle, prior = c15[event_idx], c15[event_idx-1]
                if (float(prior["close"]) >= bearish_break_level and
                    float(candle["close"]) < bearish_break_level and
                    float(candle["close"]) < float(candle["open"])):
                    bearish_choch_event = (bearish_break_level, candle, event_idx)
                    break

        if short_sweep:
            level, source, signal, event_candle, event_idx = short_sweep
            flow = flow_support("BEARISH")
            confirmed = bool(s1h["state"] == "BEARISH_LH_LL" and s4h["state"] != "BULLISH_HH_HL" and flow["supportive"])
            result["SHORT"] = build_plan("SHORT", signal, level, source, event_candle["high"], flow, confirmed, event_candle, event_idx)
        elif bearish_choch_event:
            level, event_candle, event_idx = bearish_choch_event
            flow = flow_support("BEARISH")
            confirmed = bool(s1h["state"] == "BEARISH_LH_LL" and s4h["state"] != "BULLISH_HH_HL" and flow["supportive"])
            result["SHORT"] = build_plan("SHORT", "BEARISH_CHOCH_RETEST", float(level), "15M_BEARISH_CHOCH",
                                          max(event_candle["high"], c15[event_idx-1]["high"]), flow, confirmed, event_candle, event_idx)

        for side in ("LONG", "SHORT"):
            if (result.get(side) or {}).get("signal"):
                early_reversal_candidates[side] = {
                    "state": "SUPERSEDED_BY_STRUCTURAL_SETUP", "side": side, "score": 0,
                    "entry_trigger": None, "invalidation": None, "take_profit_1": None,
                    "risk_reward_1": None, "execution_eligibility": "SEE_STRUCTURAL_SETUP",
                    "reason": "Đã có setup Sweep/CHoCH chính thức cùng hướng; dùng setup cấu trúc để tránh trùng tín hiệu.",
                    "requires_full_choch": False,
                }
        prediction_radar = cls._build_prediction_radar(
            c15, c1h, c4h, close_price, long_zones, short_zones,
            flow_snapshot, oi_snapshot, metrics, c1d)
        daily_swing_for_gate = prediction_radar.get("daily_swing_cycle") or {}
        # Apply the same 1D top/bottom warning gate used by Dashboard and PREPARE.
        daily_alerts_for_gate = App._dashboard_daily_alert_snapshot(daily_swing_for_gate, prediction_radar)
        result.update(data_status="READY", pre_alerts=pre_alerts,
                       prediction_radar=prediction_radar,
                       daily_alerts=daily_alerts_for_gate,
                      price_sync=price_sync,
                      early_reversal_candidates=early_reversal_candidates,
                      structure={"15m": s15["state"], "1h": s1h["state"], "4h": s4h["state"]},
                      flow_snapshot=flow_snapshot,
                      last_closed_15m={"open": last["open"], "high": last["high"], "low": last["low"], "close": last["close"],
                                       "close_time_ms": last.get("close_time_ms")})
        daily_bias_for_gate = str(daily_swing_for_gate.get("daily_bias") or "UNAVAILABLE").upper()
        result["daily_bias_for_gate"] = daily_bias_for_gate
        result = cls._apply_setup_priority(
            result, close_price, daily_alerts_for_gate, daily_bias=daily_bias_for_gate
        )
        if not result.get("active_directions"):
            if result.get("watch_only_directions"):
                result["reason"] = ("Có setup cấu trúc còn hiệu lực nhưng thiếu TP1/RR đạt chuẩn; giữ WATCH_ONLY để quan sát, "
                                     "không xếp là Entry plan. Tiếp tục quét mục tiêu/điểm đảo chiều mới.")
            elif result.get("daily_suppressed_directions"):
                result["reason"] = (
                    "Có sự kiện đảo chiều ngược hướng Daily nhưng bị hạ xuống AUDIT ONLY; "
                    "không có Active Setup được phép trong khi Daily turn warning còn hiệu lực."
                )
            else:
                result["reason"] = "Không có setup Armed còn hiệu lực; sự kiện cũ đã hết hạn/vô hiệu hoặc chưa có Sweep/CHoCH mới. Tiếp tục quét cơ hội mới."
        return result

    @classmethod
    def _build_trade_setup(cls, candidate, bias, price, ohlc_data, liquidation,
                           spot_confirmed, futures_confirmed, data_quality,
                           daily_bias="UNAVAILABLE", flow_confirmation_label=None,
                           full_flow_alignment=False):
        daily_bias = str(daily_bias or "UNAVAILABLE").upper()
        base = {"status": "WAIT_OHLC", "direction": None, "setup_type": None,
                "entry": None, "stop_loss": None, "take_profit_1": None, "take_profit_2": None,
                "risk_reward_1": None, "structure_status": "OHLC_NOT_AVAILABLE",
                "daily_bias": daily_bias, "daily_alignment_status": "NOT_CHECKED",
                "execution_lane": "TREND_WITH_DAILY_ONLY",
                "reason": "Chưa có dữ liệu OHLC 15m/1H/4H đã đóng; không tự tạo Entry/SL.",
                "source": (ohlc_data or {}).get("source"), "fetched_at_local": (ohlc_data or {}).get("fetched_at_local"),
                "flow_confirmation": bool(spot_confirmed and futures_confirmed),
                "flow_confirmation_label": (
                    flow_confirmation_label or classify_flow_confirmation_label(
                        full_flow_alignment, spot_confirmed, futures_confirmed
                    )
                ),
                "spot_scenario_confirmed": bool(spot_confirmed),
                "futures_scenario_confirmed": bool(futures_confirmed),
                "full_flow_alignment": bool(full_flow_alignment)}
        if not ohlc_data or ohlc_data.get("status") != "READY":
            errors = (ohlc_data or {}).get("errors") or []
            if errors:
                base["reason"] = "Không lấy được đầy đủ OHLC public futures: " + " | ".join(errors)[:500]
            return base
        frames = ohlc_data.get("timeframes") or {}
        if any(not (frames.get(tf) or {}).get("candles") for tf in ("15m", "1h", "4h")):
            base["reason"] = "Thiếu một trong ba khung OHLC 15m/1H/4H."
            return base
        c15 = frames["15m"]["candles"]
        c1h = frames["1h"]["candles"]
        c4h = frames["4h"]["candles"]
        last_reference = c15[-1]
        price_sync = (ohlc_data or {}).get("price_sync") or {}
        execution_price = price_sync.get("execution_price")
        live_quote_valid = bool(price_sync.get("live_quote_valid", False))
        execution_price_source = price_sync.get("execution_price_source")
        base.update(execution_price=execution_price,
                    execution_price_source=execution_price_source,
                    execution_price_age_seconds=price_sync.get("execution_price_age_seconds"),
                    price_sync_status=price_sync.get("status", "TIME_UNKNOWN"))
        s15 = cls._market_structure(c15)
        s1h = cls._market_structure(c1h)
        s4h = cls._market_structure(c4h)
        structure = {"15m": s15["state"], "1h": s1h["state"], "4h": s4h["state"]}
        base["structure"] = structure
        base["structure_status"] = f"15m {s15['state']} · 1H {s1h['state']} · 4H {s4h['state']}"
        if candidate not in ("BULLISH", "BEARISH") or bias not in ("BULLISH", "BEARISH"):
            base.update(status="WAIT_FLOW", reason="Directional flow chưa có một hướng trọng số rõ ràng.")
            return base
        base["direction"] = candidate

        # Trend entries are strategic continuation trades: they must agree with
        # the closed-candle 1D bias. Counter-trend attempts belong to the separate
        # Sweep/CHoCH reversal lane and must never pass as Trend Trade.
        if daily_bias not in ("BULLISH", "BEARISH"):
            if daily_bias == "MIXED":
                alignment_status = "DAILY_STRUCTURE_MIXED"
                reason = (
                    "Cấu trúc swing 1D hiện MIXED: các pivot xác nhận chưa tạo một hướng "
                    "BULLISH/BEARISH thống nhất; khóa Trend Entry, không tự ép chọn hướng. "
                    "Chỉ đánh giá đảo chiều qua nhánh Sweep/CHoCH riêng."
                )
            else:
                alignment_status = "DAILY_BIAS_UNAVAILABLE"
                reason = (
                    "Daily bias chưa có hướng BULLISH/BEARISH hợp lệ từ cấu trúc 1D đã đóng; "
                    "khóa Trend Entry. Kiểm tra độ đầy đủ OHLC 1D rồi chỉ đánh giá đảo chiều "
                    "qua nhánh Sweep/CHoCH riêng."
                )
            base.update(
                status="WAIT_DAILY_BIAS",
                daily_alignment_status=alignment_status,
                reason=reason,
            )
            return base
        if candidate != daily_bias:
            base.update(
                status="WAIT_DAILY_ALIGNMENT",
                daily_alignment_status="COUNTER_DAILY_TREND",
                execution_lane="COUNTER_TREND_BLOCKED_FROM_TREND_LANE",
                reason=(f"Flow đang nghiêng {candidate} nhưng Daily bias là {daily_bias}; "
                        "không mở Trend Entry ngược sóng 1D. Nếu có cơ hội, chỉ xét nhánh "
                        "Counter-Trend Reversal sau Sweep/Reclaim hoặc CHoCH và đủ Entry gates riêng."),
            )
            return base
        base["daily_alignment_status"] = "ALIGNED"
        if data_quality == "INCOMPLETE":
            base.update(status="WAIT_DATA_QUALITY", reason="Dữ liệu indicator core chưa đạt chất lượng để tạo setup.")
            return base
        if not (spot_confirmed and futures_confirmed):
            base.update(status="WAIT_FLOW_CONFIRMATION",
                        reason="Flow chưa đủ điều kiện: Spot cần ít nhất 2/4 với CVD 1H/4H hỗ trợ; Futures cần ít nhất 2/3 với CVD 1H hỗ trợ.")
            return base
        expected_1h = "BULLISH_HH_HL" if candidate == "BULLISH" else "BEARISH_LH_LL"
        opposite_4h = "BEARISH_LH_LL" if candidate == "BULLISH" else "BULLISH_HH_HL"
        if s1h["state"] != expected_1h:
            base.update(status="WAIT_1H_STRUCTURE", reason=f"Cấu trúc 1H chưa xác nhận {candidate}: cần {expected_1h}.")
            return base
        if s4h["state"] == opposite_4h:
            base.update(status="WAIT_4H_ALIGNMENT", reason=f"Cấu trúc 4H đang ngược hướng {candidate}; không mở setup ngược khung lớn.")
            return base
        last = c15[-1]
        atr = s15.get("atr") or cls._atr(c15)
        if not atr or atr <= 0:
            base.update(status="WAIT_ATR", reason="Không tính được ATR 15m hợp lệ để đặt buffer Entry/SL.")
            return base
        body = max(abs(last["close"] - last["open"]), atr * 0.02)
        lower_wick = min(last["open"], last["close"]) - last["low"]
        upper_wick = last["high"] - max(last["open"], last["close"])
        tolerance = max(atr * 0.35, last["close"] * 0.0015)
        support = s1h["swing_lows"][-1]["price"] if s1h["swing_lows"] else None
        resistance = s1h["swing_highs"][-1]["price"] if s1h["swing_highs"] else None
        setup_type = None
        previous = c15[-2] if len(c15) >= 2 else None
        if candidate == "BULLISH":
            support_rejection = bool(support and last["low"] <= support + tolerance and last["close"] >= support
                                     and last["close"] > last["open"] and lower_wick >= body * 1.2)
            breakout_retest = bool(resistance and previous and previous["close"] > resistance
                                   and last["low"] <= resistance + tolerance and last["close"] >= resistance
                                   and last["close"] > last["open"] and lower_wick >= body * 0.8)
            if support_rejection:
                setup_type = "BULLISH_SUPPORT_REJECTION"
            elif breakout_retest:
                setup_type = "BULLISH_BREAKOUT_RETEST"
        else:
            resistance_rejection = bool(resistance and last["high"] >= resistance - tolerance and last["close"] <= resistance
                                        and last["close"] < last["open"] and upper_wick >= body * 1.2)
            breakdown_retest = bool(support and previous and previous["close"] < support
                                    and last["high"] >= support - tolerance and last["close"] <= support
                                    and last["close"] < last["open"] and upper_wick >= body * 0.8)
            if resistance_rejection:
                setup_type = "BEARISH_RESISTANCE_REJECTION"
            elif breakdown_retest:
                setup_type = "BEARISH_BREAKDOWN_RETEST"
        if not setup_type:
            base.update(status="WAIT_15M_TRIGGER",
                        reason="Chưa có nến 15m rejection tại swing 1H phù hợp; không dùng riêng bias/liquidation để tạo Entry.")
            return base
        buffer = atr * 0.08
        if candidate == "BULLISH":
            entry = last["high"] + buffer
            protective = min(last["low"], s15["swing_lows"][-1]["price"] if s15["swing_lows"] else last["low"])
            stop = protective - atr * 0.15
            target_zones = [z for z in liquidation.get("short_zones", []) if z.get("min_price") and z["min_price"] > entry]
            target_zones.sort(key=lambda z: z["min_price"])
            tp1 = target_zones[0]["min_price"] if target_zones else None
            tp2 = target_zones[1]["min_price"] if len(target_zones) > 1 else None
            already_triggered = execution_price is not None and execution_price >= entry
            rr = ((tp1 - entry) / (entry - stop)) if tp1 is not None and entry > stop else None
        else:
            entry = last["low"] - buffer
            protective = max(last["high"], s15["swing_highs"][-1]["price"] if s15["swing_highs"] else last["high"])
            stop = protective + atr * 0.15
            target_zones = [z for z in liquidation.get("long_zones", []) if z.get("max_price") and z["max_price"] < entry]
            target_zones.sort(key=lambda z: z["max_price"], reverse=True)
            tp1 = target_zones[0]["max_price"] if target_zones else None
            tp2 = target_zones[1]["max_price"] if len(target_zones) > 1 else None
            already_triggered = execution_price is not None and execution_price <= entry
            rr = ((entry - tp1) / (stop - entry)) if tp1 is not None and stop > entry else None
        if tp1 is None:
            base.update(status="WAIT_LIQUIDITY_TARGET", setup_type=setup_type,
                        reason="Có nến rejection nhưng chưa có cụm liquidation hợp lệ nằm phía trước Entry để làm TP.")
            return base
        if rr is None or not math.isfinite(rr) or rr < 1.5:
            base.update(status="WAIT_RISK_REWARD", setup_type=setup_type,
                        reason=f"Risk/Reward tới TP1 ({rr:.2f}R) dưới 1.5; bỏ setup, không xuất Entry/SL có thể hành động." if rr is not None and math.isfinite(rr) else "Không tính được Risk/Reward hợp lệ; bỏ setup.")
            return base
        if not live_quote_valid:
            base.update(status="WAIT_LIVE_PRICE_REVALIDATION", setup_type=setup_type,
                        entry=round(entry, 2), stop_loss=round(stop, 2),
                        take_profit_1=round(tp1, 2), take_profit_2=round(tp2, 2) if tp2 else None,
                        risk_reward_1=round(rr, 2),
                        reason="Cấu trúc nến hợp lệ nhưng chưa có Binance USD-M Futures Last Price ticker còn fresh. Chart snapshot fallback chỉ dùng tham chiếu, không cấp quyền Entry.")
            return base
        if already_triggered:
            base.update(status="WAIT_RETEST", setup_type=setup_type,
                        reason="Giá Binance mới nhất đã vượt trigger Entry; setup cũ không còn hợp lệ. Không đuổi giá, chờ retest và xác nhận lại.")
            return base
        base.update(status="READY_CONDITIONAL_ENTRY", setup_type=setup_type, entry=round(entry, 2),
                    stop_loss=round(stop, 2), take_profit_1=round(tp1, 2),
                    take_profit_2=round(tp2, 2) if tp2 else None, risk_reward_1=round(rr, 2),
                    reason="Flow Spot >=2/4 và Futures >=2/3 có CVD khung lớn hỗ trợ, cấu trúc 1H/4H và nến rejection 15m đạt; Entry là trigger có điều kiện, không phải lệnh đã khớp.")
        return base

    @classmethod
    def _zone_text(cls, zone):
        if not zone: return "chưa có vùng đủ dữ liệu"
        band = cls._fmt_price(zone["min_price"]) if zone["min_price"]==zone["max_price"] else f"{cls._fmt_price(zone['min_price'])}–{cls._fmt_price(zone['max_price'])}"
        dist = zone.get("distance_abs_pct")
        dist_text = f"{dist:.2f}%" if dist is not None else "distance —"
        spread = zone.get("span_pct")
        spread_text = f" · spread {spread:.3f}%" if spread is not None else ""
        return f"{band} · cách {dist_text} · {zone['confluence_label']} · {zone['row_count']} mức{spread_text} · score {zone['score']:.0f}/100"

    @classmethod
    def format_report(cls, report):
        flow, pos, quality, liq = report["flow"], report["positioning"], report["data_quality"], report["liquidation"]
        labels={"BULLISH":"NGHIÊNG TĂNG","BEARISH":"NGHIÊNG GIẢM","PRELIMINARY_BULLISH":"TĂNG SƠ BỘ","PRELIMINARY_BEARISH":"GIẢM SƠ BỘ","CONFLICT":"XUNG ĐỘT","MIXED":"HỖN HỢP","UNKNOWN":"CHƯA CÓ HƯỚNG"}
        def group_text(g, share):
            if share is not None:
                share_text = f" · weighted share toward bias {share:.1f}%"
            elif g.get("bullish_weight_share_pct") is not None:
                share_text = (f" · weighted split Bull {g['bullish_weight_share_pct']:.1f}% / "
                              f"Bear {g['bearish_weight_share_pct']:.1f}%")
            else:
                share_text = ""
            return f"{g['state']} · Bull {g['bullish_count']} / Bear {g['bearish_count']} / Fresh {g['available_count']}/{g['total_count']} · coverage {g['coverage_pct']:.0f}%{share_text}"
        def level_text(x):
            if not x: return "—"
            return f"{x.get('price_display','—')} · {x.get('value_display','—')} · {x.get('distance_display','—')}"
        sync = (report.get("ohlc_data_status") or {}).get("price_sync") or {}
        live_close_delta = sync.get("live_vs_last_closed_15m_pct")
        live_close_delta_text = f"{live_close_delta:+.3f}%" if live_close_delta is not None else "—"
        snapshot_quote_delta = sync.get("snapshot_to_execution_quote_pct")
        snapshot_quote_delta_text = f"{snapshot_quote_delta:+.3f}%" if snapshot_quote_delta is not None else "—"
        lines=[
            "COINGLASS LEGEND "+APP_VERSION+" · BTC ANALYSIS ENGINE",
            "Thời điểm phân tích: "+report["created_at_local"],
            f"DATA QUALITY: {quality['status']} · {quality.get('completeness_state', 'DATA_INCOMPLETE')} / {quality.get('validation_state', 'DATA_WARNING')} · fresh metrics {quality.get('fresh_metrics', quality.get('fresh_directional_indicators', quality['fresh_parsed_indicators']))}/{quality.get('expected_metrics', quality.get('expected_indicators', EXPECTED_INDICATOR_COUNT))} · Key Levels verified {quality['verified_liquidation_ranges']}/3 · usable rows {liq['total_usable_levels']}",
            f"BTC Price (chart snapshot): {cls._fmt_price(report.get('btc_price'))}",
            (f"OHLC SYNC: {report.get('ohlc_data_status', {}).get('price_sync', {}).get('status', 'TIME_UNKNOWN')} · "
             f"capture→OHLC skew {report.get('ohlc_data_status', {}).get('price_sync', {}).get('capture_to_ohlc_skew_seconds') if report.get('ohlc_data_status', {}).get('price_sync', {}).get('capture_to_ohlc_skew_seconds') is not None else '—'}s"),
            (f"EXECUTION REFERENCE: {report.get('ohlc_data_status', {}).get('price_sync', {}).get('execution_reference_status', 'UNAVAILABLE')} · "
             f"{cls._fmt_price(report.get('ohlc_data_status', {}).get('price_sync', {}).get('execution_price'))} "
             f"({report.get('ohlc_data_status', {}).get('price_sync', {}).get('execution_price_source') or 'UNAVAILABLE'}) · "
             f"age {report.get('ohlc_data_status', {}).get('price_sync', {}).get('execution_price_age_seconds') if report.get('ohlc_data_status', {}).get('price_sync', {}).get('execution_price_age_seconds') is not None else '—'}s · "
             f"LIVE TICKER {('YES' if report.get('ohlc_data_status', {}).get('price_sync', {}).get('live_quote_valid') else 'NO; FALLBACK DOES NOT AUTHORIZE ENTRY')}"),
            f"Price delta audit: live vs last closed 15M {live_close_delta_text} · chart snapshot→execution quote {snapshot_quote_delta_text} (diagnostic only; không khóa OHLC).",
            "Policy: độ lệch giá live so với Close nến 15M không khóa OHLC; cấu trúc lấy từ nến Binance đã đóng, Entry được revalidate bằng ticker Binance mới hoặc snapshot còn fresh.",
            "",
            "1) DIRECTIONAL FLOW",
            f"Bias: {labels.get(flow['bias'],flow['bias'])} · Stage: {flow['stage']} · Confluence: {flow['confluence']} · Full alignment: {flow.get('full_flow_alignment', False)}",
            f"Rule score: {flow.get('signal_score_display') or 'N/A'} · {flow['signal_score_label']} (không phải xác suất)",
            "Score components: "+(", ".join(f"{k}={v}" for k,v in flow.get("score_components",{}).items()) if flow.get("score_components") else "không chấm do CONFLICT/thiếu hướng"),
            flow.get("score_method") or "Score method: Spot flow 45 + Futures flow 45 + Top Trader positioning 10; OI is context-only and contributes 0 directional points.",
            "Active metric set: 15 metrics; Order Book Depth/Bid-Ask panels are excluded from reversal scoring.",
            "OI Delta cycle handling: 15m / 1h / 4h tracked independently by UTC candle boundary; RESET_ZERO is retained as parsed data but excluded from OI interpretation. Equal values across timeframes are not a duplicate warning.",
            "Spot: "+group_text(flow["spot"], flow.get("spot_weighted_bias_share_pct")),
            "Futures: "+group_text(flow["futures"], flow.get("futures_weighted_bias_share_pct")),
            "OI directional score contribution: 0 · OI is participation/risk context only; " +
            str((flow.get("oi_participation_context") or {}).get("interpretation") or pos.get("open_interest_interpretation") or "Chưa đủ dữ liệu OI."),
            (f"Scenario gate: N/A · FLOW CONFLICT · Spot Bull {flow['spot']['bullish_count']}/4 Bear {flow['spot']['bearish_count']}/4 · "
             f"Futures Bull {flow['futures']['bullish_count']}/3 Bear {flow['futures']['bearish_count']}/3"
             if flow.get("scenario_gate_status") == "N/A_FLOW_CONFLICT" else
             f"Scenario gate: Spot {flow.get('spot_scenario_match_count') if flow.get('spot_scenario_match_count') is not None else 'N/A'}/4 · "
             f"Futures {flow.get('futures_scenario_match_count') if flow.get('futures_scenario_match_count') is not None else 'N/A'}/3 · "
             f"Status {flow.get('flow_confirmation_label', 'NOT_CONFIRMED')} · Spot scenario {flow.get('spot_scenario_confirmed', False)} · Futures scenario {flow.get('futures_scenario_confirmed', False)} · Full alignment {flow.get('full_flow_alignment', False)}"),
            "",
            "2) DERIVATIVES / POSITIONING / RISK",
            f"OI Delta 15M: {pos.get('open_interest_delta_15m') or '—'} [{pos.get('open_interest_delta_15m_state') or 'UNKNOWN'} · {pos.get('oi_delta_cycles', {}).get('15m', {}).get('state', 'UNKNOWN')}] · "
            f"OI Delta 1H: {pos.get('open_interest_delta_value') or '—'} [{pos.get('open_interest_delta_1h_state') or 'UNKNOWN'} · {pos.get('oi_delta_cycles', {}).get('1h', {}).get('state', 'UNKNOWN')}] · "
            f"OI Delta 4H: {pos.get('open_interest_delta_4h') or '—'} [{pos.get('open_interest_delta_4h_state') or 'UNKNOWN'} · {pos.get('oi_delta_cycles', {}).get('4h', {}).get('state', 'UNKNOWN')}]",
            f"Spot CVD 4H: {pos.get('spot_cvd_4h') or '—'} · OI 4H absolute: {pos.get('open_interest_4h') or '—'} (context only)",
            f"Top Trader: {pos['top_trader']} · Positions {pos.get('positions_ratio') if pos.get('positions_ratio') is not None else '—'} · Accounts {pos.get('accounts_ratio') if pos.get('accounts_ratio') is not None else '—'}",
            f"Funding: {pos.get('funding_value') or '—'} · {pos.get('funding_level') or 'UNKNOWN'}",
            "Crowding risk: "+pos["crowding_risk"]+" · "+pos["crowding_interpretation"],
            "",
            "3) KEY LIQUIDATION LEVELS BY RANGE · MODEL 2 / COIN",
        ]
        raw_audit_lines = [
            "", "1B) RAW METRICS AUDIT · ACTIVE METRICS",
            *format_raw_metric_audit_lines(report.get("metrics") or []),
            "Raw = source value; parsed = interpreted numeric value; dấu âm/dương được giữ nguyên. Status/Freshness phải đạt điều kiện mới được dùng trong scoring. Futures Taker Delta 15M ghi rõ bucket=CLOSED hoặc IN_PROGRESS; CLOSED dùng đủ chu kỳ, IN_PROGRESS là số liệu bucket chưa hoàn tất.",
        ]
        audit_insert_at = lines.index("2) DERIVATIVES / POSITIONING / RISK")
        lines[audit_insert_at:audit_insert_at] = raw_audit_lines
        for code in ("24h","3d","7d"):
            r=liq["per_range"][code]
            lines.append(f"{r['label']} [{r['freshness']} · {r['validation_status']} · refresh {r['refresh_confirmed']} · coordinate audit {r['coordinate_status']} {r['coordinate_matched_rows']}/{r['coordinate_dom_rows']}]")
            lines.append(f"  Nearest SHORT: {level_text(r['nearest_short'])} | Nearest LONG: {level_text(r['nearest_long'])}")
            lines.append(f"  Strongest shown SHORT: {level_text(r['strongest_short'])} | LONG: {level_text(r['strongest_long'])}")
            if r.get("side_price_mismatch_rows"):
                lines.append(f"  WARNING: {r['side_price_mismatch_rows']} row(s) có side không cùng phía với BTC hiện tại; không dùng làm target phía trước.")
        lines += ["", "4) LIQUIDITY ZONES / TARGET RANKING", "Phía trên giá – Short liquidation pools (candidate upward magnets):"]
        if liq["nearest_short_zones"]:
            for i,z in enumerate(liq["nearest_short_zones"],1): lines.append(f"  {i}. {cls._zone_text(z)} · ranges {','.join(x.upper() for x in z['ranges'])} · strongest shown {z.get('max_value_display') or '—'}")
        else: lines.append("  Chưa có cụm Short hợp lệ.")
        lines.append("Phía dưới giá – Long liquidation pools (candidate downward magnets):")
        if liq["nearest_long_zones"]:
            for i,z in enumerate(liq["nearest_long_zones"],1): lines.append(f"  {i}. {cls._zone_text(z)} · ranges {','.join(x.upper() for x in z['ranges'])} · strongest shown {z.get('max_value_display') or '—'}")
        else: lines.append("  Chưa có cụm Long hợp lệ.")
        lines.append("Strongest zones by relative score:")
        for side, zones in (("SHORT",liq["strongest_short_zones"]),("LONG",liq["strongest_long_zones"])):
            for z in zones[:2]: lines.append(f"  {side}: {cls._zone_text(z)} · {','.join(x.upper() for x in z['ranges'])}")
        if liq["overlap_clusters"]:
            lines.append("Exact cross-range overlaps (tolerance 0.30%):")
            for c in liq["overlap_clusters"][:8]: lines.append(f"  {c['side']} {cls._fmt_price(c['min_price'])}–{cls._fmt_price(c['max_price'])} · {','.join(x.upper() for x in c['ranges'])} · {c['count']} rows")
        else: lines.append("Exact overlap: chưa có mức giá trùng gần nhau giữa ít nhất hai Range.")
        lines.append(f"Zone clustering: max adjacent gap và total spread đều ≤ {cls.ZONE_MAX_SPAN_PCT:.2f}%; không nối chuỗi vượt giới hạn.")
        lines.append("Zone score = timeframe coverage + relative displayed value + density + proximity + data coverage; không phải xác suất.")
        lines.append("Chỉ xếp làm mục tiêu tương lai các cụm SHORT còn nằm trên BTC và LONG còn nằm dưới BTC; mức đã bị giá vượt qua không được coi là nam châm phía trước.")
        lines.append("Không cộng tổng value 24H + 3D + 7D vì các cửa sổ thời gian chồng lấn.")
        lines.append(f"Key Levels: fresh ranges {liq['fresh_range_count']}/3 · verified {liq['eligible_range_count']}/3 · time spread {liq['sample_spread_minutes']} phút")
        watch = report.get("near_liquidity_watch") or {}
        lines += ["", "4B) NEAR LIQUIDITY WATCH",
                  f"State: {watch.get('state', 'UNKNOWN')} · alert threshold {watch.get('threshold_pct', cls.NEAR_LIQUIDITY_ALERT_PCT):.2f}% · "
                  f"watch threshold {watch.get('watch_threshold_pct', cls.NEAR_LIQUIDITY_WATCH_PCT):.2f}%",
                  str(watch.get("message") or "Chưa có dữ liệu Near Liquidity Watch.")]
        for item in (watch.get("near_zones") or watch.get("watch_zones") or [])[:4]:
            lines.append(f"  {item['side']} {cls._fmt_price(item['min_price'])}–{cls._fmt_price(item['max_price'])} · "
                         f"distance {item['distance_pct']:.2f}% · {item['confluence_label']} · score {item['score']}/100")
            lines.append("    " + str(item.get("sweep_scenario") or "Chờ phản ứng giá và xác nhận dòng tiền."))
        lines.append("Near Liquidity Watch chỉ cảnh báo giá đang gần cụm lớn; cần chờ Sweep/Reclaim hoặc Break/Retest và xác nhận CVD/Taker trước khi tạo Entry.")
        setup = report.get("trade_setup") or {}
        def px(value): return cls._fmt_price(value) if value is not None else "—"
        setup_lines = [
            "", "5) TREND TRADE SETUP · ENTRY / SL / TP",
            f"Status: {setup.get('status', 'WAIT')} · Direction: {setup.get('direction') or '—'} · Setup: {setup.get('setup_type') or '—'}",
            f"Lifecycle: {setup.get('lifecycle', 'WAIT_SETUP')} · Entry trigger: {px(setup.get('entry'))} · Stop Loss: {px(setup.get('stop_loss'))} · TP1: {px(setup.get('take_profit_1'))} · TP2: {px(setup.get('take_profit_2'))} · RR1: {setup.get('risk_reward_1') if setup.get('risk_reward_1') is not None else '—'}",
            f"Structure: {setup.get('structure_status', '—')} · Flow confirmation: {setup.get('flow_confirmation_label', 'NOT_CONFIRMED')} "
            f"(Spot scenario {setup.get('spot_scenario_confirmed', False)} · Futures scenario {setup.get('futures_scenario_confirmed', False)} · "
            f"Full alignment {setup.get('full_flow_alignment', False)})",
            f"Daily bias gate: {setup.get('daily_bias', 'UNAVAILABLE')} · alignment {setup.get('daily_alignment_status', 'NOT_CHECKED')} · Trend Entry chỉ cùng hướng Daily.",
            f"Entry status: {setup.get('status', 'WAIT')} · không phải lệnh đã khớp.",
            "Reason: " + str(setup.get("reason", "Chưa đủ dữ liệu.")),
            "OHLC source: " + str((report.get("ohlc_data_status") or {}).get("source") or "Unavailable"),
        ]
        lines.extend(setup_lines)
        reversal = report.get("reversal_setups") or {}
        radar = reversal.get("prediction_radar") or {}
        major_radar = radar.get("major_reversal") or {}
        breakout_radar = radar.get("breakout") or {}
        lines.extend([
            "", "5B) PREDICTION RADAR · MAJOR REVERSAL / PRE-BREAKOUT",
            f"RADAR DATA: {radar.get('status', 'UNKNOWN')} · basis {radar.get('data_basis', '—')}",
            f"MAJOR REVERSAL: {major_radar.get('status', 'UNKNOWN')} · best side {major_radar.get('best_side') or '—'}",
        ])
        for radar_side in ("LONG", "SHORT"):
            candidate = major_radar.get(radar_side) or {}
            zone_interaction = candidate.get("zone_interaction_state")
            if not zone_interaction:
                zone_interaction = (
                    "AT_ZONE_WITH_REACTION" if candidate.get("zone_reaction_detected") else
                    "AT_ZONE_NO_VALID_REACTION" if candidate.get("zone_touch_detected") else
                    "NEAR_ZONE_ONLY"
                )
            lines.append(
                f"  {radar_side}: {candidate.get('state', 'UNKNOWN')} · score {candidate.get('score', 0)}/100 · "
                f"zone {px(candidate.get('level'))} · distance {candidate.get('distance_pct') if candidate.get('distance_pct') is not None else '—'}% · "
                f"trigger {px(candidate.get('trigger'))} · trigger state {candidate.get('trigger_state', '—')} · "
                f"zone interaction {zone_interaction} · 15M touches {candidate.get('zone_touch_detected', False)} · "
                f"zone reaction {'YES' if candidate.get('zone_reaction_detected') else 'NO'} · "
                f"hypothesis invalidation {px(candidate.get('invalidation'))}"
            )
            breakdown = candidate.get("score_breakdown") or major_reversal_score_breakdown(
                candidate.get("score_components") or {}
            )
            if candidate.get("score_components"):
                zone_specific = "YES" if candidate.get("pressure_exhaustion_zone_specific") else "NO"
                lines.append(
                    "    SCORE BREAKDOWN / RADAR RANK (points, not probability): "
                    f"PRECURSOR / LOCATION CONTEXT {breakdown.get('precursor_context_points', 0)} · "
                    f"ACTUAL ZONE-REACTION EVIDENCE {breakdown.get('actual_reversal_evidence_points', 0)} · "
                    f"LOCATION {breakdown.get('location_points', 0)} "
                    f"(proximity {breakdown.get('proximity_points', 0)} + liquidity {breakdown.get('liquidity_confluence_points', 0)}) · "
                    f"AT-ZONE REJECTION {breakdown.get('at_zone_rejection_points', 0)} · "
                    f"PRESSURE EXHAUSTION CONTEXT {breakdown.get('pressure_exhaustion_context_points', 0)} · "
                    f"AT-ZONE EXHAUSTION {breakdown.get('pressure_exhaustion_at_zone_points', 0)} "
                    f"(zone-specific {zone_specific}) · FLOW {breakdown.get('flow_context_points', 0)} · "
                    f"POSITIONING {breakdown.get('positioning_context_points', 0)} · "
                    f"4H STRUCTURE {breakdown.get('structure_4h_context_points', 0)} · "
                    f"uncapped {breakdown.get('uncapped_total_points', 0)} · radar rank {breakdown.get('total_points', candidate.get('score', 0))}/100"
                )
            if candidate.get("evidence"):
                lines.append("    Evidence: " + "; ".join(str(x) for x in candidate.get("evidence")[:4]))
        breakout_reference_label = (
            f"hypothesis invalidation {px(breakout_radar.get('invalidation'))}"
            if breakout_radar.get("invalidation") is not None else
            f"range midpoint/reference {px(breakout_radar.get('reference_level', breakout_radar.get('range_mid')))}"
        )
        lines.append(
            f"BREAKOUT RADAR: {breakout_radar.get('status', 'UNKNOWN')} · direction {breakout_radar.get('direction', 'UNRESOLVED')} · "
            f"selected {breakout_radar.get('lookback_bars', '—')}x1H · windows {breakout_radar.get('lookback_summary', '—')} · "
            f"score {breakout_radar.get('score', 0)}/100 · range {px(breakout_radar.get('range_low'))}–{px(breakout_radar.get('range_high'))} · "
            f"up trigger {px(breakout_radar.get('trigger_up'))} · down trigger {px(breakout_radar.get('trigger_down'))} · "
            f"{breakout_reference_label} · "
            f"reference {breakout_radar.get('invalidation_reference', '—')} · "
            f"live check {breakout_radar.get('invalidation_state', 'UNAVAILABLE')} · "
            f"live {px(breakout_radar.get('invalidation_live_price'))} · "
            f"1H close {px(breakout_radar.get('invalidation_1h_close'))}"
        )
        if breakout_radar.get("evidence"):
            lines.append("  Evidence: " + "; ".join(str(x) for x in breakout_radar.get("evidence")[:5]))
        continuation = radar.get("breakout_lifecycle") or {}
        lines.append(
            f"BREAKOUT LIFECYCLE: {continuation.get('state', 'UNKNOWN')} · {continuation.get('direction', 'UNRESOLVED')} · "
            f"TF {continuation.get('timeframe') or '—'} · age {continuation.get('event_age_bars') if continuation.get('event_age_bars') is not None else '—'} · "
            f"score {continuation.get('score', 0)}/100 · range {px(continuation.get('range_low'))}–{px(continuation.get('range_high'))} · "
            f"break level {px(continuation.get('breakout_level'))} · trigger {px(continuation.get('trigger'))} · "
            f"hypothesis invalidation {px(continuation.get('invalidation'))}"
        )
        if continuation.get("evidence"):
            lines.append("  Evidence: " + "; ".join(str(x) for x in continuation.get("evidence")[:6]))
        breakout_conflict = breakout_direction_conflict_note(breakout_radar, continuation)
        if breakout_conflict:
            lines.append(breakout_conflict)
        daily_swing = radar.get("daily_swing_cycle") or {}
        # Reuse the exact Daily alert gate used by the Dashboard and Trade Preparation.
        daily_alerts = App._dashboard_daily_alert_snapshot(daily_swing, radar)
        trend_setup = report.get("trade_setup") or {}
        trend_direction = str(trend_setup.get("direction") or "").upper()
        trend_side = ("LONG" if trend_direction in ("LONG", "BULLISH") else
                      "SHORT" if trend_direction in ("SHORT", "BEARISH") else None)
        trend_daily_gate = daily_setup_suppression_reason(trend_side, daily_alerts) if trend_side else ""
        if trend_daily_gate:
            lines.append(
                f"TREND TRADE DAILY DIRECTION GATE: AUDIT ONLY · SUPPRESSED BY {trend_daily_gate} · "
                f"RAW STATUS {trend_setup.get('status', 'WAIT')} · không được coi là Entry hợp lệ."
            )
        assessment = daily_swing.get("market_assessment") or build_trend_reversal_assessment(daily_swing, major_radar)
        lines.extend([
            "MARKET ASSESSMENT · TWO INDEPENDENT AXES",
            f"TREND STRENGTH: {assessment.get('trend_strength', 'UNRESOLVED')} · "
            f"{assessment.get('trend_direction', 'UNRESOLVED')} · "
            f"{assessment.get('trend_strength_score', 0)}/100 · Daily Bias {assessment.get('daily_bias', 'UNKNOWN')}",
            f"DAILY CONTEXT SPLIT: {assessment.get('trend_context_label', 'MACRO/STRUCTURE/LEG UNAVAILABLE')} · "
            f"BASIS {assessment.get('trend_direction_basis', 'UNAVAILABLE')}",
            f"REVERSAL RISK: {assessment.get('reversal_risk', 'UNAVAILABLE')} · "
            f"{assessment.get('reversal_side') or '—'} · "
            f"{assessment.get('reversal_risk_score', 0)}/100",
            "REVERSAL RISK SCOPE: Daily swing/major-liquidity radar + 4H/1H structure + Daily flow context.",
            "INTRADAY PRE-REVERSAL SCOPE: 15M early-warning lane is separate and is NOT added to Daily Reversal Risk.",
            f"REVERSAL REFERENCE: {assessment.get('reversal_reference_direction', assessment.get('trend_direction', 'UNRESOLVED'))} · "
            f"BASIS {assessment.get('reversal_reference_basis', 'UNAVAILABLE')}",
            f"UNIFIED DECISION: {assessment.get('decision_label', 'WAIT')} · "
            f"{assessment.get('decision_code', 'WAIT')} · {assessment.get('next_action', '—')}",
            "Trend Strength và Reversal Risk được chấm độc lập; score không phải xác suất. Heatmap proximity đơn lẻ không làm tăng Reversal Risk.",
        ])
        if assessment.get("trend_evidence"):
            lines.append("  TREND EVIDENCE: " + "; ".join(str(x) for x in assessment.get("trend_evidence")[:6]))
        if assessment.get("reversal_evidence"):
            lines.append("  REVERSAL EVIDENCE: " + "; ".join(str(x) for x in assessment.get("reversal_evidence")[:6]))
        lines.append(
            f"{daily_cycle_context_label(daily_swing, assessment)} · score {daily_swing.get('score', 0)}/100 · "
            f"1D close {px(daily_swing.get('daily_close'))} · SMA20 {px(daily_swing.get('sma20'))} · "
            f"SMA50 {px(daily_swing.get('sma50'))} · 20D range {px(daily_swing.get('range_low'))}–{px(daily_swing.get('range_high'))}"
        )
        daily_structure = daily_swing.get("daily_structure") or {}
        lines.append(
            f"DAILY TREND BASIS: structure {daily_swing.get('daily_structure_status', 'UNAVAILABLE')} · "
            f"structure bias {daily_swing.get('daily_structure_bias', 'MIXED')} · "
            f"effective bias {daily_swing.get('daily_bias', 'UNKNOWN')} · "
            f"basis {daily_swing.get('daily_bias_basis', '—')} · confidence {daily_swing.get('daily_bias_confidence', '—')} · "
            f"SMA backdrop {daily_swing.get('daily_ma_bias', 'UNAVAILABLE')} · "
            f"MA conflict {daily_swing.get('daily_bias_conflict', False)} · "
            f"structure invalidation {px(daily_swing.get('daily_structure_invalidation'))}"
        )
        lines.append(
            "  1D STRUCTURE PIVOTS: highs "
            + (", ".join(px(x) for x in daily_structure.get("last_two_highs", [])) or "—")
            + " · lows "
            + (", ".join(px(x) for x in daily_structure.get("last_two_lows", [])) or "—")
            + f" · HH change {daily_structure.get('higher_high_pct', '—')}% · "
            + f"HL change {daily_structure.get('higher_low_pct', '—')}%"
        )
        lines.append(
            f"DAILY SWING EXECUTION: {daily_swing.get('entry_lane', 'UNKNOWN')} · "
            f"4H {((daily_swing.get('structure') or {}).get('4h', 'UNKNOWN'))} · "
            f"1H {((daily_swing.get('structure') or {}).get('1h', 'UNKNOWN'))} · "
            f"15M {((daily_swing.get('structure') or {}).get('15m', 'UNKNOWN'))} · "
            f"next action: {daily_swing.get('next_action', '—')}"
        )
        trend_flow = daily_swing.get("trend_flow_support") or {}
        pullback_flow = daily_swing.get("pullback_flow_support") or daily_swing.get("swing_flow_support") or {}
        lines.append(
            f"DAILY TREND FLOW: {trend_flow.get('direction', 'UNRESOLVED')} · "
            f"Spot {bool(trend_flow.get('spot'))} ({trend_flow.get('spot_aligned_votes', 0)} votes) · "
            f"Futures {bool(trend_flow.get('futures'))} ({trend_flow.get('futures_aligned_votes', 0)} votes)"
        )
        lines.append(
            f"DAILY ACTIVE LEG / PULLBACK FLOW: {pullback_flow.get('direction', 'UNRESOLVED')} · "
            f"Spot {bool(pullback_flow.get('spot'))} ({pullback_flow.get('spot_aligned_votes', 0)} votes) · "
            f"Futures {bool(pullback_flow.get('futures'))} ({pullback_flow.get('futures_aligned_votes', 0)} votes) · "
            "timing context only, not a Daily trend vote"
        )
        turn_radar = daily_swing.get("liquidity_turn_radar") or {}
        lines.append(
            f"DAILY LIQUIDITY TURN RADAR: {turn_radar.get('status', 'UNKNOWN')} · "
            f"best side {turn_radar.get('best_side') or '—'} · "
            "TOP = vùng Short Liquidation / BOTTOM = vùng Long Liquidation."
        )
        for radar_key, radar_label in (("TOP", "TOP / SHORT"), ("BOTTOM", "BOTTOM / LONG")):
            turn_item = turn_radar.get(radar_key) or {}
            lines.append(
                f"  {radar_label}: {turn_item.get('state', 'UNKNOWN')} · "
                f"zone {px(turn_item.get('min_price'))}–{px(turn_item.get('max_price'))} · "
                f"distance {turn_item.get('distance_pct') if turn_item.get('distance_pct') is not None else '—'}% · "
                f"reaction {turn_item.get('daily_reaction', '—')} · score {turn_item.get('score', 0)}/100"
            )
            if turn_item.get("effort_location"):
                lines.append(
                    f"    15M ZONE INTERACTION: {turn_item.get('effort_location')} · "
                    f"touch count {turn_item.get('intraday_zone_touch_count', 0)} · "
                    f"tolerance ±{turn_item.get('intraday_zone_tolerance') if turn_item.get('intraday_zone_tolerance') is not None else '—'}"
                )
            if ("daily_acceptance_confirmed" in turn_item
                    or "live_reclaimed_after_acceptance" in turn_item):
                lines.append(
                    f"    LIVE RECLAIM AUDIT: daily acceptance {turn_item.get('daily_acceptance_confirmed', '—')} · "
                    f"live reclaimed {turn_item.get('live_reclaimed_after_acceptance', '—')} · "
                    f"1D close {px(daily_swing.get('daily_close'))} · "
                    f"live {px(turn_item.get('live_price'))} · "
                    f"zone {px(turn_item.get('min_price'))}–{px(turn_item.get('max_price'))} · "
                    f"threshold ±{turn_item.get('live_reclaim_tolerance') if turn_item.get('live_reclaim_tolerance') is not None else '—'}"
                )
            if turn_item.get("evidence"):
                lines.append("    Evidence: " + "; ".join(str(x) for x in turn_item.get("evidence")[:5]))
        lines.append(str(turn_radar.get("note") or "Daily liquidity radar chưa có dữ liệu."))
        daily_watch = daily_swing.get("breakout_watch") or {}
        daily_watch_status = str(daily_watch.get("status") or "").upper()
        daily_watch_direction = str(daily_watch.get("direction") or "UNRESOLVED").upper()
        if daily_watch_status in ("PRE_BREAKOUT_WATCH", "TRIGGER_TOUCHED_WAIT_1D_CLOSE"):
            if daily_watch_direction == "BULLISH":
                threshold = daily_watch.get("trigger_long")
                watch_state = ("TRIGGER REACHED · WAIT 1D CLOSE"
                               if daily_watch_status == "TRIGGER_TOUCHED_WAIT_1D_CLOSE"
                               else "EARLY ALERT · BREAK ABOVE")
                lines.append(
                    f"DAILY PRE-BREAKOUT ALERT: {watch_state} · "
                    f"nến 1D phải đóng trên {px(threshold)} · "
                    f"compression {daily_watch.get('compression_ratio', '—')}x · chưa phải Entry."
                )
            elif daily_watch_direction == "BEARISH":
                threshold = daily_watch.get("trigger_short")
                watch_state = ("TRIGGER REACHED · WAIT 1D CLOSE"
                               if daily_watch_status == "TRIGGER_TOUCHED_WAIT_1D_CLOSE"
                               else "EARLY ALERT · BREAK BELOW")
                lines.append(
                    f"DAILY PRE-BREAKOUT ALERT: {watch_state} · "
                    f"nến 1D phải đóng dưới {px(threshold)} · "
                    f"compression {daily_watch.get('compression_ratio', '—')}x · chưa phải Entry."
                )
            else:
                lines.append(
                    f"DAILY PRE-BREAKOUT ALERT: TWO-SIDED RANGE WATCH · "
                    f"1D close trên {px(daily_watch.get('trigger_long'))} hoặc dưới "
                    f"{px(daily_watch.get('trigger_short'))} · "
                    f"compression {daily_watch.get('compression_ratio', '—')}x · hướng chưa rõ."
                )
        elif daily_swing.get("state") in ("DAILY_BREAKOUT_CONFIRMED", "REVERSAL_CONFIRMED"):
            confirmed_level = daily_swing.get("breakout_level")
            if confirmed_level is None:
                confirmed_level = (daily_swing.get("trigger_long") if daily_swing.get("direction") == "BULLISH"
                                   else daily_swing.get("trigger_short"))
            lines.append(
                f"DAILY BREAKOUT ALERT: CONFIRMED · {daily_swing.get('direction', 'UNRESOLVED')} · "
                f"break level {px(confirmed_level)} · chờ 4H hold / 1H retest; không phải Entry."
            )
        elif daily_swing.get("state") == "FAILED_BREAKOUT":
            lines.append(
                f"DAILY BREAKOUT ALERT: FAILED · {daily_swing.get('direction', 'UNRESOLVED')} · "
                f"invalidation {px(daily_swing.get('invalidation'))} · đánh giá lại hướng đối diện."
            )
        if daily_swing.get("evidence"):
            lines.append("  Evidence: " + "; ".join(str(x) for x in daily_swing.get("evidence")[:6]))
        turn_map = daily_swing.get("turning_points") or {}
        turn_active = turn_map.get("active_extreme") or {}
        turn_candidate = turn_map.get("candidate") or {}
        extension_pct = turn_map.get("live_extension_pct")
        extension_direction = turn_map.get("live_extension_direction")
        turn_line = (
            f"DAILY SWING TURN MAP: {turn_map.get('status', 'UNAVAILABLE')} · "
            f"{turn_map.get('method', '—')} · threshold {turn_map.get('threshold_pct', '—')}% · "
            f"current leg {turn_map.get('current_leg', 'UNRESOLVED')} · "
            f"last closed 1D {turn_active.get('type', '—')} {px(turn_active.get('price'))} · "
            f"retracement {turn_map.get('retracement_pct', '—')}%"
        )
        if extension_pct is not None and float(extension_pct) > 0 and extension_direction in ("ABOVE", "BELOW"):
            turn_line += (
                f" · LIVE {extension_direction} +{float(extension_pct):.2f}% "
                "(unconfirmed by Daily close)"
            )
        lines.append(turn_line)
        confirmed_turns = turn_map.get("confirmed_turns") or []
        if confirmed_turns:
            pivot_text = []
            for pivot in confirmed_turns:
                pivot_text.append(
                    f"{pivot.get('type', '—')} {px(pivot.get('price'))} · "
                    f"{pivot.get('bars_ago', '—')} bars ago · "
                    f"confirmed after {pivot.get('confirmation_delay_bars', '—')}D · "
                    f"reversal {pivot.get('reversal_pct_at_confirmation', '—')}%"
                )
            lines.append("  CONFIRMED 1D PIVOTS (oldest → newest): " + " | ".join(pivot_text))
        confirmed_legs = turn_map.get("confirmed_legs") or []
        if confirmed_legs:
            leg_text = [
                f"{leg.get('direction', '—')} {px(leg.get('from_price'))}→{px(leg.get('to_price'))} "
                f"({leg.get('move_pct', '—')}%, {leg.get('duration_bars', '—')}D)"
                for leg in confirmed_legs
            ]
            lines.append("  CONFIRMED 1D SWING LEGS: " + " | ".join(leg_text))
        lines.append(
            f"  TURN RADAR: {turn_candidate.get('side') or '—'} · "
            f"{turn_candidate.get('state', 'NO_ACTIVE_TURN')} · "
            f"score {turn_candidate.get('score', 0)}/100 · "
            f"trigger {px(turn_candidate.get('micro_trigger'))} · "
            f"{('invalidation ' + px(turn_candidate.get('invalidation'))) if turn_candidate.get('invalidation') is not None else ('last closed swing extreme/reference ' + px(turn_candidate.get('reference_level')))} · "
            "RADAR ONLY / NEVER ENTRY"
        )
        lines.append("RADAR scores rank evidence, NOT probabilities; radar levels are NOT Entry/SL/TP. Structural and flow confirmation remains separate.")
        def reversal_line(side, label):
            """Format raw reversal plans while clearly separating Daily-suppressed audit-only setups."""
            item = reversal.get(side) or {}
            if not item.get("signal"):
                return f"{label}: WAIT\n  Lý do: {item.get('reason', 'Chưa có tín hiệu đảo chiều 15M.')}"
            early = item.get("early") or {}
            confirmed = item.get("confirmed") or {}
            continuation = item.get("continuation") or {}
            expiry = item.get("expiry") or {}
            daily_gate = item.get("daily_turn_gate") or daily_setup_suppression_reason(side, daily_alerts)
            audit_prefix = (f"AUDIT ONLY · SUPPRESSED BY {daily_gate} · RAW "
                            if daily_gate else "")
            age = expiry.get('event_age_15m_bars', item.get('event_age_15m_bars', 0))
            max_age = expiry.get('max_age_15m_bars', cls.MAX_REVERSAL_EVENT_LIFETIME_BARS)
            remaining = expiry.get('bars_remaining', 0)
            return "\n".join([
                f"REVERSAL {label} · {audit_prefix}{item.get('lifecycle', 'WAIT_SETUP')} · {item.get('signal')} · {cls._fmt_price(item.get('level'))} ({item.get('level_source')})",
                f"  EXPIRY: {expiry.get('state', item.get('lifecycle', 'UNKNOWN'))} · tuổi {age}/{max_age} nến 15M · còn {remaining} nến",
                f"  PLAN QUALITY: {('AUDIT ONLY · raw ' if daily_gate else '')}{item.get('plan_quality', item.get('execution_eligibility', 'UNASSESSED'))} · {item.get('watch_only_reason') or 'Có ít nhất một kế hoạch với TP/RR hợp lệ; Entry vẫn chờ trigger/retest.'}",
                f"  DAILY ALIGNMENT: {item.get('daily_alignment', 'DAILY_BIAS_UNAVAILABLE')} · Daily bias {item.get('daily_bias', 'UNAVAILABLE')} · lane {item.get('execution_lane', 'REVERSAL_DAILY_CONTEXT_UNAVAILABLE')}",
                f"  ENTRY READINESS: {('SUPPRESSED · NOT ACTIVE / NOT ENTRY · ' + daily_gate) if daily_gate else item.get('entry_readiness', 'UNASSESSED')}",
                f"  EARLY: {('AUDIT ONLY RAW · BLOCKED BY ' + str(early.get('daily_gate_reason')) + ' · ' if early.get('daily_entry_permission') is False else ('AUDIT ONLY RAW · ' if daily_gate else ''))}{early.get('status', '—')} · plan {early.get('plan_quality', early.get('execution_status', '—'))} · readiness {early.get('entry_readiness', '—')} · Entry {cls._fmt_price(early.get('entry_min'))}–{cls._fmt_price(early.get('entry_max'))} · SL {cls._fmt_price(early.get('stop_loss'))}",
                f"    TP1 {cls._fmt_price(early.get('take_profit_1'))} · TP2 {cls._fmt_price(early.get('take_profit_2'))} · RR {early.get('risk_reward_1') if early.get('risk_reward_1') is not None else '—'}",
                f"    Điều kiện: {early.get('trigger') or 'Chưa có điều kiện kích hoạt.'}",
                f"    TARGET AUDIT: {(early.get('target_before_entry_audit') or {}).get('state', 'NOT_AUDITED')} · source {(early.get('target_before_entry_audit') or {}).get('source') or '—'} · observed {cls._fmt_price((early.get('target_before_entry_audit') or {}).get('observed_price'))}",
                f"  CONFIRMED: {('AUDIT ONLY RAW · BLOCKED BY ' + str(confirmed.get('daily_gate_reason')) + ' · ' if confirmed.get('daily_entry_permission') is False else ('AUDIT ONLY RAW · ' if daily_gate else ''))}{confirmed.get('status', '—')} · plan {confirmed.get('plan_quality', confirmed.get('execution_status', '—'))} · readiness {confirmed.get('entry_readiness', '—')} · Trigger {cls._fmt_price(confirmed.get('entry'))} · Retest {cls._fmt_price(confirmed.get('retest_min'))}–{cls._fmt_price(confirmed.get('retest_max'))}",
                f"    SL {cls._fmt_price(confirmed.get('stop_loss'))} · TP1 {cls._fmt_price(confirmed.get('take_profit_1'))} · TP2 {cls._fmt_price(confirmed.get('take_profit_2'))} · RR {confirmed.get('risk_reward_1') if confirmed.get('risk_reward_1') is not None else '—'}",
                f"    Điều kiện: {confirmed.get('trigger') or 'Chưa có điều kiện xác nhận.'}",
                f"    TARGET AUDIT: {(confirmed.get('target_before_entry_audit') or {}).get('state', 'NOT_AUDITED')} · source {(confirmed.get('target_before_entry_audit') or {}).get('source') or '—'} · observed {cls._fmt_price((confirmed.get('target_before_entry_audit') or {}).get('observed_price'))}",
                f"    TRIGGER AUDIT: {confirmed.get('trigger_confirmation_state', 'UNKNOWN')} · last closed 15M {cls._fmt_price(confirmed.get('latest_closed_15m_close'))} · live ref {cls._fmt_price(confirmed.get('live_execution_reference'))} · first break close {cls._fmt_price(confirmed.get('trigger_confirmation_candle_close'))}",
                f"  CONTINUATION: {continuation.get('status', 'NOT_AVAILABLE')} · actual Entry {cls._fmt_price(continuation.get('entry'))} · live ref {cls._fmt_price(continuation.get('live_execution_reference'))} · extension {continuation.get('progress_atr') if continuation.get('progress_atr') is not None else '—'} ATR",
                f"    SL {cls._fmt_price(continuation.get('stop_loss'))} · TP1 {cls._fmt_price(continuation.get('take_profit_1'))} · TP2 {cls._fmt_price(continuation.get('take_profit_2'))} · target {continuation.get('target_source') or '—'} · RR at live {continuation.get('risk_reward_1') if continuation.get('risk_reward_1') is not None else '—'}",
                f"    TARGET AUDIT: {(continuation.get('target_before_entry_audit') or {}).get('state', 'NOT_AUDITED')} · observed {cls._fmt_price((continuation.get('target_before_entry_audit') or {}).get('observed_price'))}",
                f"    Điều kiện: {continuation.get('execution_reason') or continuation.get('trigger') or 'Chưa có đường Continuation.'}",
            ])
        lines.extend(["", "6) REVERSAL ALERT · PRE-ALERT / EARLY / CONFIRMED ENTRY",
                      f"Scanner: {reversal.get('data_status', 'WAIT')} · Structure {reversal.get('structure', {})}"])
        if str(reversal.get("data_status", "")).startswith("PRE_ALERT_ONLY"):
            lines.append(
                f"OBSERVATION / PRE-ALERT MODE: ACTIVE · Entry validation: {reversal.get('entry_validation_status', 'BLOCKED')} · "
                "Cảnh báo chỉ dùng price/Heatmap/fresh metrics; candle rejection, absorption, exhaustion, Sweep/CHoCH và Entry không được suy diễn khi OHLC thiếu hoặc không hợp lệ."
            )
        management = reversal.get("setup_management") or {}
        priority = management.get("active_setup_priority") or {}
        priority_distance = (f"{priority['distance_to_next_action_pct']:.2f}%"
                             if priority.get("distance_to_next_action_pct") is not None else "—")
        priority_urgency = str(priority.get("urgency_state") or "NORMAL").upper()
        priority_penalty = int(priority.get("expiry_priority_penalty") or 0)
        priority_score_text = (
            f"{priority.get('score', 0)} (base {priority.get('base_score', priority.get('score', 0))} · "
            f"expiry penalty -{priority_penalty})"
            if priority_penalty else str(priority.get("score", 0))
        )
        priority_expiry_text = (
            " · EXPIRES NEXT 15M CLOSE"
            if priority.get("expires_on_next_15m_close") else ""
        )
        lines.append(
            f"ACTIVE SETUP PRIORITY: {management.get('status', 'UNKNOWN')} · {priority_urgency} · "
            f"{priority.get('side') or '—'} ({priority.get('role', 'NONE')}) · "
            f"next {priority.get('next_action', '—')} · distance {priority_distance}"
            f"{priority_expiry_text} · rank score {priority_score_text} (không phải xác suất)"
        )
        lines.append("CONFLICTING SETUPS: " + ("YES · " if management.get("conflicting_setups") else "NO · ") +
                     str(management.get("conflict_text") or "Không có dữ liệu ưu tiên."))
        nearest = management.get("nearest_pre_alert") or {}
        if nearest.get("side"):
            nearest_label = cls._pre_alert_display_label(nearest)
            nearest_daily_gate = daily_setup_suppression_reason(nearest.get("side"), daily_alerts)
            nearest_audit_tag = (
                f" · AUDIT ONLY · SUPPRESSED BY {nearest_daily_gate}"
                if nearest_daily_gate else ""
            )
            lines.append(
                f"NEAREST {nearest_label}: {nearest.get('side')} · {nearest.get('state')} · "
                f"level {px(nearest.get('level'))} · distance {nearest.get('distance_pct'):.2f}% · "
                f"score {nearest.get('score', 0)}/100{nearest_audit_tag} · separate from ACTIVE SETUP PRIORITY"
            )
        else:
            lines.append("NEAREST OBSERVATION / PRE-REVERSAL ZONE: NONE")
        overlaps = management.get("opposing_pre_alert_overlaps") or []
        if overlaps:
            for overlap in overlaps:
                lines.append(
                    f"OPPOSING PRE-ALERT OVERLAP: {overlap['setup_side']} setup @ {px(overlap['setup_level'])} / "
                    f"{overlap['alert_side']} PRE-ALERT @ {px(overlap['alert_level'])} · gap {overlap['gap_pct']:.3f}% · "
                    "ZONE_CONFLICT_ONLY (không phải setup giao dịch đối lập)."
                )
        else:
            lines.append("OPPOSING PRE-ALERT OVERLAP: NONE")
        watch_only_rows = management.get("watch_only") or []
        if watch_only_rows:
            lines.append("WATCH-ONLY SETUPS: " + " | ".join(x.get("side", "—") for x in watch_only_rows) +
                         " · no valid TP1/RR; not actionable Entry plans")
        ranking = management.get("ranking") or []
        if ranking:
            lines.append("SETUP RANKING: " + " | ".join(
                f"#{x.get('rank')} {x.get('side')} {x.get('role')} · {x.get('next_action')} · "
                f"distance {x.get('distance_to_next_action_pct') if x.get('distance_to_next_action_pct') is not None else '—'}%"
                for x in ranking
            ))
        for side in ("LONG", "SHORT"):
            side_setup = reversal.get(side) or {}
            if side_setup.get("signal"):
                expiry = side_setup.get("expiry") or {}
                daily_gate = side_setup.get("daily_turn_gate") or daily_setup_suppression_reason(side, daily_alerts)
                expiry_label = (
                    f"AUDIT ONLY · SUPPRESSED BY {daily_gate} · RAW {expiry.get('display_state', expiry.get('state', side_setup.get('lifecycle', 'UNKNOWN')))}"
                    if daily_gate else expiry.get('display_state', expiry.get('state', side_setup.get('lifecycle', 'UNKNOWN')))
                )
                lines.append(
                    f"SETUP EXPIRY {side}: {expiry_label} · "
                    f"event age {expiry.get('event_age_15m_bars', side_setup.get('event_age_15m_bars', 0))}/"
                    f"{expiry.get('max_age_15m_bars', cls.MAX_REVERSAL_EVENT_LIFETIME_BARS)} subsequent 15M closes after event · "
                    f"{expiry.get('bars_remaining', 0)} eligible closed bar(s) remain · event candle = age 0 · "
                    f"reason {expiry.get('reason', side_setup.get('reason', '—'))}"
                )
        for side in ("LONG", "SHORT"):
            pre = (reversal.get("pre_alerts") or {}).get(side) or {}
            evidence = "; ".join(pre.get("evidence") or []) or "Chưa có bằng chứng sớm."
            candle_evidence = ("UNAVAILABLE" if pre.get("candle_evidence_available") is False else
                               f"absorption {pre.get('absorption', False)} · exhaustion {pre.get('exhaustion', False)}")
            pre_label = cls._pre_alert_display_label(pre)
            # Every counter-Daily Pre-alert is audit-only, not just Observation Zones.
            pre_audit_tag = daily_observation_zone_audit_label(side, daily_alerts)
            lines.append(
                f"{pre_label} {side}{pre_audit_tag}: {pre.get('state', 'WAIT')} · level {px(pre.get('level'))} · "
                f"distance {pre.get('distance_pct') if pre.get('distance_pct') is not None else '—'}% · "
                f"total {pre.get('score', 0)}/100 · approach {pre.get('approach_score', '—')} · "
                f"candle evidence {pre.get('reversal_evidence_score', '—')} · flow {pre.get('flow_context_score', '—')} · "
                f"flow state {pre.get('flow_context_state', 'UNAVAILABLE')} · "
                f"zone touch {pre.get('zone_touch_detected', False)} · "
                f"absorption scope {pre.get('absorption_scope', 'UNAVAILABLE')} · "
                f"candle evidence available {candle_evidence} · pattern {pre.get('spring_utad_watch') or '—'}")
            lines.append("  Evidence: " + evidence)
        early_candidates = reversal.get("early_reversal_candidates") or {}
        for side in ("LONG", "SHORT"):
            candidate = early_candidates.get(side) or {}
            candidate_state = str(candidate.get("state", "WAIT")).upper()
            candidate_gate = str(candidate.get("candidate_gate_state") or candidate_state).upper()
            candidate_label = ("OBSERVATION ZONE" if candidate_state == "OBSERVATION_ZONE" and
                               candidate_gate == "WAIT_MICRO_TRIGGER" else "EARLY REVERSAL CANDIDATE")
            # Keep raw candidate state/levels, but make any blocked direction explicit.
            candidate_audit_tag = daily_observation_zone_audit_label(side, daily_alerts)
            lines.append(
                f"{candidate_label} {side}{candidate_audit_tag}: {candidate_state} · gate {candidate_gate} · "
                f"level {px(candidate.get('level'))} · distance {candidate.get('distance_pct') if candidate.get('distance_pct') is not None else '—'}% · "
                f"score {candidate.get('score', 0)}/100"
            )
            lines.append(
                f"  Micro trigger {px(candidate.get('entry_trigger'))} · invalidation {px(candidate.get('invalidation'))} · "
                f"TP1 {px(candidate.get('take_profit_1'))} · TP2 {px(candidate.get('take_profit_2'))} · "
                f"RR {candidate.get('risk_reward_1') if candidate.get('risk_reward_1') is not None else '—'} · "
                f"eligibility {candidate.get('execution_eligibility', 'WATCH_ONLY')}"
            )
            lines.append("  Điều kiện: " + str(candidate.get("reason") or "—"))
            pre_for_side = (reversal.get("pre_alerts") or {}).get(side) or {}
            lines.append("  " + cls._pre_alert_display_label(pre_for_side) + candidate_audit_tag +
                         " / CANDIDATE: " +
                         cls._pre_alert_candidate_explanation(pre_for_side, candidate))
        lines.extend([reversal_line("LONG", "LONG"), reversal_line("SHORT", "SHORT"),
                      "OBSERVATION ZONE = vị trí/thanh khoản gần giá, không phải tín hiệu đảo chiều. PRE-REVERSAL ALERT cần bằng chứng nến + bối cảnh flow, vẫn KHÔNG phải Entry. Approach score, reversal-evidence score và flow-context score được tách riêng; không phải xác suất.",
                      "Lifecycle: WAIT_SETUP → SETUP_ARMED → TRIGGERED_WAIT_RETEST → ENTRY_READY; INVALIDATED khi nến 15M đóng phá vùng sự kiện/SL. Event age là số nến 15M đã đóng SAU nến sự kiện (nến sự kiện = age 0); age 0–3 còn trong cửa sổ 4-bar, age 3 là LAST_ELIGIBLE_BAR, age 4 chuyển EXPIRED. 'Eligible bars remaining' đếm các nến đóng còn được phép xác nhận, không phải số phút còn lại.",
                      "ACTIVE SETUP PRIORITY chỉ xếp thứ tự theo độ sẵn sàng và khoảng cách tới hành động kế tiếp; priority score không phải xác suất. CONFLICTING SETUPS = cả Long và Short cùng hợp lệ; không mở đồng thời hai hướng chỉ vì có hai setup.",
                      "Early Entry chỉ READY khi một nến 15M sau sự kiện quay lại vùng và đóng giữ đúng hướng. Confirmed Entry cần nến phá trigger, sau đó một nến retest riêng và rejection/hold; một nến chạm đơn thuần chưa đủ.",
                      "CONTINUATION ENTRY là nhánh riêng khi trigger 15M đã đóng xác nhận nhưng giá chưa chạm lại vùng retest: cần nến 15M follow-through riêng, 1H/4H + Spot/Futures permission, Daily gate, ticker Binance fresh, không chạm lại retest zone, chưa chạm TP1, extension tối đa 0.85 ATR và RR thực tế tại live price >= 1.20R. Không dùng RR tại trigger cũ.",
                      "EXPIRED_NO_RETEST / MISSED_CONTINUATION là trạng thái audit; không hồi sinh setup đã hết hạn hoặc đuổi giá sau khi TP1 đã bị chạm.",
                      "PLAN_VALID chỉ xác nhận TP1/RR tối thiểu 1.20R; ENTRY_READY chỉ xuất hiện sau trigger/retest hợp lệ hoặc Continuation Entry đã qua đầy đủ gates. Không dùng PLAN_VALID như lệnh vào ngay.",
                "Nearest Observation Zone / Pre-Reversal Alert được hiển thị độc lập với Active Setup Priority; vùng quan sát ngược hướng trùng setup được báo ZONE OVERLAP, không tự tạo setup thứ hai.",
                "EARLY REVERSAL CANDIDATE độc lập Directional Flow Score và full swing CHoCH: cần vùng thanh khoản/swing được chạm, phản ứng nến 15M đã đóng, ngữ cảnh flow/OI và micro-range break; đây là candidate sớm, không phải xác nhận xu hướng lớn.",
                "Micro trigger chỉ dùng để sàng lọc Early Candidate; thiếu OHLC 15M hợp lệ thì candidate bị khóa, Observation Zone vẫn hiển thị riêng. Total score gồm Approach + Candle Reversal Evidence + Flow Context; Early Candidate vẫn cần phản ứng nến 15M đã đóng + micro-range break + TP/RR hợp lệ, nên vùng gần thanh khoản không đồng nghĩa có Entry.",
                "LAST_ELIGIBLE_BAR được hiển thị khi event age = 3 (ba nến 15M đã đóng sau nến sự kiện); setup hết hạn tại age = 4 nếu không có trigger/retest hợp lệ trước đó.",
                "RR fallback dùng 1.5R/2.5R khi không có cụm liquidation/swing phù hợp; phải kiểm tra giá và spread trước khi vào.",
                      "", "7) CONDITIONAL SCENARIOS", "Ưu tiên: "+report["scenarios"]["primary"], "Đối lập: "+report["scenarios"]["alternative"],
                      "Entry/SL/TP là kế hoạch có điều kiện; không phải lệnh đã khớp. Nếu trạng thái WAIT_RETEST thì không đuổi giá; chờ giá quay lại vùng Entry.",
                      "", "8) DATA QUALITY / LIMITATIONS"])
        if quality["missing_or_ambiguous"]: lines.append("Cần kiểm tra: "+"; ".join(quality["missing_or_ambiguous"]))
        else: lines.append("Không phát hiện thiếu trường theo các rule đang bật.")
        lines += [
            f"Flow coverage: Spot {quality['spot_flow_coverage_pct']:.0f}% · Futures {quality['futures_flow_coverage_pct']:.0f}% · mixed-timeframe observation span {quality['sample_spread_minutes']} phút (diagnostic only; freshness checked per metric)",
            f"Khoảng cách Key Levels được chuẩn hóa theo BTC Price phiên này ({cls._fmt_price(report.get('btc_price'))}); khoảng cách nguồn CoinGlass được giữ riêng trong JSON audit.",
            "Coordinate CHECK không tự loại DOM row nếu giá/value/distance đọc đầy đủ; chỉ là metadata kiểm tra ROI.",
            "Signed metric: dấu trừ = âm; không có dấu trừ = dương. Hai số màu được giữ riêng, không tự chọn hoặc cộng.",
            "Liquidity zones là vùng thanh khoản hiển thị, không đồng nghĩa lệnh thanh lý thực tế hay giá chắc chắn sẽ chạm.",
            "Order Book Depth/Bid-Ask panels are excluded from the active reversal engine because passive liquidity can be cancelled and overlaps with executed flow.",
            "OHLC chỉ dùng nến đã đóng từ Binance USD-M Futures BTCUSDT. Khi OHLC thiếu/không hợp lệ, PRE-ALERT vẫn chạy riêng từ chart price/Heatmap/fresh metrics; candle pattern và Entry chính thức bị khóa. Nếu chart snapshot và ticker mới đều stale/không có timestamp hợp lệ, Entry giữ WAIT_LIVE_PRICE_REVALIDATION.",
        ]
        return "\n".join(lines)

class BrowserWorker(threading.Thread):
    """Owns Playwright on one thread; Tk never touches Playwright objects."""
    def __init__(self, events: queue.Queue):
        super().__init__(daemon=True)
        self.events = events
        self.commands: queue.Queue = queue.Queue()
        self.stop_event = threading.Event()
        self.page = None
        self.context = None
        self.loop = None

    def send(self, command: str, data=None):
        self.commands.put((command, data))

    def request_stop(self):
        """Stop the command loop and close Chromium even if navigation is in progress."""
        self.stop_event.set()
        self.send("close")
        loop, context = self.loop, self.context
        if loop and context and loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(context.close(), loop)
            except Exception:
                pass

    def run(self):
        try:
            asyncio.run(self._run_async())
        except Exception as exc:
            if not self.stop_event.is_set():
                self.events.put(("browser_error", f"{type(exc).__name__}: {exc}"))
        finally:
            self.loop = None
            self.context = None

    async def _run_async(self):
        self.loop = asyncio.get_running_loop()
        if self.stop_event.is_set():
            return
        from playwright.async_api import async_playwright
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        async with async_playwright() as p:
            context = await p.chromium.launch_persistent_context(
                user_data_dir=str(PROFILE_DIR),
                headless=False,
                no_viewport=True,
                args=["--start-minimized", "--window-position=0,0", "--disable-background-timer-throttling", "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows"],
            )
            self.context = context
            if self.stop_event.is_set():
                await context.close()
                return
            self.events.put(("browser_window_created", {"window": "chart"}))
            self.events.put(("keep_tool_front", "chart"))
            self.page = context.pages[0] if context.pages else await context.new_page()
            await self.page.goto(CHART_URL, wait_until="domcontentloaded", timeout=90000)
            await self._set_window_marker(CHART_WINDOW_MARKER)
            keep_chromium_window_background(CHART_WINDOW_MARKER)
            await self.page.wait_for_timeout(3500)
            keep_chromium_window_background(CHART_WINDOW_MARKER)
            self.events.put(("browser_ready", self.page.url))

            while not self.stop_event.is_set():
                try:
                    command, data = self.commands.get_nowait()
                except queue.Empty:
                    await asyncio.sleep(0.10)
                    continue
                if command == "close":
                    break
                if command == "snapshot":
                    payload = await self._get_scroll_state()
                    self.events.put(("scroll_snapshot", {"indicator_id": data, "state": payload}))
                elif command == "restore":
                    try:
                        await self._restore_scroll_state(data.get("state") or {})
                        await self.page.wait_for_timeout(INDICATOR_SCROLL_SETTLE_MS)
                        await self.page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                        keep_chromium_window_background(CHART_WINDOW_MARKER)
                        self.events.put(("restore_done", data.get("indicator_id")))
                    except Exception as exc:
                        self.events.put(("restore_error", {"indicator_id": data.get("indicator_id"), "error": str(exc)}))
                elif command == "capture_viewport":
                    try:
                        result = await self._capture_viewport(data)
                        keep_chromium_window_background(CHART_WINDOW_MARKER)
                        self.events.put(("capture_done", result))
                    except Exception as exc:
                        self.events.put(("capture_error", {"indicator_id": data.get("indicator_id"), "mode": data.get("mode"), "error": f"{type(exc).__name__}: {exc}"}))
                elif command == "capture_all_indicators":
                    try:
                        result = await self._capture_all_indicators(data)
                        keep_chromium_window_background(CHART_WINDOW_MARKER)
                        self.events.put(("capture_batch_done", result))
                    except Exception as exc:
                        self.events.put(("capture_batch_error", {"error": f"{type(exc).__name__}: {exc}"}))
                elif command == "reload":
                    await self.page.reload(wait_until="domcontentloaded", timeout=90000)
                    await self.page.wait_for_timeout(1800)
                    await self._set_window_marker(CHART_WINDOW_MARKER)
                    keep_chromium_window_background(CHART_WINDOW_MARKER)
                    self.events.put(("browser_reloaded", True))
            await context.close()
            self.events.put(("browser_closed", {"window": "chart"}))
    async def _set_window_marker(self, marker: str, page=None):
        """Tag a page so its Chromium window can be pushed behind the tool without activation."""
        await (page or self.page).evaluate("""(marker) => {
          const setTitle = () => { if (document.title !== marker) document.title = marker; };
          setTitle();
          if (!window.__cgTitleObserver) {
            const observer = new MutationObserver(setTitle);
            if (document.head) observer.observe(document.head, {subtree:true, childList:true, characterData:true});
            window.__cgTitleObserver = observer;
          }
        }""", marker)
    def _find_chromium_client_rect(self, window_marker=CHART_WINDOW_MARKER):
        """Return the physical-pixel client rectangle for the CoinGlass Chromium window.

        Uses the Chrome_RenderWidgetHostHWND child rectangle, which corresponds to the page
        rendering surface and excludes tabs/address bar. Fails closed if it cannot be found.
        """
        if os.name != "nt":
            raise RuntimeError("Viewport mapping hiện yêu cầu Windows để xác định chính xác vùng client Chromium.")
        user32 = ctypes.windll.user32
        matches = []
        EnumWindows = user32.EnumWindows
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        GetWindowTextLengthW = user32.GetWindowTextLengthW
        GetWindowTextW = user32.GetWindowTextW
        IsWindowVisible = user32.IsWindowVisible
        GetClientRect = user32.GetClientRect
        ClientToScreen = user32.ClientToScreen
        GetWindowThreadProcessId = user32.GetWindowThreadProcessId
        EnumChildWindows = user32.EnumChildWindows
        GetClassNameW = user32.GetClassNameW

        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]
        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        # Match only this chart window. The Liquidation Levels window has a different title.
        wanted = str(window_marker).casefold()
        def callback(hwnd, _):
            if not IsWindowVisible(hwnd):
                return True
            length = GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buff = ctypes.create_unicode_buffer(length + 1)
            GetWindowTextW(hwnd, buff, length + 1)
            title = buff.value
            if wanted not in title.casefold():
                return True
            pid = ctypes.c_ulong()
            GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            renderers = []
            def child_callback(child, _unused):
                class_buff = ctypes.create_unicode_buffer(256)
                GetClassNameW(child, class_buff, 256)
                class_name = class_buff.value
                # This is Chromium's actual page-rendering child, excluding tabs/address bar.
                if class_name == "Chrome_RenderWidgetHostHWND" and IsWindowVisible(child):
                    rect = RECT()
                    if GetClientRect(child, ctypes.byref(rect)):
                        origin = POINT(0, 0)
                        if ClientToScreen(child, ctypes.byref(origin)):
                            width, height = rect.right - rect.left, rect.bottom - rect.top
                            if width > 200 and height > 150:
                                renderers.append({"hwnd": int(child), "parent_hwnd": int(hwnd),
                                                  "title": title, "x": int(origin.x), "y": int(origin.y),
                                                  "client_w": int(width), "client_h": int(height),
                                                  "pid": int(pid.value), "class": class_name})
                return True
            EnumChildWindows(hwnd, EnumWindowsProc(child_callback), 0)
            matches.extend(renderers)
            return True
        EnumWindows(EnumWindowsProc(callback), 0)
        if not matches:
            raise RuntimeError("Không tìm thấy vùng render Chrome_RenderWidgetHostHWND của tab CoinGlass. Hãy mở đúng tab CoinGlass Legend, đưa cửa sổ ra màn hình và thử lại.")
        # Use the actual renderer child, not the top-level Chrome client (which includes tabs/address bar).
        return max(matches, key=lambda item: item["client_w"] * item["client_h"])

    async def _read_btc_price_dom(self, page=None):
        """Read the live BTC price from a nearby BTC-labelled DOM element.

        Supports CoinGlass labels such as BTC Price, BTC/USDT and BTCUSDT. The
        number may appear immediately before or after the label in separate
        adjacent nodes. Containers that look like CVD/OI/Funding panels are
        excluded to avoid mistaking an indicator value for the market price.
        No API or inferred value is used; empty means ROI OCR fallback.
        """
        page = page or self.page
        if page is None:
            return ""
        try:
            candidate = await page.evaluate(r"""() => {
              const labelRx = /\b(?:BTC\s*PRICE|BTC\s*\/\s*USDT|BITCOIN\s*PRICE|BTCUSDT)\b/i;
              const priceRx = /(?:USDT|USD|US\$|\$)?\s*((?:\d{1,3}(?:,\d{3})+|\d{4,7})(?:\.\d+)?|\d{1,3}(?:\.\d+)?\s*[Kk])\b/g;
              const forbiddenRx = /\b(?:CVD|Perpetual|Funding|Open Interest|Taker|Bid|Ask|Liquidation)\b/i;
              const visible = el => {
                if (!el || !el.getBoundingClientRect) return false;
                const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                return r.width > 0 && r.height > 0 && s.display !== 'none' &&
                  s.visibility !== 'hidden' && Number(s.opacity || 1) > 0;
              };
              const numericCandidates = text => {
                const found = [];
                priceRx.lastIndex = 0;
                let match;
                while ((match = priceRx.exec(String(text || ''))) !== null) {
                  const token = match[1].trim();
                  const number = parseFloat(token.replace(/[ ,\s]/g, '').replace(/[Kk]$/, '')) *
                    (/[Kk]$/.test(token) ? 1000 : 1);
                  if (Number.isFinite(number) && number >= 1000 && number <= 10000000)
                    found.push({text: token, number, index: match.index});
                }
                return found;
              };
              const parseAroundLabel = text => {
                const normalized = String(text || '').replace(/\s+/g, ' ').trim();
                labelRx.lastIndex = 0;
                const label = labelRx.exec(normalized);
                if (!label) return null;
                const before = normalized.slice(Math.max(0, label.index - 90), label.index);
                const after = normalized.slice(label.index + label[0].length,
                                                label.index + label[0].length + 120);
                const afterValues = numericCandidates(after);
                // The price is normally after the symbol; if CoinGlass renders it
                // before the label in sibling nodes, take the nearest preceding value.
                const selected = afterValues.length ? afterValues[0] : numericCandidates(before).slice(-1)[0];
                if (!selected) return null;
                return {text: selected.text, number: selected.number, label: label[0]};
              };
              const hits = [];
              const seen = new Set();
              const nodes = document.querySelectorAll('body *');
              for (const el of nodes) {
                if (!visible(el)) continue;
                const own = [el.innerText, el.textContent, el.getAttribute('aria-label'), el.getAttribute('title')]
                  .filter(Boolean).join(' ').replace(/\s+/g, ' ').trim();
                if (!own || own.length > 220 || !labelRx.test(own)) continue;
                let node = el;
                for (let depth = 0; depth <= 5 && node; depth++, node = node.parentElement) {
                  const txt = [node.innerText, node.textContent, node.getAttribute?.('aria-label'), node.getAttribute?.('title')]
                    .filter(Boolean).join(' ').replace(/\s+/g, ' ').trim();
                  if (!txt || txt.length > 800 || forbiddenRx.test(txt)) continue;
                  const found = parseAroundLabel(txt);
                  if (!found) continue;
                  const priority = /BTC\s*PRICE/i.test(found.label) ? 0 : (/BTC\s*\/\s*USDT/i.test(found.label) ? 1 : 2);
                  const key = found.number + '|' + priority + '|' + depth;
                  if (!seen.has(key)) {
                    seen.add(key);
                    hits.push({...found, priority, depth, textLength: txt.length});
                  }
                  break;
                }
              }
              // Fallback for layouts where the label and price are separate lines.
              const lines = String(document.body?.innerText || '').split(/\n+/).map(x => x.trim()).filter(Boolean);
              for (let i = 0; i < lines.length; i++) {
                if (!labelRx.test(lines[i])) continue;
                const context = lines.slice(Math.max(0, i - 2), i + 5).join(' ');
                if (forbiddenRx.test(context)) continue;
                const found = parseAroundLabel(context);
                if (found) {
                  const priority = /BTC\s*PRICE/i.test(found.label) ? 0 : (/BTC\s*\/\s*USDT/i.test(found.label) ? 1 : 2);
                  hits.push({...found, priority, depth: 8, textLength: context.length});
                }
              }
              if (!hits.length) return null;
              hits.sort((a,b) => a.priority-b.priority || a.depth-b.depth || a.textLength-b.textLength);
              const best = hits[0];
              // Fail closed if equally strong nearby BTC-labelled candidates disagree.
              const peers = hits.filter(x => x.priority === best.priority && x.depth === best.depth);
              if (new Set(peers.map(x => x.number)).size > 1) return null;
              return best.text;
            }""")
            return str(candidate or "").strip()
        except Exception:
            return ""

    async def _capture_viewport(self, data, page=None):
        """Capture one page viewport and crop exactly the user-mapped ROI (no left expansion)."""
        from PIL import Image, ImageDraw
        row_id = data["indicator_id"]
        box = data["box"]
        page = page or self.page
        metrics = await page.evaluate("""() => ({
            viewport_w: window.innerWidth, viewport_h: window.innerHeight,
            dpr: window.devicePixelRatio || 1, url: location.href, title: document.title
        })""")
        client = self._find_chromium_client_rect()
        vw, vh = int(metrics["viewport_w"]), int(metrics["viewport_h"])
        if vw < 100 or vh < 100:
            raise RuntimeError(f"Viewport không hợp lệ: {vw}x{vh}")
        sx = vw / max(1, client["client_w"])
        sy = vh / max(1, client["client_h"])
        # Use the exact mapped left edge. Never widen the crop to the left for a sign.
        x1 = int(round((float(box["x"]) - client["x"]) * sx))
        y1 = int(round((float(box["y"]) - client["y"]) * sy))
        x2 = int(round((float(box["x"]) + float(box["w"]) - client["x"]) * sx))
        y2 = int(round((float(box["y"]) + float(box["h"]) - client["y"]) * sy))
        x1, y1 = max(0, min(vw - 1, x1)), max(0, min(vh - 1, y1))
        x2, y2 = max(x1 + 1, min(vw, x2)), max(y1 + 1, min(vh, y2))
        if (x2 - x1) < 5 or (y2 - y1) < 5:
            raise RuntimeError(f"Vùng chọn nằm ngoài viewport hoặc quá nhỏ. ROI CSS=({x1},{y1},{x2},{y2}), viewport={vw}x{vh}, client={client}")
        session = Path(data["session_dir"])
        session.mkdir(parents=True, exist_ok=True)
        btc_price_dom_value = await self._read_btc_price_dom(page) if row_id == "btc_price" else ""
        stem = f"{now_stamp()}_{safe_filename(row_id)}"
        viewport_path = session / f"viewport_{stem}.png"
        crop_path = session / f"{stem}.png"
        # Playwright can capture background tabs; the await yields so peer pages capture concurrently.
        screenshot_bytes = await page.screenshot(full_page=False, animations="disabled", timeout=30000)
        from io import BytesIO
        full = Image.open(BytesIO(screenshot_bytes)).convert("RGB")
        if full.size != (vw, vh):
            rx, ry = full.width / vw, full.height / vh
            px1, py1 = int(round(x1 * rx)), int(round(y1 * ry))
            px2, py2 = int(round(x2 * rx)), int(round(y2 * ry))
        else:
            px1, py1, px2, py2 = x1, y1, x2, y2
        px1, py1 = max(0, px1), max(0, py1)
        px2, py2 = min(full.width, max(px1 + 1, px2)), min(full.height, max(py1 + 1, py2))
        crop = full.crop((px1, py1, px2, py2))
        crop.save(crop_path)
        # Color badge detection is restricted to the EXACT mapped ROI.
        # Do not extend the scan vertically or horizontally beyond user-mapped bounds.
        dynamic_scan_path = None if row_id == "btc_price" else session / f"color_scan_exact_roi_{stem}.png"
        if dynamic_scan_path is not None:
            crop.save(dynamic_scan_path)
        marked = full.copy()
        draw = ImageDraw.Draw(marked)
        draw.rectangle((px1, py1, px2 - 1, py2 - 1), outline=(255, 40, 40), width=max(2, round(full.width / 900)))
        marked.save(viewport_path)
        return {"indicator_id": row_id, "mode": data.get("mode", "test"),
                "crop_path": str(crop_path), "dynamic_scan_path": str(dynamic_scan_path),
                "dynamic_scan_box_image": [px1, py1, px2, py2],
                "viewport_path": str(viewport_path),
                "crop_box_css": [x1, y1, x2, y2], "crop_box_image": [px1, py1, px2, py2],
                "viewport_size": [vw, vh], "screenshot_size": [full.width, full.height],
                "device_pixel_ratio": metrics.get("dpr"), "client_window": client,
                "url": metrics.get("url"), "page_title": metrics.get("title"),
                "btc_price_dom_value": btc_price_dom_value, "session_dir": str(session),
                "captured_at": datetime.now().astimezone().isoformat(timespec="milliseconds")}
    async def _capture_all_indicators(self, data):
        """Capture mapped indicators grouped by their saved scroll state.

        If all active mappings share one scroll state, this takes exactly ONE screenshot
        and all active crops are from that same frame. If mappings were made at different
        scroll positions, restore each saved position and take one screenshot per
        distinct position; otherwise the crops would point at blank areas.
        """
        from PIL import Image, ImageDraw
        from io import BytesIO

        rows = data.get("rows") or []
        session_dir = data["session_dir"]
        if not rows:
            raise RuntimeError("Không có indicator đã map để capture.")
        page = self.page
        if page is None:
            raise RuntimeError("Chart page chưa sẵn sàng.")
        if page.url != CHART_URL:
            await page.goto(CHART_URL, wait_until="domcontentloaded", timeout=90000)
        await self._set_window_marker(CHART_WINDOW_MARKER, page=page)

        # BTC Price is a global live header, not a normal lower chart pane. Restore its
        # saved top/header viewport first and read a BTC-labelled DOM value as the
        # primary source; the mapped ROI remains the OCR fallback only.
        btc_price_row = next((r for r in rows if r.get("id") == "btc_price"), None)
        btc_price_dom_value = ""
        if btc_price_row:
            price_state = btc_price_row.get("scroll_state") or {"window_x": 0, "window_y": 0, "scrollables": []}
            await self._restore_scroll_state(price_state)
            await page.wait_for_timeout(BTC_PRICE_INITIAL_SETTLE_MS)
            await page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
            btc_price_dom_value = await self._read_btc_price_dom(page)
            # Usually the BTC-labelled header is ready immediately. Retry briefly only
            # when DOM has not produced a validated price; never reuse a prior snapshot.
            if not BTCAnalysisEngine._validated_btc_price_candidate(btc_price_dom_value):
                deadline = time.monotonic() + (BTC_PRICE_DOM_RETRY_MAX_MS / 1000.0)
                while time.monotonic() < deadline and not BTCAnalysisEngine._validated_btc_price_candidate(btc_price_dom_value):
                    await page.wait_for_timeout(BTC_PRICE_DOM_RETRY_MS)
                    btc_price_dom_value = await self._read_btc_price_dom(page)

        # Group by actual saved scroll position. Rows mapped at the same viewport
        # state can share one screenshot; different states cannot share one viewport.
        grouped = {}
        for row in rows:
            state = row.get("scroll_state") or {}
            normalized = {
                "window_x": int(state.get("window_x") or 0),
                "window_y": int(state.get("window_y") or 0),
                "scrollables": sorted(
                    [{"id": str(item.get("id", "")),
                      "top": int(round(float(item.get("top") or 0))),
                      "left": int(round(float(item.get("left") or 0)))}
                     for item in (state.get("scrollables") or [])],
                    key=lambda item: item["id"],
                ),
            }
            key = json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            if key not in grouped:
                grouped[key] = {"state": state, "rows": []}
            grouped[key]["rows"].append(row)

        session = Path(session_dir)
        session.mkdir(parents=True, exist_ok=True)
        captures = []
        frame_records = []
        total_groups = len(grouped)

        for group_index, group in enumerate(grouped.values(), start=1):
            state = group["state"]
            group_rows = group["rows"]
            # TEST SELECTED restores this exact state and waits 650 ms before capture.
            # Mirror that behavior here so TEST ALL does not screenshot stale/blank panels.
            if state:
                await self._restore_scroll_state(state)
                await page.wait_for_timeout(INDICATOR_SCROLL_SETTLE_MS)
                keep_chromium_window_background(CHART_WINDOW_MARKER)
            await page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")

            metrics = await page.evaluate("""() => ({
                viewport_w: window.innerWidth, viewport_h: window.innerHeight,
                dpr: window.devicePixelRatio || 1, url: location.href, title: document.title
            })""")
            client = self._find_chromium_client_rect()
            vw, vh = int(metrics["viewport_w"]), int(metrics["viewport_h"])
            if vw < 100 or vh < 100:
                raise RuntimeError(f"Viewport không hợp lệ: {vw}x{vh}")
            sx = vw / max(1, client["client_w"])
            sy = vh / max(1, client["client_h"])

            # One screenshot per distinct saved scroll state (one total if all states match).
            screenshot_bytes = await page.screenshot(full_page=False, animations="disabled", timeout=30000)
            full = Image.open(BytesIO(screenshot_bytes)).convert("RGB")
            rx, ry = full.width / vw, full.height / vh
            stamp = now_stamp() + f"_g{group_index:02d}"
            captured_at = datetime.now().astimezone().isoformat(timespec="milliseconds")
            source_path = session / f"chart_frame_{stamp}.png"
            annotated_path = session / f"chart_frame_{stamp}_roi.png"
            full.save(source_path)

            roi_records = []
            errors = []
            for index, row in enumerate(group_rows, start=1):
                box = row.get("box") or {}
                try:
                    x1 = int(round((float(box["x"]) - client["x"]) * sx))
                    y1 = int(round((float(box["y"]) - client["y"]) * sy))
                    x2 = int(round((float(box["x"]) + float(box["w"]) - client["x"]) * sx))
                    y2 = int(round((float(box["y"]) + float(box["h"]) - client["y"]) * sy))
                    if x1 < -2 or y1 < -2 or x2 > vw + 2 or y2 > vh + 2:
                        raise ValueError(
                            f"ROI nằm ngoài viewport ở scroll-state group {group_index}: "
                            f"CSS=({x1},{y1},{x2},{y2}), viewport={vw}x{vh}"
                        )
                    x1, y1 = max(0, x1), max(0, y1)
                    x2, y2 = min(vw, x2), min(vh, y2)
                    if x2 - x1 < 5 or y2 - y1 < 5:
                        raise ValueError(f"ROI quá nhỏ hoặc ngoài màn hình: ({x1},{y1},{x2},{y2})")
                    px1, py1 = int(round(x1 * rx)), int(round(y1 * ry))
                    px2, py2 = int(round(x2 * rx)), int(round(y2 * ry))
                    px1, py1 = max(0, px1), max(0, py1)
                    px2, py2 = min(full.width, max(px1 + 1, px2)), min(full.height, max(py1 + 1, py2))
                    roi_records.append((row, (x1, y1, x2, y2), (px1, py1, px2, py2)))
                except Exception as exc:
                    errors.append(f"{row.get('id', 'unknown')}: {exc}")
            if errors:
                raise RuntimeError("Không thể crop các ROI ở scroll-state group " + str(group_index) + ":\n" + "\n".join(errors))

            marked = full.copy()
            draw = ImageDraw.Draw(marked)
            line_width = max(2, round(full.width / 900))
            for index, (row, css_box, image_box) in enumerate(roi_records, start=1):
                px1, py1, px2, py2 = image_box
                draw.rectangle((px1, py1, px2 - 1, py2 - 1), outline=(255, 40, 40), width=line_width)
                draw.text((px1 + 2, max(0, py1 - 14)), row.get("id", str(index)), fill=(255, 40, 40))
            marked.save(annotated_path)

            for row, css_box, image_box in roi_records:
                row_id = row["id"]
                stem = f"{stamp}_{safe_filename(row_id)}"
                crop_path = session / f"{stem}.png"
                dynamic_scan_path = None if row_id == "btc_price" else session / f"color_scan_exact_roi_{stem}.png"
                crop = full.crop(image_box)
                crop.save(crop_path)
                if dynamic_scan_path is not None:
                    crop.save(dynamic_scan_path)
                captures.append({
                    "indicator_id": row_id,
                    "mode": data.get("mode", "capture_batch"),
                    "crop_path": str(crop_path),
                    "dynamic_scan_path": str(dynamic_scan_path) if dynamic_scan_path else None,
                    "dynamic_scan_box_image": list(image_box),
                    "viewport_path": str(annotated_path),
                    "batch_screenshot_path": str(source_path),
                    "crop_box_css": list(css_box),
                    "crop_box_image": list(image_box),
                    "viewport_size": [vw, vh],
                    "screenshot_size": [full.width, full.height],
                    "device_pixel_ratio": metrics.get("dpr"),
                    "client_window": client,
                    "url": metrics.get("url"),
                    "page_title": metrics.get("title"),
                    "captured_at": captured_at,
                    "btc_price_dom_value": btc_price_dom_value if row_id == "btc_price" else "",
                    "capture_frame_id": stamp,
                    "scroll_state_group": group_index,
                })
            frame_records.append({
                "frame_id": stamp, "captured_at": captured_at,
                "count": len(roi_records), "screenshot_path": str(source_path),
                "annotated_path": str(annotated_path),
            })

        keep_chromium_window_background(CHART_WINDOW_MARKER)
        frame_count = len(frame_records)
        return {
            "captures": captures,
            "count": len(captures),
            "frame_count": frame_count,
            "frames": frame_records,
            "same_frame": frame_count == 1,
            "session_dir": session_dir,
            "captured_at": frame_records[0]["captured_at"] if frame_records else datetime.now().isoformat(),
            "capture_mode": "one_frame_all_rois" if frame_count == 1 else "frames_grouped_by_saved_scroll_state",
        }
    async def _get_scroll_state(self):
        return await self.page.evaluate("""() => {
          const result = {window_x: window.scrollX || 0, window_y: window.scrollY || 0,
            viewport_w: window.innerWidth, viewport_h: window.innerHeight,
            dpr: window.devicePixelRatio || 1, scrollables: []};
          let n = 0;
          for (const el of document.querySelectorAll('body *')) {
            const cs = getComputedStyle(el), oy = cs.overflowY, ox = cs.overflowX;
            const canY = (oy === 'auto' || oy === 'scroll' || oy === 'overlay') && el.scrollHeight > el.clientHeight + 24;
            const canX = (ox === 'auto' || ox === 'scroll' || ox === 'overlay') && el.scrollWidth > el.clientWidth + 24;
            if (!canY && !canX) continue;
            let id = el.getAttribute('data-cg-capture-scroll-id');
            if (!id) { id = 'cgscroll_' + Date.now() + '_' + (++n); el.setAttribute('data-cg-capture-scroll-id', id); }
            result.scrollables.push({id, top: el.scrollTop, left: el.scrollLeft});
          }
          return result;
        }""")
    async def _restore_scroll_state(self, state):
        await self.page.evaluate("""(s) => {
          const html = document.documentElement, body = document.body;
          const oldHtmlBehavior = html ? html.style.scrollBehavior : '';
          const oldBodyBehavior = body ? body.style.scrollBehavior : '';
          if (html) html.style.scrollBehavior = 'auto';
          if (body) body.style.scrollBehavior = 'auto';
          window.scrollTo(s.window_x || 0, s.window_y || 0);
          for (const item of (s.scrollables || [])) {
            const el = document.querySelector('[data-cg-capture-scroll-id="' + CSS.escape(item.id) + '"]');
            if (el) { el.scrollTop = item.top || 0; el.scrollLeft = item.left || 0; }
          }
          if (html) html.style.scrollBehavior = oldHtmlBehavior;
          if (body) body.style.scrollBehavior = oldBodyBehavior;
        }""", state)
class LiquidationWorker(threading.Thread):
    """Independent async Chromium profile for CoinGlass Key Liquidation Levels.

    Three persistent Range tabs are refreshed concurrently. Once all panels stabilize,
    viewport screenshots and DOM snapshots are requested concurrently, then audited
    JSON/CSV/text files are written for each range. No paid API or Market Overview.
    """
    def __init__(self, events: queue.Queue):
        super().__init__(daemon=True)
        self.events = events
        self.commands: queue.Queue = queue.Queue()
        self.stop_event = threading.Event()
        self.page = None
        self.context = None
        self.loop = None
        self.range_pages = {}  # one persistent tab per Range: 24H / 3D / 7D
        self.ocr_engine = None  # sequential UI/menu OCR on the Playwright owner thread
        self.ocr_executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="LiquidationOCR")
        self._last_capture_timings_ms = {}

    def send(self, command: str, data=None):
        self.commands.put((command, data))

    def request_stop(self):
        """Stop workers and interrupt an in-progress Playwright navigation/capture."""
        self.stop_event.set()
        self.send("close")
        loop, context = self.loop, self.context
        if loop and context and loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(context.close(), loop)
            except Exception:
                pass

    def run(self):
        try:
            asyncio.run(self._run_async())
        except Exception as exc:
            if not self.stop_event.is_set():
                self.events.put(("liquidation_browser_error", f"{type(exc).__name__}: {exc}"))
        finally:
            self.loop = None
            self.context = None
            self.ocr_executor.shutdown(wait=True, cancel_futures=True)

    async def _run_async(self):
        """Own an async Playwright context so 24H/3D/7D can refresh and screenshot concurrently."""
        self.loop = asyncio.get_running_loop()
        if self.stop_event.is_set():
            return
        from playwright.async_api import async_playwright
        LIQUIDATION_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        async with async_playwright() as p:
            context = await p.chromium.launch_persistent_context(
                user_data_dir=str(LIQUIDATION_PROFILE_DIR),
                headless=False,
                no_viewport=True,
                args=["--start-minimized", "--window-position=0,0", "--disable-background-timer-throttling",
                      "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows"],
            )
            self.context = context
            if self.stop_event.is_set():
                await context.close()
                return
            self.events.put(("liquidation_window_created", {"window": "liquidation"}))
            self.events.put(("keep_tool_front", "liquidation"))
            existing_pages = list(context.pages)
            first_page = existing_pages[0] if existing_pages else await context.new_page()
            for extra_page in existing_pages[1:]:
                try:
                    await extra_page.close()
                except Exception:
                    pass
            self.range_pages = {}
            pages = []
            for index, (range_label, range_code) in enumerate(LIQUIDATION_RANGES):
                page = first_page if index == 0 else await new_background_page_async(context)
                self.range_pages[range_code] = page
                pages.append((range_label, range_code, page))
            # Navigate all persistent Range tabs concurrently. Range is selected manually only once.
            nav_results = await asyncio.gather(
                *(page.goto(LIQUIDATION_URL, wait_until="domcontentloaded", timeout=90000) for _label, _code, page in pages),
                return_exceptions=True,
            )
            for (range_label, range_code, page), nav_result in zip(pages, nav_results):
                if isinstance(nav_result, Exception):
                    self.events.put(("liquidation_browser_error", f"Không mở được tab {range_code.upper()}: {nav_result}"))
                    continue
                await self._set_window_marker_async(f"{LIQUIDATION_WINDOW_MARKER}_{range_code.upper()}", page)
            # Wait for each page to finish rendering concurrently without bringing Chromium forward.
            async def settle_page(page, delay_ms):
                try:
                    await page.wait_for_load_state("networkidle", timeout=9000)
                except Exception:
                    pass
                await page.wait_for_timeout(delay_ms)
            await asyncio.gather(*(settle_page(page, 3500 if code == "24h" else 1800)
                                   for _label, code, page in pages), return_exceptions=True)
            self.page = self.range_pages.get("24h")
            keep_chromium_window_background(LIQUIDATION_WINDOW_MARKER)
            self.events.put(("liquidation_browser_ready", {
                "url": self.page.url if self.page else LIQUIDATION_URL,
                "title": await self.page.title() if self.page else "",
                "profile": str(LIQUIDATION_PROFILE_DIR),
                "tabs": [{"range_code": code, "range_label": label, "url": page.url}
                         for label, code, page in pages],
                "setup_note": "Ba tab Liquidation 24H/3D/7D đã mở. Chọn Range thủ công một lần trên từng tab. Khi ANALYZE, cả ba tab được refresh, chờ ổn định và chụp viewport song song.",
            }))

            while not self.stop_event.is_set():
                try:
                    command, data = self.commands.get_nowait()
                except queue.Empty:
                    await asyncio.sleep(0.10)
                    continue
                if command == "close":
                    break
                if command == "capture_all_ranges":
                    try:
                        await self._capture_all_ranges_parallel(data or {})
                    except Exception as exc:
                        self.events.put(("liquidation_all_done", {
                            "success_count": 0, "failure_count": 3,
                            "session_dir": str((data or {}).get("session_dir") or LIQUIDATION_CAPTURE_DIR),
                            "error": f"{type(exc).__name__}: {exc}",
                        }))
                elif command in ("capture_one_range", "test_one_range"):
                    is_test = command == "test_one_range"
                    try:
                        result = await self._capture_single_range_parallel(data or {})
                        self.events.put(("liquidation_test_done" if is_test else "liquidation_range_done", result))
                    except Exception as exc:
                        self.events.put(("liquidation_test_error" if is_test else "liquidation_range_error", {
                            "range_label": (data or {}).get("range_label", "?"),
                            "error": f"{type(exc).__name__}: {exc}",
                        }))
            await context.close()
            self.events.put(("liquidation_browser_closed", {"window": "liquidation"}))

    async def _set_window_marker_async(self, marker: str, page=None):
        page = page or self.page
        if page is None:
            return
        await page.evaluate("""(marker) => {
          const setTitle = () => { if (document.title !== marker) document.title = marker; };
          setTitle();
          if (!window.__cgTitleObserver) {
            const observer = new MutationObserver(setTitle);
            if (document.head) observer.observe(document.head, {subtree:true, childList:true, characterData:true});
            window.__cgTitleObserver = observer;
          }
        }""", marker)

    async def _async_updated_marker(self, page):
        try:
            return await page.evaluate(r"""() => {
              const body = document.body ? (document.body.innerText || '') : '';
              const m = body.match(/Updated\s*[:\-]?\s*(\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?)/i);
              return m ? m[0].replace(/\s+/g, ' ').trim() : '';
            }""") or ""
        except Exception:
            return ""

    async def _async_extract_key_section(self, page):
        body = await page.locator("body").inner_text(timeout=10000)
        lower = body.casefold()
        start = lower.find("key liquidation levels")
        if start < 0:
            raise RuntimeError("Không tìm thấy mục 'Key liquidation levels'. Kiểm tra trang BTC đã tải xong và đăng nhập nếu cần.")
        end = lower.find("market overview", start)
        if end < 0:
            end = lower.find("related tools", start)
        if end < 0:
            end = min(len(body), start + 12000)
        section = body[start:end].strip()
        if len(section) < 25:
            raise RuntimeError("Mục Key Liquidation Levels đang rỗng hoặc chưa tải xong.")
        return section

    async def _async_find_refresh_control(self, page):
        return await page.evaluate(r"""() => {
          const visible = el => {
            if (!el || !el.getBoundingClientRect) return false;
            const r = el.getBoundingClientRect(), s = getComputedStyle(el);
            return r.width >= 7 && r.height >= 7 && r.bottom > 0 && r.right > 0 &&
              r.top < innerHeight && r.left < innerWidth && s.display !== 'none' &&
              s.visibility !== 'hidden' && Number(s.opacity || 1) > 0.01;
          };
          const textOf = el => (el.innerText || el.textContent || '').replace(/\s+/g,' ').trim();
          const nodes = [...document.querySelectorAll('body *')].filter(el => {
            if (!visible(el)) return false;
            const t = textOf(el);
            return /^Updated\s*[:\-]?\s*\d{1,2}:\d{2}/i.test(t) && t.length < 70;
          }).sort((a,b) => textOf(a).length - textOf(b).length);
          const label = nodes[0] || null;
          const lr = label ? label.getBoundingClientRect() : null;
          const labelCenter = lr ? {x:lr.left+lr.width/2,y:lr.top+lr.height/2} : {x:innerWidth*0.75,y:innerHeight*0.25};
          const direct = [...document.querySelectorAll('button,[role="button"],[aria-label],[title]')]
            .filter(visible).map(el => {
              const r=el.getBoundingClientRect();
              const attrs=[el.getAttribute('aria-label'),el.getAttribute('title'),el.getAttribute('data-testid')].filter(Boolean).join(' ');
              const txt=textOf(el);
              const exact=/^refresh(?:\s+(?:data|levels|list))?$/i.test(txt);
              const named=/\brefresh\b/i.test(attrs);
              if ((!exact && !named) || r.width>120 || r.height>80) return null;
              const x=r.left+r.width/2, y=r.top+r.height/2;
              return {x,y,w:r.width,h:r.height,tag:el.tagName.toLowerCase(),label:(attrs+' '+txt).trim().slice(0,100),
                method:exact?'exact-refresh-text':'refresh-accessibility',score:Math.hypot(x-labelCenter.x,y-labelCenter.y)};
            }).filter(Boolean).sort((a,b)=>a.score-b.score);
          if (direct.length) return {ok:true,...direct[0],updated:lr?{x:lr.x,y:lr.y,w:lr.width,h:lr.height}:null};
          if (!label) return {ok:false,reason:'UPDATED_LABEL_AND_REFRESH_BUTTON_NOT_FOUND'};
          const pool=[...document.querySelectorAll('button,[role="button"],a,[tabindex],svg,[aria-label],[title]')];
          const candidates=[];
          const add=(raw,why,bonus=0)=>{
            if(!raw||!visible(raw)) return;
            let target=raw; const clickable=raw.closest&&raw.closest('button,[role="button"],[tabindex]');
            if(clickable&&visible(clickable)) target=clickable;
            const r=target.getBoundingClientRect();
            const labelText=[target.getAttribute('aria-label'),target.getAttribute('title'),target.getAttribute('data-testid'),textOf(target)].filter(Boolean).join(' ');
            if(/Updated/i.test(labelText)||r.width>95||r.height>75) return;
            const dx=r.left-lr.right, dy=Math.abs((r.top+r.height/2)-(lr.top+lr.height/2));
            if(dx < -12 || dx > 160 || dy > 42) return;
            const iconLike=!!target.querySelector?.('svg')||target.tagName.toLowerCase()==='svg'||!!raw.querySelector?.('svg')||/refresh|reload|sync|update/i.test(labelText);
            if(!iconLike&&r.width>54) return;
            candidates.push({x:r.left+r.width/2,y:r.top+r.height/2,w:r.width,h:r.height,tag:target.tagName.toLowerCase(),
              label:labelText.slice(0,100),method:why,score:Math.max(0,dx)+dy*2-bonus});
          };
          for(const el of pool){
            const attrs=[el.getAttribute('aria-label'),el.getAttribute('title'),el.getAttribute('data-testid')].filter(Boolean).join(' ');
            if(/refresh|reload|sync/i.test(attrs)) add(el,'icon-accessibility',100); else add(el,'adjacent-icon',0);
          }
          candidates.sort((a,b)=>a.score-b.score);
          return candidates.length?{ok:true,...candidates[0],updated:{x:lr.x,y:lr.y,w:lr.width,h:lr.height}}:{ok:false,reason:'NO_REFRESH_BUTTON_OR_ADJACENT_ICON'};
        }""")

    async def _async_refresh_and_wait(self, page, range_label, range_code):
        """Click all tabs' refresh controls concurrently and wait for each panel to stabilize."""
        before_updated = await self._async_updated_marker(page)
        try:
            before_section = await self._async_extract_key_section(page)
        except Exception:
            before_section = ""
        target = await self._async_find_refresh_control(page)
        if not target or not target.get("ok"):
            diag = LIQUIDATION_CAPTURE_DIR / "refresh_diagnostics"
            diag.mkdir(parents=True, exist_ok=True)
            stamp = now_stamp()
            try:
                (diag / f"{range_code}_{stamp}_refresh_not_found.json").write_text(
                    json.dumps({"before_updated": before_updated, "target": target, "url": page.url}, ensure_ascii=False, indent=2),
                    encoding="utf-8")
            except Exception:
                pass
            raise RuntimeError(f"Không tìm thấy nút Refresh cạnh nhãn Updated ở tab {range_code.upper()}. Chi tiết: {target}")
        responses = []
        def _on_response(response):
            try:
                req = response.request
                if req.resource_type in ("xhr", "fetch"):
                    responses.append({"url": response.url[:260], "status": response.status, "type": req.resource_type})
            except Exception:
                pass
        page.on("response", _on_response)
        click_at = datetime.now().astimezone().isoformat(timespec="milliseconds")
        click_result = await page.evaluate(r"""(p) => {
          const hit = document.elementFromPoint(Number(p.x), Number(p.y));
          if (!hit) return {ok:false, reason:'NO_ELEMENT_AT_REFRESH_POINT'};
          const target = hit.closest('button,[role="button"],[tabindex],a') || hit;
          if (typeof target.click !== 'function') return {ok:false, reason:'ELEMENT_NOT_CLICKABLE'};
          target.click();
          return {ok:true, tag:target.tagName.toLowerCase(), text:(target.innerText||target.textContent||'').trim().slice(0,80)};
        }""", {"x": target["x"], "y": target["y"]})
        if not click_result or not click_result.get("ok"):
            try: page.remove_listener("response", _on_response)
            except Exception: pass
            raise RuntimeError(f"Không kích hoạt được nút Refresh trong nền ở tab {range_code.upper()}: {click_result}")
        # User-requested fixed wait: keep exactly 2,000 ms on every Liquidation tab.
        # This sleep and the subsequent stability polling run concurrently across all three tabs.
        await page.wait_for_timeout(LIQUIDATION_FIXED_WAIT_MS)
        deadline = time.monotonic() + 22.0
        last_compact = None
        stable_count = 0
        section = ""
        rows = []
        last_error = None
        while time.monotonic() < deadline:
            try:
                candidate = await self._async_extract_key_section(page)
                candidate_rows = self.parse_key_levels(candidate)
                if candidate_rows:
                    compact = self._normalize_text(candidate)
                    if compact == last_compact:
                        stable_count += 1
                    else:
                        stable_count = 0
                        last_compact = compact
                    section, rows = candidate, candidate_rows
                    if stable_count >= 1:
                        break
            except Exception as exc:
                last_error = exc
            await page.wait_for_timeout(LIQUIDATION_STABILITY_POLL_MS)
        try:
            page.remove_listener("response", _on_response)
        except Exception:
            pass
        if not rows:
            detail = f" Chi tiết: {last_error}" if last_error else ""
            raise RuntimeError(f"Key Liquidation Levels {range_code.upper()} không có dòng dữ liệu hợp lệ sau refresh.{detail}")
        after_updated = await self._async_updated_marker(page)
        refresh_info = {
            "method": "CoinGlass in-panel refresh button (parallel async DOM click)",
            "clicked": True,
            "click_result": click_result,
            "click_at_local": click_at,
            "control": {k: target.get(k) for k in ("x", "y", "w", "h", "tag", "label", "method")},
            "updated_before": before_updated,
            "updated_after": after_updated,
            "timestamp_changed": bool(before_updated and after_updated and before_updated != after_updated),
            "data_changed": bool(before_section and section and self._normalize_text(before_section) != self._normalize_text(section)),
            "xhr_fetch_responses": responses[-12:],
            "refresh_signal_seen": bool((before_updated and after_updated and before_updated != after_updated) or
                                         (before_section and section and self._normalize_text(before_section) != self._normalize_text(section)) or responses),
            "parallel_batch": True,
        }
        await self._set_window_marker_async(f"{LIQUIDATION_WINDOW_MARKER}_{range_code.upper()}", page)
        return {"page": page, "range_label": range_label, "range_code": range_code,
                "section": section, "rows": rows, "refresh": refresh_info}

    def _crop_async_viewport_image(self, viewport_path, crop_path, region_box, metrics, client, screen_size):
        from PIL import Image, ImageDraw
        vw, vh = int(metrics["viewport_w"]), int(metrics["viewport_h"])
        relative = region_box.get("_viewport_relative") if isinstance(region_box, dict) else None
        if relative and all(k in relative for k in ("x", "y", "w", "h")):
            x1 = int(round(float(relative["x"]) * vw))
            y1 = int(round(float(relative["y"]) * vh))
            x2 = int(round((float(relative["x"]) + float(relative["w"])) * vw))
            y2 = int(round((float(relative["y"]) + float(relative["h"])) * vh))
            coordinate_source = "viewport_relative_saved_at_mapping"
        else:
            sx = vw / max(1, int(client["client_w"]))
            sy = vh / max(1, int(client["client_h"]))
            x1 = int(round((float(region_box["x"]) - client["x"]) * sx))
            y1 = int(round((float(region_box["y"]) - client["y"]) * sy))
            x2 = int(round((float(region_box["x"]) + float(region_box["w"]) - client["x"]) * sx))
            y2 = int(round((float(region_box["y"]) + float(region_box["h"]) - client["y"]) * sy))
            coordinate_source = "legacy_screen_absolute_fallback"
        x1, y1 = max(0, min(vw - 1, x1)), max(0, min(vh - 1, y1))
        x2, y2 = max(x1 + 1, min(vw, x2)), max(y1 + 1, min(vh, y2))
        if x2 - x1 < 60 or y2 - y1 < 60:
            raise RuntimeError(f"Vùng Key Levels quá nhỏ hoặc nằm ngoài cửa sổ Liquidation: CSS=({x1},{y1},{x2},{y2})")
        full = Image.open(viewport_path).convert("RGB")
        if full.size != (vw, vh):
            rx, ry = full.width / vw, full.height / vh
            px1, py1 = int(round(x1 * rx)), int(round(y1 * ry))
            px2, py2 = int(round(x2 * rx)), int(round(y2 * ry))
        else:
            px1, py1, px2, py2 = x1, y1, x2, y2
        px1, py1 = max(0, px1), max(0, py1)
        px2, py2 = min(full.width, px2), min(full.height, py2)
        crop = full.crop((px1, py1, px2, py2))
        if crop.width < 30 or crop.height < 30:
            raise RuntimeError("Không tạo được ảnh vùng Key Levels; hãy quét lại tọa độ.")
        crop.save(crop_path)
        annotated = full.copy()
        ImageDraw.Draw(annotated).rectangle((px1, py1, px2, py2), outline="#ff3030", width=4)
        annotated.save(viewport_path)
        return {
            "roi_path": str(crop_path), "viewport_path": str(viewport_path),
            "roi_css": [x1, y1, x2, y2], "roi_pixels": [px1, py1, px2, py2],
            "viewport_size": [vw, vh], "screenshot_size": [full.width, full.height],
            "client_window": client, "screen_box": {k: region_box.get(k) for k in ("x", "y", "w", "h")},
            "coordinate_source": coordinate_source, "viewport_relative_at_mapping": relative,
            "screen_size_at_mapping": screen_size,
        }

    async def _capture_range_viewport_async(self, prepared, session, region_box, screen_size, client):
        page = prepared["page"]
        code = prepared["range_code"]
        captured_at = datetime.now().astimezone().isoformat(timespec="milliseconds")
        # DOM text and viewport image are fetched in the same concurrent phase for all tabs.
        section_task = asyncio.create_task(self._async_extract_key_section(page))
        if not region_box:
            section = await section_task
            return {"range_code": code, "captured_at": captured_at, "section": section, "roi_capture": None}
        metrics = await page.evaluate("""() => ({viewport_w: innerWidth, viewport_h: innerHeight,
            dpr: devicePixelRatio || 1, url: location.href})""")
        viewport_path = session / f"key_levels_{code}_viewport.png"
        crop_path = session / f"key_levels_{code}_roi.png"
        screenshot_task = asyncio.create_task(page.screenshot(path=str(viewport_path), full_page=False,
                                                               animations="disabled", timeout=30000))
        await asyncio.gather(screenshot_task, section_task)
        section = section_task.result()
        roi_capture = await asyncio.to_thread(self._crop_async_viewport_image, viewport_path, crop_path,
                                              region_box, metrics, client, screen_size)
        return {"range_code": code, "captured_at": captured_at, "section": section, "roi_capture": roi_capture}

    @staticmethod
    def _validate_dom_key_levels_rows(rows):
        """Validate DOM-extracted rows without relying on screenshots or OCR."""
        side_counts = {"SHORT": 0, "LONG": 0}
        valid_count = 0
        issues = []
        for index, row in enumerate(rows or [], start=1):
            side = str(row.get("side", "")).strip().upper()
            try:
                price = float(str(row.get("price", row.get("price_display", ""))).replace(",", ""))
            except (TypeError, ValueError):
                price = float("nan")
            value = re.sub(r"\s+", "", str(row.get("value_display", "")).strip())
            distance = str(row.get("distance_pct", "")).strip().replace("−", "-").replace(" ", "")
            value_ok = bool(re.fullmatch(r"\d+(?:\.\d+)?[KMB]?", value, re.I))
            distance_ok = bool(re.fullmatch(r"[+\-]\d+(?:\.\d+)?%", distance))
            valid = side in ("SHORT", "LONG") and math.isfinite(price) and price > 0 and value_ok and distance_ok
            row["coordinate_status"] = "DOM_VALIDATED" if valid else "DOM_CHECK"
            if valid:
                side_counts[side] += 1
                valid_count += 1
            else:
                issues.append({
                    "row": index, "side": side or "UNKNOWN",
                    "price_ok": bool(math.isfinite(price) and price > 0),
                    "value_ok": value_ok, "distance_ok": distance_ok,
                })
        complete = bool(rows and valid_count == len(rows)
                        and side_counts["SHORT"] > 0 and side_counts["LONG"] > 0)
        if rows and not side_counts["SHORT"]:
            issues.append({"missing_side": "SHORT"})
        if rows and not side_counts["LONG"]:
            issues.append({"missing_side": "LONG"})
        return {
            "status": "DOM_VALIDATED" if complete else "DOM_CHECK",
            "row_count": len(rows or []), "valid_row_count": valid_count,
            "short_rows": side_counts["SHORT"], "long_rows": side_counts["LONG"],
            "issues": issues, "method": "VISIBLE_DOM_TEXT_PARSE",
        }

    async def _build_range_result_async(self, prepared, capture_info, session, capture_batch_id,
                                        precomputed_roi_ocr=None, batch_timings_ms=None):
        page = prepared["page"]
        label, code = prepared["range_label"], prepared["range_code"]
        section = prepared["section"]
        # Production Key Levels capture reads visible DOM text only; no screenshot or OCR.
        section = capture_info.get("section") or prepared["section"]
        rows = self.parse_key_levels(section)
        if not rows:
            raise RuntimeError(f"Key Levels {code.upper()} không còn dòng DOM hợp lệ sau refresh.")
        dom_validation = self._validate_dom_key_levels_rows(rows)
        roi_capture = capture_info.get("roi_capture")
        roi_rows = []
        captured_at = capture_info.get("captured_at") or datetime.now().astimezone().isoformat(timespec="milliseconds")
        payload = {
            "schema_version": "1.1", "captured_at_local": captured_at,
            "capture_batch_id": capture_batch_id,
            "capture_mode": "PARALLEL_REFRESH_DOM_ONLY",
            "batch_timings_ms": dict(batch_timings_ms or {}),
            "range_label": label, "range_code": code, "symbol": "BTC",
            "source_url": page.url, "page_title": await page.title(), "row_count": len(rows), "levels": rows,
            "dom_validation": dom_validation,
            "coordinate_region_capture": None,
            "coordinate_images_saved": False,
            "coordinate_ocr_rows": [],
            "coordinate_match": {
                "status": "NOT_USED_DOM_ONLY",
                "matched_rows": dom_validation["valid_row_count"],
                "dom_rows": len(rows), "ocr_rows": 0,
                "message": "Coordinate OCR is disabled; Key Levels are validated from visible DOM text.",
            },
            "raw_key_liquidation_levels_text": section,
            "refresh": prepared["refresh"],
            "refresh_verification": "VERIFIED" if (prepared["refresh"].get("timestamp_changed") or
                prepared["refresh"].get("data_changed") or prepared["refresh"].get("xhr_fetch_responses"))
                else "CLICKED_STABLE_PANEL_TIMESTAMP_UNCHANGED",
            "notes": [
                "Only Key liquidation levels section is collected; Market overview is excluded.",
                "Displayed value is preserved as shown and is not assumed to be an executed liquidation amount or USD amount.",
                "All three Range tabs were refreshed concurrently; Key Levels were parsed and validated from visible DOM text only (no screenshot/OCR).",
                "Liquidation refresh retains the fixed 2,000 ms wait before stability polling.",
            ],
        }
        json_path = session / f"key_levels_{code}.json"
        text_path = session / f"key_levels_{code}_raw.txt"
        csv_path = session / f"key_levels_{code}.csv"
        json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        text_path.write_text(section, encoding="utf-8")
        with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=["side", "price_display", "value_display", "distance_pct", "coordinate_status", "raw_row"], extrasaction="ignore")
            writer.writeheader(); writer.writerows(rows)
        return {"payload": payload, "json_path": str(json_path), "csv_path": str(csv_path),
                "raw_path": str(text_path), "session_dir": str(session),
                "roi_path": (roi_capture or {}).get("roi_path"),
                "viewport_path": (roi_capture or {}).get("viewport_path")}

    async def _capture_ranges_concurrently(self, range_codes, data):
        session = Path(data.get("session_dir") or (LIQUIDATION_CAPTURE_DIR / ("session_" + now_stamp())))
        session.mkdir(parents=True, exist_ok=True)
        region_box, screen_size = data.get("region_box"), data.get("screen_size")
        selected = [(label, code, self.range_pages.get(code)) for label, code in LIQUIDATION_RANGES if code in range_codes]
        missing = [code for _label, code, page in selected if page is None or page.is_closed()]
        if missing:
            raise RuntimeError("Thiếu tab Liquidation: " + ", ".join(missing))
        batch_started_perf = time.perf_counter()
        batch_id = datetime.now().astimezone().strftime("%Y%m%d_%H%M%S_%f")
        batch_started = datetime.now().astimezone().isoformat(timespec="milliseconds")
        # Phase 1: all three refresh buttons are clicked and stability waits run concurrently.
        prepared_results = await asyncio.gather(
            *(self._async_refresh_and_wait(page, label, code) for label, code, page in selected),
            return_exceptions=True,
        )
        prepared, failures = [], []
        for (label, code, page), result in zip(selected, prepared_results):
            if isinstance(result, Exception):
                failures.append({"range_label": label, "range_code": code, "error": f"{type(result).__name__}: {result}"})
            else:
                prepared.append(result)
        if not prepared:
            return [], failures, session

        # Resolve the shared Chromium client rectangle once (legacy absolute mappings only).
        client = None
        if region_box and not (isinstance(region_box, dict) and region_box.get("_viewport_relative")):
            client = BrowserWorker._find_chromium_client_rect(self, LIQUIDATION_WINDOW_MARKER)
        elif region_box:
            try:
                client = BrowserWorker._find_chromium_client_rect(self, LIQUIDATION_WINDOW_MARKER)
            except Exception:
                client = {"title": "viewport-relative", "x": 0, "y": 0, "client_w": 0, "client_h": 0}

        refresh_done = time.perf_counter()

        # Phase 2: read visible DOM snapshots for every refreshed tab. With region_box=None,
        # _capture_range_viewport_async returns before requesting any screenshot.
        dom_started = time.perf_counter()
        screenshot_results = await asyncio.gather(
            *(self._capture_range_viewport_async(item, session, region_box, screen_size, client) for item in prepared),
            return_exceptions=True,
        )
        dom_done = time.perf_counter()
        captures_by_code = {}
        for item, captured in zip(prepared, screenshot_results):
            if isinstance(captured, Exception):
                failures.append({"range_label": item["range_label"], "range_code": item["range_code"],
                                 "error": f"{type(captured).__name__}: {captured}"})
            else:
                captures_by_code[item["range_code"]] = captured

        # Phase 3: OCR the three mapped Key Levels crops concurrently. Each executor
        # thread owns a persistent RapidOCR engine via thread-local storage.
        ocr_started = time.perf_counter()
        loop = asyncio.get_running_loop()
        ocr_futures = {}
        for item in prepared:
            code = item["range_code"]
            capture_info = captures_by_code.get(code)
            roi_capture = capture_info.get("roi_capture") if capture_info else None
            if roi_capture and roi_capture.get("roi_path"):
                ocr_futures[code] = loop.run_in_executor(
                    self.ocr_executor, self._ocr_key_levels_region, roi_capture["roi_path"])
        ocr_codes = list(ocr_futures)
        ocr_values = await asyncio.gather(*(ocr_futures[code] for code in ocr_codes), return_exceptions=True)
        ocr_by_code = {}
        for code, value in zip(ocr_codes, ocr_values):
            if isinstance(value, Exception):
                ocr_by_code[code] = ([], f"OCR pool lỗi: {type(value).__name__}: {value}")
            else:
                ocr_by_code[code] = value
        ocr_done = time.perf_counter()

        # Phase 4: assemble/write the independent reports concurrently (OCR is already done).
        timings = {
            "refresh_and_stability": round((refresh_done - batch_started_perf) * 1000, 1),
            "dom_snapshot_and_optional_image": round((dom_done - dom_started) * 1000, 1),
            "roi_ocr_optional": round((ocr_done - ocr_started) * 1000, 1),
        }
        build_started = time.perf_counter()
        async def build_one(item):
            code = item["range_code"]
            capture_info = captures_by_code.get(code)
            if capture_info is None:
                return None
            return await self._build_range_result_async(
                item, capture_info, session, batch_id,
                precomputed_roi_ocr=ocr_by_code.get(code), batch_timings_ms=timings)
        build_results = await asyncio.gather(*(build_one(item) for item in prepared), return_exceptions=True)
        successes = []
        for item, result in zip(prepared, build_results):
            if result is None:
                continue
            if isinstance(result, Exception):
                failures.append({"range_label": item["range_label"], "range_code": item["range_code"],
                                 "error": f"{type(result).__name__}: {result}"})
            else:
                result["payload"]["capture_batch_started_at_local"] = batch_started
                result["payload"]["capture_batch_id"] = batch_id
                successes.append(result)
        build_done = time.perf_counter()
        timings["report_build_and_write"] = round((build_done - build_started) * 1000, 1)
        timings["total"] = round((build_done - batch_started_perf) * 1000, 1)
        self._last_capture_timings_ms = dict(timings)
        for result in successes:
            result["payload"]["batch_timings_ms"] = dict(timings)
            # Persist the complete timing object, including report-build duration,
            # after the concurrent OCR/build stage has finished.
            json_path = result.get("json_path")
            if json_path:
                Path(json_path).write_text(
                    json.dumps(result["payload"], ensure_ascii=False, indent=2), encoding="utf-8")
        return successes, failures, session

    async def _capture_all_ranges_parallel(self, data):
        successes, failures, session = await self._capture_ranges_concurrently(["24h", "3d", "7d"], data)
        for result in successes:
            self.events.put(("liquidation_range_done", result))
        for failure in failures:
            self.events.put(("liquidation_range_error", failure))
        bundle = {
            "schema_version": "1.1",
            "created_at_local": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "symbol": "BTC", "capture_mode": "PARALLEL_REFRESH_DOM_ONLY",
            "ranges": [item["payload"] for item in successes], "failures": failures,
            "batch_timings_ms": dict(self._last_capture_timings_ms),
            "note": "24H/3D/7D refresh and visible DOM extraction are executed concurrently. Production capture does not take screenshots or run OCR. Liquidation fixed refresh wait is 2,000 ms. Key Liquidation Levels only; no Market Overview.",
        }
        bundle_path = session / "key_levels_bundle.json"
        bundle_path.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
        self.page = self.range_pages.get("24h", self.page)
        self.events.put(("liquidation_all_done", {
            "success_count": len(successes), "failure_count": len(failures),
            "session_dir": str(session), "bundle_path": str(bundle_path),
        }))

    async def _capture_single_range_parallel(self, data):
        range_label = data.get("range_label")
        match = next(((label, code) for label, code in LIQUIDATION_RANGES if label == range_label), None)
        if not match:
            raise ValueError(f"Range không hỗ trợ: {range_label}")
        _label, code = match
        successes, failures, _session = await self._capture_ranges_concurrently([code], data)
        if failures:
            raise RuntimeError(failures[0]["error"])
        if not successes:
            raise RuntimeError(f"Không capture được Key Levels {code.upper()}.")
        return successes[0]

    def _set_window_marker(self, marker: str):
        self.page.evaluate("""(marker) => {
          const setTitle = () => { if (document.title !== marker) document.title = marker; };
          setTitle();
          if (!window.__cgTitleObserver) {
            const observer = new MutationObserver(setTitle);
            if (document.head) observer.observe(document.head, {subtree:true, childList:true, characterData:true});
            window.__cgTitleObserver = observer;
          }
        }""", marker)

    @staticmethod
    def _normalize_text(value: str) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip()

    def _visible_exact_texts(self, label: str):
        locator = self.page.get_by_text(label, exact=True)
        found = []
        try:
            count = locator.count()
        except Exception:
            return found
        for index in range(count):
            item = locator.nth(index)
            try:
                if item.is_visible():
                    box = item.bounding_box()
                    found.append((box or {"x": 99999, "y": 99999}, item))
            except Exception:
                continue
        return found

    @staticmethod
    def _canonical_range_text(value: str | None):
        """Map UI labels (including labels with chevron text) to one supported Range."""
        text = re.sub(r"\s+", " ", str(value or "")).casefold().strip()
        text = re.sub(r"(?:keyboard|expand|chevron|arrow)[ _-]*(?:up|down|more|less)?", " ", text)
        text = re.sub(r"[⌃⌄⌄▾▴▼▲˅˄]+", " ", text)
        text = re.sub(r"\s+", " ", text).strip(" :-|·")
        compact = re.sub(r"[^a-z0-9]", "", text)
        if re.search(r"(?<![a-z0-9])24\s*(?:hours?|h)(?![a-z0-9])", text) or compact in ("24hour", "24hours", "24h", "1day", "1d"):
            return "24 hour"
        if re.search(r"(?<![a-z0-9])3\s*(?:days?|d)(?![a-z0-9])", text) or compact in ("3day", "3days", "3d"):
            return "3 day"
        if (re.search(r"(?<![a-z0-9])1\s*week(?![a-z0-9])", text)
                or re.search(r"(?<![a-z0-9])7\s*(?:days?|d)(?![a-z0-9])", text)
                or compact in ("1week", "7day", "7days", "7d", "1w")):
            return "1 week"
        return None

    def _range_control_snapshot(self):
        """Inspect Range-related controls across the FULL viewport (not just left 900px).

        CoinGlass may place the Range chip to the right of the BTC market selector. Older
        builds incorrectly constrained discovery to x < 900 and therefore saw only BTC.
        """
        try:
            return self.page.evaluate(r"""() => {
              const norm=s=>(s||'').replace(/\s+/g,' ').trim().toLowerCase();
              const visible=el=>{const r=el.getBoundingClientRect(),s=getComputedStyle(el);
                return r.width>0&&r.height>0&&r.right>0&&r.bottom>0&&r.left<innerWidth&&r.top<innerHeight&&
                  s.display!=='none'&&s.visibility!=='hidden'&&Number(s.opacity||1)>0;};
              const selector='button,[role=button],[role=combobox],[aria-haspopup],[tabindex],[class*=range i],[class*=select i],[class*=dropdown i]';
              const nodes=[...document.querySelectorAll(selector)];
              const out=[];
              for(const el of nodes){
                if(!visible(el))continue;
                const r=el.getBoundingClientRect();
                const text=norm(el.innerText||el.textContent||'');
                const aria=norm(el.getAttribute('aria-label')||'');
                const title=norm(el.getAttribute('title')||'');
                const cls=String(el.className||'').toLowerCase();
                const combined=[text,aria,title].join(' ');
                if(!/\brange\b|24\s*(?:hours?|h)\b|3\s*days?\b|1\s*week\b|7\s*days?\b/.test(combined) && !/range|dropdown|select/.test(cls))continue;
                const cs=getComputedStyle(el);
                out.push({text,aria,title,tag:el.tagName,role:el.getAttribute('role')||'',cls:cls.slice(0,100),
                  x:Math.round(r.x),y:Math.round(r.y),w:Math.round(r.width),h:Math.round(r.height),
                  cursor:cs.cursor,area:Math.round(r.width*r.height)});
              }
              return out.sort((a,b)=>{
                const ar=/\brange\b/.test(a.text+' '+a.aria+' '+a.title)?0:1;
                const br=/\brange\b/.test(b.text+' '+b.aria+' '+b.title)?0:1;
                return ar-br || a.area-b.area || a.y-b.y || a.x-b.x;
              }).slice(0,60);
            }""") or []
        except Exception:
            return []

    def _read_display_range(self):
        """Read active range trigger from anywhere along the top toolbar."""
        try:
            candidates = self._range_control_snapshot()
            scored = []
            for item in candidates:
                raw = " ".join(str(item.get(k) or "") for k in ("text", "aria", "title"))
                label = self._canonical_range_text(raw)
                if not label:
                    continue
                # Explicit Range chip wins; exact range text is the next-best signal.
                explicit = 0 if re.search(r"\brange\b", raw, re.I) else 1
                area = int(item.get("area") or 999999)
                scored.append((explicit, area, item.get("y", 999), item.get("x", 999), label))
            if scored:
                scored.sort()
                return scored[0][-1]
        except Exception:
            pass
        # Fallback over visible exact labels across the full viewport.
        candidates = []
        for label in ("24 hour", "24 hours", "24h", "3 day", "3 days", "3d", "1 week", "7 day", "7 days", "7d"):
            for box, locator in self._visible_exact_texts(label):
                if box.get("y", 99999) < 360:
                    canonical = self._canonical_range_text(label)
                    if canonical:
                        candidates.append((box.get("width", 999), box.get("y", 999), box.get("x", 999), canonical))
        if candidates:
            candidates.sort()
            return candidates[0][3]
        return None

    def _range_menu_snapshot(self):
        """Return visible Range menu rows anywhere in the viewport, regardless of x position."""
        try:
            return self.page.evaluate(r"""() => {
              const aliases = new Map([
                ['24 hour','24 hour'],['24 hours','24 hour'],['24h','24 hour'],['1 day','24 hour'],['1d','24 hour'],
                ['3 day','3 day'],['3 days','3 day'],['3d','3 day'],
                ['1 week','1 week'],['7 day','1 week'],['7 days','1 week'],['7d','1 week'],['1w','1 week']
              ]);
              const norm=s=>(s||'').replace(/\s+/g,' ').trim().toLowerCase();
              const visible=el=>{const r=el.getBoundingClientRect(),s=getComputedStyle(el);
                return r.width>0&&r.height>0&&r.right>0&&r.bottom>0&&r.left<innerWidth&&r.top<innerHeight&&
                  s.display!=='none'&&s.visibility!=='hidden'&&Number(s.opacity||1)>0;};
              const nodes=[...document.querySelectorAll('body *')];
              const matches=[];
              for(const el of nodes){
                if(!visible(el))continue;
                const label=aliases.get(norm(el.innerText||el.textContent||''));
                if(!label)continue;
                let row=el;
                for(let i=0;i<5&&row.parentElement;i++){
                  const r=row.getBoundingClientRect();
                  if(r.height>=22&&r.height<=64&&r.width>=65&&r.width<=460)break;
                  row=row.parentElement;
                }
                const r=row.getBoundingClientRect();
                if(r.width<65||r.width>460||r.height<20||r.height>68)continue;
                let selected=false,reason='';
                for(let a=row,depth=0;a&&depth<5;a=a.parentElement,depth++){
                  const cls=String(a.className||'').toLowerCase();
                  const state=[a.getAttribute('aria-selected'),a.getAttribute('aria-checked'),a.getAttribute('data-state'),a.getAttribute('aria-current')]
                    .filter(Boolean).join(' ').toLowerCase();
                  if(/selected|active|checked|current|true/.test(state)||/selected|active|checked|is-current/.test(cls)){
                    selected=true;reason='attribute/class';break;
                  }
                }
                if(!selected){
                  const icons=[...row.querySelectorAll('svg,[data-icon],[class*=check],[aria-label*=check i]')];
                  if(icons.length){selected=true;reason='check-icon';}
                }
                if(!selected&&/[✓✔☑]/.test(row.innerText||row.textContent||'')){selected=true;reason='check-glyph';}
                matches.push({label,selected,reason,text:norm(row.innerText||row.textContent||''),
                  x:Math.round(r.x),y:Math.round(r.y),w:Math.round(r.width),h:Math.round(r.height),
                  role:row.getAttribute('role')||'',cls:String(row.className||'').slice(0,100)});
              }
              // Prefer rows that belong to a menu/listbox popup, otherwise keep compact unique rows.
              const unique=new Map();
              for(const item of matches){
                const key=item.label;
                const prev=unique.get(key);
                const popup=/menu|listbox|popover|dropdown/i.test(item.role+' '+item.cls);
                const prevPopup=prev&&/menu|listbox|popover|dropdown/i.test((prev.role||'')+' '+(prev.cls||''));
                const area=item.w*item.h,prevArea=prev?prev.w*prev.h:Infinity;
                if(!prev||(popup&&!prevPopup)||(popup===prevPopup&&area<prevArea)||(item.selected&&!prev.selected))unique.set(key,item);
              }
              return [...unique.values()].sort((a,b)=>a.y-b.y||a.x-b.x);
            }""") or []
        except Exception:
            return []

    def _ocr_viewport_lines(self, debug_tag="range_scan"):
        """OCR a temporary viewport image for menu fallback, then delete it immediately."""
        session = LIQUIDATION_CAPTURE_DIR / "range_diagnostics"
        session.mkdir(parents=True, exist_ok=True)
        shot = session / f"{debug_tag}_{now_stamp()}.png"
        try:
            self.page.screenshot(path=str(shot), full_page=False, animations="disabled", timeout=30000)
            if self.ocr_engine is None:
                from rapidocr import RapidOCR
                self.ocr_engine = RapidOCR()
            output = self.ocr_engine(str(shot))
            txts = getattr(output, "txts", None)
            boxes = getattr(output, "boxes", None)
            if txts is None or boxes is None:
                return [], {"screenshot": None, "image_saved": False, "ocr_output": str(output)[:1200]}

            image_w = image_h = None
            try:
                from PIL import Image
                with Image.open(shot) as im:
                    image_w, image_h = im.size
            except Exception:
                pass
            tokens=[]
            for i, raw in enumerate(txts):
                text=self._text_from_rapid_item(raw)
                if not text or i>=len(boxes):
                    continue
                coords=self._flatten_numeric(boxes[i])
                if len(coords)<4:
                    continue
                xs=coords[0::2]; ys=coords[1::2]
                if not xs or not ys:
                    continue
                tokens.append({"text":text,"x1":min(xs),"y1":min(ys),"x2":max(xs),"y2":max(ys),
                               "cx":(min(xs)+max(xs))/2,"cy":(min(ys)+max(ys))/2,
                               "h":max(1.0,max(ys)-min(ys))})
            tokens.sort(key=lambda t:(t["cy"],t["cx"]))
            groups=[]
            for tok in tokens:
                group=None
                for candidate in reversed(groups[-3:]):
                    cy=sum(t["cy"] for t in candidate)/len(candidate)
                    tol=max(7.0,min(22.0,(candidate[0]["h"]+tok["h"])*0.75))
                    if abs(tok["cy"]-cy)<=tol:
                        group=candidate; break
                if group is None:
                    groups.append([tok])
                else:
                    group.append(tok)
            lines=[]
            for group in groups:
                group.sort(key=lambda t:t["cx"])
                lines.append({"text":" ".join(t["text"] for t in group).strip(),
                              "x1":min(t["x1"] for t in group),"y1":min(t["y1"] for t in group),
                              "x2":max(t["x2"] for t in group),"y2":max(t["y2"] for t in group),
                              "cx":sum(t["cx"] for t in group)/len(group),
                              "cy":sum(t["cy"] for t in group)/len(group)})
            return lines, {"screenshot":None,"image_saved":False,"image_size":[image_w,image_h],"ocr_tokens":len(tokens),
                           "lines":[{k:v for k,v in line.items() if k in ("text","x1","y1","x2","y2")} for line in lines[:100]]}
        finally:
            try:
                shot.unlink(missing_ok=True)
            except Exception:
                pass

    def _visual_menu_options(self, lines=None):
        """Return 24h/3d/7d choices found by OCR in a visually rendered dropdown."""
        if lines is None:
            lines, _ = self._ocr_viewport_lines("range_menu")
        found=[]
        for line in lines:
            label=self._canonical_range_text(line.get("text"))
            if label and line.get("cy",9999)<900:
                found.append({"label":label,"x":line["cx"],"y":line["cy"],
                              "w":max(1,line["x2"]-line["x1"]),"h":max(1,line["y2"]-line["y1"]),
                              "text":line["text"]})
        # Keep one best visual row for each canonical option. Dropdown options normally cluster.
        unique={}
        for item in found:
            prev=unique.get(item["label"])
            if prev is None or item["w"]*item["h"]<prev["w"]*prev["h"]:
                unique[item["label"]]=item
        return list(unique.values())

    def _visual_click_range_trigger(self):
        """Find and click Range trigger through screenshot OCR when the control is not in DOM."""
        lines, debug = self._ocr_viewport_lines("range_trigger")
        candidates=[]
        for line in lines:
            text=re.sub(r"\s+"," ",str(line.get("text", ""))).strip()
            low=text.casefold()
            canonical=self._canonical_range_text(text)
            exact_range=(low=="range" or low.startswith("range ") or low.startswith("range:"))
            # A current range label may itself be the visible trigger (e.g. 24 hour + chevron).
            if not exact_range and canonical is None:
                continue
            if line.get("cy",9999)>420:
                continue
            score=(0 if exact_range else 10) + abs(line.get("cy",0)-180)/50
            candidates.append((score,line))
        if not candidates:
            raise RuntimeError("Không thấy nhãn Range trong viewport OCR. Ảnh tạm đã xóa sau OCR. "
                               f"OCR lines: {debug.get('lines', [])[:35]}")
        candidates.sort(key=lambda item:item[0])
        target=candidates[0][1]
        # Scale screenshot pixels back to Playwright CSS viewport coordinates.
        vw,vh=self.page.evaluate("() => [window.innerWidth,window.innerHeight]")
        iw,ih=(debug.get("image_size") or [vw,vh])
        x=target["cx"]*vw/max(1,iw); y=target["cy"]*vh/max(1,ih)
        self.page.mouse.click(x,y)
        self.page.wait_for_timeout(350)
        return {"x":x,"y":y,"text":target["text"],"screenshot":debug.get("screenshot")}

    def _click_visual_range_option(self, target_label):
        lines, debug = self._ocr_viewport_lines("range_options")
        options=self._visual_menu_options(lines)
        target=next((o for o in options if o["label"]==target_label),None)
        if not target:
            raise RuntimeError(f"Menu đã mở nhưng OCR chưa tìm thấy lựa chọn {target_label}. "
                               f"Ảnh menu: {debug.get('screenshot')}; các dòng đọc được: {debug.get('lines', [])[:60]}")
        vw,vh=self.page.evaluate("() => [window.innerWidth,window.innerHeight]")
        iw,ih=(debug.get("image_size") or [vw,vh])
        x=target["x"]*vw/max(1,iw); y=target["y"]*vh/max(1,ih)
        self.page.mouse.click(x,y)
        self.page.wait_for_timeout(900)
        return {"clicked":target,"x":x,"y":y,"screenshot":debug.get("screenshot")}

    def _range_menu_open(self):
        snapshot = self._range_menu_snapshot()
        if len({item.get("label") for item in snapshot}) >= 2:
            return True
        try:
            options=self._visual_menu_options()
            return len({item.get("label") for item in options}) >= 2
        except Exception:
            return False

    def _checked_range_in_menu(self):
        selected = [item.get("label") for item in self._range_menu_snapshot() if item.get("selected")]
        selected = list(dict.fromkeys(selected))
        return selected[0] if len(selected) == 1 else None

    def _close_range_menu(self):
        try:
            self.page.keyboard.press("Escape")
            self.page.wait_for_timeout(180)
        except Exception:
            pass

    def _click_range_control(self):
        """Click the Range chip across the full viewport, including non-button custom divs."""
        if self._range_menu_open():
            return True
        try:
            clicked = self.page.evaluate(r"""() => {
              const norm=s=>(s||'').replace(/\s+/g,' ').trim().toLowerCase();
              const visible=el=>{const r=el.getBoundingClientRect(),s=getComputedStyle(el);
                return r.width>0&&r.height>0&&r.right>0&&r.bottom>0&&r.left<innerWidth&&r.top<innerHeight&&
                  s.display!=='none'&&s.visibility!=='hidden'&&Number(s.opacity||1)>0;};
              const rangeText=s=>/^(?:range(?:\s*[:：-]\s*)?)?(?:24\s*(?:hours?|h)|1\s*day|1d|3\s*days?|3d|1\s*week|7\s*days?|7d|12\s*hours?|12h|48\s*hours?|48h)$/.test(norm(s));
              const selector='button,[role=button],[role=combobox],[aria-haspopup],[tabindex],[class*=range i],[class*=select i],[class*=dropdown i]';
              const all=[...document.querySelectorAll(selector)].filter(visible);
              const candidates=[];
              for(const el of all){
                const r=el.getBoundingClientRect();
                const text=norm(el.innerText||el.textContent||'');
                const aria=norm(el.getAttribute('aria-label')||'');
                const title=norm(el.getAttribute('title')||'');
                const cls=String(el.className||'').toLowerCase();
                const combined=[text,aria,title].join(' ');
                const exact=rangeText(text)||rangeText(aria)||rangeText(title);
                const explicit=/\brange\b/.test(combined)||/range/.test(cls);
                if(!exact&&!explicit)continue;
                // Keep only toolbar-sized controls, but do not assume they are on the left side.
                if(r.height>110||r.width>620)continue;
                const score=(explicit?0:20)+(exact?0:8)+(r.width*r.height)/10000+(r.top>420?30:0);
                candidates.push({el,score,text:combined.slice(0,100),x:r.x,y:r.y});
              }
              candidates.sort((a,b)=>a.score-b.score);
              if(candidates.length){
                const target=candidates[0].el;
                // Click the smallest actionable ancestor; some builds put the label in a span.
                let clickable=target;
                for(let n=0;n<4&&clickable.parentElement;n++){
                  const role=clickable.getAttribute('role');
                  const tag=clickable.tagName.toLowerCase();
                  const cs=getComputedStyle(clickable);
                  if(tag==='button'||role==='button'||role==='combobox'||clickable.hasAttribute('aria-haspopup')||cs.cursor==='pointer')break;
                  clickable=clickable.parentElement;
                }
                const cr=clickable.getBoundingClientRect();
                return {ok:true,text:candidates[0].text,x:Math.round(cr.x+cr.width/2),y:Math.round(cr.y+cr.height/2),tag:clickable.tagName};
              }
              // Last fallback: locate a visible standalone Range label and click its nearest pointer ancestor.
              for(const el of [...document.querySelectorAll('body *')]){
                if(!visible(el))continue;
                const t=norm(el.textContent||'');
                if(t!=='range')continue;
                let target=el;
                for(let n=0;n<5&&target.parentElement;n++){
                  const cs=getComputedStyle(target);
                  if(target.tagName==='BUTTON'||target.getAttribute('role')==='button'||cs.cursor==='pointer')break;
                  target=target.parentElement;
                }
                const r=target.getBoundingClientRect();
                return {ok:true,text:'range-label',x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2),tag:target.tagName};
              }
              return null;
            }""")
            if clicked:
                # Use Playwright's real mouse events (pointer/mouse down/up), not JS HTMLElement.click().
                self.page.mouse.click(clicked["x"], clicked["y"])
                self.page.wait_for_timeout(260)
                return True
        except Exception:
            pass
        # CoinGlass sometimes draws the Range trigger on canvas/custom graphics and exposes
        # only the BTC market selector to Playwright. Use viewport OCR + real mouse click.
        try:
            self._visual_click_range_trigger()
            return True
        except Exception as visual_exc:
            self._last_visual_range_error = str(visual_exc)
        return False

    def _find_range_option(self, target_label: str):
        """Find a target row by matching visible menu-row geometry, not screen x/y constants."""
        snapshot = self._range_menu_snapshot()
        menu_item = next((item for item in snapshot if item.get("label") == target_label), None)
        if not menu_item:
            return None
        variants = {
            "24 hour": ("24 hour", "24 hours", "24h", "1 day", "1d"),
            "3 day": ("3 day", "3 days", "3d"),
            "1 week": ("1 week", "7 day", "7 days", "7d", "1w"),
        }.get(target_label, (target_label,))
        candidates = []
        for variant in variants:
            locator = self.page.get_by_text(variant, exact=True)
            try:
                count = locator.count()
            except Exception:
                continue
            for index in range(count):
                item = locator.nth(index)
                try:
                    if not item.is_visible():
                        continue
                    box = item.bounding_box() or {}
                    x, y = box.get("x", 99999), box.get("y", -1)
                    width, height = box.get("width", 99999), box.get("height", 99999)
                    # Match the menu option's row rectangle from the DOM snapshot.
                    sx, sy = menu_item.get("x", -9999), menu_item.get("y", -9999)
                    sw, sh = menu_item.get("w", 0), menu_item.get("h", 0)
                    if (abs(x-sx) <= max(18, sw*0.25) and abs(y-sy) <= max(14, sh*0.35)
                            and width <= max(460, sw+30) and height <= max(68, sh+20)):
                        area = max(1, width * height)
                        candidates.append((area, item))
                except Exception:
                    continue
        if not candidates:
            # The snapshot row itself is still usable; coordinate click is a safe final fallback.
            x = menu_item["x"] + menu_item["w"] / 2
            y = menu_item["y"] + menu_item["h"] / 2
            self.page.mouse.click(x, y)
            return "__CLICKED_BY_COORDINATE__"
        candidates.sort(key=lambda row: row[0])
        return candidates[0][1]

    def _select_range(self, target_label: str):
        """Select a Range and verify the checked dropdown option, not just duplicate text."""
        if target_label not in {"24 hour", "3 day", "1 week"}:
            raise ValueError(f"Range không hỗ trợ: {target_label}")

        current = self._read_display_range()
        if current == target_label:
            # A previous failed attempt may have left the dropdown open.
            if self._range_menu_open():
                self._close_range_menu()
            return

        if not self._click_range_control():
            try:
                toolbar_text = {"range_candidates": self._range_control_snapshot(),
                                "visible_controls": self.page.evaluate(r"""() => [...document.querySelectorAll('button,[role=button],[role=combobox],[aria-haspopup],[tabindex]')]
                  .map(el=>{const r=el.getBoundingClientRect(),s=getComputedStyle(el); return {t:(el.innerText||el.textContent||el.getAttribute('aria-label')||'').trim().slice(0,90),x:Math.round(r.x),y:Math.round(r.y),w:Math.round(r.width),h:Math.round(r.height),v:r.width>0&&r.height>0&&s.display!=='none'&&s.visibility!=='hidden'};})
                  .filter(x=>x.v&&x.y<420).slice(0,80)""")}
            except Exception:
                toolbar_text = []
            visual_error = getattr(self, "_last_visual_range_error", "")
            raise RuntimeError("Không mở được menu Range trên CoinGlass bằng DOM hoặc OCR viewport. "
                               f"Các control đang thấy: {toolbar_text}. Visual OCR: {visual_error}")

        self.page.wait_for_timeout(300)
        checked = self._checked_range_in_menu()
        if checked == target_label:
            # CoinGlass already has this range selected (checkmark in dropdown).
            # Clicking the already-checked option can leave the menu open and cause a false error.
            self._close_range_menu()
            return

        option = self._find_range_option(target_label)
        if option is None:
            try:
                visual_click = self._click_visual_range_option(target_label)
                # A real mouse click on the OCR-detected menu row is authoritative for this
                # canvas-rendered menu. Wait for the chart/table to refresh, then continue.
                self.page.wait_for_timeout(1100)
                after_options = self._visual_menu_options()
                if len({item.get("label") for item in after_options}) >= 2:
                    # Some versions keep the popup open after selection. Dismiss it without
                    # toggling the selected row a second time.
                    self._close_range_menu()
                return
            except Exception as visual_exc:
                snapshot = self._range_menu_snapshot()
                raise RuntimeError(f"Menu Range đã mở nhưng không tìm thấy '{target_label}' qua DOM/OCR. "
                                   f"DOM: {snapshot}; OCR: {visual_exc}")
        if option == "__CLICKED_BY_COORDINATE__":
            pass
        else:
            option.click(timeout=7000, force=True)
        self.page.wait_for_timeout(650)

        # Some CoinGlass builds keep the menu open after selecting a row. Check its checkmark first.
        if self._range_menu_open():
            checked = self._checked_range_in_menu()
            if checked == target_label:
                self._close_range_menu()
                self.page.wait_for_timeout(450)
                return
            # If still open and no selection changed, close it and reopen once for a clean state check.
            self._close_range_menu()
        else:
            active = self._read_display_range()
            if active == target_label:
                self.page.wait_for_timeout(450)
                return

        # Re-open the selector to read which option CoinGlass marks as selected.
        if not self._click_range_control():
            active = self._read_display_range()
            if active == target_label:
                return
            raise RuntimeError(f"Đã click '{target_label}' nhưng không xác minh được Range. Range chip hiện tại: {active or 'chưa đọc được'}.")
        self.page.wait_for_timeout(250)
        checked = self._checked_range_in_menu()
        snapshot = self._range_menu_snapshot()
        self._close_range_menu()
        if checked != target_label:
            active = self._read_display_range()
            if active != target_label:
                raise RuntimeError(f"Đã click '{target_label}' nhưng CoinGlass chưa đánh dấu lựa chọn này. "
                                   f"Đang chọn: {checked or active or 'không xác định'}. Menu: {snapshot}")
        self.page.wait_for_timeout(650)

    def _extract_key_section(self):
        body = self.page.locator("body").inner_text(timeout=10000)
        lower = body.casefold()
        start = lower.find("key liquidation levels")
        if start < 0:
            raise RuntimeError("Không tìm thấy mục 'Key liquidation levels'. Kiểm tra trang BTC đã tải xong và đã đăng nhập nếu cần.")
        end = lower.find("market overview", start)
        if end < 0:
            end = lower.find("related tools", start)
        if end < 0:
            end = min(len(body), start + 12000)
        section = body[start:end].strip()
        if len(section) < 25:
            raise RuntimeError("Mục Key Liquidation Levels đang rỗng hoặc chưa tải xong.")
        return section

    @staticmethod
    def parse_key_levels(section_text: str):
        """Parse the visible rows only; display value is preserved verbatim, never assumed USD."""
        text = str(section_text or "")
        row_pattern = re.compile(
            r"(?P<price>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s+"
            r"(?P<value>\d+(?:\.\d+)?\s*[KMB]?)\s+"
            r"(?P<distance>[+\-−]\s*\d+(?:\.\d+)?\s*%)",
            re.IGNORECASE,
        )
        side_markers = []
        for match in re.finditer(r"above[^\n]{0,80}short|short[^\n]{0,80}above", text, re.I):
            side_markers.append((match.start(), "SHORT"))
        for match in re.finditer(r"below[^\n]{0,80}long|long[^\n]{0,80}below", text, re.I):
            side_markers.append((match.start(), "LONG"))
        side_markers.sort(key=lambda item: item[0])
        rows = []
        for match in row_pattern.finditer(text):
            side = "UNKNOWN"
            for marker_pos, marker_side in side_markers:
                if marker_pos <= match.start():
                    side = marker_side
                else:
                    break
            rows.append({
                "side": side,
                "price": match.group("price").replace(",", ""),
                "price_display": match.group("price"),
                "value_display": re.sub(r"\s+", "", match.group("value")),
                "distance_pct": match.group("distance").replace(" ", "").replace("−", "-"),
                "raw_row": match.group(0).strip(),
            })
        # The same row can appear twice in nested accessible text. Remove exact duplicates.
        unique, seen = [], set()
        for row in rows:
            key = (row["side"], row["price_display"], row["value_display"], row["distance_pct"])
            if key not in seen:
                seen.add(key)
                unique.append(row)
        return unique

    def _wait_for_stable_panel(self, timeout_ms=22000):
        deadline = time.monotonic() + timeout_ms / 1000.0
        last = None
        stable_count = 0
        last_section = ""
        last_error = None
        while time.monotonic() < deadline:
            try:
                section = self._extract_key_section()
                rows = self.parse_key_levels(section)
                if rows:
                    compact = self._normalize_text(section)
                    if compact == last:
                        stable_count += 1
                    else:
                        stable_count = 0
                        last = compact
                    last_section = section
                    if stable_count >= 1:
                        return section, rows
            except Exception as exc:
                last_error = exc
            self.page.wait_for_timeout(850)
        if last_section:
            rows = self.parse_key_levels(last_section)
            if rows:
                return last_section, rows
        detail = f" Chi tiết: {last_error}" if last_error else ""
        raise RuntimeError("Key Liquidation Levels chưa có dòng dữ liệu đọc được sau khi đổi Range. Có thể cần đăng nhập hoặc bảng chưa tải." + detail)

    @staticmethod
    def _text_from_rapid_item(item):
        if isinstance(item, (tuple, list)):
            item = item[0] if item else ""
        return str(item or "").strip()

    @staticmethod
    def _flatten_numeric(value):
        if hasattr(value, "tolist"):
            value = value.tolist()
        if isinstance(value, (tuple, list)):
            result = []
            for item in value:
                result.extend(LiquidationWorker._flatten_numeric(item))
            return result
        try:
            return [float(value)]
        except Exception:
            return []

    def _capture_key_levels_roi(self, region_box, session: Path, range_code: str, screen_size=None):
        """Capture the mapped Key Levels rectangle using viewport-relative geometry.

        New mappings store normalized coordinates relative to the Chromium page-renderer
        surface. This makes the preview/crop stable if the browser is moved behind the tool.
        Legacy mappings fall back to screen coordinates and should be remapped once.
        """
        if not region_box:
            return None
        from PIL import Image, ImageDraw
        metrics = self.page.evaluate("""() => ({
            viewport_w: window.innerWidth, viewport_h: window.innerHeight,
            dpr: window.devicePixelRatio || 1, url: location.href
        })""")
        client = BrowserWorker._find_chromium_client_rect(self, LIQUIDATION_WINDOW_MARKER)
        vw, vh = int(metrics["viewport_w"]), int(metrics["viewport_h"])
        relative = region_box.get("_viewport_relative") if isinstance(region_box, dict) else None
        if relative and all(k in relative for k in ("x", "y", "w", "h")):
            x1 = int(round(float(relative["x"]) * vw))
            y1 = int(round(float(relative["y"]) * vh))
            x2 = int(round((float(relative["x"]) + float(relative["w"])) * vw))
            y2 = int(round((float(relative["y"]) + float(relative["h"])) * vh))
            coordinate_source = "viewport_relative_saved_at_mapping"
        else:
            # Backward-compatible fallback for mappings made before v2.21.9.
            sx = vw / max(1, int(client["client_w"]))
            sy = vh / max(1, int(client["client_h"]))
            x1 = int(round((float(region_box["x"]) - client["x"]) * sx))
            y1 = int(round((float(region_box["y"]) - client["y"]) * sy))
            x2 = int(round((float(region_box["x"]) + float(region_box["w"]) - client["x"]) * sx))
            y2 = int(round((float(region_box["y"]) + float(region_box["h"]) - client["y"]) * sy))
            coordinate_source = "legacy_screen_absolute_fallback"
        x1, y1 = max(0, min(vw - 1, x1)), max(0, min(vh - 1, y1))
        x2, y2 = max(x1 + 1, min(vw, x2)), max(y1 + 1, min(vh, y2))
        if x2 - x1 < 60 or y2 - y1 < 60:
            raise RuntimeError(f"Vùng Key Levels quá nhỏ hoặc nằm ngoài cửa sổ Liquidation: CSS=({x1},{y1},{x2},{y2})")

        viewport_path = session / f"key_levels_{range_code}_viewport.png"
        crop_path = session / f"key_levels_{range_code}_roi.png"
        self.page.screenshot(path=str(viewport_path), full_page=False,
                             animations="disabled", timeout=30000)
        full = Image.open(viewport_path).convert("RGB")
        if full.size != (vw, vh):
            rx, ry = full.width / vw, full.height / vh
            px1, py1 = int(round(x1 * rx)), int(round(y1 * ry))
            px2, py2 = int(round(x2 * rx)), int(round(y2 * ry))
        else:
            px1, py1, px2, py2 = x1, y1, x2, y2
        px1, py1 = max(0, px1), max(0, py1)
        px2, py2 = min(full.width, px2), min(full.height, py2)
        crop = full.crop((px1, py1, px2, py2))
        if crop.width < 30 or crop.height < 30:
            raise RuntimeError("Không tạo được ảnh vùng Key Levels; hãy quét lại tọa độ.")
        crop.save(crop_path)
        annotated = full.copy()
        draw = ImageDraw.Draw(annotated)
        draw.rectangle((px1, py1, px2, py2), outline="#ff3030", width=4)
        annotated.save(viewport_path)
        return {
            "roi_path": str(crop_path), "viewport_path": str(viewport_path),
            "roi_css": [x1, y1, x2, y2], "roi_pixels": [px1, py1, px2, py2],
            "viewport_size": [vw, vh], "screenshot_size": [full.width, full.height],
            "client_window": client, "screen_box": {k: region_box.get(k) for k in ("x", "y", "w", "h")},
            "coordinate_source": coordinate_source,
            "viewport_relative_at_mapping": relative,
            "screen_size_at_mapping": screen_size,
        }

    def _ocr_key_levels_region(self, image_path: str):
        """Recognize all table rows in the single mapped panel ROI and group tokens by y-coordinate."""
        try:
            engine = getattr(_LIQUIDATION_OCR_THREAD_LOCAL, "engine", None)
            if engine is None:
                from rapidocr import RapidOCR
                engine = RapidOCR()
                _LIQUIDATION_OCR_THREAD_LOCAL.engine = engine
            result = engine(str(image_path))
            txts = getattr(result, "txts", None)
            boxes = getattr(result, "boxes", None)
            if txts is None or boxes is None:
                return [], "RapidOCR không tìm thấy text/boxes trong vùng đã quét."
            tokens = []
            for idx, item in enumerate(txts):
                text = self._text_from_rapid_item(item)
                if not text or idx >= len(boxes):
                    continue
                coords = self._flatten_numeric(boxes[idx])
                if len(coords) < 4:
                    continue
                xs, ys = coords[0::2], coords[1::2]
                if not xs or not ys:
                    continue
                tokens.append({
                    "text": text,
                    "cx": (min(xs) + max(xs)) / 2,
                    "cy": (min(ys) + max(ys)) / 2,
                    "height": max(1.0, max(ys) - min(ys)),
                })
            if not tokens:
                return [], "RapidOCR không phát hiện được dòng dữ liệu trong ROI."

            # Group OCR boxes on the same visual line. Table rows are separated by more
            # than a text-height; tokens in the left and right columns share y centers.
            tokens.sort(key=lambda t: (t["cy"], t["cx"]))
            groups = []
            for token in tokens:
                target = None
                for group in reversed(groups[-3:]):
                    center = sum(t["cy"] for t in group) / len(group)
                    tolerance = max(7.0, min(16.0, (group[0]["height"] + token["height"]) * 0.62))
                    if abs(token["cy"] - center) <= tolerance:
                        target = group
                        break
                if target is None:
                    groups.append([token])
                else:
                    target.append(token)

            price_re = re.compile(r"(?<![\d.])(?:\d{1,3}(?:,\d{3})+|\d{4,6})(?:\.\d+)?(?![\d.])")
            value_re = re.compile(r"\b\d+(?:\.\d+)?\s*[KMB]\b", re.I)
            distance_re = re.compile(r"[+\-−]\s*\d+(?:\.\d+)?\s*%")
            side = "UNKNOWN"
            rows = []
            for group in groups:
                group.sort(key=lambda t: t["cx"])
                combined = " ".join(t["text"] for t in group)
                lower = combined.casefold()
                if "above" in lower or "short liquid" in lower or lower.strip() == "short":
                    side = "SHORT"
                    continue
                if "below" in lower or "long liquid" in lower or lower.strip() == "long":
                    side = "LONG"
                    continue
                price_match = price_re.search(combined)
                value_match = value_re.search(combined)
                distance_match = distance_re.search(combined)
                if not (price_match or value_match or distance_match):
                    continue
                # Avoid interpreting percentages as distances unless all expected row fields exist.
                rows.append({
                    "side": side,
                    "price_display": price_match.group(0) if price_match else "",
                    "value_display": re.sub(r"\s+", "", value_match.group(0)).upper() if value_match else "",
                    "distance_pct": re.sub(r"\s+", "", distance_match.group(0)).replace("−", "-") if distance_match else "",
                    "ocr_line": combined,
                    "roi_y": round(sum(t["cy"] for t in group) / len(group), 1),
                })
            rows = [r for r in rows if r["price_display"] or r["value_display"] or r["distance_pct"]]
            return rows, ""
        except Exception as exc:
            return [], f"OCR ROI lỗi: {type(exc).__name__}: {exc}"

    @staticmethod
    def _normalize_level_value(value):
        return re.sub(r"[\s,]", "", str(value or "")).replace("−", "-").upper()

    def _match_roi_to_dom(self, dom_rows, roi_rows):
        """Align OCR values to the DOM rows by vertical order and mark exact field matches."""
        output = []
        same_count = len(dom_rows) == len(roi_rows) and bool(dom_rows)
        for index, dom_row in enumerate(dom_rows):
            row = dict(dom_row)
            ocr_row = roi_rows[index] if index < len(roi_rows) else None
            if ocr_row:
                if ocr_row.get("side") in ("SHORT", "LONG") and ocr_row["side"] != dom_row.get("side"):
                    same_count = False
                comparisons = []
                for field in ("price_display", "value_display", "distance_pct"):
                    a = self._normalize_level_value(dom_row.get(field))
                    b = self._normalize_level_value(ocr_row.get(field))
                    comparisons.append(bool(a and b and a == b))
                matched = all(comparisons) and (ocr_row.get("side") in ("UNKNOWN", dom_row.get("side")))
                row["coordinate_status"] = "MATCH" if matched else "CHECK"
                row["coordinate_ocr"] = ocr_row
                row["coordinate_fields_match"] = comparisons
                if not matched:
                    same_count = False
            else:
                row["coordinate_status"] = "MISSING"
                row["coordinate_ocr"] = None
                row["coordinate_fields_match"] = [False, False, False]
                same_count = False
            output.append(row)
        if len(roi_rows) != len(dom_rows):
            same_count = False
        return output, same_count

    def _read_updated_marker(self):
        """Read the visible 'Updated HH:MM' label next to CoinGlass' in-panel refresh icon."""
        try:
            return self.page.evaluate(r"""() => {
              const body = document.body ? (document.body.innerText || '') : '';
              const m = body.match(/Updated\s*[:\-]?\s*(\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?)/i);
              return m ? m[0].replace(/\s+/g, ' ').trim() : '';
            }""") or ''
        except Exception:
            return ''

    def _find_updated_refresh_control(self):
        """Find the visible in-page Refresh button near the Updated marker.

        CoinGlass may expose the control as a real button with the text "Refresh"
        even when its SVG icon is not adjacent to the smallest Updated text node.
        Prefer that explicit control first; then fall back to the nearby-icon search.
        """
        return self.page.evaluate(r"""() => {
          const visible = el => {
            if (!el || !el.getBoundingClientRect) return false;
            const r = el.getBoundingClientRect(), s = getComputedStyle(el);
            return r.width >= 7 && r.height >= 7 && r.bottom > 0 && r.right > 0 &&
              r.top < innerHeight && r.left < innerWidth && s.display !== 'none' &&
              s.visibility !== 'hidden' && Number(s.opacity || 1) > 0.01;
          };
          const textOf = el => (el.innerText || el.textContent || '').replace(/\s+/g,' ').trim();
          const nodes = [...document.querySelectorAll('body *')].filter(el => {
            if (!visible(el)) return false;
            const t = textOf(el);
            return /^Updated\s*[:\-]?\s*\d{1,2}:\d{2}/i.test(t) && t.length < 70;
          }).sort((a,b) => textOf(a).length - textOf(b).length);
          const label = nodes[0] || null;
          const lr = label ? label.getBoundingClientRect() : null;
          const labelCenter = lr ? {x:lr.left+lr.width/2,y:lr.top+lr.height/2} : {x:innerWidth*0.75,y:innerHeight*0.25};

          // Pass 1: explicit visible Refresh button/control. Do not reject it merely
          // because a wide Updated wrapper makes it appear >125 px away.
          const direct = [...document.querySelectorAll('button,[role="button"],[aria-label],[title]')]
            .filter(visible).map(el => {
              const r=el.getBoundingClientRect();
              const attrs=[el.getAttribute('aria-label'),el.getAttribute('title'),
                el.getAttribute('data-testid')].filter(Boolean).join(' ');
              const txt=textOf(el);
              const exact=/^refresh(?:\s+(?:data|levels|list))?$/i.test(txt);
              const named=/\brefresh\b/i.test(attrs);
              if ((!exact && !named) || r.width>120 || r.height>80) return null;
              const x=r.left+r.width/2, y=r.top+r.height/2;
              const d=Math.hypot(x-labelCenter.x,y-labelCenter.y);
              return {x,y,w:r.width,h:r.height,tag:el.tagName.toLowerCase(),
                label:(attrs+' '+txt).trim().slice(0,100),method:exact?'exact-refresh-text':'refresh-accessibility',score:d};
            }).filter(Boolean).sort((a,b)=>a.score-b.score);
          if (direct.length) return {ok:true,...direct[0],updated:lr?{x:lr.x,y:lr.y,w:lr.width,h:lr.height}:null};

          // Pass 2: legacy icon-adjacent detection, kept for icon-only builds.
          if (!label) return {ok:false,reason:'UPDATED_LABEL_AND_REFRESH_BUTTON_NOT_FOUND',nearby:[...document.querySelectorAll('button,[role="button"],svg,[aria-label],[title]')]
            .filter(visible).map(el=>{const r=el.getBoundingClientRect();return {tag:el.tagName.toLowerCase(),
              text:textOf(el).slice(0,60),x:Math.round(r.x),y:Math.round(r.y),w:Math.round(r.width),h:Math.round(r.height)}}).slice(0,50)};
          const pool=[...document.querySelectorAll('button,[role="button"],a,[tabindex],svg,[aria-label],[title]')];
          const candidates=[];
          const add=(raw,why,bonus=0)=>{
            if(!raw||!visible(raw)) return;
            let target=raw;
            const clickable=raw.closest&&raw.closest('button,[role="button"],[tabindex]');
            if(clickable&&visible(clickable)) target=clickable;
            const r=target.getBoundingClientRect();
            const labelText=[target.getAttribute('aria-label'),target.getAttribute('title'),target.getAttribute('data-testid'),textOf(target)].filter(Boolean).join(' ');
            if(/Updated/i.test(labelText)||r.width>95||r.height>75) return;
            const dx=r.left-lr.right, dy=Math.abs((r.top+r.height/2)-(lr.top+lr.height/2));
            if(dx < -12 || dx > 160 || dy > 42) return;
            const iconLike=!!target.querySelector?.('svg')||target.tagName.toLowerCase()==='svg'||
              !!raw.querySelector?.('svg')||/refresh|reload|sync|update/i.test(labelText);
            if(!iconLike&&r.width>54) return;
            candidates.push({x:r.left+r.width/2,y:r.top+r.height/2,w:r.width,h:r.height,
              tag:target.tagName.toLowerCase(),label:labelText.slice(0,100),method:why,score:Math.max(0,dx)+dy*2-bonus});
          };
          for(const el of pool){
            const attrs=[el.getAttribute('aria-label'),el.getAttribute('title'),el.getAttribute('data-testid')].filter(Boolean).join(' ');
            if(/refresh|reload|sync/i.test(attrs)) add(el,'icon-accessibility',100);
            else add(el,'adjacent-icon',0);
          }
          candidates.sort((a,b)=>a.score-b.score);
          if(!candidates.length) return {ok:false,reason:'NO_REFRESH_BUTTON_OR_ADJACENT_ICON',
            updated:{x:lr.x,y:lr.y,w:lr.width,h:lr.height},nearby:[...document.querySelectorAll('button,[role="button"],svg,[aria-label],[title]')]
              .filter(visible).map(el=>{const r=el.getBoundingClientRect();return {tag:el.tagName.toLowerCase(),text:textOf(el).slice(0,60),
                x:Math.round(r.x),y:Math.round(r.y),w:Math.round(r.width),h:Math.round(r.height)}})
              .filter(x=>Math.abs((x.y+x.h/2)-(lr.y+lr.height/2))<65).slice(0,40)};
          return {ok:true,...candidates[0],updated:{x:lr.x,y:lr.y,w:lr.width,h:lr.height}};
        }""")

    def _refresh_range_tab(self, range_code: str):
        """Click CoinGlass' own circular-arrow refresh beside 'Updated', never F5.

        The refresh timestamp is checked before/after. The Key Levels panel is then
        required to become stable before any values are captured.
        """
        page = self.range_pages.get(range_code)
        if page is None:
            raise RuntimeError(
                f"Chưa mở tab Liquidation cho {range_code.upper()}. "
                "Bấm OPEN LIQUIDATION (BACKGROUND) để tạo đủ ba tab."
            )
        try:
            if page.is_closed():
                raise RuntimeError("Tab trình duyệt đã bị đóng.")
        except AttributeError:
            pass
        self.page = page
        # Keep the browser tab in the background. The selected tab can be refreshed/read in
        # the background using DOM/CDP, leaving the Tk tool window in front.
        before_updated = self._read_updated_marker()
        try:
            before_section = self._extract_key_section()
        except Exception:
            before_section = ''

        target = self._find_updated_refresh_control()
        if not target or not target.get('ok'):
            # Keep lightweight JSON diagnostics only; do not retain screenshots.
            diag = LIQUIDATION_CAPTURE_DIR / 'refresh_diagnostics'
            diag.mkdir(parents=True, exist_ok=True)
            stamp = now_stamp()
            try:
                (diag / f'{range_code}_{stamp}_refresh_not_found.json').write_text(
                    json.dumps({'before_updated':before_updated,'target':target,'url':page.url},ensure_ascii=False,indent=2),
                    encoding='utf-8')
            except Exception:
                pass
            raise RuntimeError(
                "Không tìm thấy nút Refresh cạnh nhãn Updated. "
                f"Timestamp hiện tại: {before_updated or 'không đọc được'}. "
                f"Chi tiết: {target}. JSON chẩn đoán: {diag}"
            )

        responses = []
        def _on_response(response):
            try:
                req = response.request
                if req.resource_type in ('xhr','fetch'):
                    responses.append({'url':response.url[:260],'status':response.status,'type':req.resource_type})
            except Exception:
                pass
        try:
            page.on('response', _on_response)
        except Exception:
            pass
        click_at = datetime.now().astimezone().isoformat(timespec='milliseconds')
        # Trigger the located control inside the page DOM. This avoids OS-level mouse
        # activation/focus changes that could raise the Chromium window above the tool.
        click_result = page.evaluate(r"""(p) => {
          const hit = document.elementFromPoint(Number(p.x), Number(p.y));
          if (!hit) return {ok:false, reason:'NO_ELEMENT_AT_REFRESH_POINT'};
          const target = hit.closest('button,[role="button"],[tabindex],a') || hit;
          if (typeof target.click !== 'function') return {ok:false, reason:'ELEMENT_NOT_CLICKABLE'};
          target.click();
          return {ok:true, tag:target.tagName.toLowerCase(), text:(target.innerText||target.textContent||'').trim().slice(0,80)};
        }""", {"x": target['x'], "y": target['y']})
        if not click_result or not click_result.get('ok'):
            raise RuntimeError(f"Không kích hoạt được nút Refresh trong nền: {click_result}")

        # CoinGlass in-panel Refresh is asynchronous. User-requested fixed wait:
        # wait exactly 2 seconds after click, then let the existing stable-panel
        # checker validate that Key Liquidation Levels rows are ready.
        page.wait_for_timeout(2000)
        after_updated = self._read_updated_marker()
        try:
            after_section = self._extract_key_section()
        except Exception:
            after_section = ''
        signal = bool(
            (after_updated and before_updated and after_updated != before_updated) or
            (after_section and before_section and self._normalize_text(after_section) != self._normalize_text(before_section)) or
            responses
        )

        try:
            page.remove_listener('response', _on_response)
        except Exception:
            pass

        self._set_window_marker(f"{LIQUIDATION_WINDOW_MARKER}_{range_code.upper()}")
        refresh_info = {
            'method':'CoinGlass in-panel refresh button (background DOM click)',
            'clicked':True,
            'click_result': click_result,
            'click_at_local':click_at,
            'control':{k:target.get(k) for k in ('x','y','w','h','tag','label','method')},
            'updated_before':before_updated,
            'updated_after':after_updated,
            'timestamp_changed':bool(before_updated and after_updated and before_updated != after_updated),
            'data_changed':bool(before_section and after_section and self._normalize_text(before_section) != self._normalize_text(after_section)),
            'xhr_fetch_responses':responses[-12:],
            'refresh_signal_seen':bool(signal),
        }
        # Do not fail merely because the visible clock has minute precision. The caller
        # performs the stable Key Levels validation next and records verification status.
        return refresh_info



class MovableOverlay(tk.Toplevel):
    """Transparent crop frame. Drag its edges to move; resize only with the tiny bottom-right grip.

    The confirmation button is a separate top-level window outside the crop rectangle. This
    avoids click-through / transparent-color hit-testing issues on Windows.
    """
    def __init__(self, master, app, x=260, y=180, width=560, height=112):
        super().__init__(master)
        self.app = app
        self.width = max(MIN_OVERLAY_WIDTH, int(width))
        self.height = max(MIN_OVERLAY_HEIGHT, int(height))
        self.x = int(x)
        self.y = int(y)
        self.drag_start = None
        self.mode = None
        self.moved = False
        self._confirming = False
        self._setup_window()
        self._draw()
        self.bind("<Escape>", lambda _e: self.app.close_overlay())

    def _setup_window(self):
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        try:
            self.configure(bg=KEY_COLOR)
            self.attributes("-transparentcolor", KEY_COLOR)
        except Exception:
            try:
                self.attributes("-alpha", 0.32)
            except Exception:
                pass
        self.geometry(f"{self.width}x{self.height}+{self.x}+{self.y}")
        self.canvas = tk.Canvas(self, bg=KEY_COLOR, highlightthickness=0, bd=0, cursor="fleur")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._motion)
        self.canvas.bind("<ButtonRelease-1>", self._release)

        # The ✓ lives in a separate native top-level OUTSIDE the crop rectangle.
        # It is independent from the transparent overlay canvas, so it remains clickable.
        self.confirm_window = tk.Toplevel(self.app.root)
        self.confirm_window.overrideredirect(True)
        self.confirm_window.attributes("-topmost", True)
        self.confirm_window.configure(bg="#167447")
        self.confirm_button = tk.Button(
            self.confirm_window, text="✓", command=self._confirm,
            font=("Segoe UI", 11, "bold"), fg="white", bg="#167447",
            activeforeground="white", activebackground="#1b9158",
            relief="flat", bd=0, takefocus=True, cursor="hand2",
        )
        self.confirm_button.pack(fill="both", expand=True)
        self.confirm_window.geometry("28x26+0+0")
        self._position_confirm_button()

    def _position_confirm_button(self):
        if not hasattr(self, "confirm_window") or not self.confirm_window.winfo_exists():
            return
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        bw, bh = 28, 26
        # Above the upper-right corner; below if the overlay is already at the top edge.
        px = max(0, min(sw - bw, self.x + self.width - bw))
        py = self.y - bh - 4
        if py < 0:
            py = min(sh - bh, self.y + self.height + 4)
        self.confirm_window.geometry(f"{bw}x{bh}+{px}+{py}")
        try:
            self.confirm_window.attributes("-topmost", True)
            self.confirm_window.lift()
        except Exception:
            pass

    def _draw(self):
        self.canvas.delete("all")
        # A slim, visible 5px frame: grab any edge to move the rectangle.
        self.canvas.create_rectangle(
            3, 3, max(4, self.width - 3), max(4, self.height - 3),
            outline="#33d17a", width=5,
        )
        # The only resize affordance is a tiny square at bottom-right.
        gs = RESIZE_GRIP
        self.canvas.create_rectangle(
            self.width - gs - 1, self.height - gs - 1,
            self.width - 1, self.height - 1,
            fill="#33d17a", outline="white", width=1,
        )
        self._position_confirm_button()

    def _confirm(self):
        if self._confirming:
            return
        self._confirming = True
        self.confirm_button.configure(state="disabled")
        self.app.status.set("Đang lưu tọa độ vùng đã chọn…")
        try:
            # Invoke immediately from the native button command. This avoids the
            # transparent Toplevel's idle/focus edge case on some Windows builds.
            self.app.confirm_overlay(self.get_capture_box())
        except Exception as exc:
            self._confirming = False
            self.reset_confirm_button()
            self.app.status.set(f"Không lưu được tọa độ: {type(exc).__name__}: {exc}")

    def refresh_title(self):
        self._draw()

    def reset_confirm_button(self):
        self._confirming = False
        if self.winfo_exists() and self.confirm_window.winfo_exists():
            self.confirm_button.configure(state="normal")
            self._position_confirm_button()

    def withdraw(self):
        try:
            if hasattr(self, "confirm_window") and self.confirm_window.winfo_exists():
                self.confirm_window.withdraw()
        except Exception:
            pass
        super().withdraw()

    def deiconify(self):
        super().deiconify()
        if hasattr(self, "confirm_window") and self.confirm_window.winfo_exists():
            self.confirm_window.deiconify()
            self._position_confirm_button()

    def destroy(self):
        try:
            if hasattr(self, "confirm_window") and self.confirm_window.winfo_exists():
                self.confirm_window.destroy()
        except Exception:
            pass
        super().destroy()

    def _press(self, event):
        self.drag_start = (event.x_root, event.y_root, self.x, self.y, self.width, self.height)
        self.moved = False
        # Only the small bottom-right square resizes. Every other edge moves the frame.
        if event.x >= self.width - RESIZE_HANDLE_SIZE and event.y >= self.height - RESIZE_HANDLE_SIZE:
            self.mode = "resize"
        else:
            self.mode = "move"

    def _motion(self, event):
        if not self.drag_start:
            return
        sx, sy, ox, oy, ow, oh = self.drag_start
        dx, dy = event.x_root - sx, event.y_root - sy
        if abs(dx) + abs(dy) > 2:
            self.moved = True
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        if self.mode == "resize":
            self.width = max(MIN_OVERLAY_WIDTH, min(sw - ox, ow + dx))
            self.height = max(MIN_OVERLAY_HEIGHT, min(sh - oy, oh + dy))
        else:
            self.x = max(0, min(sw - self.width, ox + dx))
            self.y = max(0, min(sh - self.height, oy + dy))
        self.geometry(f"{self.width}x{self.height}+{self.x}+{self.y}")
        self._draw()

    def _release(self, _event):
        self.drag_start = None
        self.mode = None

    def get_capture_box(self):
        # Exclude the 5px frame from the screen crop.
        return {
            "x": int(self.x + 5),
            "y": int(self.y + 5),
            "w": int(max(1, self.width - 10)),
            "h": int(max(1, self.height - 10)),
        }



class LiquidationRegionOverlay(MovableOverlay):
    """One large ROI selector for the entire Key Liquidation Levels panel."""
    def __init__(self, master, app, x=220, y=150, width=760, height=420):
        super().__init__(master, app, x=x, y=y, width=width, height=height)
        self.bind("<Escape>", lambda _e: self.app.close_liquidation_region_overlay())

    def _confirm(self):
        if self._confirming:
            return
        self._confirming = True
        self.confirm_button.configure(state="disabled")
        self.app.status.set("Đang lưu vùng Key Liquidation Levels…")
        try:
            self.app.confirm_liquidation_region(self.get_capture_box())
        except Exception as exc:
            self._confirming = False
            self.reset_confirm_button()
            self.app.status.set(f"Không lưu được vùng Key Levels: {type(exc).__name__}: {exc}")


class IndicatorTable(ttk.Frame):
    """Scrollable indicator table with ROI thumbnails and PASS/CHECK quality column."""
    def __init__(self, master, column_widths=(210, 110, 320, 75, 85), row_height=38, **kwargs):
        super().__init__(master, **kwargs)
        self.column_widths = tuple(column_widths)
        self.row_height = int(row_height)
        self._items = {}
        self._selection = None
        self._focused = None
        self._callbacks = []
        self._tag_colors = {"MAPPED": "#168047", "PENDING": "#9a6500"}
        self._images = {}
        self._headers = ("METRIC", "SOURCE", "METRIC VALUE (BINANCE)", "CHECK", "TIMEFRAME")

        self.header = tk.Frame(self, bg="#e9edf2", highlightbackground="#cbd2da", highlightthickness=1)
        self.header.pack(side="top", fill="x")
        for index, (title, width) in enumerate(zip(self._headers, self.column_widths)):
            # Header and data rows share the same widths; only OCR VALUE expands.
            self.header.grid_columnconfigure(index, minsize=width, weight=1 if index == 2 else 0)
            label = tk.Label(self.header, text=title, bg="#e9edf2", fg="#273444",
                             font=("Segoe UI", 8, "bold"), anchor="center", padx=3, pady=3)
            label.grid(row=0, column=index, sticky="nsew")
            if index:
                tk.Frame(self.header, bg="#d5dbe2", width=1).grid(row=0, column=index, sticky="nsw")

        body = ttk.Frame(self)
        body.pack(side="top", fill="both", expand=True)
        self.canvas = tk.Canvas(body, highlightthickness=0, background="#ffffff")
        self.scrollbar = ttk.Scrollbar(body, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.scrollbar.pack(side="right", fill="y")
        # The header is above the canvas, while the body has a vertical scrollbar.
        # Reserve exactly the scrollbar's requested width on the header's right so
        # both header and data rows share the same usable viewport width.
        self.header.pack_configure(padx=(0, self.scrollbar.winfo_reqwidth()))
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg="#ffffff")
        # The row frames disable geometry propagation, so the parent grid must
        # explicitly allocate column 0 or every row remains at Tk's 1px default.
        self.inner.grid_columnconfigure(0, minsize=sum(self.column_widths), weight=1)
        self.window_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", self._update_scrollregion)
        self.canvas.bind("<Configure>", self._resize_inner)
        self.canvas.bind_all("<MouseWheel>", self._mousewheel, add="+")

    def _update_scrollregion(self, _event=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _resize_inner(self, event):
        target_width = max(int(event.width), sum(self.column_widths))
        self.canvas.itemconfigure(self.window_id, width=target_width)
        self.inner.grid_columnconfigure(0, minsize=sum(self.column_widths), weight=1)
        # Rows use grid_propagate(False), therefore update their explicit width
        # whenever the viewport changes; otherwise they can collapse to 1 pixel.
        for item in self._items.values():
            item["frame"].configure(width=target_width)

    def _mousewheel(self, event):
        try:
            if self.winfo_exists() and self.canvas.winfo_ismapped():
                self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        except Exception:
            pass

    def bind(self, sequence=None, func=None, add=None):
        # Preserve the small selection API used by App; cell clicks notify once.
        if sequence in ("<<TreeviewSelect>>", "<ButtonRelease-1>") and func:
            if func not in self._callbacks:
                self._callbacks.append(func)
            return "indicator-table-select"
        return super().bind(sequence, func, add)

    def _notify_selection(self):
        for callback in self._callbacks:
            try:
                callback(None)
            except Exception:
                pass

    def _apply_row_style(self, iid):
        item = self._items.get(iid)
        if not item:
            return
        selected = iid == self._selection
        bg = "#d7eaff" if selected else "#ffffff"
        item["frame"].configure(bg=bg)
        for widget in item["cells"]:
            widget.configure(bg=bg)
        item["indicator"].configure(fg=("#168047" if "MAPPED" in item["tags"] else "#9a6500") if not selected else "#17324d")
        check_status = item.get("check_status")
        item["check"].configure(fg=("#168047" if check_status == "PASS" else ("#b42318" if check_status == "CHECK" else "#7b8794")))

    def insert(self, parent="", index="end", iid=None, text="", image=None, values=(), tags=(), source="—"):
        iid = str(iid or f"row_{len(self._items)}")
        values = tuple(values) + ("", "", "", "")
        values = values[:4]
        name, value, check_status, timeframe = (str(values[0]), str(values[1]), str(values[2]), str(values[3]))
        # The image is a separate visual cell; the public values tuple remains
        # (indicator, OCR value, timeframe) to keep the App refresh path simple.
        row_index = len(self._items)
        initial_width = max(self.canvas.winfo_width(), sum(self.column_widths))
        frame = tk.Frame(self.inner, bg="#ffffff", width=initial_width, height=self.row_height,
                         highlightbackground="#d8dee6", highlightthickness=1)
        frame.grid(row=row_index, column=0, sticky="ew")
        frame.grid_propagate(False)
        for column, width in enumerate(self.column_widths):
            frame.grid_columnconfigure(column, minsize=width, weight=1 if column == 2 else 0)

        indicator = tk.Label(frame, text=name, bg="#ffffff", fg="#9a6500",
                             font=("Segoe UI", 8), anchor="w", justify="left",
                             wraplength=self.column_widths[0] - 12, padx=5, pady=1)
        indicator.grid(row=0, column=0, sticky="nsew")
        image_cell = tk.Label(frame, image=image, text="" if image else str(source or "—"),
                              bg="#ffffff", fg="#7b8794", font=("Segoe UI", 7),
                              anchor="center", justify="center", compound="center")
        image_cell.grid(row=0, column=1, sticky="nsew", padx=2, pady=1)
        ocr_cell = tk.Label(frame, text=value, bg="#ffffff", fg="#273444",
                            font=("Segoe UI", 8), anchor="w", justify="left",
                            wraplength=max(180, self.column_widths[2] - 10), padx=5, pady=1)
        ocr_cell.grid(row=0, column=2, sticky="nsew")
        check_color = "#168047" if check_status == "PASS" else ("#b42318" if check_status == "CHECK" else "#7b8794")
        check_cell = tk.Label(frame, text=check_status or "—", bg="#ffffff", fg=check_color,
                              font=("Segoe UI", 8, "bold"), anchor="center")
        check_cell.grid(row=0, column=3, sticky="nsew")
        tf_cell = tk.Label(frame, text=timeframe, bg="#ffffff", fg="#273444",
                           font=("Segoe UI", 8), anchor="center")
        tf_cell.grid(row=0, column=4, sticky="nsew")
        cells = (indicator, image_cell, ocr_cell, check_cell, tf_cell)
        self._items[iid] = {"frame": frame, "cells": cells, "indicator": indicator,
                            "check": check_cell, "check_status": check_status,
                            "tags": tuple(tags), "image": image}
        if image:
            self._images[iid] = image
        for widget in (frame,) + cells:
            widget.bind("<ButtonRelease-1>", lambda _event, key=iid: self._clicked(key))
        self._apply_row_style(iid)
        return iid

    def _clicked(self, iid):
        self.selection_set(iid)
        self.focus(iid)
        self._notify_selection()

    def delete(self, *items):
        for iid in items:
            item = self._items.pop(str(iid), None)
            if item:
                item["frame"].destroy()
            self._images.pop(str(iid), None)
        self._regrid()
        if self._selection not in self._items:
            self._selection = None

    def _regrid(self):
        for row_index, item in enumerate(self._items.values()):
            item["frame"].grid_configure(row=row_index)
        self.inner.update_idletasks()
        self._update_scrollregion()

    def get_children(self):
        return tuple(self._items.keys())

    def exists(self, iid):
        return str(iid) in self._items

    def selection_set(self, iid):
        iid = str(iid)
        if iid not in self._items:
            return
        previous = self._selection
        self._selection = iid
        if previous in self._items:
            self._apply_row_style(previous)
        self._apply_row_style(iid)

    def selection(self):
        return (self._selection,) if self._selection in self._items else ()

    def focus(self, iid=None):
        if iid is None:
            return self._focused or ""
        if str(iid) in self._items:
            self._focused = str(iid)

    def see(self, iid):
        item = self._items.get(str(iid))
        if not item:
            return
        self.update_idletasks()
        y = item["frame"].winfo_y()
        total = max(1, self.inner.winfo_height())
        self.canvas.yview_moveto(max(0.0, min(1.0, y / total)))

    def tag_configure(self, tag, **kwargs):
        if "foreground" in kwargs:
            self._tag_colors[str(tag)] = kwargs["foreground"]


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(APP_NAME)
        # Fit common laptop/desktop screens so the last Timeframe column is not
        # pushed beyond the visible right edge on 1280px-wide displays.
        screen_w = int(self.root.winfo_screenwidth())
        screen_h = int(self.root.winfo_screenheight())
        window_w = min(1500, max(1000, screen_w - 20))
        window_h = min(1000, max(640, screen_h - 20))
        self.root.geometry(f"{window_w}x{window_h}")
        self.root.minsize(min(1080, max(920, screen_w - 20)), min(640, max(600, screen_h - 20)))
        # Maximize on Windows so the full indicator list is visible by default.
        try:
            self.root.state("zoomed")
        except Exception:
            pass
        # Adaptive compact height: target all active metric rows within the app viewport.
        self.table_row_height = max(30, min(42, int((screen_h - 265) / max(1, len(DEFAULT_INDICATORS)))))
        self.events: queue.Queue = queue.Queue()
        self.browser: BrowserWorker | None = None
        self.liquidation_browser: LiquidationWorker | None = None
        self.liquidation_results = {code: None for _label, code in LIQUIDATION_RANGES}
        self.liquidation_results_window = None
        self.liquidation_result_trees = {}
        self.liquidation_result_status = None  # No persistent bottom Test Result panel.
        self.key_levels_test_window = None
        self.key_levels_test_image_refs = {}
        self.liquidation_region_overlay = None
        self.key_levels_region = self._load_key_levels_region()
        self.overlay: MovableOverlay | None = None
        self._mapping_target_id: str | None = None
        self.config_load_error: str | None = None
        self.session_dir: Path | None = None
        self.analysis_last_report = None
        self.analysis_report_paths = {}
        try:
            self._github_token = load_github_token()
        except Exception:
            self._github_token = None
        try:
            self._binance_api_key = load_github_token_from_file(path=BINANCE_API_KEY_FILE)
        except Exception:
            self._binance_api_key = None
        self._github_upload_active = False
        self.auto_interval_minutes = self._load_auto_interval_minutes()
        self.auto_interval_var = tk.StringVar(value=str(self.auto_interval_minutes))
        self.auto_upload_report_var = tk.BooleanVar(value=self._load_auto_upload_report_setting())
        self.auto_status_var = tk.StringVar(value="AUTO: TẮT")
        self._auto_enabled = False
        self._auto_after_id = None
        self._analysis_run_active = False
        self._capture_both_active = False
        self._capture_both_indicators_done = False
        self._capture_both_liquidation_done = False
        self._capture_both_errors = []
        self._capture_both_warnings = []
        self._capture_both_liquidation_success_count = None
        self.indicators = self._load_config()
        self.selected_id: str | None = None
        self.pending_capture: list[str] = []
        self.capture_mode = None
        self.ocr_engine = None
        # Reuse worker threads and their thread-local RapidOCR models across ANALYZE runs.
        self._indicator_ocr_executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="IndicatorOCR")
        self._indicator_ocr_shutdown = False
        self.screen_size = [root.winfo_screenwidth(), root.winfo_screenheight()]
        if getattr(self, "_retired_mapping_migrated", False):
            try:
                self._save_config()  # Writes only the 16 active rows after the retired row is backed up.
            except Exception as migration_exc:
                self.config_load_error = f"Migration config chưa ghi lại được: {type(migration_exc).__name__}: {migration_exc}"
        self.preview_refs = {}
        self._closing = False
        self._startup_auto_open = True
        self._auto_liquidation_scheduled = False
        mapped_count = sum(1 for row in self.indicators if row.get("mapped") and row.get("box"))
        btc_row = next((row for row in self.indicators if row.get("id") == "btc_price"), None)
        btc_state = "đã khôi phục tọa độ" if btc_row and btc_row.get("mapped") and btc_row.get("box") else "chưa gán tọa độ"
        startup_note = (f" · lỗi đọc config: {self.config_load_error}" if self.config_load_error else "")
        backup_warning = (f" · CẢNH BÁO sao lưu mapping cũ: {self._retired_mapping_backup_warning}"
                          if getattr(self, "_retired_mapping_backup_warning", None) else "")
        migration_note = " · đã sao lưu mapping indicator cũ không còn dùng" if getattr(self, "_retired_mapping_migrated", False) else ""
        self.status = tk.StringVar(value=f"Binance 1.0 · {EXPECTED_INDICATOR_COUNT} metric API · CoinGlass Heatmap · API Key: {'SET' if self._binance_api_key else 'NOT SET'}{startup_note}")
        # Start with clean captures/reports from the previous app session.
        # Mappings, ROI files, browser profiles, app settings and trade-entry history are retained.
        self.previous_session_items_removed = cleanup_previous_session_data(
            CAPTURE_DIR, LIQUIDATION_CAPTURE_DIR, ANALYSIS_REPORT_DIR
        )
        self._reset_previous_session_readings()
        self.status.set(self.status.get() + f" · đã dọn {self.previous_session_items_removed} mục captures/reports phiên trước")
        self._build_ui()
        self._refresh_table()
        self._load_latest_liquidation_results()
        self.root.after(150, self._poll_events)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        # This variant opens only the CoinGlass Heatmap browser; it never starts the CoinGlass Chart.
        self.root.after(600, self._startup_open_liquidation)

    def _binance_api_key_button_text(self):
        return "BINANCE API KEY · " + ("SET" if getattr(self, "_binance_api_key", None) else "NOT SET")

    def configure_binance_api_key(self):
        value = simpledialog.askstring(
            "BINANCE API KEY",
            "Nhập Binance API Key (không cần Secret).\n"
            "Chỉ bật quyền đọc market data / futures market data. Không bật Trading hoặc Withdrawal.",
            parent=self.root, show="*",
        )
        if value is None:
            return
        value = str(value).strip()
        try:
            if value:
                save_github_token_to_file(value, path=BINANCE_API_KEY_FILE)
                self._binance_api_key = value
                message = "Đã lưu Binance API Key bằng Windows DPAPI cho tài khoản Windows hiện tại."
            else:
                delete_github_token_file(path=BINANCE_API_KEY_FILE)
                self._binance_api_key = None
                message = "Đã xóa Binance API Key đã lưu."
            if hasattr(self, "binance_api_key_btn"):
                self.binance_api_key_btn.configure(text=self._binance_api_key_button_text())
            self.status.set(message)
        except Exception as exc:
            self.status.set("Không lưu được Binance API Key: " + str(exc))
            messagebox.showerror("BINANCE API KEY", str(exc))

    def show_binance_source_info(self):
        messagebox.showinfo(
            "BINANCE 1.0 · DATA SOURCES",
            "BINANCE SPOT: Spot CVD/Flow 15m, 1h, 4h và Spot Taker Delta 15m.\n"
            "BINANCE USD-M FUTURES: Futures CVD/Flow 15m, 1h; Futures Taker Delta 15m; OI/OI Delta; Funding; Top Trader; BTC Price và OHLC.\n"
            "COINGLASS: chỉ capture Key Liquidation Levels / Heatmap 24H, 3D, 7D.\n\n"
            "CVD ở đây là period-flow proxy từ nến 1m đóng, không phải anchored cumulative CVD của CoinGlass.\n"
            "Top Trader cần API Key; thiếu key hoặc metric lỗi sẽ khóa ANALYZE."
        )

    def _load_auto_interval_minutes(self):
        try:
            payload = json.loads(APP_SETTINGS_FILE.read_text(encoding="utf-8"))
            value = int(payload.get("auto_interval_minutes", DEFAULT_AUTO_INTERVAL_MINUTES))
            return max(MIN_AUTO_INTERVAL_MINUTES, min(MAX_AUTO_INTERVAL_MINUTES, value))
        except Exception:
            return DEFAULT_AUTO_INTERVAL_MINUTES

    def _load_auto_upload_report_setting(self):
        try:
            payload = json.loads(APP_SETTINGS_FILE.read_text(encoding="utf-8"))
            return bool(payload.get("auto_upload_report", False)) if isinstance(payload, dict) else False
        except Exception:
            return False

    def _save_app_settings(self, **updates):
        """Merge one setting without dropping unrelated local preferences."""
        payload = {}
        try:
            loaded = json.loads(APP_SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                payload.update(loaded)
        except Exception:
            pass
        payload.update(updates)
        payload["updated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        APP_SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        temp_path = APP_SETTINGS_FILE.with_name(APP_SETTINGS_FILE.name + ".tmp")
        temp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp_path, APP_SETTINGS_FILE)
        return True

    def _save_auto_upload_report_setting(self):
        enabled = bool(self.auto_upload_report_var.get())
        try:
            self._save_app_settings(auto_upload_report=enabled)
        except Exception as exc:
            self.status.set(f"Không lưu được cài đặt Auto Upload: {type(exc).__name__}: {exc}")
            return False
        self.status.set("AUTO UPLOAD REPORT · " + ("BẬT · sẽ upload Summary + Full Analysis sau mỗi lần ANALYZE." if enabled
                                                   else "TẮT · chỉ upload thủ công."))
        return True

    def _save_auto_interval_minutes(self, event=None):
        try:
            value = int(str(self.auto_interval_var.get()).strip())
            if not MIN_AUTO_INTERVAL_MINUTES <= value <= MAX_AUTO_INTERVAL_MINUTES:
                raise ValueError
        except (TypeError, ValueError):
            messagebox.showwarning("AUTO ANALYZE", f"Chu kỳ phải là số phút từ {MIN_AUTO_INTERVAL_MINUTES} đến {MAX_AUTO_INTERVAL_MINUTES}.")
            self.auto_interval_var.set(str(self.auto_interval_minutes))
            return False
        self.auto_interval_minutes = value
        try:
            self._save_app_settings(auto_interval_minutes=value)
        except Exception as exc:
            self.status.set(f"Không lưu được chu kỳ Auto: {type(exc).__name__}: {exc}")
            return False
        if self._auto_enabled and self._auto_after_id is not None:
            self._schedule_auto_next_cycle()
        return True

    def _reset_previous_session_readings(self):
        """Clear stale OCR values and image references after previous-session folders are purged."""
        for row in self.indicators:
            row.update({
                "preview_path": None, "last_test_path": None, "last_viewport_path": None,
                "last_test_value": None, "last_test_at": None, "preview_captured_at": None,
                "indicator_value": "Chưa TEST",
            })
        try:
            self._save_config()
        except Exception as exc:
            self.config_load_error = f"Không lưu được trạng thái clean session: {type(exc).__name__}: {exc}"

    def _load_key_levels_region(self):
        try:
            data = json.loads(KEY_LEVELS_REGION_FILE.read_text("utf-8"))
            return data if isinstance(data, dict) and data.get("box") else None
        except Exception:
            return None

    def _save_key_levels_region(self):
        payload = self.key_levels_region or {}
        KEY_LEVELS_REGION_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def _load_config(self):
        defaults = [dict(x, mapped=False, box=None, scroll_state=None,
                         indicator_value="Chưa TEST", last_test_path=None, last_test_value=None)
                    for x in DEFAULT_INDICATORS]
        try:
            data = json.loads(CONFIG_FILE.read_text("utf-8"))
            saved_rows = data.get("indicators", [])
            self._retired_mapping_migrated = False
            try:
                self._retired_mapping_migrated = backup_retired_indicator_mappings(saved_rows)
            except Exception as backup_exc:
                self._retired_mapping_backup_warning = f"Không sao lưu được mapping Depth 4H: {type(backup_exc).__name__}: {backup_exc}"
            saved = {x.get("id"): x for x in saved_rows}
            # Reuse only mappings whose indicator identity remains equivalent.
            # Generic/ambiguous legacy rows (e.g. one combined Taker Delta) are intentionally reset.
            aliases = {
                "btc_price": "btc_price",
                "futures_cvd_15m": "futures_cvd_15m",
                "spot_cvd_15m": "spot_cvd_15m",
                "futures_cvd_1h": "futures_cvd_1h",
                "spot_cvd_1h": "spot_cvd_1h",
                "top_trader_1h": "top_trader_1h",
                "open_interest_4h": "open_interest_4h",
                "funding_4h": "funding_4h",
            }
            copy_fields = ("mapped", "box", "scroll_state", "preview_path", "screen_size",
                           "confirmed_at", "preview_captured_at", "indicator_value",
                           "last_test_path", "last_test_value", "last_test_at")
            for row in defaults:
                source_id = aliases.get(row["id"], row["id"])
                old = saved.get(source_id) if source_id else None

                # BTC Price is a global/live row. Older builds deliberately skipped
                # its mapping during migration, which made the saved box disappear
                # every time the app restarted. Restore it by stable ID first, then
                # by its explicit identity for older config files.
                if row["id"] == "btc_price" and not old:
                    old = next((candidate for candidate in saved.values()
                                if str(candidate.get("name", "")).strip().casefold() == "btc price"
                                and str(candidate.get("tf", "LIVE")).strip().casefold() == "live"), None)

                if old:
                    row.update({k: old.get(k, row.get(k)) for k in copy_fields})
                    # A mapping is only valid when its rectangle is present and sane.
                    box = row.get("box")
                    if row.get("mapped") and not (
                        isinstance(box, dict) and all(k in box for k in ("x", "y", "w", "h"))
                        and all(isinstance(box[k], (int, float)) for k in ("x", "y", "w", "h"))
                        and box["w"] > 0 and box["h"] > 0
                    ):
                        row["mapped"] = False
                        row["box"] = None
            return defaults
        except Exception as exc:
            self.config_load_error = f"{type(exc).__name__}: {exc}"
            return defaults

    def _save_config(self):
        """Atomically save mappings and verify the just-written file can be read back."""
        payload = {
            "version": "2.28.1",
            "expected_indicator_count": EXPECTED_INDICATOR_COUNT,
            "screen_size": self.screen_size,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "indicators": self.indicators,
        }
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        temp_file = CONFIG_FILE.with_name(CONFIG_FILE.name + ".tmp")
        encoded = json.dumps(payload, ensure_ascii=False, indent=2)
        with temp_file.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_file, CONFIG_FILE)
        # Verify the persisted row data, rather than assuming write success.
        check = json.loads(CONFIG_FILE.read_text("utf-8"))
        saved = {row.get("id"): row for row in check.get("indicators", [])}
        for row in self.indicators:
            if row.get("mapped") and row.get("box"):
                persisted = saved.get(row.get("id"))
                if not persisted or not persisted.get("mapped") or persisted.get("box") != row.get("box"):
                    raise IOError(f"Read-back mapping mismatch for {row.get('id')}")
        return str(CONFIG_FILE)

    def _build_ui(self):
        top = ttk.Frame(self.root, padding=(6, 4))
        top.pack(fill="x")
        ttk.Label(top, text=APP_NAME, font=("Segoe UI", 13, "bold")).pack(side="left")
        self.binance_api_key_btn = ttk.Button(top, text=self._binance_api_key_button_text(), command=self.configure_binance_api_key)
        self.binance_api_key_btn.pack(side="right", padx=3)
        self.liquidation_toggle_btn = ttk.Button(top, text="OPEN COINGLASS HEATMAP", command=self.open_liquidation_browser)
        self.liquidation_toggle_btn.pack(side="right", padx=3)

        helpbox = ttk.Frame(self.root, padding=(8, 0))
        helpbox.pack(fill="x", padx=6, pady=(0, 2))
        ttk.Label(helpbox, text=f"{EXPECTED_INDICATOR_COUNT} Binance metrics via REST API + CoinGlass Heatmap 24H/3D/7D · không cần map ROI metric.",
                  foreground="#315b85", font=("Segoe UI", 8)).pack(anchor="w")

        body = ttk.Frame(self.root, padding=(6, 3))
        body.pack(fill="both", expand=True)
        self.main_notebook = ttk.Notebook(body)
        self.main_notebook.pack(fill="both", expand=True)

        indicator_page = ttk.Frame(self.main_notebook, padding=3)
        self.indicator_page = indicator_page
        self.main_notebook.add(indicator_page, text="BINANCE METRICS")
        indicator_actions = ttk.Frame(indicator_page, padding=(2, 2))
        indicator_actions.pack(fill="x", pady=(0, 4))
        self.overlay_toggle_btn = ttk.Button(indicator_actions, text="CONFIGURE API KEY", command=self.configure_binance_api_key)
        self.overlay_toggle_btn.pack(side="left", padx=(0, 5))
        self.test_selected_btn = ttk.Button(indicator_actions, text="REFRESH METRICS + HEATMAP", command=self.capture_both_and_analyze)
        self.test_selected_btn.pack(side="left", padx=5)
        self.test_all_mapped_btn = ttk.Button(indicator_actions, text="DATA SOURCE INFO", command=self.show_binance_source_info)
        self.test_all_mapped_btn.pack(side="left", padx=5)
        ttk.Label(indicator_actions, text="Metric: Binance API · Heatmap/Key Levels: CoinGlass · CHECK khóa phân tích nếu thiếu hoặc quá hạn.",
                  foreground="#5b6570").pack(side="left", padx=12)
        left = ttk.LabelFrame(indicator_page, text=f"BTC INDICATORS · {EXPECTED_INDICATOR_COUNT} ROWS", padding=3)
        left.pack(fill="both", expand=True)
        self.tree = IndicatorTable(left, column_widths=(210, 110, 320, 75, 85), row_height=self.table_row_height)
        self.tree.pack(fill="both", expand=True, side="top")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<ButtonRelease-1>", self._on_select)

        # The indicator table itself contains the screenshot preview column.
        # Keep ImageTk references alive for the lifetime of each rendered row.
        self.result_image_ref = {}
        self.audit = None

        levels_page = ttk.Frame(self.main_notebook, padding=6)
        self.key_levels_page = levels_page
        self.main_notebook.add(levels_page, text="KEY LIQUIDATION LEVELS")
        levels_actions = ttk.Frame(levels_page)
        levels_actions.pack(fill="x", pady=(0, 5))
        ttk.Label(
            levels_actions,
            text="DOM ONLY · Refresh + đọc trực tiếp Key Liquidation Levels · Không cần MAP, screenshot hoặc OCR.",
            foreground="#315b85",
        ).pack(side="left", padx=(2, 4))
        self.key_levels_region_status = tk.StringVar(
            value="Nguồn: CoinGlass Key Liquidation Levels DOM · kiểm tra đủ SHORT/LONG, Price, Value và Distance."
        )
        ttk.Label(levels_page, textvariable=self.key_levels_region_status, foreground="#315b85").pack(anchor="w", pady=(0, 5))
        self.key_levels_notebook = ttk.Notebook(levels_page)
        self.key_levels_notebook.pack(fill="both", expand=True)
        self.liquidation_result_trees = {}
        self.key_levels_preview_labels = {}
        self.key_levels_preview_info = {}
        self.key_levels_preview_refs = {}
        self.key_levels_preview_paths = {}
        self.key_levels_full_image_buttons = {}
        for range_label, range_code in LIQUIDATION_RANGES:
            frame = ttk.Frame(self.key_levels_notebook, padding=5)
            self.key_levels_notebook.add(frame, text=range_code.upper())
            frame.columnconfigure(0, weight=1)
            frame.rowconfigure(0, weight=1)
            table_card = ttk.LabelFrame(frame, text=f"KEY LIQUIDATION LEVELS · {range_code.upper()}", padding=4)
            table_card.grid(row=0, column=0, sticky="nsew")
            table_card.rowconfigure(0, weight=1)
            table_card.columnconfigure(0, weight=1)
            columns = ("side", "price", "value", "distance", "coordinate")
            tree = ttk.Treeview(table_card, columns=columns, show="headings", height=14)
            tree.heading("side", text="SIDE")
            tree.heading("price", text="PRICE")
            tree.heading("value", text="LIQUIDATION VALUE")
            tree.heading("distance", text="DISTANCE")
            tree.heading("coordinate", text="DOM VALIDATION")
            tree.column("side", width=100, anchor="center")
            tree.column("price", width=145, anchor="e")
            tree.column("value", width=180, anchor="e")
            tree.column("distance", width=130, anchor="e")
            tree.column("coordinate", width=120, anchor="center")
            tree.tag_configure("SHORT", foreground="#c23b52")
            tree.tag_configure("LONG", foreground="#16804a")
            tree.grid(row=0, column=0, sticky="nsew")
            self.liquidation_result_trees[range_code] = tree
        # BTC Analysis page: deterministic local rules, no remote model/API.
        analysis_page = ttk.Frame(self.main_notebook, padding=6)
        self.analysis_page = analysis_page
        self.main_notebook.add(analysis_page, text="BTC ANALYSIS")
        analysis_top = ttk.Frame(analysis_page)
        analysis_top.pack(fill="x", pady=(0, 5))
        self.analysis_button = ttk.Button(analysis_top, text="ANALYZE", command=self.capture_both_and_analyze)
        self.analysis_button.pack(side="left", padx=(0, 6))
        self.clear_data_button = ttk.Button(analysis_top, text="CLEAR DATA", command=self.clear_analysis_data)
        self.clear_data_button.pack(side="left", padx=(0, 6))
        self.copy_summary_button = ttk.Button(analysis_top, text="COPY SUMMARY", command=self.copy_analysis_summary)
        self.copy_summary_button.pack(side="left", padx=(0, 6))
        self.copy_report_button = ttk.Button(analysis_top, text="COPY FULL REPORT", command=self.copy_analysis_report)
        self.copy_report_button.pack(side="left", padx=(0, 5))
        self.upload_report_button = ttk.Button(
            analysis_top, text="UPLOAD REPORT", command=self.upload_analysis_report_to_github, state="disabled"
        )
        self.upload_report_button.pack(side="left", padx=(0, 5))
        self.auto_upload_report_check = ttk.Checkbutton(
            analysis_top, text="TỰ UPLOAD SAU ANALYZE",
            variable=self.auto_upload_report_var,
            command=self._save_auto_upload_report_setting,
        )
        self.auto_upload_report_check.pack(side="left", padx=(0, 8))
        ttk.Label(analysis_top, text="AUTO mỗi").pack(side="left", padx=(4, 2))
        self.auto_interval_spin = ttk.Spinbox(analysis_top, from_=MIN_AUTO_INTERVAL_MINUTES, to=MAX_AUTO_INTERVAL_MINUTES,
                                              width=5, textvariable=self.auto_interval_var, command=self._save_auto_interval_minutes)
        self.auto_interval_spin.pack(side="left")
        self.auto_interval_spin.bind("<Return>", self._save_auto_interval_minutes)
        self.auto_interval_spin.bind("<FocusOut>", self._save_auto_interval_minutes)
        ttk.Label(analysis_top, text="phút").pack(side="left", padx=(2, 5))
        self.auto_button = ttk.Button(analysis_top, text="START AUTO", command=self.toggle_auto_analysis)
        self.auto_button.pack(side="left", padx=(0, 5))
        ttk.Label(analysis_top, textvariable=self.auto_status_var, foreground="#8a5a16").pack(side="left", padx=(0, 8))
        self.analysis_status_var = tk.StringVar(value=f"Sẵn sàng · ANALYZE lấy {EXPECTED_INDICATOR_COUNT} metric Binance API và capture 3 khung CoinGlass Heatmap")
        ttk.Label(analysis_top, textvariable=self.analysis_status_var, foreground="#315b85").pack(side="left", padx=8)

        # Legacy summary variables are still populated for compatibility, but the
        # duplicate summary strip is intentionally not packed; Dashboard owns this view.
        summary_box = ttk.LabelFrame(analysis_page, text="BTC BIAS / DATA QUALITY", padding=6)
        self.analysis_bias_var = tk.StringVar(value="CHƯA PHÂN TÍCH")
        self.analysis_stage_var = tk.StringVar(value="Stage: —")
        self.analysis_quality_var = tk.StringVar(value="Data: —")
        ttk.Label(summary_box, textvariable=self.analysis_bias_var, font=("Segoe UI", 12, "bold")).pack(side="left", padx=(2, 18))
        ttk.Label(summary_box, textvariable=self.analysis_stage_var, font=("Segoe UI", 9, "bold")).pack(side="left", padx=10)
        ttk.Label(summary_box, textvariable=self.analysis_quality_var).pack(side="left", padx=10)

        # Decision-first information architecture: concise dashboard by default,
        # expanded diagnostics on demand, and the complete engine report in its own tab.
        self.analysis_views = ttk.Notebook(analysis_page)
        self.analysis_views.pack(fill="both", expand=True)
        self.dashboard_page = ttk.Frame(self.analysis_views)
        self.dashboard_canvas = tk.Canvas(self.dashboard_page, highlightthickness=0, borderwidth=0)
        self.dashboard_scrollbar = ttk.Scrollbar(
            self.dashboard_page, orient="vertical", command=self.dashboard_canvas.yview)
        self.dashboard_canvas.configure(yscrollcommand=self.dashboard_scrollbar.set)
        self.dashboard_scrollbar.pack(side="right", fill="y")
        self.dashboard_canvas.pack(side="left", fill="both", expand=True)
        self.dashboard_content = ttk.Frame(self.dashboard_canvas, padding=10)
        self.dashboard_content_window = self.dashboard_canvas.create_window(
            (0, 0), window=self.dashboard_content, anchor="nw")
        self.dashboard_content.bind(
            "<Configure>",
            lambda _event: self.dashboard_canvas.configure(
                scrollregion=self.dashboard_canvas.bbox("all")))
        self.dashboard_canvas.bind("<Configure>", self._on_dashboard_canvas_resize)
        self.dashboard_content.bind("<Configure>", self._update_dashboard_compact_wraplengths, add="+")
        self.market_analysis_page = ttk.Frame(self.analysis_views, padding=6)
        self.full_report_page = ttk.Frame(self.analysis_views, padding=5)
        self.analysis_views.add(self.dashboard_page, text="DASHBOARD")
        self.analysis_views.add(self.market_analysis_page, text="METRICS")
        self.analysis_views.add(self.full_report_page, text="FULL TECHNICAL REPORT")

        dash_header = ttk.Frame(self.dashboard_content)
        dash_header.pack(fill="x", pady=(0, 8))
        dash_header.columnconfigure(0, weight=1)
        self.dashboard_price_var = tk.StringVar(value="BTC —")
        self.dashboard_market_var = tk.StringVar(value="MARKET STATE · Chưa phân tích")
        self.dashboard_structure_var = tk.StringVar(value="STRUCTURE · 15M — | 1H — | 4H —")
        self.dashboard_execution_var = tk.StringVar(value="OHLC SYNC · —  |  EXECUTION REF · —")
        price_label = ttk.Label(
            dash_header, textvariable=self.dashboard_price_var,
            font=("Segoe UI", 18, "bold"), justify="left",
        )
        price_label.grid(row=0, column=0, sticky="w", padx=(2, 0))
        market_label = ttk.Label(
            dash_header, textvariable=self.dashboard_market_var,
            font=("Segoe UI", 9, "bold"), justify="left", anchor="w",
        )
        market_label.grid(row=1, column=0, sticky="ew", padx=(2, 0), pady=(2, 0))
        execution_label = ttk.Label(
            dash_header, textvariable=self.dashboard_execution_var,
            foreground="#666666", font=("Segoe UI", 8), justify="left", anchor="w",
        )
        execution_label.grid(row=2, column=0, sticky="ew", padx=(2, 0), pady=(2, 0))
        self.dashboard_header_wrap_labels = [market_label, execution_label]

        # Compact decision dashboard: one Entry Trade panel and one 1D alert radar.
        # Keep legacy StringVars populated for report-copy/clear-data compatibility,
        # but do not render the old multi-card dashboard on the landing page.
        self.dashboard_daily_cycle_title_var = tk.StringVar(value="DAILY CYCLE · Chưa phân tích")
        self.dashboard_daily_cycle_explanation_var = tk.StringVar(value="Chạy ANALYZE để xác định vị trí trong chu kỳ Daily.")
        self.dashboard_daily_cycle_progress_var = tk.StringVar(value="PREPARE → BREAKOUT → RETEST → CONTINUATION → EXHAUSTION → REVERSAL")
        self.dashboard_daily_cycle_context_var = tk.StringVar(value="1D close — · SMA20 — · SMA50 —")
        self.dashboard_daily_cycle_next_var = tk.StringVar(value="Next Daily action —")
        self.dashboard_swing_progress_var = tk.StringVar(value="TREND STRENGTH · — | REVERSAL RISK · —")
        self.dashboard_swing_detail_var = tk.StringVar(value="CURRENT LEG · — | MTF · 4H — | 1H — | 15M —")
        self.dashboard_swing_next_var = tk.StringVar(value="NEXT SWING STEP · —")
        self.dashboard_setup_title_var = tk.StringVar(value="NO ACTIVE ENTRY")
        self.dashboard_setup_state_var = tk.StringVar(value="ENTRY PERMISSION · WAIT")
        self.dashboard_setup_levels_var = tk.StringVar(value="Entry — · SL — · TP1 — · TP2 —")
        self.dashboard_setup_note_var = tk.StringVar(value="Chạy ANALYZE để kiểm tra Entry hợp lệ.")
        self.dashboard_expiry_var = tk.StringVar(value="EXPIRY · —")
        self.dashboard_alert_title_var = tk.StringVar(value="1D ALERT RADAR")
        self.dashboard_alert_state_var = tk.StringVar(value="Chưa có cảnh báo.")
        self.dashboard_alert_evidence_var = tk.StringVar(value="Radar không cấp quyền Entry.")
        self.dashboard_lane_vars = {
            side: {
                "title": tk.StringVar(value=f"{side} · Chưa phân tích"),
                "state": tk.StringVar(value="CHƯA CÓ SETUP ĐỦ ĐIỀU KIỆN"),
                "levels": tk.StringVar(value="MICRO TRIGGER — · INVALIDATION — · TP1 — · TP2 — · RR —"),
                "alert": tk.StringVar(value="PRE-ALERT —"),
                "next": tk.StringVar(value="Chờ dữ liệu phân tích."),
            } for side in ("LONG", "SHORT")
        }
        self.dashboard_liquidity_var = tk.StringVar(value="ABOVE — · BELOW —")
        self.dashboard_action_var = tk.StringVar(value="Chưa có dữ liệu. Chạy ANALYZE để nhận hành động kế tiếp.")

        # Daily location and swing progress are decision-critical: render them
        # directly on the landing dashboard instead of keeping populated hidden vars.
        self.dashboard_daily_cycle_card = ttk.LabelFrame(
            self.dashboard_content, text="DAILY SWING / MARKET LOCATION", padding=8,
        )
        self.dashboard_daily_cycle_card.pack(fill="x", pady=(0, 8))
        daily_cycle_title_label = ttk.Label(
            self.dashboard_daily_cycle_card, textvariable=self.dashboard_daily_cycle_title_var,
            font=("Segoe UI", 10, "bold"), justify="left",
        )
        daily_cycle_title_label.pack(anchor="w")
        daily_cycle_explanation_label = ttk.Label(
            self.dashboard_daily_cycle_card, textvariable=self.dashboard_daily_cycle_explanation_var,
            justify="left",
        )
        daily_cycle_progress_label = ttk.Label(
            self.dashboard_daily_cycle_card, textvariable=self.dashboard_daily_cycle_progress_var,
            font=("Segoe UI", 9, "bold"), justify="left",
        )
        daily_cycle_context_label = ttk.Label(
            self.dashboard_daily_cycle_card, textvariable=self.dashboard_daily_cycle_context_var,
            foreground="#555555", justify="left",
        )
        daily_swing_progress_label = ttk.Label(
            self.dashboard_daily_cycle_card, textvariable=self.dashboard_swing_progress_var,
            font=("Segoe UI", 9, "bold"), justify="left",
        )
        daily_swing_progress_label.pack(anchor="w", pady=(2, 1))
        self.dashboard_swing_detail_label = ttk.Label(
            self.dashboard_daily_cycle_card, textvariable=self.dashboard_swing_detail_var,
            foreground="#555555", justify="left",
        )
        self.dashboard_swing_next_label = ttk.Label(
            self.dashboard_daily_cycle_card, textvariable=self.dashboard_swing_next_var,
            justify="left",
        )
        self.dashboard_swing_next_label.pack(anchor="w", pady=(1, 0))
        self.dashboard_daily_cycle_wrap_labels = [
            daily_cycle_title_label, daily_cycle_explanation_label, daily_cycle_progress_label,
            daily_cycle_context_label, daily_swing_progress_label, self.dashboard_swing_detail_label,
            self.dashboard_swing_next_label,
        ]

        self.dashboard_columns = ttk.Frame(self.dashboard_content)
        self.dashboard_columns.pack(fill="both", expand=True, pady=(2, 0))
        self.dashboard_columns.columnconfigure(0, weight=1, uniform="dashboard_decision")
        self.dashboard_columns.columnconfigure(1, weight=1, uniform="dashboard_decision")

        self.dashboard_entry_card = ttk.LabelFrame(
            self.dashboard_columns, text="ENTRY TRADE", padding=10,
        )
        self.dashboard_entry_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.dashboard_alert_card = ttk.LabelFrame(
            self.dashboard_columns, text="1D ALERTS", padding=10,
        )
        self.dashboard_alert_card.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        # Local aliases keep the card-construction block readable after the
        # widgets became persistent attributes for responsive resize handling.
        entry_card = self.dashboard_entry_card
        alert_radar_card = self.dashboard_alert_card

        self.dashboard_entry_title_var = tk.StringVar(value="NO ACTIVE ENTRY")
        self.dashboard_entry_state_var = tk.StringVar(value="Chưa có Entry Trade đủ điều kiện.")
        self.dashboard_entry_levels_var = tk.StringVar(value="Entry — · SL — · TP1 — · TP2 — · RR —")
        self.dashboard_entry_note_var = tk.StringVar(value="Pre-alert / Candidate / setup thiếu TP-RR không được hiển thị như lệnh.")
        self.dashboard_entry_wrap_labels = []
        entry_title_label = ttk.Label(entry_card, textvariable=self.dashboard_entry_title_var,
                  font=("Segoe UI", 15, "bold"), justify="left")
        entry_title_label.pack(anchor="w")
        entry_state_label = ttk.Label(entry_card, textvariable=self.dashboard_entry_state_var,
                  font=("Segoe UI", 10, "bold"), justify="left")
        entry_state_label.pack(anchor="w", pady=(7, 4))
        entry_levels_label = ttk.Label(entry_card, textvariable=self.dashboard_entry_levels_var,
                  font=("Segoe UI", 10), justify="left")
        entry_levels_label.pack(anchor="w", pady=3)
        self.dashboard_entry_levels_label = entry_levels_label
        entry_note_label = ttk.Label(entry_card, textvariable=self.dashboard_entry_note_var,
                  foreground="#666666", justify="left")
        # Detailed gate explanation is retained in Full Technical Report, not repeated on Dashboard.

        # A structural setup can be active while Entry Permission is still blocked.
        # Keep it visible and explicitly separate from an executable Entry.
        self.dashboard_active_setup_card = ttk.LabelFrame(
            entry_card, text="ACTIVE SETUP · NOT ENTRY", padding=7,
        )
        self.dashboard_active_setup_card.pack(fill="x", pady=(8, 4))
        self.dashboard_active_setup_card.pack_forget()
        self.dashboard_setup_title_label = ttk.Label(
            self.dashboard_active_setup_card, textvariable=self.dashboard_setup_title_var,
            font=("Segoe UI", 10, "bold"), justify="left",
        )
        self.dashboard_setup_title_label.pack(anchor="w")
        self.dashboard_setup_state_label = ttk.Label(
            self.dashboard_active_setup_card, textvariable=self.dashboard_setup_state_var,
            font=("Segoe UI", 9, "bold"), justify="left",
        )
        self.dashboard_setup_state_label.pack(anchor="w", pady=(3, 1))
        self.dashboard_expiry_label = ttk.Label(
            self.dashboard_active_setup_card, textvariable=self.dashboard_expiry_var,
            font=("Segoe UI", 9, "bold"), foreground="#b45309", justify="left",
        )
        self.dashboard_expiry_label.pack(anchor="w", pady=(2, 1))
        self.dashboard_setup_levels_label = ttk.Label(
            self.dashboard_active_setup_card, textvariable=self.dashboard_setup_levels_var,
            justify="left",
        )
        self.dashboard_setup_levels_label.pack(anchor="w", pady=(2, 1))
        self.dashboard_setup_note_label = ttk.Label(
            self.dashboard_active_setup_card, textvariable=self.dashboard_setup_note_var,
            foreground="#555555", justify="left",
        )
        self.dashboard_setup_note_label.pack(anchor="w", pady=(2, 0))

        self.dashboard_prepare_title_var = tk.StringVar(value="TRADE PREPARATION · NO ACTIVE PREPARATION")
        self.dashboard_prepare_text_var = tk.StringVar(
            value="Chưa có cảnh báo đủ điều kiện. Khi radar hoạt động, hệ thống sẽ đưa ra vùng, trigger, invalidation và điều kiện còn thiếu; không phải Entry."
        )
        prepare_separator = ttk.Separator(entry_card, orient="horizontal")
        self.dashboard_prepare_separator = prepare_separator
        prepare_separator.pack(fill="x", pady=(8, 5))
        prepare_title_label = ttk.Label(
            entry_card, textvariable=self.dashboard_prepare_title_var,
            font=("Segoe UI", 10, "bold"), justify="left",
        )
        prepare_title_label.pack(anchor="w", pady=(1, 2))
        prepare_text_label = ttk.Label(
            entry_card, textvariable=self.dashboard_prepare_text_var,
            foreground="#315b85", justify="left",
        )
        prepare_text_label.pack(anchor="w", fill="x", pady=(1, 2))
        self.dashboard_entry_wrap_labels.extend((
            entry_title_label, entry_state_label, entry_levels_label, entry_note_label,
            self.dashboard_setup_title_label, self.dashboard_setup_state_label,
            self.dashboard_expiry_label, self.dashboard_setup_levels_label,
            self.dashboard_setup_note_label, prepare_title_label, prepare_text_label,
        ))
        self.dashboard_header_wrap_labels.extend(self.dashboard_daily_cycle_wrap_labels)

        self.dashboard_daily_alert_vars = {}
        self.dashboard_daily_alert_widgets = {}
        self.dashboard_radar_wrap_labels = []
        alert_rows = (
            ("top", "SẮP ĐỈNH · SHORT TURN"),
            ("bottom", "SẮP ĐÁY · LONG TURN"),
            ("breakout", "BREAKOUT · DAILY 1D"),
            ("bull_continue", "TĂNG TIẾP DIỄN · 1D"),
            ("bear_continue", "GIẢM TIẾP DIỄN · 1D"),
        )
        for key, label in alert_rows:
            alert_frame = ttk.Frame(alert_radar_card)
            title_var = tk.StringVar(value=label)
            state_var = tk.StringVar(value="")
            detail_var = tk.StringVar(value="")
            self.dashboard_daily_alert_vars[key] = {
                "title": title_var, "state": state_var, "detail": detail_var,
            }
            title_label = ttk.Label(alert_frame, textvariable=title_var, font=("Segoe UI", 9, "bold"),
                      justify="left")
            title_label.pack(anchor="w")
            state_label = ttk.Label(alert_frame, textvariable=state_var, font=("Segoe UI", 9, "bold"),
                      justify="left")
            state_label.pack(anchor="w", pady=(1, 0))
            detail_label = ttk.Label(alert_frame, textvariable=detail_var, foreground="#666666",
                      justify="left")
            detail_label.pack(anchor="w", pady=(1, 0))
            separator = ttk.Separator(alert_frame, orient="horizontal")
            self.dashboard_daily_alert_widgets[key] = {
                "frame": alert_frame, "separator": separator,
            }
            self.dashboard_radar_wrap_labels.extend((title_label, state_label, detail_label))
            alert_frame.pack_forget()

        self.dashboard_no_active_alert_var = tk.StringVar(
            value="NO ACTIVE 1D ALERT · Chưa có điều kiện cảnh báo Daily đủ chuẩn."
        )
        self.dashboard_no_active_alert_label = ttk.Label(
            self.dashboard_alert_card, textvariable=self.dashboard_no_active_alert_var,
            foreground="#666666", justify="left",
        )
        self.dashboard_no_active_alert_label.pack(anchor="w")
        self.dashboard_radar_wrap_labels.append(self.dashboard_no_active_alert_label)

        self.dashboard_entry_card.bind("<Configure>", self._update_dashboard_compact_wraplengths, add="+")
        self.dashboard_alert_card.bind("<Configure>", self._update_dashboard_compact_wraplengths, add="+")
        for widgets in self.dashboard_daily_alert_widgets.values():
            widgets["frame"].bind("<Configure>", self._update_dashboard_compact_wraplengths, add="+")
        self.dashboard_columns.bind("<Configure>", self._update_dashboard_compact_layout, add="+")
        self.root.after_idle(self._update_dashboard_compact_layout)
        self.root.after_idle(self._update_dashboard_compact_wraplengths)

        # Detailed views remain intact; they are no longer forced onto the landing screen.
        market_tools = ttk.Frame(self.market_analysis_page)
        market_tools.pack(fill="x", pady=(0, 4))
        self.copy_metrics_button = ttk.Button(market_tools, text="COPY METRICS", command=self.copy_analysis_metric_value)
        self.copy_metrics_button.pack(side="left")
        self.market_detail_note_var = tk.StringVar(value="15 active metrics · giá trị OCR, diễn giải và trạng thái dữ liệu.")
        ttk.Label(market_tools, textvariable=self.market_detail_note_var,
                  foreground="#666666").pack(side="left", padx=10)

        full_report_tools = ttk.Frame(self.full_report_page)
        full_report_tools.pack(fill="x", pady=(0, 4))
        ttk.Button(full_report_tools, text="COPY FULL REPORT", command=self.copy_analysis_report).pack(side="left")
        self.upload_report_page_button = ttk.Button(
            full_report_tools, text="UPLOAD TO GITHUB", command=self.upload_analysis_report_to_github, state="disabled"
        )
        self.upload_report_page_button.pack(side="left", padx=(6, 0))
        ttk.Label(full_report_tools, text="Summary + toàn bộ Analysis Engine · upload lên repo main/binance_report.",
                  foreground="#666666").pack(side="left", padx=10)
        full_report_body = ttk.Frame(self.full_report_page)
        full_report_body.pack(fill="both", expand=True)
        full_report_body.rowconfigure(0, weight=1)
        full_report_body.columnconfigure(0, weight=1)
        self.full_report_text = tk.Text(full_report_body, wrap="none", font=("Consolas", 9),
                                        height=20, undo=False, state="normal")
        self.full_report_text.insert("1.0", "Chưa có báo cáo. Chạy ANALYZE để tạo Full Technical Report.")
        self.full_report_text.configure(state="disabled")
        full_report_y = ttk.Scrollbar(full_report_body, orient="vertical", command=self.full_report_text.yview)
        full_report_x = ttk.Scrollbar(self.full_report_page, orient="horizontal", command=self.full_report_text.xview)
        self.full_report_text.configure(yscrollcommand=full_report_y.set, xscrollcommand=full_report_x.set)
        self.full_report_text.grid(row=0, column=0, sticky="nsew")
        full_report_y.grid(row=0, column=1, sticky="ns")
        full_report_x.pack(fill="x")

        trade_box = ttk.LabelFrame(self.market_analysis_page, text="TRADE SETUP · FULL REVERSAL DETAIL", padding=5)
        trade_box.pack(fill="x", pady=(0, 6))
        self.trade_setup_vars = {key: tk.StringVar(value=value) for key, value in {
            "status": "WAIT · Chưa phân tích", "direction": "Direction: —", "entry": "Entry: —",
            "stop": "SL: —", "tp1": "TP1: —", "tp2": "TP2: —", "rr": "RR1: —",
            "structure": "Structure: —", "reason": "Chưa có dữ liệu OHLC và xác nhận nến."
        }.items()}
        # Responsive trade summary: use two compact rows instead of a single
        # horizontal strip that can run outside smaller windows.
        top_trade = ttk.Frame(trade_box)
        top_trade.pack(fill="x", expand=False)
        top_trade.grid_columnconfigure(0, weight=1)
        self._trade_summary_labels = {}
        summary_rows = (("status", "direction", "entry", "stop"), ("tp1", "tp2", "rr"))
        for row_index, keys in enumerate(summary_rows):
            row_frame = ttk.Frame(top_trade)
            row_frame.grid(row=row_index, column=0, sticky="ew", pady=(0, 1))
            for col_index, key in enumerate(keys):
                row_frame.grid_columnconfigure(col_index, weight=1, uniform=f"trade_summary_{row_index}")
                label = ttk.Label(
                    row_frame, textvariable=self.trade_setup_vars[key], anchor="w", justify="left",
                    wraplength=220,
                    font=("Segoe UI", 8, "bold" if key == "status" else "normal"))
                label.grid(row=0, column=col_index, sticky="ew", padx=(3, 8), pady=1)
                self._trade_summary_labels[key] = label
        self.trade_setup_structure_label = ttk.Label(
            trade_box, textvariable=self.trade_setup_vars["structure"], foreground="#315b85",
            wraplength=700, justify="left")
        self.trade_setup_structure_label.pack(anchor="w", fill="x", padx=3, pady=(2, 0))
        self.trade_setup_reason_label = ttk.Label(
            trade_box, textvariable=self.trade_setup_vars["reason"], wraplength=700, justify="left")
        self.trade_setup_reason_label.pack(anchor="w", fill="x", padx=3, pady=(2, 0))

        # Initialize the detail-label registry only with widgets that already exist.
        # setup_management_label is created below; appending it before construction
        # caused AttributeError during App.__init__ on startup (v2.38).
        self._trade_detail_labels = [self.trade_setup_structure_label, self.trade_setup_reason_label]
        self.near_liquidity_watch_var = tk.StringVar(value="NEAR LIQUIDITY WATCH: Chưa phân tích")
        self.near_liquidity_watch_label = ttk.Label(
            trade_box, textvariable=self.near_liquidity_watch_var, wraplength=700,
            justify="left", foreground="#8a5a16")
        self.near_liquidity_watch_label.pack(anchor="w", fill="x", padx=3, pady=(4, 1))
        self._trade_detail_labels.append(self.near_liquidity_watch_label)
        self.setup_management_var = tk.StringVar(value="ACTIVE SETUP PRIORITY: Chưa có setup · CONFLICTING SETUPS: NO")
        self.setup_management_label = ttk.Label(
            trade_box, textvariable=self.setup_management_var, wraplength=700,
            justify="left", foreground="#315b85")
        self.setup_management_label.pack(anchor="w", fill="x", padx=3, pady=(4, 1))
        self._trade_detail_labels.append(self.setup_management_label)
        self.pre_reversal_vars = {
            "long": tk.StringVar(value="OBSERVATION ZONE / PRE-REVERSAL LONG: WAIT · chưa có vùng/bằng chứng sớm"),
            "short": tk.StringVar(value="OBSERVATION ZONE / PRE-REVERSAL SHORT: WAIT · chưa có vùng/bằng chứng sớm"),
        }
        self.pre_reversal_labels = {}
        for side, color in (("long", "#8a5a16"), ("short", "#8a5a16")):
            label = ttk.Label(trade_box, textvariable=self.pre_reversal_vars[side], wraplength=700,
                              justify="left", foreground=color)
            label.pack(anchor="w", fill="x", padx=3, pady=(4, 1) if side == "long" else (1, 1))
            self.pre_reversal_labels[side] = label
            self._trade_detail_labels.append(label)
        self.reversal_alert_vars = {
            "long": tk.StringVar(value="REVERSAL LONG: WAIT · chưa có sweep/reclaim hoặc CHoCH 15M"),
            "short": tk.StringVar(value="REVERSAL SHORT: WAIT · chưa có sweep/reclaim hoặc CHoCH 15M"),
        }
        self.reversal_alert_labels = {}
        for side, color in (("long", "#176b3a"), ("short", "#a13a32")):
            label = ttk.Label(trade_box, textvariable=self.reversal_alert_vars[side], wraplength=700,
                              justify="left", anchor="w", foreground=color, font=("Segoe UI", 8))
            label.pack(anchor="w", fill="x", padx=3, pady=(5, 1) if side == "long" else (1, 1))
            self.reversal_alert_labels[side] = label
            self._trade_detail_labels.append(label)
        ttk.Label(trade_box, text="Early Entry là vùng retest; Confirmed Entry là trigger cấu trúc. Auto chỉ ghi tín hiệu khi trạng thái READY; không gửi lệnh lên sàn.", foreground="#666666", wraplength=700, justify="left").pack(anchor="w", fill="x", padx=3, pady=(4, 1))
        self._trade_setup_frame = trade_box
        trade_box.bind("<Configure>", self._on_trade_setup_resize, add="+")
        self.root.after(200, self._update_trade_detail_wraplengths)

        # Two persistent side-by-side work panels: full Metric interpretation + Engine entry history.
        analysis_body = ttk.Frame(self.market_analysis_page)
        analysis_body.pack(fill="both", expand=True)
        analysis_body.grid_columnconfigure(0, weight=70, minsize=0)
        analysis_body.grid_columnconfigure(1, weight=30, minsize=320)
        analysis_body.grid_rowconfigure(0, weight=1)
        metrics_frame = ttk.LabelFrame(analysis_body, text="15 ACTIVE METRICS · VALUE / READING / STATUS", padding=3)
        history_frame = ttk.LabelFrame(analysis_body, text="LỊCH SỬ VÀO LỆNH · ENGINE", padding=4)
        metrics_frame.grid(row=0, column=0, sticky="nsew", padx=(0, 5))
        history_frame.grid(row=0, column=1, sticky="nsew")
        metrics_frame.grid_columnconfigure(0, weight=1)
        metrics_frame.grid_rowconfigure(1, weight=1)

        metric_header = ttk.Frame(metrics_frame)
        metric_header.grid(row=0, column=0, sticky="ew", pady=(0, 3))
        for col, (minimum, weight) in enumerate(((145, 0), (160, 0), (210, 1), (92, 0))):
            metric_header.grid_columnconfigure(col, minsize=minimum, weight=weight)
        for col, label_text in enumerate(("METRIC", "VALUE", "READING", "STATUS")):
            ttk.Label(metric_header, text=label_text, font=("Segoe UI", 8, "bold"), anchor="center").grid(
                row=0, column=col, sticky="ew", padx=(3, 5), pady=(0, 2))

        metric_scroll_host = ttk.Frame(metrics_frame)
        metric_scroll_host.grid(row=1, column=0, sticky="nsew")
        metric_scroll_host.grid_rowconfigure(0, weight=1)
        metric_scroll_host.grid_columnconfigure(0, weight=1)
        self.analysis_metric_canvas = tk.Canvas(metric_scroll_host, highlightthickness=0, borderwidth=0)
        self.analysis_metric_scrollbar = ttk.Scrollbar(
            metric_scroll_host, orient="vertical", command=self.analysis_metric_canvas.yview)
        self.analysis_metric_canvas.configure(yscrollcommand=self.analysis_metric_scrollbar.set)
        self.analysis_metric_canvas.grid(row=0, column=0, sticky="nsew")
        self.analysis_metric_scrollbar.grid(row=0, column=1, sticky="ns")
        self.analysis_metric_rows_frame = ttk.Frame(self.analysis_metric_canvas)
        self.analysis_metric_rows_frame.grid_columnconfigure(0, weight=1)
        self._analysis_metric_canvas_window = self.analysis_metric_canvas.create_window(
            (0, 0), window=self.analysis_metric_rows_frame, anchor="nw")
        self.analysis_metric_rows_frame.bind("<Configure>", self._on_analysis_metric_content_configure, add="+")
        self.analysis_metric_canvas.bind("<Configure>", self._on_analysis_metric_canvas_configure, add="+")
        self.analysis_metric_canvas.bind("<MouseWheel>", self._on_analysis_metric_mousewheel, add="+")
        self.analysis_metric_rows_frame.bind("<MouseWheel>", self._on_analysis_metric_mousewheel, add="+")
        self.analysis_metric_canvas.bind("<Button-4>", self._on_analysis_metric_mousewheel, add="+")
        self.analysis_metric_canvas.bind("<Button-5>", self._on_analysis_metric_mousewheel, add="+")
        self.analysis_metric_rows_frame.bind("<Button-4>", self._on_analysis_metric_mousewheel, add="+")
        self.analysis_metric_rows_frame.bind("<Button-5>", self._on_analysis_metric_mousewheel, add="+")
        self._analysis_metric_row_widgets = []
        self._analysis_metric_copy_rows = []
        self._analysis_metric_header = metric_header

        history_head = ttk.Frame(history_frame)
        history_head.pack(fill="x", pady=(0, 4))
        self.trade_history_count_var = tk.StringVar(value="0 bản ghi")
        ttk.Label(history_head, textvariable=self.trade_history_count_var, font=("Segoe UI", 8, "bold")).pack(side="left")
        ttk.Label(history_head, text="Tự lưu setup đủ điều kiện", foreground="#666666").pack(side="right")
        history_table_frame = ttk.Frame(history_frame)
        history_table_frame.pack(fill="both", expand=True)
        history_columns = ("time", "source", "side", "entry", "sl", "tp1", "rr")
        self.trade_history_tree = ttk.Treeview(history_table_frame, columns=history_columns, show="headings", height=18)
        history_headers = {"time":"THỜI ĐIỂM", "source":"LOẠI", "side":"HƯỚNG", "entry":"ENTRY", "sl":"SL", "tp1":"TP1", "rr":"RR"}
        history_widths = {"time":116, "source":58, "side":50, "entry":76, "sl":76, "tp1":76, "rr":42}
        for column in history_columns:
            self.trade_history_tree.heading(column, text=history_headers[column])
            self.trade_history_tree.column(column, width=history_widths[column], minwidth=38, stretch=(column == "time"), anchor="center")
        self.trade_history_tree.tag_configure("LONG_ENGINE", foreground="#16804a")
        self.trade_history_tree.tag_configure("SHORT_ENGINE", foreground="#c23b52")
        self.trade_history_tree.tag_configure("FILLED", foreground="#315b85")
        history_y = ttk.Scrollbar(history_table_frame, orient="vertical", command=self.trade_history_tree.yview)
        history_x = ttk.Scrollbar(history_frame, orient="horizontal", command=self.trade_history_tree.xview)
        self.trade_history_tree.configure(yscrollcommand=history_y.set, xscrollcommand=history_x.set)
        self.trade_history_tree.grid(row=0, column=0, sticky="nsew")
        history_y.grid(row=0, column=1, sticky="ns")
        history_table_frame.grid_rowconfigure(0, weight=1)
        history_table_frame.grid_columnconfigure(0, weight=1)
        history_x.pack(fill="x")
        self.trade_history_note_var = tk.StringVar(value="Chưa có setup đủ điều kiện. WAIT không được ghi thành lệnh.")
        ttk.Label(history_frame, textvariable=self.trade_history_note_var, wraplength=460, justify="left", foreground="#666666").pack(fill="x", anchor="w", pady=(5, 0))

        self._analysis_body = analysis_body
        self._analysis_metrics_frame = metrics_frame
        self._analysis_history_frame = history_frame
        # The tab is now a clean list of the 15 captured metrics. Trade setup,
        # alerts and history remain available in Dashboard / Full Technical Report
        # and in the engine's internal history store, but do not clutter this list.
        trade_box.pack_forget()
        history_frame.grid_remove()
        analysis_body.grid_columnconfigure(0, weight=1, minsize=0)
        analysis_body.grid_columnconfigure(1, weight=0, minsize=0)
        metrics_frame.grid_configure(row=0, column=0, columnspan=2, sticky="nsew", padx=0, pady=0)
        metrics_frame.bind("<Configure>", lambda _event: self.root.after_idle(self._update_analysis_metric_wraplengths))
        analysis_body.bind("<Configure>", lambda event: self.root.after_idle(lambda width=event.width: self._adapt_analysis_metric_layout(width)))
        self.root.after(180, self._adapt_analysis_metric_layout, 1600)
        self.root.after(260, self._update_analysis_metric_wraplengths)
        self._refresh_trade_history()
        self.analysis_views.select(self.dashboard_page)

        # Analysis is the landing tab; the two operational tabs follow it.
        self.main_notebook.insert(0, analysis_page)
        self.main_notebook.select(analysis_page)

        # Capture images are retained by session; CLEAR DATA only removes analysis reports.
        self.liquidation_result_status = None

        ttk.Label(self.root, textvariable=self.status, relief="sunken", padding=(4, 2)).pack(fill="x", side="bottom")

    def _on_trade_setup_resize(self, event=None):
        """Reflow long setup/pre-alert strings to the actual width of the trade panel."""
        try:
            self._update_trade_detail_wraplengths(getattr(event, "width", None))
        except (tk.TclError, AttributeError, TypeError, ValueError):
            pass

    def _update_trade_detail_wraplengths(self, available_width=None):
        """Keep all verbose alert text inside the tool at any supported window width."""
        try:
            frame = getattr(self, "_trade_setup_frame", None)
            if frame is None or not frame.winfo_exists():
                return
            width = int(available_width or frame.winfo_width())
            if width <= 1:
                return
            # Leave room for frame padding/borders. A finite lower bound avoids
            # pathological single-word wrapping on very narrow transient resizes.
            wrap_width = max(260, min(1200, width - 28))
            for label in getattr(self, "_trade_detail_labels", []):
                if label is not None and label.winfo_exists():
                    label.configure(wraplength=wrap_width)
            summary = getattr(self, "_trade_summary_labels", {})
            fallback_summary_width = max(120, int((width - 48) / 4))
            for label in summary.values():
                if label is not None and label.winfo_exists():
                    actual_width = int(label.winfo_width())
                    label_width = max(100, actual_width - 12) if actual_width > 80 else fallback_summary_width
                    label.configure(wraplength=label_width)
        except (tk.TclError, AttributeError, TypeError, ValueError):
            pass

    def _adapt_analysis_metric_layout(self, available_width=None):
        """Keep the 15-metric list full-width; history/detail widgets stay hidden."""
        try:
            if not hasattr(self, "_analysis_body") or not self._analysis_body.winfo_exists():
                return
            self._analysis_body.grid_columnconfigure(0, weight=1, minsize=0)
            self._analysis_body.grid_columnconfigure(1, weight=0, minsize=0)
            self._analysis_body.grid_rowconfigure(0, weight=1)
            self._analysis_metrics_frame.grid_configure(
                row=0, column=0, columnspan=2, sticky="nsew", padx=0, pady=0)
            if hasattr(self, "_analysis_history_frame") and self._analysis_history_frame.winfo_exists():
                self._analysis_history_frame.grid_remove()
            self.root.after_idle(self._update_analysis_metric_wraplengths)
        except (tk.TclError, AttributeError, TypeError, ValueError):
            pass

    def _on_analysis_metric_content_configure(self, _event=None):
        try:
            self.analysis_metric_canvas.configure(scrollregion=self.analysis_metric_canvas.bbox("all"))
        except (tk.TclError, AttributeError):
            pass

    def _on_analysis_metric_canvas_configure(self, event):
        try:
            self.analysis_metric_canvas.itemconfigure(self._analysis_metric_canvas_window, width=max(1, event.width))
            self.root.after_idle(self._update_analysis_metric_wraplengths)
        except (tk.TclError, AttributeError):
            pass

    def _on_analysis_metric_mousewheel(self, event):
        try:
            if getattr(event, "num", None) == 4:
                units = -3
            elif getattr(event, "num", None) == 5:
                units = 3
            else:
                delta = int(getattr(event, "delta", 0) or 0)
                units = -int(delta / 120) if abs(delta) >= 120 else (-1 if delta > 0 else (1 if delta < 0 else 0))
            if units:
                self.analysis_metric_canvas.yview_scroll(units, "units")
            return "break"
        except (tk.TclError, AttributeError, TypeError, ValueError):
            return "break"

    def _bind_metric_row_mousewheel(self, widget):
        try:
            widget.bind("<MouseWheel>", self._on_analysis_metric_mousewheel, add="+")
            widget.bind("<Button-4>", self._on_analysis_metric_mousewheel, add="+")
            widget.bind("<Button-5>", self._on_analysis_metric_mousewheel, add="+")
        except (tk.TclError, AttributeError):
            pass

    def _append_analysis_metric_row(self, metric_name, value, reading, status):
        """Append one full-text metric row; wrap long cells instead of truncating them."""
        row_index = len(self._analysis_metric_row_widgets)
        row = ttk.Frame(self.analysis_metric_rows_frame)
        row.grid(row=row_index, column=0, sticky="ew", pady=0)
        self._bind_metric_row_mousewheel(row)
        row.grid_columnconfigure(0, minsize=145, weight=0)
        row.grid_columnconfigure(1, minsize=160, weight=0)
        row.grid_columnconfigure(2, minsize=210, weight=1)
        row.grid_columnconfigure(3, minsize=92, weight=0)
        common = {"font": ("Segoe UI", 8), "justify": "left", "anchor": "w"}
        name_label = ttk.Label(row, text=str(metric_name), wraplength=185, **common)
        value_label = ttk.Label(row, text=str(value), wraplength=300, anchor="w", justify="left", font=("Segoe UI", 8))
        reading_label = ttk.Label(row, text=str(reading), wraplength=500, **common)
        status_label = ttk.Label(row, text=str(status), wraplength=112, justify="center", anchor="center", font=("Segoe UI", 8))
        name_label.grid(row=0, column=0, sticky="ew", padx=(3, 5), pady=0)
        value_label.grid(row=0, column=1, sticky="ew", padx=(3, 5), pady=0)
        reading_label.grid(row=0, column=2, sticky="ew", padx=(3, 6), pady=0)
        status_label.grid(row=0, column=3, sticky="ew", padx=(2, 3), pady=0)
        for widget in (name_label, value_label, reading_label, status_label):
            self._bind_metric_row_mousewheel(widget)
        self._analysis_metric_row_widgets.append({
            "frame": row, "name": name_label, "value": value_label,
            "reading": reading_label, "status": status_label,
        })
        self._analysis_metric_copy_rows.append((str(metric_name), str(value)))

    def _clear_analysis_metric_rows(self):
        if hasattr(self, "analysis_metric_rows_frame") and self.analysis_metric_rows_frame.winfo_exists():
            for child in self.analysis_metric_rows_frame.winfo_children():
                child.destroy()
        self._analysis_metric_row_widgets = []
        self._analysis_metric_copy_rows = []
        try:
            if hasattr(self, "analysis_metric_canvas") and self.analysis_metric_canvas.winfo_exists():
                self.analysis_metric_canvas.yview_moveto(0)
                self.analysis_metric_canvas.configure(scrollregion=(0, 0, 0, 0))
        except tk.TclError:
            pass

    def _update_analysis_metric_wraplengths(self):
        """Recalculate wrapped cell widths after the metric panel is resized."""
        try:
            for item in getattr(self, "_analysis_metric_row_widgets", []):
                name_w = max(125, item["name"].winfo_width() - 10)
                value_w = max(135, item["value"].winfo_width() - 10)
                reading_w = max(175, item["reading"].winfo_width() - 12)
                status_w = max(75, item["status"].winfo_width() - 8)
                item["name"].configure(wraplength=name_w)
                item["value"].configure(wraplength=value_w)
                item["reading"].configure(wraplength=reading_w)
                item["status"].configure(wraplength=status_w)
        except (tk.TclError, AttributeError, TypeError, ValueError):
            pass

    def _copy_text_to_clipboard(self, payload, description):
        payload = str(payload or "").strip()
        if not payload:
            self.analysis_status_var.set(f"Chưa có dữ liệu để {description.lower()}.")
            return False
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(payload)
            self.root.update_idletasks()
            self.root.update()
            self.analysis_status_var.set(f"Đã copy {description} vào clipboard.")
            self.status.set(f"Đã copy {description} vào clipboard.")
            return True
        except Exception as exc:
            self.analysis_status_var.set(f"Copy thất bại: {type(exc).__name__}: {exc}")
            self.status.set(self.analysis_status_var.get())
            return False

    def copy_analysis_metric_value(self):
        """Copy the complete Metric and Value columns as tab-separated text."""
        rows = getattr(self, "_analysis_metric_copy_rows", [])
        lines = ["METRIC\tVALUE"]
        lines.extend(f"{name}\t{value}" for name, value in rows)
        return self._copy_text_to_clipboard("\n".join(lines) if rows else "", "Metric + Value")

    def copy_analysis_report(self):
        """Copy BTC Decision Summary followed by the complete Analysis Engine report."""
        report = getattr(self, "analysis_last_report", None) or {}
        engine_text = report.get("report_text", "") if isinstance(report, dict) else ""
        summary_text = getattr(self, "analysis_summary_text", "")
        payload = compose_full_report_text(summary_text, engine_text)
        return self._copy_text_to_clipboard(payload, "Full Report")

    def _refresh_github_upload_buttons(self):
        """Enable upload only when a complete current-session analysis report exists."""
        report = getattr(self, "analysis_last_report", None)
        enabled = bool(
            isinstance(report, dict)
            and str(report.get("report_text") or "").strip()
            and str(getattr(self, "analysis_summary_text", "") or "").strip()
            and not getattr(self, "_github_upload_active", False)
        )
        state = "normal" if enabled else "disabled"
        for name in ("upload_report_button", "upload_report_page_button"):
            button = getattr(self, name, None)
            if button is not None:
                try:
                    button.configure(state=state)
                except tk.TclError:
                    pass

    def upload_analysis_report_to_github(self, automatic=False):
        """Upload the same complete Summary + Engine payload used by COPY FULL REPORT."""
        if getattr(self, "_github_upload_active", False):
            return False
        report = getattr(self, "analysis_last_report", None) or {}
        engine_text = report.get("report_text", "") if isinstance(report, dict) else ""
        summary_text = getattr(self, "analysis_summary_text", "")
        if not str(summary_text or "").strip() or not str(engine_text or "").strip():
            messagebox.showwarning(
                "UPLOAD REPORT",
                "Chưa có đủ BTC Decision Summary và Analysis Engine report. Hãy chạy ANALYZE trước."
            )
            return False
        payload = compose_full_report_text(summary_text, engine_text)
        if not automatic:
            confirmed = messagebox.askyesno(
                "UPLOAD REPORT TO GITHUB",
                "Sẽ tạo/cập nhật file report trên GitHub:\n\n"
                "Repository: dkmbm11-pixel/1\nBranch: main\nPath: report\n\n"
                "Nội dung gồm BTC Decision Summary + toàn bộ Analysis Engine report. "
                "GitHub vẫn lưu lịch sử commit cũ. Tiếp tục upload?"
            )
            if not confirmed:
                return False
        token = getattr(self, "_github_token", None)
        if not token:
            token = simpledialog.askstring(
                "GitHub authentication",
                "Nhập Fine-grained Personal Access Token.\n"
                "Giới hạn token vào repo dkmbm11-pixel/1 và cấp Contents: Read and write.\n\n"
                "Token sẽ được lưu trong file riêng github_token.dpapi, mã hóa bằng Windows DPAPI theo tài khoản hiện tại, "
                "để tự nạp ở lần mở ứng dụng sau. File này không được đưa lên GitHub; token không nằm trong file cấu hình, mã nguồn hoặc report.",
                parent=self.root, show="*",
            )
            if token is None:
                return False
            token = str(token).strip()
            if not token:
                messagebox.showwarning("GitHub authentication", "Token đang trống.")
                return False
            try:
                save_github_token_to_file(token)
            except Exception as storage_exc:
                messagebox.showwarning(
                    "GitHub token",
                    "Không lưu được token vào file DPAPI riêng. "
                    "Ứng dụng vẫn tiếp tục upload nhưng token chỉ còn trong RAM đến khi đóng ứng dụng.\n\n"
                    f"{type(storage_exc).__name__}: {storage_exc}",
                    parent=self.root,
                )
            self._github_token = token
        self._github_upload_active = True
        self._refresh_github_upload_buttons()
        self.analysis_status_var.set("Đang upload Full Report lên GitHub…")
        self.status.set("GitHub: đang cập nhật dkmbm11-pixel/1 · main/binance_report…")
        self._github_upload_automatic = bool(automatic)
        threading.Thread(
            target=self._github_upload_worker,
            args=(token, payload, bool(automatic)),
            name="GitHubReportUpload",
            daemon=True,
        ).start()
        return True

    def _github_upload_worker(self, token, payload, automatic=False):
        """Run network I/O off the Tk thread and return status through the app queue."""
        try:
            result = upload_report_to_github(token, payload)
            result["automatic"] = bool(automatic)
            self.events.put(("github_upload_done", result))
        except GitHubAPIError as exc:
            self.events.put(("github_upload_error", {
                "message": str(exc), "status_code": exc.status_code,
                "automatic": bool(automatic),
            }))
        except Exception as exc:
            self.events.put(("github_upload_error", {
                "message": f"{type(exc).__name__}: {exc}", "status_code": None,
                "automatic": bool(automatic),
            }))

    def _load_latest_liquidation_results(self):
        """Restore the newest saved three-range bundle so analysis survives app restarts."""
        try:
            bundles = list(LIQUIDATION_CAPTURE_DIR.glob("session_*/key_levels_bundle.json"))
            if not bundles:
                return
            latest = max(bundles, key=lambda p: p.stat().st_mtime)
            bundle = json.loads(latest.read_text(encoding="utf-8"))
            for payload in bundle.get("ranges", []):
                code = payload.get("range_code")
                if code not in self.liquidation_results:
                    continue
                capture = payload.get("coordinate_region_capture") or {}
                payload["_roi_path"] = capture.get("roi_path")
                payload["_viewport_path"] = capture.get("viewport_path")
                payload["_session_dir"] = str(latest.parent)
                self.liquidation_results[code] = payload
                self._populate_liquidation_tree(code)
                self._set_key_levels_thumbnail(code, payload.get("_roi_path"), payload.get("captured_at_local", ""))
            loaded = sum(1 for value in self.liquidation_results.values() if value)
            if loaded:
                self.status.set(self.status.get() + f" · Khôi phục Key Levels {loaded}/3 Range từ phiên gần nhất")
        except Exception as exc:
            self.status.set(self.status.get() + f" · Không khôi phục được Key Levels cũ: {type(exc).__name__}: {exc}")

    def open_analysis_folder(self):
        ANALYSIS_REPORT_DIR.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(ANALYSIS_REPORT_DIR))
        except Exception:
            filedialog.askdirectory(initialdir=str(ANALYSIS_REPORT_DIR), title="Chọn thư mục BTC Analysis Reports")

    def clear_analysis_data(self):
        """Clear analysis reports and both trade-history CSVs; preserve source captures/configs."""
        if self._analysis_run_active or getattr(self, "_capture_both_active", False) or self.capture_mode or self.pending_capture:
            messagebox.showwarning("CLEAR DATA", "Không thể xóa khi đang capture/OCR/ANALYZE. Hãy đợi quy trình hiện tại hoàn tất.")
            return
        confirmed = messagebox.askyesno(
            "CLEAR DATA · XÓA KẾT QUẢ + LỊCH SỬ VÀO LỆNH",
            "Xóa toàn bộ báo cáo phân tích BTC VÀ lịch sử vào lệnh của Engine/FILLED?\n\n"
            "SẼ XÓA:\n"
            "• Các báo cáo BTC Analysis (JSON/TXT).\n"
            "• Lịch sử tín hiệu Engine: engine_entry_history.csv.\n"
            "• Lịch sử khớp lệnh cũ: trade_entries.csv.\n\n"
            "GIỮ NGUYÊN: ảnh chụp, dữ liệu OCR/indicator, Key Levels/Heatmap, tọa độ ROI, cấu hình và browser profiles.\n\n"
            "Thao tác này không thể hoàn tác."
        )
        if not confirmed:
            return
        removed_reports = clear_directory_contents(ANALYSIS_REPORT_DIR)
        removed_history_files = 0
        for history_path in (ENGINE_HISTORY_FILE, LEGACY_FILLED_ENTRIES_FILE):
            try:
                if history_path.exists() and history_path.is_file():
                    history_path.unlink()
                    removed_history_files += 1
            except Exception as exc:
                self.status.set(f"Không xóa được {history_path.name}: {type(exc).__name__}: {exc}")
        self.analysis_last_report = None
        self.analysis_report_paths = {}
        self.analysis_summary_text = ""
        self._refresh_github_upload_buttons()
        if hasattr(self, "full_report_text") and self.full_report_text.winfo_exists():
            self.full_report_text.configure(state="normal")
            self.full_report_text.delete("1.0", "end")
            self.full_report_text.insert("1.0", "Chưa có báo cáo. Chạy ANALYZE để tạo Full Technical Report.")
            self.full_report_text.configure(state="disabled")
        if hasattr(self, "dashboard_price_var"):
            self.dashboard_price_var.set("BTC —")
            self.dashboard_market_var.set("MARKET STATE · Chưa phân tích")
            self.dashboard_structure_var.set("STRUCTURE · 1D — | 4H — | 1H — | 15M —")
            if hasattr(self, "dashboard_daily_cycle_title_var"):
                self.dashboard_daily_cycle_title_var.set("DAILY CYCLE · Chưa phân tích")
                self.dashboard_daily_cycle_explanation_var.set("Chạy ANALYZE để xác định vị trí trong chu kỳ Daily.")
                self.dashboard_daily_cycle_progress_var.set("PREPARE → BREAKOUT → RETEST → CONTINUATION → EXHAUSTION → REVERSAL")
                self.dashboard_daily_cycle_context_var.set("1D close — · SMA20 — · SMA50 —")
                self.dashboard_daily_cycle_next_var.set("NEXT DAILY STEP · —")
                if hasattr(self, "dashboard_swing_progress_var"):
                    self.dashboard_swing_progress_var.set("TREND STRENGTH · — | REVERSAL RISK · —")
                    self.dashboard_swing_detail_var.set("CURRENT LEG · — | 4H — | 1H — | 15M —")
                    self.dashboard_swing_next_var.set("NEXT SWING STEP · —")
            if hasattr(self, "dashboard_lane_vars"):
                for side, variables in self.dashboard_lane_vars.items():
                    variables["title"].set(f"{side} · Chưa phân tích")
                    variables["state"].set("CHƯA CÓ SETUP ĐỦ ĐIỀU KIỆN")
                    variables["levels"].set("MICRO TRIGGER — · INVALIDATION — · TP1 — · TP2 — · RR —")
                    variables["alert"].set("PRE-ALERT —")
                    variables["next"].set("Chờ dữ liệu phân tích.")
            self.dashboard_setup_title_var.set("Chưa có setup")
            self.dashboard_setup_state_var.set("SIGNAL · WAIT  |  ENTRY PERMISSION · BLOCKED")
            self.dashboard_setup_levels_var.set("Trigger — · Retest — · SL — · TP1 —")
            self.dashboard_setup_note_var.set("Chạy ANALYZE để cập nhật setup ưu tiên.")
            self.dashboard_alert_title_var.set("Không có cảnh báo nổi bật")
            self.dashboard_alert_state_var.set("OBSERVATION ZONE / PRE-REVERSAL ≠ ENTRY")
            self.dashboard_alert_evidence_var.set("Cảnh báo chỉ cho biết vùng và bằng chứng sớm.")
            self.dashboard_liquidity_var.set("Above —  |  Below —")
            self.dashboard_action_var.set("Chưa có dữ liệu. Chạy ANALYZE để nhận hành động kế tiếp.")
            if hasattr(self, "dashboard_entry_title_var"):
                self.dashboard_entry_title_var.set("NO ACTIVE ENTRY")
                self.dashboard_entry_state_var.set("Chưa có Entry Trade đủ điều kiện.")
                self.dashboard_entry_levels_var.set("ENTRY — · SL — · TP1 — · TP2 — · RR —")
                self.dashboard_entry_note_var.set("Pre-alert / Candidate / setup thiếu TP-RR không được hiển thị như lệnh.")
                if hasattr(self, "dashboard_prepare_title_var"):
                    self.dashboard_prepare_title_var.set("TRADE PREPARATION · NO ACTIVE PREPARATION")
                    self.dashboard_prepare_text_var.set("Chưa có cảnh báo đủ điều kiện. Chạy ANALYZE để cập nhật kế hoạch chuẩn bị.")
            if hasattr(self, "dashboard_daily_alert_vars"):
                for key, variables in self.dashboard_daily_alert_vars.items():
                    variables["state"].set("")
                    variables["detail"].set("")
            if hasattr(self, "dashboard_daily_alert_widgets"):
                for widgets in self.dashboard_daily_alert_widgets.values():
                    frame = widgets.get("frame")
                    if frame is not None:
                        frame.pack_forget()
            if hasattr(self, "dashboard_no_active_alert_label"):
                self.dashboard_no_active_alert_label.pack(anchor="w")

        if hasattr(self, "dashboard_execution_var"):
            self.dashboard_execution_var.set("OHLC SYNC · —  |  EXECUTION REF · —")
        if hasattr(self, "dashboard_expiry_var"):
            self.dashboard_expiry_var.set("EXPIRY · —")
        self.analysis_bias_var.set("CHƯA PHÂN TÍCH")
        self.analysis_stage_var.set("Stage: —")
        self.analysis_quality_var.set("Data: —")
        if hasattr(self, "trade_setup_vars"):
            for key, value in {"status":"WAIT · Chưa phân tích", "direction":"Direction: —", "entry":"Entry: —",
                               "stop":"SL: —", "tp1":"TP1: —", "tp2":"TP2: —", "rr":"RR1: —",
                               "structure":"Structure: —", "reason":"Chưa có dữ liệu OHLC và xác nhận nến."}.items():
                self.trade_setup_vars[key].set(value)
        if hasattr(self, "near_liquidity_watch_var"):
            self.near_liquidity_watch_var.set("NEAR LIQUIDITY WATCH: Chưa phân tích")
        if hasattr(self, "setup_management_var"):
            self.setup_management_var.set("ACTIVE SETUP PRIORITY: Chưa có setup · CONFLICTING SETUPS: NO")
        if hasattr(self, "pre_reversal_vars"):
            self.pre_reversal_vars["long"].set("OBSERVATION ZONE / PRE-REVERSAL LONG: WAIT · chưa có dữ liệu")
            self.pre_reversal_vars["short"].set("OBSERVATION ZONE / PRE-REVERSAL SHORT: WAIT · chưa có dữ liệu")
        if hasattr(self, "reversal_alert_vars"):
            self.reversal_alert_vars["long"].set("REVERSAL LONG: WAIT · chưa có dữ liệu")
            self.reversal_alert_vars["short"].set("REVERSAL SHORT: WAIT · chưa có dữ liệu")
        self._clear_analysis_metric_rows()
        self._refresh_trade_history()
        if hasattr(self, "trade_history_note_var"):
            self.trade_history_note_var.set("Đã xóa toàn bộ lịch sử vào lệnh ENGINE và FILLED.")
        self.analysis_status_var.set(
            "Đã xóa báo cáo phân tích + lịch sử vào lệnh · ảnh và dữ liệu capture/Key Levels được giữ nguyên")
        self.status.set(
            f"CLEAR DATA hoàn tất · {removed_reports} mục báo cáo và {removed_history_files}/2 file lịch sử đã xóa · "
            "không xóa ảnh chụp, dữ liệu OCR hoặc cấu hình ROI."
        )

    def _record_engine_trade_signal(self, report):
        """Persist READY trend setups and reversal plans; never label them as actual fills."""
        flow = (report or {}).get("flow") or {}
        reversals = (report or {}).get("reversal_setups") or {}
        radar = reversals.get("prediction_radar") or {}
        daily_swing = radar.get("daily_swing_cycle") or {}
        daily_alerts = App._dashboard_daily_alert_snapshot(daily_swing, radar)
        candidates = []
        primary = (report or {}).get("trade_setup") or {}
        primary_direction = str(primary.get("direction") or "").upper()
        primary_side = ("LONG" if primary_direction in ("LONG", "BULLISH") else
                        "SHORT" if primary_direction in ("SHORT", "BEARISH") else None)
        if (primary.get("status") == "READY_CONDITIONAL_ENTRY" and primary_side and
                not daily_setup_suppression_reason(primary_side, daily_alerts)):
            candidates.append((primary, "TREND"))
        for side in ("LONG", "SHORT"):
            item = reversals.get(side) or {}
            if daily_setup_suppression_reason(side, daily_alerts):
                continue
            for phase in ("early", "confirmed"):
                plan = item.get(phase) or {}
                if plan.get("status") == "EARLY_ENTRY_READY":
                    candidates.append((plan, phase.upper()))
        if not candidates:
            return False
        recorded_at = str(report.get("created_at_local") or datetime.now().astimezone().isoformat(timespec="seconds"))
        fields = [
            "recorded_at_local", "source", "direction", "entry", "stop_loss",
            "take_profit_1", "take_profit_2", "risk_reward_1", "btc_price_at_analysis",
            "setup_status", "setup_type", "flow_bias", "rule_score", "structure_status",
            "setup_key", "report_created_at"
        ]
        saved_any = False
        for setup, phase in candidates:
            direction = str(setup.get("direction") or "").upper()
            if direction not in ("BULLISH", "BEARISH", "LONG", "SHORT"):
                continue
            if any(setup.get(key) is None for key in ("entry", "stop_loss", "take_profit_1")):
                continue
            is_long = direction in ("BULLISH", "LONG")
            normalized_direction = "LONG" if is_long else "SHORT"
            if setup.get("entry_min") is not None and setup.get("entry_max") is not None:
                entry_text_type = f"ZONE_{setup.get('entry_min')}_{setup.get('entry_max')}"
            else:
                entry_text_type = str(setup.get("entry"))
            row_setup = dict(setup)
            row_setup["direction"] = "BULLISH" if is_long else "BEARISH"
            row_setup["setup_type"] = f"{setup.get('signal') or setup.get('setup_type') or 'REVERSAL'}_{phase}_{entry_text_type}"
            signature = engine_setup_signature(row_setup)
            row = {
                "recorded_at_local": recorded_at,
                "source": "REVERSAL_ENGINE" if phase != "TREND" else "ENGINE_SIGNAL",
                "direction": normalized_direction,
                "entry": setup.get("entry"),
                "stop_loss": setup.get("stop_loss"),
                "take_profit_1": setup.get("take_profit_1"),
                "take_profit_2": setup.get("take_profit_2"),
                "risk_reward_1": setup.get("risk_reward_1"),
                "btc_price_at_analysis": report.get("btc_price"),
                "setup_status": setup.get("status"),
                "setup_type": row_setup["setup_type"],
                "flow_bias": flow.get("bias"),
                "rule_score": flow.get("signal_score"),
                "structure_status": setup.get("trigger") or setup.get("structure_status"),
                "setup_key": signature,
                "report_created_at": report.get("created_at_local"),
            }
            try:
                saved = append_engine_signal_history(ENGINE_HISTORY_FILE, fields, row, dedupe_minutes=60)
                saved_any = saved_any or saved
            except Exception as exc:
                self.status.set(f"Không lưu được Engine signal {normalized_direction}/{phase}: {type(exc).__name__}: {exc}")
        if saved_any:
            self._refresh_trade_history()
        return saved_any

    def _refresh_trade_history(self):
        """Render latest Engine signals plus any legacy confirmed-fill records."""
        tree = getattr(self, "trade_history_tree", None)
        if tree is None:
            return
        try:
            tree.delete(*tree.get_children())
            rows = read_trade_history_rows(ENGINE_HISTORY_FILE, LEGACY_FILLED_ENTRIES_FILE, limit=500)
            for row in rows:
                stamp = row.get("recorded_at_local") or ""
                try:
                    dt = datetime.fromisoformat(str(stamp))
                    stamp_text = dt.astimezone().strftime("%d/%m %H:%M:%S") if dt.tzinfo else dt.strftime("%d/%m %H:%M:%S")
                except Exception:
                    stamp_text = str(stamp)[:19]
                def fmt(value):
                    try:
                        return f"{float(str(value).replace(',', '')):,.1f}"
                    except Exception:
                        return "—" if value in (None, "") else str(value)
                direction = str(row.get("direction") or "—").upper()
                source = row.get("source", "ENGINE")
                values = (stamp_text, source, direction, fmt(row.get("entry")), fmt(row.get("stop_loss")),
                          fmt(row.get("take_profit_1")), fmt(row.get("risk_reward_1")))
                tag = "FILLED" if source == "FILLED" else ("LONG_ENGINE" if direction in ("LONG", "BULLISH") else "SHORT_ENGINE")
                tree.insert("", "end", values=values, tags=(tag,))
            count = len(rows)
            self.trade_history_count_var.set(f"{count} bản ghi" if count else "0 bản ghi")
            if not rows:
                self.trade_history_note_var.set("Chưa có setup đủ điều kiện. Các trạng thái WAIT không được ghi vào lịch sử.")
            else:
                engine_count = sum(1 for item in rows if item.get("source") == "ENGINE")
                filled_count = sum(1 for item in rows if item.get("source") == "FILLED")
                self.trade_history_note_var.set(
                    f"ENGINE/REVERSAL: {engine_count} tín hiệu setup · FILLED: {filled_count} nhật ký khớp lệnh cũ. "
                    "Engine không gửi lệnh lên sàn."
                )
        except (tk.TclError, AttributeError, TypeError, ValueError) as exc:
            try:
                self.trade_history_note_var.set(f"Không tải được lịch sử: {type(exc).__name__}: {exc}")
            except Exception:
                pass

    def analyze_btc_now(self, silent=False):
        """Run the local rule engine only after all active metrics pass the QC gate."""
        if self._block_analysis_for_indicator_checks(silent=silent):
            return False
        try:
            report = BTCAnalysisEngine.analyze(self.indicators, self.liquidation_results,
                                               ohlc_data=getattr(self, "_capture_both_ohlc_data", None))
            source_audit = []
            audit_lines = ["BINANCE METRIC SOURCE AUDIT"]
            for metric_row in self.indicators:
                item = {
                    "id": metric_row.get("id"),
                    "name": metric_row.get("name"),
                    "source": metric_row.get("metric_source") or "BINANCE",
                    "basis": metric_row.get("source_basis") or "Binance REST market data",
                    "status": metric_row.get("source_status") or "UNKNOWN",
                    "as_of": metric_row.get("last_test_at"),
                    "period_status": metric_row.get("period_status"),
                    "period_start_at": metric_row.get("period_start_at"),
                    "period_end_at": metric_row.get("period_end_at"),
                    "period_progress_pct": metric_row.get("period_progress_pct"),
                    "error": metric_row.get("source_error"),
                }
                source_audit.append(item)
                audit_lines.append(
                    str(item["id"]) + " | " + str(item["source"]) + " | " +
                    str(item["status"]) + " | " + str(item["as_of"] or "NO_TIMESTAMP") +
                    (" | bucket=" + str(item["period_status"]) +
                     " | interval=" + str(item["period_start_at"]) + "→" + str(item["period_end_at"]) +
                     (" | progress=" + str(item["period_progress_pct"]) + "%" if item.get("period_progress_pct") is not None else "")
                     if item.get("period_status") else "") +
                    " | " + str(item["basis"])
                )
            audit_lines.append("HEATMAP SOURCE | COINGLASS | 24H / 3D / 7D")
            audit_lines.append("FLOW NOTE | CVD is base-asset period delta from closed 1m klines; Spot Taker Delta is quote-asset delta; not anchored cumulative CVD.")
            report["metric_source_audit"] = source_audit
            report["report_text"] = str(report.get("report_text") or "") + "\n\n" + "\n".join(audit_lines)
            ANALYSIS_REPORT_DIR.mkdir(parents=True, exist_ok=True)
            stamp = now_stamp()
            json_path = ANALYSIS_REPORT_DIR / f"btc_analysis_{stamp}.json"
            txt_path = ANALYSIS_REPORT_DIR / f"btc_analysis_{stamp}.txt"
            stored = dict(report)
            json_path.write_text(json.dumps(stored, ensure_ascii=False, indent=2), encoding="utf-8")
            txt_path.write_text(report["report_text"], encoding="utf-8")
            self.analysis_last_report = report
            self.analysis_report_paths = {"json": str(json_path), "txt": str(txt_path)}
            self._render_analysis_report(report)
            self._refresh_github_upload_buttons()
            self._record_engine_trade_signal(report)
            self.analysis_status_var.set(f"Đã lưu báo cáo · {json_path.name}")
            bias = report["flow"]["bias"]
            stage = report["flow"]["stage"]
            quality = report["data_quality"]["status"]
            score_text = report["flow"].get("signal_score_display") or "N/A"
            self.status.set(f"BTC Analysis: {bias} · {stage} · Score {score_text} · Data {quality} · lưu tại {ANALYSIS_REPORT_DIR}")
            try:
                self.main_notebook.select(self.analysis_page)
            except Exception:
                pass
            if bool(getattr(self, "auto_upload_report_var", None) and self.auto_upload_report_var.get()):
                self.upload_analysis_report_to_github(automatic=True)
            return True
        except Exception as exc:
            self.status.set(f"ANALYZE BTC lỗi: {type(exc).__name__}: {exc}")
            if not silent:
                messagebox.showerror("BTC ANALYSIS", f"Không thể phân tích dữ liệu hiện tại.\n{type(exc).__name__}: {exc}")
            return False

    def _render_analysis_report(self, report):
        bias = report["flow"]["bias"]
        stage = report["flow"]["stage"]
        quality = report["data_quality"]
        preliminary = report["flow"].get("preliminary_bias", "—")
        self.analysis_bias_var.set(f"BIAS: {bias} · PRELIMINARY: {preliminary}")
        self.analysis_stage_var.set(f"STAGE: {stage}")
        self.analysis_quality_var.set(
            f"DATA {quality['status']} · {quality.get('fresh_metrics', quality.get('fresh_parsed_indicators', 0))}/"
            f"{quality.get('expected_metrics', EXPECTED_INDICATOR_COUNT)} · LEVELS {quality['verified_liquidation_ranges']}/3"
        )
        setup = report.get("trade_setup") or {}
        self.trade_setup_vars["status"].set("SETUP: " + str(setup.get("status", "WAIT")))
        self.trade_setup_vars["direction"].set("Direction: " + str(setup.get("direction") or "—"))
        fmt_setup = lambda value: BTCAnalysisEngine._fmt_price(value) if value is not None else "—"
        self.trade_setup_vars["entry"].set("Entry: " + fmt_setup(setup.get("entry")))
        self.trade_setup_vars["stop"].set("SL: " + fmt_setup(setup.get("stop_loss")))
        self.trade_setup_vars["tp1"].set("TP1: " + fmt_setup(setup.get("take_profit_1")))
        self.trade_setup_vars["tp2"].set("TP2: " + fmt_setup(setup.get("take_profit_2")))
        self.trade_setup_vars["rr"].set("RR1: " + (str(setup.get("risk_reward_1")) if setup.get("risk_reward_1") is not None else "—"))
        self.trade_setup_vars["structure"].set("Structure: " + str(setup.get("structure_status", "—")))
        self.trade_setup_vars["reason"].set("Lifecycle: " + str(setup.get("lifecycle", "WAIT_SETUP")) + " · " + str(setup.get("reason", "—")))
        watch = report.get("near_liquidity_watch") or {}
        if hasattr(self, "near_liquidity_watch_var"):
            self.near_liquidity_watch_var.set(
                f"NEAR LIQUIDITY WATCH [{watch.get('state', 'UNKNOWN')}] · "
                f"{watch.get('message') or 'Chưa có dữ liệu.'}"
            )
            if hasattr(self, "near_liquidity_watch_label"):
                color = "#b45309" if watch.get("state") == "NEAR_LIQUIDITY" else "#8a5a16"
                self.near_liquidity_watch_label.configure(foreground=color)
        reversal = report.get("reversal_setups") or {}
        reversal_radar = reversal.get("prediction_radar") or {}
        daily_swing = reversal_radar.get("daily_swing_cycle") or {}
        daily_alerts = App._dashboard_daily_alert_snapshot(daily_swing, reversal_radar)
        def reversal_text(side, label):
            """Render each setup over short rows so Entry/SL/TP remain easy to scan."""
            item = reversal.get(side) or {}
            if not item.get("signal"):
                return (f"REVERSAL {label}: WAIT\n"
                        f"  Lý do: {item.get('reason') or reversal.get('reason') or 'chưa có sweep/reclaim hoặc CHoCH 15M'}")
            early = item.get("early") or {}
            confirmed = item.get("confirmed") or {}
            continuation = item.get("continuation") or {}
            expiry = item.get("expiry") or {}
            max_age = expiry.get('max_age_15m_bars', BTCAnalysisEngine.MAX_REVERSAL_EVENT_LIFETIME_BARS)
            age = expiry.get('event_age_15m_bars', item.get('event_age_15m_bars', 0))
            remaining = expiry.get('bars_remaining', 0)
            early_rr = early.get('risk_reward_1')
            confirmed_rr = confirmed.get('risk_reward_1')
            daily_gate = item.get("daily_turn_gate") or daily_setup_suppression_reason(side, daily_alerts)
            audit_prefix = f"AUDIT ONLY · SUPPRESSED BY {daily_gate} · RAW " if daily_gate else ""
            return "\n".join([
                f"REVERSAL {label} · {audit_prefix}{item.get('lifecycle', 'WAIT_SETUP')} · {item.get('signal')} @ {fmt_setup(item.get('level'))} ({item.get('level_source')})",
                f"  Ưu tiên: {('AUDIT ONLY · NOT ACTIVE' if daily_gate else '#' + str(item.get('priority_rank') or '—') + ' ' + str(item.get('priority_role', 'INACTIVE')))} · Hạn: {expiry.get('display_state', expiry.get('state', item.get('lifecycle', 'UNKNOWN')))} · event age {age}/{max_age} nến đóng sau event · eligible closes còn {remaining} (event candle = age 0)",
                f"  PLAN QUALITY: {('AUDIT ONLY · raw ' if daily_gate else '')}{item.get('plan_quality', item.get('execution_eligibility', 'UNASSESSED'))} · {item.get('watch_only_reason') or 'Kế hoạch TP/RR hợp lệ; Entry vẫn chờ trigger/retest.'}",
                f"  ENTRY READINESS: {('SUPPRESSED · NOT ACTIVE / NOT ENTRY · ' + daily_gate) if daily_gate else item.get('entry_readiness', 'UNASSESSED')}",
                f"  EARLY: {early.get('status', '—')} · plan {early.get('plan_quality', early.get('execution_status', '—'))} · readiness {early.get('entry_readiness', '—')} · Entry {fmt_setup(early.get('entry_min'))}–{fmt_setup(early.get('entry_max'))} · SL {fmt_setup(early.get('stop_loss'))}",
                f"    TP1 {fmt_setup(early.get('take_profit_1'))} · TP2 {fmt_setup(early.get('take_profit_2'))} · RR {early_rr if early_rr is not None else '—'}",
                f"    Điều kiện: {early.get('trigger') or 'Chưa có điều kiện retest.'}",
                f"  CONFIRMED: {confirmed.get('status', '—')} · plan {confirmed.get('plan_quality', confirmed.get('execution_status', '—'))} · readiness {confirmed.get('entry_readiness', '—')} · Trigger {fmt_setup(confirmed.get('entry'))} · Retest {fmt_setup(confirmed.get('retest_min'))}–{fmt_setup(confirmed.get('retest_max'))}",
                f"    SL {fmt_setup(confirmed.get('stop_loss'))} · TP1 {fmt_setup(confirmed.get('take_profit_1'))} · TP2 {fmt_setup(confirmed.get('take_profit_2'))} · RR {confirmed_rr if confirmed_rr is not None else '—'}",
                f"    Điều kiện: {confirmed.get('trigger') or 'Chưa có điều kiện xác nhận.'}",
                f"    TRIGGER AUDIT: {confirmed.get('trigger_confirmation_state', 'UNKNOWN')} · last 15M close {fmt_setup(confirmed.get('latest_closed_15m_close'))} · live ref {fmt_setup(confirmed.get('live_execution_reference'))} · break close {fmt_setup(confirmed.get('trigger_confirmation_candle_close'))}",
                f"  CONTINUATION: {continuation.get('status', 'NOT_AVAILABLE')} · Entry {fmt_setup(continuation.get('entry'))} · SL {fmt_setup(continuation.get('stop_loss'))} · TP1 {fmt_setup(continuation.get('take_profit_1'))} · RR live {continuation.get('risk_reward_1') if continuation.get('risk_reward_1') is not None else '—'}",
                f"    Điều kiện: {continuation.get('execution_reason') or 'Chỉ dùng khi trigger đã đóng xác nhận nhưng chưa có retest hợp lệ.'}",
                f"  Vô hiệu: {item.get('invalidation_reason') or item.get('reason') or '—'}",
            ])
        management = reversal.get("setup_management") or {}
        priority = management.get("active_setup_priority") or {}
        priority_distance = (f"{priority['distance_to_next_action_pct']:.2f}%"
                             if priority.get("distance_to_next_action_pct") is not None else "—")
        ranking_text = " → ".join(
            f"{item.get('rank')}.{item.get('side')} {item.get('role')} ({item.get('distance_to_next_action_pct') if item.get('distance_to_next_action_pct') is not None else '—'}%)"
            for item in (management.get("ranking") or [])
        ) or "Không có setup Armed"
        expiry_rows = []
        for side in ("LONG", "SHORT"):
            item = reversal.get(side) or {}
            if not item.get("signal"):
                continue
            expiry = item.get("expiry") or {}
            daily_gate = item.get("daily_turn_gate") or daily_setup_suppression_reason(side, daily_alerts)
            expiry_state = expiry.get("display_state", expiry.get("state", "WAIT"))
            bars_left = expiry.get("bars_remaining", 0)
            expiry_rows.append(
                f"{side} AUDIT ONLY · SUPPRESSED BY {daily_gate} · RAW EXPIRY {expiry_state} ({bars_left} bars left)"
                if daily_gate else f"{side} {expiry_state} ({bars_left} bars left)"
            )
        expiry_summary = " · ".join(expiry_rows) or "No event to expire"
        nearest = management.get("nearest_pre_alert") or {}
        nearest_label = BTCAnalysisEngine._pre_alert_display_label(nearest)
        nearest_text = (f"NEAREST {nearest_label}: {nearest.get('side')} {nearest.get('state')} · "
                        f"{fmt_setup(nearest.get('level'))} · {nearest.get('distance_pct'):.2f}%"
                        if nearest.get("side") and nearest.get("distance_pct") is not None else
                        "NEAREST OBSERVATION / PRE-REVERSAL ZONE: NONE")
        watch_only_text = ("WATCH-ONLY: " + ", ".join(x.get("side", "—") for x in (management.get("watch_only") or [])) +
                           " · no valid TP/RR" if management.get("watch_only") else "WATCH-ONLY: NONE")
        overlap_text = "OPPOSING PRE-ALERT OVERLAP: " + (" | ".join(
            f"{x.get('setup_side')} setup {fmt_setup(x.get('setup_level'))} ↔ {x.get('alert_side')} alert {fmt_setup(x.get('alert_level'))} · gap {x.get('gap_pct'):.3f}% · ZONE CONFLICT ONLY"
            for x in (management.get("opposing_pre_alert_overlaps") or [])) or "NONE")
        candidate_summary = []
        candidates_by_side = reversal.get("early_reversal_candidates") or {}
        for side in ("LONG", "SHORT"):
            pre_item = (reversal.get("pre_alerts") or {}).get(side) or {}
            cand_item = candidates_by_side.get(side) or {}
            if str(pre_item.get("state", "")).upper() == "PRE_REVERSAL_ALERT":
                candidate_summary.append(
                    f"{side}: " + BTCAnalysisEngine._pre_alert_candidate_explanation(pre_item, cand_item))
        manager_text = (
            f"ACTIVE SETUP PRIORITY: {priority.get('urgency_state', 'NORMAL')} · "
            f"{priority.get('side') or 'NONE'} · {priority.get('role', 'NONE')} · "
            f"next {priority.get('next_action', 'WAIT_NEW_EVENT')} · cách {priority_distance} · "
            f"rank {priority.get('score', 0)} · expiry penalty -{priority.get('expiry_priority_penalty', 0)}\n"
            f"CONFLICTING SETUPS: {'YES' if management.get('conflicting_setups') else 'NO'} · {ranking_text}\n"
            f"{nearest_text}\n{overlap_text}\n{watch_only_text}\nSETUP EXPIRY: {expiry_summary}"
            + (("\nPRE-ALERT ≠ ENTRY: " + " | ".join(candidate_summary)) if candidate_summary else "")
        )
        if hasattr(self, "setup_management_var"):
            self.setup_management_var.set(manager_text)
        pre_alerts = reversal.get("pre_alerts") or {}
        def pre_alert_text(side):
            pre = pre_alerts.get(side) or {}
            level = fmt_setup(pre.get("level"))
            distance = f"{pre['distance_pct']:.2f}%" if pre.get("distance_pct") is not None else "—"
            evidence = "; ".join(pre.get("evidence") or [])
            candle_evidence = ("N/A (thiếu/không hợp lệ OHLC)" if pre.get("candle_evidence_available") is False else
                               f"absorption {pre.get('absorption', False)} · exhaustion {pre.get('exhaustion', False)}")
            display_label = BTCAnalysisEngine._pre_alert_display_label(pre)
            audit_tag = daily_observation_zone_audit_label(side, daily_alerts)
            return (f"{display_label} {side}{audit_tag}: {pre.get('state', 'WAIT')} · vùng {level} · cách {distance} · "
                    f"total {pre.get('score', 0)}/100 · approach {pre.get('approach_score', '—')} · "
                    f"candle evidence {pre.get('reversal_evidence_score', '—')} · flow {pre.get('flow_context_score', '—')} · "
                    f"{candle_evidence} · {evidence}")
        if hasattr(self, "pre_reversal_vars"):
            self.pre_reversal_vars["long"].set(pre_alert_text("LONG"))
            self.pre_reversal_vars["short"].set(pre_alert_text("SHORT"))
        if hasattr(self, "reversal_alert_vars"):
            self.reversal_alert_vars["long"].set(reversal_text("LONG", "LONG"))
            self.reversal_alert_vars["short"].set(reversal_text("SHORT", "SHORT"))
        if setup.get("status") != "READY_CONDITIONAL_ENTRY":
            self.trade_history_note_var.set(
                f"Lượt mới nhất: {setup.get('status', 'WAIT')} · không ghi lệnh. Chỉ lưu khi Engine đạt READY_CONDITIONAL_ENTRY."
            )
        self._clear_analysis_metric_rows()
        for metric in report["metrics"]:
            raw = metric.get("display") or metric.get("raw") or "—"
            reading = metric.get("interpretation", "")
            age = metric.get("age_minutes")
            quality_text = metric.get("status", "MISSING")
            if metric.get("id") in (quality.get("cross_metric_issues") or {}):
                quality_text += " · QA: DUPLICATE CHECK"
            if age is not None:
                quality_text += f" · {age:.0f}m"
            self._append_analysis_metric_row(metric.get("name", metric.get("id", "")), raw, reading, quality_text)

        if hasattr(self, "market_detail_note_var"):
            fresh_count = sum(1 for metric in report.get("metrics", [])
                             if str(metric.get("status", "")).upper() in {"PARSED", "PARSED_COLOR", "MULTI_VALUE", "READY"})
            self.market_detail_note_var.set(
                f"{len(report.get('metrics', []))} metrics · {fresh_count} parsed/ready · thứ tự theo danh sách indicator gốc."
            )
        self.root.after_idle(self._update_analysis_metric_wraplengths)
        self._render_decision_dashboard(report)
        self._render_full_report_tab(report)

    def _render_full_report_tab(self, report):
        """Render the complete technical report only in the dedicated detail tab."""
        widget = getattr(self, "full_report_text", None)
        if widget is None or not widget.winfo_exists():
            return
        payload = str((report or {}).get("report_text") or "")
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", payload or "Chưa có báo cáo. Chạy ANALYZE để tạo Full Technical Report.")
        widget.configure(state="disabled")
        widget.yview_moveto(0)
        widget.xview_moveto(0)

    @staticmethod
    def _dashboard_cycle_snapshot(daily_swing):
        """Translate the 1D swing engine state into a readable market-location map."""
        daily = daily_swing or {}
        state = str(daily.get("state") or "WAIT_DAILY_OHLC").upper()
        labels = {
            "PREPARE_BREAKOUT_LONG": ("PREPARE", 0, "Chuẩn bị breakout tăng trong biên Daily."),
            "PREPARE_BREAKDOWN_SHORT": ("PREPARE", 0, "Chuẩn bị breakdown giảm trong biên Daily."),
            "RANGE_WATCH": ("RANGE", 0, "Daily còn trong vùng cân bằng; chờ phá biên."),
            "EARLY_BREAKOUT": ("BREAKOUT EARLY", 1, "Có dấu hiệu phá biên sớm; cần xác nhận đa khung."),
            "DAILY_BREAKOUT_CONFIRMED": ("BREAKOUT CONFIRMED", 1, "Daily đã đóng xác nhận phá biên; chờ 4H giữ và 1H retest."),
            "REVERSAL_PREPARE": ("REVERSAL WATCH", 5, "Đang có chuyển động ngược xu hướng Daily; chưa xác nhận đảo chiều Daily."),
            "COUNTER_TREND_BREAKOUT_WATCH": ("REVERSAL WATCH", 5, "Breakout ngược xu hướng Daily; chờ xác nhận cấu trúc."),
            "PULLBACK_WATCH": ("PULLBACK", 2, "Đang theo dõi nhịp hồi về vùng breakout."),
            "RETEST_HOLD_CONTINUATION": ("RETEST HOLD", 2, "Retest đang giữ; theo dõi nhịp tiếp diễn."),
            "TREND_ACTIVE": ("TREND ACTIVE", 3, "Xu hướng Daily đang hoạt động; chờ nhịp hồi để tham gia."),
            "CONTINUATION": ("CONTINUATION", 3, "Sóng tiếp diễn đang hoạt động."),
            "SECOND_LEG": ("SECOND LEG", 3, "Nhịp tiếp diễn thứ hai sau retest."),
            "EXHAUSTION_WATCH": ("EXHAUSTION", 4, "Có dấu hiệu suy yếu; theo dõi đảo chiều ngược xu hướng."),
            "REVERSAL_CONFIRMED": ("REVERSAL CONFIRMED", 5, "Đảo chiều Daily đã được xác nhận theo logic cấu trúc."),
            "FAILED_BREAKOUT": ("FAILED BREAKOUT", 5, "Breakout thất bại; đánh giá lại hướng đối diện."),
        }
        phase, index, explanation = labels.get(
            state, ("DATA / RANGE", 0, "Chưa đủ dữ liệu để xác định giai đoạn Daily.")
        )
        steps = ["PREPARE", "BREAKOUT", "RETEST", "CONTINUATION", "EXHAUSTION", "REVERSAL"]
        bias = str(daily.get("daily_bias") or "UNAVAILABLE").upper()
        direction = str(daily.get("direction") or "UNRESOLVED").upper()
        structure = daily.get("structure") or {}
        daily_structure_status = str(daily.get("daily_structure_status") or "UNAVAILABLE")
        daily_structure_bias = str(daily.get("daily_structure_bias") or "MIXED")
        ma_backdrop = str(daily.get("daily_ma_bias") or "UNAVAILABLE")
        daily_structure_broken = bool(daily.get("daily_structure_broken"))
        mixed_daily_structure = daily_structure_bias == "MIXED" and not daily_structure_broken
        assessment = daily.get("market_assessment") or build_trend_reversal_assessment(daily)
        if mixed_daily_structure:
            phase = "STRUCTURE MIXED · CONTEXT ONLY"
            index = -1
            macro = str(assessment.get("macro_regime_direction") or direction).upper()
            turn_map = daily.get("turning_points") or {}
            current_leg = str(turn_map.get("current_leg") or "").upper()
            leg_direction = "BULLISH" if current_leg == "UP" else "BEARISH" if current_leg == "DOWN" else "UNRESOLVED"
            explanation = (
                f"Macro regime {macro} chỉ là bối cảnh của cycle classifier; cấu trúc swing 1D đang MIXED. "
                f"CURRENT LEG {leg_direction} chỉ mô tả nhịp đang chạy; nếu nhịp này ngược xu hướng Daily theo macro cũ, "
                "chỉ coi là nhịp đối ứng, không phải xu hướng Daily đã xác nhận."
            )
            classifier_phase = labels.get(state, ("DATA / RANGE", 0, ""))[0]
            progress = (
                "CYCLE CONTEXT ONLY · " + " → ".join(steps)
                + f" · NOW: {classifier_phase} (CONTEXT ONLY)"
            )
        elif daily_structure_broken:
            phase = "STRUCTURE BROKEN · REASSESS"
            index = -1
            prior = daily_structure_bias if daily_structure_bias in ("BULLISH", "BEARISH") else direction
            turn_map = daily.get("turning_points") or {}
            current_leg = str(turn_map.get("current_leg") or "").upper()
            leg_direction = "BULLISH" if current_leg == "UP" else "BEARISH" if current_leg == "DOWN" else "UNRESOLVED"
            explanation = (
                f"1D structure {prior} đã BROKEN; cycle classifier cũ không còn là xu hướng Daily hiện hành. "
                f"CURRENT LEG {leg_direction} chỉ mô tả nhịp gần nhất trong lúc chờ cấu trúc mới."
            )
            progress = "STRUCTURE BROKEN · CYCLE STAGE NOT ACTIVE · " + " → ".join(steps)
        else:
            progress = " → ".join(f"[{item}]" if i == index else item for i, item in enumerate(steps))
        structure_text = (
            f"MTF · 1D {bias} [{daily_structure_status}/{daily_structure_bias}] | "
            f"4H {structure.get('4h', 'UNKNOWN')} | 1H {structure.get('1h', 'UNKNOWN')} | "
            f"15M {structure.get('15m', 'UNKNOWN')}"
        )
        def price_text(key):
            value = daily.get(key)
            return BTCAnalysisEngine._fmt_price(value) if value is not None else "—"
        context = (
            f"BIAS BASIS {daily.get('daily_bias_basis', '—')} · confidence {daily.get('daily_bias_confidence', '—')} · "
            f"SMA BACKDROP {ma_backdrop} · conflict {daily.get('daily_bias_conflict', False)} · "
            f"1D close {price_text('daily_close')} · SMA20 {price_text('sma20')} · "
            f"SMA50 {price_text('sma50')} · 20D {price_text('range_low')}–{price_text('range_high')} · "
            f"compression {daily.get('compression_ratio', '—')}x"
        )
        return {
            "title": (
                f"DAILY CYCLE · STRUCTURE MIXED · CYCLE PHASE {labels.get(state, ('DATA / RANGE', 0, ''))[0]} (CONTEXT ONLY) · "
                f"MACRO {assessment.get('macro_regime_direction', direction)} · "
                f"DAILY BIAS {bias} · {daily.get('score', 0)}/100"
                if mixed_daily_structure
                else (
                    f"DAILY CYCLE · STRUCTURE BROKEN · PRIOR {daily_structure_bias} INVALIDATED · "
                    f"DAILY BIAS {bias} · {daily.get('score', 0)}/100"
                    if daily_structure_broken
                    else f"DAILY CYCLE · {phase} · {direction} · DAILY BIAS {bias} · {daily.get('score', 0)}/100"
                )
            ),
            "explanation": explanation,
            "progress": f"CYCLE · {progress} · NOW: {phase}",
            "structure": structure_text,
            "context": context,
            "next": str(daily.get("next_action") or "Chờ tín hiệu Daily / intraday hợp lệ."),
        }

    @staticmethod
    def _dashboard_swing_progress_snapshot(daily_swing):
        """Summarize the current Daily swing leg and its lower-timeframe progression."""
        daily = daily_swing or {}
        state = str(daily.get("state") or "WAIT_DAILY_OHLC").upper()
        phase_labels = {
            "PREPARE_BREAKOUT_LONG": "PREPARE LONG · DAILY RANGE COMPRESSION",
            "PREPARE_BREAKDOWN_SHORT": "PREPARE SHORT · DAILY RANGE COMPRESSION",
            "RANGE_WATCH": "RANGE · WAIT FOR DAILY RANGE RESOLUTION",
            "EARLY_BREAKOUT": "EARLY BREAKOUT · DAILY CLOSE NOT CONFIRMED",
            "DAILY_BREAKOUT_CONFIRMED": "FIRST BREAKOUT · WAIT FOR RETEST",
            "COUNTER_TREND_BREAKOUT_WATCH": "COUNTER-TREND BREAKOUT · REVERSAL WATCH",
            "REVERSAL_PREPARE": "COUNTER-TREND REVERSAL · PREPARE",
            "REVERSAL_CONFIRMED": "DAILY REVERSAL · CONFIRMED",
            "TREND_ACTIVE": "ACTIVE DAILY TREND LEG",
            "PULLBACK_WATCH": "PULLBACK · WAIT FOR 4H REACTION",
            "RETEST_HOLD_CONTINUATION": "RETEST HOLD · CONTINUATION SETUP",
            "CONTINUATION": "ACTIVE CONTINUATION LEG",
            "SECOND_LEG": "SECOND LEG · POST-RETEST EXPANSION",
            "EXHAUSTION_WATCH": "EXHAUSTION · DO NOT CHASE",
            "FAILED_BREAKOUT": "FAILED BREAKOUT · REASSESS OPPOSITE SIDE",
        }
        phase = phase_labels.get(state, f"{state} · INSUFFICIENT CYCLE CONTEXT")
        structure = daily.get("structure") or {}
        bias = str(daily.get("daily_bias") or "UNKNOWN").upper()
        daily_structure_status = str(daily.get("daily_structure_status") or "UNAVAILABLE")
        daily_structure_bias = str(daily.get("daily_structure_bias") or "MIXED")
        daily_ma_bias = str(daily.get("daily_ma_bias") or "UNAVAILABLE")
        tf_text = (
            f"MTF · 1D {bias} [{daily_structure_status}/{daily_structure_bias}] | "
            f"4H {structure.get('4h', 'UNKNOWN')} | 1H {structure.get('1h', 'UNKNOWN')} | "
            f"15M {structure.get('15m', 'UNKNOWN')}"
        )
        bias_basis_text = (
            f"DAILY TREND BASIS · {daily.get('daily_bias_basis', 'LEGACY/UNAVAILABLE')} · "
            f"SMA BACKDROP {daily_ma_bias} · MA CONFLICT {daily.get('daily_bias_conflict', False)} · "
            f"1D STRUCTURE BROKEN {daily.get('daily_structure_broken', False)}"
        )
        turn_map = daily.get("turning_points") or {}
        confirmed_turns = turn_map.get("confirmed_turns") or []
        pivot_items = [f"{x.get('type')} {BTCAnalysisEngine._fmt_price(x.get('price'))}" for x in confirmed_turns[-4:]]
        pivot_text = "1D PIVOTS · " + (" → ".join(pivot_items) if pivot_items else "chưa có pivot xác nhận")
        current_leg = str(turn_map.get("current_leg") or "UNRESOLVED")
        active_extreme = turn_map.get("active_extreme") or {}
        extension_pct = float(turn_map.get("live_extension_pct") or 0)
        extension_direction = str(turn_map.get("live_extension_direction") or "").upper()
        if active_extreme and extension_pct > 0 and extension_direction in ("ABOVE", "BELOW"):
            extreme_name = "HIGH" if extension_direction == "ABOVE" else "LOW"
            active_text = (f"ACTIVE {current_leg} LEG · LAST CLOSED 1D {extreme_name} "
                           f"{BTCAnalysisEngine._fmt_price(active_extreme.get('price'))} · "
                           f"LIVE {extension_direction} +{extension_pct:.2f}% · DAILY CLOSE NOT CONFIRMED")
        elif active_extreme:
            active_text = (f"ACTIVE {current_leg} LEG · LAST CLOSED 1D {active_extreme.get('type', '—')} "
                           f"{BTCAnalysisEngine._fmt_price(active_extreme.get('price'))} · "
                           f"retracement {turn_map.get('retracement_pct', 0)}%")
        else:
            active_text = f"ACTIVE DAILY LEG · {current_leg}"
        assessment = daily.get("market_assessment") or build_trend_reversal_assessment(daily)
        trend_strength = str(assessment.get("trend_strength") or "UNRESOLVED")
        trend_direction = str(assessment.get("trend_direction") or "UNRESOLVED")
        reversal_risk = str(assessment.get("reversal_risk") or "UNAVAILABLE")
        reversal_side = str(assessment.get("reversal_side") or "—")
        assessment_line = (
            f"TREND STRENGTH · {trend_strength} {trend_direction} "
            f"{assessment.get('trend_strength_score', 0)}/100 · "
            f"REVERSAL RISK · {reversal_risk} {reversal_side} "
            f"{assessment.get('reversal_risk_score', 0)}/100"
        )
        turn_candidate = turn_map.get("candidate") or {}
        turn_candidate_state = str(turn_candidate.get("state") or "NO_ACTIVE_TURN").upper()
        turn_candidate_text = (f"TURN RADAR · {turn_candidate.get('side') or '—'} {turn_candidate_state} · {turn_candidate.get('score', 0)}/100" if turn_candidate_state not in ("NO_ACTIVE_TURN", "WAIT_DATA") else "TURN RADAR · NO ACTIVE REVERSAL CANDIDATE")
        intraday = daily.get("intraday_breakout") or {}
        intraday_state = str(intraday.get("state") or "UNKNOWN").upper()
        intraday_direction = str(intraday.get("direction") or "UNRESOLVED").upper()
        intraday_tf = str(intraday.get("timeframe") or "UNKNOWN").upper()
        if intraday_state in ("UNKNOWN", "NO_RECENT_BREAKOUT", "UNRESOLVED"):
            intraday_text = "INTRADAY BREAKOUT · NONE / NOT CONFIRMED"
        else:
            intraday_text = f"INTRADAY BREAKOUT · {intraday_tf} {intraday_direction} · {intraday_state}"
        retest_text = "RETEST OBSERVED" if daily.get("retest_detected") else "RETEST NOT YET DETECTED"
        exhaustion_text = "EXHAUSTION WARNING" if daily.get("exhaustion_warning") else "NO EXHAUSTION WARNING"
        age = daily.get("event_age_1d_bars")
        age_text = f"{age} daily bars since event" if age is not None else "no active Daily breakout age"
        detail = "\n".join((
            assessment_line,
            tf_text,
            bias_basis_text,
            intraday_text,
            pivot_text,
            active_text,
            f"{turn_candidate_text} · {retest_text} · {exhaustion_text} · {age_text}",
        ))
        lane = str(daily.get("entry_lane") or "UNKNOWN")
        next_action = str(assessment.get("next_action") or daily.get("next_action") or "Chờ dữ liệu Daily và cấu trúc đa khung.")
        next_text = f"NEXT SWING STEP · {next_action} · EXECUTION LANE {lane}"
        return {"phase": phase, "detail": detail, "next": next_text, "assessment": assessment}

    @staticmethod
    def _dashboard_side_lane_snapshot(side, structural=None, candidate=None, pre_alert=None, daily_alerts=None):
        """Render a directional lane while keeping counter-Daily setups audit-only."""
        side = str(side or "").upper()
        structural = structural or {}
        candidate = candidate or {}
        pre_alert = pre_alert or {}
        suppression_reason = daily_setup_suppression_reason(side, daily_alerts)
        candidate_state = str(candidate.get("state") or "WAIT").upper()
        structural_state = str(structural.get("signal") or structural.get("lifecycle") or "NO_ACTIVE_SETUP").upper()
        alert_state = str(pre_alert.get("state") or pre_alert.get("status") or "NO_PRE_ALERT").upper()
        score = pre_alert.get("score", 0)
        alert_level = pre_alert.get("level")
        alert_text = (
            f"PRE-ALERT {alert_state} · {BTCAnalysisEngine._fmt_price(alert_level)} · {score}/100 · NOT ENTRY"
            if alert_level is not None else f"PRE-ALERT {alert_state}"
        )
        if suppression_reason and alert_state not in ("", "NO_PRE_ALERT", "WAIT"):
            alert_text += f" · COUNTER-TREND WATCH · ENTRY GATE LOCKED BY {suppression_reason}"
        def price_text(value):
            return BTCAnalysisEngine._fmt_price(value) if value is not None else "—"
        trigger = candidate.get("entry_trigger")
        invalidation = candidate.get("invalidation")
        tp1 = candidate.get("take_profit_1")
        tp2 = candidate.get("take_profit_2")
        rr = candidate.get("risk_reward_1")
        levels = (
            f"MICRO TRIGGER {price_text(trigger)} · INVALIDATION {price_text(invalidation)} · "
            f"TP1 {price_text(tp1)} · TP2 {price_text(tp2)} · RR {rr if rr is not None else '—'}"
        )
        if suppression_reason:
            lane_state = f"COUNTER-TREND WATCH · ENTRY GATE LOCKED BY {suppression_reason} · RAW {structural_state}"
            next_condition = (
                "Cảnh báo và plan gốc vẫn hiển thị để theo dõi diễn biến đối diện; "
                "Daily Gate khóa việc xếp Active Setup và cấp Entry. "
                "Chỉ đánh giá lại khi Daily context được cập nhật hoặc xuất hiện sự kiện cấu trúc mới."
            )
            return {
                "title": f"{side} · COUNTER-TREND WATCH · ENTRY GATE LOCKED BY {suppression_reason}",
                "state": lane_state,
                "levels": "PLAN CONTEXT ONLY / NOT ENTRY · RAW PLAN " + levels,
                "alert": alert_text,
                "next": next_condition,
            }
        if candidate_state in ("INVALIDATED", "EXPIRED"):
            levels = "HISTORICAL / INACTIVE · " + levels
        if candidate_state == "EARLY_CANDIDATE_TRIGGERED":
            lane_state = "MICRO TRIGGER ĐÃ ĐƯỢC NẾN 15M ĐÓNG XÁC NHẬN · CHƯA PHẢI ENTRY READY"
            next_condition = "Bước kế tiếp: chờ retest riêng, giữ đúng hướng và kiểm tra Entry Permission; không đuổi giá."
        elif candidate_state == "OBSERVATION_ZONE":
            lane_state = "ĐÃ CÓ PHẢN ỨNG · CHƯA VƯỢT MICRO TRIGGER"
            next_condition = "Chờ nến 15M đóng vượt micro trigger; vùng quan sát chưa phải tín hiệu vào lệnh."
        elif candidate_state in ("INVALIDATED", "EXPIRED"):
            lane_state = f"CANDIDATE {candidate_state}"
            next_condition = "Không dùng candidate cũ; chờ sự kiện và phản ứng thanh khoản mới."
        elif structural.get("signal"):
            lane_state = f"STRUCTURE {structural_state} · ENTRY {structural.get('entry_readiness') or 'WAIT'}"
            confirmed = structural.get("confirmed") or {}
            next_condition = str(confirmed.get("trigger") or structural.get("reason") or "Tiếp tục kiểm tra retest và Entry Permission.")
        elif candidate_state not in ("WAIT", "WAIT_OHLC_WARMUP", "WATCH_ONLY_NO_VALID_TP", "BLOCKED_NO_COMMON_OHLC"):
            lane_state = f"EARLY CANDIDATE · {candidate_state}"
            next_condition = str(candidate.get("reason") or "Chờ điều kiện kích hoạt tiếp theo.")
        elif alert_level is not None:
            lane_state = f"PRE-ALERT ONLY · {alert_state} · NOT ENTRY"
            evidence = pre_alert.get("evidence") or []
            next_condition = (
                "Điều kiện tiếp theo: phản ứng tại vùng + sweep/reclaim hoặc failed break + CHoCH 15M + flow hỗ trợ."
                + (f" Evidence: {'; '.join(str(x) for x in evidence[:2])}" if evidence else "")
            )
        else:
            lane_state = "CHƯA CÓ SETUP ĐỦ ĐIỀU KIỆN"
            next_condition = "Theo dõi sweep/reclaim, absorption hoặc breakout/retest mới trên 15M/1H."
        headline = (
            f"{side} · STRUCTURE {structural_state} · EARLY CANDIDATE {candidate_state}"
        )
        return {
            "title": headline,
            "state": lane_state,
            "levels": levels,
            "alert": alert_text,
            "next": next_condition,
        }

    @staticmethod
    def _dashboard_column_count(width):
        """Use stacked cards when two side-by-side panels would become too narrow."""
        try:
            width = int(width)
        except (TypeError, ValueError, OverflowError):
            width = 0
        return 1 if width < 920 else 2

    def _on_dashboard_canvas_resize(self, event):
        """Keep the embedded dashboard content equal to the visible canvas width."""
        try:
            self.dashboard_canvas.itemconfigure(
                self.dashboard_content_window, width=max(1, int(event.width)),
            )
            self.root.after_idle(self._update_dashboard_compact_layout)
            self.root.after_idle(self._update_dashboard_compact_wraplengths)
        except (tk.TclError, AttributeError, TypeError, ValueError):
            pass

    def _update_dashboard_compact_layout(self, _event=None):
        """Switch between two columns and stacked cards based on the actual viewport width."""
        try:
            columns = getattr(self, "dashboard_columns", None)
            entry_card = getattr(self, "dashboard_entry_card", None)
            alert_card = getattr(self, "dashboard_alert_card", None)
            if columns is None or entry_card is None or alert_card is None:
                return
            width = int(columns.winfo_width())
            if width <= 1:
                canvas = getattr(self, "dashboard_canvas", None)
                width = max(1, int(canvas.winfo_width()) - 24) if canvas is not None else width
            column_count = self._dashboard_column_count(width)
            if getattr(self, "_dashboard_layout_columns", None) == column_count:
                return
            self._dashboard_layout_columns = column_count
            if column_count == 1:
                columns.columnconfigure(0, weight=1, uniform="")
                columns.columnconfigure(1, weight=0, uniform="")
                entry_card.grid_configure(row=0, column=0, sticky="ew", padx=0, pady=(0, 8))
                alert_card.grid_configure(row=1, column=0, sticky="ew", padx=0, pady=0)
            else:
                columns.columnconfigure(0, weight=1, uniform="dashboard_decision")
                columns.columnconfigure(1, weight=1, uniform="dashboard_decision")
                entry_card.grid_configure(row=0, column=0, sticky="nsew", padx=(0, 6), pady=0)
                alert_card.grid_configure(row=0, column=1, sticky="nsew", padx=(6, 0), pady=0)
            self.root.after_idle(self._update_dashboard_compact_wraplengths)
        except (tk.TclError, AttributeError, TypeError, ValueError):
            pass

    def _update_dashboard_compact_wraplengths(self, _event=None):
        """Wrap all dashboard text to the current card/header width, including narrow windows."""
        try:
            for attribute in ("dashboard_entry_wrap_labels", "dashboard_radar_wrap_labels"):
                for label in getattr(self, attribute, []):
                    if label.winfo_exists():
                        width = max(72, int(label.master.winfo_width()) - 34)
                        label.configure(wraplength=width)
            dashboard_content = getattr(self, "dashboard_content", None)
            if dashboard_content is not None:
                header_width = max(72, int(dashboard_content.winfo_width()) - 28)
                for label in getattr(self, "dashboard_header_wrap_labels", []):
                    if label.winfo_exists():
                        label.configure(wraplength=header_width)
        except (tk.TclError, AttributeError, TypeError, ValueError):
            pass

    @staticmethod
    def _dashboard_entry_trade_snapshot(report):
        """Return only executable, fully validated Entry plans; alerts/watch-only plans are excluded."""
        report = report or {}
        entries = []
        reversals = report.get("reversal_setups") or {}
        reversal_radar = reversals.get("prediction_radar") or {}
        daily_swing = reversal_radar.get("daily_swing_cycle") or {}
        daily_alerts = App._dashboard_daily_alert_snapshot(daily_swing, reversal_radar)
        trend = report.get("trade_setup") or {}
        if (str(trend.get("status") or "").upper() == "READY_CONDITIONAL_ENTRY" and
                trend.get("daily_alignment_status") == "ALIGNED" and
                str(trend.get("direction") or "").upper() == str(trend.get("daily_bias") or "").upper() and
                all(trend.get(key) is not None for key in ("entry", "stop_loss", "take_profit_1"))):
            raw_direction = str(trend.get("direction") or "").upper()
            side = "LONG" if raw_direction in ("LONG", "BULLISH") else "SHORT" if raw_direction in ("SHORT", "BEARISH") else "—"
            if side in ("LONG", "SHORT") and not daily_setup_suppression_reason(side, daily_alerts):
                entries.append({
                    "title": f"{side} · TREND TRADE · 1D ALIGNED",
                    "state": "ENTRY PLAN READY · DAILY ALIGNED · CONDITIONAL · NOT AN ORDER",
                    "entry": trend.get("entry"), "entry_min": trend.get("entry_min"),
                    "entry_max": trend.get("entry_max"), "stop": trend.get("stop_loss"),
                    "tp1": trend.get("take_profit_1"), "tp2": trend.get("take_profit_2"),
                    "rr": trend.get("risk_reward_1"), "note": trend.get("reason") or "Flow, cấu trúc và RR đã qua cổng setup.",
                })

        for side in ("LONG", "SHORT"):
            item = reversals.get(side) or {}
            if daily_setup_suppression_reason(side, daily_alerts) or item.get("daily_entry_permission") is False:
                continue
            if str(item.get("entry_readiness") or "").upper() != "ENTRY_READY":
                continue
            for phase, ready_status in (
                ("early", "EARLY_ENTRY_READY"),
                ("confirmed", "CONFIRMED_ENTRY_READY"),
                ("continuation", "CONTINUATION_ENTRY_READY"),
            ):
                plan = item.get(phase) or {}
                if plan.get("daily_entry_permission") is False:
                    continue
                status = str(plan.get("status") or "").upper()
                if status != ready_status:
                    continue
                if any(plan.get(key) is None for key in ("stop_loss", "take_profit_1")):
                    continue
                entry_value = plan.get("entry")
                if entry_value is None and plan.get("entry_min") is None:
                    continue
                daily_bias = str(item.get("daily_bias") or "UNAVAILABLE").upper()
                daily_alignment = str(item.get("daily_alignment") or "DAILY_BIAS_UNAVAILABLE").upper()
                if daily_alignment == "COUNTER_TREND_REVERSAL":
                    daily_tag = f"COUNTER-TREND REVERSAL · DAILY BIAS {daily_bias}"
                elif daily_alignment == "WITH_DAILY_TREND":
                    daily_tag = f"REVERSAL WITH DAILY TREND · DAILY BIAS {daily_bias}"
                else:
                    daily_tag = "REVERSAL · DAILY BIAS UNAVAILABLE"
                route_label = "CONTINUATION" if phase == "continuation" else phase.upper()
                entries.append({
                    "title": f"{side} · REVERSAL {route_label}",
                    "state": f"{ready_status} · {daily_tag} · ENTRY PERMISSION CONFIRMED · LIVE RR RECHECKED · NOT AN ORDER",
                    "entry": entry_value, "entry_min": plan.get("entry_min"),
                    "entry_max": plan.get("entry_max"), "stop": plan.get("stop_loss"),
                    "tp1": plan.get("take_profit_1"), "tp2": plan.get("take_profit_2"),
                    "rr": plan.get("risk_reward_1"),
                    "note": (str(plan.get("trigger") or item.get("reason") or
                                 "Entry đã vượt qua trigger/retest/permission gates.") +
                             f" · {daily_tag}"),
                })
                break

        if entries:
            blocks = []
            for entry in entries[:2]:
                entry_value = entry.get("entry")
                if entry.get("entry_min") is not None or entry.get("entry_max") is not None:
                    lo = entry.get("entry_min") if entry.get("entry_min") is not None else entry_value
                    hi = entry.get("entry_max") if entry.get("entry_max") is not None else entry_value
                    entry_text = (BTCAnalysisEngine._fmt_price(lo) if lo == hi else
                                  f"{BTCAnalysisEngine._fmt_price(lo)}–{BTCAnalysisEngine._fmt_price(hi)}")
                else:
                    entry_text = BTCAnalysisEngine._fmt_price(entry_value)
                parts = [
                    f"ENTRY {entry_text}",
                    f"SL {BTCAnalysisEngine._fmt_price(entry.get('stop'))}",
                    f"TP1 {BTCAnalysisEngine._fmt_price(entry.get('tp1'))}",
                ]
                if entry.get("tp2") is not None:
                    parts.append(f"TP2 {BTCAnalysisEngine._fmt_price(entry.get('tp2'))}")
                if entry.get("rr") is not None:
                    parts.append(f"RR {entry.get('rr')}R")
                blocks.append({
                    "title": entry["title"], "state": entry["state"],
                    "levels": " · ".join(parts), "note": str(entry.get("note") or ""),
                })
            return {
                "has_entry": True,
                "title": "  |  ".join(item["title"] for item in blocks),
                "state": " · ".join(item["state"] for item in blocks),
                "levels": " · ".join(item["levels"] for item in blocks),
                "note": " · ".join(item["note"] for item in blocks),
            }

        reasons = []
        if trend.get("status"):
            reasons.append(f"TREND · {trend.get('status')}: {trend.get('reason') or 'chưa qua Entry gate'}")
        for side in ("LONG", "SHORT"):
            item = reversals.get(side) or {}
            if item.get("signal") or item.get("entry_readiness"):
                reason = (
                    item.get("daily_gate_reason") if item.get("daily_entry_permission") is False
                    else item.get("watch_only_reason") or item.get("reason") or item.get("entry_readiness")
                )
                reasons.append(f"{side} · {item.get('signal') or item.get('entry_readiness')} · {reason}")
        daily_gate_notes = []
        for side in ("LONG", "SHORT"):
            gate_reason = daily_setup_suppression_reason(side, daily_alerts)
            if gate_reason:
                daily_gate_notes.append(f"{side} · AUDIT ONLY · SUPPRESSED BY {gate_reason}")
        trend_direction = str(trend.get("direction") or "").upper()
        trend_side = ("LONG" if trend_direction in ("LONG", "BULLISH") else
                      "SHORT" if trend_direction in ("SHORT", "BEARISH") else None)
        if (trend_side and str(trend.get("status") or "").upper() == "READY_CONDITIONAL_ENTRY"
                and daily_setup_suppression_reason(trend_side, daily_alerts)):
            gate_note = (f"{trend_side} TREND TRADE · AUDIT ONLY · SUPPRESSED BY "
                         f"{daily_setup_suppression_reason(trend_side, daily_alerts)}")
            if gate_note not in daily_gate_notes:
                daily_gate_notes.append(gate_note)
        note_parts = daily_gate_notes + [str(value) for value in reasons[:2] if value]
        note = " | ".join(note_parts) or (
            "Chưa có Entry vượt qua đủ trigger, retest, flow và live-price gates."
        )
        return {
            "has_entry": False, "title": "NO ACTIVE ENTRY",
            "state": "WAIT · Không có setup vượt qua toàn bộ Entry / SL / TP / permission gates.",
            "levels": "ENTRY — · SL — · TP1 — · TP2 — · RR —",
            "note": note,
        }

    @staticmethod
    def _dashboard_active_setup_snapshot(report):
        """Return the current structural setup and its expiry for visible dashboard display."""
        report = report or {}
        reversal = report.get("reversal_setups") or {}
        management = reversal.get("setup_management") or {}
        radar = reversal.get("prediction_radar") or {}
        daily_swing = radar.get("daily_swing_cycle") or {}
        daily_alerts = App._dashboard_daily_alert_snapshot(daily_swing, radar)
        suppressed = {
            side: (
                (reversal.get(side) or {}).get("daily_gate_reason")
                or daily_setup_suppression_reason(side, daily_alerts)
            )
            for side in ("LONG", "SHORT")
            if (reversal.get(side) or {}).get("signal") and (
                (reversal.get(side) or {}).get("daily_entry_permission") is False
                or daily_setup_suppression_reason(side, daily_alerts)
            )
        }
        priority = management.get("active_setup_priority") or {}
        preferred_side = str(priority.get("side") or "").upper()
        preferred_item = reversal.get(preferred_side) or {}
        if (daily_setup_suppression_reason(preferred_side, daily_alerts)
                or preferred_item.get("daily_entry_permission") is False):
            preferred_side = ""
        active_item = reversal.get(preferred_side) if preferred_side in ("LONG", "SHORT") else None

        def is_terminal(item):
            item = item or {}
            expiry = item.get("expiry") or {}
            lifecycle = str(item.get("lifecycle") or item.get("signal") or "").upper()
            expiry_state = str(expiry.get("display_state") or expiry.get("state") or "").upper()
            return lifecycle in {"EXPIRED", "INVALIDATED", "TARGET_REACHED_BEFORE_ENTRY"} or expiry_state in {"EXPIRED", "INVALIDATED", "TARGET_REACHED_BEFORE_ENTRY"}

        if not active_item or not active_item.get("signal") or is_terminal(active_item):
            setup_candidates = [
                (side, reversal.get(side) or {})
                for side in ("LONG", "SHORT")
                if (reversal.get(side) or {}).get("signal")
                and (reversal.get(side) or {}).get("daily_entry_permission") is not False
                and not daily_setup_suppression_reason(side, daily_alerts)
            ]
            preferred_candidate = next(
                ((side, item) for side, item in setup_candidates if not is_terminal(item)), None
            )
            preferred_side, active_item = (
                preferred_candidate or (setup_candidates[0] if setup_candidates else ("—", {}))
            )

        active_item = active_item or {}
        confirmed = active_item.get("confirmed") or {}
        early = active_item.get("early") or {}
        expiry = active_item.get("expiry") or {}
        signal_status = str(
            active_item.get("lifecycle") or active_item.get("signal") or "NO_ACTIVE_SETUP"
        ).upper()
        expiry_state = str(
            expiry.get("display_state") or expiry.get("state") or signal_status
        ).upper()
        terminal_state = next(
            (state for state in ("TARGET_REACHED_BEFORE_ENTRY", "EXPIRED", "INVALIDATED")
             if state == signal_status or state == expiry_state), None
        )
        if terminal_state:
            signal_status = terminal_state

        entry_permission = (
            active_item.get("entry_readiness")
            or (report.get("trade_setup") or {}).get("status")
            or "WAIT"
        )
        early_path_readiness = (
            active_item.get("early_entry_readiness") or early.get("entry_readiness")
            or early.get("status") or "—"
        )
        if early.get("daily_entry_permission") is False:
            early_path_readiness = "DAILY GATE BLOCKED · " + str(early.get("daily_gate_reason") or "EARLY_PATH_NOT_PERMITTED")
        confirmed_path_readiness = (
            active_item.get("confirmed_entry_readiness") or confirmed.get("entry_readiness")
            or confirmed.get("status") or "—"
        )
        if confirmed.get("daily_entry_permission") is False:
            confirmed_path_readiness = "DAILY GATE BLOCKED · " + str(confirmed.get("daily_gate_reason") or "CONFIRMED_PATH_NOT_PERMITTED")
        if terminal_state:
            entry_permission = "INACTIVE"

        confirmed_daily_allowed = confirmed.get("daily_entry_permission") is not False
        trigger_state = (
            (confirmed.get("trigger_confirmation_state") or "NOT_CONFIRMED")
            if confirmed_daily_allowed else
            "DAILY_GATE_BLOCKED · " + str(confirmed.get("daily_gate_reason") or "CONFIRMED_PATH_NOT_PERMITTED")
        )
        trigger_closed = bool(
            confirmed_daily_allowed and (
                confirmed.get("trigger_closed_15m_confirmed")
                or trigger_state == "CLOSED_15M_CONFIRMED"
            )
        )
        trigger_retest = bool(confirmed_daily_allowed and confirmed.get("trigger_retest_confirmed"))
        if not terminal_state:
            if trigger_closed and not trigger_retest and signal_status != "ENTRY_READY":
                signal_status = "TRIGGERED_WAIT_RETEST"
            elif (trigger_closed and trigger_retest
                  and not confirmed.get("entry_permission_confirmed", True)
                  and signal_status != "ENTRY_READY"):
                signal_status = "TRIGGERED_WAIT_PERMISSION"

        trigger_display = (
            f"{trigger_state} · HISTORICAL" if terminal_state and trigger_closed else trigger_state
        )
        fmt = BTCAnalysisEngine._fmt_price
        levels = []
        trigger = confirmed.get("entry") if confirmed_daily_allowed else None
        retest_min = confirmed.get("retest_min") if confirmed_daily_allowed else None
        retest_max = confirmed.get("retest_max") if confirmed_daily_allowed else None
        stop = (confirmed.get("stop_loss") if confirmed_daily_allowed else None) or early.get("stop_loss")
        tp1 = (confirmed.get("take_profit_1") if confirmed_daily_allowed else None) or early.get("take_profit_1")
        tp2 = (confirmed.get("take_profit_2") if confirmed_daily_allowed else None) or early.get("take_profit_2")
        rr = confirmed.get("risk_reward_1") if confirmed_daily_allowed else None
        if rr is None:
            rr = early.get("risk_reward_1")
        if trigger is not None:
            levels.append(f"CONFIRMED TRIGGER {fmt(trigger)}")
        if retest_min is not None or retest_max is not None:
            low = retest_min if retest_min is not None else retest_max
            high = retest_max if retest_max is not None else retest_min
            levels.append(f"RETEST {fmt(low)}–{fmt(high)}")
        if stop is not None:
            levels.append(f"SL {fmt(stop)}")
        if tp1 is not None:
            levels.append(f"TP1 {fmt(tp1)}")
        if rr is not None:
            levels.append(f"RR {rr}R")

        if terminal_state and preferred_side in ("LONG", "SHORT"):
            title = (
                f"LAST SETUP · HISTORICAL · {preferred_side} · "
                f"{active_item.get('signal') or active_item.get('priority_role') or 'STRUCTURAL SETUP'} · "
                f"{terminal_state}"
            )
        else:
            title = (
                f"{preferred_side} · {active_item.get('signal') or active_item.get('priority_role') or 'NO ACTIVE SETUP'}"
                if preferred_side in ("LONG", "SHORT") else "NO ACTIVE STRUCTURAL SETUP"
            )
        if terminal_state == "TARGET_REACHED_BEFORE_ENTRY":
            state = "TP1 REACHED BEFORE ENTRY · MISSED MOVE · SETUP INACTIVE"
        elif terminal_state == "EXPIRED":
            state = "EXPIRED · SETUP INACTIVE"
        elif terminal_state == "INVALIDATED":
            state = "INVALIDATED · SETUP INACTIVE"
        elif signal_status == "ENTRY_READY":
            ready_path = str(active_item.get("priority_path") or "ENTRY").upper()
            state = f"{ready_path} ENTRY READY · REVALIDATE LIVE PRICE"
        elif signal_status == "TRIGGERED_WAIT_RETEST":
            state = "TRIGGER CONFIRMED · WAIT SEPARATE RETEST"
        elif signal_status == "TRIGGERED_WAIT_PERMISSION":
            state = "RETEST DONE · WAIT ENTRY PERMISSION"
        elif active_item.get("signal"):
            state = "SETUP ARMED · WAIT 15M TRIGGER"
        else:
            state = "NO STRUCTURAL SETUP · PRE-ALERT ONLY"

        expiry_age = expiry.get("event_age_15m_bars")
        expiry_max = expiry.get(
            "max_age_15m_bars", BTCAnalysisEngine.MAX_REVERSAL_EVENT_LIFETIME_BARS
        )
        expiry_remaining = expiry.get(
            "eligible_closed_bars_remaining", expiry.get("bars_remaining")
        )
        if expiry_state == "LAST_ELIGIBLE_BAR" or expiry.get("expires_on_next_15m_close"):
            expiry_text = f"LAST ELIGIBLE BAR · {expiry_age}/{expiry_max} · EXPIRES NEXT 15M CLOSE"
        elif expiry_state == "TARGET_REACHED_BEFORE_ENTRY":
            expiry_text = "TP1 REACHED BEFORE ENTRY · MISSED MOVE · SETUP INACTIVE"
        elif expiry_state == "EXPIRED":
            expiry_text = "EXPIRED · SETUP INACTIVE"
        elif expiry_state == "INVALIDATED":
            expiry_text = "INVALIDATED · SETUP INACTIVE"
        elif expiry_age is not None:
            expiry_text = f"ACTIVE · {expiry_age}/{expiry_max} · {expiry_remaining if expiry_remaining is not None else 0} CLOSES LEFT"
        else:
            expiry_text = "EXPIRY · —"

        if terminal_state == "TARGET_REACHED_BEFORE_ENTRY":
            setup_reason = "TP1 đã bị chạm trước Entry hợp lệ. Đây là nhịp đã lỡ; không đuổi giá và không dùng lại Entry/SL/TP cũ. Chờ sự kiện cấu trúc mới."
        elif terminal_state == "EXPIRED":
            setup_reason = "Setup hết hạn. Bỏ kế hoạch cũ; chờ tín hiệu mới."
        elif terminal_state == "INVALIDATED":
            setup_reason = "Setup bị vô hiệu. Không dùng lại Entry cũ."
        elif signal_status == "TRIGGERED_WAIT_RETEST":
            setup_reason = (
                "Bước tiếp theo: chờ retest riêng và nến 15M giữ đúng hướng. Không đuổi giá. "
                f"EARLY {early_path_readiness} · CONFIRMED {confirmed_path_readiness}."
            )
        elif signal_status == "TRIGGERED_WAIT_PERMISSION":
            setup_reason = "Retest đã có; chờ flow và Entry Permission xác nhận."
        elif active_item.get("signal"):
            setup_reason = (
                "Chờ điều kiện Entry còn được Daily cho phép; "
                f"EARLY {early_path_readiness} · CONFIRMED {confirmed_path_readiness}. "
                "Nhánh bị Daily gate khóa chỉ được giữ để audit."
            )
        else:
            setup_reason = "Chưa có setup cấu trúc. Pre-alert chỉ để quan sát."

        if not active_item.get("signal"):
            title = "NO ACTIVE STRUCTURAL SETUP"
            state = "NO ACTIVE SETUP · PRE-ALERT ONLY"
            levels_text = "Chưa có Trigger / Retest / SL / TP hợp lệ."
            expiry_text = "EXPIRY · —"
            if suppressed:
                suppressed_text = " · ".join(f"{side} AUDIT ONLY · SUPPRESSED BY {reason}" for side, reason in suppressed.items())
                title += " · DAILY GATE"
                state = "DAILY TURN GATE · NO COUNTER-DIRECTION ACTIVE SETUP"
                setup_reason = f"Setup gốc vẫn được giữ trong Full Report để audit: {suppressed_text}. Không ưu tiên và không cấp Entry."
            else:
                setup_reason = "Chưa có setup cấu trúc; chỉ theo dõi pre-alert."
        else:
            levels_text = "   ·   ".join(levels) if levels else "Chưa có Trigger / Retest / SL / TP hợp lệ."
            if terminal_state and levels:
                levels_text = "HISTORICAL / INACTIVE PLAN · " + levels_text

        return {
            "side": preferred_side,
            "title": title,
            "state": state,
            "levels": levels_text,
            "expiry": expiry_text,
            "expiry_state": expiry_state,
            "expiry_urgent": expiry_state in {"LAST_ELIGIBLE_BAR", "EXPIRED", "INVALIDATED", "TARGET_REACHED_BEFORE_ENTRY"},
            "show": bool(active_item.get("signal")),
            "note": setup_reason,
        }

    @staticmethod
    def _dashboard_daily_alert_snapshot(daily_swing, radar):
        """Return only currently active 1D warnings; intraday radar never becomes a 1D breakout."""
        daily = daily_swing or {}
        radar = radar or {}
        turn_map = daily.get("turning_points") or {}
        turn_candidate = turn_map.get("candidate") or {}
        current_leg = str(turn_map.get("current_leg") or "UNRESOLVED").upper()
        major = radar.get("major_reversal") or {}
        daily_state = str(daily.get("state") or "UNKNOWN").upper()
        daily_bias = str(daily.get("daily_bias") or "UNKNOWN").upper()
        daily_direction = str(daily.get("direction") or "UNRESOLVED").upper()
        active_extreme = turn_map.get("active_extreme") or {}
        alerts = {}

        def fmt_price(value):
            return BTCAnalysisEngine._fmt_price(value) if value is not None else "—"

        def row(title, state, detail, direction=None, direction_unresolved=False, gate_reason=None):
            return {
                "title": title, "state": state, "detail": detail, "active": True,
                "direction": (str(direction).upper() if direction else None),
                "direction_unresolved": bool(direction_unresolved),
                "gate_reason": gate_reason,
            }

        def reversal_watch(side, leg):
            radar_side = major.get(side) or {}
            candidate_state = str(turn_candidate.get("state") or "NO_ACTIVE_TURN").upper()
            candidate_side = str(turn_candidate.get("side") or "").upper()
            radar_state = str(radar_side.get("state") or "UNKNOWN").upper()
            eligible_radar = radar_state in (
                "PRECURSOR_WATCH", "REVERSAL_BUILDING", "AT_ZONE_REVERSAL_BUILDING",
                "NEAR_ZONE_REVERSAL_BUILDING", "AT_ZONE_NO_REACTION_WATCH",
                "AT_ZONE_REACTION_WATCH", "REVERSAL_CONFIRMED", "REVERSAL_PREPARE"
            )
            eligible_turn = candidate_side == side and candidate_state in (
                "PRECURSOR_WATCH", "EARLY_REVERSAL_CANDIDATE"
            )
            location_matches = current_leg == leg
            if not location_matches or not (eligible_turn or eligible_radar):
                return None
            level = radar_side.get("level")
            if level is None:
                level = active_extreme.get("price")
            if level is None:
                return None
            score = max(
                int(radar_side.get("score") or 0),
                int(turn_candidate.get("score") or 0) if candidate_side == side else 0,
            )
            distance = radar_side.get("distance_pct")
            detail = f"Vùng {fmt_price(level)}"
            if distance is not None:
                detail += f" · cách {float(distance):.2f}%"
            detail += f" · score {score}/100 · Daily leg {current_leg} · RADAR ONLY"
            warning_state = (
                "PRECURSOR WATCH · CHƯA XÁC NHẬN ĐỈNH 1D · NOT ENTRY"
                if radar_state == "PRECURSOR_WATCH" else
                "NEAR-ZONE REVERSAL BUILDING · CHƯA CHẠM POOL · NOT ENTRY"
                if radar_state == "NEAR_ZONE_REVERSAL_BUILDING" else
                "AT-ZONE TOUCH · CHƯA CÓ REJECTION/EXHAUSTION · NOT ENTRY"
                if radar_state == "AT_ZONE_NO_REACTION_WATCH" else
                "AT-ZONE REACTION WATCH · CHƯA ĐỦ BẰNG CHỨNG BUILDING · NOT ENTRY"
                if radar_state == "AT_ZONE_REACTION_WATCH" else
                "AT-ZONE REVERSAL BUILDING · CHỜ XÁC NHẬN CẤU TRÚC · NOT ENTRY"
                if radar_state in ("AT_ZONE_REVERSAL_BUILDING", "REVERSAL_BUILDING") else
                "EARLY REVERSAL WARNING · NOT ENTRY"
            )
            alert_title = (
                "TOP PRECURSOR · SHORT WATCH" if side == "SHORT" and radar_state == "PRECURSOR_WATCH" else
                "BOTTOM PRECURSOR · LONG WATCH" if side == "LONG" and radar_state == "PRECURSOR_WATCH" else
                "TOP REVERSAL WATCH · SHORT" if side == "SHORT" else
                "BOTTOM REVERSAL WATCH · LONG"
            )
            if radar_state == "PRECURSOR_WATCH":
                interaction = str(radar_side.get("zone_interaction_state") or "NEAR_ZONE_ONLY").upper()
                warning_state = (
                    "PRECURSOR WATCH · TOP · CHƯA CHẠM ZONE · CHƯA XÁC NHẬN ĐỈNH 1D · NOT ENTRY"
                    if side == "SHORT" and interaction == "NEAR_ZONE_ONLY" else
                    "PRECURSOR WATCH · BOTTOM · CHƯA CHẠM ZONE · CHƯA XÁC NHẬN ĐÁY 1D · NOT ENTRY"
                    if side == "LONG" and interaction == "NEAR_ZONE_ONLY" else
                    "PRECURSOR WATCH · TOP · CHỜ REACTION TẠI ZONE · CHƯA XÁC NHẬN ĐỈNH 1D · NOT ENTRY"
                    if side == "SHORT" else "PRECURSOR WATCH · BOTTOM · CHỜ REACTION TẠI ZONE · CHƯA XÁC NHẬN ĐÁY 1D · NOT ENTRY"
                )
            return row(
                alert_title,
                warning_state, detail,
                direction=("BEARISH" if side == "SHORT" else "BULLISH"),
                gate_reason=("1D TOP PRECURSOR" if side == "SHORT" and radar_state == "PRECURSOR_WATCH" else
                             "1D BOTTOM PRECURSOR" if side == "LONG" and radar_state == "PRECURSOR_WATCH" else
                             "1D TOP TURN" if side == "SHORT" else "1D BOTTOM TURN"),
            )

        liquidity_turn = daily.get("liquidity_turn_radar") or {}

        def liquidity_reversal_watch(side):
            key = "TOP" if side == "SHORT" else "BOTTOM"
            turn = liquidity_turn.get(key) if isinstance(liquidity_turn.get(key), dict) else {}
            turn_state = str(turn.get("state") or "").upper()
            eligible = (
                ("EARLY_TOP_CANDIDATE", "TOP_REVERSAL_SETUP_CONFIRMED")
                if side == "SHORT" else
                ("EARLY_BOTTOM_CANDIDATE", "BOTTOM_REVERSAL_SETUP_CONFIRMED")
            )
            if turn_state not in eligible or not turn.get("effort_at_zone"):
                return None
            level = turn.get("level")
            if level is None:
                return None
            distance = turn.get("distance_pct")
            score = int(turn.get("score") or 0)
            is_setup = turn_state.endswith("SETUP_CONFIRMED")
            if side == "SHORT":
                title = "TOP REVERSAL SETUP · SHORT" if is_setup else "TOP EARLY CANDIDATE · SHORT"
                direction, gate_reason = "BEARISH", "1D TOP"
                state_label = (
                    "REVERSAL SETUP · 4H/1H + FLOW · PIVOT 1D CHƯA XÁC NHẬN"
                    if is_setup else
                    "EARLY TOP CANDIDATE · 15M EFFORT/RESULT PROXY AT LIQUIDITY · NOT 1D PIVOT"
                )
            else:
                title = "BOTTOM REVERSAL SETUP · LONG" if is_setup else "BOTTOM EARLY CANDIDATE · LONG"
                direction, gate_reason = "BULLISH", "1D BOTTOM"
                state_label = (
                    "REVERSAL SETUP · 4H/1H + FLOW · PIVOT 1D CHƯA XÁC NHẬN"
                    if is_setup else
                    "EARLY BOTTOM CANDIDATE · 15M EFFORT/RESULT PROXY AT LIQUIDITY · NOT 1D PIVOT"
                )
            detail = f"Vùng {fmt_price(level)} · score {score}/100 · effort 15M tại vùng"
            if distance is not None:
                detail += f" · cách giá {float(distance):.2f}%"
            detail += (
                f" · reaction age {turn.get('reaction_age_1d_bars')}D"
                f" · CVD conflict {bool((turn.get('flow_support') or {}).get('conflict'))}"
                " · cảnh báo đảo chiều, không tự cấp Entry."
            )
            return row(title, state_label, detail, direction=direction, gate_reason=gate_reason)

        # Prioritize the actual 15M-at-zone liquidity turn over a generic precursor.
        top = liquidity_reversal_watch("SHORT") or reversal_watch("SHORT", "UP")
        bottom = liquidity_reversal_watch("LONG") or reversal_watch("LONG", "DOWN")
        if top:
            alerts["top"] = top
        if bottom:
            alerts["bottom"] = bottom

        # The Daily range watch is built from closed 1D candles and is independent
        # from the 1H/4H compression radar. Show the exact price threshold in advance.
        daily_watch = daily.get("breakout_watch") or {}
        watch_status = str(daily_watch.get("status") or "").upper()
        watch_direction = str(daily_watch.get("direction") or "UNRESOLVED").upper()
        if watch_status in ("PRE_BREAKOUT_WATCH", "TRIGGER_TOUCHED_WAIT_1D_CLOSE"):
            trigger_long = daily_watch.get("trigger_long")
            trigger_short = daily_watch.get("trigger_short")
            compression = daily_watch.get("compression_ratio")
            if watch_direction == "BULLISH" and trigger_long is not None:
                crossed = watch_status == "TRIGGER_TOUCHED_WAIT_1D_CLOSE"
                state = "TRIGGER REACHED · WAIT 1D CLOSE" if crossed else "EARLY ALERT · BREAK ABOVE"
                detail = (
                    f"Giá breakout tăng: nến 1D phải đóng trên {fmt_price(trigger_long)}"
                    f" · compression {compression}x · chưa phải Entry."
                )
                alerts["breakout"] = row(
                    "BREAKOUT · DAILY 1D", state, detail,
                    direction="BULLISH", gate_reason="1D BULLISH BREAKOUT",
                )
            elif watch_direction == "BEARISH" and trigger_short is not None:
                crossed = watch_status == "TRIGGER_TOUCHED_WAIT_1D_CLOSE"
                state = "TRIGGER REACHED · WAIT 1D CLOSE" if crossed else "EARLY ALERT · BREAK BELOW"
                detail = (
                    f"Giá breakdown giảm: nến 1D phải đóng dưới {fmt_price(trigger_short)}"
                    f" · compression {compression}x · chưa phải Entry."
                )
                alerts["breakout"] = row(
                    "BREAKOUT · DAILY 1D", state, detail,
                    direction="BEARISH", gate_reason="1D BEARISH BREAKDOWN",
                )
            elif trigger_long is not None and trigger_short is not None:
                detail = (
                    f"Chờ nến 1D đóng trên {fmt_price(trigger_long)} hoặc dưới "
                    f"{fmt_price(trigger_short)} · compression {compression}x · hướng chưa rõ."
                )
                alerts["breakout"] = row(
                    "BREAKOUT · DAILY 1D", "EARLY ALERT · TWO-SIDED RANGE WATCH", detail,
                    direction="UNRESOLVED", direction_unresolved=True,
                    gate_reason="DAILY BREAKOUT DIRECTION UNRESOLVED",
                )

        # Backward-compatible prepare/confirmed states; never infer Daily breakout
        # from the separate intraday (1H/4H) prediction radar.
        elif daily_state == "PREPARE_BREAKOUT_LONG" and daily.get("trigger_long") is not None:
            trigger = daily.get("trigger_long")
            alerts["breakout"] = row(
                "BREAKOUT · DAILY 1D", "EARLY ALERT · BREAK ABOVE",
                f"Giá breakout tăng: nến 1D phải đóng trên {fmt_price(trigger)} · chờ xác nhận, chưa phải Entry.",
                direction="BULLISH", gate_reason="1D BULLISH BREAKOUT",
            )
        elif daily_state == "PREPARE_BREAKDOWN_SHORT" and daily.get("trigger_short") is not None:
            trigger = daily.get("trigger_short")
            alerts["breakout"] = row(
                "BREAKOUT · DAILY 1D", "EARLY ALERT · BREAK BELOW",
                f"Giá breakdown giảm: nến 1D phải đóng dưới {fmt_price(trigger)} · chờ xác nhận, chưa phải Entry.",
                direction="BEARISH", gate_reason="1D BEARISH BREAKDOWN",
            )
        elif daily_state in ("DAILY_BREAKOUT_CONFIRMED", "REVERSAL_CONFIRMED"):
            level = daily.get("breakout_level") or (
                daily.get("trigger_long") if daily_direction == "BULLISH" else daily.get("trigger_short")
            )
            alerts["breakout"] = row(
                "BREAKOUT · DAILY 1D", "1D BREAKOUT CONFIRMED · WAIT RETEST",
                f"{daily_direction} · Daily close đã phá range tại {fmt_price(level)}; chờ 4H hold / 1H retest.",
                direction=(daily_direction if daily_direction in ("BULLISH", "BEARISH") else "UNRESOLVED"),
                direction_unresolved=daily_direction not in ("BULLISH", "BEARISH"),
                gate_reason=(f"1D {daily_direction} BREAKOUT" if daily_direction in ("BULLISH", "BEARISH")
                             else "DAILY BREAKOUT DIRECTION UNRESOLVED"),
            )
        elif daily_state == "FAILED_BREAKOUT":
            level = daily.get("breakout_level")
            alerts["breakout"] = row(
                "BREAKOUT · DAILY 1D", "FAILED 1D BREAKOUT · REASSESS",
                f"{daily_direction} · giá đóng trở lại range quanh {fmt_price(level)}; đánh giá hướng ngược lại.",
                direction="UNRESOLVED", direction_unresolved=True,
                gate_reason="DAILY BREAKOUT DIRECTION UNRESOLVED",
            )

        active_continuation_states = {
            "TREND_ACTIVE", "CONTINUATION", "SECOND_LEG", "RETEST_HOLD_CONTINUATION",
        }
        current_leg = str(turn_map.get("current_leg") or "UNRESOLVED").upper()
        if daily_state in active_continuation_states and daily_bias == "BULLISH" and daily_direction == "BULLISH":
            if current_leg == "DOWN":
                alerts["bull_continue"] = row(
                    "ĐIỀU CHỈNH TRONG XU HƯỚNG TĂNG · 1D",
                    "COUNTER-TREND PULLBACK · DAILY BULLISH",
                    f"Leg DOWN · Daily bias BULLISH · chờ kết thúc nhịp điều chỉnh và xác nhận tiếp diễn tăng; "
                    f"Daily close {fmt_price(daily.get('daily_close'))}.",
                    direction="BULLISH", gate_reason="1D BULLISH TREND",
                )
            else:
                alerts["bull_continue"] = row(
                    "TĂNG TIẾP DIỄN · 1D", "ACTIVE · BULLISH DAILY CONTINUATION",
                    f"Leg {current_leg} · Daily close {fmt_price(daily.get('daily_close'))} · "
                    f"next {daily.get('entry_lane') or 'wait pullback'}",
                    direction="BULLISH", gate_reason="1D BULLISH TREND",
                )
        elif daily_state in active_continuation_states and daily_bias == "BEARISH" and daily_direction == "BEARISH":
            if current_leg == "UP":
                alerts["bear_continue"] = row(
                    "HỒI TRONG XU HƯỚNG GIẢM · 1D",
                    "COUNTER-TREND PULLBACK · DAILY BEARISH",
                    f"Leg UP · Daily bias BEARISH · chờ kết thúc nhịp hồi và xác nhận tiếp diễn giảm; "
                    f"Daily close {fmt_price(daily.get('daily_close'))}.",
                    direction="BEARISH", gate_reason="1D BEARISH TREND",
                )
            else:
                alerts["bear_continue"] = row(
                    "GIẢM TIẾP DIỄN · 1D", "ACTIVE · BEARISH DAILY CONTINUATION",
                    f"Leg {current_leg} · Daily close {fmt_price(daily.get('daily_close'))} · "
                    f"next {daily.get('entry_lane') or 'wait pullback'}",
                    direction="BEARISH", gate_reason="1D BEARISH TREND",
                )

        return alerts

    @staticmethod
    def _dashboard_trade_preparation_snapshot(report):
        """Aggregate every active alert into directional PREPARE guidance, never Entry permission."""
        report = report or {}
        reversal = report.get("reversal_setups") or {}
        radar = reversal.get("prediction_radar") or {}
        daily = radar.get("daily_swing_cycle") or {}
        flow = report.get("flow") or {}
        liquidation = report.get("liquidation") or {}
        daily_alerts = App._dashboard_daily_alert_snapshot(daily, radar)

        lanes = {
            "LONG": {"sources": [], "zones": [], "triggers": [], "invalidations": [], "actions": [], "gates": [], "items": []},
            "SHORT": {"sources": [], "zones": [], "triggers": [], "invalidations": [], "actions": [], "gates": [], "items": []},
        }

        def fmt(value):
            return BTCAnalysisEngine._fmt_price(value) if value is not None else None

        def unique_append(target, value):
            value = str(value or "").strip()
            if value and value not in target:
                target.append(value)

        def add(side, source, zone=None, trigger=None, invalidation=None, action=None,
                gates=None, priority_score=None):
            side = str(side or "").upper()
            if side not in lanes:
                return
            lane = lanes[side]
            source_text = str(source or "")
            source_upper = source_text.upper()
            # Lower rank = more actionable: structural setup, intraday reversal alert,
            # Daily turn, nearby liquidity, breakout/trend context, then generic context.
            if source_upper.startswith("STRUCTURAL"):
                priority_rank = 0
            elif source_upper.startswith("INTRADAY PRE REVERSAL ALERT") or source_upper.startswith("INTRADAY PRE ALERT"):
                priority_rank = 1
            elif source_upper.startswith("1D SẮP ĐỈNH") or source_upper.startswith("1D SẮP ĐÁY"):
                priority_rank = 2
            elif "NEAR UPPER LIQUIDITY" in source_upper or "NEAR LOWER LIQUIDITY" in source_upper:
                priority_rank = 3
            elif "BREAKOUT" in source_upper or "TREND SETUP" in source_upper:
                priority_rank = 4
            else:
                priority_rank = 5
            try:
                score_value = float(priority_score) if priority_score is not None else 0.0
            except (TypeError, ValueError, OverflowError):
                score_value = 0.0
            lane["items"].append({
                "source": source_text, "zone": zone, "trigger": trigger,
                "invalidation": invalidation, "priority_rank": priority_rank,
                "score": score_value,
            })
            unique_append(lane["sources"], source)
            unique_append(lane["zones"], zone)
            unique_append(lane["triggers"], trigger)
            unique_append(lane["invalidations"], invalidation)
            unique_append(lane["actions"], action)
            for gate in (gates or []):
                unique_append(lane["gates"], gate)

        def zone_text(item):
            if not isinstance(item, dict):
                return fmt(item)
            low = item.get("min_price", item.get("price", item.get("level")))
            high = item.get("max_price", low)
            if low is None:
                return None
            if high is None or high == low:
                return fmt(low)
            return f"{fmt(low)}–{fmt(high)}"

        # 1D major-turn warnings: prep the reversal direction, but require a fresh
        # sweep/rejection or reclaim + closed 15M structure before any Entry process.
        major = radar.get("major_reversal") or {}
        turn_map = daily.get("turning_points") or {}
        active_extreme = turn_map.get("active_extreme") or {}
        for alert_key, side, label, action in (
            ("top", "SHORT", "1D SẮP ĐỈNH / SHORT TURN",
             "Chờ quét vùng đỉnh/short-liquidity rồi bị từ chối; cần nến 15M đóng tạo CHoCH giảm và flow hỗ trợ."),
            ("bottom", "LONG", "1D SẮP ĐÁY / LONG TURN",
             "Chờ quét vùng đáy/long-liquidity rồi reclaim; cần nến 15M đóng tạo CHoCH tăng và flow hỗ trợ."),
        ):
            if alert_key not in daily_alerts:
                continue
            item = major.get(side) or {}
            level = item.get("level")
            if level is None:
                level = active_extreme.get("price")
            turn_candidate = turn_map.get("candidate") or {}
            invalidation = item.get("invalidation")
            if invalidation is None and str(turn_candidate.get("side") or "").upper() == side:
                invalidation = turn_candidate.get("invalidation")
            add(side, label, zone=fmt(level), trigger=action,
                invalidation=(f"hypothesis {fmt(invalidation)}" if invalidation is not None else None),
                action=action,
                gates=["Không vào chỉ vì gần vùng; cần nến 15M đóng xác nhận, retest riêng và Spot/Futures flow hỗ trợ."])

        # Daily breakout/breakdown alerts. A two-sided range watch prepares both
        # paths explicitly; an intraday breakout is never promoted to a Daily alert.
        breakout_alert = daily_alerts.get("breakout")
        if breakout_alert:
            watch = daily.get("breakout_watch") or {}
            watch_status = str(watch.get("status") or "").upper()
            direction = str(watch.get("direction") or daily.get("direction") or "UNRESOLVED").upper()
            if watch_status == "FAILED_BREAKOUT":
                direction = "BEARISH" if direction == "BULLISH" else "BULLISH" if direction == "BEARISH" else "UNRESOLVED"
            trigger_long = watch.get("trigger_long", daily.get("trigger_long"))
            trigger_short = watch.get("trigger_short", daily.get("trigger_short"))
            invalidation = watch.get("invalidation", daily.get("invalidation"))
            if direction in ("BULLISH", "LONG"):
                add("LONG", "DAILY BREAKOUT / 1D", zone=fmt(trigger_long),
                    trigger=(f"Nến 1D đóng trên {fmt(trigger_long)}; sau đó cần 4H hold + 1H retest và 15M trigger."
                             if trigger_long is not None else
                             "Chờ nến 1D đóng xác nhận breakout, sau đó 4H hold + 1H retest."),
                    invalidation=(f"hypothesis {fmt(invalidation)}" if invalidation is not None else None),
                    action="Chuẩn bị Long theo breakout Daily; không mua đuổi khi chỉ chạm trigger.")
            elif direction in ("BEARISH", "SHORT"):
                add("SHORT", "DAILY BREAKDOWN / 1D", zone=fmt(trigger_short),
                    trigger=(f"Nến 1D đóng dưới {fmt(trigger_short)}; sau đó cần 4H acceptance + 1H retest thất bại và 15M trigger."
                             if trigger_short is not None else
                             "Chờ nến 1D đóng xác nhận breakdown, sau đó 4H acceptance + 1H retest."),
                    invalidation=(f"hypothesis {fmt(invalidation)}" if invalidation is not None else None),
                    action="Chuẩn bị Short theo breakdown Daily; không Short đuổi khi chỉ chạm trigger.")
            else:
                if trigger_long is not None:
                    add("LONG", "TWO-SIDED DAILY RANGE WATCH", zone=fmt(trigger_long),
                        trigger=f"Nến 1D đóng trên {fmt(trigger_long)}, sau đó 4H hold + 1H retest.",
                        action="Chỉ chuẩn bị Long nếu breakout phía trên được Daily xác nhận.")
                if trigger_short is not None:
                    add("SHORT", "TWO-SIDED DAILY RANGE WATCH", zone=fmt(trigger_short),
                        trigger=f"Nến 1D đóng dưới {fmt(trigger_short)}, sau đó 4H acceptance + 1H retest.",
                        action="Chỉ chuẩn bị Short nếu breakdown phía dưới được Daily xác nhận.")

        # Daily continuation and second/third-leg warnings map to pullback preparation,
        # not late entries at the current extreme.
        for alert_key, side, label in (
            ("bull_continue", "LONG", "1D BULLISH CONTINUATION"),
            ("bear_continue", "SHORT", "1D BEARISH CONTINUATION"),
        ):
            if alert_key in daily_alerts:
                close = daily.get("daily_close")
                add(side, label, zone=(f"Daily close context {fmt(close)}" if close is not None else None),
                    trigger=("Chờ pullback về cấu trúc 4H/1H, nến 1H giữ hướng và 15M tạo trigger tiếp diễn."
                             if side == "LONG" else
                             "Chờ hồi lên cấu trúc 4H/1H, nến 1H bị từ chối và 15M tạo trigger tiếp diễn."),
                    invalidation=(f"Daily hypothesis {fmt(daily.get('invalidation'))}"
                                  if daily.get("invalidation") is not None else None),
                    action="Ưu tiên chờ pullback/retest cho leg tiếp theo; không đuổi theo nến Daily đã mở rộng.")

        # Intraday breakout lifecycle: include early break, retest, continuation and
        # second-leg alerts as preparations while preserving the Daily context label.
        lifecycle = radar.get("breakout_lifecycle") or {}
        lifecycle_state = str(lifecycle.get("state") or "").upper()
        lifecycle_direction = str(lifecycle.get("direction") or "").upper()
        if lifecycle_direction in ("BULLISH", "BEARISH") and lifecycle_state in {
            "EARLY_BREAKOUT", "CONFIRMED_BREAKOUT", "BREAKOUT_HOLDING",
            "RETEST_IN_PROGRESS", "RETEST_HOLD_CONTINUATION",
            "BREAKOUT_CONTINUATION", "SECOND_LEG",
        }:
            side = "LONG" if lifecycle_direction == "BULLISH" else "SHORT"
            tf = str(lifecycle.get("timeframe") or "intraday").upper()
            level = lifecycle.get("breakout_level")
            trigger = lifecycle.get("trigger")
            invalidation = lifecycle.get("invalidation")
            add(side, f"{tf} {lifecycle_state.replace('_', ' ')}",
                zone=(fmt(level) if level is not None else None),
                trigger=(f"Giữ/retest {fmt(level)} rồi có nến 15M xác nhận tiếp diễn."
                         if level is not None else
                         "Chờ retest vùng breakout và nến 15M đóng xác nhận tiếp diễn."),
                invalidation=(f"hypothesis {fmt(invalidation)}" if invalidation is not None else None),
                action=(f"Breakout {tf} là tín hiệu intraday; kiểm tra Daily alignment trước khi nâng cấp."))

        # Independent reversal pre-alerts and structural setups. Preserve exact
        # micro-trigger / invalidation values where the engine actually produced them.
        pre_alerts = reversal.get("pre_alerts") or {}
        early_candidates = reversal.get("early_reversal_candidates") or {}
        for side in ("LONG", "SHORT"):
            pre = pre_alerts.get(side) or {}
            pre_state = str(pre.get("state") or "").upper()
            if pre_state in ("PRE_REVERSAL_ALERT", "PRE_ALERT", "OBSERVATION_ZONE", "WATCHING"):
                candidate = early_candidates.get(side) or {}
                level = pre.get("level")
                micro = candidate.get("entry_trigger")
                invalidation = candidate.get("invalidation", pre.get("invalidation"))
                action = (
                    "Tại vùng cần sweep/reclaim + CHoCH tăng 15M; sau đó retest và flow xác nhận."
                    if side == "LONG" else
                    "Tại vùng cần sweep/rejection + CHoCH giảm 15M; sau đó retest và flow xác nhận."
                )
                if micro is not None:
                    action += f" Micro trigger theo engine: {fmt(micro)} (candidate, chưa phải Entry)."
                add(side, f"INTRADAY {pre_state.replace('_', ' ')}",
                    zone=fmt(level),
                    trigger=(f"Sweep/rejection + CHoCH giảm 15M; micro trigger {fmt(micro)} cần nến 15M đóng; chờ retest + flow."
                             if micro is not None and side == "SHORT" else
                             f"Sweep/reclaim + CHoCH tăng 15M; micro trigger {fmt(micro)} cần nến 15M đóng; chờ retest + flow."
                             if micro is not None else action),
                    invalidation=(f"invalidation ref {fmt(invalidation)}" if invalidation is not None else None),
                    action=action,
                    gates=["PRE-ALERT/OBSERVATION chưa phải reversal xác nhận; cần retest riêng và Entry Permission."],
                    priority_score=pre.get("score"))

            structural = reversal.get(side) or {}
            signal = str(structural.get("signal") or "").upper()
            lifecycle_state = str(structural.get("lifecycle") or signal or "").upper()
            expiry = structural.get("expiry") or {}
            expiry_state = str(expiry.get("state") or expiry.get("display_state") or "").upper()
            if signal and lifecycle_state not in ("EXPIRED", "INVALIDATED") and expiry_state not in ("EXPIRED", "INVALIDATED"):
                early = structural.get("early") or {}
                confirmed = structural.get("confirmed") or {}
                entry_low, entry_high = early.get("entry_min"), early.get("entry_max")
                entry_zone = None
                if entry_low is not None or entry_high is not None:
                    entry_zone = f"{fmt(entry_low if entry_low is not None else entry_high)}–{fmt(entry_high if entry_high is not None else entry_low)}"
                trigger = confirmed.get("trigger") or confirmed.get("entry")
                if trigger is None:
                    trigger = early.get("entry")
                stop = confirmed.get("stop_loss") or early.get("stop_loss")
                add(side, f"STRUCTURAL {signal.replace('_', ' ')}",
                    zone=(entry_zone or fmt(structural.get("level"))),
                    trigger=(str(trigger) if isinstance(trigger, str) else
                             (f"Trigger {fmt(trigger)}; cần nến 15M đóng, retest riêng và permission."
                              if trigger is not None else
                              "Setup đã Armed; chờ trigger/retest đúng lifecycle, không đuổi giá.")),
                    invalidation=(f"setup SL/invalidation {fmt(stop)}" if stop is not None else None),
                    action=str(confirmed.get("trigger") or structural.get("reason") or
                               "Theo dõi lifecycle của setup; chỉ nâng cấp sau trigger, retest và permission."),
                    gates=[str(structural.get("watch_only_reason") or
                               "Kiểm tra TP1/RR, flow và Entry Permission trước khi giao dịch.")])

        # A nearby liquidation pool is a two-way preparation zone, not a directional
        # signal or a guaranteed magnet. Only include pools close enough to be relevant.
        def add_liquidity_pool(items, pool_side):
            for item in (items or [])[:3]:
                if not isinstance(item, dict):
                    continue
                try:
                    distance = float(item.get("distance_abs_pct", item.get("distance_pct")))
                except (TypeError, ValueError, OverflowError):
                    continue
                if not math.isfinite(distance) or distance > 1.25:
                    continue
                ztext = zone_text(item)
                if not ztext:
                    continue
                if pool_side == "ABOVE":
                    add("SHORT", "NEAR UPPER LIQUIDITY",
                        zone=ztext,
                        trigger="Chờ quét lên pool rồi bị từ chối + CHoCH giảm 15M; Spot/Futures cần hỗ trợ.",
                        action="Short chỉ là nhánh phản ứng sau sweep/rejection; không Short chỉ vì pool nằm phía trên.")
                    add("LONG", "UPPER LIQUIDITY BREAKOUT ALTERNATIVE",
                        zone=ztext,
                        trigger="Nếu đóng trên pool và retest giữ được, chờ 15M trigger Long + flow xác nhận.",
                        action="Nếu pool bị accept phía trên, ưu tiên đánh giá Long continuation thay vì cố Short.")
                else:
                    add("LONG", "NEAR LOWER LIQUIDITY",
                        zone=ztext,
                        trigger="Chờ quét xuống pool rồi reclaim + CHoCH tăng 15M; Spot/Futures cần hỗ trợ.",
                        action="Long chỉ là nhánh phản ứng sau sweep/reclaim; không Long chỉ vì pool nằm phía dưới.")
                    add("SHORT", "LOWER LIQUIDITY BREAKDOWN ALTERNATIVE",
                        zone=ztext,
                        trigger="Nếu đóng dưới pool và retest thất bại, chờ 15M trigger Short + flow xác nhận.",
                        action="Nếu pool bị accept phía dưới, ưu tiên đánh giá Short continuation thay vì cố Long.")

        add_liquidity_pool(liquidation.get("nearest_short_zones"), "ABOVE")
        add_liquidity_pool(liquidation.get("nearest_long_zones"), "BELOW")

        # A directional trend candidate can also be shown as preparation when its
        # existing gates are not complete; it never bypasses the Daily alignment gate.
        trend = report.get("trade_setup") or {}
        trend_direction = str(trend.get("direction") or "").upper()
        trend_side = ("LONG" if trend_direction in ("LONG", "BULLISH") else
                      "SHORT" if trend_direction in ("SHORT", "BEARISH") else None)
        trend_status = str(trend.get("status") or "").upper()
        if trend_side and trend_status not in ("READY_CONDITIONAL_ENTRY", "INVALIDATED", "EXPIRED", "WAIT_OHLC"):
            add(trend_side, f"TREND SETUP {trend_status}",
                zone=(fmt(trend.get("entry_min")) if trend.get("entry_min") is not None else
                      fmt(trend.get("entry")) if trend.get("entry") is not None else None),
                trigger=str(trend.get("reason") or "Chờ các gate cấu trúc/flow/retetst hiện tại."),
                invalidation=(f"setup SL {fmt(trend.get('stop_loss'))}"
                              if trend.get("stop_loss") is not None else None),
                action="Trend Entry chỉ được nâng cấp khi cùng Daily bias và đủ trigger/retest/flow/RR.")

        suppression_reasons = {
            side: daily_setup_suppression_reason(side, daily_alerts)
            for side in ("LONG", "SHORT")
        }
        for side, reason in suppression_reasons.items():
            if not reason:
                continue
            # Preserve observation/pre-alert material on the counter-Daily side.
            # The gate is enforced by Entry/setup selection, not by deleting warnings.
            lanes[side]["suppressed"] = True
            lanes[side]["suppressed_reason"] = reason
            unique_append(
                lanes[side]["gates"],
                f"COUNTER-TREND WATCH: dữ liệu cảnh báo vẫn hiển thị; Daily Gate khóa Active Setup/Entry bởi {reason}.",
            )

        flow_bias = str(flow.get("bias") or flow.get("stage") or "").upper()
        if "CONFLICT" in flow_bias or "XUNG ĐỘT" in flow_bias:
            for side in ("LONG", "SHORT"):
                if lanes[side]["sources"]:
                    unique_append(lanes[side]["gates"],
                                  "Spot/Futures đang xung đột: giữ trạng thái PREPARE, không nâng cấp Entry.")
        daily_bias = str(daily.get("daily_bias") or "UNKNOWN").upper()
        for side in ("LONG", "SHORT"):
            if lanes[side]["sources"] and daily_bias in ("BULLISH", "BEARISH"):
                aligned = (side == "LONG" and daily_bias == "BULLISH") or (side == "SHORT" and daily_bias == "BEARISH")
                if not aligned:
                    unique_append(lanes[side]["gates"],
                                  f"Ngược Daily bias {daily_bias}: chỉ xét counter-trend reversal sau Sweep/Reclaim hoặc CHoCH + MTF xác nhận.")

        rendered = []
        for side in ("SHORT", "LONG"):
            lane = lanes[side]
            if not lane["sources"]:
                lane["text"] = (
                    f"{side} · COUNTER-TREND WATCH ONLY · ENTRY GATE LOCKED BY {lane.get('suppressed_reason')}"
                    if lane.get("suppressed")
                    else f"{side} · NO ACTIVE PREPARATION"
                )
                continue
            sources = " | ".join(lane["sources"])
            zones = " | ".join(lane["zones"]) if lane["zones"] else "chưa có vùng giá định lượng"
            triggers = " | ".join(lane["triggers"]) if lane["triggers"] else "chờ trigger cấu trúc hợp lệ"
            invalidations = " | ".join(lane["invalidations"]) if lane["invalidations"] else "chưa có mốc invalidation định lượng"
            actions = " | ".join(lane["actions"])
            gates = " | ".join(lane["gates"])
            lane_prefix = (
                f"{side} · COUNTER-TREND WATCH · ENTRY GATE LOCKED BY {lane.get('suppressed_reason')} · PREPARE"
                if lane.get("suppressed") else f"{side} · PREPARE"
            )
            lane["text"] = (
                f"{lane_prefix} · {sources}\n"
                f"Vùng/context: {zones}\n"
                f"Trigger cần chờ: {triggers}\n"
                f"Invalidation tham chiếu: {invalidations}\n"
                f"Next / gates: {actions}" + (f" | {gates}" if gates else "") +
                "\nNOT ENTRY · Không tự tạo Entry/SL/TP từ cảnh báo."
            )
            rendered.append(lane["text"])

        active = bool(rendered)
        return {
            "active": active,
            "title": (
                f"TRADE PREPARATION · BOTH-SIDED COUNTER-TREND WATCH · ENTRY GATES LOCKED ({suppression_reasons['LONG']} / {suppression_reasons['SHORT']})"
                if suppression_reasons["LONG"] and suppression_reasons["SHORT"]
                else f"TRADE PREPARATION · LONG COUNTER-TREND WATCH VISIBLE · ENTRY GATE LOCKED BY {suppression_reasons['LONG']}"
                if suppression_reasons["LONG"]
                else f"TRADE PREPARATION · SHORT COUNTER-TREND WATCH VISIBLE · ENTRY GATE LOCKED BY {suppression_reasons['SHORT']}"
                if suppression_reasons["SHORT"]
                else "TRADE PREPARATION · PREPARE ≠ ENTRY"
                if active else "TRADE PREPARATION · NO ACTIVE PREPARATION"
            ),
            "long": lanes["LONG"],
            "short": lanes["SHORT"],
            "text": ("\n\n".join(rendered) if rendered else
                     "Chưa có cảnh báo đủ điều kiện để tạo kế hoạch chuẩn bị Long/Short. Khi có radar, hệ thống sẽ hiển thị vùng, trigger, invalidation và điều kiện còn thiếu; không dùng cảnh báo đơn lẻ làm Entry."),
        }

    @staticmethod
    def _dashboard_compact_preparation_text(snapshot):
        """Render the highest-priority preparation per side; never imply Entry permission."""
        snapshot = snapshot or {}
        lines = []
        for side in ("SHORT", "LONG"):
            lane = snapshot.get(side.lower()) or {}
            items = list(lane.get("items") or [])
            if items:
                items.sort(key=lambda item: (
                    int(item.get("priority_rank", 99)),
                    -float(item.get("score") or 0),
                ))
                item = items[0]
                zone = item.get("zone") or "—"
                trigger = str(item.get("trigger") or "Chờ phản ứng 15M").strip()
                invalidation = item.get("invalidation")
                source = str(item.get("source") or "")
                score = item.get("score")
            elif lane.get("sources"):
                zone = (lane.get("zones") or ["—"])[0]
                trigger = str((lane.get("triggers") or ["Chờ phản ứng 15M"])[0]).strip()
                invalidation = (lane.get("invalidations") or [None])[0]
                source = str((lane.get("sources") or [""])[0])
                score = None
            else:
                continue
            if len(trigger) > 112:
                trigger = trigger[:109].rstrip() + "…"
            is_pre_alert = source.upper().startswith("INTRADAY PRE REVERSAL ALERT") or source.upper().startswith("INTRADAY PRE ALERT")
            heading = f"{side} PREPARE"
            if is_pre_alert and score is not None:
                heading += f" · PRE-ALERT {int(score)}/100"
            parts = [heading, f"Vùng {zone}", trigger]
            if invalidation:
                parts.append(str(invalidation))
            lines.append(" · ".join(parts))
        if not lines:
            return "Chưa có vùng chuẩn bị Long/Short đủ điều kiện."
        return "\n".join(lines) + "\nPREPARE ONLY · Chưa phải Entry."

    @staticmethod
    def _compact_dashboard_text(value, limit=150):
        """Keep decision text readable in compact dashboard and copied summary."""
        value = " ".join(str(value or "").split())
        if len(value) <= limit:
            return value
        return value[:max(0, limit - 1)].rstrip() + "…"

    def _render_decision_dashboard(self, report):
        """Build a compact decision-first snapshot without dropping any source data."""
        report = report or {}
        fmt = BTCAnalysisEngine._fmt_price
        price = report.get("btc_price")
        flow = report.get("flow") or {}
        quality = report.get("data_quality") or {}
        structures = (report.get("trade_setup") or {}).get("structure_status") or "—"
        self.dashboard_price_var.set(f"BTC {fmt(price) if price is not None else '—'}")
        self.dashboard_market_var.set(
            f"FLOW {flow.get('bias', '—')} · {flow.get('stage', '—')}"
        )
        self.dashboard_structure_var.set(f"STRUCTURE · {structures}")
        price_sync = ((report.get("ohlc_data_status") or {}).get("price_sync") or
                      (report.get("reversal_setups") or {}).get("price_sync") or {})
        ohlc_sync_status = str(price_sync.get("status") or "TIME_UNKNOWN")
        ref_status = str(price_sync.get("execution_reference_status") or
                         ("LIVE_TICKER_FRESH" if price_sync.get("execution_price_source") == "BINANCE_USDM_FUTURES_LAST_PRICE" and price_sync.get("live_quote_valid") else
                          "CHART_SNAPSHOT_FALLBACK" if price_sync.get("execution_price_source") == "BINANCE_CHART_CAPTURE" else "UNAVAILABLE"))
        ref_age = price_sync.get("execution_price_age_seconds")
        ref_age_text = f"{float(ref_age):.1f}s" if ref_age is not None else "—"
        if ref_status == "LIVE_TICKER_FRESH":
            ref_text = f"LIVE TICKER · {ref_age_text}"
        elif ref_status == "CHART_SNAPSHOT_FALLBACK":
            ref_text = f"CHART SNAPSHOT FALLBACK · {ref_age_text} · NOT LIVE"
        else:
            ref_text = "UNAVAILABLE · ENTRY BLOCKED"
        self.dashboard_execution_var.set(
            f"DATA {quality.get('status', '—')} {quality.get('fresh_metrics', 0)}/{quality.get('expected_metrics', EXPECTED_INDICATOR_COUNT)}"
            f" · OHLC {ohlc_sync_status} · {ref_text}"
        )

        reversal = report.get("reversal_setups") or {}
        radar = reversal.get("prediction_radar") or {}
        daily_swing = radar.get("daily_swing_cycle") or {}
        cycle_snapshot = self._dashboard_cycle_snapshot(daily_swing)
        daily_title = cycle_snapshot["title"]
        if " · " in daily_title:
            daily_title = daily_title.rsplit(" · ", 1)[0]  # Hide diagnostic score on the landing page.
        self.dashboard_daily_cycle_title_var.set(daily_title)
        self.dashboard_daily_cycle_explanation_var.set("")
        self.dashboard_daily_cycle_progress_var.set("")
        self.dashboard_daily_cycle_context_var.set("")
        self.dashboard_daily_cycle_next_var.set("")
        self.dashboard_structure_var.set(cycle_snapshot["structure"])
        swing_snapshot = self._dashboard_swing_progress_snapshot(daily_swing)
        turn_map = daily_swing.get("turning_points") or {}
        current_leg = str(turn_map.get("current_leg") or "UNRESOLVED").upper()
        structure = daily_swing.get("structure") or {}
        assessment = daily_swing.get("market_assessment") or swing_snapshot.get("assessment") or {}
        self.dashboard_swing_progress_var.set(
            f"TREND · {assessment.get('trend_strength', 'UNRESOLVED')} "
            f"{assessment.get('trend_direction', 'UNRESOLVED')} "
            f"{assessment.get('trend_strength_score', 0)}/100 · "
            f"MACRO {assessment.get('macro_regime_direction', assessment.get('trend_direction', 'UNKNOWN'))} · "
            f"1D STRUCTURE {assessment.get('daily_structure_bias', assessment.get('daily_bias', 'UNKNOWN'))} · "
            f"LEG {assessment.get('current_leg_direction', current_leg)}  |  "
            f"REVERSAL RISK · {assessment.get('reversal_risk', 'UNAVAILABLE')} "
            f"{assessment.get('reversal_side') or '—'} "
            f"{assessment.get('reversal_risk_score', 0)}/100"
        )
        self.dashboard_swing_detail_var.set(
            f"CURRENT LEG · {current_leg}  |  4H {structure.get('4h', '—')} · "
            f"1H {structure.get('1h', '—')} · 15M {structure.get('15m', '—')}"
        )
        if hasattr(self, "dashboard_swing_detail_label") and not self.dashboard_swing_detail_label.winfo_manager():
            self.dashboard_swing_detail_label.pack(anchor="w", pady=(0, 1), before=self.dashboard_swing_next_label)
        turn_radar = daily_swing.get("liquidity_turn_radar") or {}
        top_turn_state = str((turn_radar.get("TOP") or {}).get("state") or "WAIT")
        bottom_turn_state = str((turn_radar.get("BOTTOM") or {}).get("state") or "WAIT")
        self.dashboard_swing_next_var.set(
            self._compact_dashboard_text(
                f"TURN RADAR · TOP {top_turn_state} | BOTTOM {bottom_turn_state} · NEXT {swing_snapshot['next']}",
                155
            )
        )

        entry_snapshot = self._dashboard_entry_trade_snapshot(report)
        if entry_snapshot.get("has_entry"):
            self.dashboard_entry_title_var.set(entry_snapshot["title"])
            self.dashboard_entry_state_var.set(entry_snapshot["state"])
            self.dashboard_entry_levels_var.set(entry_snapshot["levels"])
            if not self.dashboard_entry_levels_label.winfo_manager():
                self.dashboard_entry_levels_label.pack(
                    anchor="w", pady=3, after=self.dashboard_entry_state_label,
                )
        else:
            self.dashboard_entry_title_var.set("NO ENTRY · WAIT")
            self.dashboard_entry_state_var.set("Chưa đủ trigger + retest + flow + live price.")
            self.dashboard_entry_levels_var.set("")
            self.dashboard_entry_levels_label.pack_forget()

        preparation_snapshot = self._dashboard_trade_preparation_snapshot(report)
        # Daily alert snapshots are rendered below and also included in the copied summary.
        # Keep this local assignment independent from the removed Intraday Pre-Alert card.
        daily_alerts = self._dashboard_daily_alert_snapshot(daily_swing, radar)
        self.dashboard_prepare_title_var.set("PREPARE · HIGHEST PRIORITY")
        self.dashboard_prepare_text_var.set(
            self._dashboard_compact_preparation_text(preparation_snapshot)
        )
        alert_order = ("top", "bottom", "breakout", "bull_continue", "bear_continue")
        for alert_key in alert_order:
            widgets = (getattr(self, "dashboard_daily_alert_widgets", {}) or {}).get(alert_key) or {}
            frame = widgets.get("frame")
            if frame is not None:
                frame.pack_forget()
        for alert_key in alert_order:
            alert_snapshot = daily_alerts.get(alert_key)
            if not alert_snapshot:
                continue
            variables = self.dashboard_daily_alert_vars.get(alert_key) or {}
            if "title" in variables:
                variables["title"].set(alert_snapshot.get("title", "—"))
            if "state" in variables:
                raw_state = str(alert_snapshot.get("state", "ACTIVE"))
                compact_state = raw_state.replace(" · NOT ENTRY", "").replace(" · CHƯA XÁC NHẬN ĐỈNH 1D", "")
                variables["state"].set(self._compact_dashboard_text(compact_state, 78))
            if "detail" in variables:
                variables["detail"].set(self._compact_dashboard_text(alert_snapshot.get("detail", "—"), 105))
        active_alert_keys = [key for key in alert_order if key in daily_alerts][:2]
        for index, alert_key in enumerate(active_alert_keys):
            widgets = (getattr(self, "dashboard_daily_alert_widgets", {}) or {}).get(alert_key) or {}
            frame = widgets.get("frame")
            separator = widgets.get("separator")
            if frame is not None:
                frame.pack(fill="x", expand=False, pady=(1, 5))
            if separator is not None:
                if index < len(active_alert_keys) - 1:
                    separator.pack(fill="x", pady=(5, 1))
                else:
                    separator.pack_forget()
        empty_label = getattr(self, "dashboard_no_active_alert_label", None)
        if empty_label is not None:
            if active_alert_keys:
                empty_label.pack_forget()
            else:
                empty_label.pack(anchor="w")

        management = reversal.get("setup_management") or {}
        active_setup_snapshot = self._dashboard_active_setup_snapshot(report)
        self.dashboard_setup_title_var.set(active_setup_snapshot["title"])
        self.dashboard_setup_state_var.set(active_setup_snapshot["state"])
        self.dashboard_setup_levels_var.set(active_setup_snapshot["levels"])
        self.dashboard_expiry_var.set(active_setup_snapshot["expiry"])
        self.dashboard_setup_note_var.set(active_setup_snapshot["note"])
        if active_setup_snapshot["show"]:
            if not self.dashboard_active_setup_card.winfo_manager():
                self.dashboard_active_setup_card.pack(
                    fill="x", pady=(8, 4), before=self.dashboard_prepare_separator,
                )
        else:
            self.dashboard_active_setup_card.pack_forget()
        if hasattr(self, "dashboard_expiry_label"):
            self.dashboard_expiry_label.configure(
                foreground="#b91c1c" if active_setup_snapshot["expiry_urgent"] else "#b45309"
            )

        nearest = management.get("nearest_pre_alert") or {}
        pre_alerts = reversal.get("pre_alerts") or {}
        alert_side = str(nearest.get("side") or "").upper()
        alert = pre_alerts.get(alert_side) if alert_side in ("LONG", "SHORT") else None
        if not alert:
            candidates = [pre_alerts.get(side) or {} for side in ("LONG", "SHORT")]
            alert = max(candidates, key=lambda item: item.get("score", 0), default={})
            alert_side = next((side for side in ("LONG", "SHORT") if (pre_alerts.get(side) or {}) is alert), "—")
        alert = alert or {}
        alert_level = alert.get("level")
        alert_distance = alert.get("distance_pct")
        alert_score = alert.get("score", 0)
        self.dashboard_alert_title_var.set(
            f"{alert_side} · {fmt(alert_level) if alert_level is not None else '—'}"
            if alert_side != "—" and alert_level is not None else "Không có cảnh báo nổi bật"
        )
        alert_display_label = BTCAnalysisEngine._pre_alert_display_label(alert)
        self.dashboard_alert_state_var.set(
            f"{alert_display_label} · total {alert_score}/100 · "
            f"approach {alert.get('approach_score', '—')} · candle {alert.get('reversal_evidence_score', '—')} · "
            f"flow {alert.get('flow_context_score', '—')} · "
            f"distance {f'{alert_distance:.2f}%' if alert_distance is not None else '—'} · NOT AN ENTRY"
        )
        evidence = alert.get("evidence") or []
        self.dashboard_alert_evidence_var.set(" · ".join(str(item) for item in evidence[:1]) or
                                              "Chưa có bằng chứng Daily đáng kể.")

        candidates = reversal.get("early_reversal_candidates") or {}
        for side in ("LONG", "SHORT"):
            lane_snapshot = self._dashboard_side_lane_snapshot(
                side, reversal.get(side) or {}, candidates.get(side) or {}, pre_alerts.get(side) or {},
                daily_alerts=daily_alerts,
            )
            for key, value in lane_snapshot.items():
                self.dashboard_lane_vars[side][key].set(value)

        def zone_label(zone):
            if not zone:
                return "—"
            low, high = zone.get("min_price"), zone.get("max_price")
            band = fmt(low) if low == high or high is None else f"{fmt(low)}–{fmt(high)}"
            distance = zone.get("distance_abs_pct")
            return f"{band} ({distance:.2f}%)" if distance is not None else band
        liq = report.get("liquidation") or {}
        above = (liq.get("nearest_short_zones") or [])[:2]
        below = (liq.get("nearest_long_zones") or [])[:2]
        self.dashboard_liquidity_var.set(
            "ABOVE · " + (" | ".join(zone_label(item) for item in above) or "—") +
            "     BELOW · " + (" | ".join(zone_label(item) for item in below) or "—")
        )

        bias = str(flow.get("bias", "UNKNOWN")).upper()
        if active_setup_snapshot["side"] in ("LONG", "SHORT") and "INACTIVE" not in active_setup_snapshot["state"]:
            next_action = active_setup_snapshot["note"]
        elif "CONFLICT" in bias or "XUNG ĐỘT" in bias:
            assessment = daily_swing.get("market_assessment") or {}
            next_action = str(assessment.get("next_action") or daily_swing.get("next_action") or
                              "Chờ phản ứng tại vùng thanh khoản gần nhất và xác nhận 15M.")
            next_action += " · FLOW CONFLICT: chưa nâng cấp Entry khi Spot/Futures chưa đồng thuận."
        else:
            assessment = daily_swing.get("market_assessment") or {}
            next_action = str(
                assessment.get("next_action")
                or daily_swing.get("next_action")
                or (report.get("trade_setup") or {}).get("reason")
                or "Chờ tín hiệu cấu trúc 15M/1H."
            )
        self.dashboard_action_var.set(self._compact_dashboard_text(next_action, 175))

        major_radar = radar.get("major_reversal") or {}
        breakout_radar = radar.get("breakout") or {}
        best_reversal = major_radar.get(major_radar.get("best_side") or "") or {}
        best_reversal_breakdown = best_reversal.get("score_breakdown") or {}
        radar_summary = (
            f"MAJOR REVERSAL RADAR · {major_radar.get('status', 'UNKNOWN')} · "
            f"{best_reversal.get('side') or '—'} "
            f"{fmt(best_reversal.get('level')) if best_reversal.get('level') is not None else '—'} · "
            f"PRECURSOR CONTEXT {best_reversal_breakdown.get('precursor_context_points', 0)} · "
            f"ZONE-REACTION EVIDENCE {best_reversal_breakdown.get('actual_reversal_evidence_points', 0)} · "
            f"RADAR RANK {best_reversal.get('score', 0)}/100"
        )
        breakout_summary = (
            f"BREAKOUT RADAR · {breakout_radar.get('status', 'UNKNOWN')} · "
            f"{breakout_radar.get('direction', 'UNRESOLVED')} · selected {breakout_radar.get('lookback_bars', '—')}x1H · "
            f"{breakout_radar.get('score', 0)}/100"
        )
        continuation = radar.get("breakout_lifecycle") or {}
        continuation_summary = (
            f"BREAKOUT LIFECYCLE · {continuation.get('state', 'UNKNOWN')} · "
            f"{continuation.get('direction', 'UNRESOLVED')} · TF {continuation.get('timeframe') or '—'} · "
            f"{continuation.get('score', 0)}/100"
        )
        assessment = daily_swing.get("market_assessment") or {}
        daily_swing_summary = (
            f"DAILY SWING · {daily_swing.get('state', 'UNKNOWN')} · "
            f"{daily_swing.get('direction', 'UNRESOLVED')} · bias {daily_swing.get('daily_bias', 'UNKNOWN')} · "
            f"{daily_swing.get('score', 0)}/100 · {daily_swing.get('entry_lane', 'UNKNOWN')} · "
            f"TREND {assessment.get('trend_strength', 'UNRESOLVED')} {assessment.get('trend_direction', 'UNRESOLVED')} {assessment.get('trend_strength_score', 0)}/100 · "
            f"DAILY BIAS {assessment.get('daily_bias', 'UNKNOWN')} · "
            f"REVERSAL {assessment.get('reversal_risk', 'UNAVAILABLE')} {assessment.get('reversal_risk_score', 0)}/100"
        )
        previous_alert_evidence = self.dashboard_alert_evidence_var.get()
        self.dashboard_alert_evidence_var.set(
            radar_summary + "  |  " + breakout_summary + "  |  " +
            continuation_summary + "  |  " + daily_swing_summary + "  |  " + previous_alert_evidence
        )
        alert_summary_lines = []
        for key in ("top", "bottom", "breakout", "bull_continue", "bear_continue"):
            item = daily_alerts.get(key)
            if item and len(alert_summary_lines) < 2:
                state_text = str(item.get("state", "ACTIVE"))
                state_text = state_text.replace(" · NOT ENTRY", "").replace(" · CHƯA XÁC NHẬN ĐỈNH 1D", "")
                alert_summary_lines.append(
                    f"{item.get('title', key)} · "
                    f"{self._compact_dashboard_text(state_text, 58)} · "
                    f"{self._compact_dashboard_text(item.get('detail', '—'), 82)}"
                )
        if not alert_summary_lines:
            alert_summary_lines.append("Không có cảnh báo Daily nổi bật.")
        self.analysis_summary_text = "\n".join([
            "COINGLASS LEGEND 1.0 · BTC DECISION",
            self.dashboard_price_var.get(),
            self.dashboard_market_var.get(),
            self.dashboard_execution_var.get(),
            "",
            "MARKET · " + self.dashboard_daily_cycle_title_var.get(),
            self.dashboard_swing_progress_var.get(),
            self.dashboard_swing_detail_var.get(),
            self.dashboard_swing_next_var.get(),
            "",
            "ENTRY · " + self.dashboard_entry_title_var.get(),
            self.dashboard_entry_state_var.get(),
            self.dashboard_entry_levels_var.get(),
            "",
            *([
                ("" if self.dashboard_setup_title_var.get().startswith("LAST SETUP · HISTORICAL")
                 else "ACTIVE SETUP · ") + self.dashboard_setup_title_var.get(),
                self.dashboard_setup_state_var.get(),
                self.dashboard_expiry_var.get(),
                self.dashboard_setup_levels_var.get(),
                self.dashboard_setup_note_var.get(),
                "",
            ] if active_setup_snapshot["show"] else []),
            "PREPARE",
            self.dashboard_prepare_text_var.get(),
            "",
            "1D ALERT",
            *alert_summary_lines,
            "",
            "NEXT · " + self.dashboard_action_var.get(),
        ])

    def copy_analysis_summary(self):
        """Copy the compact decision-first dashboard summary."""
        payload = getattr(self, "analysis_summary_text", "")
        return self._copy_text_to_clipboard(payload, "Summary")

    def _make_preview_image(self, path_value):
        if not path_value:
            return None
        path = Path(path_value)
        if not path.exists():
            return None
        try:
            from PIL import Image, ImageTk
            img = Image.open(path).convert("RGB")
            img.thumbnail(PREVIEW_SIZE)
            tile = Image.new("RGB", PREVIEW_SIZE, "#202a35")
            tile.paste(img, ((PREVIEW_SIZE[0]-img.width)//2, (PREVIEW_SIZE[1]-img.height)//2))
            return ImageTk.PhotoImage(tile)
        except Exception:
            return None

    @staticmethod
    def _wrap_indicator_name(name: str, width: int = 38) -> str:
        """Wrap long Legend badge names so the thumbnail and full label remain readable."""
        words = str(name).split()
        lines, current = [], ""
        for word in words:
            candidate = (current + " " + word).strip()
            if len(candidate) > width and current:
                lines.append(current)
                current = word
            else:
                current = candidate
        if current:
            lines.append(current)
        return "\n".join(lines[:3])

    def _safe_tree_insert(self, tree, *, iid=None, text=None, image=None, values=(), tags=()):
        """Insert a Treeview row via Tcl call with each list kept as ONE Tcl argument.

        Python 3.15's tkinter option formatting can flatten tuple-valued Treeview
        options on some builds. Passing the values/tags tuples directly to Tcl
        avoids the malformed option seen as: unknown option "15m Structure ...".
        """
        args = [tree._w, "insert", "", "end"]
        if iid is not None:
            args.extend(("-id", str(iid)))
        if text is not None:
            args.extend(("-text", str(text)))
        if image is not None:
            args.extend(("-image", str(image)))
        if values is not None:
            args.extend(("-values", tuple(str(v) for v in values)))
        if tags is not None:
            args.extend(("-tags", tuple(str(t) for t in tags)))
        return tree.tk.call(*args)

    def _indicator_check_failures(self):
        failures = []
        checks = BTCAnalysisEngine.check_indicators(self.indicators)
        for row in self.indicators:
            check = checks.get(row.get("id"), {"status": "CHECK", "reason": "Không có kết quả CHECK"})
            row["indicator_check_status"] = check["status"]
            row["indicator_check_reason"] = check["reason"]
            if check["status"] != "PASS":
                failures.append((row, check["reason"]))
        return failures

    def _block_analysis_for_indicator_checks(self, silent=False):
        failures = self._indicator_check_failures()
        if not failures:
            return False
        self._refresh_table()
        first, first_reason = failures[0]
        self.selected_id = first["id"]
        if self.tree.exists(first["id"]):
            self.tree.selection_set(first["id"])
            self.tree.focus(first["id"])
            self.tree.see(first["id"])
        lines = [f"• {row.get('name', row.get('id'))}: {reason}" for row, reason in failures[:12]]
        if len(failures) > 12:
            lines.append(f"… và {len(failures) - 12} indicator khác")
        detail = "\n".join(lines)
        message = (f"ANALYZE đã dừng vì có {len(failures)} Binance metric chưa vượt qua CHECK. "
                   "Kiểm tra API Key, endpoint, đơn vị và timestamp; metric thiếu/quá hạn không được đưa vào phân tích.\n\n" + detail)
        self.status.set(f"ANALYZE DỪNG · {len(failures)} Binance metric CHECK · dòng đầu: {first.get('name')} ({first_reason})")
        if hasattr(self, "analysis_status_var"):
            self.analysis_status_var.set(f"ĐÃ DỪNG · {len(failures)} Binance metric cần kiểm tra ở tab BINANCE METRICS")
        if hasattr(self, "_analysis_run_active") and self._analysis_run_active:
            self._set_analysis_button_idle("Đã dừng · sửa các dòng CHECK rồi chạy ANALYZE lại.")
        try:
            self.main_notebook.select(self.indicator_page)
        except Exception:
            pass
        if not silent:
            messagebox.showwarning("ANALYZE · CHECK DATA", message)
        return True

    def _refresh_table(self):
        selected = self.selected_id
        self.tree.delete(*self.tree.get_children())
        self.preview_refs.clear()
        indicator_checks = BTCAnalysisEngine.check_indicators(self.indicators)
        for row in self.indicators:
            state = "MAPPED" if row.get("mapped") else "PENDING"
            value = str(row.get("indicator_value") or "Chưa TEST").replace("\n", " ").strip()
            if len(value) > 140:
                value = value[:137] + "…"
            image_path = row.get("last_test_path") or row.get("preview_path")
            photo = self._make_preview_image(image_path)
            check = indicator_checks.get(row.get("id"), {"status": "CHECK", "reason": "Không có kết quả CHECK"})
            row["indicator_check_status"] = check["status"]
            row["indicator_check_reason"] = check["reason"]
            self.tree.insert(
                iid=row["id"],
                values=(self._wrap_indicator_name(row["name"]), value, check["status"], row["tf"]),
                image=photo,
                tags=(state,),
                source=row.get("metric_source") or "BINANCE",
            )
            if photo is not None:
                self.preview_refs[row["id"]] = photo
        self.tree.tag_configure("MAPPED", foreground="#168047")
        self.tree.tag_configure("PENDING", foreground="#9a6500")
        if selected and self.tree.exists(selected):
            self.tree.selection_set(selected)
            self.tree.focus(selected)
        elif self.indicators:
            first = next((r for r in self.indicators if not r.get("mapped")), self.indicators[0])
            self.selected_id = first["id"]
            self.tree.selection_set(self.selected_id)
            self.tree.focus(self.selected_id)

    def _find(self, indicator_id):
        return next((r for r in self.indicators if r["id"] == indicator_id), None)

    def _on_select(self, _event=None):
        sel = self.tree.selection()
        if sel:
            self.selected_id = sel[0]
            row = self._find(self.selected_id)
            if row:
                check = BTCAnalysisEngine.check_indicators(self.indicators).get(row.get("id"), {"status": "CHECK", "reason": "Không có kết quả CHECK"})
                if check["status"] == "CHECK":
                    self.status.set(f"CHECK · {row['name']}: {check['reason']}")
                elif row.get("last_test_at"):
                    self.status.set(f"PASS · {row['name']}: {check['reason']}")
            if self.overlay and self.overlay.winfo_exists():
                self.overlay.refresh_title()

    def _startup_open_chart(self):
        if self._closing or not self._startup_auto_open:
            return
        self.status.set("Khởi động tự động: đang mở Chart Chromium trước…")
        self.open_browser()

    def _schedule_startup_liquidation(self):
        if self._closing or not self._startup_auto_open or self._auto_liquidation_scheduled:
            return
        self._auto_liquidation_scheduled = True
        self.status.set("Đang mở CoinGlass Heatmap 24H/3D/7D…")
        self.root.after(STARTUP_AUTO_OPEN_DELAY_MS, self._startup_open_liquidation)

    def _startup_open_liquidation(self):
        if self._closing or not self._startup_auto_open:
            return
        if not self.liquidation_browser or not self.liquidation_browser.is_alive():
            self.status.set("Đang mở CoinGlass Heatmap Chromium…")
            self.open_liquidation_browser()

    def open_browser(self):
        """Toggle Chart Chromium without raising either browser or the tool."""
        if self.browser and self.browser.is_alive():
            self.browser.send("close")
            self.status.set("Đang đóng cửa sổ Chart Chromium…")
            return
        self.browser = BrowserWorker(self.events)
        self.browser.start()
        self.status.set("Đang mở Chart Chromium ở nền; không tự đưa cửa sổ lên trước.")
        self._refresh_browser_toggle_labels()

    def _refresh_browser_toggle_labels(self):
        if hasattr(self, "chart_toggle_btn"):
            running = bool(self.browser and self.browser.is_alive())
            self.chart_toggle_btn.configure(text="CLOSE CHART" if running else "OPEN CHART")
        if hasattr(self, "liquidation_toggle_btn"):
            running = bool(self.liquidation_browser and self.liquidation_browser.is_alive())
            self.liquidation_toggle_btn.configure(text="CLOSE COINGLASS HEATMAP" if running else "OPEN COINGLASS HEATMAP")

    def _auto_prerequisite_error(self):
        if not self._binance_api_key:
            return "Chưa cấu hình Binance API Key cho hai metric Top Trader. Hãy bấm BINANCE API KEY."
        if not self.liquidation_browser or not self.liquidation_browser.is_alive():
            return "CoinGlass Heatmap Chromium chưa sẵn sàng. Hãy mở OPEN COINGLASS HEATMAP."
        return ""

    def toggle_auto_analysis(self):
        if self._auto_enabled:
            self.stop_auto_analysis()
            return
        if self._analysis_run_active or self._capture_both_active or self.capture_mode or self.pending_capture:
            self.status.set("Không bật AUTO giữa một lượt capture/OCR/test đang chạy.")
            return
        error = self._auto_prerequisite_error()
        if error:
            messagebox.showwarning("AUTO ANALYZE", error)
            self.status.set("AUTO chưa bật · " + error)
            return
        if not self._save_auto_interval_minutes():
            return
        self._auto_enabled = True
        self.auto_button.configure(text="STOP AUTO")
        self.auto_status_var.set(f"AUTO: BẬT · chu kỳ {self.auto_interval_minutes} phút")
        self.status.set("AUTO đã bật · bắt đầu một lượt ANALYZE ngay bây giờ.")
        self.capture_both_and_analyze(silent=True, auto_trigger=True)

    def stop_auto_analysis(self):
        self._auto_enabled = False
        if self._auto_after_id is not None:
            try:
                self.root.after_cancel(self._auto_after_id)
            except Exception:
                pass
            self._auto_after_id = None
        if hasattr(self, "auto_button") and self.auto_button.winfo_exists():
            self.auto_button.configure(text="START AUTO")
        if hasattr(self, "auto_status_var"):
            self.auto_status_var.set("AUTO: TẮT")
        if self._analysis_run_active or self._capture_both_active:
            self.status.set("Đã dừng lịch AUTO · lượt đang chạy vẫn hoàn tất, không lên lịch lượt tiếp theo.")
        else:
            self.status.set("Đã dừng AUTO.")

    def _schedule_auto_next_cycle(self):
        if not self._auto_enabled or self._closing:
            return
        if self._auto_after_id is not None:
            try:
                self.root.after_cancel(self._auto_after_id)
            except Exception:
                pass
        try:
            minutes = int(str(self.auto_interval_var.get()).strip())
            if not MIN_AUTO_INTERVAL_MINUTES <= minutes <= MAX_AUTO_INTERVAL_MINUTES:
                raise ValueError
            self.auto_interval_minutes = minutes
            APP_SETTINGS_FILE.write_text(json.dumps({
                "auto_interval_minutes": minutes,
                "updated_at": datetime.now().astimezone().isoformat(timespec="seconds")
            }, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            minutes = self.auto_interval_minutes
            self.auto_interval_var.set(str(minutes))
        delay_ms = minutes * 60 * 1000
        self.auto_status_var.set(f"AUTO: BẬT · lượt kế tiếp sau {minutes} phút")
        self._auto_after_id = self.root.after(delay_ms, self._run_auto_cycle)

    def _run_auto_cycle(self):
        self._auto_after_id = None
        if not self._auto_enabled or self._closing:
            return
        error = self._auto_prerequisite_error()
        if error:
            self.stop_auto_analysis()
            self.status.set("AUTO tự dừng vì điều kiện chạy không còn hợp lệ · " + error)
            return
        if self._analysis_run_active or self._capture_both_active or self.capture_mode or self.pending_capture:
            # Wait briefly for manual TEST/CAPTURE to finish; never overlap browser jobs.
            self.auto_status_var.set("AUTO: BẬT · chờ TEST/CAPTURE hiện tại kết thúc…")
            self._auto_after_id = self.root.after(5000, self._run_auto_cycle)
            return
        self.auto_status_var.set("AUTO: BẬT · đang chạy lượt mới…")
        self.capture_both_and_analyze(silent=True, auto_trigger=True)

    def capture_both_and_analyze(self, silent=False, auto_trigger=False):
        """Fetch 15 Binance metrics + Binance OHLC, and capture CoinGlass Heatmap only."""
        if self._analysis_run_active or getattr(self, "_capture_both_active", False):
            self.status.set("ANALYZE đang chạy · đợi lượt Binance + Heatmap hiện tại hoàn tất.")
            return
        if not self.liquidation_browser or not self.liquidation_browser.is_alive():
            if not silent:
                messagebox.showwarning(
                    "ANALYZE",
                    "CoinGlass Heatmap Chromium chưa sẵn sàng. Mở OPEN COINGLASS HEATMAP và đợi đủ 3 tab 24H/3D/7D."
                )
            self.status.set("ANALYZE chưa chạy · CoinGlass Heatmap Chromium chưa sẵn sàng.")
            if auto_trigger:
                self.stop_auto_analysis()
            return
        # DOM-only Key Levels collection does not depend on mapped screen coordinates.
        if self._auto_enabled and self._auto_after_id is not None:
            try:
                self.root.after_cancel(self._auto_after_id)
            except Exception:
                pass
            self._auto_after_id = None

        self.session_dir = CAPTURE_DIR / ("session_" + now_stamp())
        self.session_dir.mkdir(parents=True, exist_ok=True)
        self._analysis_run_active = True
        self._capture_both_active = True
        self._capture_both_indicators_done = False
        self._capture_both_liquidation_done = False
        self._capture_both_errors = []
        self._capture_both_warnings = []
        self._capture_both_liquidation_success_count = None
        self._capture_both_ohlc_done = False
        self._capture_both_ohlc_data = None
        self._binance_metrics_payload = None
        self.analysis_button.configure(state="disabled", text="FETCH BINANCE + HEATMAP…")
        self.clear_data_button.configure(state="disabled")
        self.analysis_status_var.set("Đang lấy Binance metrics/OHLC và refresh CoinGlass Heatmap 24H/3D/7D…")
        self.status.set("ANALYZE: Binance Spot + USD-M Futures + CoinGlass Heatmap song song; không chụp/OCR metric.")
        self.main_notebook.select(self.analysis_page)

        for code in self.liquidation_results:
            self.liquidation_results[code] = None
            tree = self.liquidation_result_trees.get(code)
            if tree and tree.winfo_exists():
                tree.delete(*tree.get_children())
            self._set_key_levels_thumbnail(code, None, "")

        liq_session = LIQUIDATION_CAPTURE_DIR / ("session_" + now_stamp())
        liq_session.mkdir(parents=True, exist_ok=True)
        self.liquidation_browser.send("capture_all_ranges", {
            "session_dir": str(liq_session),
            "region_box": None,
            "screen_size": None,
        })
        api_key = self._binance_api_key
        threading.Thread(
            target=self._fetch_binance_metrics_for_analysis,
            args=(api_key,),
            name="BinanceMetricsCoordinator",
            daemon=True,
        ).start()
        threading.Thread(
            target=self._fetch_ohlc_for_analysis,
            name="OHLCFetchCoordinator",
            daemon=True,
        ).start()

    def _fetch_binance_metrics_for_analysis(self, api_key):
        try:
            result = BinanceMetricDataProvider.fetch_all(api_key=api_key)
        except Exception as exc:
            result = {
                "status": "UNAVAILABLE",
                "source": "Binance Spot + USD-M Futures REST API",
                "rows": BinanceMetricDataProvider.build_rows({}),
                "errors": [type(exc).__name__ + ": " + str(exc)],
            }
        self.events.put(("binance_metrics_done", result))

    def _fetch_ohlc_for_analysis(self):
        try:
            result = OHLCDataProvider.fetch_all()
        except Exception as exc:
            result = {"status": "UNAVAILABLE", "source": "Binance USDⓈ-M Futures public Klines",
                      "errors": [f"{type(exc).__name__}: {exc}"], "timeframes": {}}
        self.events.put(("ohlc_fetch_done", result))

    def _set_analysis_button_idle(self, status_text=None):
        self._analysis_run_active = False
        if hasattr(self, "analysis_button") and self.analysis_button.winfo_exists():
            self.analysis_button.configure(state="normal", text="ANALYZE")
        if hasattr(self, "clear_data_button") and self.clear_data_button.winfo_exists():
            self.clear_data_button.configure(state="normal")
        if status_text:
            self.analysis_status_var.set(status_text)

    def _maybe_finish_capture_both(self):
        if not getattr(self, "_capture_both_active", False):
            return
        if self._capture_both_indicators_done and self._capture_both_liquidation_done and getattr(self, "_capture_both_ohlc_done", True):
            self._capture_both_active = False
            if self._capture_both_errors:
                detail = " · ".join(self._capture_both_errors)
                self.status.set("ANALYZE dừng vì lỗi CoinGlass Heatmap capture: " + detail)
                self._set_analysis_button_idle("Heatmap capture thất bại · chưa chạy phân tích trên dữ liệu cũ.")
                self.main_notebook.select(self.analysis_page)
                self._schedule_auto_next_cycle()
                return
            count = self._capture_both_liquidation_success_count
            count_text = f"Key Levels {count}/3 range" if count is not None else "Key Levels đã capture"
            self.status.set(f"Binance metrics + {count_text} hoàn tất · đang kiểm tra dữ liệu…")
            if self._block_analysis_for_indicator_checks(silent=self._auto_enabled):
                self._capture_both_active = False
                self._schedule_auto_next_cycle()
                return
            ohlc_status = (getattr(self, "_capture_both_ohlc_data", None) or {}).get("status", "UNAVAILABLE")
            self.analysis_status_var.set(f"CHECK PASS · Binance metrics · OHLC {ohlc_status} · đang chạy BTC Analysis…")
            self.root.after(250, self._finish_full_analysis_run)

    def _finish_full_analysis_run(self):
        ok = self.analyze_btc_now(silent=True)
        count = self._capture_both_liquidation_success_count
        count_text = f"Key Levels {count}/3" if count is not None else "Key Levels —/3"
        if ok:
            warnings = list(self._capture_both_warnings)
            if count is not None and count < 3:
                warnings.insert(0, f"chỉ capture được {count}/3 khung Liquidation")
            suffix = (" · CẢNH BÁO: " + "; ".join(warnings)) if warnings else ""
            self._set_analysis_button_idle(f"Hoàn tất · {EXPECTED_INDICATOR_COUNT}/{EXPECTED_INDICATOR_COUNT} Binance metrics · {count_text}{suffix}")
            self.status.set(f"ANALYZE hoàn tất · báo cáo đã lưu · {count_text}{suffix}")
        else:
            self._set_analysis_button_idle("Phân tích lỗi · xem thông báo ở thanh trạng thái.")
        self.main_notebook.select(self.analysis_page)
        self._schedule_auto_next_cycle()

    def _key_levels_region_label(self):
        if not self.key_levels_region:
            return "Vùng tọa độ Key Levels: CHƯA GÁN · bấm MAP KEY LEVELS REGION và quét trọn bảng (cả Short + Long)."
        box = self.key_levels_region.get("box", {})
        return (f"Vùng Key Levels: ĐÃ GÁN · {box.get('w', 0)}×{box.get('h', 0)} px · "
                f"{self.key_levels_region.get('mapped_at', '')} · quét trọn phần Above/Short và Below/Long.")

    def map_key_levels_region(self):
        if not self.liquidation_browser or not self.liquidation_browser.is_alive():
            messagebox.showwarning("KEY LEVELS REGION", "Hãy mở cửa sổ Liquidation và đợi bảng Key Liquidation Levels hiển thị trước.")
            return
        # Leave the Liquidation Chromium in the background; the ROI overlay is topmost.
        self.root.after(150, self._create_liquidation_region_overlay)

    def _create_liquidation_region_overlay(self):
        if self.liquidation_region_overlay and self.liquidation_region_overlay.winfo_exists():
            self.liquidation_region_overlay.deiconify()
            self.liquidation_region_overlay.lift()
            return
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        if self.key_levels_region and self.key_levels_region.get("box"):
            old = self.key_levels_region["box"]
            x, y = int(old.get("x", 80)), int(old.get("y", 80))
            w, h = int(old.get("w", sw * .58)), int(old.get("h", sh * .55))
        else:
            w, h = int(sw * .62), int(sh * .58)
            x, y = max(5, (sw - w)//2), max(35, (sh - h)//2)
        w = max(MIN_OVERLAY_WIDTH, min(sw - x, w))
        h = max(MIN_OVERLAY_HEIGHT, min(sh - y, h))
        self.liquidation_region_overlay = LiquidationRegionOverlay(self.root, self, x=x, y=y, width=w, height=h)
        self.liquidation_region_overlay.lift()
        self.liquidation_region_overlay.focus_force()
        self.status.set("Kéo khung xanh bao trọn bảng Key Liquidation Levels: tiêu đề Short, toàn bộ dòng Short, tiêu đề Long và toàn bộ dòng Long. Bấm ✓ để lưu.")

    def close_liquidation_region_overlay(self):
        if self.liquidation_region_overlay and self.liquidation_region_overlay.winfo_exists():
            self.liquidation_region_overlay.destroy()
        self.liquidation_region_overlay = None
        self.root.deiconify()
        self.root.lift()
        self.status.set("Đã đóng khung chọn vùng Key Levels.")

    def confirm_liquidation_region(self, box):
        if box.get("w", 0) < 180 or box.get("h", 0) < 120:
            raise ValueError("Vùng phải bao trọn bảng Key Levels; tối thiểu 180×120 px.")
        saved_box = dict(box)
        relative_box = None
        mapping_client = None
        try:
            mapping_client = BrowserWorker._find_chromium_client_rect(self, LIQUIDATION_WINDOW_MARKER)
            cw = max(1, int(mapping_client["client_w"]))
            ch = max(1, int(mapping_client["client_h"]))
            relative_box = {
                "x": (float(box["x"]) - float(mapping_client["x"])) / cw,
                "y": (float(box["y"]) - float(mapping_client["y"])) / ch,
                "w": float(box["w"]) / cw,
                "h": float(box["h"]) / ch,
            }
            if not (-0.05 <= relative_box["x"] <= 1.0 and -0.05 <= relative_box["y"] <= 1.0
                    and 0 < relative_box["w"] <= 1.05 and 0 < relative_box["h"] <= 1.05):
                relative_box = None
        except Exception:
            mapping_client = None
            relative_box = None
        if relative_box is not None:
            saved_box["_viewport_relative"] = relative_box
        self.key_levels_region = {
            "box": saved_box,
            "viewport_relative": relative_box,
            "mapping_client": ({k: mapping_client.get(k) for k in ("x", "y", "client_w", "client_h", "title", "pid")}
                                if mapping_client else None),
            "screen_size": [self.root.winfo_screenwidth(), self.root.winfo_screenheight()],
            "mapped_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "description": "Whole Key Liquidation Levels panel ROI; includes Above/Short and Below/Long rows. Stored relative to the Chromium viewport.",
        }
        self._save_key_levels_region()
        if self.liquidation_region_overlay and self.liquidation_region_overlay.winfo_exists():
            self.liquidation_region_overlay.destroy()
        self.liquidation_region_overlay = None
        self.key_levels_region_status.set(self._key_levels_region_label())
        map_mode = "tọa độ viewport-relative" if relative_box is not None else "tọa độ màn hình cũ; hãy MAP lại nếu ảnh preview lệch"
        self.status.set(f"Đã lưu vùng Key Levels ({map_mode}). Capture không đưa Chromium lên trước tool.")

    def _validated_key_levels_region(self, silent=False):
        if not self.key_levels_region or not self.key_levels_region.get("box"):
            if not silent:
                messagebox.showwarning("KEY LEVELS", "Cần bấm MAP KEY LEVELS REGION và quét toàn bộ bảng trước khi Capture.")
            return None
        expected = self.key_levels_region.get("screen_size")
        actual = [self.root.winfo_screenwidth(), self.root.winfo_screenheight()]
        if expected and list(expected) != actual:
            if not silent:
                messagebox.showwarning("KEY LEVELS", f"Độ phân giải màn hình thay đổi từ {expected} sang {actual}. Hãy quét lại vùng tọa độ.")
            return None
        return self.key_levels_region

    def open_liquidation_browser(self):
        """Toggle the independent Liquidation Chromium window."""
        if self.liquidation_browser and self.liquidation_browser.is_alive():
            self.liquidation_browser.send("close")
            self.status.set("Đang đóng cửa sổ Liquidation Chromium…")
            return
        self.liquidation_browser = LiquidationWorker(self.events)
        self.liquidation_browser.start()
        self.status.set("Đang mở CoinGlass Heatmap ở nền; không tự đưa cửa sổ lên trước.")
        self._refresh_browser_toggle_labels()

    def test_selected_liquidation_range(self):
        """Refresh and validate the selected Key Levels range from DOM text only."""
        if not self.liquidation_browser or not self.liquidation_browser.is_alive():
            messagebox.showwarning("KEY LEVELS TEST", "Hãy mở cửa sổ Liquidation và đợi bảng Key Liquidation Levels tải xong.")
            return
        try:
            tab_index = self.key_levels_notebook.index(self.key_levels_notebook.select())
        except Exception:
            tab_index = 0
        tab_index = max(0, min(tab_index, len(LIQUIDATION_RANGES) - 1))
        range_label, range_code = LIQUIDATION_RANGES[tab_index]
        session = LIQUIDATION_CAPTURE_DIR / (f"test_{range_code}_" + now_stamp())
        session.mkdir(parents=True, exist_ok=True)
        self.liquidation_browser.send("test_one_range", {
            "range_label": range_label, "session_dir": str(session),
            "region_box": None, "screen_size": None
        })
        self.status.set(f"Đang REFRESH tab {range_code.upper()} và validate Key Levels bằng DOM…")

    def _show_key_levels_test_preview(self, result):
        """Open a compact evidence window with the full viewport and exact OCR crop side by side."""
        payload = result.get("payload", {})
        viewport_path = result.get("viewport_path")
        roi_path = result.get("roi_path")
        if not viewport_path or not roi_path or not Path(viewport_path).exists() or not Path(roi_path).exists():
            coord = payload.get("coordinate_match", {})
            messagebox.showinfo(
                "KEY LEVELS TEST",
                f"OCR hoàn tất · {coord.get('matched_rows', 0)}/{coord.get('dom_rows', 0)} dòng MATCH · "
                "Ảnh capture đã được xoá sau OCR theo cấu hình. Dữ liệu bảng vẫn được giữ."
            )
            return
        try:
            from PIL import Image, ImageOps, ImageTk
        except Exception as exc:
            messagebox.showerror("KEY LEVELS TEST", f"Không mở được ảnh đối chiếu: {exc}")
            return

        if self.key_levels_test_window is not None and self.key_levels_test_window.winfo_exists():
            self.key_levels_test_window.destroy()
        win = tk.Toplevel(self.root)
        self.key_levels_test_window = win
        win.title(f"Key Levels TEST · {payload.get('range_code', '').upper()} · Image Check")
        win.geometry("1160x650")
        win.minsize(900, 520)
        win.transient(self.root)
        win.protocol("WM_DELETE_WINDOW", lambda: self._close_key_levels_test_preview())
        self.key_levels_test_image_refs = {}

        coord = payload.get("coordinate_match", {})
        status = coord.get("status", "CHECK")
        matched = coord.get("matched_rows", 0)
        dom_count = coord.get("dom_rows", payload.get("row_count", 0))
        ocr_count = coord.get("ocr_rows", 0)
        summary = ttk.Frame(win, padding=(10, 8))
        summary.pack(fill="x")
        ttk.Label(
            summary,
            text=f"{payload.get('range_label', '')} · {payload.get('captured_at_local', '')} · "
                 f"{matched}/{dom_count} dòng MATCH · OCR rows: {ocr_count} · {status}",
            font=("Segoe UI", 10, "bold")
        ).pack(side="left", fill="x", expand=True)
        ttk.Button(summary, text="OPEN SESSION FOLDER", command=lambda p=result.get("session_dir"): self._open_specific_folder(p)).pack(side="right")

        images = ttk.Frame(win, padding=(8, 0, 8, 8))
        images.pack(fill="both", expand=True)
        images.columnconfigure(0, weight=1)
        images.columnconfigure(1, weight=1)
        images.rowconfigure(0, weight=1)

        cards = [
            ("VIEWPORT · Khung đỏ là vùng được quét", viewport_path, "viewport"),
            ("CROP ROI · Ảnh thực tế gửi vào RapidOCR", roi_path, "roi"),
        ]
        for col, (caption, path, key) in enumerate(cards):
            card = ttk.LabelFrame(images, text=caption, padding=6)
            card.grid(row=0, column=col, sticky="nsew", padx=5, pady=5)
            card.rowconfigure(0, weight=1)
            card.columnconfigure(0, weight=1)
            try:
                image = Image.open(path).convert("RGB")
                image = ImageOps.contain(image, (535, 445), method=Image.Resampling.LANCZOS)
                photo = ImageTk.PhotoImage(image)
                self.key_levels_test_image_refs[key] = photo
                label = ttk.Label(card, image=photo, anchor="center")
                label.grid(row=0, column=0, sticky="nsew")
            except Exception as exc:
                ttk.Label(card, text=f"Không hiển thị được ảnh: {exc}").grid(row=0, column=0, sticky="nsew")
            ttk.Label(card, text=Path(path).name, foreground="#555555").grid(row=1, column=0, sticky="w")

        footer = ttk.Frame(win, padding=(10, 4))
        footer.pack(fill="x")
        coord_message = coord.get("message", "")
        ttk.Label(footer, text=coord_message, wraplength=1100).pack(anchor="w")
        ttk.Label(footer, text=f"Dữ liệu đã lưu: {result.get('session_dir', '')}", foreground="#315b85").pack(anchor="w")

    def _close_key_levels_test_preview(self):
        if self.key_levels_test_window is not None and self.key_levels_test_window.winfo_exists():
            self.key_levels_test_window.destroy()
        self.key_levels_test_window = None
        self.key_levels_test_image_refs = {}

    def _open_specific_folder(self, folder_path):
        if not folder_path:
            return
        path = Path(folder_path)
        path.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(path))
        except Exception:
            filedialog.askdirectory(initialdir=str(path), title="Chọn thư mục phiên")

    def capture_liquidation_all(self):
        """Refresh 24H/3D/7D and read Key Liquidation Levels directly from DOM."""
        if not self.liquidation_browser or not self.liquidation_browser.is_alive():
            self.open_liquidation_browser()
            self.status.set("Đã mở CoinGlass Heatmap. Đăng nhập và mở Key Liquidation Levels; tool đọc DOM, không cần MAP/chụp ảnh.")
            return
        session = LIQUIDATION_CAPTURE_DIR / ("session_" + now_stamp())
        session.mkdir(parents=True, exist_ok=True)
        self.liquidation_browser.send("capture_all_ranges", {
            "session_dir": str(session), "region_box": None, "screen_size": None
        })
        self.status.set("Đang refresh và validate DOM Key Liquidation Levels: 24H → 3D → 7D…")

    def open_liquidation_folder(self):
        LIQUIDATION_CAPTURE_DIR.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(LIQUIDATION_CAPTURE_DIR))
        except Exception:
            filedialog.askdirectory(initialdir=str(LIQUIDATION_CAPTURE_DIR), title="Chọn thư mục Key Liquidation Levels")

    def capture_liquidation_one(self, range_label: str):
        if not self.liquidation_browser or not self.liquidation_browser.is_alive():
            messagebox.showwarning("LIQUIDATION", "Hãy mở cửa sổ Liquidation trước.")
            return
        session = LIQUIDATION_CAPTURE_DIR / ("session_" + now_stamp())
        session.mkdir(parents=True, exist_ok=True)
        self.liquidation_browser.send("capture_one_range", {
            "range_label": range_label, "session_dir": str(session),
            "region_box": None, "screen_size": None
        })
        self.status.set(f"Đang đọc Key Liquidation Levels {range_label} từ DOM…")

    def show_liquidation_results(self):
        """Select the integrated Key Liquidation Levels page in the main tool."""
        try:
            self.main_notebook.select(self.key_levels_page)
        except Exception:
            pass

    def _set_key_levels_thumbnail(self, range_code, image_path, captured_at=""):
        """Display the latest captured ROI beside the corresponding Key Levels table."""
        label = self.key_levels_preview_labels.get(range_code)
        if not label or not label.winfo_exists():
            return
        path = Path(image_path) if image_path else None
        if not path or not path.exists():
            label.configure(image="", text="Chưa có ảnh\nChạy ANALYZE")
            self.key_levels_preview_refs.pop(range_code, None)
            self.key_levels_preview_paths.pop(range_code, None)
            self.key_levels_full_image_buttons[range_code].configure(state="disabled")
            self.key_levels_preview_info[range_code].set("Ảnh chưa có trong phiên này")
            return
        try:
            from PIL import Image, ImageTk
            image = Image.open(path).convert("RGB")
            original_size = image.size
            image.thumbnail((260, 560), Image.Resampling.LANCZOS)
            photo = ImageTk.PhotoImage(image)
            label.configure(image=photo, text="")
            self.key_levels_preview_refs[range_code] = photo
            self.key_levels_preview_paths[range_code] = str(path)
            self.key_levels_full_image_buttons[range_code].configure(state="normal")
            stamp = captured_at or datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            self.key_levels_preview_info[range_code].set(f"{stamp}\n{original_size[0]} × {original_size[1]}px · ROI")
        except Exception as exc:
            label.configure(image="", text=f"Không hiển thị ảnh:\n{exc}")
            self.key_levels_preview_info[range_code].set(str(path))

    def _open_key_levels_inline_preview(self, range_code):
        payload = self.liquidation_results.get(range_code) or {}
        roi_path = self.key_levels_preview_paths.get(range_code)
        if not roi_path:
            return
        result = {
            "payload": payload,
            "roi_path": roi_path,
            "viewport_path": payload.get("_viewport_path"),
            "session_dir": payload.get("_session_dir"),
        }
        self._show_key_levels_test_preview(result)

    def _populate_liquidation_tree(self, range_code):
        tree = self.liquidation_result_trees.get(range_code)
        if not tree or not tree.winfo_exists():
            return
        tree.delete(*tree.get_children())
        result = self.liquidation_results.get(range_code)
        if not result:
            return
        counts = {"SHORT": 0, "LONG": 0}
        for row in result.get("levels", []):
            side = row.get("side", "UNKNOWN")
            counts[side] = counts.get(side, 0) + 1
            side_label = f"{side} {counts[side]}"
            coord = row.get("coordinate_status", "NOT MAPPED")
            tree.insert("", "end", values=(side_label, row.get("price_display", ""),
                                             row.get("value_display", ""), row.get("distance_pct", ""), coord),
                        tags=(side,))

    def _handle_liquidation_range_done(self, result):
        payload = result.get("payload", {})
        code = payload.get("range_code")
        if code not in self.liquidation_results:
            return
        payload["_roi_path"] = result.get("roi_path") or payload.get("_roi_path")
        payload["_viewport_path"] = result.get("viewport_path") or payload.get("_viewport_path")
        payload["_session_dir"] = result.get("session_dir") or payload.get("_session_dir")
        self.liquidation_results[code] = payload
        self._populate_liquidation_tree(code)
        self._set_key_levels_thumbnail(code, payload.get("_roi_path"), payload.get("captured_at_local", ""))
        dom = payload.get("dom_validation", {})
        dom_text = f" · DOM {dom.get('valid_row_count', 0)}/{dom.get('row_count', payload.get('row_count', 0))} {dom.get('status', 'DOM_CHECK')}"
        if self.liquidation_result_status is not None:
            self.liquidation_result_status.set(
                f"{payload.get('range_label')} · {payload.get('row_count')} dòng{dom_text} · "
                f"{payload.get('captured_at_local')} · {result.get('session_dir')}"
            )
        self.status.set(
            f"Đã đọc Key Liquidation Levels {payload.get('range_label')}: "
            f"{payload.get('row_count')} dòng{dom_text} · DOM-only, không screenshot/OCR."
        )

    def overlay_title(self):
        target_id = self._mapping_target_id or self.selected_id
        if not target_id:
            return "Đã gán hết indicator"
        row = self._find(target_id)
        if not row:
            return "Chọn indicator trong bảng"
        idx = self.indicators.index(row) + 1
        return f"{idx}/{len(self.indicators)} {row['name']} [{row['tf']}]"

    def _overlay_is_visible(self):
        return bool(self.overlay and self.overlay.winfo_exists() and self.overlay.state() != "withdrawn")

    def _update_overlay_toggle_label(self):
        if hasattr(self, "overlay_toggle_btn"):
            self.overlay_toggle_btn.configure(text="ẨN OVERLAY" if self._overlay_is_visible() else "LẤY TỌA ĐỘ")

    def toggle_overlay(self):
        """Single control to show/hide the movable overlay; selected row is the active indicator."""
        if self._overlay_is_visible():
            self.overlay.withdraw()
            self._update_overlay_toggle_label()
            self.status.set("Đã ẩn Overlay · bấm LẤY TỌA ĐỘ để tiếp tục")
            return
        if not self.selected_id:
            self._select_next_pending()
        if not self.selected_id:
            self.status.set("Chọn indicator trong bảng để gán hoặc cập nhật tọa độ")
            return
        # Do not activate Chromium here. Mapping overlay is an independent topmost
        # window; the user may arrange the chart beside the tool.
        if self.overlay and self.overlay.winfo_exists():
            self._mapping_target_id = self.selected_id
            self.overlay.deiconify()
            self.overlay.attributes("-topmost", True)
            self.overlay.lift()
            self.overlay.refresh_title()
            self._update_overlay_toggle_label()
            self.status.set("Overlay đang hiện · indicator đang chọn: " + self.overlay_title())
            return
        self.root.after(250, self._create_overlay)

    def _create_overlay(self):
        self._mapping_target_id = self.selected_id
        if self.overlay and self.overlay.winfo_exists():
            self.overlay.deiconify(); self.overlay.lift(); self.overlay.refresh_title()
            self._update_overlay_toggle_label()
            return
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        w = min(max(MIN_OVERLAY_WIDTH, int(sw * DEFAULT_OVERLAY_FRACTION)), max(MIN_OVERLAY_WIDTH, sw - 24))
        h = min(180, max(MIN_OVERLAY_HEIGHT, int(sh * 0.18)))
        x = max(10, (sw - w) // 2)
        y = max(40, (sh - h) // 2)
        # Keep the tool window visible; the transparent overlay remains topmost.
        self.overlay = MovableOverlay(self.root, self, x=x, y=y, width=w, height=h)
        self.overlay.attributes("-topmost", True)
        self.overlay.lift(); self.overlay.focus_force()
        self._update_overlay_toggle_label()
        self.status.set("Overlay đang hiện · đang chọn " + self.overlay_title() + " · bấm ✓ để lưu vùng")

    def close_overlay(self):
        if self.overlay and self.overlay.winfo_exists():
            self.overlay.destroy()
        self.overlay = None
        self.root.deiconify(); self.root.lift()
        self._update_overlay_toggle_label()
        self.status.set("Đã đóng Overlay · cấu hình được lưu tự động")

    def _select_next_pending(self):
        row = next((r for r in self.indicators if not r.get("mapped")), None)
        if not row:
            self.selected_id = None
            return
        self.selected_id = row["id"]
        if self.tree.exists(self.selected_id):
            self.tree.selection_set(self.selected_id); self.tree.focus(self.selected_id)
            self.tree.see(self.selected_id)
        if self.overlay and self.overlay.winfo_exists():
            self.overlay.refresh_title()

    def confirm_overlay(self, box):
        # The overlay target is frozen when it is created. A row-selection change
        # in the main Treeview cannot redirect this coordinate to another indicator.
        target_id = self._mapping_target_id or self.selected_id
        row = self._find(target_id) if target_id else None
        if not row:
            self.status.set("Không có indicator mục tiêu. Chọn một dòng rồi bấm LẤY TỌA ĐỘ.")
            if self.overlay and self.overlay.winfo_exists():
                self.overlay._confirming = False
                self.overlay.reset_confirm_button()
            return
        if box["w"] < 30 or box["h"] < 18:
            self.status.set("Vùng quá nhỏ · kéo cạnh hoặc góc để tăng kích thước")
            if self.overlay and self.overlay.winfo_exists():
                self.overlay._confirming = False
                self.overlay.reset_confirm_button()
            return
        previous = {key: row.get(key) for key in ("mapped", "box", "screen_size", "confirmed_at", "scroll_state")}
        row["mapped"] = True
        row["box"] = dict(box)
        row["screen_size"] = [self.root.winfo_screenwidth(), self.root.winfo_screenheight()]
        row["confirmed_at"] = datetime.now().isoformat(timespec="seconds")
        row["scroll_state"] = None
        try:
            saved_path = self._save_config()
        except Exception as exc:
            row.update(previous)
            self.status.set(f"LỖI LƯU TỌA ĐỘ {row['name']}: {type(exc).__name__}: {exc} · file: {CONFIG_FILE}")
            if self.overlay and self.overlay.winfo_exists():
                self.overlay._confirming = False
                self.overlay.reset_confirm_button()
            return
        self._refresh_table()
        confirmed_id = row["id"]
        if self.browser and self.browser.is_alive():
            self.browser.send("snapshot", confirmed_id)
        else:
            row["scroll_state"] = {"window_x": 0, "window_y": 0, "scrollables": []}
            try:
                saved_path = self._save_config()
            except Exception as exc:
                self.status.set(f"Đã lưu tọa độ nhưng không lưu được trạng thái cuộn: {exc}")
        self._mapping_target_id = confirmed_id
        if self.overlay and self.overlay.winfo_exists():
            self.overlay.reset_confirm_button()
            # Automatically hide the mapping overlay after the coordinates are saved.
            # Keep the overlay object alive so the next mapping can reuse its geometry.
            self.overlay.withdraw()
        self._update_overlay_toggle_label()
        mapped = sum(1 for item in self.indicators if item.get("mapped") and item.get("box"))
        self.status.set(f"ĐÃ LƯU TỌA ĐỘ: {row['name']} [{row['tf']}] · Overlay tự ẩn · {mapped}/{EXPECTED_INDICATOR_COUNT} · {CONFIG_FILE.name}")
        # Mapping is stored without creating a persistent screenshot preview.

    def clear_selected(self):
        row = self._find(self.selected_id)
        if not row: return
        row.update(mapped=False, box=None, scroll_state=None, preview_path=None,
                   indicator_value="Chưa TEST", last_test_path=None, last_test_value=None, last_test_at=None)
        self._save_config(); self._refresh_table()
        if self.overlay and self.overlay.winfo_exists(): self.overlay.refresh_title()
        self.status.set(f"Đã gỡ mapping: {row['name']} [{row['tf']}]")

    def _new_session(self):
        if self.session_dir is None:
            self.session_dir = CAPTURE_DIR / ("session_" + now_stamp())
            self.session_dir.mkdir(parents=True, exist_ok=True)
        return self.session_dir

    def _check_screen_size(self, row):
        expected = row.get("screen_size")
        actual = [self.root.winfo_screenwidth(), self.root.winfo_screenheight()]
        if expected and list(expected) != actual:
            return False, f"Kích thước màn hình thay đổi: lúc gán {expected}, hiện tại {actual}. Cần gán lại vùng."
        return True, ""

    @staticmethod
    def _box_for_screenshot(box, logical_screen_size, image_size):
        """Convert Tk screen coordinates to actual screenshot pixels (DPI-aware)."""
        logical_w, logical_h = (logical_screen_size or image_size)
        image_w, image_h = image_size
        sx = image_w / max(1, int(logical_w))
        sy = image_h / max(1, int(logical_h))
        x1 = int(round(float(box["x"]) * sx))
        y1 = int(round(float(box["y"]) * sy))
        x2 = int(round((float(box["x"]) + float(box["w"])) * sx))
        y2 = int(round((float(box["y"]) + float(box["h"])) * sy))
        x1 = max(0, min(image_w - 1, x1)); y1 = max(0, min(image_h - 1, y1))
        x2 = max(x1 + 1, min(image_w, x2)); y2 = max(y1 + 1, min(image_h, y2))
        return (x1, y1, x2, y2)

    def _capture_mapping_preview(self, indicator_id):
        """Capture mapping preview through the Chromium viewport backend."""
        row = self._find(indicator_id)
        if not row or not row.get("box"):
            return
        if not self.browser or not self.browser.is_alive():
            self.status.set("MAPPING đã lưu. Mở Chromium CoinGlass rồi nhấn TEST SELECTED để tạo ảnh đối chiếu.")
            return
        overlay_was_visible = bool(self.overlay and self.overlay.winfo_exists() and self.overlay.state() != "withdrawn")
        if overlay_was_visible:
            self.overlay.withdraw()
        # Keep the main tool window visible; Playwright viewport screenshots are independent
        # of desktop z-order and do not require lowering the tool or activating Chromium.
        session = self._new_session()
        self.browser.send("capture_viewport", {"indicator_id": indicator_id, "box": row["box"],
                           "session_dir": str(session), "mode": "preview"})
        self._pending_overlay_restore = overlay_was_visible
        self.status.set(f"Đang chụp viewport để kiểm tra mapping: {row['name']} [{row['tf']}]…")

    def _capture_one(self, indicator_id):
        row = self._find(indicator_id)
        if not row or not row.get("mapped") or not row.get("box"):
            return
        if not self.browser or not self.browser.is_alive():
            self.status.set("Không chụp được: Chromium chưa chạy. Nhấn OPEN CHART (BACKGROUND) trước.")
            return
        overlay_was_visible = bool(self.overlay and self.overlay.winfo_exists() and self.overlay.state() != "withdrawn")
        if overlay_was_visible:
            self.overlay.withdraw()
        # Keep the main tool window visible; Playwright viewport screenshots are independent
        # of desktop z-order and do not require lowering the tool or activating Chromium.
        session = self._new_session()
        self.browser.send("capture_viewport", {"indicator_id": indicator_id, "box": row["box"],
                           "session_dir": str(session), "mode": "test"})
        self._pending_overlay_restore = False
        self.status.set(f"Đang chụp Chromium viewport: {row['name']} [{row['tf']}]…")

    def _handle_capture_batch_done(self, payload):
        captures = payload.get("captures") or []
        frame_count = int(payload.get("frame_count") or 1)
        detail = "cùng một khung hình" if frame_count == 1 else f"{frame_count} khung hình theo vị trí cuộn đã lưu"
        self.status.set(f"Đã chụp {len(captures)} ROI trong {detail} · OCR song song bằng worker tái sử dụng…")
        worker = threading.Thread(target=self._process_capture_batch_ocr, args=(payload,),
                                  name="IndicatorOCRCoordinator", daemon=True)
        worker.start()

    def _process_capture_batch_ocr(self, payload):
        try:
            ocr_started = time.perf_counter()
            captures = payload.get("captures") or []
            def read_one(item):
                row_id = item.get("indicator_id")
                signed = row_id in BTCAnalysisEngine.SIGNED_FLOW_IDS or row_id == "funding_4h"
                dynamic_path = Path(item["dynamic_scan_path"]) if item.get("dynamic_scan_path") else None
                raw = ""
                if row_id == "btc_price":
                    raw = BTCAnalysisEngine._validated_btc_price_candidate(item.get("btc_price_dom_value")) or ""
                    # BTC Price is a single value: never search orange/green badges.
                    dynamic_path = None
                if not raw:
                    raw = self._run_ocr(Path(item["crop_path"]), signed_metric=signed,
                                        dynamic_scan_path=dynamic_path, metric_id=row_id)
                return {"item": item, "raw": raw}
            # Executor persists for the lifetime of the app; worker-local OCR models
            # are initialized once and reused on later capture batches.
            executor = self._indicator_ocr_executor
            results = list(executor.map(read_one, captures))
            ocr_duration_ms = round((time.perf_counter() - ocr_started) * 1000, 1)
            self.events.put(("capture_batch_ocr_done", {
                "results": results,
                "ocr_duration_ms": ocr_duration_ms,
                "captured_at": payload.get("captured_at") or datetime.now().isoformat(timespec="milliseconds"),
                "session_dir": payload.get("session_dir"),
                "capture_mode": payload.get("capture_mode", "frames_grouped_by_saved_scroll_state"),
                "frame_count": payload.get("frame_count") or 1,
            }))
        except Exception as exc:
            self.events.put(("capture_batch_ocr_error", {"error": f"{type(exc).__name__}: {exc}"}))

    def _handle_capture_batch_ocr_done(self, payload):
        captured_at = payload.get("captured_at") or datetime.now().isoformat(timespec="milliseconds")
        audit_path = Path(payload.get("session_dir") or self.session_dir or CAPTURE_DIR) / "audit.jsonl"
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        with audit_path.open("a", encoding="utf-8") as audit:
            for result in payload.get("results") or []:
                item, raw = result.get("item") or {}, result.get("raw") or ""
                row = self._find(item.get("indicator_id"))
                if not row:
                    continue
                crop_path = item.get("crop_path")
                row["preview_path"] = str(crop_path) if crop_path and Path(crop_path).exists() else None
                row["last_test_path"] = row["preview_path"]
                row["last_viewport_path"] = item.get("viewport_path")
                row["last_test_value"] = raw
                row["indicator_value"] = raw.strip() if raw else ""
                row_captured_at = item.get("captured_at") or captured_at
                row["preview_captured_at"] = row_captured_at
                row["last_test_at"] = row_captured_at
                event = {
                    "captured_at": row_captured_at, "indicator_id": row["id"], "indicator": row["name"],
                    "timeframe": row["tf"], "screen_box": row.get("box"),
                    "crop_box_css": item.get("crop_box_css"), "crop_box_image": item.get("crop_box_image"),
                    "viewport_size": item.get("viewport_size"), "screenshot_size": item.get("screenshot_size"),
                    "device_pixel_ratio": item.get("device_pixel_ratio"), "client_window": item.get("client_window"),
                    "url": item.get("url"), "page_title": item.get("page_title"), "ocr_text": raw,
                    "btc_price_source": ("COINGLASS_DOM" if row.get("id") == "btc_price" and BTCAnalysisEngine._validated_btc_price_candidate(item.get("btc_price_dom_value")) else "ROI_OCR"),
                    "image_saved": bool(item.get("crop_path") and Path(item["crop_path"]).exists()),
                    "crop_image_path": item.get("crop_path"),
                    "viewport_image_path": item.get("viewport_path"),
                    "color_scan_image_path": item.get("dynamic_scan_path"),
                    "batch_screenshot_path": item.get("batch_screenshot_path"),
                    "status": "READ" if raw and not raw.startswith(("OCR ERROR", "OCR không phát hiện")) else "CHECK",
                    "ocr_engine": "RapidOCR/DOM", "ocr_parallel_worker": True,
                    "capture_frame_id": item.get("capture_frame_id"),
                    "scroll_state_group": item.get("scroll_state_group"),
                }
                audit.write(json.dumps(event, ensure_ascii=False) + "\n")
        self._save_config()
        self._refresh_table()
        self.capture_mode = None
        self._capture_both_indicators_done = True
        frame_count = int(payload.get("frame_count") or 1)
        frame_text = "cùng một ảnh" if frame_count == 1 else f"{frame_count} ảnh theo vị trí cuộn"
        ocr_ms = payload.get("ocr_duration_ms")
        ocr_text = f" · OCR {float(ocr_ms):.0f} ms" if isinstance(ocr_ms, (int, float)) else ""
        if getattr(self, "_capture_both_active", False):
            self.status.set(f"Đã OCR {len(payload.get('results') or [])} ROI từ {frame_text}{ocr_text} · ảnh được giữ trong {payload.get('session_dir')} · đang chờ Liquidation hoàn tất.")
            self._maybe_finish_capture_both()
        else:
            self.status.set(f"TEST/CAPTURE ALL MAPPED hoàn tất · {len(payload.get('results') or [])} ROI{ocr_text} · ảnh được giữ trong {payload.get('session_dir')} · chưa chạy BTC Analysis.")
    def _handle_capture_done(self, payload):
        row = self._find(payload.get("indicator_id"))
        if not row:
            return
        mode = payload.get("mode", "test")
        if self.capture_mode and self.capture_mode.startswith("single:"):
            self.capture_mode = None
        image_path = Path(payload["crop_path"])
        viewport_path = Path(payload["viewport_path"])
        if mode == "preview":
            row["preview_path"] = str(image_path) if image_path.exists() else None
            row["last_test_path"] = row["preview_path"]
            row["last_viewport_path"] = str(viewport_path) if viewport_path.exists() else None
            row["preview_captured_at"] = datetime.now().isoformat(timespec="seconds")
            self._save_config(); self._refresh_table()
            self.status.set(f"Đã kiểm tra mapping: {row['name']} [{row['tf']}] · ảnh giữ tại {image_path.parent}")
            if getattr(self, "_pending_overlay_restore", False) and self.overlay and self.overlay.winfo_exists():
                self.overlay.deiconify(); self.overlay.attributes("-topmost", True); self.overlay.lift()
                self._update_overlay_toggle_label()
            self._pending_overlay_restore = False
            return
        dynamic_scan = Path(payload["dynamic_scan_path"]) if payload.get("dynamic_scan_path") else None
        raw = ""
        if row["id"] == "btc_price":
            raw = BTCAnalysisEngine._validated_btc_price_candidate(payload.get("btc_price_dom_value")) or ""
            # BTC Price has no orange/green badge semantics; OCR the mapped ROI directly.
            dynamic_scan = None
        if not raw:
            raw = self._run_ocr(image_path,
                                signed_metric=(row["id"] in BTCAnalysisEngine.SIGNED_FLOW_IDS or row["id"] == "funding_4h"),
                                dynamic_scan_path=dynamic_scan, metric_id=row["id"])
        captured_at = datetime.now().isoformat(timespec="milliseconds")
        row["preview_path"] = str(image_path) if image_path.exists() else None
        row["last_test_path"] = row["preview_path"]
        row["last_viewport_path"] = str(viewport_path) if viewport_path.exists() else None
        row["last_test_value"] = raw
        row["indicator_value"] = raw.strip() if raw else ""
        row["preview_captured_at"] = captured_at
        row["last_test_at"] = captured_at
        self._save_config(); self._refresh_table()
        # The matching crop remains visible in the active-indicator screenshot column.
        event = {
            "captured_at": captured_at, "indicator_id": row["id"], "indicator": row["name"],
            "timeframe": row["tf"], "screen_box": row.get("box"),
            "crop_box_css": payload.get("crop_box_css"), "crop_box_image": payload.get("crop_box_image"),
            "viewport_size": payload.get("viewport_size"), "screenshot_size": payload.get("screenshot_size"),
            "device_pixel_ratio": payload.get("device_pixel_ratio"),
            "client_window": payload.get("client_window"), "url": payload.get("url"),
            "page_title": payload.get("page_title"), "ocr_text": raw,
            "btc_price_source": ("COINGLASS_DOM" if row["id"] == "btc_price" and BTCAnalysisEngine._validated_btc_price_candidate(payload.get("btc_price_dom_value")) else "ROI_OCR"),
            "image_saved": bool(payload.get("crop_path") and Path(payload["crop_path"]).exists()),
            "crop_image_path": payload.get("crop_path"),
            "viewport_image_path": payload.get("viewport_path"),
            "color_scan_image_path": payload.get("dynamic_scan_path"),
            "status": "READ" if raw and not raw.startswith("OCR ERROR") and not raw.startswith("OCR không phát hiện") else "CHECK",
            "ocr_engine": "RapidOCR/DOM",
        }
        with (self._new_session() / "audit.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
        self.status.set(f"TEST {row['name']} [{row['tf']}] · OCR: {(raw or 'không đọc được').replace(chr(10), ' ')[:100]} · ảnh giữ tại {image_path.parent}")
        self._pending_overlay_restore = False
        if self.pending_capture:
            self.root.after(300, self._capture_next)
        elif self.capture_mode == "capture":
            self.root.after(100, self._capture_next)

    @staticmethod
    def _extract_rapid_text(result) -> str:
        """Extract text from RapidOCR 3.x output and recognition-only output."""
        if result is None:
            return ""
        txts = getattr(result, "txts", None)
        if txts is not None:
            parts = []
            for item in txts:
                # Detection output: tuple[str, ...]; recognition-only output may
                # contain (text, confidence) pairs.
                if isinstance(item, (tuple, list)):
                    item = item[0] if item else ""
                value = str(item).strip() if item is not None else ""
                if value:
                    parts.append(value)
            return " ".join(parts)

        # Compatibility with the legacy rapidocr_onnxruntime result format.
        if isinstance(result, tuple) and len(result) == 2:
            result = result[0]
        if isinstance(result, (list, tuple)):
            parts = []
            for item in result:
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    value = str(item[1]).strip()
                else:
                    value = str(item).strip() if item else ""
                if value:
                    parts.append(value)
            return " ".join(parts)
        return ""

    def _read_color_badge(self, engine, badge_image, badge_path: Path) -> str:
        """OCR one detected color badge; save the clean badge crop for audit."""
        from PIL import Image, ImageOps, ImageEnhance, ImageFilter
        badge_path.parent.mkdir(parents=True, exist_ok=True)
        badge_image.save(badge_path)
        width, height = badge_image.size
        if width < 8 or height < 6:
            return "UNREADABLE"
        scale = max(3, min(6, int(96 / max(1, height)) + 1))
        gray = ImageOps.grayscale(badge_image)
        gray = ImageOps.autocontrast(gray, cutoff=1)
        gray = ImageEnhance.Contrast(gray).enhance(1.9)
        enlarged = gray.resize((width * scale, height * scale), Image.Resampling.LANCZOS)
        enlarged = enlarged.filter(ImageFilter.UnsharpMask(radius=1.1, percent=145, threshold=2))
        variants = [badge_image, enlarged, ImageOps.invert(enlarged),
                    ImageOps.invert(enlarged).point(lambda p: 255 if p > 150 else 0)]
        best = ""
        for idx, variant in enumerate(variants):
            variant_path = badge_path.with_name(f"{badge_path.stem}_v{idx}.png")
            try:
                variant.save(variant_path)
                result = engine(str(variant_path))
                raw = self._extract_rapid_text(result)
                tokens = BTCAnalysisEngine._num_tokens(raw)
                if len(tokens) == 1:
                    return tokens[0]["display"]
                if raw and not best:
                    best = raw
                if idx >= 1:
                    try:
                        rec_result = engine(str(variant_path), use_det=False, use_cls=False, use_rec=True)
                        rec_text = self._extract_rapid_text(rec_result)
                        rec_tokens = BTCAnalysisEngine._num_tokens(rec_text)
                        if len(rec_tokens) == 1:
                            return rec_tokens[0]["display"]
                        if rec_text and not best:
                            best = rec_text
                    except TypeError:
                        pass
                    except Exception:
                        pass
            except Exception:
                continue
            finally:
                try:
                    if variant_path.exists():
                        variant_path.unlink()
                except Exception:
                    pass
        return best or "UNREADABLE"

    def _run_ocr(self, image_path: Path, signed_metric: bool = False, dynamic_scan_path: Path | None = None,
                 metric_id: str | None = None) -> str:
        """Run RapidOCR with enhanced fallbacks for small numeric dashboard badges.

        CoinGlass badges can be very short (roughly 20-35 px high). The normal
        detector may return an empty RapidOCROutput for such a crop, even when
        the digits are visually clear. We retry with upscaled/high-contrast and
        inverted crops, then recognition-only mode because the selected ROI is
        already intended to isolate one value.
        """
        try:
            def _guard_oi_delta_ocr(candidate_text):
                if BTCAnalysisEngine._is_suspicious_oi_delta_integer(metric_id, candidate_text):
                    return (
                        "OCR ERROR: OI Delta có thể mất dấu âm/dấu thập phân "
                        "(số nguyên dài chưa định dạng). Kiểm tra lại ảnh ROI; "
                        "không dùng giá trị này để phân tích."
                    )
                return candidate_text

            if threading.current_thread().name.startswith("IndicatorOCR"):
                engine = getattr(_OCR_THREAD_LOCAL, "engine", None)
                if engine is None:
                    from rapidocr import RapidOCR
                    engine = RapidOCR()
                    _OCR_THREAD_LOCAL.engine = engine
            else:
                if self.ocr_engine is None:
                    from rapidocr import RapidOCR
                    self.ocr_engine = RapidOCR()
                engine = self.ocr_engine

            from PIL import Image, ImageOps, ImageEnhance, ImageFilter, ImageStat

            with Image.open(image_path) as opened:
                original = opened.convert("RGB")
            width, height = original.size
            if width < 2 or height < 2:
                return f"OCR ERROR: Ảnh crop quá nhỏ ({width}x{height}). Hãy tăng kích thước vùng chọn."

            # First look for orange/green value badges inside the exact mapped ROI.
            # No scan extension is allowed beyond the user's saved rectangle.
            if dynamic_scan_path and Path(dynamic_scan_path).exists():
                try:
                    with Image.open(dynamic_scan_path) as scan_opened:
                        scan_image = scan_opened.convert("RGB")
                    badge_regions = find_colored_value_badges(scan_image)
                    detected = any(badge_regions.get(color) for color in ("orange", "green"))
                    if detected:
                        readable = {}
                        for color in ("orange", "green"):
                            regions = badge_regions.get(color) or []
                            if not regions:
                                continue
                            bx1, by1, bx2, by2 = regions[0]["box"]
                            # Keep the exact mapped horizontal ROI; include the white
                            # minus glyph on the same badge row when present.
                            band_y1 = max(0, by1 - 2)
                            band_y2 = min(scan_image.height, by2 + 2)
                            badge = scan_image.crop((0, band_y1, scan_image.width, band_y2))
                            badge_path = Path(dynamic_scan_path).with_name(
                                f"{Path(dynamic_scan_path).stem}_{color}_badge.png")
                            value_text = self._read_color_badge(engine, badge, badge_path)
                            value_tokens = BTCAnalysisEngine._num_tokens(value_text)
                            if len(value_tokens) == 1:
                                readable[color] = value_tokens[0]["display"]
                        if len(readable) == 2:
                            # Numeric-only pair: orange first, green second.
                            pair_text = f"{readable['orange']}; {readable['green']}"
                            return pair_text
                        if len(readable) == 1:
                            badge_text = next(iter(readable.values()))
                            if not BTCAnalysisEngine._is_suspicious_oi_delta_integer(metric_id, badge_text):
                                return badge_text
                            # Do not PASS an OI Delta badge such as "10001"; continue
                            # with the full ROI and require a formatted, unambiguous read.
                        # No trustworthy badge number: continue to regular ROI OCR.
                except Exception:
                    # Fall back to the original mapped ROI if color segmentation fails.
                    pass

            # 1) First try the exact crop. For signed metrics, do not stop at a
            # digits-only read: try enhanced variants too, because RapidOCR may drop a faint minus.
            best_text = ""
            minus_pattern = re.compile(r"[-−–—－﹣]\s*\d")
            try:
                result = engine(str(image_path))
                text = self._extract_rapid_text(result)
                if text:
                    if not signed_metric or minus_pattern.search(text):
                        return _guard_oi_delta_ocr(text)
                    best_text = text
            except Exception:
                pass

            # Pad and upscale; padding prevents glyph edges from touching the ROI.
            scale = max(3, min(6, int(96 / max(1, height)) + 1))
            target_size = (max(1, width * scale), max(1, height * scale))
            gray = ImageOps.grayscale(original)
            gray = ImageOps.autocontrast(gray, cutoff=1)
            gray = ImageEnhance.Contrast(gray).enhance(1.8)
            enlarged = gray.resize(target_size, Image.Resampling.LANCZOS)
            enlarged = enlarged.filter(ImageFilter.UnsharpMask(radius=1.2, percent=150, threshold=2))

            inverted = ImageOps.invert(enlarged)
            # Binarized black-on-white variant for bright numeric text on dark tiles.
            threshold = 165
            binary = inverted.point(lambda p: 255 if p > threshold else 0).convert("L")

            variants = [
                ("upscaled_gray", enlarged),
                ("inverted", inverted),
                ("binary_inverted", binary),
            ]
            for _name, image_variant in variants:
                # Use a neutral border to separate the string from crop edges.
                padded = ImageOps.expand(image_variant, border=(18, 14, 18, 14), fill=255)
                try:
                    result = engine(padded)
                    text = self._extract_rapid_text(result)
                    if text:
                        if not signed_metric or minus_pattern.search(text):
                            return _guard_oi_delta_ocr(text)
                        if not best_text:
                            best_text = text
                except Exception:
                    continue

            # 2) Recognition-only fallback: mapped ROI is already a focused crop.
            # RapidOCR 3.x returns TextRecOutput.txts for use_det=False.
            for image_variant in (enlarged, inverted, binary):
                padded = ImageOps.expand(image_variant, border=(24, 16, 24, 16), fill=255)
                try:
                    result = engine(
                        padded, use_det=False, use_cls=False, use_rec=True
                    )
                    text = self._extract_rapid_text(result)
                    if text:
                        if not signed_metric or minus_pattern.search(text):
                            return _guard_oi_delta_ocr(text)
                        if not best_text:
                            best_text = text
                except TypeError:
                    # An older RapidOCR build may not expose per-call switches.
                    break
                except Exception:
                    continue

            if best_text:
                return _guard_oi_delta_ocr(best_text)
            return ""
        except ImportError as exc:
            missing = getattr(exc, "name", None) or "module phụ thuộc"
            return (
                f"OCR ERROR: Không import được {missing}.\n"
                f"Python đang chạy: {sys.executable}\n"
                f"Phiên bản Python: {sys.version.split()[0]}\n"
                "Đóng mọi cửa sổ app cũ và chạy RUN_CoinGlass_Capture_v2_27_0.bat "
                "để cài và mở app bằng cùng một Python. Không mở file .py trực tiếp.\n"
                f'Lệnh cài đúng môi trường này: "{sys.executable}" -m pip install --upgrade rapidocr onnxruntime\n'
                f"Chi tiết: {type(exc).__name__}: {exc}"
            )
        except Exception as exc:
            return f"OCR ERROR: {type(exc).__name__}: {exc}"

    def test_selected(self):
        row = self._find(self.selected_id)
        if not row or not row.get("mapped"):
            messagebox.showwarning("TEST SELECTED", "Chọn indicator trong bảng → nhấn LẤY TỌA ĐỘ → chỉnh khung → bấm ✓ bên ngoài khung. Sau khi lưu mapping, dòng đó vẫn được chọn; nhấn TEST SELECTED để xem ảnh crop và số liệu OCR.")
            return
        self._restore_then_capture(row)

    def _start_batch_indicator_capture(self, rows, mode="capture"):
        if not rows:
            return
        if not self.browser or not self.browser.is_alive():
            messagebox.showwarning("CAPTURE INDICATORS", "Chart Chromium chưa mở. Chờ cửa sổ Chart khởi động xong rồi thử lại.")
            return
        session = self._new_session()
        self.pending_capture = []
        self.capture_mode = "capture_batch"
        self.browser.send("capture_all_indicators", {
            "rows": [{"id": r["id"], "box": r["box"], "scroll_state": r.get("scroll_state") or {}} for r in rows],
            "session_dir": str(session), "mode": mode,
        })
        self.status.set(f"Đang chụp 1 ảnh Chart duy nhất và cắt {len(rows)} tọa độ ROI · không cuộn trang…")

    def test_all_mapped(self):
        rows = [r for r in self.indicators if r.get("mapped") and r.get("box")]
        if not rows:
            messagebox.showwarning("TEST ALL", "Chưa có indicator nào được gán.")
            return
        self._start_batch_indicator_capture(rows, "test")

    def capture_all_mapped(self):
        rows = [r for r in self.indicators if r.get("mapped") and r.get("box")]
        if not rows:
            messagebox.showwarning("CAPTURE ALL", "Chưa có indicator nào được gán.")
            return
        self._start_batch_indicator_capture(rows, "capture")

    def _restore_then_capture(self, row):
        if self.browser and self.browser.is_alive() and row.get("scroll_state"):
            self.capture_mode = "single:" + row["id"]
            self.browser.send("restore", {"indicator_id": row["id"], "state": row["scroll_state"]})
        else:
            self._capture_one(row["id"])

    def _start_capture_queue(self, ids, mode):
        self.pending_capture = list(ids)
        self.capture_mode = mode
        self._capture_next()

    def _capture_next(self):
        if not self.pending_capture:
            mode = self.capture_mode
            self.capture_mode = None
            self.status.set(f"Hoàn tất {mode or 'capture'} · ảnh và audit được giữ trong thư mục phiên")
            if getattr(self, "_capture_both_active", False):
                self._capture_both_indicators_done = True
                self._maybe_finish_capture_both()
            return
        indicator_id = self.pending_capture.pop(0)
        row = self._find(indicator_id)
        if not row: return self._capture_next()
        if self.browser and self.browser.is_alive() and row.get("scroll_state"):
            self.browser.send("restore", {"indicator_id": indicator_id, "state": row["scroll_state"]})
        else:
            # Wait for this capture_done event before advancing; never queue multiple
            # indicator screenshots against one page at overlapping scroll positions.
            self._capture_one(indicator_id)

    def open_session_folder(self):
        path = self.session_dir or CAPTURE_DIR
        path.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(path))
        except Exception:
            filedialog.askdirectory(initialdir=str(path), title="Chọn thư mục phiên")

    def _poll_events(self):
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "github_upload_done":
                    self._github_upload_active = False
                    self._refresh_github_upload_buttons()
                    commit_sha = str(payload.get("commit_sha") or "")
                    created_label = "đã tạo mới" if payload.get("created") else "đã cập nhật"
                    message = (
                        f"Upload thành công: {created_label} GitHub report.\\n\\n"
                        f"Commit: {commit_sha}\\n"
                        f"File: {payload.get('url', '')}"
                    )
                    self.analysis_status_var.set(
                        ("Auto upload thành công · " if payload.get("automatic") else "GitHub upload thành công · ")
                        + commit_sha[:12]
                    )
                    self.status.set("Đã upload Binance Full Report lên GitHub · main/binance_report.")
                    if not payload.get("automatic"):
                        messagebox.showinfo("UPLOAD REPORT · SUCCESS", message)
                elif kind == "github_upload_error":
                    self._github_upload_active = False
                    status_code = payload.get("status_code")
                    if status_code in (401, 403):
                        self._github_token = None
                    self._refresh_github_upload_buttons()
                    error_text = str(payload.get("message") or "Không rõ lỗi")
                    self.analysis_status_var.set(
                        ("Auto upload lỗi · " if payload.get("automatic") else "GitHub upload lỗi · ")
                        + error_text[:180]
                    )
                    self.status.set("GitHub upload thất bại · " + error_text[:220])
                    if not payload.get("automatic"):
                        messagebox.showerror("UPLOAD REPORT · FAILED", error_text)
                elif kind == "browser_window_created":
                    self._schedule_startup_liquidation()
                elif kind == "liquidation_window_created":
                    # Keep the current desktop focus; Chromium is opened independently.
                    pass
                elif kind == "keep_tool_front":
                    # Intentionally ignore: background browser startup must not steal focus.
                    pass
                elif kind == "browser_ready":
                    self._refresh_browser_toggle_labels()
                    self.status.set("Chart Monitor đã sẵn sàng ở nền.")
                elif kind == "browser_error":
                    self.status.set("Chart Chromium: " + str(payload))
                    self._schedule_startup_liquidation()
                    if getattr(self, "_capture_both_active", False):
                        self._capture_both_errors.append("Chart Chromium: " + str(payload))
                        self._capture_both_indicators_done = True
                        self._maybe_finish_capture_both()
                elif kind == "liquidation_browser_ready":
                    self._refresh_browser_toggle_labels()
                    self.status.set(
                        "Đã mở 3 tab CoinGlass Heatmap ở nền; tool vẫn ở phía trước. Chọn Range theo thứ tự tab: "
                        "24H = 24 hour · 3D = 3 day · 7D = 1 week. ANALYZE refresh và capture 3 tab song song; CoinGlass không cấp metric."
                    )
                elif kind == "liquidation_browser_error":
                    self.status.set("Liquidation Chromium: " + str(payload))
                    if getattr(self, "_capture_both_active", False):
                        self._capture_both_errors.append("Liquidation Chromium: " + str(payload))
                        self._capture_both_liquidation_done = True
                        self._maybe_finish_capture_both()
                elif kind in ("browser_closed", "liquidation_browser_closed"):
                    self._refresh_browser_toggle_labels()
                    self.status.set("Đã đóng cửa sổ " + ("Chart" if kind == "browser_closed" else "CoinGlass Heatmap") + ".")
                    if getattr(self, "_capture_both_active", False):
                        if kind == "browser_closed":
                            self._capture_both_errors.append("Chart Chromium đã đóng giữa lượt chạy")
                            self._capture_both_indicators_done = True
                        else:
                            self._capture_both_errors.append("Liquidation Chromium đã đóng giữa lượt chạy")
                            self._capture_both_liquidation_done = True
                        self._maybe_finish_capture_both()
                elif kind == "liquidation_range_done":
                    self._handle_liquidation_range_done(payload)
                elif kind == "liquidation_test_done":
                    self._handle_liquidation_range_done(payload)
                    p = payload.get("payload", {})
                    self.status.set(
                        f"TEST {p.get('range_code', '').upper()} hoàn tất · "
                        f"{p.get('coordinate_match', {}).get('matched_rows', 0)}/"
                        f"{p.get('coordinate_match', {}).get('dom_rows', 0)} dòng MATCH · "
                        "ảnh phiên được giữ để đối chiếu; dữ liệu bảng vẫn được giữ."
                    )
                elif kind == "liquidation_test_error":
                    messagebox.showerror(
                        "KEY LEVELS TEST",
                        f"TEST {payload.get('range_label', '')} lỗi: {payload.get('error', 'Không rõ lỗi')}"
                    )
                    self.status.set(f"TEST Key Levels lỗi: {payload.get('error', '')}")
                elif kind == "liquidation_range_error":
                    self.status.set(f"Key Levels {payload.get('range_label')} lỗi: {payload.get('error')}")
                    if getattr(self, "_capture_both_active", False):
                        self._capture_both_warnings.append(f"{payload.get('range_label')}: {payload.get('error')}")
                    if self.liquidation_result_status is not None:
                        self.liquidation_result_status.set(self.status.get())
                elif kind == "liquidation_all_done":
                    if getattr(self, "_capture_both_active", False):
                        self._capture_both_liquidation_done = True
                        self._capture_both_liquidation_success_count = int(payload.get("success_count") or 0)
                        self._maybe_finish_capture_both()
                    self.status.set(
                        f"Hoàn tất Key Levels: {payload.get('success_count')}/3 range · "
                        f"Lưu tại {payload.get('session_dir')}"
                    )
                    if self.liquidation_result_status is not None:
                        self.liquidation_result_status.set(self.status.get())
                elif kind == "binance_metrics_done":
                    self._binance_metrics_payload = payload
                    self.indicators = payload.get("rows") or BinanceMetricDataProvider.build_rows({})
                    self._refresh_table()
                    self._capture_both_indicators_done = True
                    self.status.set(
                        "Binance metrics: " + str(payload.get("available_metrics", 0)) + "/" +
                        str(payload.get("expected_metrics", EXPECTED_INDICATOR_COUNT)) + " READY · " +
                        str(payload.get("fetch_duration_ms", "—")) + " ms"
                    )
                    self._maybe_finish_capture_both()
                elif kind == "ohlc_fetch_done":
                    self._capture_both_ohlc_data = payload
                    self._capture_both_ohlc_done = True
                    if payload.get("status") == "READY":
                        self.status.set(f"OHLC BTCUSDT đã nhận đủ 15m/1H/4H · {payload.get('fetch_duration_ms')} ms")
                    else:
                        errors = "; ".join(payload.get("errors") or [])
                        self.status.set("OHLC không khả dụng · Entry/SL sẽ giữ WAIT · " + errors[:240])
                    self._maybe_finish_capture_both()
                elif kind == "scroll_snapshot":
                    row = self._find(payload.get("indicator_id"))
                    if row:
                        row["scroll_state"] = payload.get("state")
                        self._save_config()
                        self.status.set(f"Đã lưu vị trí cuộn cho {row['name']} [{row['tf']}]")
                elif kind == "restore_done":
                    if self.capture_mode and self.capture_mode.startswith("single:"):
                        indicator_id = self.capture_mode.split(":", 1)[1]
                        self.capture_mode = None
                        self.root.after(150, lambda iid=indicator_id: self._capture_one(iid))
                    else:
                        indicator_id = payload
                        self.root.after(150, lambda iid=indicator_id: self._capture_one(iid))
                elif kind == "capture_done":
                    self._handle_capture_done(payload)
                elif kind == "capture_batch_done":
                    self._handle_capture_batch_done(payload)
                elif kind == "capture_batch_ocr_done":
                    self._handle_capture_batch_ocr_done(payload)
                elif kind == "capture_batch_ocr_error":
                    self.capture_mode = None
                    self._capture_both_indicators_done = True
                    error_text = "OCR BATCH: " + str(payload.get("error"))
                    self.status.set(error_text)
                    if getattr(self, "_capture_both_active", False):
                        self._capture_both_errors.append(error_text)
                        self._maybe_finish_capture_both()
                elif kind == "capture_batch_error":
                    self.capture_mode = None
                    error_text = "CAPTURE BATCH: " + str(payload.get("error"))
                    self.status.set(error_text)
                    self._capture_both_indicators_done = True
                    if getattr(self, "_capture_both_active", False):
                        self._capture_both_errors.append(error_text)
                        self._maybe_finish_capture_both()
                elif kind == "capture_error":
                    self._pending_overlay_restore = False
                    if self.overlay and self.overlay.winfo_exists():
                        self.overlay.deiconify(); self.overlay.attributes("-topmost", True); self.overlay.lift()
                        self._update_overlay_toggle_label()
                    self.status.set("CHỤP VIEWPORT LỖI: " + str(payload.get("error")))
                    if self.pending_capture:
                        self.pending_capture.clear()
                        self.capture_mode = None
                    if getattr(self, "_capture_both_active", False):
                        self._capture_both_errors.append("Chart capture: " + str(payload.get("error")))
                        self._capture_both_indicators_done = True
                        self._maybe_finish_capture_both()
                elif kind == "restore_error":
                    self.status.set(f"Không khôi phục được scroll của {payload.get('indicator_id')}: {payload.get('error')}")
                    if self.capture_mode and self.capture_mode.startswith("single:"):
                        self.capture_mode = None
                    else:
                        self.root.after(250, self._capture_next)
        except queue.Empty:
            pass
        self.root.after(150, self._poll_events)

    def close(self):
        if self._closing:
            return
        self._closing = True
        self._github_token = None
        self._auto_enabled = False
        if self._auto_after_id is not None:
            try:
                self.root.after_cancel(self._auto_after_id)
            except Exception:
                pass
            self._auto_after_id = None

        # Close Playwright contexts first; this also interrupts startup navigation or a capture.
        workers = (self.browser, self.liquidation_browser)
        for worker in workers:
            if worker:
                try:
                    worker.request_stop()
                except Exception:
                    try:
                        worker.stop_event.set()
                        worker.send("close")
                    except Exception:
                        pass

        # ThreadPoolExecutor threads are non-daemon and can keep the launching CMD alive.
        # Cancel queued jobs and wait for in-flight OCR jobs to finish cleanly.
        if not self._indicator_ocr_shutdown:
            self._indicator_ocr_shutdown = True
            try:
                self._indicator_ocr_executor.shutdown(wait=True, cancel_futures=True)
            except Exception:
                pass

        for worker in workers:
            if worker and worker.is_alive():
                try:
                    worker.join(timeout=8.0)
                except Exception:
                    pass

        if self.overlay and self.overlay.winfo_exists():
            self.overlay.destroy()
        if self.liquidation_region_overlay and self.liquidation_region_overlay.winfo_exists():
            self.liquidation_region_overlay.destroy()
        self.root.destroy()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
