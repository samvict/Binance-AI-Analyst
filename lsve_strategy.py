"""Liquidity Sweep + Volatility Expansion (LSVE), experimental Futures-only WATCH strategy."""
import math
import time


def _ema(values, period):
    if len(values) < period:
        return []
    alpha = 2.0 / (period + 1)
    value = sum(values[:period]) / period
    out = [None] * (period - 1) + [value]
    for x in values[period:]:
        value = alpha * x + (1 - alpha) * value
        out.append(value)
    return out


def _rsi(values, period=14):
    changes = [b - a for a, b in zip(values, values[1:])]
    if len(changes) < period:
        return []
    gains = [max(x, 0) for x in changes]
    losses = [max(-x, 0) for x in changes]
    avg_g = sum(gains[:period]) / period
    avg_l = sum(losses[:period]) / period
    result = [None] * period
    result.append(100.0 if avg_l == 0 else 100 - 100 / (1 + avg_g / avg_l))
    for i in range(period, len(changes)):
        avg_g = (avg_g * (period - 1) + gains[i]) / period
        avg_l = (avg_l * (period - 1) + losses[i]) / period
        result.append(100.0 if avg_l == 0 else 100 - 100 / (1 + avg_g / avg_l))
    return result


def analyze_lsve(rows, context=None, now_ms=None):
    """Detect stop-run reclaim setups on closed 1h candles; missing derivatives data stays neutral."""
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    candles = []
    for row in rows or []:
        try:
            if len(row) < 7:
                continue
            close_ms = int(row[6])
            if close_ms >= now_ms:
                continue
            candles.append({
                "open_time": int(row[0]), "close_time": close_ms,
                "open": float(row[1]), "high": float(row[2]),
                "low": float(row[3]), "close": float(row[4]),
                "volume": float(row[7]) if len(row) > 7 and float(row[7] or 0) > 0 else float(row[5]),
            })
        except (TypeError, ValueError, IndexError):
            continue
    if len(candles) < 220:
        return {"status": "insufficient_history", "timeframe": "1h", "candles": len(candles)}
    c = candles
    closes = [x["close"] for x in c]
    highs = [x["high"] for x in c]
    lows = [x["low"] for x in c]
    volumes = [x["volume"] for x in c]
    last = c[-1]
    atr_values = []
    for i in range(1, len(c)):
        atr_values.append(max(highs[i]-lows[i], abs(highs[i]-closes[i-1]), abs(lows[i]-closes[i-1])))
    atr = sum(atr_values[-14:]) / 14
    if atr <= 0 or last["close"] <= 0:
        return {"status": "invalid_market_data", "timeframe": "1h"}
    prior_high = max(highs[-21:-1])
    prior_low = min(lows[-21:-1])
    # Sweep must pierce the prior 20h extreme and close back inside the range.
    direction = None
    if last["low"] < prior_low and last["close"] > prior_low and last["close"] > last["open"]:
        direction = "LONG"
    elif last["high"] > prior_high and last["close"] < prior_high and last["close"] < last["open"]:
        direction = "SHORT"
    if not direction:
        return {"status": "no_liquidity_sweep", "timeframe": "1h", "candles": len(c)}

    avg_volume = sum(volumes[-21:-1]) / 20
    volume_ratio = volumes[-1] / avg_volume if avg_volume else 0
    e50, e200 = _ema(closes, 50)[-1], _ema(closes, 200)[-1]
    typical = [(x["high"] + x["low"] + x["close"]) / 3 for x in c[-24:]]
    v = volumes[-24:]
    vwap = sum(p * vol for p, vol in zip(typical, v)) / sum(v) if sum(v) else None
    # Bollinger bandwidth percentile against the preceding 100 closed bars.
    bandwidths = []
    for end in range(max(20, len(closes)-101), len(closes)+1):
        sample = closes[end-20:end]
        if len(sample) != 20:
            continue
        mean = sum(sample)/20
        variance = sum((x-mean)**2 for x in sample)/20
        sd = math.sqrt(variance)
        bandwidths.append((4*sd/mean) if mean else 0)
    squeeze = False
    if len(bandwidths) >= 20:
        current_bw = bandwidths[-1]
        prior_bw = sorted(bandwidths[:-1])
        squeeze = current_bw <= prior_bw[max(0, int(len(prior_bw)*0.25)-1)]
    rsi = _rsi(closes)
    divergence = False
    if len(rsi) >= 35 and rsi[-1] is not None:
        if direction == "LONG":
            divergence = lows[-1] < min(lows[-8:-1]) and rsi[-1] > min(x for x in rsi[-8:-1] if x is not None)
        else:
            divergence = highs[-1] > max(highs[-8:-1]) and rsi[-1] < max(x for x in rsi[-8:-1] if x is not None)

    ctx = context or {}
    delta = ctx.get("taker_delta_usdt_sample")
    delta_ok = (delta is not None and float(delta) > 0) if direction == "LONG" else (delta is not None and float(delta) < 0)
    oi = ctx.get("open_interest_change_24h_pct")
    funding = ctx.get("funding_rate_pct")
    positioning_ok = False
    if oi is not None and funding is not None:
        # Crowded positioning against the reclaim is a supporting, not mandatory, clue.
        positioning_ok = (float(oi) > 0 and float(funding) < 0) if direction == "LONG" else (float(oi) > 0 and float(funding) > 0)

    confirmations = {
        "vwap": bool(vwap and (last["close"] > vwap if direction == "LONG" else last["close"] < vwap)),
        "ema200": last["close"] > e200 if direction == "LONG" else last["close"] < e200,
        "ema50": last["close"] > e50 if direction == "LONG" else last["close"] < e50,
        "sampled_delta": bool(delta_ok),
        "oi_funding_positioning": bool(positioning_ok),
        "rsi_divergence": bool(divergence),
        "bollinger_squeeze": bool(squeeze),
        "volume_profile": bool(
            ctx.get("volume_profile", {}).get("status") == "available"
            and (
                last["close"] > float(ctx["volume_profile"].get("val", 0))
                if direction == "LONG"
                else last["close"] < float(ctx["volume_profile"].get("vah", float("inf")))
            )
        ),
    }
    # Sweep + reclaim is mandatory; require volume and at least two independent confirmations.
    score = 35 + (15 if volume_ratio >= 1.15 else 0) + sum(8 for x in confirmations.values() if x)
    if volume_ratio < 1.15 or sum(confirmations.values()) < 2 or score < 58:
        return {
            "status": "rejected_confirmation", "timeframe": "1h", "direction": direction,
            "volume_ratio": round(volume_ratio, 2), "confirmations": confirmations,
            "confirmation_count": sum(confirmations.values()), "score": min(100, score),
        }
    entry = last["close"]
    structural_stop = (last["low"] - 0.15*atr) if direction == "LONG" else (last["high"] + 0.15*atr)
    risk = abs(entry - structural_stop)
    if risk < 0.5*atr or risk > 2.5*atr:
        return {"status": "rejected_risk", "timeframe": "1h", "direction": direction,
                "risk_atr": round(risk/atr, 2), "confirmations": confirmations}
    sign = 1 if direction == "LONG" else -1
    return {
        "status": "WATCH", "strategy": "LSVE", "timeframe": "1h",
        "direction": direction, "entry": round(entry, 10),
        "stop_loss": round(structural_stop, 10),
        "take_profit_1": round(entry + sign*1.5*risk, 10),
        "take_profit_2": round(entry + sign*2.5*risk, 10),
        "risk_pct": round(risk/entry*100, 3),
        "risk_atr": round(risk/atr, 2), "risk_reward_tp1": "1:1.5", "risk_reward_tp2": "1:2.5",
        "score": min(100, score), "volume_ratio": round(volume_ratio, 2),
        "atr": round(atr, 10), "vwap_24h": round(vwap, 10) if vwap else None,
        "ema50": round(e50, 10), "ema200": round(e200, 10),
        "bollinger_squeeze": squeeze, "rsi_divergence": divergence,
        "confirmations": confirmations, "confirmation_count": sum(confirmations.values()),
        "volume_profile": ctx.get("volume_profile", {}),
        "signal_candle_open_time": last["open_time"], "signal_candle_close_time": last["close_time"],
        "signal_time": last["close_time"] + 1,
        "note": "Experimental WATCH only. Requires a 20h liquidity sweep/reclaim, >=1.15x volume and >=2 independent confirmations. Missing OI/funding/order-flow data is neutral, never fabricated.",
    }
