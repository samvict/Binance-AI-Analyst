#!/usr/bin/env python3
"""Public Binance Spot + USD-M Futures market snapshot and technical indicators."""
import csv
import io
import json
import statistics
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

TIMEOUT = 20
TOP_N = 8
INDICATOR_LIMIT = 18
FUTURES_INDICATOR_LIMIT = 8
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
    closes = [float(row[4]) for row in rows]
    volumes = [float(row[5]) for row in rows]
    if len(closes) < 200:
        raise ValueError(f"Need 200+ hourly candles, received {len(closes)}")

    ema12 = ema_series(closes, 12)
    ema26 = ema_series(closes, 26)
    macd_line = [a - b for a, b in zip(ema12, ema26) if a is not None and b is not None]
    signal_line = ema_series(macd_line, 9)
    macd_value = macd_line[-1]
    macd_signal = signal_line[-1]
    macd_hist = macd_value - macd_signal

    changes = [current - previous for previous, current in zip(closes, closes[1:])]
    gains = [max(change, 0) for change in changes[:14]]
    losses = [max(-change, 0) for change in changes[:14]]
    avg_gain = sum(gains) / 14
    avg_loss = sum(losses) / 14
    for change in changes[14:]:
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


def indicator_universe(market, market_type):
    if market_type == "USD-M Futures":
        # Keep archive traffic modest; use the eight most liquid contracts.
        return market["highest_volume"][:FUTURES_INDICATOR_LIMIT]
    selected = {}
    for item in market["highest_volume"][:10] + market["gainers"][:4] + market["losers"][:4]:
        selected[item["symbol"]] = item
    return list(selected.values())[:INDICATOR_LIMIT]


def download_futures_day(symbol, day):
    date_tag = day.strftime("%Y-%m-%d")
    filename = f"{symbol}-{INTERVAL}-{date_tag}.zip"
    url = (
        "https://data.binance.vision/data/futures/um/daily/klines/"
        f"{symbol}/{INTERVAL}/{filename}"
    )
    request = urllib.request.Request(url, headers={"User-Agent": "Binance-AI-Analyst/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            archive = zipfile.ZipFile(io.BytesIO(response.read()))
        with archive.open(archive.namelist()[0]) as csv_file:
            return list(csv.reader(io.TextIOWrapper(csv_file, encoding="utf-8")))
    except (urllib.error.HTTPError, urllib.error.URLError, zipfile.BadZipFile, OSError):
        return []


def futures_archive_klines(symbol):
    # Daily public archives avoid the regional restriction affecting fapi REST.
    today = datetime.now(timezone.utc).date()
    days = [today - timedelta(days=offset) for offset in range(1, 15)]
    rows = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(download_futures_day, symbol, day) for day in days]
        for future in as_completed(futures):
            rows.extend(future.result())
    # CSV rows are ordered by open time; discard headers and malformed rows.
    clean = []
    for row in rows:
        try:
            if len(row) >= 6 and row[0].isdigit():
                clean.append(row)
        except (TypeError, IndexError):
            continue
    clean.sort(key=lambda row: int(row[0]))
    # Remove duplicate candles if an archive is unexpectedly repeated.
    unique = {int(row[0]): row for row in clean}
    return [unique[key] for key in sorted(unique)][-KLINE_LIMIT:]


def add_indicators(market, market_type):
    results = []
    errors = []
    if market_type == "Spot":
        base = "https://data-api.binance.vision/api/v3/klines"

    for coin in indicator_universe(market, market_type):
        symbol = coin["symbol"]
        try:
            if market_type == "Spot":
                url = f"{base}?symbol={symbol}&interval={INTERVAL}&limit={KLINE_LIMIT}"
                candles = get_json(url)
            else:
                candles = futures_archive_klines(symbol)
            indicators = calculate_indicators(candles)
            results.append({"symbol": symbol, **indicators})
        except urllib.error.HTTPError as exc:
            errors.append(f"{symbol}: HTTP {exc.code}")
        except Exception as exc:
            errors.append(f"{symbol}: {type(exc).__name__}: {exc}")
        if market_type == "Spot":
            time.sleep(0.08)

    market["technical_indicators"] = results
    market["indicators_status"] = (
        "available" if results else
        ("partial/unavailable: " + errors[0] if errors else "unavailable")
    )
    if errors:
        market["indicator_errors"] = errors[:5]



def futures_funding_stream():
    """Read current funding rate and mark/index prices from Binance's public stream."""
    import websocket
    ws = websocket.create_connection(
        "wss://fstream.binance.com/market/ws/!markPrice@arr@1s",
        timeout=10,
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
            if isinstance(payload, dict):
                payload = [payload]
            if not isinstance(payload, list):
                continue
            for row in payload:
                symbol = row.get("s", "")
                if not symbol.endswith("USDT") or row.get("st", 1) != 1:
                    continue
                try:
                    latest[symbol] = {
                        "funding_rate": float(row["r"]),
                        "funding_rate_pct": round(float(row["r"]) * 100, 5),
                        "mark_price": float(row["p"]),
                        "index_price": float(row["i"]),
                        "next_funding_time": int(row["T"]),
                    }
                except (KeyError, TypeError, ValueError):
                    continue
    finally:
        ws.close()
    return latest


def download_futures_metrics_day(symbol, day):
    """Download Binance's public daily USD-M metrics archive for one symbol."""
    date_tag = day.strftime("%Y-%m-%d")
    filename = f"{symbol}-metrics-{date_tag}.zip"
    url = (
        "https://data.binance.vision/data/futures/um/daily/metrics/"
        f"{symbol}/{filename}"
    )
    request = urllib.request.Request(url, headers={"User-Agent": "Binance-AI-Analyst/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            archive = zipfile.ZipFile(io.BytesIO(response.read()))
        with archive.open(archive.namelist()[0]) as csv_file:
            return list(csv.DictReader(io.TextIOWrapper(csv_file, encoding="utf-8")))
    except (urllib.error.HTTPError, urllib.error.URLError, zipfile.BadZipFile, OSError):
        return []


def fetch_open_interest(symbol):
    """Use Binance's public daily metrics archive; OI REST is region-blocked."""
    today = datetime.now(timezone.utc).date()
    days = [today - timedelta(days=offset) for offset in (1, 2)]
    rows = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(download_futures_metrics_day, symbol, day) for day in days]
        for job in as_completed(jobs):
            rows.extend(job.result())

    parsed = []
    for row in rows:
        try:
            timestamp = datetime.strptime(
                row["create_time"], "%Y-%m-%d %H:%M:%S"
            ).replace(tzinfo=timezone.utc)
            parsed.append({
                "timestamp": timestamp,
                "open_interest": float(row["sum_open_interest"]),
                "open_interest_value": float(row["sum_open_interest_value"]),
            })
        except (KeyError, TypeError, ValueError):
            continue

    parsed.sort(key=lambda item: item["timestamp"])
    if not parsed:
        raise RuntimeError("No OI metrics found in public daily archives")

    latest = parsed[-1]
    cutoff = latest["timestamp"] - timedelta(hours=24)
    earlier = min(parsed, key=lambda item: abs((item["timestamp"] - cutoff).total_seconds()))
    change_pct = (
        round((latest["open_interest_value"] / earlier["open_interest_value"] - 1) * 100, 3)
        if earlier["open_interest_value"] > 0 else None
    )
    return {
        "open_interest_contracts": round(latest["open_interest"], 8),
        "open_interest_value_usdt": round(latest["open_interest_value"], 2),
        "open_interest_change_24h_pct": change_pct,
        "open_interest_history_points": len(parsed),
        "open_interest_timestamp": int(latest["timestamp"].timestamp() * 1000),
        "open_interest_source": "Binance public daily metrics archive (latest available snapshot)",
    }


def add_futures_positioning(futures_market):
    """Attach funding and archived OI metrics to the most liquid futures contracts."""
    errors = []
    try:
        funding = futures_funding_stream()
    except Exception as exc:
        funding = {}
        errors.append(f"Funding stream: {type(exc).__name__}: {exc}")

    targets = futures_market.get("highest_volume", [])[:FUTURES_INDICATOR_LIMIT]
    oi_results = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {pool.submit(fetch_open_interest, item["symbol"]): item["symbol"] for item in targets}
        for job in as_completed(jobs):
            symbol = jobs[job]
            try:
                oi_results[symbol] = job.result()
            except Exception as exc:
                errors.append(f"{symbol} OI: {type(exc).__name__}: {exc}")

    metrics = []
    for item in targets:
        symbol = item["symbol"]
        entry = {"symbol": symbol}
        if symbol in funding:
            entry.update(funding[symbol])
        if symbol in oi_results:
            entry.update(oi_results[symbol])
        if len(entry) > 1:
            metrics.append(entry)
    futures_market["positioning_metrics"] = metrics
    futures_market["positioning_status"] = "available" if metrics else "unavailable"
    if errors:
        futures_market["positioning_errors"] = errors[:8]


def main():
    spot = spot_scan()
    futures = futures_scan()
    add_indicators(spot, "Spot")
    add_indicators(futures, "USD-M Futures")
    add_futures_positioning(futures)
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": (
            "Binance public Spot REST + USD-M Futures market WebSocket; "
            "Spot klines REST + USD-M Futures public daily data archives + public mark-price stream and OI endpoints"
        ),
        "markets": [spot, futures],
        "note": (
            "24h market snapshot. Technical indicators use 1h candles for selected "
            "liquid pairs and movers, not every listed coin. Futures indicators use "
            "the latest 220 available hourly candles from public daily archives. "
            "Funding Rate is streamed live; Open Interest uses the latest available Binance public daily metrics archive snapshot and its approximate 24h change for up to eight liquid Futures pairs. Indicators are descriptive, not guaranteed trading signals."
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
            lines += ["- Indicators unavailable; 24h market scan remains active."]
        if market.get("indicator_errors"):
            lines += ["", "Indicator notes:"] + [f"- {e}" for e in market["indicator_errors"]]
        if market["market"] == "USD-M Futures":
            lines += ["", f"### Funding Rate & Open Interest — {market.get('positioning_status', 'not run')}"]
            for metric in market.get("positioning_metrics", []):
                parts = []
                if "funding_rate_pct" in metric:
                    parts.append(f"Funding: {metric['funding_rate_pct']}%")
                if "open_interest_value_usdt" in metric and metric["open_interest_value_usdt"] is not None:
                    parts.append(f"OI value: {metric['open_interest_value_usdt']:,.0f} USDT")
                if metric.get("open_interest_change_24h_pct") is not None:
                    parts.append(f"OI 24h: {metric['open_interest_change_24h_pct']:+.3f}%")
                if parts:
                    lines.append(f"- **{metric['symbol']}** — " + "; ".join(parts))
            if market.get("positioning_errors"):
                lines += ["", "Positioning notes:"] + [f"- {e}" for e in market["positioning_errors"]]
        lines += [""]
    lines += ["---", report["note"], ""]
    Path("reports/latest.md").write_text("\n".join(lines), encoding="utf-8")
    print("Market snapshot and technical indicators generated successfully.")


if __name__ == "__main__":
    main()
