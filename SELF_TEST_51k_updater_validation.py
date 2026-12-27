#!/usr/bin/env python3
"""Guard 51k audit source markers in the standalone Windows updater script."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
UPDATER = ROOT / "UPDATE_Binance_1.0.ps1"
BATCH_UPDATER = ROOT / "UPDATE_Binance_1.0.bat"
BUILDER = ROOT / "build_51k_reversal_audit.py"
LAUNCHER = ROOT / "RUN_51K_REVERSAL_AUDIT_LOCAL.bat"
REPAIR = ROOT / "REPAIR_UPDATE_Binance_1.0.bat"

def main() -> None:
    updater = UPDATER.read_text(encoding="utf-8")
    batch_updater = BATCH_UPDATER.read_text(encoding="utf-8")
    builder = BUILDER.read_text(encoding="utf-8")
    launcher = LAUNCHER.read_text(encoding="utf-8")
    repair = REPAIR.read_text(encoding="utf-8")

    match = re.search(
        r"Name='51k 1m audit builder';Url=.*?;File='build_51k_reversal_audit\.py';Markers=@\((.*?)\)\}",
        updater,
        flags=re.DOTALL,
    )
    if not match:
        raise SystemExit("FAIL: updater 51k builder item or marker array was not found")

    markers = re.findall(r"'([^']*)'", match.group(1))
    required = {
        "def fetch_candles_from_api",
        "BTCUSDT_51K_REVERSAL_AUDIT_",
        "LOCAL_ONLY",
        "/fapi/v1/klines",
        "HTML_ONLY_LOCAL_NO_DATABASE_WRITE_NO_GITHUB_UPLOAD",
    }
    missing_from_updater = sorted(required - set(markers))
    if missing_from_updater:
        raise SystemExit("FAIL: updater marker list missing: " + ", ".join(missing_from_updater))

    stale = "BTCUSDT_51K_REVERSAL_AUDIT_1.1_LOCAL_ONLY"
    if stale in updater:
        raise SystemExit("FAIL: updater still pins the obsolete 1.1 schema")

    missing_from_builder = sorted(marker for marker in markers if marker not in builder)
    if missing_from_builder:
        raise SystemExit("FAIL: markers absent from current builder: " + ", ".join(missing_from_builder))

    repair_match = re.search(
        r"Name='Updater self-repair helper';Url=.*?;File='REPAIR_UPDATE_Binance_1\.0\.bat';Markers=@\((.*?)\)\}",
        updater,
        flags=re.DOTALL,
    )
    if not repair_match:
        raise SystemExit("FAIL: updater repair-helper item or marker array was not found")

    repair_markers = re.findall(r"'([^']*)'", repair_match.group(1))
    required_repair = {
        "UPDATE_Binance_1.0.bat",
        "BTCUSDT_51K_REVERSAL_AUDIT_",
        "pre_repair.bak",
        "Updater repaired and verified",
        "REPAIR FAILED",
        "backupCreated -and (Test-Path -LiteralPath $backup)",
    }
    missing_repair = sorted(required_repair - set(repair_markers))
    if missing_repair:
        raise SystemExit("FAIL: updater repair-helper marker list missing: " + ", ".join(missing_repair))
    missing_from_repair = sorted(marker for marker in repair_markers if marker not in repair)
    if missing_from_repair:
        raise SystemExit("FAIL: repair-helper markers absent from downloaded source: " + ", ".join(missing_from_repair))
    if "BTCUSDT_51K_REVERSAL_AUDIT_1.1_LOCAL_ONLY" not in repair:
        raise SystemExit("FAIL: repair helper does not reject the obsolete 1.1 updater source")

    if "UPDATE_Binance_1.0.ps1" not in batch_updater:
        raise SystemExit("FAIL: batch bootstrap does not download the standalone updater script")

    if "build_51k_reversal_audit.py" not in launcher:
        raise SystemExit("FAIL: local launcher does not call the audit builder")
    if "local_replay_reports" not in launcher:
        raise SystemExit("FAIL: local launcher does not open the local-only report directory")

    compile(builder, str(BUILDER), "exec")
    print("PASS: updater markers match the current local-only 51k audit builder")
    print("PASS: no version-pinned 1.1 marker remains")
    print("PASS: local launcher points to the builder and local report output")
    print("PASS: updater installs a tested self-repair helper for future stale local copies")

if __name__ == "__main__":
    main()
