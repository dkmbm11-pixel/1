#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a diagnostic 1m candle audit around the 2026-12-09 BTCUSDT ~51k peak.

This is a read-only report builder. It downloads the published December market DB,
validates the compressed SHA-256 against database/manifest.json, reads only stored
BINANCE_USDM_FUTURES 1m candles, and overlays already-closed 15m Replay state rows.
It does not run or modify the Decision Engine and does not simulate fills.
"""
from __future__ import annotations

import csv
import datetime as dt
import gzip
import hashlib
import html
import json
import math
import sqlite3
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MANIFEST_PATH = ROOT / "database" / "manifest.json"
REPLAY_CSV = ROOT / "binance_replay_reports" / "BTCUSDT_LATEST_REPLAY.csv"
OUTPUT = ROOT / "binance_replay_reports" / "BTCUSDT_51K_REVERSAL_AUDIT.html"

UTC = dt.timezone.utc
START = dt.datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
END = dt.datetime(2026, 12, 10, 3, 0, tzinfo=UTC)
OWNER_REPO = "dkmbm11-pixel/1"

# These are 15m Replay decision timestamps from the audited window. The nearest
# closed Replay row is read from CSV; the timestamp is not represented as a 1m signal.
EVENTS = [
    ("2026-12-09T14:59:00+00:00", "14:59 · resistance rejection invalidated", "warn"),
    ("2026-12-09T17:44:00+00:00", "17:44 · sweep/reclaim watch", "watch"),
    ("2026-12-09T18:44:00+00:00", "18:44 · bearish flow alignment", "bear"),
    ("2026-12-09T18:59:00+00:00", "18:59 · 15m peak bar", "peak"),
    ("2026-12-09T19:14:00+00:00", "19:14 · post-peak impulse", "drop"),
    ("2026-12-09T19:29:00+00:00", "19:29 · bearish CHoCH retest", "bear"),
    ("2026-12-10T01:44:00+00:00", "01:44 · target-before-entry state", "late"),
    ("2026-12-10T01:59:00+00:00", "01:59 · target-before-entry state", "late"),
]

COLORS = {
    "warn": "#d97706",
    "watch": "#2563eb",
    "bear": "#b91c1c",
    "peak": "#7c3aed",
    "drop": "#dc2626",
    "late": "#64748b",
}


def ms(value: dt.datetime) -> int:
    return int(value.timestamp() * 1000)


def parse_utc(value: str) -> dt.datetime | None:
    if not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    except (ValueError, TypeError):
        return None


def fmt_time(value_ms: int) -> str:
    return dt.datetime.fromtimestamp(value_ms / 1000, UTC).strftime("%d %b %H:%M UTC")


def fmt_num(value: float | None, digits: int = 1) -> str:
    return "—" if value is None else f"{value:,.{digits}f}"


def download_database() -> tuple[Path, tempfile.TemporaryDirectory]:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    partition = manifest["partitions"]["2026-12"]
    tag = partition["release_tag"]
    asset_name = partition["asset_name"]
    expected_sha = partition["compressed_sha256"].lower()
    url = f"https://github.com/{OWNER_REPO}/releases/download/{tag}/{asset_name}"

    temp = tempfile.TemporaryDirectory(prefix="btc51k_audit_")
    temp_root = Path(temp.name)
    gz_path = temp_root / asset_name
    db_path = temp_root / "market.db"

    request = urllib.request.Request(
        url,
        headers={"User-Agent": "BTCUSDT-51k-Replay-Audit/1.0", "Accept": "application/octet-stream"},
    )
    digest = hashlib.sha256()
    with urllib.request.urlopen(request, timeout=90) as response, gz_path.open("wb") as output:
        while True:
            block = response.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
            output.write(block)

    actual_sha = digest.hexdigest()
    if actual_sha != expected_sha:
        temp.cleanup()
        raise RuntimeError(
            f"Monthly DB checksum mismatch: expected {expected_sha}, received {actual_sha}"
        )

    with gzip.open(gz_path, "rb") as source, db_path.open("wb") as output:
        while True:
            block = source.read(1024 * 1024)
            if not block:
                break
            output.write(block)

    return db_path, temp


def read_candles(db_path: Path) -> list[dict]:
    connection = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()
        if not integrity or integrity[0] != "ok":
            raise RuntimeError(f"SQLite integrity check failed: {integrity}")
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(ohlcv_candles)").fetchall()
        }
        needed = {
            "symbol", "market", "interval", "open_time_ms", "open", "high", "low",
            "close", "volume", "source",
        }
        if not needed.issubset(columns):
            raise RuntimeError(f"Unexpected OHLCV schema; missing {sorted(needed - columns)}")

        rows = connection.execute(
            """
            SELECT open_time_ms, open, high, low, close, volume, source
            FROM ohlcv_candles
            WHERE symbol='BTCUSDT'
              AND market='BINANCE_USDM_FUTURES'
              AND interval='1m'
              AND source='BINANCE_USDM_PUBLIC_KLINES'
              AND open_time_ms>=?
              AND open_time_ms<?
            ORDER BY open_time_ms
            """,
            (ms(START), ms(END)),
        ).fetchall()
    finally:
        connection.close()

    candles = []
    seen = set()
    for timestamp, opn, high, low, close, volume, source in rows:
        timestamp = int(timestamp)
        if timestamp in seen:
            continue
        values = [float(opn), float(high), float(low), float(close), float(volume)]
        if not all(math.isfinite(x) for x in values):
            continue
        opn, high, low, close, volume = values
        if min(opn, high, low, close) <= 0 or high < max(opn, close, low) or low > min(opn, close):
            raise RuntimeError(f"Invalid 1m OHLC at {timestamp}")
        candles.append({
            "t": timestamp, "o": opn, "h": high, "l": low, "c": close,
            "v": max(0.0, volume), "source": str(source),
        })
        seen.add(timestamp)

    if len(candles) < 500:
        raise RuntimeError(
            f"Insufficient 1m futures candles in the target window: {len(candles)}"
        )
    return candles


def read_replay_rows() -> list[dict]:
    rows = []
    with REPLAY_CSV.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            timestamp = row.get("close_time_ms") or ""
            try:
                timestamp_ms = int(float(timestamp))
            except (ValueError, TypeError):
                parsed = parse_utc(row.get("time_utc", ""))
                if not parsed:
                    continue
                timestamp_ms = ms(parsed)
            if ms(START) - 15 * 60_000 <= timestamp_ms <= ms(END) + 15 * 60_000:
                row["_time_ms"] = timestamp_ms
                rows.append(row)
    return rows


def nearest_replay_row(rows: list[dict], target_ms: int) -> dict | None:
    if not rows:
        return None
    candidate = min(rows, key=lambda row: abs(int(row["_time_ms"]) - target_ms))
    if abs(int(candidate["_time_ms"]) - target_ms) > 8 * 60_000:
        return None
    return candidate


def make_event_records(replay_rows: list[dict]) -> list[dict]:
    records = []
    for when, label, kind in EVENTS:
        target = ms(parse_utc(when))
        row = nearest_replay_row(replay_rows, target)
        actual_ms = int(row["_time_ms"]) if row else target
        records.append({
            "target_ms": target,
            "time_ms": actual_ms,
            "label": label,
            "kind": kind,
            "row": row,
        })
    return records


def event_value(row: dict | None, *keys: str) -> str:
    if not row:
        return "—"
    for key in keys:
        value = str(row.get(key, "") or "").strip()
        if value and value not in {"—", "-", "None", "null"}:
            return value
    return "—"


def build_svg(candles: list[dict], events: list[dict]) -> tuple[str, dict]:
    width, height = 1600, 760
    left, right = 92, 1550
    top, bottom = 72, 545
    volume_top, volume_bottom = 590, 690
    plot_width = right - left
    plot_height = bottom - top

    min_price = min(c["l"] for c in candles)
    max_price = max(c["h"] for c in candles)
    pad = max(40.0, (max_price - min_price) * 0.055)
    y_min, y_max = min_price - pad, max_price + pad

    first_t, last_t = candles[0]["t"], candles[-1]["t"]
    span = max(1, last_t - first_t)

    def x_of(timestamp: int) -> float:
        return left + (timestamp - first_t) / span * plot_width

    def y_of(price: float) -> float:
        return top + (y_max - price) / (y_max - y_min) * plot_height

    max_volume = max((c["v"] for c in candles), default=1.0) or 1.0
    step = plot_width / max(1, (last_t - first_t) / 60_000)
    body_width = max(1.0, min(4.0, step * 0.66))

    parts = [
        f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="BTCUSDT one-minute futures candles around the December 9 2026 51000 peak">',
        '<rect x="0" y="0" width="1600" height="760" fill="#ffffff"/>',
        f'<rect x="{left}" y="{top}" width="{plot_width}" height="{plot_height}" fill="#fbfdff" stroke="#cbd5e1"/>',
    ]

    for i in range(9):
        value = y_min + (y_max - y_min) * i / 8
        y = y_of(value)
        parts.append(
            f'<line x1="{left}" y1="{y:.2f}" x2="{right}" y2="{y:.2f}" stroke="#e2e8f0" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{left - 12}" y="{y + 4:.2f}" text-anchor="end" font-size="12" fill="#475569">{value:,.0f}</text>'
        )

    # One vertical guide per UTC hour; no missing candle is interpolated.
    hour = (first_t // 3_600_000 + 1) * 3_600_000
    while hour < last_t:
        x = x_of(hour)
        label = dt.datetime.fromtimestamp(hour / 1000, UTC).strftime("%d %b %H:%M")
        parts.append(f'<line x1="{x:.2f}" y1="{top}" x2="{x:.2f}" y2="{volume_bottom}" stroke="#e2e8f0" stroke-dasharray="2 4"/>')
        parts.append(f'<text x="{x:.2f}" y="718" text-anchor="middle" font-size="11" fill="#475569">{html.escape(label)}</text>')
        hour += 3_600_000

    for candle in candles:
        x = x_of(candle["t"])
        yo, yh, yl, yc = map(y_of, (candle["o"], candle["h"], candle["l"], candle["c"]))
        color = "#16a34a" if candle["c"] >= candle["o"] else "#dc2626"
        parts.append(f'<line x1="{x:.2f}" y1="{yh:.2f}" x2="{x:.2f}" y2="{yl:.2f}" stroke="{color}" stroke-width="1"/>')
        body_y = min(yo, yc)
        body_h = max(1.0, abs(yc - yo))
        parts.append(
            f'<rect x="{x - body_width/2:.2f}" y="{body_y:.2f}" width="{body_width:.2f}" height="{body_h:.2f}" fill="{color}" opacity="0.88"/>'
        )
        vol_h = candle["v"] / max_volume * (volume_bottom - volume_top)
        parts.append(
            f'<rect x="{x - body_width/2:.2f}" y="{volume_bottom - vol_h:.2f}" width="{body_width:.2f}" height="{max(0.5, vol_h):.2f}" fill="{color}" opacity="0.55"/>'
        )

    # Overlay 15m Replay markers. These are not 1m Engine signals.
    for i, event in enumerate(events):
        x = x_of(event["time_ms"])
        color = COLORS[event["kind"]]
        parts.append(
            f'<line x1="{x:.2f}" y1="{top}" x2="{x:.2f}" y2="{bottom}" stroke="{color}" stroke-width="1.5" stroke-dasharray="5 4" opacity="0.9"/>'
        )
        label_y = top + 16 + (i % 3) * 17
        parts.append(
            f'<text x="{min(right - 6, max(left + 6, x + 5)):.2f}" y="{label_y}" font-size="11" fill="{color}">{html.escape(event["label"].split("·")[0].strip())}</text>'
        )

    peak = max(candles, key=lambda c: c["h"])
    peak_x, peak_y = x_of(peak["t"]), y_of(peak["h"])
    parts.append(f'<circle cx="{peak_x:.2f}" cy="{peak_y:.2f}" r="5" fill="#7c3aed" stroke="#ffffff" stroke-width="2"/>')
    parts.append(
        f'<text x="{min(right - 5, peak_x + 10):.2f}" y="{max(top + 18, peak_y - 10):.2f}" font-size="13" font-weight="700" fill="#6d28d9">1m high {peak["h"]:,.1f} · {fmt_time(peak["t"])}</text>'
    )
    parts.extend([
        f'<text x="{left}" y="32" font-size="15" font-weight="700" fill="#0f172a">BTCUSDT · Binance USD-M Futures · 1m OHLCV</text>',
        f'<text x="{left}" y="52" font-size="12" fill="#64748b">{fmt_time(first_t)} → {fmt_time(last_t)} · no interpolation</text>',
        f'<text x="{left}" y="{volume_top - 10}" font-size="11" fill="#64748b">1m volume</text>',
        f'<text x="{right}" y="718" text-anchor="end" font-size="11" fill="#64748b">UTC</text>',
        '</svg>',
    ])
    stats = {
        "peak": peak,
        "min_low": min(c["l"] for c in candles),
        "max_high": max(c["h"] for c in candles),
        "last_close": candles[-1]["c"],
        "first_open": candles[0]["o"],
    }
    return "".join(parts), stats


def build_html(candles: list[dict], events: list[dict], stats: dict, output: Path) -> None:
    svg, chart_stats = build_svg(candles, events)
    expected = int((ms(END) - ms(START)) / 60_000)
    actual = len(candles)
    missing = max(0, expected - actual)
    high = chart_stats["peak"]
    peak_index = next(i for i, c in enumerate(candles) if c["t"] == high["t"])
    post_peak = candles[peak_index:]
    post_peak_low = min(post_peak, key=lambda c: c["l"])

    rows_html = []
    for event in events:
        row = event["row"]
        if row:
            bar_time = row.get("time_utc", fmt_time(event["time_ms"]))
            ohlc = " / ".join(
                event_value(row, field)
                for field in ("replay_open", "replay_high", "replay_low", "replay_close")
            )
            short_state = event_value(row, "decision_engine_v2_reversal_short_state", "short_reversal_state")
            event_type = event_value(row, "decision_engine_v2_reversal_short_event_type", "reversal_event_type")
            early = event_value(row, "short_early_status")
            confirmed = event_value(row, "short_confirmed_status")
            flow = " / ".join(event_value(row, field) for field in (
                "flow_spot_15m", "flow_spot_1h", "flow_futures_15m", "flow_futures_1h"
            ))
            entry = " ".join(filter(lambda x: x != "—", [
                event_value(row, "entry_decision_state"),
                event_value(row, "entry_decision_side"),
                event_value(row, "entry_decision_selected_entry"),
            ])) or "—"
        else:
            bar_time, ohlc = "No matching 15m row", "—"
            short_state = event_type = early = confirmed = flow = entry = "—"
        rows_html.append(
            "<tr>"
            f"<td>{html.escape(event['label'])}</td>"
            f"<td>{html.escape(str(bar_time))}</td>"
            f"<td>{html.escape(ohlc)}</td>"
            f"<td>{html.escape(event_type)}</td>"
            f"<td>{html.escape(short_state)}</td>"
            f"<td>{html.escape(early)} / {html.escape(confirmed)}</td>"
            f"<td>{html.escape(flow)}</td>"
            f"<td>{html.escape(entry)}</td>"
            "</tr>"
        )

    coverage_note = (
        f"{actual:,}/{expected:,} minute candles; {missing:,} missing minute(s). "
        "Missing minutes are shown as gaps, not synthetically filled."
    )
    warning = ""
    if missing > max(5, expected * 0.01):
        warning = '<p class="warning">Coverage gap exceeds 1% or 5 minutes. Treat the path as incomplete.</p>'

    html_doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>BTCUSDT 51k Reversal Audit · 1m</title>
<style>
:root{{color-scheme:light;font-family:Inter,Segoe UI,Arial,sans-serif;color:#0f172a;background:#f8fafc}}
body{{margin:0;padding:24px;max-width:1800px;margin-inline:auto}}
h1{{font-size:25px;margin:0 0 6px}}
.sub{{color:#64748b;margin:0 0 18px;font-size:13px}}
.card{{background:white;border:1px solid #e2e8f0;border-radius:12px;padding:18px;margin:14px 0;overflow:auto}}
.stats{{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px}}
.stat{{padding:12px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:9px}}
.stat b{{display:block;font-size:18px;margin-top:4px}}
small,.muted{{color:#64748b}}
.warning{{padding:10px;background:#fff7ed;border:1px solid #fed7aa;border-radius:8px;color:#9a3412}}
table{{border-collapse:collapse;width:100%;font-size:12px;min-width:1150px}}
th,td{{padding:8px;border-bottom:1px solid #e2e8f0;text-align:left;vertical-align:top}}
th{{background:#f1f5f9;position:sticky;top:0}}
svg{{width:100%;height:auto;display:block}}
.note{{font-size:13px;line-height:1.55;color:#334155}}
</style>
</head>
<body>
<h1>BTCUSDT · 51k reversal audit</h1>
<p class="sub">Diagnostic-only · 2026-12-09 12:00 to 2026-12-10 03:00 UTC · Binance USD-M Futures 1m database candles</p>
<section class="card stats">
<div class="stat"><small>1m high</small><b>{fmt_num(high["h"])}</b><small>{html.escape(fmt_time(high["t"]))}</small></div>
<div class="stat"><small>Low after high</small><b>{fmt_num(post_peak_low["l"])}</b><small>{html.escape(fmt_time(post_peak_low["t"]))}</small></div>
<div class="stat"><small>Peak-to-post-peak low</small><b>{(post_peak_low["l"] / high["h"] - 1) * 100:.2f}%</b><small>Wick-to-wick path</small></div>
<div class="stat"><small>1m coverage</small><b>{actual:,} / {expected:,}</b><small>{missing:,} missing minute(s)</small></div>
</section>
{warning}
<section class="card">
<h2>1-minute price path</h2>
<p class="note">Candles are stored Binance USD-M Futures 1m OHLCV. Dashed vertical lines are timestamps of already-closed 15m Replay observations; they are context markers, not signals calculated on 1m. The purple marker is the maximum 1m high found in this window.</p>
{svg}
<p class="muted">{html.escape(coverage_note)}</p>
</section>
<section class="card">
<h2>15m Replay states mapped onto the 1m path</h2>
<p class="note">Table OHLC and engine fields are taken from the nearest 15m Replay row to each named time. Flow order: Spot 15m / Spot 1h / Futures 15m / Futures 1h. Empty or unavailable fields remain blank; no values are inferred.</p>
<table>
<thead><tr><th>Audit point</th><th>Replay row time</th><th>15m O / H / L / C</th><th>Short event type</th><th>Short reversal state</th><th>Early / confirmed</th><th>Flow 15m/1h</th><th>Entry decision</th></tr></thead>
<tbody>{''.join(rows_html)}</tbody>
</table>
</section>
<section class="card">
<h2>Interpretation boundaries</h2>
<ul class="note">
<li>This chart checks whether the 15m sweep/reclaim and rejection observations align with the actual 1m price path around the 51k high.</li>
<li>A 1m wick or touch is not a valid Entry by itself. An executable Entry still needs an as-of trigger, a defined invalidation/Stop, and a fill model that resolves intrabar ordering.</li>
<li>The previously selected 10-Dec SHORT Entry at 47,385.39 is a later continuation/re-entry and is not presented as a 51k top-catch.</li>
<li>This report does not change Engine V2.0.2, canonical selected-seven setups, Entry/SL/TP, live permissions, or Replay authority. Fees, spread, slippage, queue position and partial fills are not simulated.</li>
</ul>
</section>
<p class="muted">Generated from the December monthly SQLite release asset after SHA-256 verification. Source CSV: BTCUSDT_LATEST_REPLAY.csv. Report is static and works offline.</p>
</body>
</html>"""
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(html_doc, encoding="utf-8")


def main() -> None:
    db_path, temp = download_database()
    try:
        candles = read_candles(db_path)
        replay_rows = read_replay_rows()
        events = make_event_records(replay_rows)
        build_html(candles, events, {}, OUTPUT)
        expected = int((ms(END) - ms(START)) / 60_000)
        missing = max(0, expected - len(candles))
        print(json.dumps({
            "schema": "BTCUSDT_51K_REVERSAL_AUDIT_1.0",
            "output": str(OUTPUT),
            "candles_1m": len(candles),
            "expected_minutes": expected,
            "missing_minutes": missing,
            "window_start_utc": START.isoformat(),
            "window_end_utc": END.isoformat(),
            "max_high_1m": max(candles, key=lambda c: c["h"]),
            "min_low_1m": min(candles, key=lambda c: c["l"]),
            "replay_rows_in_window": len(replay_rows),
            "event_rows_matched": sum(event["row"] is not None for event in events),
        }, ensure_ascii=False, indent=2))
    finally:
        temp.cleanup()


if __name__ == "__main__":
    main()
