"""Independent multi-method technical analysis for Binance OHLCV candles.

The engine reports methodology votes separately from the production signal rules.
Scores are confluence ratings, never probabilities of profit.
"""
import math
import time


def _ema(values, period):
    if len(values) < period:
        return []
    alpha = 2.0 / (period + 1)
    current = sum(values[:period]) / period
    out = [None] * (period - 1) + [current]
    for value in values[period:]:
        current = value * alpha + current * (1 - alpha)
        out.append(current)
    return out


def _rsi(closes, period=14):
    if len(closes) <= period:
        return 50.0
    changes = [b - a for a, b in zip(closes, closes[1:])]
    gains = [max(x, 0.0) for x in changes[:period]]
    losses = [max(-x, 0.0) for x in changes[:period]]
    avg_gain, avg_loss = sum(gains) / period, sum(losses) / period
    for change in changes[period:]:
        avg_gain = (avg_gain * (period - 1) + max(change, 0.0)) / period
        avg_loss = (avg_loss * (period - 1) + max(-change, 0.0)) / period
    return 100.0 if avg_loss == 0 else 100 - 100 / (1 + avg_gain / avg_loss)


def _atr(highs, lows, closes, period=14):
    tr = []
    for i in range(1, len(closes)):
        tr.append(max(highs[i] - lows[i], abs(highs[i] - closes[i-1]),
                      abs(lows[i] - closes[i-1])))
    return sum(tr[-period:]) / min(period, len(tr)) if tr else 0.0


def _vote(direction, evidence, strength=1):
    return {"direction": direction, "evidence": evidence, "strength": strength}


def analyze_methods(rows, current_price=None):
    """Evaluate independent trend, momentum, breakout, reversal, cloud, flow and PA families."""
    now_ms = int(time.time() * 1000)
    candles = []
    for row in rows:
        try:
            if len(row) < 6:
                continue
            ts = int(row[0])
            # Exclude the still-forming hourly candle to avoid look-ahead/repainting.
            close_time = int(row[6]) if len(row) > 6 and str(row[6]).isdigit() else ts + 3600000 - 1
            if close_time >= now_ms:
                continue
            candles.append({
                "open": float(row[1]), "high": float(row[2]), "low": float(row[3]),
                "close": float(row[4]), "volume": float(row[5]),
            })
        except (TypeError, ValueError, IndexError):
            continue
    if len(candles) < 205:
        return {"status": "insufficient_history", "candles": len(candles),
                "direction": "NEUTRAL", "score": 0, "families": {}, "conflicts": []}

    o = [x["open"] for x in candles]
    h = [x["high"] for x in candles]
    l = [x["low"] for x in candles]
    c = [x["close"] for x in candles]
    v = [x["volume"] for x in candles]
    price = float(current_price or c[-1])
    e9, e20, e50, e100, e200 = (_ema(c, n)[-1] for n in (9, 20, 50, 100, 200))
    rsi = _rsi(c)
    macd_line = [a - b for a, b in zip(_ema(c, 12), _ema(c, 26)) if a is not None and b is not None]
    macd_signal = _ema(macd_line, 9)
    macd_hist = macd_line[-1] - macd_signal[-1] if macd_signal and macd_signal[-1] is not None else 0
    atr = _atr(h, l, c)
    atr_pct = atr / price * 100 if price else 0
    typical = [(hh + ll + cc) / 3 for hh, ll, cc in zip(h, l, c)]
    mean20 = sum(c[-20:]) / 20
    sd20 = math.sqrt(sum((x - mean20) ** 2 for x in c[-20:]) / 20)
    upper, lower = mean20 + 2 * sd20, mean20 - 2 * sd20
    prior_high, prior_low = max(h[-21:-1]), min(l[-21:-1])
    avg_vol = sum(v[-21:-1]) / 20 if sum(v[-21:-1]) else 0
    vol_ratio = v[-1] / avg_vol if avg_vol else 0

    # ADX (Wilder-smoothed directional movement; compact approximation).
    plus_dm, minus_dm, trs = [], [], []
    for i in range(1, len(c)):
        up, down = h[i] - h[i-1], l[i-1] - l[i]
        plus_dm.append(up if up > down and up > 0 else 0)
        minus_dm.append(down if down > up and down > 0 else 0)
        trs.append(max(h[i]-l[i], abs(h[i]-c[i-1]), abs(l[i]-c[i-1])))
    n = 14
    atr14 = sum(trs[-n:]) / n
    pdi = 100 * (sum(plus_dm[-n:]) / n) / atr14 if atr14 else 0
    mdi = 100 * (sum(minus_dm[-n:]) / n) / atr14 if atr14 else 0
    adx = 100 * abs(pdi-mdi) / (pdi+mdi) if pdi+mdi else 0

    # Stochastic and CCI.
    lo14, hi14 = min(l[-14:]), max(h[-14:])
    stoch = 50 if hi14 == lo14 else (c[-1]-lo14)/(hi14-lo14)*100
    tp20 = typical[-20:]
    tp_mean = sum(tp20)/20
    mean_dev = sum(abs(x-tp_mean) for x in tp20)/20
    cci = (typical[-1]-tp_mean)/(0.015*mean_dev) if mean_dev else 0

    # Ichimoku cloud levels.
    tenkan = (max(h[-9:]) + min(l[-9:])) / 2
    kijun = (max(h[-26:]) + min(l[-26:])) / 2
    span_a = (tenkan + kijun) / 2
    span_b = (max(h[-52:]) + min(l[-52:])) / 2

    # Rolling VWAP proxy and OBV slope over the last 20 completed bars.
    vwap_den = sum(v[-20:])
    vwap = sum(typical[-20+i] * v[-20+i] for i in range(20)) / vwap_den if vwap_den else price
    obv = [0.0]
    for i in range(1, len(c)):
        obv.append(obv[-1] + (v[i] if c[i] > c[i-1] else -v[i] if c[i] < c[i-1] else 0))
    obv_up = obv[-1] > obv[-6]
    obv_down = obv[-1] < obv[-6]

    # Fibonacci retracement context for the latest 100-bar swing.
    swing_hi, swing_lo = max(h[-100:]), min(l[-100:])
    fib_382 = swing_hi - (swing_hi-swing_lo)*0.382
    fib_618 = swing_hi - (swing_hi-swing_lo)*0.618
    candle_range = max(h[-1]-l[-1], 1e-12)
    body_ratio = abs(c[-1]-o[-1])/candle_range
    bullish_engulf = c[-1] > o[-1] and c[-2] < o[-2] and c[-1] >= o[-2] and o[-1] <= c[-2]
    bearish_engulf = c[-1] < o[-1] and c[-2] > o[-2] and c[-1] <= o[-2] and o[-1] >= c[-2]

    families = {}
    # Each family is one vote; correlated indicators are not counted as separate votes.
    if price > e20 > e50 > e200 and macd_hist > 0 and adx >= 18:
        families["trend"] = _vote("LONG", "EMA20/50/200 + MACD + ADX trend")
    elif price < e20 < e50 < e200 and macd_hist < 0 and adx >= 18:
        families["trend"] = _vote("SHORT", "EMA20/50/200 + MACD + ADX trend")
    else:
        families["trend"] = _vote("NEUTRAL", "EMA alignment/ADX lacks clean trend", 0)

    if macd_hist > 0 and 50 <= rsi <= 72 and stoch > 50:
        families["momentum"] = _vote("LONG", f"MACD positive, RSI {rsi:.1f}, Stoch {stoch:.1f}")
    elif macd_hist < 0 and 28 <= rsi <= 50 and stoch < 50:
        families["momentum"] = _vote("SHORT", f"MACD negative, RSI {rsi:.1f}, Stoch {stoch:.1f}")
    else:
        families["momentum"] = _vote("NEUTRAL", f"Momentum mixed; RSI {rsi:.1f}, Stoch {stoch:.1f}", 0)

    if c[-1] > prior_high and vol_ratio >= 1.3:
        families["breakout"] = _vote("LONG", f"20-bar Donchian breakout; volume {vol_ratio:.2f}x", 2)
    elif c[-1] < prior_low and vol_ratio >= 1.3:
        families["breakout"] = _vote("SHORT", f"20-bar Donchian breakdown; volume {vol_ratio:.2f}x", 2)
    else:
        families["breakout"] = _vote("NEUTRAL", f"No confirmed 20-bar range break; volume {vol_ratio:.2f}x", 0)

    if price <= lower and rsi <= 32 and c[-1] > o[-1]:
        families["mean_reversion"] = _vote("LONG", "Lower Bollinger band + oversold RSI + bullish close")
    elif price >= upper and rsi >= 68 and c[-1] < o[-1]:
        families["mean_reversion"] = _vote("SHORT", "Upper Bollinger band + overbought RSI + bearish close")
    else:
        families["mean_reversion"] = _vote("NEUTRAL", "No Bollinger/RSI reversal confirmation", 0)

    if price > max(span_a, span_b) and tenkan > kijun:
        families["ichimoku"] = _vote("LONG", "Price above cloud; Tenkan above Kijun")
    elif price < min(span_a, span_b) and tenkan < kijun:
        families["ichimoku"] = _vote("SHORT", "Price below cloud; Tenkan below Kijun")
    else:
        families["ichimoku"] = _vote("NEUTRAL", "Price inside/against Ichimoku cloud", 0)

    if price > vwap and obv_up and c[-1] > o[-1] and vol_ratio >= 1.0:
        families["volume_flow"] = _vote("LONG", f"Above rolling VWAP; OBV rising; volume {vol_ratio:.2f}x")
    elif price < vwap and obv_down and c[-1] < o[-1] and vol_ratio >= 1.0:
        families["volume_flow"] = _vote("SHORT", f"Below rolling VWAP; OBV falling; volume {vol_ratio:.2f}x")
    else:
        families["volume_flow"] = _vote("NEUTRAL", "VWAP/OBV/volume do not align", 0)

    if bullish_engulf and (abs(price-fib_382)/price < 0.012 or abs(price-fib_618)/price < 0.012):
        families["price_action"] = _vote("LONG", "Bullish engulfing near 38.2/61.8% swing retracement")
    elif bearish_engulf and (abs(price-fib_382)/price < 0.012 or abs(price-fib_618)/price < 0.012):
        families["price_action"] = _vote("SHORT", "Bearish engulfing near 38.2/61.8% swing retracement")
    else:
        families["price_action"] = _vote("NEUTRAL", "No qualifying candle pattern at Fibonacci context", 0)

    weights = {"trend": 1.4, "momentum": 1.0, "breakout": 1.3, "mean_reversion": 1.0,
               "ichimoku": 1.1, "volume_flow": 1.2, "price_action": 0.9}
    totals = {"LONG": 0.0, "SHORT": 0.0}
    for name, item in families.items():
        if item["direction"] in totals:
            totals[item["direction"]] += weights[name] * item["strength"]
    direction = "LONG" if totals["LONG"] > totals["SHORT"] else "SHORT" if totals["SHORT"] > totals["LONG"] else "NEUTRAL"
    # Normalize by family weights plus the breakout family's extra strength.
    # Three independent ordinary confirmations should be visible as confluence.
    max_total = sum(weights.values()) + weights["breakout"]
    score = round(max(totals.values()) / max_total * 100)
    long_votes = sum(1 for x in families.values() if x["direction"] == "LONG")
    short_votes = sum(1 for x in families.values() if x["direction"] == "SHORT")
    conflicts = [f"{name}:{item['direction']}" for name, item in families.items()
                 if item["direction"] in ("LONG", "SHORT") and item["direction"] != direction]
    independent_votes = max(long_votes, short_votes)
    # This is a research/watch signal, not an execution trigger.
    qualifies = direction != "NEUTRAL" and independent_votes >= 3 and score >= 28
    return {
        "status": "available", "candles": len(candles), "direction": direction,
        "score": score, "qualifies": qualifies, "long_votes": long_votes,
        "short_votes": short_votes, "independent_votes": independent_votes,
        "conflicts": conflicts, "families": families,
        "indicators": {
            "rsi_14": round(rsi, 2), "adx_14_approx": round(adx, 2),
            "atr_pct": round(atr_pct, 3), "stochastic_14": round(stoch, 2),
            "cci_20": round(cci, 2), "bollinger_upper": round(upper, 8),
            "bollinger_middle": round(mean20, 8), "bollinger_lower": round(lower, 8),
            "donchian_high_20": round(prior_high, 8), "donchian_low_20": round(prior_low, 8),
            "rolling_vwap_20": round(vwap, 8), "ichimoku_tenkan": round(tenkan, 8),
            "ichimoku_kijun": round(kijun, 8), "fib_382": round(fib_382, 8),
            "fib_618": round(fib_618, 8), "volume_ratio": round(vol_ratio, 2),
        },
        "note": "Confluence rating, not win probability; hourly closed candles only."
    }
