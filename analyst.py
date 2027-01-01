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

from strategy_engine import analyze_methods
from order_flow import add_order_flow
from smart_money import analyze_smart_money
from volume_profile import analyze_volume_profile
from candle_delta import analyze_candle_delta
from long_short_ratio import add_long_short_ratios
from macd_ema_strategy import analyze_macd_ema
from macd_ema_v2 import analyze_macd_ema_v2
from lsve_strategy import analyze_lsve
from ema_rsi_strategy import analyze_ema_rsi
from report_retention import cleanup_expired_reports
from alternative_futures_klines import fetch_okx_futures_mtf_klines

TIMEOUT = 20
TOP_N = 8
INDICATOR_LIMIT = 40
FUTURES_INDICATOR_LIMIT = 30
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
    volumes = [float(row[7]) if len(row) > 7 and float(row[7] or 0) > 0 else float(row[5]) for row in rows]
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
        "last_candle": {
            "open": round(float(rows[-1][1]), 8),
            "high": round(float(rows[-1][2]), 8),
            "low": round(float(rows[-1][3]), 8),
            "close": round(float(rows[-1][4]), 8),
        },
        "trend": trend,
    }


def summarize(label, coins, universe_audit=None):
    if not coins:
        raise RuntimeError(f"No USDT pairs received for {label}")
    valid = [x for x in coins if x.get("ticker_status", "available") == "available"]
    scannable = [
        x for x in coins
        if x.get("ticker_status", "available") in ("available", "price_only")
        and float(x.get("last_price") or 0) > 0
    ]
    if not scannable:
        raise RuntimeError(f"No priced USDT pairs received for {label}")
    gainers = sorted(valid, key=lambda x: x["change_pct"], reverse=True)[:TOP_N]
    losers = sorted(valid, key=lambda x: x["change_pct"])[:TOP_N]
    volume = sorted(valid, key=lambda x: x["quote_volume_usdt"], reverse=True)[:TOP_N]
    up = sum(1 for x in valid if x["change_pct"] > 0)
    down = sum(1 for x in valid if x["change_pct"] < 0)
    price_only_count = sum(1 for x in scannable if x.get("ticker_status") == "price_only")
    result = {
        "market": label, "pairs_count": len(coins), "ticker_pairs_count": len(valid),
        "price_only_pairs_count": price_only_count, "scannable_pairs_count": len(scannable),
        "advancers": up, "decliners": down, "unchanged": len(valid) - up - down,
        "average_change_pct": round(statistics.mean(x["change_pct"] for x in valid), 3) if valid else 0.0,
        "median_change_pct": round(statistics.median(x["change_pct"] for x in valid), 3) if valid else 0.0,
        "gainers": gainers, "losers": losers, "highest_volume": volume,
        "all_pairs": sorted(scannable, key=lambda x: x["quote_volume_usdt"], reverse=True),
    }
    if universe_audit:
        result["universe_audit"] = universe_audit
    return result


def spot_scan():
    from market_universe import load_market_metadata, build_market_snapshot
    metadata, metadata_source = load_market_metadata("Spot")
    tickers = get_json("https://data-api.binance.vision/api/v3/ticker/24hr")
    snapshot = build_market_snapshot("Spot", metadata, tickers)
    audit = {
        "verified": True, "metadata_source": metadata_source,
        "universe_pairs": snapshot["universe_count"],
        "ticker_pairs": snapshot["ticker_count"],
        "missing_ticker_count": len(snapshot["missing_ticker_symbols"]),
        "coverage_pct": snapshot["coverage_pct"],
        "missing_ticker_symbols": snapshot["missing_ticker_symbols"][:50],
    }
    return summarize("Spot", snapshot["pairs"], audit)


def futures_scan():
    from market_universe import (
        load_market_metadata, build_market_snapshot, load_futures_tickers,
        load_futures_mark_prices_from_stream, is_authoritative_exchange_metadata,
    )
    import websocket
    metadata, metadata_source = load_market_metadata("USD-M Futures")
    ticker_source = None
    try:
        tickers, ticker_source = load_futures_tickers()
    except Exception:
        ws = websocket.create_connection(
            "wss://fstream.binance.com/market/ws/!ticker@arr",
            timeout=12, origin="https://www.binance.com",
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
                rows = payload if isinstance(payload, list) else [payload]
                for row in rows:
                    symbol = row.get("s", "")
                    if symbol:
                        latest[symbol] = row
        finally:
            ws.close()
        tickers = list(latest.values())
        ticker_source = "USD-M Futures !ticker@arr WebSocket fallback"
    # !ticker@arr is a changed-symbol stream, not a full snapshot. Supplement
    # symbols without a 24h ticker using mark prices so the deep-scan rotation can
    # still cover the entire active universe without inventing volume or 24h change.
    universe_symbols = {
        str(item.get("symbol", "")).upper()
        for item in metadata.get("symbols", [])
    }
    ticker_symbols = {
        str(row.get("symbol") or row.get("s") or "").upper()
        for row in tickers
    }
    mark_price_supplement_count = 0
    if universe_symbols - ticker_symbols:
        try:
            mark_rows = load_futures_mark_prices_from_stream()
            supplements = [
                row for row in mark_rows
                if row["symbol"] in universe_symbols and row["symbol"] not in ticker_symbols
            ]
            tickers.extend(supplements)
            mark_price_supplement_count = len(supplements)
        except Exception as exc:
            ticker_source += f"; mark-price supplement unavailable: {type(exc).__name__}"
    snapshot = build_market_snapshot("USD-M Futures", metadata, tickers)
    audit = {
        "verified": is_authoritative_exchange_metadata(metadata_source), "universe_source_type": "public_mark_price_stream" if "!markPrice@arr@1s" in metadata_source else ("public_stream_discovery" if "symbol discovery fallback" in metadata_source else "exchange_metadata"), "metadata_source": metadata_source, "ticker_source": ticker_source,
        "universe_pairs": snapshot["universe_count"],
        "ticker_pairs": snapshot["ticker_count"],
        "price_only_pairs": snapshot["price_only_count"],
        "price_coverage_count": snapshot["price_count"],
        "mark_price_supplement_count": mark_price_supplement_count,
        "missing_ticker_count": len(snapshot["missing_ticker_symbols"]),
        "missing_price_count": len(snapshot["missing_price_symbols"]),
        "coverage_pct": snapshot["coverage_pct"],
        "price_coverage_pct": snapshot["price_coverage_pct"],
        "missing_ticker_symbols": snapshot["missing_ticker_symbols"][:50],
        "missing_price_symbols": snapshot["missing_price_symbols"][:50],
    }
    return summarize("USD-M Futures", snapshot["pairs"], audit)


def indicator_universe(market, market_type, scan_state):
    """Priority-ranked persistent queue; every listed pair gets its turn."""
    universe = market.get("all_pairs") or (
        market.get("highest_volume", []) + market.get("gainers", []) + market.get("losers", [])
    )
    unique = {item["symbol"]: item for item in universe}
    pairs = [
        item for item in unique.values()
        if item.get("ticker_status", "available") in ("available", "price_only")
        and float(item.get("last_price") or 0) > 0
    ]
    if not pairs:
        market["deep_scan"] = {"total_pairs": 0, "batch_size": 0, "batch_count": 0, "batch_number": 0}
        return []

    limit = FUTURES_INDICATOR_LIMIT if market_type == "USD-M Futures" else INDICATOR_LIMIT
    key = "rotation:" + market_type
    state = scan_state.get(key, {})
    if not isinstance(state, dict):
        state = {}
    current = {item["symbol"]: item for item in pairs}
    queue = [s for s in state.get("queue", []) if s in current]
    queued = set(queue)

    def priority(item):
        move = abs(float(item.get("change_pct", 0) or 0))
        volume = max(float(item.get("quote_volume_usdt", 0) or 0), 0)
        return move * 2.0 + min(__import__("math").log10(volume + 1), 12) * 1.5

    newcomers = [item for item in pairs if item["symbol"] not in queued]
    if not queue or int(state.get("cursor", 0)) >= len(queue):
        queue = [item["symbol"] for item in sorted(pairs, key=lambda x: (-priority(x), x["symbol"]))]
        state["cursor"] = 0
        state["cycle_started_at"] = datetime.now(timezone.utc).isoformat()
    elif newcomers:
        newcomers.sort(key=lambda x: (-priority(x), x["symbol"]))
        queue.extend(item["symbol"] for item in newcomers)

    cursor = int(state.get("cursor", 0))
    selected_symbols = queue[cursor:cursor + limit]
    selected = [current[s] for s in selected_symbols if s in current]
    batch_count = (len(queue) + limit - 1) // limit
    state["cursor"] = cursor + len(selected_symbols)
    state["queue"] = queue
    scan_state[key] = state
    market["deep_scan"] = {
        "total_pairs": len(queue), "batch_size": len(selected),
        "batch_count": batch_count, "batch_number": cursor // limit + 1,
        "coverage_pct": round(len(selected) / len(queue) * 100, 1),
        "selection": "priority-ranked stable round-robin; full-universe coverage",
        "priority_basis": "24h absolute move and quote-volume weighting",
        "cycle_progress_pct": round(min(100, state["cursor"] / max(1, len(queue)) * 100), 1),
    }
    return selected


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


def futures_archive_klines_batch(symbols, max_workers=16):
    """Fetch daily Futures archives for a whole indicator batch with one bounded pool.

    The former per-symbol loop created 14 requests per symbol sequentially across
    30 symbols. Scheduling all symbol/day pairs together avoids serial waits while
    keeping total public-archive concurrency bounded.
    """
    symbols = list(dict.fromkeys(symbols))
    if not symbols:
        return {}

    today = datetime.now(timezone.utc).date()
    days = [today - timedelta(days=offset) for offset in range(1, 15)]
    requests = [(symbol, day) for symbol in symbols for day in days]
    rows_by_symbol = {symbol: [] for symbol in symbols}

    with ThreadPoolExecutor(max_workers=min(max_workers, len(requests))) as pool:
        jobs = {
            pool.submit(download_futures_day, symbol, day): symbol
            for symbol, day in requests
        }
        for future in as_completed(jobs):
            symbol = jobs[future]
            try:
                rows_by_symbol[symbol].extend(future.result() or [])
            except Exception:
                # One unavailable archive must not discard other days or symbols.
                continue

    result = {}
    for symbol, rows in rows_by_symbol.items():
        clean = []
        for row in rows:
            try:
                if len(row) >= 6 and row[0].isdigit():
                    clean.append(row)
            except (TypeError, IndexError):
                continue
        clean.sort(key=lambda row: int(row[0]))
        unique = {int(row[0]): row for row in clean}
        result[symbol] = [unique[key] for key in sorted(unique)][-KLINE_LIMIT:]
    return result


def futures_archive_klines(symbol):
    """Compatibility wrapper for callers requesting a single Futures symbol."""
    return futures_archive_klines_batch([symbol]).get(symbol, [])



def aggregate_ohlcv(rows, hours=4):
    """Aggregate hourly candles into closed higher-timeframe candles."""
    bucket_ms = hours * 60 * 60 * 1000
    grouped = {}
    now_ms = int(time.time() * 1000)
    for row in rows:
        try:
            ts = int(row[0])
            bucket = (ts // bucket_ms) * bucket_ms
            if bucket + bucket_ms > now_ms:
                continue
            item = grouped.setdefault(bucket, {
                "open": float(row[1]), "high": float(row[2]),
                "low": float(row[3]), "close": float(row[4]),
                "volume": 0.0,
            })
            item["high"] = max(item["high"], float(row[2]))
            item["low"] = min(item["low"], float(row[3]))
            item["close"] = float(row[4])
            item["volume"] += float(row[5])
        except (IndexError, TypeError, ValueError):
            continue
    return [
        [str(ts), str(x["open"]), str(x["high"]), str(x["low"]),
         str(x["close"]), str(x["volume"])]
        for ts, x in sorted(grouped.items())
    ]


def calculate_compact_trend(rows, timeframe):
    """A compact trend snapshot for timeframes with fewer than 200 candles."""
    closes = [float(row[4]) for row in rows]
    if len(closes) < 50:
        return {"timeframe": timeframe, "status": "insufficient_history", "candles": len(closes)}
    e12, e26 = ema_series(closes, 12), ema_series(closes, 26)
    macd_line = [a - b for a, b in zip(e12, e26) if a is not None and b is not None]
    signal = ema_series(macd_line, 9)
    hist = macd_line[-1] - signal[-1]
    e20, e50 = ema_series(closes, 20)[-1], ema_series(closes, 50)[-1]
    changes = [b-a for a, b in zip(closes, closes[1:])]
    gains = [max(x, 0) for x in changes[-14:]]
    losses = [max(-x, 0) for x in changes[-14:]]
    avg_gain, avg_loss = sum(gains)/14, sum(losses)/14
    rsi = 100.0 if avg_loss == 0 else 100 - 100/(1 + avg_gain/avg_loss)
    price = closes[-1]
    trend = "bullish" if price > e20 > e50 and hist > 0 else (
        "bearish" if price < e20 < e50 and hist < 0 else "mixed"
    )
    return {
        "timeframe": timeframe, "status": "available", "candles": len(closes),
        "close": round(price, 8), "ema_20": round(e20, 8),
        "ema_50": round(e50, 8), "rsi_14": round(rsi, 2),
        "macd_histogram": round(hist, 8), "trend": trend,
    }


def calculate_mtf_support_resistance(rows, current_price, daily_rows=None, four_hour_rows=None):
    """Use native 1D levels, 4H confirmation and 1H proximity; never label hourly aggregates as 1D."""
    if not current_price or len(rows) < 24:
        return {"status": "insufficient_history", "levels": []}
    daily = closed_klines(daily_rows) if daily_rows is not None else aggregate_ohlcv(rows, 24)
    four_hour = closed_klines(four_hour_rows) if four_hour_rows is not None else aggregate_ohlcv(rows, 4)
    if len(daily) < 30 or len(four_hour) < 30:
        return {
            "status": "insufficient_history",
            "daily_candles": len(daily),
            "four_hour_candles": len(four_hour),
            "levels": [],
            "reason": "Requires at least 30 closed 1D candles and 30 closed 4H candles.",
        }

    def pivots(candles, side):
        found = []
        for i in range(2, len(candles) - 2):
            try:
                value = float(candles[i][2] if side == "resistance" else candles[i][3])
                neighbors = candles[i-2:i] + candles[i+1:i+3]
                values = [float(x[2] if side == "resistance" else x[3]) for x in neighbors]
                if side == "resistance" and value >= max(values):
                    found.append(value)
                elif side == "support" and value <= min(values):
                    found.append(value)
            except (IndexError, TypeError, ValueError):
                continue
        return found

    levels = []
    for side in ("support", "resistance"):
        daily_levels = pivots(daily, side)
        four_hour_levels = pivots(four_hour, side)
        eligible = [
            level for level in daily_levels
            if (level < current_price if side == "support" else level > current_price)
            and any(abs(confirm - level) / level * 100 <= 0.75 for confirm in four_hour_levels)
        ]
        if not eligible:
            continue
        level = max(eligible) if side == "support" else min(eligible)
        distance = abs(current_price - level) / level * 100
        if distance <= 0.5:
            levels.append({
                "type": side, "price": round(level, 8),
                "distance_pct": round(distance, 3),
                "daily_timeframe": "1D", "confirmation_timeframe": "4H",
                "proximity_timeframe": "1H",
            })
    return {
        "status": "available",
        "daily_candles": len(daily),
        "four_hour_candles": len(four_hour),
        "daily_source": "native 1D candles" if daily_rows is not None else "hourly aggregate",
        "four_hour_source": "native 4H candles" if four_hour_rows is not None else "hourly aggregate",
        "levels": levels,
    }


def calculate_market_structure(rows, current_price):
    """Find rolling 24h/48h levels and conservative breakout/retest states."""
    clean = []
    for row in rows:
        try:
            clean.append({
                "high": float(row[2]), "low": float(row[3]),
                "close": float(row[4]), "volume": (float(row[7]) if len(row) > 7 and float(row[7] or 0) > 0 else float(row[5])),
            })
        except (IndexError, TypeError, ValueError):
            continue
    if len(clean) < 26 or not current_price:
        return {"status": "insufficient_history"}
    recent = clean[-48:]
    prior = clean[-25:-1]
    support = min(x["low"] for x in recent)
    resistance = max(x["high"] for x in recent)
    prior_high = max(x["high"] for x in prior)
    prior_low = min(x["low"] for x in prior)
    avg_vol = sum(x["volume"] for x in clean[-21:-1]) / 20
    last_vol_ratio = clean[-1]["volume"] / avg_vol if avg_vol else 0
    breakout = clean[-1]["close"] > prior_high and last_vol_ratio >= 1.3
    breakdown = clean[-1]["close"] < prior_low and last_vol_ratio >= 1.3
    retest_high = abs(current_price / prior_high - 1) * 100 <= 0.35
    retest_low = abs(current_price / prior_low - 1) * 100 <= 0.35
    return {
        "status": "available",
        "support_48h": round(support, 8),
        "resistance_48h": round(resistance, 8),
        "range_high_24h": round(prior_high, 8),
        "range_low_24h": round(prior_low, 8),
        "distance_to_support_pct": round((current_price / support - 1) * 100, 2) if support else None,
        "distance_to_resistance_pct": round((resistance / current_price - 1) * 100, 2) if current_price else None,
        "breakout_24h": bool(breakout),
        "breakdown_24h": bool(breakdown),
        "retest_resistance": bool(retest_high),
        "retest_support": bool(retest_low),
        "last_hour_volume_ratio": round(last_vol_ratio, 2),
    }


def add_indicators(market, market_type, scan_state):
    errors = []
    if market_type == "Spot":
        base = "https://data-api.binance.vision/api/v3/klines"
    cache = scan_state.setdefault("technical_cache:" + market_type, {})
    now = datetime.now(timezone.utc)
    selected = indicator_universe(market, market_type, scan_state)
    futures_candles = {}
    futures_source_by_symbol = {}
    futures_mtf_by_symbol = {}
    koinju_status = None
    positioning_by_symbol = {
        x.get("symbol"): x for x in market.get("positioning_metrics", [])
        if x.get("symbol")
    } if market_type == "USD-M Futures" else {}
    order_flow_by_symbol = {
        x.get("symbol"): x for x in market.get("order_flow", [])
        if x.get("symbol")
    } if market_type == "USD-M Futures" else {}
    if market_type == "USD-M Futures" and selected:
        symbols = list(dict.fromkeys([coin["symbol"] for coin in selected] + ["BTCUSDT"]))
        retry_after_raw = scan_state.get("koinju_retry_after")
        retry_after = None
        if retry_after_raw:
            try:
                retry_after = datetime.fromisoformat(str(retry_after_raw).replace("Z", "+00:00"))
            except ValueError:
                retry_after = None
        if retry_after and now < retry_after:
            koinju_status = {
                "source": "Koinju ClickHouse / binance-usdm-future",
                "status": "quota_cooldown",
                "retry_after": retry_after.isoformat(),
            }
        else:
            try:
                from koinju_data import fetch_koinju_futures_klines
                futures_candles = fetch_koinju_futures_klines(symbols)
                koinju_status = {
                    "source": "Koinju ClickHouse / binance-usdm-future",
                    "requested_symbols": len(symbols),
                    "symbols_with_candles": sum(1 for rows in futures_candles.values() if rows),
                    "status": "available" if any(futures_candles.values()) else "empty",
                }
            except Exception as exc:
                error_text = f"{type(exc).__name__}: {exc}"[:240]
                if "quota" in error_text.lower():
                    scan_state["koinju_retry_after"] = (now + timedelta(hours=24)).isoformat()
                koinju_status = {
                    "source": "Koinju ClickHouse / binance-usdm-future",
                    "status": "error",
                    "error": error_text,
                    "retry_after": scan_state.get("koinju_retry_after"),
                }
        # Daily Binance Vision archives are historical, not a live Futures feed.
        # Downloading 14 days for every missing symbol can add minutes while the
        # 120-minute freshness gate later rejects those candles anyway. Only use
        # yesterday's archive during the narrow UTC window when its final hourly
        # candle could still be fresh; outside that window fail closed immediately.
        missing = [symbol for symbol in symbols if not futures_candles.get(symbol)]
        now_utc = datetime.now(timezone.utc)
        if missing and now_utc.hour < 2:
            archive_rows = futures_archive_klines_batch(missing)
            futures_candles.update(archive_rows)
            koinju_status["archive_fallback"] = "yesterday archive attempted; freshness gate still applies"
        elif missing:
            koinju_status["archive_fallback"] = (
                "skipped: historical daily archives cannot satisfy the 120-minute live-data gate"
            )

        # Binance-native/Koinju remains first choice only when history is complete and fresh.
        def needs_alternative(symbol):
            rows = closed_klines(futures_candles.get(symbol, []))
            if len(rows) < 200:
                return True
            age_ms = int(time.time() * 1000) - kline_close_time(rows[-1])
            return age_ms < 0 or age_ms > 120 * 60 * 1000

        missing = [symbol for symbol in symbols if needs_alternative(symbol)]
        alternative_status = {"requested": 0, "received": 0, "provider_counts": {}}
        if missing:
            try:
                from alternative_futures_klines import fetch_alternative_futures_klines
                alt_candles, alt_sources, alternative_status = fetch_alternative_futures_klines(missing)
                for symbol, rows in alt_candles.items():
                    if rows:
                        futures_candles[symbol] = rows
                        futures_source_by_symbol[symbol] = alt_sources.get(symbol, "alternative exchange")
            except Exception as exc:
                alternative_status = {"requested": len(missing), "received": 0, "error": f"{type(exc).__name__}: {str(exc)[:180]}"}
        koinju_status["alternative_fallback"] = alternative_status
        for symbol in symbols:
            if futures_candles.get(symbol) and symbol not in futures_source_by_symbol:
                futures_source_by_symbol[symbol] = "Koinju ClickHouse / Binance USD-M Futures"
        # Native higher-timeframe structure feed, separate from the 1H signal feed.
        try:
            futures_mtf_by_symbol = fetch_okx_futures_mtf_klines(symbols)
        except Exception as exc:
            errors.append(f"Futures MTF structure feed: {type(exc).__name__}: {str(exc)[:160]}")

    for coin in selected:
        symbol = coin["symbol"]
        try:
            if market_type == "Spot":
                url = f"{base}?symbol={symbol}&interval={INTERVAL}&limit={KLINE_LIMIT}"
                candles = get_json(url)
            else:
                candles = futures_candles.get(symbol, [])
            # Indicators must be built from closed candles only. In particular,
            # never let a live hourly candle distort RSI/MACD/EMA and later cache
            # those values as if they were a completed bar.
            candles = closed_klines(candles)
            indicators = calculate_indicators(candles)
            four_hour = calculate_compact_trend(aggregate_ohlcv(candles, 4), "4h")
            price = float(coin.get("last_price") or indicators["close"])
            support_resistance_watch = calculate_mtf_support_resistance(
                candles, price,
                daily_rows=(futures_mtf_by_symbol.get(symbol, {}).get("daily_rows", []) if market_type == "USD-M Futures" else None),
                four_hour_rows=(futures_mtf_by_symbol.get(symbol, {}).get("four_hour_rows", []) if market_type == "USD-M Futures" else None),
            )
            record = {
                "symbol": symbol, "last_price": round(price, 8), **indicators,
                "kline_data_source": (
                    "Binance Spot REST" if market_type == "Spot"
                    else futures_source_by_symbol.get(symbol, "unknown")
                ),
                "candle_open_time": int(candles[-1][0]),
                "candle_close_time": kline_close_time(candles[-1]),
                "multi_timeframe": {"1h": indicators.get("trend"), "4h": four_hour},
                "market_structure": calculate_market_structure(candles, price),
                "support_resistance_watch": support_resistance_watch,
                "smart_money": analyze_smart_money(candles),
                "volume_profile": analyze_volume_profile(candles),
                "candle_delta": (
                    analyze_candle_delta(candles) if market_type == "Spot" else {
                        "status": "unavailable",
                        "method": "Binance taker-buy volume delta",
                        "note": "Futures Kline source does not provide Binance taker-buy fields; delta is not fabricated.",
                    }
                ),
                "strategy_analysis": analyze_methods(candles, price),
                "macd_ema_setup": analyze_macd_ema(candles),
                "macd_ema_v2_setup": (
                    analyze_macd_ema_v2(
                        candles,
                        four_hour_rows=futures_mtf_by_symbol.get(symbol, {}).get("four_hour_rows", []),
                        daily_rows=futures_mtf_by_symbol.get(symbol, {}).get("daily_rows", []),
                        nearby_levels=support_resistance_watch.get("levels", []),
                    )
                    if market_type == "USD-M Futures" else {"version": "v2", "status": "not_applicable"}
                ),
                "lsve_setup": (
                    analyze_lsve(candles, context={
                        **positioning_by_symbol.get(symbol, {}),
                        **order_flow_by_symbol.get(symbol, {}),
                        "volume_profile": analyze_volume_profile(candles),
                        "smart_money": analyze_smart_money(candles),
                    })
                    if market_type == "USD-M Futures" else {"status": "not_applicable"}
                ),
                "ema_rsi_setup": (
                    analyze_ema_rsi(
                        candles,
                        btc_rows=(
                            futures_candles.get("BTCUSDT", [])
                            if futures_source_by_symbol.get(symbol) == futures_source_by_symbol.get("BTCUSDT")
                            else []
                        ),
                    )
                    if market_type == "USD-M Futures" else {"status": "not_applicable"}
                ),
            }
            cache[symbol] = {"updated_at": now.isoformat(), "data": record}
        except urllib.error.HTTPError as exc:
            errors.append(f"{symbol}: HTTP {exc.code}")
        except Exception as exc:
            errors.append(f"{symbol}: {type(exc).__name__}: {exc}")
        if market_type == "Spot":
            time.sleep(0.08)

    latest_prices = {
        item["symbol"]: float(item.get("last_price") or 0)
        for item in market.get("all_pairs", [])
    }
    listed = {item["symbol"] for item in market.get("all_pairs", []) if item.get("ticker_status", "available") == "available"}
    fresh = []
    for symbol, entry in list(cache.items()):
        if symbol not in listed:
            cache.pop(symbol, None)
            continue
        try:
            record = dict(entry["data"])
            # Cache write time is not market-data freshness: Futures daily
            # archives can be downloaded successfully while containing yesterday's
            # last candle. Age the indicators from the actual candle close time.
            close_ms = int(record["candle_close_time"])
            market_age_minutes = (now.timestamp() * 1000 - close_ms) / 60000
            if market_age_minutes < 0 or market_age_minutes > 120:
                continue
            if latest_prices.get(symbol, 0) > 0:
                record["last_price"] = latest_prices[symbol]
            record["indicator_age_minutes"] = round(market_age_minutes, 1)
            record["cache_age_minutes"] = round(
                max(0, (now - datetime.fromisoformat(entry["updated_at"])).total_seconds() / 60), 1
            )
            fresh.append(record)
        except (KeyError, TypeError, ValueError):
            # Old cache entries without candle timestamps are deliberately
            # discarded instead of being treated as fresh.
            cache.pop(symbol, None)
    market["technical_indicators"] = fresh
    if market_type == "USD-M Futures" and koinju_status is not None:
        market["koinju_data"] = koinju_status
    market["deep_scan"]["cached_fresh_pairs"] = len(fresh)
    market["deep_scan"]["cache_max_age_minutes"] = 120
    market["indicators_status"] = "available" if fresh else (
        "partial/unavailable: " + errors[0] if errors else "unavailable"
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



def kline_close_time(row, interval=INTERVAL):
    """Read Binance close time, deriving it for six-column Vision archive CSV rows."""
    if len(row) >= 7:
        try:
            return int(row[6])
        except (TypeError, ValueError):
            pass
    open_time = int(row[0])
    unit = interval[-1]
    amount = int(interval[:-1])
    unit_ms = {"m": 60_000, "h": 3_600_000, "d": 86_400_000, "w": 604_800_000}
    if unit == "M":
        duration_ms = amount * 30 * 86_400_000
    else:
        duration_ms = amount * unit_ms[unit]
    return open_time + duration_ms - 1


def latest_closed_kline(rows, now_ms=None):
    """Return the newest fully closed Binance kline row; never accept the live candle."""
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    closed = []
    for row in rows or []:
        try:
            if len(row) < 6:
                continue
            open_time = int(row[0])
            if kline_close_time(row) < now_ms:
                closed.append(row)
        except (TypeError, ValueError, IndexError, KeyError):
            continue
    return max(closed, key=lambda row: int(row[0])) if closed else None


def closed_klines(rows, now_ms=None):
    """Keep only fully closed, well-formed Binance candles in chronological order."""
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    valid = []
    for row in rows or []:
        try:
            if len(row) < 6:
                continue
            open_time = int(row[0])
            if kline_close_time(row) < now_ms:
                valid.append(row)
        except (TypeError, ValueError, IndexError, KeyError):
            continue
    valid.sort(key=lambda row: int(row[0]))
    deduplicated = {int(row[0]): row for row in valid}
    return [deduplicated[key] for key in sorted(deduplicated)]


def futures_15m_rest_snapshot(symbols):
    """Fetch last closed 15m candles concurrently through public USD-M REST endpoints."""
    endpoints = (
        "https://fapi.binance.com/fapi/v1/klines",
        "https://fapi1.binance.com/fapi/v1/klines",
        "https://fapi2.binance.com/fapi/v1/klines",
    )

    def fetch_one(symbol):
        last_error = None
        for endpoint in endpoints:
            url = f"{endpoint}?symbol={symbol}&interval=15m&limit=3"
            request = urllib.request.Request(
                url, headers={"User-Agent": "Binance-AI-Analyst/1.0"}
            )
            try:
                with urllib.request.urlopen(request, timeout=5) as response:
                    body = response.read()
                    status = getattr(response, "status", None)
                    if status is None:
                        status = response.getcode()
                if not body:
                    last_error = f"Empty response body (HTTP {status})"
                    continue
                try:
                    rows = json.loads(body.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    last_error = f"Invalid JSON body (HTTP {status}): {type(exc).__name__}"
                    continue
                row = latest_closed_kline(rows)
                if row is None:
                    last_error = "No fully closed 15m kline in REST response"
                    continue
                return symbol, {
                    "open": float(row[1]), "high": float(row[2]),
                    "low": float(row[3]), "close": float(row[4]),
                    "volume": float(row[5]), "is_closed": True,
                    "candle_open_time": int(row[0]),
                    "candle_close_time": int(row[6]),
                    "data_source": endpoint,
                }, None
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
        return symbol, None, last_error

    snapshots, errors = {}, {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = [pool.submit(fetch_one, symbol) for symbol in symbols]
        for job in as_completed(jobs):
            symbol, snapshot, error = job.result()
            if snapshot:
                snapshots[symbol] = snapshot
            elif error:
                errors[symbol] = error
    return snapshots, errors


def futures_ws_single_kline(symbol, timeout_seconds=6):
    """Read one Futures kline stream as a fallback when combined streams are silent."""
    import websocket

    ws = None
    try:
        ws = websocket.create_connection(
            f"wss://fstream.binance.com/ws/{symbol.lower()}@kline_15m",
            timeout=5,
            origin="https://www.binance.com",
        )
        deadline = time.time() + timeout_seconds
        while time.time() < deadline:
            try:
                payload = json.loads(ws.recv())
            except websocket.WebSocketTimeoutException:
                continue
            row = payload.get("k", {}) if isinstance(payload, dict) else {}
            if row.get("s") != symbol:
                continue
            return {
                "open": float(row["o"]), "close": float(row["c"]),
                "high": float(row["h"]), "low": float(row["l"]),
                "volume": float(row["v"]), "is_closed": bool(row["x"]),
                "candle_open_time": int(row["t"]),
                "candle_close_time": int(row["T"]),
                "data_source": "USD-M Futures single-symbol kline WebSocket",
            }, None
        return None, "No kline message received before single-stream timeout"
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"
    finally:
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass


def futures_15m_snapshot(symbols, include_diagnostics=False):
    """Prefer closed REST klines, then combined and per-symbol Futures WebSocket streams."""
    if not symbols:
        empty = {}
        meta = {"requested": 0, "rest_received": 0, "rest_error_count": 0,
                "websocket_requested": 0, "websocket_received": 0}
        return (empty, meta) if include_diagnostics else empty

    snapshots, errors = futures_15m_rest_snapshot(symbols)
    missing = [symbol for symbol in symbols if symbol not in snapshots]
    meta = {
        "requested": len(symbols),
        "rest_received": len(snapshots),
        "rest_error_count": len(errors),
        "rest_error_samples": dict(list(errors.items())[:3]),
        "websocket_requested": len(missing),
        "websocket_received": 0,
        "websocket_messages_received": 0,
        "websocket_error": None,
        "single_stream_fallback_received": 0,
        "single_stream_fallback_errors": {},
    }
    if missing:
        ws = None
        try:
            import websocket
            streams = "/".join(f"{symbol.lower()}@kline_15m" for symbol in missing)
            ws = websocket.create_connection(
                f"wss://fstream.binance.com/stream?streams={streams}",
                timeout=5,
                origin="https://www.binance.com",
            )
            deadline = time.time() + 8
            while time.time() < deadline and any(symbol not in snapshots for symbol in missing):
                try:
                    raw = ws.recv()
                except websocket.WebSocketTimeoutException:
                    continue
                meta["websocket_messages_received"] += 1
                payload = json.loads(raw)
                row = payload.get("data", {}).get("k", {})
                symbol = row.get("s")
                if symbol not in missing or symbol in snapshots:
                    continue
                try:
                    snapshots[symbol] = {
                        "open": float(row["o"]), "close": float(row["c"]),
                        "high": float(row["h"]), "low": float(row["l"]),
                        "volume": float(row["v"]), "is_closed": bool(row["x"]),
                        "candle_open_time": int(row["t"]),
                        "candle_close_time": int(row["T"]),
                        "data_source": "USD-M Futures combined kline WebSocket",
                    }
                    meta["websocket_received"] += 1
                except (KeyError, TypeError, ValueError):
                    continue
        except Exception as exc:
            meta["websocket_error"] = f"{type(exc).__name__}: {exc}"
        finally:
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass

        # Some network paths accept combined-stream connections but never deliver
        # frames. Retry missing symbols over independent stream connections in parallel.
        still_missing = [symbol for symbol in missing if symbol not in snapshots]
        if still_missing:
            with ThreadPoolExecutor(max_workers=min(8, len(still_missing))) as pool:
                jobs = {
                    pool.submit(futures_ws_single_kline, symbol): symbol
                    for symbol in still_missing
                }
                for job in as_completed(jobs):
                    symbol = jobs[job]
                    try:
                        snapshot, error = job.result()
                    except Exception as exc:
                        snapshot, error = None, f"{type(exc).__name__}: {exc}"
                    if snapshot:
                        snapshots[symbol] = snapshot
                        meta["single_stream_fallback_received"] += 1
                    elif error:
                        meta["single_stream_fallback_errors"][symbol] = error

        meta["websocket_received"] += meta["single_stream_fallback_received"]
        if meta["websocket_received"] == 0 and not meta["websocket_error"]:
            meta["websocket_error"] = (
                "Connected to combined stream but received no usable kline frames; "
                "single-symbol fallbacks also returned no candles"
            )

    return (snapshots, meta) if include_diagnostics else snapshots


def calculate_signal_score(direction, rsi, volume_ratio, ema_distance_pct, candle, funding_pct):
    """Score technical confluence; this is not a statistical win probability."""
    score = 25  # Full EMA trend alignment is a prerequisite for a setup.
    score += 15  # MACD direction is also a prerequisite.

    ideal_rsi = 57.5 if direction == "LONG" else 42.5
    rsi_distance = abs(rsi - ideal_rsi)
    score += max(4, round(10 * (1 - min(rsi_distance / 10, 1))))

    if volume_ratio >= 2.0:
        score += 15
    elif volume_ratio >= 1.5:
        score += 13
    elif volume_ratio >= 1.0:
        score += 11
    elif volume_ratio >= 0.8:
        score += 8
    else:
        score += 6

    if ema_distance_pct <= 0.5:
        score += 10
    elif ema_distance_pct <= 1.0:
        score += 8
    else:
        score += 6

    candle_range = max(candle["high"] - candle["low"], 0)
    body_ratio = (
        abs(candle["close"] - candle["open"]) / candle_range
        if candle_range else 0
    )
    if body_ratio >= 0.7:
        score += 10
    elif body_ratio >= 0.5:
        score += 8
    elif body_ratio >= 0.3:
        score += 6
    else:
        score += 4

    if funding_pct is None:
        score += 2  # Missing funding data is neutral, not a positive confirmation.
    elif direction == "LONG":
        score += 5 if funding_pct <= 0.02 else 3
    else:
        score += 5 if funding_pct >= -0.02 else 3

    score = round(score / 90 * 100)
    if score >= 80:
        label = "Висока узгодженість"
    elif score >= 65:
        label = "Хороша узгодженість"
    else:
        label = "Помірна узгодженість"
    return score, label


def historical_edge_adjustment(journal, direction, symbol):
    """Conservative 4h outcome adjustment; no learning claim before a useful sample."""
    signals = journal.get("signals", []) if isinstance(journal, dict) else []
    outcomes = []
    for item in signals:
        if item.get("direction") != direction:
            continue
        result = item.get("evaluations", {}).get("4h", {}).get("result")
        if result in ("TP1", "TP2"):
            outcomes.append(1)
        elif result == "SL":
            outcomes.append(0)

    symbol_outcomes = []
    for item in signals:
        if item.get("symbol") != symbol or item.get("direction") != direction:
            continue
        result = item.get("evaluations", {}).get("4h", {}).get("result")
        if result in ("TP1", "TP2"):
            symbol_outcomes.append(1)
        elif result == "SL":
            symbol_outcomes.append(0)

    # Use symbol-specific history only when it has enough observations;
    # otherwise use the broader direction sample. OPEN/unresolved outcomes are excluded.
    sample = symbol_outcomes if len(symbol_outcomes) >= 8 else outcomes
    if len(sample) < 10:
        return 0, {"sample": len(sample), "source": "insufficient_history", "win_rate_pct": None}

    # Bayesian shrinkage toward 50% avoids overreacting to small samples.
    wins = sum(sample)
    smoothed_rate = (wins + 6) / (len(sample) + 12)
    adjustment = round(max(-8, min(8, (smoothed_rate - 0.5) * 32)))
    return adjustment, {
        "sample": len(sample),
        "source": "symbol_direction" if sample is symbol_outcomes else "market_direction",
        "win_rate_pct": round(wins / len(sample) * 100, 1),
    }


def learned_factor_feedback(journal, direction, current_adjustments):
    """Use sufficiently large resolved samples to nudge factors, not fit a black box."""
    signals = journal.get("signals", []) if isinstance(journal, dict) else []
    feedback = {}
    for factor in ("4h_confluence", "btc_regime", "market_breadth",
                   "open_interest", "funding_positioning"):
        positive, negative = [], []
        for item in signals:
            if item.get("direction") != direction:
                continue
            outcome = item.get("evaluations", {}).get("4h", {}).get("result")
            if outcome not in ("TP1", "TP2", "SL"):
                continue
            value = item.get("adaptive_score_adjustments", {}).get(factor, 0)
            if value > 0:
                positive.append(1 if outcome in ("TP1", "TP2") else 0)
            elif value < 0:
                negative.append(1 if outcome in ("TP1", "TP2") else 0)
        current = current_adjustments.get(factor, 0)
        learned = 0
        if current and len(positive) >= 8 and len(negative) >= 8:
            positive_rate = sum(positive) / len(positive)
            negative_rate = sum(negative) / len(negative)
            if abs(positive_rate - negative_rate) >= 0.10:
                better_sign = 1 if positive_rate > negative_rate else -1
                learned = 2 if (1 if current > 0 else -1) == better_sign else -2
        feedback[factor] = learned
    return feedback


def adaptive_signal_rating(base_score, direction, symbol, ind, metric, futures_market, journal):
    """Blend technical, market-regime, positioning and proven historical evidence."""
    adjustments = {}
    mtf = ind.get("multi_timeframe", {}).get("4h", {})
    trend_4h = mtf.get("trend", "unavailable")
    aligned_4h = trend_4h == ("bullish" if direction == "LONG" else "bearish")
    opposed_4h = trend_4h == ("bearish" if direction == "LONG" else "bullish")
    adjustments["4h_confluence"] = 7 if aligned_4h else (-5 if opposed_4h else 0)

    indicators = futures_market.get("technical_indicators", [])
    btc = next((x for x in indicators if x.get("symbol") == "BTCUSDT"), None)
    btc_adjustment = 0
    if btc:
        btc_1h = btc.get("trend", "")
        btc_4h = btc.get("multi_timeframe", {}).get("4h", {}).get("trend", "")
        bullish_btc = btc_1h == "strong bullish" and btc_4h == "bullish"
        bearish_btc = btc_1h == "strong bearish" and btc_4h == "bearish"
        if direction == "LONG":
            btc_adjustment = 5 if bullish_btc else (-7 if bearish_btc else 0)
        else:
            btc_adjustment = 5 if bearish_btc else (-7 if bullish_btc else 0)
    adjustments["btc_regime"] = btc_adjustment

    total = int(futures_market.get("advancers", 0)) + int(futures_market.get("decliners", 0))
    breadth = int(futures_market.get("advancers", 0)) / total if total else 0.5
    if direction == "LONG":
        breadth_adjustment = 4 if breadth >= 0.60 else (-4 if breadth <= 0.40 else 0)
    else:
        breadth_adjustment = 4 if breadth <= 0.40 else (-4 if breadth >= 0.60 else 0)
    adjustments["market_breadth"] = breadth_adjustment

    oi = metric.get("open_interest_change_24h_pct")
    price_change = None
    for ticker in futures_market.get("all_pairs", []):
        if ticker.get("symbol") == symbol:
            price_change = float(ticker.get("change_pct", 0) or 0)
            break
    oi_adjustment = 0
    if oi is not None and price_change is not None:
        oi = float(oi)
        if abs(oi) >= 2 and abs(price_change) >= 0.5:
            if (oi > 0 and price_change > 0 and direction == "LONG") or (
                oi > 0 and price_change < 0 and direction == "SHORT"
            ):
                oi_adjustment = 5
            elif (oi > 0 and price_change < 0 and direction == "LONG") or (
                oi > 0 and price_change > 0 and direction == "SHORT"
            ):
                oi_adjustment = -4
    adjustments["open_interest"] = oi_adjustment

    funding = metric.get("funding_rate_pct")
    funding_adjustment = 0
    if funding is not None:
        funding = float(funding)
        if direction == "LONG" and funding >= 0.02:
            funding_adjustment = -3
        elif direction == "SHORT" and funding <= -0.02:
            funding_adjustment = -3
        elif direction == "LONG" and funding < 0:
            funding_adjustment = 2
        elif direction == "SHORT" and funding > 0:
            funding_adjustment = 2
    adjustments["funding_positioning"] = funding_adjustment

    learned = learned_factor_feedback(journal, direction, adjustments)
    adjustments["learned_factor_feedback"] = sum(learned.values())
    history_adjustment, history = historical_edge_adjustment(journal, direction, symbol)
    adjustments["historical_edge"] = history_adjustment

    score = max(0, min(100, int(base_score) + sum(adjustments.values())))
    if score >= 82:
        label = "Дуже сильна узгодженість"
    elif score >= 72:
        label = "Висока узгодженість"
    elif score >= 60:
        label = "Помірна узгодженість"
    else:
        label = "Слабка узгодженість"
    return score, label, adjustments, history


def build_entry_setups(futures_market, journal=None):
    """Create conservative setups; an unfinished 15m candle is WATCH, never an entry."""
    coins = {item["symbol"]: item for item in futures_market.get("all_pairs", [])}
    indicators = {item["symbol"]: item for item in futures_market.get("technical_indicators", [])}
    diagnostics = {
        "indicators_total": len(indicators), "missing_price_or_ema": 0,
        "trend_or_rsi_or_macd_rejected": 0, "volume_rejected": 0,
        "ema_distance_rejected": 0, "aligned_candidates": 0,
        "missing_15m_snapshot": 0, "15m_direction_rejected": 0,
        "funding_rejected": 0, "invalid_stop_or_direction": 0,
        "risk_outside_range": 0, "confirmed": 0, "watch": 0,
    }
    symbols = []
    for symbol, ind in indicators.items():
        price = float(coins.get(symbol, {}).get("last_price") or ind.get("close", 0))
        e20, e50, e200 = ind.get("ema_20"), ind.get("ema_50"), ind.get("ema_200")
        rsi, volume, macd = ind.get("rsi_14", 50), ind.get("volume_vs_20h_avg", 0), ind.get("macd_histogram", 0)
        if not all((price, e20, e50, e200)):
            diagnostics["missing_price_or_ema"] += 1
            continue
        aligned = (
            (price > e20 > e50 > e200 and macd > 0 and 48 <= rsi <= 67)
            or (price < e20 < e50 < e200 and macd < 0 and 33 <= rsi <= 52)
        )
        if not aligned:
            diagnostics["trend_or_rsi_or_macd_rejected"] += 1
            continue
        if volume < 0.60:
            diagnostics["volume_rejected"] += 1
            continue
        if abs(price / e20 - 1) * 100 > 1.5:
            diagnostics["ema_distance_rejected"] += 1
            continue
        symbols.append(symbol)
    diagnostics["aligned_candidates"] = len(symbols)
    try:
        candles_15m, feed_diagnostics = futures_15m_snapshot(symbols, include_diagnostics=True)
        diagnostics["15m_feed"] = feed_diagnostics
    except Exception as exc:
        diagnostics["15m_feed_error"] = f"{type(exc).__name__}: {exc}"
        futures_market["entry_diagnostics"] = diagnostics
        futures_market["entry_setups_status"] = f"15m unavailable: {type(exc).__name__}: {exc}"
        futures_market["entry_setups"] = []
        return

    metrics = {item["symbol"]: item for item in futures_market.get("positioning_metrics", [])}
    setups = []
    for symbol in symbols:
        ind = indicators[symbol]
        ticker = coins.get(symbol, {})
        candle = candles_15m.get(symbol)
        if not candle:
            diagnostics["missing_15m_snapshot"] += 1
            continue

        price = ticker.get("last_price") or candle["close"]
        ema20, ema50, ema200 = ind["ema_20"], ind["ema_50"], ind["ema_200"]
        rsi, vol = ind["rsi_14"], ind["volume_vs_20h_avg"]
        macd = ind["macd_histogram"]
        if not ema20 or not price:
            diagnostics["missing_price_or_ema"] += 1
            continue
        if vol < 0.60:
            diagnostics["volume_rejected"] += 1
            continue
        distance_to_ema20_pct = abs(price / ema20 - 1) * 100
        if distance_to_ema20_pct > 1.5:
            diagnostics["ema_distance_rejected"] += 1
            continue

        direction = None
        reasons = []
        if price > ema20 > ema50 > ema200 and macd > 0 and 48 <= rsi <= 67:
            if candle["close"] > candle["open"]:
                direction = "LONG"
                reasons = [
                    "1h price/EMA structure bullish",
                    "1h MACD positive; RSI is not overheated",
                    "15m candle currently moving upward",
                ]
        elif price < ema20 < ema50 < ema200 and macd < 0 and 33 <= rsi <= 52:
            if candle["close"] < candle["open"]:
                direction = "SHORT"
                reasons = [
                    "1h price/EMA structure bearish",
                    "1h MACD negative; RSI is not deeply oversold",
                    "15m candle currently moving downward",
                ]
        if not direction:
            diagnostics["15m_direction_rejected"] += 1
            continue

        metric = metrics.get(symbol, {})
        funding = metric.get("funding_rate_pct")
        if direction == "LONG" and funding is not None and funding >= 0.05:
            diagnostics["funding_rejected"] += 1
            continue
        if direction == "SHORT" and funding is not None and funding <= -0.05:
            diagnostics["funding_rejected"] += 1
            continue

        entry, stop = price, ema50
        if direction == "LONG" and stop < entry:
            risk = entry - stop
            tp1, tp2 = entry + risk, entry + 2 * risk
        elif direction == "SHORT" and stop > entry:
            risk = stop - entry
            tp1, tp2 = entry - risk, entry - 2 * risk
        else:
            diagnostics["invalid_stop_or_direction"] += 1
            continue
        risk_pct = risk / entry * 100 if entry else 999
        if not 0.25 <= risk_pct <= 4.0:
            diagnostics["risk_outside_range"] += 1
            continue

        confirmed = candle["is_closed"]
        diagnostics["confirmed" if confirmed else "watch"] += 1
        base_score, _ = calculate_signal_score(
            direction, rsi, vol, distance_to_ema20_pct, candle, funding
        )
        confidence_score, confidence_label, score_factors, history_evidence = adaptive_signal_rating(
            base_score, direction, symbol, ind, metric, futures_market, journal or {}
        )
        setups.append({
            "symbol": symbol,
            "confidence_score": confidence_score,
            "confidence_label": confidence_label,
            "base_technical_score": base_score,
            "adaptive_score_adjustments": score_factors,
            "historical_performance": history_evidence,
            "signal": direction if confirmed else "WATCH",
            "direction": direction,
            "status": (
                "15m candle closed — momentum confirmed by current rules"
                if confirmed else
                "15m candle is still forming — wait for its close"
            ),
            "price": round(price, 8),
            "entry_reference": round(entry, 8),
            "entry_zone_low": round(min(entry, ema20), 8),
            "entry_zone_high": round(max(entry, ema20), 8),
            "stop_loss": round(stop, 8),
            "take_profit_1": round(tp1, 8),
            "take_profit_2": round(tp2, 8),
            "risk_pct": round(risk_pct, 2),
            "risk_reward_tp1": "1:1",
            "risk_reward_tp2": "1:2",
            "distance_to_ema20_pct": round(distance_to_ema20_pct, 2),
            "rsi_1h": rsi,
            "volume_vs_20h_avg": vol,
            "funding_rate_pct": funding,
            "open_interest_change_24h_pct": metric.get("open_interest_change_24h_pct"),
            "reasons": reasons,
            "candle_15m_open_time": candle["candle_open_time"],
            "candle_15m_closed": confirmed,
        })

    futures_market["entry_setups"] = setups
    diagnostics["snapshots_received"] = len(candles_15m)
    diagnostics["closed_15m_candles_received"] = sum(1 for x in candles_15m.values() if x.get("is_closed"))
    diagnostics["unfinished_15m_candles_received"] = sum(1 for x in candles_15m.values() if not x.get("is_closed"))
    futures_market["entry_diagnostics"] = diagnostics
    futures_market["entry_setups_status"] = (
        "available" if setups else "No high-quality setup confirmed by current rules"
    )

    # Market-wide shortlist: rank liquid contracts by 1h/4h alignment,
    # momentum and volume. This is a watchlist, never an entry signal.
    opportunities = []
    for symbol, ind in indicators.items():
        mtf = ind.get("multi_timeframe", {}).get("4h", {})
        structure = ind.get("market_structure", {})
        price = float(coins.get(symbol, {}).get("last_price") or ind.get("close", 0))
        score = 0
        direction = "NEUTRAL"
        if ind.get("trend") == "strong bullish":
            score += 25
            direction = "LONG WATCH"
        elif ind.get("trend") == "strong bearish":
            score += 25
            direction = "SHORT WATCH"
        if mtf.get("trend") == "bullish" and direction == "LONG WATCH":
            score += 25
        elif mtf.get("trend") == "bearish" and direction == "SHORT WATCH":
            score += 25
        elif mtf.get("trend") in ("bullish", "bearish"):
            score += 8
        if ind.get("volume_vs_20h_avg", 0) >= 1.5:
            score += 15
        elif ind.get("volume_vs_20h_avg", 0) >= 1.0:
            score += 8
        if structure.get("breakout_24h") and direction == "LONG WATCH":
            score += 20
        if structure.get("breakdown_24h") and direction == "SHORT WATCH":
            score += 20
        if structure.get("retest_resistance") and direction == "LONG WATCH":
            score += 10
        if structure.get("retest_support") and direction == "SHORT WATCH":
            score += 10
        if ind.get("rsi_14", 50) >= 75 or ind.get("rsi_14", 50) <= 25:
            score -= 10
        if score:
            if direction in ("LONG WATCH", "SHORT WATCH"):
                adaptive_direction = "LONG" if direction == "LONG WATCH" else "SHORT"
                adaptive_score, adaptive_label, adaptive_factors, adaptive_history = adaptive_signal_rating(
                    score, adaptive_direction, symbol, ind, metrics.get(symbol, {}),
                    futures_market, journal or {}
                )
            else:
                adaptive_score = max(0, min(100, score))
                adaptive_label = "Змішаний напрямок"
                adaptive_factors = {}
                adaptive_history = {"sample": 0, "source": "not_directional", "win_rate_pct": None}
            opportunities.append({
                "symbol": symbol, "direction": direction,
                "score": adaptive_score,
                "score_label": adaptive_label,
                "adaptive_score_adjustments": adaptive_factors,
                "historical_performance": adaptive_history,
                "trend_1h": ind.get("trend"),
                "trend_4h": mtf.get("trend", "unavailable"),
                "rsi_1h": ind.get("rsi_14"),
                "volume_ratio": ind.get("volume_vs_20h_avg"),
                "breakout": structure.get("breakout_24h", False),
                "breakdown": structure.get("breakdown_24h", False),
                "price": round(price, 8),
            })
    futures_market["market_opportunities"] = sorted(
        opportunities, key=lambda x: x["score"], reverse=True
    )[:10]
    futures_market["market_opportunities_note"] = (
        "Technical watchlist ranking, not a confirmed trading signal or win probability."
    )

    # Independent multi-method engine. These are separate research signals;
    # they do not override the existing production entry filters.
    method_rows = []
    for symbol, ind in indicators.items():
        analysis = ind.get("strategy_analysis", {})
        if analysis.get("status") != "available" or not analysis.get("qualifies"):
            continue
        method_rows.append({
            "symbol": symbol,
            "direction": analysis.get("direction"),
            "score": analysis.get("score", 0),
            "independent_votes": analysis.get("independent_votes", 0),
            "long_votes": analysis.get("long_votes", 0),
            "short_votes": analysis.get("short_votes", 0),
            "conflicts": analysis.get("conflicts", []),
            "families": analysis.get("families", {}),
            "indicators": analysis.get("indicators", {}),
            "status": "METHODS_WATCH — окремий консенсус методик; потрібне підтвердження на молодшому ТФ",
        })
    futures_market["strategy_opportunities"] = sorted(
        method_rows, key=lambda x: (x["independent_votes"], x["score"]), reverse=True
    )[:15]
    futures_market["strategy_opportunities_note"] = (
        "Independent methodology confluence; not an execution trigger or win probability. "
        "Existing production setup filters remain unchanged."
    )


def futures_liquidation_stream(min_notional_usdt=100000, window_seconds=7):
    """Capture unusually large forced orders from Binance's public liquidation stream."""
    import websocket
    ws = websocket.create_connection(
        "wss://fstream.binance.com/market/ws/!forceOrder@arr",
        timeout=5,
        origin="https://www.binance.com",
    )
    events = {}
    deadline = time.time() + window_seconds
    try:
        while time.time() < deadline:
            try:
                payload = json.loads(ws.recv())
            except websocket.WebSocketTimeoutException:
                continue
            if isinstance(payload, dict) and "data" in payload:
                payload = payload["data"]
            rows = payload if isinstance(payload, list) else [payload]
            for row in rows:
                order = row.get("o", row) if isinstance(row, dict) else {}
                try:
                    symbol, side = order["s"], order["S"]
                    price = float(order.get("ap") or order.get("p") or 0)
                    notional = price * float(order.get("q") or 0)
                    if not symbol.endswith("USDT") or notional < min_notional_usdt:
                        continue
                    kind = "LONG_LIQUIDATION" if side == "SELL" else "SHORT_LIQUIDATION"
                    key = (symbol, kind)
                    item = events.setdefault(key, {
                        "symbol": symbol, "type": kind, "notional_usdt": 0.0,
                        "orders": 0, "last_price": price,
                    })
                    item["notional_usdt"] += notional
                    item["orders"] += 1
                    item["last_price"] = price
                except (KeyError, TypeError, ValueError):
                    continue
    finally:
        ws.close()
    result = sorted(events.values(), key=lambda x: x["notional_usdt"], reverse=True)[:20]
    for item in result:
        item["notional_usdt"] = round(item["notional_usdt"], 2)
        item["last_price"] = round(item["last_price"], 10)
    return result


def build_early_impulses(futures_market):
    """Rank early momentum candidates; these are WATCH items, never confirmed entries."""
    indicators = {x.get("symbol"): x for x in futures_market.get("technical_indicators", [])}
    metrics = {x.get("symbol"): x for x in futures_market.get("positioning_metrics", [])}
    candidates = []
    for ticker in futures_market.get("all_pairs", []):
        symbol = ticker.get("symbol")
        ind = indicators.get(symbol)
        if not ind or ind.get("indicator_age_minutes", 999) > 120:
            continue
        change = float(ticker.get("change_pct", 0) or 0)
        volume_24h = float(ticker.get("quote_volume_usdt", 0) or 0)
        volume_ratio = float(ind.get("volume_vs_20h_avg", 0) or 0)
        structure = ind.get("market_structure", {})
        metric = metrics.get(symbol, {})
        oi_change = metric.get("open_interest_change_24h_pct")
        direction = "LONG WATCH" if change > 0 else "SHORT WATCH" if change < 0 else "NEUTRAL"
        score, tags = 0, []
        if abs(change) >= 3:
            score += 20
            tags.append("24h рух")
        elif abs(change) >= 1.5:
            score += 10
            tags.append("рух набирає силу")
        if volume_ratio >= 2:
            score += 25
            tags.append("обсяг 2x+")
        elif volume_ratio >= 1.5:
            score += 15
            tags.append("обсяг вище норми")
        if direction == "LONG WATCH" and structure.get("breakout_24h"):
            score += 20
            tags.append("пробій діапазону")
        elif direction == "SHORT WATCH" and structure.get("breakdown_24h"):
            score += 20
            tags.append("пробій вниз")
        if oi_change is not None and abs(float(oi_change)) >= 5:
            if float(oi_change) * change > 0:
                score += 15
                tags.append("OI підтверджує напрямок")
            else:
                tags.append("OI розходиться з ціною")
        range_high = float(structure.get("range_high_24h", 0) or 0)
        range_low = float(structure.get("range_low_24h", 0) or 0)
        range_width_pct = ((range_high / range_low) - 1) * 100 if range_low > 0 else 999
        if range_width_pct <= 2.5 and volume_ratio >= 1.5 and abs(change) < 2.5:
            score += 15
            tags.append("стиснення діапазону на підвищеному обсязі — можливе накопичення")
        if oi_change is not None and float(oi_change) >= 2 and abs(change) < 2.5:
            score += 10
            tags.append("OI зростає при відносно стабільній ціні")
        if volume_24h < 250000:
            score -= 20
            tags.append("низька ліквідність")
        if score >= 85 and direction != "NEUTRAL":
            candidates.append({
                "symbol": symbol, "direction": direction,
                "score": max(0, min(100, score)),
                "change_24h_pct": round(change, 2),
                "volume_24h_usdt": round(volume_24h, 0),
                "volume_ratio_1h": round(volume_ratio, 2),
                "open_interest_change_24h_pct": oi_change,
                "tags": tags,
                "status": "WATCH — потрібне підтвердження на 15m; це не сигнал входу",
            })
    # Break equal-score ties by actual momentum/participation, not input
    # universe order (which is commonly alphabetical).
    futures_market["early_impulses"] = sorted(
        candidates,
        key=lambda x: (
            -x["score"],
            -x["volume_ratio_1h"],
            -abs(x["change_24h_pct"]),
            -x["volume_24h_usdt"],
            x["symbol"],
        ),
    )[:12]
    futures_market["early_impulses_note"] = (
        "Радар використовує лише пари з актуальними кешованими індикаторами; "
        "ранній імпульс не є підтвердженим сигналом."
    )


def build_manipulation_watch(futures_market):
    """Flag unusual price/volume structure for review; never assert manipulation."""
    indicators = {x.get("symbol"): x for x in futures_market.get("technical_indicators", [])}
    tickers = {x.get("symbol"): x for x in futures_market.get("all_pairs", [])}
    flags = []
    for symbol, ind in indicators.items():
        ticker = tickers.get(symbol, {})
        change = float(ticker.get("change_pct", 0) or 0)
        volume_ratio = float(ind.get("volume_vs_20h_avg", 0) or 0)
        candle = ind.get("last_candle", {})
        high, low = float(candle.get("high", 0) or 0), float(candle.get("low", 0) or 0)
        open_price, close = float(candle.get("open", 0) or 0), float(candle.get("close", 0) or 0)
        span = high - low
        if not span:
            continue
        upper_wick = high - max(open_price, close)
        lower_wick = min(open_price, close) - low
        wick_ratio = max(upper_wick, lower_wick) / span
        tags = []
        if volume_ratio >= 3:
            tags.append("аномальний обсяг 3x+")
        if abs(change) >= 5:
            tags.append("різкий рух 24h 5%+")
        if wick_ratio >= 0.60:
            tags.append("довга тінь свічки — можливе відхилення ціни")
        structure = ind.get("market_structure", {})
        range_high = float(structure.get("range_high_24h", 0) or 0)
        range_low = float(structure.get("range_low_24h", 0) or 0)
        if range_high and high > range_high and close <= range_high and wick_ratio >= 0.45:
            tags.append("можливий хибний пробій угору")
        if range_low and low < range_low and close >= range_low and wick_ratio >= 0.45:
            tags.append("можливий хибний пробій униз")
        if len(tags) >= 2:
            flags.append({
                "symbol": symbol, "severity": "HIGH" if len(tags) >= 3 else "WATCH",
                "volume_ratio": round(volume_ratio, 2),
                "wick_ratio": round(wick_ratio, 2),
                "change_24h_pct": round(change, 2),
                "tags": tags,
                "note": "Аномалія для перевірки, не доказ маніпуляції.",
            })
    futures_market["market_anomalies"] = sorted(
        flags, key=lambda x: (x["severity"] == "HIGH", len(x["tags"]), x["volume_ratio"]), reverse=True
    )[:12]
    futures_market["market_anomalies_note"] = (
        "Евристичні ознаки волатильності/ліквідності; це не підтвердження маніпуляції."
    )


def main():
    Path("reports").mkdir(exist_ok=True)
    cleanup_expired_reports()
    scan_state_path = Path("reports/scan_state.json")
    try:
        scan_state = json.loads(scan_state_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        scan_state = {}
    spot = spot_scan()
    # Spot is retained for supplementary cross-market research only; Futures is primary.
    spot["analysis_role"] = "supplementary_context_only"
    futures = futures_scan()
    # Futures derivatives context is collected before technical setup evaluation.
    add_futures_positioning(futures)
    add_order_flow(futures, max_symbols=8)
    add_long_short_ratios(futures, max_symbols=8)
    add_indicators(spot, "Spot", scan_state)
    add_indicators(futures, "USD-M Futures", scan_state)
    try:
        futures["large_liquidations"] = futures_liquidation_stream()
        futures["liquidations_status"] = "available"
    except Exception as exc:
        futures["large_liquidations"] = []
        futures["liquidations_status"] = f"unavailable: {type(exc).__name__}: {exc}"
    build_early_impulses(futures)
    build_manipulation_watch(spot)
    build_manipulation_watch(futures)
    try:
        journal = json.loads(Path("reports/signal_journal.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        journal = {"signals": []}
    build_entry_setups(futures, journal)
    macd_ema_rows = []
    for item in futures.get("technical_indicators", []):
        setup = item.get("macd_ema_setup", {})
        # A crossover is valid only for the next hourly bar; never show an old cached cross.
        if float(item.get("indicator_age_minutes", 999) or 999) > 65:
            continue
        if setup.get("status") == "WATCH":
            macd_ema_rows.append({
                "symbol": item["symbol"],
                "candle_open_time": item.get("candle_open_time"),
                "data_source": item.get("kline_data_source", "unknown"),
                **setup,
            })
    futures["macd_ema_setups"] = sorted(
        macd_ema_rows, key=lambda x: (x["volume_ratio"], x["direction"] == "LONG"), reverse=True
    )[:15]
    futures["macd_ema_setups_note"] = (
        "Експериментальна стратегія; лише закриті 1h свічки, не впливає на основні LONG/SHORT-фільтри."
    )
    macd_ema_v2_rows = []
    macd_ema_v2_status_counts = {}
    for item in futures.get("technical_indicators", []):
        if float(item.get("indicator_age_minutes", 999) or 999) > 65:
            continue
        setup = item.get("macd_ema_v2_setup", {})
        status = setup.get("status", "missing")
        macd_ema_v2_status_counts[status] = macd_ema_v2_status_counts.get(status, 0) + 1
        if status == "WATCH":
            macd_ema_v2_rows.append({
                "symbol": item["symbol"],
                "candle_open_time": item.get("candle_open_time"),
                "data_source": item.get("kline_data_source", "unknown"),
                **setup,
            })
    futures["macd_ema_v2_setups"] = sorted(
        macd_ema_v2_rows,
        key=lambda x: (x.get("volume_ratio", 0), x.get("direction") == "LONG"),
        reverse=True,
    )[:15]
    futures["macd_ema_v2_audit"] = {
        "evaluated": sum(macd_ema_v2_status_counts.values()),
        "status_counts": macd_ema_v2_status_counts,
        "mode": "isolated_watch_only",
    }
    futures["macd_ema_v2_setups_note"] = (
        "Окрема експериментальна версія: нативні закриті 4H/1D OKX свічки, "
        "фільтр EMA200/флету, MACD відносно ATR, відкат EMA21; TP1 не менше 2R. "
        "Не впливає на v1 або основні сигнали."
    )
    lsve_rows = []
    for item in futures.get("technical_indicators", []):
        setup = item.get("lsve_setup", {})
        if float(item.get("indicator_age_minutes", 999) or 999) > 65:
            continue
        if setup.get("status") == "WATCH":
            lsve_rows.append({
                "symbol": item["symbol"],
                "data_source": item.get("kline_data_source", "unknown"),
                **setup,
            })
    futures["lsve_setups"] = sorted(
        lsve_rows, key=lambda x: (x.get("score", 0), x.get("confirmation_count", 0)), reverse=True
    )[:15]
    futures["lsve_setups_note"] = (
        "Liquidity Sweep + Volatility Expansion: експериментальний WATCH; sweep/reclaim + обсяг + незалежні підтвердження."
    )
    ema_rsi_rows = []
    ema_rsi_status_counts = {}
    for item in futures.get("technical_indicators", []):
        if float(item.get("indicator_age_minutes", 999) or 999) > 65:
            continue
        setup = item.get("ema_rsi_setup", {})
        status = setup.get("status", "missing")
        ema_rsi_status_counts[status] = ema_rsi_status_counts.get(status, 0) + 1
        if status == "WATCH":
            ema_rsi_rows.append({
                "symbol": item["symbol"],
                "candle_open_time": item.get("candle_open_time"),
                "data_source": item.get("kline_data_source", "unknown"),
                **setup,
            })
    futures["ema_rsi_setups"] = sorted(
        ema_rsi_rows,
        key=lambda x: (x.get("direction") == "LONG", x.get("rsi14", 0)),
        reverse=True,
    )[:30]
    futures["ema_rsi_audit"] = {
        "evaluated": sum(ema_rsi_status_counts.values()),
        "status_counts": ema_rsi_status_counts,
        "mode": "isolated_watch_only",
        "timeframe": "1h",
        "universe_note": "Uses every fresh symbol in the persistent Futures indicator cache; the rotating deep-scan queue eventually covers the full active USDT Futures universe.",
    }
    futures["ema_rsi_setups_note"] = (
        "EMA ALIGNMENT + RSI RISING: separate LONG/SHORT WATCH experiment; closed 1H close above/below all EMA20/50/200 and RSI(14) rising/falling. BTC-follow metrics (72h correlation, beta and 0-3h lag) are diagnostic only; EMA stack order, 2/3-bar RSI persistence and volume are also diagnostics, not filters."
    )
    # Persist rotation cursors and the two-hour indicator cache for the next run.
    scan_state_path.write_text(
        json.dumps(scan_state, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8"
    )
    spot.pop("all_pairs", None)
    futures.pop("all_pairs", None)
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": (
            "Binance exchangeInfo active-universe metadata + Spot REST + USD-M Futures REST/WebSocket; "
            "Spot klines REST + USD-M Futures public daily data archives + public mark-price stream and OI endpoints"
        ),
        "primary_market": "USD-M Futures",
        "additional_analysis": {"spot": spot},
        "markets": [spot, futures],
        "note": (
            "The 24h market universe is sourced from Binance exchangeInfo and filtered by TRADING status, USDT quote asset, Spot permission, and USD-M contract type. Ticker coverage and missing symbols are audited separately; missing ticker rows are never silently treated as valid prices. Deep 1h/4h technical analysis rotates "
            "through a priority-ranked persistent queue in batches (up to 40 Spot "
            "and 30 Futures pairs per run). Priority uses 24h absolute movement and quote volume, "
            "while a saved queue/cursor guarantees eventual coverage of every eligible pair. "
            "Fresh indicators are cached across runs for up to 2 hours, so Futures setup screening "
            "uses the full fresh cached technical universe rather than only the current batch. "
            "Funding Rate is streamed live; Open Interest uses the latest available Binance public daily metrics archive snapshot and its approximate 24h change for up to 30 liquid Futures pairs. Large liquidations are sampled from Binance public force-order stream during each scan; the early-impulse radar ranks fresh cached technical candidates and never creates entry signals. 4h trend is aggregated from available closed 1h candles; support/resistance and breakout/retest checks use rolling hourly ranges. Entry scenarios use fresh cached 1h indicators plus current 15m Futures confirmation for every technically aligned candidate in the cached universe. Indicators older than 2 hours are excluded from setup screening. An unfinished 15m candle is WATCH only; adaptive confidence score blends 1h/4h confluence, BTC regime, market breadth, OI/funding positioning and (only after at least 10 resolved 4h outcomes) a shrinkage-adjusted historical edge; it is not a win probability. Historical scoring is neutral until enough journal data exists; levels are rule-based scenarios, not guaranteed trading signals."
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
            f"- Active USDT pairs (universe discovery): **{market['pairs_count']}**; ticker data: **{market.get('ticker_pairs_count', market['pairs_count'])}**",
            f"- Universe source: **{market.get('universe_audit', {}).get('universe_source_type', 'unknown')}**; metadata independently verified: **{market.get('universe_audit', {}).get('verified', False)}**",
            f"- Ticker coverage: **{market.get('universe_audit', {}).get('coverage_pct', 0)}%**; missing ticker rows: **{market.get('universe_audit', {}).get('missing_ticker_count', 0)}**",
            f"- Deep technical rotation: **{market.get('deep_scan', {}).get('batch_size', 0)} / {market.get('deep_scan', {}).get('total_pairs', market['pairs_count'])}** (batch {market.get('deep_scan', {}).get('batch_number', 0)}/{market.get('deep_scan', {}).get('batch_count', 0)})",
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
        if market.get("technical_indicators"):
            lines += ["", "### Smart Money / market structure — heuristic watch"]
            for item in market["technical_indicators"]:
                sm = item.get("smart_money", {})
                if sm.get("status") != "available":
                    continue
                event_labels = [
                    f"{event.get('type')} {event.get('direction', '')} @ {event.get('level')}"
                    for event in sm.get("events", [])
                ]
                zones = []
                ob = sm.get("order_block")
                fvg = sm.get("fair_value_gap")
                if ob:
                    zones.append(f"OB {ob['low']}–{ob['high']} ({ob['direction']})")
                if fvg:
                    zones.append(f"FVG {fvg['low']}–{fvg['high']} ({fvg['direction']})")
                if event_labels or zones:
                    lines.append(f"- **{item['symbol']}** — structure: {sm.get('structure', 'NEUTRAL')}; " +
                                 ("; ".join(event_labels + zones) if event_labels or zones else "no event"))
                if sm.get("liquidity_sweep"):
                    lines.append(f"  - Liquidity sweep: {sm['liquidity_sweep']['type']}.")
            lines.append("- Heuristic price-action zones only; not proof of institutional orders or standalone entries.")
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
            lines += ["", f"### Long / Short positioning ratios — {market.get('long_short_ratio_status', 'not run')}"]
            for ratio in market.get("long_short_ratio_metrics", []):
                parts = ["status: " + ratio.get("status", "unknown").upper()]
                labels = (
                    ("global_account_long_short_ratio", "Global account L/S"),
                    ("top_trader_account_long_short_ratio", "Top-trader account L/S"),
                    ("top_trader_position_long_short_ratio", "Top-trader position L/S"),
                    ("taker_buy_sell_volume_ratio", "Taker buy/sell volume"),
                )
                for key, label in labels:
                    if ratio.get(key) is not None:
                        change = ratio.get(key + "_change_1h_pct")
                        suffix = f" ({change:+.2f}% vs ~1h)" if change is not None else ""
                        parts.append(f"{label}: {ratio[key]:.4f}{suffix}")
                parts.append(f"data age: {ratio.get('age_minutes', 'n/a')} min")
                if parts:
                    lines.append(f"- **{ratio['symbol']}** — " + "; ".join(parts))
            if market.get("long_short_ratio_errors"):
                lines += ["", "Long/Short ratio notes:"] + [f"- {e}" for e in market["long_short_ratio_errors"]]
            lines.append("- Freshness threshold: 90 minutes. STALE values are historical context only and must not be interpreted as current positioning.")
            lines.append("- Account, top-trader position and taker-volume ratios are distinct; positioning context only, not a standalone signal.")
            lines += ["", f"### Order Flow snapshot — {market.get('order_flow_status', 'not run')}"]
            for flow in market.get("order_flow", []):
                lines.append(
                    f"- **{flow['symbol']}** — depth imbalance {flow['depth_imbalance']:+.3f}; "
                    f"spread {flow['spread_bps']} bps; taker delta (sample) "
                    f"{flow['taker_delta_usdt_sample']:+,.0f} USDT; "
                    f"aggressive buy share {flow['aggressive_buy_share']:.1%}; "
                    f"large buy/sell sample {flow['large_aggressive_buy_usdt_sample']:,.0f} / "
                    f"{flow['large_aggressive_sell_usdt_sample']:,.0f} USDT."
                )
                if flow.get("tags"):
                    lines.append("  - " + "; ".join(flow["tags"]))
            if market.get("order_flow_errors"):
                lines += ["", "Order Flow notes:"] + [f"- {e}" for e in market["order_flow_errors"]]
            if market.get("entry_diagnostics"):
                lines += ["", "### Entry filter diagnostics"]
                lines += [f"- {key}: {value}" for key, value in market["entry_diagnostics"].items()]
            lines += ["", f"### Entry setups — {market.get('entry_setups_status', 'not run')}"]
            for setup in market.get("entry_setups", []):
                lines.append(
                    f"- **{setup['symbol']} — {setup['signal']} ({setup['direction']})**: "
                    f"price {setup['price']}; entry zone {setup['entry_zone_low']}–{setup['entry_zone_high']}; "
                    f"SL {setup['stop_loss']}; TP1 {setup['take_profit_1']}; TP2 {setup['take_profit_2']}; "
                    f"risk {setup['risk_pct']}%; R:R {setup['risk_reward_tp1']} / {setup['risk_reward_tp2']}."
                )
                lines.append(f"  - {setup['status']}; RSI 1h {setup['rsi_1h']}; volume {setup['volume_vs_20h_avg']}x.")
                lines += [f"  - {reason}" for reason in setup["reasons"]]
            # Keep the experimental strategy visibly separate from production setups.
            macd_rows = market.get("macd_ema_setups", []) if market["market"] == "USD-M Futures" else []
            lines += [
                "",
                "### Experimental strategy: MACD + EMA Cross (WATCH only)",
                f"- Fresh candidates: **{len(macd_rows)}**. This section is observational and does not affect the main LONG/SHORT filters.",
                "- Rules: closed 1h candles; EMA 9/21 crossover; MACD 12/26/9 and volume confirmation.",
            ]
            if macd_rows:
                for item in macd_rows:
                    lines.append(
                        f"- **{item['symbol']} — {item['direction']}**: entry {item['entry']}; "
                        f"SL {item['stop_loss']}; TP1 {item['take_profit_1']}; "
                        f"TP2 {item['take_profit_2']}; risk {item.get('risk_pct', '—')}%; "
                        f"volume {item.get('volume_ratio', '—')}x."
                    )
            else:
                lines.append("- No fresh qualifying crossover candidates in this scan.")
            lines += [
                "- Candidates are WATCH observations, not confirmed trade signals.",
            ]
            macd_v2_rows = market.get("macd_ema_v2_setups", []) if market["market"] == "USD-M Futures" else []
            v2_audit = market.get("macd_ema_v2_audit", {})
            lines += [
                "",
                "### Experimental strategy: MACD + EMA v2 (WATCH only; separate from v1)",
                f"- Fresh v2 candidates: **{len(macd_v2_rows)}**; evaluated: {v2_audit.get('evaluated', 0)}.",
                "- Rules under validation: closed 1H trigger, native closed 4H/1D alignment, EMA200 slope/chop filter, MACD histogram/ATR and EMA21 pullback/reclaim.",
                "- TP1 is set at 2R and TP2 at 2.5R. This version has a separate candidate list and is not included in v1 outcome statistics.",
            ]
            if macd_v2_rows:
                for item in macd_v2_rows:
                    lines.append(
                        f"- **{item['symbol']} — {item['direction']}**: entry {item['entry']}; "
                        f"SL {item['stop_loss']}; TP1 {item['take_profit_1']} (2R); "
                        f"TP2 {item['take_profit_2']} (2.5R); volume {item.get('volume_ratio', '—')}x."
                    )
            else:
                lines.append(
                    f"- No qualifying v2 candidates. Filter statuses: {v2_audit.get('status_counts', {})}."
                )
        if market["market"] == "USD-M Futures":
            ema_rows = market.get("ema_rsi_setups", [])
            ema_audit = market.get("ema_rsi_audit", {})
            lines += [
                "",
                "### EMA ALIGNMENT + RSI RISING (LONG/SHORT WATCH; isolated experiment)",
                f"- Fresh candidates: **{len(ema_rows)}**; evaluated fresh symbols: **{ema_audit.get('evaluated', 0)}**.",
                "- LONG: closed 1H close above EMA20/50/200 and RSI(14) rising. SHORT: close below all three EMAs and RSI(14) falling.",
                "- EMA stack order, 2/3-bar RSI persistence and volume are diagnostics only; they do not block the initial candidate.",
                "- Stop model: 10-candle swing +/- 0.1 ATR; fallback 1.5 ATR. Targets: 1.5R / 2.5R. WATCH only.",
            ]
            if ema_rows:
                for item in ema_rows:
                    diag = item.get("diagnostics", {})
                    lines.append(
                        f"- **{item['symbol']} — {item['direction']}**: entry {item['entry']}; "
                        f"SL {item['stop_loss']}; TP1 {item['take_profit_1']}; "
                        f"TP2 {item['take_profit_2']}; RSI {item.get('rsi14', '—')} "
                        f"(previous {item.get('rsi_previous', '—')}); "
                        f"EMA stack aligned: {diag.get('ema_stack_aligned', False)}."
                    )
            else:
                lines.append(f"- No fresh qualifying candidates. Filter statuses: {ema_audit.get('status_counts', {})}.")
            lines.append("- Separate LONG/SHORT outcome journal; no influence on main signals, MACD+EMA v1/v2 or LSVE.")
        lines += [""]
    lines += ["---", report["note"], ""]
    Path("reports/latest.md").write_text("\n".join(lines), encoding="utf-8")
    print("Market snapshot and technical indicators generated successfully.")


if __name__ == "__main__":
    main()