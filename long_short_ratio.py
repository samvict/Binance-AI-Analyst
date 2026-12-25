"""Binance USD-M long/short positioning ratios from public daily metrics archives.

Account ratios, top-trader position ratios and taker volume ratios are
kept separate. These are descriptive positioning data, not trade signals.
"""
import csv
import io
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed


BASE_URL = "https://data.binance.vision/data/futures/um/daily/metrics"
MAX_FRESH_AGE_MINUTES = 90

FIELDS = {
    "global_account_long_short_ratio": "count_long_short_ratio",
    "top_trader_account_long_short_ratio": "count_toptrader_long_short_ratio",
    "top_trader_position_long_short_ratio": "sum_toptrader_long_short_ratio",
    "taker_buy_sell_volume_ratio": "sum_taker_long_short_vol_ratio",
}


def _download_day(symbol, day, timeout=15):
    date_tag = day.strftime("%Y-%m-%d")
    filename = f"{symbol}-metrics-{date_tag}.zip"
    url = f"{BASE_URL}/{symbol}/{filename}"
    request = urllib.request.Request(url, headers={"User-Agent": "Binance-AI-Analyst/1.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        archive = zipfile.ZipFile(io.BytesIO(response.read()))
    with archive.open(archive.namelist()[0]) as source:
        return list(csv.DictReader(io.TextIOWrapper(source, encoding="utf-8")))


def _parse_timestamp(value):
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            pass
    raise ValueError(f"Unsupported Binance metrics timestamp: {value!r}")


def calculate_long_short_ratios(rows):
    """Return latest distinct Binance ratio metrics and their approximate 1h changes."""
    parsed = []
    for row in rows or []:
        try:
            timestamp = _parse_timestamp(row["create_time"])
            values = {}
            for output_key, source_key in FIELDS.items():
                raw = row.get(source_key)
                if raw not in (None, ""):
                    value = float(raw)
                    if value > 0:
                        values[output_key] = value
            if values:
                parsed.append({"timestamp": timestamp, "values": values})
        except (KeyError, TypeError, ValueError):
            continue
    parsed.sort(key=lambda item: item["timestamp"])
    if not parsed:
        raise ValueError("No valid long/short ratio rows in Binance metrics archive")

    latest = parsed[-1]
    target_time = latest["timestamp"] - timedelta(hours=1)
    earlier = min(parsed[:-1], key=lambda item: abs((item["timestamp"] - target_time).total_seconds())) if len(parsed) > 1 else None
    age_minutes = round(max(0, (datetime.now(timezone.utc) - latest["timestamp"]).total_seconds() / 60), 1)
    result = {
        "status": "available" if age_minutes <= MAX_FRESH_AGE_MINUTES else "stale",
        "max_fresh_age_minutes": MAX_FRESH_AGE_MINUTES,
        **latest["values"],
        "timestamp": latest["timestamp"].isoformat(),
        "age_minutes": age_minutes,
        "source": "Binance USD-M public daily metrics archive",
        "history_points": len(parsed),
    }
    if earlier:
        for key, value in latest["values"].items():
            old = earlier["values"].get(key)
            if old is not None and old > 0:
                result[key + "_change_1h_pct"] = round((value / old - 1) * 100, 4)
        result["comparison_timestamp"] = earlier["timestamp"].isoformat()
        result["comparison_window_hours"] = round(
            (latest["timestamp"] - earlier["timestamp"]).total_seconds() / 3600, 3
        )
    return result


def fetch_symbol_long_short_ratios(symbol, days_back=2):
    today = datetime.now(timezone.utc).date()
    days = [today - timedelta(days=offset) for offset in range(days_back)]
    rows = []
    errors = []
    with ThreadPoolExecutor(max_workers=min(2, len(days))) as pool:
        jobs = [pool.submit(_download_day, symbol, day) for day in days]
        for job in as_completed(jobs):
            try:
                rows.extend(job.result())
            except Exception as exc:
                errors.append(f"{type(exc).__name__}: {exc}")
    if not rows:
        detail = "; ".join(errors[:2]) or "no archive rows"
        raise RuntimeError(f"No Binance metrics archive data for {symbol}: {detail}")
    result = calculate_long_short_ratios(rows)
    result["symbol"] = symbol
    return result


def add_long_short_ratios(futures_market, max_symbols=8):
    targets = futures_market.get("highest_volume", [])[:max_symbols]
    results, errors = [], []
    for item in targets:
        symbol = item.get("symbol")
        if not symbol:
            continue
        try:
            results.append(fetch_symbol_long_short_ratios(symbol))
        except Exception as exc:
            errors.append(f"{symbol}: {type(exc).__name__}: {exc}")
    futures_market["long_short_ratio_metrics"] = results
    fresh_count = sum(1 for item in results if item.get("status") == "available")
    stale_count = sum(1 for item in results if item.get("status") == "stale")
    futures_market["long_short_ratio_status"] = (
        "available" if fresh_count else ("stale" if stale_count else "unavailable")
    )
    futures_market["long_short_ratio_coverage"] = {
        "requested_symbols": len(targets),
        "available_symbols": fresh_count,
        "stale_symbols": stale_count,
        "scope": "top 24h quote-volume USD-M Futures pairs",
    }
    if errors:
        futures_market["long_short_ratio_errors"] = errors[:8]
    futures_market["long_short_ratio_note"] = (
        "Global account, top-trader account, top-trader position and taker volume ratios "
        "are separate metrics. Public daily archive snapshots; values older than "
        + str(MAX_FRESH_AGE_MINUTES) + " minutes are marked stale and must not be treated as current. "
        "Not standalone trade signals."
    )
