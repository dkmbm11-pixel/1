#!/usr/bin/env python3
"""Static regression checks for the fixed CoinGlass Legend 1.0 identity and URL."""
from pathlib import Path
import ast

TARGET = Path(__file__).with_name("CoinGlass_Legend_1.0.py")
EXPECTED_VERSION = "1.0"
EXPECTED_NAME = "CoinGlass Legend 1.0"
EXPECTED_CHART = "https://www.coinglass.com/legend/qnXuVckQ"
OLD_CHART = "https://legend.coinglass.com/chart/3HkmfGVk"
source = TARGET.read_text(encoding="utf-8")
tree = ast.parse(source)
values = {}
for node in tree.body:
    if isinstance(node, ast.Assign):
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id in {"APP_VERSION", "APP_NAME", "CHART_URL"}:
                values[target.id] = ast.literal_eval(node.value)
assert values["APP_VERSION"] == EXPECTED_VERSION, values
assert values["APP_NAME"] == EXPECTED_NAME, values
assert values["CHART_URL"] == EXPECTED_CHART, values
assert OLD_CHART not in source and "3HkmfGVk" not in source
assert 'COINGLASS LEGEND "+APP_VERSION+" · BTC ANALYSIS ENGINE' in source
assert "page.goto(CHART_URL" in source
assert "if page.url != CHART_URL" in source
print("PASS: fixed app name/version")
print("PASS: canonical CoinGlass Legend chart URL")
print("PASS: startup and capture reuse CHART_URL")
print("PASS: old chart URL removed")
print("PASS: report header uses fixed version 1.0")
print("SUMMARY: 5/5 PASS")
