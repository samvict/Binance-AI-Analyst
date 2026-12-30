#!/usr/bin/env python3
"""Fresh 1m early-impulse radar. WATCH only; never creates trade entries."""
import json
import math
import time
import threading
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
FUTURES_LIMIT = 300
MIN_CANDLES = 22
MAX_CANDLE_AGE_SECONDS = 150
FUTURES_PRIORITY_REPEAT = 40


class _RateLimiter:
    """Simple per-provider pacing to stay below public REST limits."""
    def __init__(self, interval_seconds=0.055):
        self.interval = interval_seconds
        self.lock = threading.Lock()
        self.next_allowed = 0.0

    def wait(self):
        with self.lock:
            now = time.monotonic()
            delay = max(0.0, self.next_allowed - now)
            self.next_allowed = max(now, self.next_allowed) + self.interval
        if delay:
            time.sleep(delay)


OKX_LIMITER = _RateLimiter()
BITGET_LIMITER = _RateLimiter()
GATE_LIMITER = _RateLimiter()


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


def _request_json(url):
    request = urllib.request.Request(url, headers={
        "User-Agent": "Binance-AI-Analyst/1.0",
        "Accept": "application/json",
        "Cache-Control": "no-cache",
    })
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        return json.loads(response.read().decode("utf-8"))


def _okx_klines(symbol):
    # OKX USDT-margined perpetual instrument: BASE-USDT-SWAP.
    base = symbol[:-4] if symbol.endswith("USDT") else symbol
    inst_id = f"{base}-USDT-SWAP"
    query = urllib.parse.urlencode({"instId": inst_id, "bar": "1m", "limit": 30})
    OKX_LIMITER.wait()
    payload = _request_json("https://www.okx.com/api/v5/market/candles?" + query)
    if payload.get("code") != "0":
        raise RuntimeError(f"OKX code={payload.get('code')}")
    now_ms = int(time.time() * 1000)
    result = []
    for row in payload.get("data", []):
        if len(row) < 9 or str(row[8]) != "1":
            continue
        open_ms = int(row[0])
        close_ms = open_ms + 60_000 - 1
        if close_ms >= now_ms:
            continue
        result.append({
            "open_time": open_ms, "close_time": close_ms,
            "open": float(row[1]), "high": float(row[2]),
            "low": float(row[3]), "close": float(row[4]),
            # Quote turnover is comparable within this instrument over time.
            "volume": float(row[7] or row[6] or row[5]),
        })
    result.sort(key=lambda x: x["open_time"])
    return result


def _bitget_klines(symbol):
    query = urllib.parse.urlencode({
        "category": "USDT-FUTURES", "symbol": symbol,
        "interval": "1m", "type": "market", "limit": 30,
    })
    BITGET_LIMITER.wait()
    payload = _request_json("https://api.bitget.com/api/v3/market/candles?" + query)
    if payload.get("code") != "00000":
        raise RuntimeError(f"Bitget code={payload.get('code')}")
    now_ms = int(time.time() * 1000)
    result = []
    for row in payload.get("data", []):
        if len(row) < 7:
            continue
        open_ms = int(row[0])
        close_ms = open_ms + 60_000 - 1
        if close_ms >= now_ms:
            continue
        result.append({
            "open_time": open_ms, "close_time": close_ms,
            "open": float(row[1]), "high": float(row[2]),
            "low": float(row[3]), "close": float(row[4]),
            "volume": float(row[6] or row[5]),
        })
    result.sort(key=lambda x: x["open_time"])
    return result

def _gate_klines(symbol):
    # Gate USDT perpetuals use BASE_USDT contract identifiers and second timestamps.
    base = symbol[:-4] if symbol.endswith("USDT") else symbol
    contract = f"{base}_USDT"
    query = urllib.parse.urlencode({
        "contract": contract, "interval": "1m", "limit": 30,
    })
    GATE_LIMITER.wait()
    payload = _request_json(
        "https://api.gateio.ws/api/v4/futures/usdt/candlesticks?" + query
    )
    if not isinstance(payload, list):
        raise ValueError("Gate returned a non-list candle payload")
    now_ms = int(time.time() * 1000)
    result = []
    for row in payload:
        if not isinstance(row, dict):
            continue
        open_ms = int(float(row.get("t", 0)) * 1000)
        close_ms = open_ms + 60_000 - 1
        if close_ms >= now_ms:
            continue
        volume = row.get("sum") or row.get("v")
        result.append({
            "open_time": open_ms, "close_time": close_ms,
            "open": float(row["o"]), "high": float(row["h"]),
            "low": float(row["l"]), "close": float(row["c"]),
            "volume": float(volume or 0),
        })
    result.sort(key=lambda x: x["open_time"])
    return result


def _merge_cross_exchange_scores(scored):
    """Require two agreeing venues; a 2-of-3 majority may outvote one dissenting feed."""
    if not scored:
        return None
    directions = {}
    for item in scored:
        directions.setdefault(item["direction"], []).append(item)
    direction, agreeing = max(directions.items(), key=lambda pair: len(pair[1]))
    if len(agreeing) >= 2:
        prices = [float(x["price"]) for x in agreeing]
        mean_price = sum(prices) / len(prices)
        divergence = (max(prices) - min(prices)) / mean_price * 100 if mean_price else 999
        if divergence > 0.8:
            return None
        item = dict(max(agreeing, key=lambda x: x["score"]))
        item["score"] = min(100, round(sum(x["score"] for x in agreeing) / len(agreeing) + 8))
        item["source_count"] = len(agreeing)
        names = {
            "OKX": "OKX USDT-SWAP",
            "Bitget": "Bitget USDT-FUTURES",
            "Gate": "Gate USDT perpetual",
        }
        providers = sorted(x["provider"] for x in agreeing)
        item["data_sources"] = [names.get(name, name) for name in providers]
        item["price_divergence_pct"] = round(divergence, 3)
        item["tags"] = list(dict.fromkeys(
            [tag for x in agreeing for tag in x.get("tags", [])]
            + [f"напрямок підтверджено {', '.join(providers)}"]
        ))
        if item["score"] >= 65 and all(x["score"] >= 55 for x in agreeing):
            item["status"] = "IMPULSE_CONFIRMED"
            item["label"] = f"{len(agreeing)} ДЖЕРЕЛА ПІДТВЕРДЖУЮТЬ ІМПУЛЬС — WATCH"
        else:
            item["status"] = "IMPULSE_BUILDING"
            item["label"] = f"{len(agreeing)} ДЖЕРЕЛА БАЧАТЬ РУХ — WATCH"
        item["note"] = (
            f"Крос-біржове підтвердження {', '.join(providers)}; "
            "це WATCH, не Binance-native сигнал і не точка входу."
        )
        return item
    if len(scored) > 1:
        return None
    item = dict(scored[0])
    item["score"] = min(item["score"], 65)
    item["status"] = "EARLY_WATCH"
    item["label"] = "ОДНЕ ДЖЕРЕЛО — WATCH, ПОТРІБНЕ ПІДТВЕРДЖЕННЯ"
    item["source_count"] = 1
    item["data_sources"] = [scored[0]["provider"]]
    item["note"] = (
        "Одне зовнішнє джерело; очікується незалежне підтвердження. "
        "Не є Binance-native сигналом або точкою входу."
    )
    return item


def _okx_positioning(symbol):
    base = symbol[:-4] if symbol.endswith("USDT") else symbol
    inst_id = f"{base}-USDT-SWAP"
    result = {}
    now_ms = int(time.time() * 1000)
    try:
        oi_query = urllib.parse.urlencode({"instId": inst_id, "period": "5m", "limit": 2})
        OKX_LIMITER.wait()
        oi_payload = _request_json(
            "https://www.okx.com/api/v5/rubik/stat/contracts/open-interest-history?" + oi_query
        )
        if oi_payload.get("code") != "0":
            raise RuntimeError(f"OKX OI code={oi_payload.get('code')}")
        oi_rows = []
        for row in oi_payload.get("data", []):
            if len(row) < 2:
                continue
            timestamp = int(row[0])
            value = float(row[3] if len(row) > 3 and row[3] else row[1])
            oi_rows.append((timestamp, value))
        oi_rows.sort()
        if len(oi_rows) >= 2 and oi_rows[-2][1] > 0:
            result["oi_change_5m_pct"] = round(
                (oi_rows[-1][1] / oi_rows[-2][1] - 1) * 100, 4
            )
            result["oi_age_seconds"] = round(max(0.0, (now_ms - oi_rows[-1][0]) / 1000), 1)
        elif oi_rows:
            result["oi_age_seconds"] = round((now_ms - oi_rows[-1][0]) / 1000, 1)
    except Exception as exc:
        result["oi_error"] = f"{type(exc).__name__}: {str(exc)[:100]}"

    try:
        funding_query = urllib.parse.urlencode({"instId": inst_id})
        OKX_LIMITER.wait()
        funding_payload = _request_json(
            "https://www.okx.com/api/v5/public/funding-rate?" + funding_query
        )
        if funding_payload.get("code") != "0" or not funding_payload.get("data"):
            raise RuntimeError(f"OKX funding code={funding_payload.get('code')}")
        funding_row = funding_payload["data"][0]
        funding_timestamp = int(funding_row.get("ts") or funding_row.get("fundingTime") or 0)
        funding_rate_pct = float(
            funding_row.get("fundingRate") or funding_row.get("settFundingRate") or 0
        ) * 100
        funding_time = int(funding_row.get("fundingTime") or 0)
        next_funding_time = int(funding_row.get("nextFundingTime") or 0)
        interval_hours = (
            (next_funding_time - funding_time) / 3_600_000
            if next_funding_time > funding_time else 8.0
        )
        result["funding_rate_pct"] = round(funding_rate_pct, 5)
        result["funding_interval_hours"] = round(interval_hours, 2)
        result["funding_rate_8h_pct"] = round(funding_rate_pct * 8 / interval_hours, 5)
        result["funding_age_seconds"] = (
            round(max(0.0, (now_ms - funding_timestamp) / 1000), 1) if funding_timestamp else None
        )
    except Exception as exc:
        result["funding_error"] = f"{type(exc).__name__}: {str(exc)[:100]}"
    return result


def _bitget_positioning(symbol):
    result = {}
    now_ms = int(time.time() * 1000)
    try:
        oi_query = urllib.parse.urlencode({
            "category": "USDT-FUTURES", "symbol": symbol, "period": "5m", "limit": 2,
        })
        BITGET_LIMITER.wait()
        oi_payload = _request_json(
            "https://api.bitget.com/api/v3/market/open-interest-history?" + oi_query
        )
        if oi_payload.get("code") != "00000":
            raise RuntimeError(f"Bitget OI code={oi_payload.get('code')}")
        oi_data = oi_payload.get("data", {})
        oi_rows = oi_data.get("list", []) if isinstance(oi_data, dict) else []
        parsed = []
        for row in oi_rows:
            timestamp = int(row.get("timestamp") or oi_data.get("ts") or 0)
            value = float(row.get("openInterestValue") or row.get("openInterest") or 0)
            if timestamp and value > 0:
                parsed.append((timestamp, value))
        parsed.sort()
        if len(parsed) >= 2 and parsed[-2][1] > 0:
            result["oi_change_5m_pct"] = round(
                (parsed[-1][1] / parsed[-2][1] - 1) * 100, 4
            )
            result["oi_age_seconds"] = round(max(0.0, (now_ms - parsed[-1][0]) / 1000), 1)
        elif parsed:
            result["oi_age_seconds"] = round((now_ms - parsed[-1][0]) / 1000, 1)
    except Exception as exc:
        result["oi_error"] = f"{type(exc).__name__}: {str(exc)[:100]}"

    try:
        funding_query = urllib.parse.urlencode({
            "category": "USDT-FUTURES", "symbol": symbol,
        })
        BITGET_LIMITER.wait()
        funding_payload = _request_json(
            "https://api.bitget.com/api/v3/market/current-fund-rate?" + funding_query
        )
        if funding_payload.get("code") != "00000" or not funding_payload.get("data"):
            raise RuntimeError(f"Bitget funding code={funding_payload.get('code')}")
        funding_row = funding_payload["data"][0]
        funding_timestamp = int(funding_payload.get("requestTime") or 0)
        funding_rate_pct = float(funding_row.get("fundingRate") or 0) * 100
        interval_hours = float(funding_row.get("fundingRateInterval") or 8)
        if interval_hours <= 0:
            interval_hours = 8.0
        result["funding_rate_pct"] = round(funding_rate_pct, 5)
        result["funding_interval_hours"] = round(interval_hours, 2)
        result["funding_rate_8h_pct"] = round(funding_rate_pct * 8 / interval_hours, 5)
        result["funding_age_seconds"] = (
            round((now_ms - funding_timestamp) / 1000, 1) if funding_timestamp else None
        )
    except Exception as exc:
        result["funding_error"] = f"{type(exc).__name__}: {str(exc)[:100]}"
    return result


def _enrich_futures_positioning(items):
    # Positioning calls are restricted to the strongest dual-source WATCH
    # candidates to conserve rate limits and keep the radar fast.
    targets = [item for item in items if item.get("source_count", 1) >= 2][:8]
    if not targets:
        return
    results = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = {}
        for item in targets:
            symbol = item["symbol"]
            jobs[pool.submit(_okx_positioning, symbol)] = (symbol, "OKX")
            jobs[pool.submit(_bitget_positioning, symbol)] = (symbol, "Bitget")
        for job in as_completed(jobs):
            symbol, provider = jobs[job]
            try:
                results.setdefault(symbol, {})[provider] = job.result()
            except Exception as exc:
                results.setdefault(symbol, {})[provider] = {
                    "error": f"{type(exc).__name__}: {str(exc)[:120]}"
                }

    for item in targets:
        feeds = results.get(item["symbol"], {})
        fresh_feeds = {}
        for provider, data in feeds.items():
            oi_age = data.get("oi_age_seconds")
            funding_age = data.get("funding_age_seconds")
            if oi_age is not None and oi_age > 600:
                data["oi_change_5m_pct"] = None
            if funding_age is not None and funding_age > 600:
                data["funding_rate_pct"] = None
                data["funding_rate_8h_pct"] = None
            fresh_feeds[provider] = data
        item["positioning"] = fresh_feeds

        oi_values = [
            data["oi_change_5m_pct"] for data in fresh_feeds.values()
            if data.get("oi_change_5m_pct") is not None
        ]
        funding_values = [
            data["funding_rate_8h_pct"] for data in fresh_feeds.values()
            if data.get("funding_rate_8h_pct") is not None
        ]
        if oi_values:
            item["oi_change_5m_avg_pct"] = round(sum(oi_values) / len(oi_values), 4)
            item["oi_source_count"] = len(oi_values)
        if len(oi_values) >= 2:
            if all(value >= 0.2 for value in oi_values):
                item["tags"].append("OI зростає на обох біржах")
            elif all(value <= -0.2 for value in oi_values):
                item["tags"].append("OI знижується на обох біржах")
            elif min(oi_values) < -0.2 and max(oi_values) > 0.2:
                item["tags"].append("OI розходиться між біржами")
        elif oi_values:
            item["tags"].append("OI доступний лише з одного джерела")

        if funding_values:
            funding_avg = sum(funding_values) / len(funding_values)
            item["funding_rate_8h_avg_pct"] = round(funding_avg, 5)
            item["funding_source_count"] = len(funding_values)
        if len(funding_values) >= 2:
            if max(funding_values) - min(funding_values) >= 0.03:
                item["tags"].append("Funding помітно розходиться між біржами")
            if item["direction"] == "LONG" and funding_avg >= 0.05:
                item["tags"].append("ризик перегрітого LONG: Funding позитивний")
            elif item["direction"] == "SHORT" and funding_avg <= -0.05:
                item["tags"].append("ризик перегрітого SHORT: Funding негативний")
            elif item["direction"] == "LONG" and funding_avg < 0:
                item["tags"].append("негативний Funding підтримує LONG-сценарій")
            elif item["direction"] == "SHORT" and funding_avg > 0:
                item["tags"].append("позитивний Funding підтримує SHORT-сценарій")
        item["tags"] = list(dict.fromkeys(item["tags"]))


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
    # The compact report may omit its full all_pairs payload. Rebuild the
    # active USDT universe from Binance exchangeInfo, falling back to the
    # live USD-M mark-price stream when exchangeInfo is region-blocked.
    expected_count = int(market.get("pairs_count", 0) or 0)
    has_full_universe = bool(market.get("all_pairs"))
    if not has_full_universe and (not by_symbol or (expected_count and len(by_symbol) < expected_count * 0.9)):
        try:
            from market_universe import load_market_metadata, active_usdt_symbols
            metadata, _source = load_market_metadata(market.get("market", ""))
            symbols = active_usdt_symbols(metadata, market.get("market", ""))
            for symbol in symbols:
                by_symbol.setdefault(symbol, {"symbol": symbol, "quote_volume_usdt": 0})
        except Exception as exc:
            state.setdefault("universe_errors", {})[market.get("market", "")] = (
                f"{type(exc).__name__}: {str(exc)[:160]}"
            )

    market_name = market.get("market", "")
    rows = list(by_symbol.values())
    state.setdefault("universe_sizes", {})[market_name] = len(rows)
    rows.sort(key=lambda x: (
        float(x.get("quote_volume_usdt", 0) or 0),
        abs(float(x.get("change_pct", 0) or 0)),
        str(x.get("symbol", "")),
    ), reverse=True)
    if not rows:
        return []
    cursors = state.setdefault("cursors", {})
    # Revisit the highest-priority Futures contracts every cycle, while
    # rotating through the rest of the full 930+ contract universe.
    repeat_count = min(
        FUTURES_PRIORITY_REPEAT if market_name == "USD-M Futures" else 10,
        len(rows), limit,
    )
    priority = rows[:repeat_count]
    rotating = rows[repeat_count:]
    rotation_limit = min(max(0, limit - repeat_count), len(rotating))
    if not rotating or rotation_limit <= 0:
        return priority
    cursor = int(cursors.get(market_name, 0)) % len(rotating)
    selected = (rotating + rotating)[cursor:cursor + rotation_limit]
    cursors[market_name] = (cursor + len(selected)) % len(rotating)
    return priority + selected


def _forecast_levels(rows, direction, entry):
    """Indicative WATCH levels from recent 1m ATR and local structure."""
    if len(rows) < 16 or entry <= 0:
        return None
    recent = rows[-15:]
    true_ranges = []
    previous_close = rows[-16]["close"]
    for candle in recent:
        true_ranges.append(max(candle["high"] - candle["low"],
                               abs(candle["high"] - previous_close),
                               abs(candle["low"] - previous_close)))
        previous_close = candle["close"]
    atr = sum(true_ranges) / len(true_ranges)
    if atr <= 0:
        return None
    swing_high = max(x["high"] for x in recent[:-1])
    swing_low = min(x["low"] for x in recent[:-1])
    if direction == "LONG":
        structural_stop = swing_low - 0.1 * atr
        structural_risk = entry - structural_stop
        # Prefer structure when reasonably close; otherwise use ATR fallback
        # so a wide consolidation does not hide all forecast levels.
        risk = structural_risk if 1.0 * atr <= structural_risk <= 2.5 * atr else 1.5 * atr
        stop = entry - risk
        tp1, tp2 = entry + 1.5 * risk, entry + 2.5 * risk
    else:
        structural_stop = swing_high + 0.1 * atr
        structural_risk = structural_stop - entry
        risk = structural_risk if 1.0 * atr <= structural_risk <= 2.5 * atr else 1.5 * atr
        stop = entry + risk
        tp1, tp2 = entry - 1.5 * risk, entry - 2.5 * risk
    return {"entry": round(entry, 10), "stop_loss": round(stop, 10),
            "take_profit_1": round(tp1, 10), "take_profit_2": round(tp2, 10),
            "risk_pct": round(risk / entry * 100, 3),
            "method": "1m ATR(15) + local 15m structure; TP 1.5R / 2.5R"}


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
        label = "СИЛЬНИЙ ІМПУЛЬС — WATCH"
    elif score >= 55:
        status = "IMPULSE_BUILDING"
        label = "ІМПУЛЬС ФОРМУЄТЬСЯ"
    else:
        status = "EARLY_WATCH"
        label = "РАННЄ СПОСТЕРЕЖЕННЯ"
    forecast = _forecast_levels(rows, direction, close)
    return {
        "symbol": symbol, "market": market_name, "direction": direction,
        "forecast_levels": forecast,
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
            # Binance Futures REST/WebSocket is region-blocked on this runner.
            # Use two independent USDT-perpetual venues as clearly labelled
            # cross-exchange WATCH feeds; never call them Binance-native data.
            candles_by_symbol = {}
            with ThreadPoolExecutor(max_workers=24) as pool:
                jobs = {}
                for index, item in enumerate(candidates):
                    symbol = item["symbol"]
                    jobs[pool.submit(_okx_klines, symbol)] = (symbol, "OKX")
                    jobs[pool.submit(_bitget_klines, symbol)] = (symbol, "Bitget")
                    # Gate is an independent third venue for the 40 priority contracts.
                    if index < FUTURES_PRIORITY_REPEAT:
                        jobs[pool.submit(_gate_klines, symbol)] = (symbol, "Gate")
                for job in as_completed(jobs):
                    symbol, provider = jobs[job]
                    try:
                        rows = job.result()
                        if rows:
                            candles_by_symbol.setdefault(symbol, {})[provider] = rows
                    except Exception as exc:
                        errors.append(
                            f"{symbol}/{provider}: {type(exc).__name__}: {str(exc)[:120]}"
                        )

        impulses = []
        if name == "Spot":
            for symbol, rows in candles_by_symbol.items():
                item = _score_symbol(symbol, rows, name, quote_volumes.get(symbol, 0))
                if item:
                    item["data_source"] = "Binance Spot public 1m klines"
                    item["source_count"] = 1
                    impulses.append(item)
        else:
            for symbol, provider_rows in candles_by_symbol.items():
                scored = []
                for provider, rows in provider_rows.items():
                    item = _score_symbol(symbol, rows, name, quote_volumes.get(symbol, 0))
                    if item:
                        item["provider"] = provider
                        scored.append(item)
                if not scored:
                    continue
                item = _merge_cross_exchange_scores(scored)
                if item is None:
                    continue
                item.pop("provider", None)
                impulses.append(item)
        impulses.sort(key=lambda x: (x["score"], x["volume_ratio_1m"]), reverse=True)
        if name == "USD-M Futures":
            _enrich_futures_positioning(impulses)
        if name == "Spot":
            symbols_with_data = sum(1 for rows in candles_by_symbol.values() if rows)
            fresh_count = sum(1 for rows in candles_by_symbol.values() if rows and
                              (int(time.time() * 1000) - rows[-1]["close_time"]) / 1000 <= MAX_CANDLE_AGE_SECONDS)
            data_source = "Binance Spot public klines"
        else:
            symbols_with_data = sum(1 for feeds in candles_by_symbol.values() if feeds)
            fresh_count = sum(
                1 for feeds in candles_by_symbol.values()
                if any(rows and (int(time.time() * 1000) - rows[-1]["close_time"]) / 1000 <= MAX_CANDLE_AGE_SECONDS
                       for rows in feeds.values())
            )
            data_source = "OKX + Bitget (all candidates), Gate (40 priority contracts); cross-exchange WATCH only"
        result["markets"][name] = {
            "status": "available" if fresh_count else ("stale" if symbols_with_data else "unavailable"),
            "universe_candidates": len(candidates),
            "universe_total": int(scan_state.get("universe_sizes", {}).get(name, len(candidates))),
            "symbols_with_1m_data": symbols_with_data,
            "fresh_symbols": fresh_count,
            "signals_count": sum(1 for item in impulses if item.get("score", 0) >= 85),
            "cross_confirmed_count": sum(1 for item in impulses if item.get("score", 0) >= 85 and item.get("source_count", 1) >= 2),
            "single_source_watch_count": sum(1 for item in impulses if item.get("score", 0) >= 85 and item.get("source_count", 1) == 1),
            "data_source": data_source,
            "source_coverage": {
                "OKX": sum(1 for feeds in candles_by_symbol.values() if "OKX" in feeds),
                "Bitget": sum(1 for feeds in candles_by_symbol.values() if "Bitget" in feeds),
                "Gate": sum(1 for feeds in candles_by_symbol.values() if "Gate" in feeds),
            } if name == "USD-M Futures" else {"Binance Spot": symbols_with_data},
            "candidates": [item for item in impulses if item.get("score", 0) >= 85][:15],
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
