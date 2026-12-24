#!/usr/bin/env python3
"""Public Binance Spot + USD-M Futures market snapshot and technical indicators."""
import json
import statistics
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

TIMEOUT = 20
TOP_N = 8
INDICATOR_LIMIT = 18
KLINE_LIMIT = 220
INTERVAL = "1h"


def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Binance-AI-Analyst/1.0"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
        return json.loads(response.read().decode("utf-8"))


def ema_series(values, period):
    if len(values) < period:
        return []
    alpha = 2 / (period + 1)
    current = sum(values[:period]) / period
    result = [None] * (period - 1) + [current]
    for value in values[period:]:
        current = value * alpha + current * (1 - alpha)
        result.append(current)
    return result


def calculate_indicators(rows):
    # Binance kline fields: open time, open, high, low, close, base volume, ...
    closes = [float(row[4]) for row in rows]
    volumes = [float(row[5]) for row in rows]
    if len(closes) < 200:
        raise ValueError("Not enough candles for EMA200")

    ema12 = ema_series(closes, 12)
    ema26 = ema_series(closes, 26)
    macd_line = [a - b for a, b in zip(ema12, ema26)]
    valid_macd = [x for x in macd_line if x is not None]
    signal_line = ema_series(valid_macd, 9)
    macd_value = valid_macd[-1]
    macd_signal = signal_line[-1]
    macd_hist = macd_value - macd_signal

    gains, losses = [], []
    for previous, current in zip(closes[-15:-1], closes[-14:]):
        change = current - previous
        gains.append(max(change, 0))
        losses.append(max(-change, 0))
    avg_gain = sum(gains) / 14
    avg_loss = sum(losses) / 14
    for previous, current in zip(closes[-14:], closes[-13:]):
        change = current - previous
        avg_gain = (avg_gain * 13 + max(change, 0)) / 14
        avg_loss = (avg_loss * 13 + max(-change, 0)) / 14
    rsi = 100.0 if avg_loss == 0 else 100 - (100 / (1 + avg_gain / avg_loss))

    e20 = ema_series(closes, 20)[-1]
    e50 = ema_series(closes, 50)[-1]
    e200 = ema_series(closes, 200)[-1]
    avg_volume = sum(volumes[-21:-1]) / 20
    volume_ratio = volumes[-1] / avg_volume if avg_volume else 0

    if closes[-1] > e20 > e50 > e200 and macd_hist > 0:
        trend = "strong bullish"
    elif closes[-1] < e20 < e50 < e200 and macd_hist < 0:
        trend = "strong bearish"
    elif closes[-1] > e50:
        trend = "bullish / mixed"
    elif closes[-1] < e50:
        trend = "bearish / mixed"
    else:
        trend = "neutral"

    return {
        "timeframe": INTERVAL,
        "close": closes[-1],
        "rsi_14": round(rsi, 2),
        "macd": round(macd_value, 8),
        "macd_signal": round(macd_signal, 8),
        "macd_histogram": round(macd_hist, 8),
        "ema_20": round(e20, 8),
        "ema_50": round(e50, 8),
        "ema_200": round(e200, 8),
        "volume_vs_20h_avg": round(volume_ratio, 2),
        "trend": trend,
    }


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


def indicator_universe(market):
    selected = {}
    for item in market["highest_volume"][:10] + market["gainers"][:4] + market["losers"][:4]:
        selected[item["symbol"]] = item
    return list(selected.values())[:INDICATOR_LIMIT]


def add_indicators(market, market_type):
    results = []
    errors = []
    if market_type == "Spot":
        base = "https://data-api.binance.vision/api/v3/klines"
    else:
        base = "https://fapi.binance.com/fapi/v1/klines"

    for coin in indicator_universe(market):
        symbol = coin["symbol"]
        url = f"{base}?symbol={symbol}&interval={INTERVAL}&limit={KLINE_LIMIT}"
        try:
            candles = get_json(url)
            indicators = calculate_indicators(candles)
            results.append({"symbol": symbol, **indicators})
        except urllib.error.HTTPError as exc:
            errors.append(f"HTTP {exc.code} fetching {market_type} klines")
            # A region-level restriction affects every futures symbol; avoid repeated failures.
            if exc.code in (403, 451):
                break
        except Exception as exc:
            errors.append(f"{symbol}: {type(exc).__name__}: {exc}")
        time.sleep(0.08)

    market["technical_indicators"] = results
    market["indicators_status"] = (
        "available" if results else
        ("unavailable: " + errors[0] if errors else "unavailable")
    )
    if errors:
        market["indicator_errors"] = errors[:3]


def main():
    spot = spot_scan()
    futures = futures_scan()
    add_indicators(spot, "Spot")
    add_indicators(futures, "USD-M Futures")
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": "Binance public Spot REST + USD-M Futures market WebSocket and public kline endpoints",
        "markets": [spot, futures],
        "note": (
            "24h market snapshot. Technical indicators use 1h candles for the most liquid "
            "pairs and selected movers, not every listed coin. Indicators are descriptive, "
            "not guaranteed trading signals."
        ),
    }
    Path("reports").mkdir(exist_ok=True)
    Path("reports/latest.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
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
        lines += ["", f"### 1h technical indicators — {market.get('indicators_status', 'not run')}"]
        if market.get("technical_indicators"):
            lines += [
                f"- **{x['symbol']}** — RSI: {x['rsi_14']}; MACD histogram: {x['macd_histogram']}; "
                f"EMA20/50/200: {x['ema_20']} / {x['ema_50']} / {x['ema_200']}; "
                f"volume vs 20h avg: {x['volume_vs_20h_avg']}x; trend: **{x['trend']}**"
                for x in market["technical_indicators"]
            ]
        else:
            lines += ["- Indicators unavailable from this runner/source; 24h market scan remains active."]
        lines += [""]
    lines += ["---", report["note"], ""]
    Path("reports/latest.md").write_text("\n".join(lines), encoding="utf-8")
    print("Market snapshot and technical indicators generated successfully.")


if __name__ == "__main__":
    main()
