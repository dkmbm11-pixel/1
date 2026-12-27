#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Rebuild every monthly Binance 1.0 Release database using schema 5 (Binance only)."""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from binance_market_database import DATABASE_ASSET_PREFIX, DATABASE_RELEASE_TAG_PREFIX
from binance_market_database import DATABASE_SCHEMA_VERSION, MonthlyMarketDatabase


API_ROOT = "https://api.github.com"
UPLOAD_ROOT = "https://uploads.github.com"
USER_AGENT = "Binance-1.0-Clean-Database-Rebuilder"
EXPECTED_TABLES = {
    "schema_metadata",
    "ohlcv_candles",
    "metric_snapshots",
    "source_watermarks",
    "collection_gaps",
    "capture_runs",
}


def _request(method: str, url: str, token: str, data: bytes | None = None,
             content_type: str | None = None, accept: str = "application/vnd.github+json"):
    headers = {
        "Accept": accept,
        "Authorization": "Bearer " + token,
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": USER_AGENT,
    }
    if content_type:
        headers["Content-Type"] = content_type
    request = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(request, timeout=180) as response:
            return response.read(), response.headers
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:1200]
        raise RuntimeError(f"GitHub API HTTP {exc.code}: {detail}") from None
    except URLError as exc:
        raise RuntimeError(f"GitHub API network error: {exc.reason}") from None


def _api_json(method: str, url: str, token: str, payload: dict | None = None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    raw, _ = _request(
        method, url, token, data,
        "application/json" if data is not None else None,
    )
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RuntimeError("GitHub API returned an unexpected JSON response.") from None


def _releases(repository: str, token: str):
    page = 1
    while True:
        items = _api_json(
            "GET",
            f"{API_ROOT}/repos/{repository}/releases?per_page=100&page={page}",
            token,
        )
        if not isinstance(items, list) or not items:
            return
        for item in items:
            yield item
        if len(items) < 100:
            return
        page += 1


class _StripAuthorizationRedirect(HTTPRedirectHandler):
    """Never forward the GitHub token to a redirected object-storage host."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        safe_headers = {
            key: value for key, value in req.headers.items()
            if key.lower() not in ("authorization", "content-length", "content-type", "host")
        }
        return Request(
            newurl, headers=safe_headers,
            origin_req_host=req.origin_req_host, unverifiable=True,
        )


def _download_asset(asset: dict, token: str) -> bytes:
    request = Request(str(asset["url"]), headers={
        "Accept": "application/octet-stream",
        "Authorization": "Bearer " + token,
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": USER_AGENT,
    })
    opener = build_opener(_StripAuthorizationRedirect())
    try:
        with opener.open(request, timeout=180) as response:
            raw = response.read()
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:1200]
        raise RuntimeError(f"Cannot download Release asset: HTTP {exc.code}: {detail}") from None
    except URLError as exc:
        raise RuntimeError(f"Release asset download failed: {exc.reason}") from None
    if not raw:
        raise RuntimeError(f"Release asset {asset.get('name')} downloaded empty.")
    return raw


def _delete_asset(repository: str, asset_id: int, token: str):
    _request(
        "DELETE",
        f"{API_ROOT}/repos/{repository}/releases/assets/{int(asset_id)}",
        token,
    )


def _upload_asset(repository: str, release_id: int, name: str,
                  payload: bytes, token: str) -> dict:
    url = (
        f"{UPLOAD_ROOT}/repos/{repository}/releases/{int(release_id)}/assets"
        f"?name={quote(name, safe='')}"
    )
    raw, _ = _request(
        "POST", url, token, payload, "application/gzip",
    )
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RuntimeError(f"GitHub did not return metadata after uploading {name}.") from None
    if value.get("name") != name or int(value.get("size") or 0) != len(payload):
        raise RuntimeError(f"GitHub did not confirm the uploaded asset {name}.")
    return value


def _rebuild_partition(repository: str, release: dict, month: str,
                       canonical_name: str, assets: list[dict], token: str):
    staging_name = canonical_name + ".rebuild-staging"
    canonical = next((a for a in assets if a.get("name") == canonical_name), None)
    staging = next((a for a in assets if a.get("name") == staging_name), None)
    source = canonical or staging
    if source is None:
        return {"month": month, "status": "SKIPPED_NO_ASSET"}

    compressed = _download_asset(source, token)
    try:
        database_bytes = gzip.decompress(compressed)
    except OSError:
        raise RuntimeError(f"Monthly database asset {source.get('name')} is not valid gzip.") from None

    with tempfile.TemporaryDirectory(prefix="binance-db-schema5-") as temp:
        root = Path(temp)
        db_path = root / "market_database_local" / month[:4] / f"BTCUSDT_{month}.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        db_path.write_bytes(database_bytes)

        # Constructor migrates retired tables/rows. _connect creates all
        # six schema-5 tables, so even an old partition is rebuilt cleanly.
        manager = MonthlyMarketDatabase(root)
        conn = manager._connect(month)
        conn.close()
        manager.checkpoint(month)

        conn = sqlite3.connect(str(db_path), timeout=30)
        try:
            integrity = conn.execute("PRAGMA integrity_check").fetchone()
            if not integrity or integrity[0] != "ok":
                raise RuntimeError(f"SQLite integrity check failed for {month}: {integrity}")
            tables = {
                row[0] for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if tables != EXPECTED_TABLES:
                raise RuntimeError(
                    f"Unexpected tables after schema rebuild for {month}: {sorted(tables)}"
                )
            schema = conn.execute(
                "SELECT value FROM schema_metadata WHERE key='schema_version'"
            ).fetchone()
            if not schema or str(schema[0]) != str(DATABASE_SCHEMA_VERSION):
                raise RuntimeError(f"Schema version mismatch for {month}.")
            legacy_metrics = conn.execute("""
                SELECT COUNT(*) FROM metric_snapshots
                WHERE lower(metric_id) LIKE '%heatmap%'
                   OR lower(metric_id) LIKE '%liquidation%'
                   OR lower(metric_id) LIKE '%key_level%'
                   OR lower(source) LIKE '%coinglass%'
            """).fetchone()[0]
            legacy_watermarks = conn.execute("""
                SELECT COUNT(*) FROM source_watermarks
                WHERE lower(source) LIKE '%heatmap%'
                   OR lower(source) LIKE '%liquidation%'
                   OR lower(source) LIKE '%coinglass%'
                   OR lower(dataset) LIKE '%heatmap%'
                   OR lower(dataset) LIKE '%liquidation%'
                   OR lower(dataset) LIKE '%key_level%'
            """).fetchone()[0]
            legacy_gaps = conn.execute("""
                SELECT COUNT(*) FROM collection_gaps
                WHERE lower(source) LIKE '%heatmap%'
                   OR lower(source) LIKE '%liquidation%'
                   OR lower(source) LIKE '%coinglass%'
                   OR lower(dataset) LIKE '%heatmap%'
                   OR lower(dataset) LIKE '%liquidation%'
                   OR lower(dataset) LIKE '%key_level%'
            """).fetchone()[0]
            legacy_run_details = conn.execute("""
                SELECT COUNT(*) FROM capture_runs
                WHERE lower(details_json) LIKE '%heatmap%'
                   OR lower(details_json) LIKE '%key_liquidation%'
                   OR lower(details_json) LIKE '%liquidation_level%'
                   OR lower(details_json) LIKE '%coinglass%'
            """).fetchone()[0]
            legacy_metadata = conn.execute("""
                SELECT COUNT(*) FROM schema_metadata
                WHERE lower(key) LIKE '%heatmap%'
                   OR lower(key) LIKE '%key_liquidation%'
                   OR lower(key) LIKE '%liquidation_level%'
                   OR lower(key) LIKE '%key_level%'
            """).fetchone()[0]
            if legacy_metrics or legacy_watermarks or legacy_gaps or legacy_run_details or legacy_metadata:
                raise RuntimeError(
                    f"Legacy Heatmap data remain for {month}: metrics={legacy_metrics}, "
                    f"watermarks={legacy_watermarks}, gaps={legacy_gaps}, "
                    f"capture_runs={legacy_run_details}, schema_metadata={legacy_metadata}"
                )
            candle_count = int(conn.execute("SELECT COUNT(*) FROM ohlcv_candles").fetchone()[0])
            metric_count = int(conn.execute("SELECT COUNT(*) FROM metric_snapshots").fetchone()[0])
            run_count = int(conn.execute("SELECT COUNT(*) FROM capture_runs").fetchone()[0])
        finally:
            conn.close()

        rebuilt_bytes = db_path.read_bytes()
        rebuilt_gzip = gzip.compress(rebuilt_bytes, compresslevel=9, mtime=0)

    # Upload staging before deleting the old asset. A retry can resume from staging.
    if staging is not None:
        _delete_asset(repository, int(staging["id"]), token)
    _upload_asset(repository, int(release["id"]), staging_name, rebuilt_gzip, token)
    if canonical is not None:
        _delete_asset(repository, int(canonical["id"]), token)
    final_asset = _upload_asset(
        repository, int(release["id"]), canonical_name, rebuilt_gzip, token,
    )

    current_assets = _api_json(
        "GET", f"{API_ROOT}/repos/{repository}/releases/{int(release['id'])}",
        token,
    ).get("assets", [])
    leftover_staging = next(
        (a for a in current_assets if a.get("name") == staging_name), None,
    )
    if leftover_staging:
        _delete_asset(repository, int(leftover_staging["id"]), token)

    return {
        "month": month,
        "status": "REBUILT_SCHEMA_5_BINANCE_ONLY",
        "release_tag": release.get("tag_name"),
        "source_asset": source.get("name"),
        "asset": final_asset.get("name"),
        "asset_id": int(final_asset.get("id")),
        "asset_size_bytes": int(final_asset.get("size") or 0),
        "compressed_sha256": hashlib.sha256(rebuilt_gzip).hexdigest(),
        "local_db_size_bytes": len(rebuilt_bytes),
        "synced_at_utc": datetime.now(timezone.utc).isoformat(),
        "candles_preserved": candle_count,
        "binance_metrics_preserved": metric_count,
        "capture_runs_preserved": run_count,
    }


def _update_remote_manifest(repository: str, token: str, results: list[dict]):
    path = "database/manifest.json"
    url = f"{API_ROOT}/repos/{repository}/contents/{path}"
    try:
        current = _api_json("GET", url + "?ref=main", token)
    except RuntimeError as exc:
        if "HTTP 404" not in str(exc):
            raise
        current = {}

    manifest = {}
    current_sha = current.get("sha")
    encoded = current.get("content")
    if encoded:
        try:
            manifest = json.loads(base64.b64decode(encoded).decode("utf-8"))
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            raise RuntimeError("Remote database manifest exists but cannot be decoded safely.") from None
    if not isinstance(manifest, dict):
        raise RuntimeError("Remote database manifest has an invalid structure.")

    partitions = manifest.get("partitions")
    if isinstance(partitions, list):
        partitions = {
            str(item.get("month")): item
            for item in partitions if isinstance(item, dict) and item.get("month")
        }
    elif not isinstance(partitions, dict):
        partitions = {}

    updated = 0
    for result in results:
        if result.get("status") != "REBUILT_SCHEMA_5_BINANCE_ONLY":
            continue
        month = str(result["month"])
        entry = dict(partitions.get(month) or {})
        entry.update({
            "month": month,
            "release_tag": result["release_tag"],
            "asset_name": result["asset"],
            "asset_id": result["asset_id"],
            "asset_size_bytes": result["asset_size_bytes"],
            "compressed_sha256": result["compressed_sha256"],
            "local_db_size_bytes": result["local_db_size_bytes"],
            "status": "SYNCED",
            "synced_at_utc": result["synced_at_utc"],
        })
        partitions[month] = entry
        updated += 1

    manifest.pop("heatmap_storage", None)
    manifest.pop("key_liquidation_levels_storage", None)
    manifest.update({
        "schema_version": DATABASE_SCHEMA_VERSION,
        "symbol": "BTCUSDT",
        "partitioning": "UTC_CALENDAR_MONTH",
        "database_scope": "BINANCE_API_ONLY_NO_HEATMAP",
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        "partitions": partitions,
    })
    payload = {
        "message": "Rebuild Binance market database manifest without Heatmap",
        "content": base64.b64encode(
            json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
        ).decode("ascii"),
        "branch": "main",
    }
    if current_sha:
        payload["sha"] = current_sha
    response = _api_json("PUT", url, token, payload)
    commit_sha = ((response.get("commit") or {}).get("sha"))
    if not commit_sha:
        raise RuntimeError("GitHub did not confirm the cleaned database manifest commit.")
    return {
        "updated_partitions": updated,
        "manifest_commit": commit_sha,
        "schema_version": DATABASE_SCHEMA_VERSION,
    }


def main():
    repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not repository or not token:
        raise SystemExit("GITHUB_REPOSITORY and GITHUB_TOKEN are required.")
    if DATABASE_SCHEMA_VERSION != 5:
        raise SystemExit(f"Expected schema 5, found {DATABASE_SCHEMA_VERSION}.")

    results = []
    for release in _releases(repository, token):
        tag = str(release.get("tag_name") or "")
        if not tag.startswith(DATABASE_RELEASE_TAG_PREFIX):
            continue
        month = tag[len(DATABASE_RELEASE_TAG_PREFIX):]
        if len(month) != 7 or month[4] != "-":
            continue
        canonical_name = DATABASE_ASSET_PREFIX + month + ".db.gz"
        result = _rebuild_partition(
            repository, release, month, canonical_name,
            list(release.get("assets") or []), token,
        )
        results.append(result)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))

    manifest_result = _update_remote_manifest(repository, token, results)
    counts = {
        status: sum(1 for item in results if item.get("status") == status)
        for status in sorted({str(item.get("status")) for item in results})
    }
    print(json.dumps({
        "schema_version": DATABASE_SCHEMA_VERSION,
        "database_scope": "BINANCE_API_ONLY_NO_HEATMAP",
        "release_partitions_seen": len(results),
        "results_by_status": counts,
        "manifest": manifest_result,
        "results": results,
    }, ensure_ascii=False, indent=2))
    failed = [item for item in results if item.get("status") not in (
        "REBUILT_SCHEMA_5_BINANCE_ONLY", "SKIPPED_NO_ASSET",
    )]
    if failed:
        raise SystemExit(f"{len(failed)} monthly partition(s) did not rebuild cleanly.")


if __name__ == "__main__":
    main()
