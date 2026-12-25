"""Approximate OHLCV volume profile and rolling VWAP.

Binance klines do not contain historical bid/ask volume-at-price. This module
distributes each candle's total volume uniformly across its traded price range;
POC/VAH/VAL are therefore estimates, not exchange-native footprint data.
"""
from datetime import datetime, timezone


def analyze_volume_profile(rows, bins=48, value_area_pct=0.70, lookback=120):
    """Return approximate POC/VAH/VAL and rolling VWAP from closed OHLCV bars."""
    if bins < 8 or bins > 200:
        raise ValueError("bins must be between 8 and 200")
    if not 0.5 <= value_area_pct <= 0.95:
        raise ValueError("value_area_pct must be between 0.5 and 0.95")

    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    candles = []
    for row in (rows or [])[-lookback:]:
        try:
            if len(row) < 7:
                continue
            close_time = int(row[6])
            if close_time >= now_ms:
                continue
            high, low = float(row[2]), float(row[3])
            volume, close = float(row[5]), float(row[4])
            if low <= 0 or high < low or volume <= 0 or close <= 0:
                continue
            candles.append((low, high, close, volume))
        except (TypeError, ValueError, IndexError):
            continue

    if len(candles) < 20:
        return {"status": "insufficient_history", "candles": len(candles)}

    low_price = min(c[0] for c in candles)
    high_price = max(c[1] for c in candles)
    if high_price <= low_price:
        return {"status": "flat_market", "candles": len(candles)}

    step = (high_price - low_price) / bins
    volumes = [0.0] * bins
    total_volume = 0.0
    pv_sum = 0.0
    for low, high, close, volume in candles:
        first = max(0, min(bins - 1, int((low - low_price) / step)))
        last = max(0, min(bins - 1, int((high - low_price) / step)))
        touched = last - first + 1
        allocation = volume / touched
        for index in range(first, last + 1):
            volumes[index] += allocation
        total_volume += volume
        pv_sum += ((high + low + close) / 3.0) * volume

    poc_index = max(range(bins), key=lambda i: volumes[i])
    target = total_volume * value_area_pct
    included = {poc_index}
    accumulated = volumes[poc_index]
    left, right = poc_index - 1, poc_index + 1
    while accumulated < target and (left >= 0 or right < bins):
        left_volume = volumes[left] if left >= 0 else -1
        right_volume = volumes[right] if right < bins else -1
        if right_volume > left_volume:
            included.add(right)
            accumulated += volumes[right]
            right += 1
        else:
            included.add(left)
            accumulated += volumes[left]
            left -= 1

    val_index, vah_index = min(included), max(included)
    center = lambda i: low_price + (i + 0.5) * step
    return {
        "status": "available",
        "method": "OHLCV range-uniform allocation; approximate volume-at-price",
        "candles": len(candles),
        "bins": bins,
        "value_area_pct": value_area_pct,
        "poc": round(center(poc_index), 10),
        "vah": round(low_price + (vah_index + 1) * step, 10),
        "val": round(low_price + val_index * step, 10),
        "vwap": round(pv_sum / total_volume, 10) if total_volume else None,
        "total_base_volume": round(total_volume, 8),
        "poc_volume_share": round(volumes[poc_index] / total_volume, 4) if total_volume else 0,
        "note": "Estimated using approximate candle OHLCV allocation only; not true bid/ask footprint or exchange-native volume profile.",
    }
