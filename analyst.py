#!/usr/bin/env python3
"""Public Binance Spot + USD-M Futures market breadth snapshot."""
import json
import os
import statistics
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

TIMEOUT = 20
TOP_N = 8

def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Binance-AI-Analyst/1.0"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
        return json.loads(response.read().decode("utf-8"))

def scan_market(label, url):
    rows = get_json(url)
    coins = []
    for row in rows:
        symbol = row.get("symbol", "")
        if not symbol.endswith("USDT") or symbol.endswith("BUSDUSDT"):
            continue
        try:
            change = float(row.get("priceChangePercent", 0))
            quote_volume = float(row.get("quoteVolume", 0))
            last_price = float(row.get("lastPrice", 0))
        except (TypeError, ValueError):
            continue
        coins.append({
            "symbol": symbol,
            "change_pct": round(change, 3),
            "quote_volume_usdt": round(quote_volume, 2),
            "last_price": last_price,
        })
    if not coins:
        raise RuntimeError(f"No USDT pairs returned for {label}")
    gainers = sorted(coins, key=lambda x: x["change_pct"], reverse=True)[:TOP_N]
    losers = sorted(coins, key=lambda x: x["change_pct"])[:TOP_N]
    volume = sorted(coins, key=lambda x: x["quote_volume_usdt"], reverse=True)[:TOP_N]
    up = sum(1 for x in coins if x["change_pct"] > 0)
    down = sum(1 for x in coins if x["change_pct"] < 0)
    flat = len(coins) - up - down
    return {
        "market": label,
        "pairs_count": len(coins),
        "advancers": up,
        "decliners": down,
        "unchanged": flat,
        "average_change_pct": round(statistics.mean(x["change_pct"] for x in coins), 3),
        "median_change_pct": round(statistics.median(x["change_pct"] for x in coins), 3),
        "gainers": gainers,
        "losers": losers,
        "highest_volume": volume,
    }

def main():
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": "Binance public 24-hour ticker endpoints",
        "markets": [
            scan_market("Spot", "https://api.binance.com/api/v3/ticker/24hr"),
            scan_market("USD-M Futures", "https://fapi.binance.com/fapi/v1/ticker/24hr"),
        ],
        "note": "24h market snapshot, not personalized financial advice or a trading signal."
    }
    Path("reports").mkdir(exist_ok=True)
    Path("reports/latest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lines = ["# Binance AI Analyst — Market Snapshot", "", f"Updated: {report['generated_at']}", ""]
    for market in report["markets"]:
        lines += [
            f"## {market['market']}",
            f"- USDT pairs scanned: **{market['pairs_count']}**",
            f"- Advancers / decliners / unchanged: **{market['advancers']} / {market['decliners']} / {market['unchanged']}**",
            f"- Average 24h change: **{market['average_change_pct']}%**",
            f"- Median 24h change: **{market['median_change_pct']}%**",
            "",
            "### Top gainers",
        ]
        lines += [f"- {x['symbol']}: {x['change_pct']}%" for x in market["gainers"]]
        lines += ["", "### Top decliners"]
        lines += [f"- {x['symbol']}: {x['change_pct']}%" for x in market["losers"]]
        lines += ["", "### Highest quote volume"]
        lines += [f"- {x['symbol']}: {x['quote_volume_usdt']:,.0f} USDT" for x in market["highest_volume"]]
        lines += [""]
    lines += ["---", report["note"], ""]
    Path("reports/latest.md").write_text("\n".join(lines), encoding="utf-8")
    print("Market snapshot generated successfully.")

if __name__ == "__main__":
    main()
