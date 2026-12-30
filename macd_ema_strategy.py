"""Experimental MACD + EMA crossover setups; isolated from production signals."""
import time


def _ema(values, period):
    if len(values) < period:
        return []
    alpha = 2.0 / (period + 1)
    current = sum(values[:period]) / period
    result = [None] * (period - 1) + [current]
    for value in values[period:]:
        current = value * alpha + current * (1 - alpha)
        result.append(current)
    return result


def analyze_macd_ema(rows, min_volume_ratio=1.10):
    """Closed 1h EMA9/21 + MACD cross, filtered by the EMA50/200 trend."""
    now_ms = int(time.time() * 1000)
    candles = []
    for row in rows or []:
        try:
            if len(row) < 6:
                continue
            close_time = int(row[6]) if len(row) > 6 and str(row[6]).isdigit() else int(row[0]) + 3_599_999
            if close_time >= now_ms:
                continue
            candles.append({
                "open": float(row[1]), "high": float(row[2]),
                "low": float(row[3]), "close": float(row[4]),
                "volume": (float(row[7]) if len(row) > 7 and float(row[7] or 0) > 0 else float(row[5])),
            })
        except (TypeError, ValueError, IndexError):
            continue
    # EMA200 needs at least 200 fully closed 1h candles; fail closed otherwise.
    if len(candles) < 200:
        return {"status": "insufficient_history", "timeframe": "1h",
                "candles": len(candles), "required_candles": 200}
    closes = [x["close"] for x in candles]
    highs = [x["high"] for x in candles]
    lows = [x["low"] for x in candles]
    volumes = [x["volume"] for x in candles]
    ema9, ema21 = _ema(closes, 9), _ema(closes, 21)
    ema50, ema200 = _ema(closes, 50), _ema(closes, 200)
    macd_fast = _ema(closes, 12)
    macd_slow = _ema(closes, 26)
    macd_line = [a - b for a, b in zip(macd_fast, macd_slow)
                 if a is not None and b is not None]
    signal_line = _ema(macd_line, 9)
    hist = [a - b if a is not None and b is not None else None
            for a, b in zip(macd_line, signal_line)]
    avg_volume = sum(volumes[-21:-1]) / 20 if sum(volumes[-21:-1]) else 0
    volume_ratio = volumes[-1] / avg_volume if avg_volume else 0
    true_ranges = []
    for i in range(1, len(candles)):
        true_ranges.append(max(highs[i] - lows[i],
                               abs(highs[i] - closes[i-1]),
                               abs(lows[i] - closes[i-1])))
    atr = sum(true_ranges[-14:]) / min(14, len(true_ranges))
    direction = None
    if ema9[-2] <= ema21[-2] and ema9[-1] > ema21[-1]:
        if hist[-1] is not None and hist[-1] > 0 and hist[-1] > hist[-2]:
            direction = "LONG"
    elif ema9[-2] >= ema21[-2] and ema9[-1] < ema21[-1]:
        if hist[-1] is not None and hist[-1] < 0 and hist[-1] < hist[-2]:
            direction = "SHORT"
    trend = ("BULLISH" if closes[-1] > ema200[-1] and ema50[-1] > ema200[-1]
             else "BEARISH" if closes[-1] < ema200[-1] and ema50[-1] < ema200[-1]
             else "NEUTRAL")
    trend_fields = {
        "trend": trend, "trend_ema50": round(ema50[-1], 10),
        "trend_ema200": round(ema200[-1], 10),
    }
    if not direction:
        return {
            "status": "no_fresh_cross", "timeframe": "1h", "candles": len(candles),
            "ema9": round(ema9[-1], 8), "ema21": round(ema21[-1], 8),
            "macd_histogram": round(hist[-1], 8) if hist[-1] is not None else None,
            "volume_ratio": round(volume_ratio, 2), **trend_fields,
        }
    if (direction == "LONG" and trend != "BULLISH") or (direction == "SHORT" and trend != "BEARISH"):
        return {
            "status": "rejected_trend_filter", "timeframe": "1h",
            "direction": direction, "volume_ratio": round(volume_ratio, 2),
            "trend_required": "BULLISH" if direction == "LONG" else "BEARISH",
            **trend_fields,
        }
    if volume_ratio < min_volume_ratio or atr <= 0:
        return {
            "status": "rejected_volume_or_atr", "timeframe": "1h",
            "direction": direction, "volume_ratio": round(volume_ratio, 2),
            "required_volume_ratio": min_volume_ratio, **trend_fields,
        }
    entry = closes[-1]
    swing_low, swing_high = min(lows[-10:]), max(highs[-10:])
    if direction == "LONG":
        structural_risk = entry - (swing_low - 0.1 * atr)
    else:
        structural_risk = (swing_high + 0.1 * atr) - entry
    risk = structural_risk if 0.8 * atr <= structural_risk <= 2.5 * atr else 1.5 * atr
    stop = entry - risk if direction == "LONG" else entry + risk
    tp1 = entry + 1.5 * risk if direction == "LONG" else entry - 1.5 * risk
    tp2 = entry + 2.5 * risk if direction == "LONG" else entry - 2.5 * risk
    return {
        "status": "WATCH", "timeframe": "1h", "direction": direction,
        "entry": round(entry, 10), "stop_loss": round(stop, 10),
        "take_profit_1": round(tp1, 10), "take_profit_2": round(tp2, 10),
        "risk_pct": round(risk / entry * 100, 3) if entry else None,
        "risk_reward_tp1": "1:1.5", "risk_reward_tp2": "1:2.5",
        "ema9": round(ema9[-1], 10), "ema21": round(ema21[-1], 10),
        "macd_histogram": round(hist[-1], 10), "atr": round(atr, 10),
        "volume_ratio": round(volume_ratio, 2), **trend_fields,
        "signal_candle_close": round(closes[-1], 10),
        "note": "Experimental WATCH only; closed 1h EMA9/21 cross + rising MACD histogram, EMA50/200 trend alignment and volume confirmation.",
    }
