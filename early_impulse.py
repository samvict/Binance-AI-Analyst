#!/usr/bin/env python3
"""Fresh 1m early-impulse radar. WATCH only; never creates trade entries."""
import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

REPORT = Path("reports/latest.json")
STATE = Path("reports/early_impulse_scan_state.json")
TIMEOUT = 12
SPOT_LIMIT = 30
FUTURES_LIMIT = 60
MIN_CANDLES = 22
MAX_CANDLE_AGE_SECONDS = 150


def _spot_klines(symbol):
    query = urllib.parse.urlencode({"symbol": symbol, "interval": "1m", "limit": 30})
    url = "https://data-api.binance.vision/api/v3/klines?" + query
    request = urllib.request.Request(url, headers={"User-Agent": "Binance-AI-Analyst/1.0"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        rows = json.loads(response.read().decode("utf-8"))
    now_ms = int(time.time() * 1000)
    result = []
    for row in rows:
        if len(row) < 7:
            continue
        close_ms = int(row[6])
        if close_ms >= now_ms:
            continue
        result.append({
            "open_time": int(row[0]), "close_time": close_ms,
            "open": float(row[1]), "high": float(row[2]),
            "low": float(row[3]), "close": float(row[4]),
            "volume": float(row[5]),
        })
    return result


def _bybit_klines(symbol):
    query = urllib.parse.urlencode({
        "category": "linear", "symbol": symbol, "interval": "1", "limit": 30
    })
    url = "https://api.bybit.com/v5/market/kline?" + query
    request = urllib.request.Request(url, headers={"User-Agent": "Binance-AI-Analyst/1.0"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if payload.get("retCode") != 0:
        raise RuntimeError("Bybit returned non-zero retCode")
    now_ms = int(time.time() * 1000)
    result = []
    for row in payload.get("result", {}).get("list", []):
        if len(row) < 6:
            continue
        open_ms = int(row[0])
        close_ms = open_ms + 60_000
        # Bybit returns the newest candle first; ignore the still-forming minute.
        if close_ms > now_ms:
            continue
        result.append({
            "open_time": open_ms, "close_time": close_ms,
            "open": float(row[1]), "high": float(row[2]),
            "low": float(row[3]), "close": float(row[4]),
            "volume": float(row[5]),
        })
    result.sort(key=lambda x: x["open_time"])
    return result


def _candidate_symbols(market, limit, state):
    by_symbol = {}
    # Include the complete active USDT universe; do not limit discovery to TOP lists.
    for item in market.get("all_pairs", []):
        symbol = str(item.get("symbol", "")).upper()
        if symbol.endswith("USDT"):
            by_symbol[symbol] = dict(item)
    # Merge richer ticker fields where available.
    for field in ("highest_volume", "gainers", "losers"):
        for item in market.get(field, []):
            symbol = str(item.get("symbol", "")).upper()
            if symbol.endswith("USDT"):
                by_symbol.setdefault(symbol, {}).update(item)
    for field in ("technical_indicators", "market_opportunities", "early_impulses"):
        for item in market.get(field, []):
            symbol = str(item.get("symbol", "")).upper()
            if symbol.endswith("USDT"):
                by_symbol.setdefault(symbol, {"symbol": symbol, "quote_volume_usdt": 0})
    rows = list(by_symbol.values())
    rows.sort(key=lambda x: (
        float(x.get("quote_volume_usdt", 0) or 0),
        abs(float(x.get("change_pct", 0) or 0)),
        str(x.get("symbol", "")),
    ), reverse=True)
    if not rows:
        return []
    cursors = state.setdefault("cursors", {})
    market_name = market.get("market", "")
    cursor = int(cursors.get(market_name, 0)) % len(rows)
    selected = (rows + rows)[cursor:cursor + min(limit, len(rows))]
    cursors[market_name] = (cursor + len(selected)) % len(rows)
    return selected


def _score_symbol(symbol, rows, market_name, quote_volume=0):
    if len(rows) < MIN_CANDLES:
        return None
    rows = sorted(rows, key=lambda x: x["open_time"])
    now_ms = int(time.time() * 1000)
    last = rows[-1]
    age = (now_ms - last["close_time"]) / 1000
    if age < 0 or age > MAX_CANDLE_AGE_SECONDS:
        return None
    prev = rows[-21:-1]
    if len(prev) < 20:
        return None
    avg_volume = sum(x["volume"] for x in prev) / len(prev)
    volume_ratio = last["volume"] / avg_volume if avg_volume > 0 else 0
    close = last["close"]
    if close <= 0:
        return None
    def pct_from(n):
        base = rows[-n]["open"]
        return (close / base - 1) * 100 if base > 0 else 0
    move_3m = pct_from(3)
    move_5m = pct_from(5)
    prior = rows[-16:-1]
    prior_high = max(x["high"] for x in prior)
    prior_low = min(x["low"] for x in prior)
    breakout_up = close > prior_high
    breakout_down = close < prior_low
    candle_range = max(last["high"] - last["low"], 1e-12)
    body_ratio = abs(last["close"] - last["open"]) / candle_range
    direction = "LONG" if move_3m > 0 else "SHORT" if move_3m < 0 else None
    if not direction:
        return None
    directional_5m = move_5m > 0 if direction == "LONG" else move_5m < 0
    directional_candle = last["close"] > last["open"] if direction == "LONG" else last["close"] < last["open"]
    breakout = breakout_up if direction == "LONG" else breakout_down
    score, tags = 0, []
    if volume_ratio >= 3:
        score += 25
        tags.append("сплеск обсягу 3x+")
    elif volume_ratio >= 2:
        score += 20
        tags.append("обсяг 2x+")
    elif volume_ratio >= 1.5:
        score += 12
        tags.append("обсяг вище середнього")
    if abs(move_3m) >= 0.30:
        score += 20
        tags.append("прискорення за 3 хв")
    elif abs(move_3m) >= 0.15:
        score += 12
        tags.append("рух за 3 хв")
    if abs(move_5m) >= 0.45 and directional_5m:
        score += 15
        tags.append("підтвердження за 5 хв")
    elif directional_5m:
        score += 7
        tags.append("напрямок 5 хв узгоджений")
    if breakout:
        score += 20
        tags.append("пробій локального діапазону 15 хв")
    if directional_candle and body_ratio >= 0.60:
        score += 10
        tags.append("сильна свічка")
    elif directional_candle and body_ratio >= 0.40:
        score += 5
        tags.append("свічка підтримує напрямок")
    if volume_ratio < 1.2 or abs(move_3m) < 0.08:
        score -= 10
    if score < 35:
        return None
    if score >= 75 and breakout:
        status = "IMPULSE_CONFIRMED"
        label = "ІМПУЛЬС ПІДТВЕРДЖУЄТЬСЯ"
    elif score >= 55:
        status = "IMPULSE_BUILDING"
        label = "ІМПУЛЬС ФОРМУЄТЬСЯ"
    else:
        status = "EARLY_WATCH"
        label = "РАННЄ СПОСТЕРЕЖЕННЯ"
    return {
        "symbol": symbol, "market": market_name, "direction": direction,
        "score": min(100, score), "status": status, "label": label,
        "price": round(close, 10), "move_3m_pct": round(move_3m, 4),
        "move_5m_pct": round(move_5m, 4), "volume_ratio_1m": round(volume_ratio, 2),
        "breakout_15m": bool(breakout), "body_ratio": round(body_ratio, 2),
        "candle_close_time": last["close_time"], "data_age_seconds": round(age, 1),
        "quote_volume_24h_usdt": round(float(quote_volume or 0), 0),
        "tags": tags,
        "note": "Раннє попередження за свіжими 1m свічками; не є сигналом входу.",
    }


def main():
    report = json.loads(REPORT.read_text(encoding="utf-8"))
    markets = report.get("markets", [])
    scan_state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "status": "partial",
        "method": "closed 1m OHLCV; 3m/5m momentum, 1m volume vs prior 20 candles, 15m range breakout",
        "freshness_limit_seconds": MAX_CANDLE_AGE_SECONDS,
        "markets": {},
    }
    for market in markets:
        name = market.get("market", "")
        if name not in ("Spot", "USD-M Futures"):
            continue
        limit = SPOT_LIMIT if name == "Spot" else FUTURES_LIMIT
        candidates = _candidate_symbols(market, limit, scan_state)
        quote_volumes = {x["symbol"]: x.get("quote_volume_usdt", 0) for x in candidates}
        candles_by_symbol = {}
        errors = []
        if name == "Spot":
            with ThreadPoolExecutor(max_workers=8) as pool:
                jobs = {pool.submit(_spot_klines, x["symbol"]): x["symbol"] for x in candidates}
                for job in as_completed(jobs):
                    symbol = jobs[job]
                    try:
                        candles_by_symbol[symbol] = job.result()
                    except Exception as exc:
                        errors.append(f"{symbol}: {type(exc).__name__}")
        else:
            # Bybit's public linear market is a cross-exchange early-warning proxy
            # for Binance USD-M symbols. Alerts retain this source label and are
            # never presented as Binance-native confirmation.
            with ThreadPoolExecutor(max_workers=8) as pool:
                jobs = {
                    pool.submit(_bybit_klines, x["symbol"]): x["symbol"]
                    for x in candidates
                }
                for job in as_completed(jobs):
                    symbol = jobs[job]
                    try:
                        candles_by_symbol[symbol] = job.result()
                    except Exception as exc:
                        if isinstance(exc, urllib.error.HTTPError):
                            try:
                                detail = exc.read(240).decode("utf-8", errors="replace").replace("\n", " ")
                            except Exception:
                                detail = ""
                            errors.append(f"{symbol}: HTTP {exc.code} {exc.reason}: {detail[:160]}")
                        elif isinstance(exc, urllib.error.URLError):
                            errors.append(f"{symbol}: URL error: {str(exc.reason)[:160]}")
                        else:
                            errors.append(f"{symbol}: {type(exc).__name__}: {str(exc)[:160]}")

        impulses = []
        for symbol, rows in candles_by_symbol.items():
            item = _score_symbol(symbol, rows, name, quote_volumes.get(symbol, 0))
            if item:
                impulses.append(item)
        impulses.sort(key=lambda x: (x["score"], x["volume_ratio_1m"]), reverse=True)
        fresh_count = sum(1 for rows in candles_by_symbol.values() if rows and
                          (int(time.time() * 1000) - rows[-1]["close_time"]) / 1000 <= MAX_CANDLE_AGE_SECONDS)
        result["markets"][name] = {
            "status": "available" if any(candles_by_symbol.values()) else "unavailable",
            "universe_candidates": len(candidates),
            "symbols_with_1m_data": sum(1 for rows in candles_by_symbol.values() if rows),
            "fresh_symbols": fresh_count,
            "signals_count": len(impulses),
            "data_source": "Binance Spot public klines" if name == "Spot" else "Bybit linear public 1m klines (cross-exchange proxy)",
            "candidates": impulses[:15],
            "errors": errors[:5],
        }
    available = [x for x in result["markets"].values() if x["status"] == "available"]
    result["status"] = "available" if available else "unavailable"
    report["early_impulse_radar"] = result
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(scan_state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "status": result["status"],
        "markets": {k: {a: v for a, v in x.items() if a != "candidates"}
                    for k, x in result["markets"].items()},
    }, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Radar failure must never interrupt the existing market scan or its signals.
        print(f"Early impulse radar unavailable: {type(exc).__name__}: {str(exc)[:240]}")
