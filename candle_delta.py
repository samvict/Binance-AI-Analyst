"""Historical candle taker-flow delta and rolling cumulative volume delta.

Binance kline fields expose taker-buy volume. Delta is estimated as
2 * taker_buy_volume - total_volume for each closed candle. This is
exchange-reported candle aggregation, not tick-by-tick footprint/CVD.
"""
import time


def analyze_candle_delta(rows, lookback=48):
    now_ms = int(time.time() * 1000)
    candles = []
    for row in rows or []:
        try:
            if len(row) < 11:
                continue
            close_time = int(row[6])
            if close_time >= now_ms:
                continue
            total_base = float(row[5])
            quote_volume = float(row[7])
            taker_buy_base = float(row[9])
            taker_buy_quote = float(row[10])
            if min(total_base, quote_volume, taker_buy_base, taker_buy_quote) < 0:
                continue
            if taker_buy_base > total_base * 1.001 or taker_buy_quote > quote_volume * 1.001:
                continue
            base_delta = 2.0 * taker_buy_base - total_base
            quote_delta = 2.0 * taker_buy_quote - quote_volume
            candles.append({
                "close_time": close_time,
                "base_volume": total_base,
                "quote_volume": quote_volume,
                "base_delta": base_delta,
                "quote_delta": quote_delta,
                "close": float(row[4]),
            })
        except (TypeError, ValueError, IndexError):
            continue

    if len(candles) < 5:
        return {"status": "insufficient_history", "candles": len(candles),
                "method": "Binance kline taker-buy volume delta"}

    recent = candles[-max(5, min(int(lookback), 500)):]
    cumulative_quote_delta = 0.0
    cumulative_base_delta = 0.0
    for candle in recent:
        cumulative_quote_delta += candle["quote_delta"]
        cumulative_base_delta += candle["base_delta"]

    buy_quote = sum((c["quote_volume"] + c["quote_delta"]) / 2 for c in recent)
    sell_quote = sum((c["quote_volume"] - c["quote_delta"]) / 2 for c in recent)
    total_quote = buy_quote + sell_quote
    delta_pct = cumulative_quote_delta / total_quote * 100 if total_quote else 0.0

    price_change_pct = ((recent[-1]["close"] / recent[0]["close"]) - 1) * 100 if recent[0]["close"] else 0.0
    divergence = "none"
    if price_change_pct > 0 and cumulative_quote_delta < 0:
        divergence = "bearish_delta_divergence"
    elif price_change_pct < 0 and cumulative_quote_delta > 0:
        divergence = "bullish_delta_divergence"

    return {
        "status": "available",
        "method": "Binance closed-kline taker-buy volume; aggregated candle delta, not tick-level CVD",
        "candles": len(recent),
        "window_hours": len(recent),
        "buy_volume_usdt_estimate": round(buy_quote, 2),
        "sell_volume_usdt_estimate": round(sell_quote, 2),
        "delta_usdt": round(cumulative_quote_delta, 2),
        "delta_base_asset": round(cumulative_base_delta, 8),
        "delta_pct_of_quote_volume": round(delta_pct, 2),
        "last_candle_delta_usdt": round(recent[-1]["quote_delta"], 2),
        "price_change_pct_same_window": round(price_change_pct, 3),
        "divergence_hint": divergence,
        "note": "Uses Binance kline taker-buy totals. Informational confirmation only; not full trade-by-trade CVD or a standalone signal.",
    }
