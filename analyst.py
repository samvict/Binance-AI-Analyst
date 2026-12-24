#!/usr/bin/env python3
"""Public Binance Spot + USD-M Futures market breadth snapshot."""
import json
import statistics
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

TIMEOUT = 20
TOP_N = 8

def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Binance-AI-Analyst/1.0"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
        return json.loads(response.read().decode("utf-8"))

def summarize(label, coins):
    if not coins:
        raise RuntimeError(f"No USDT pairs received for {label}")
    gainers = sorted(coins, key=lambda x: x["change_pct"], reverse=True)[:TOP_N]
    losers = sorted(coins, key=lambda x: x["change_pct"])[:TOP_N]
    volume = sorted(coins, key=lambda x: x["quote_volume_usdt"], reverse=True)[:TOP_N]
    up = sum(1 for x in coins if x["change_pct"] > 0)
    down = sum(1 for x in coins if x["change_pct"] < 0)
    return {
        "market": label,
        "pairs_count": len(coins),
        "advancers": up,
        "decliners": down,
        "unchanged": len(coins) - up - down,
        "average_change_pct": round(statistics.mean(x["change_pct"] for x in coins), 3),
        "median_change_pct": round(statistics.median(x["change_pct"] for x in coins), 3),
        "gainers": gainers,
        "losers": losers,
        "highest_volume": volume,
    }

def spot_scan():
    # Binance's official market-data-only REST host avoids the geo-restricted trading API host.
    rows = get_json("https://data-api.binance.vision/api/v3/ticker/24hr")
    coins = []
    for row in rows:
        symbol = row.get("symbol", "")
        if not symbol.endswith("USDT"):
            continue
        try:
            coins.append({
                "symbol": symbol,
                "change_pct": round(float(row.get("priceChangePercent", 0)), 3),
                "quote_volume_usdt": round(float(row.get("quoteVolume", 0)), 2),
                "last_price": float(row.get("lastPrice", 0)),
            })
        except (TypeError, ValueError):
            continue
    return summarize("Spot", coins)

def futures_scan():
    # USD-M Futures REST is geo-restricted on some hosted runners. Use Binance's
    # official public all-market ticker WebSocket instead.
    import websocket
    ws = websocket.create_connection(
        "wss://fstream.binance.com/market/ws/!ticker@arr",
        timeout=12,
        origin="https://www.binance.com",
    )
    latest = {}
    deadline = time.time() + 8
    try:
        while time.time() < deadline:
            try:
                payload = json.loads(ws.recv())
            except websocket.WebSocketTimeoutException:
                continue
            if isinstance(payload, dict) and "data" in payload:
                payload = payload["data"]
            if not isinstance(payload, list):
                payload = [payload]
            for row in payload:
                symbol = row.get("s", "")
                if not symbol.endswith("USDT") or row.get("st", 1) != 1:
                    continue
                try:
                    latest[symbol] = {
                        "symbol": symbol,
                        "change_pct": round(float(row.get("P", 0)), 3),
                        "quote_volume_usdt": round(float(row.get("q", 0)), 2),
                        "last_price": float(row.get("c", 0)),
                    }
                except (TypeError, ValueError):
                    continue
    finally:
        ws.close()
    return summarize("USD-M Futures", list(latest.values()))

def main():
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": "Binance public Spot REST + USD-M Futures market WebSocket",
        "markets": [spot_scan(), futures_scan()],
        "note": "24h market snapshot. Futures breadth reflects symbols updated during the collection window; this is not a trading signal."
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
            "", "### Top gainers",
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
