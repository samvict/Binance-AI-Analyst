"""Conservative Smart Money / market-structure diagnostics from closed OHLCV candles.

BOS/CHoCH, order blocks, fair-value gaps and liquidity sweeps are heuristic
descriptions of price action, not evidence of institutional orders.
"""
import time


def _closed_candles(rows):
    now_ms = int(time.time() * 1000)
    out = []
    for row in rows or []:
        try:
            ts = int(row[0])
            close_time = int(row[6]) if len(row) > 6 and str(row[6]).isdigit() else ts + 3600000 - 1
            if close_time >= now_ms:
                continue
            out.append({
                "open": float(row[1]), "high": float(row[2]),
                "low": float(row[3]), "close": float(row[4]),
                "volume": float(row[5]),
            })
        except (ValueError, TypeError, IndexError):
            continue
    return out


def _pivots(candles, left=2, right=2):
    highs, lows = [], []
    for i in range(left, len(candles) - right):
        window = candles[i-left:i+right+1]
        high, low = candles[i]["high"], candles[i]["low"]
        if high == max(x["high"] for x in window) and sum(x["high"] == high for x in window) == 1:
            highs.append((i, high))
        if low == min(x["low"] for x in window) and sum(x["low"] == low for x in window) == 1:
            lows.append((i, low))
    return highs, lows


def analyze_smart_money(rows, lookback=100):
    candles = _closed_candles(rows)[-max(lookback, 30):]
    if len(candles) < 30:
        return {"status": "insufficient_history", "candles": len(candles),
                "structure": "NEUTRAL", "events": [], "order_block": None, "fair_value_gap": None}

    highs, lows = _pivots(candles)
    if len(highs) < 2 or len(lows) < 2:
        return {"status": "insufficient_swings", "candles": len(candles),
                "structure": "NEUTRAL", "events": [], "order_block": None, "fair_value_gap": None}

    last = candles[-1]
    prior_highs, prior_lows = highs[:-1], lows[:-1]
    last_high_i, last_high = highs[-1]
    last_low_i, last_low = lows[-1]
    prev_high = prior_highs[-1][1]
    prev_low = prior_lows[-1][1]
    prior_bias = "BULLISH" if last_high > prev_high and last_low > prev_low else (
        "BEARISH" if last_high < prev_high and last_low < prev_low else "RANGE")

    events = []
    structure = "NEUTRAL"
    broken_level = None
    direction = None
    if last["close"] > last_high and last_high_i < len(candles) - 1:
        direction, broken_level = "BULLISH", last_high
    elif last["close"] < last_low and last_low_i < len(candles) - 1:
        direction, broken_level = "BEARISH", last_low

    order_block = None
    if direction:
        structure = "BOS"
        if (prior_bias == "BEARISH" and direction == "BULLISH") or (prior_bias == "BULLISH" and direction == "BEARISH"):
            structure = "CHoCH"
        events.append({"type": structure, "direction": direction, "level": round(broken_level, 8)})
        start = last_high_i if direction == "BULLISH" else last_low_i
        for i in range(len(candles) - 2, max(-1, start - 1), -1):
            c = candles[i]
            opposite = c["close"] < c["open"] if direction == "BULLISH" else c["close"] > c["open"]
            if opposite:
                order_block = {
                    "direction": direction, "low": round(c["low"], 8),
                    "high": round(c["high"], 8), "candle_index_from_end": i - (len(candles) - 1),
                }
                break

    # Three-candle imbalance (FVG); retain the most recent still-open zone.
    fvg = None
    for i in range(len(candles) - 1, 1, -1):
        first, third = candles[i-2], candles[i]
        if third["low"] > first["high"]:
            fvg = {"direction": "BULLISH", "low": round(first["high"], 8),
                   "high": round(third["low"], 8), "candle_index_from_end": i - (len(candles)-1)}
            break
        if third["high"] < first["low"]:
            fvg = {"direction": "BEARISH", "low": round(third["high"], 8),
                   "high": round(first["low"], 8), "candle_index_from_end": i - (len(candles)-1)}
            break

    sweep = None
    if last["high"] > last_high and last["close"] < last_high:
        sweep = {"type": "buy_side_liquidity_sweep", "level": round(last_high, 8)}
    elif last["low"] < last_low and last["close"] > last_low:
        sweep = {"type": "sell_side_liquidity_sweep", "level": round(last_low, 8)}
    if sweep:
        events.append(sweep)

    return {
        "status": "available", "candles": len(candles),
        "structure": structure, "prior_swing_bias": prior_bias,
        "last_swing_high": round(last_high, 8), "last_swing_low": round(last_low, 8),
        "events": events, "order_block": order_block, "fair_value_gap": fvg,
        "liquidity_sweep": sweep,
        "method_note": (
            "Swing-based price-action heuristics on closed candles. BOS/CHoCH use "
            "confirmed 2-left/2-right pivots; OB is the last opposite candle before "
            "a detected break; FVG is a three-candle gap. These do not identify "
            "institutional orders and are not entry signals."
        ),
    }
