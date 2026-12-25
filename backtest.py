#!/usr/bin/env python3
"""Historical replay of the live scanner's core USD-M entry rules.

Uses closed 1h + 15m candles, next-15m-open entries, EMA50 stop and staged
50% TP1 / 50% TP2 exits. This remains a research replay, not live execution.
"""
import csv
import io
import json
import os
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = "https://data.binance.vision/data/futures/um/daily/klines"
LOOKBACK_DAYS = int(os.getenv("BACKTEST_LOOKBACK_DAYS", "30"))
MAX_SYMBOLS = int(os.getenv("BACKTEST_MAX_SYMBOLS", "20"))
if not 7 <= LOOKBACK_DAYS <= 180:
    raise ValueError("BACKTEST_LOOKBACK_DAYS must be between 7 and 180")
if not 10 <= MAX_SYMBOLS <= 100:
    raise ValueError("BACKTEST_MAX_SYMBOLS must be between 10 and 100")
FEE_PER_SIDE = 0.0005
SLIPPAGE_PER_SIDE = 0.0003
MAX_HOLD_15M_BARS = 96
MIN_OOS_TRADES = 30
OUT = Path("reports/backtest_latest.json")


def ema(values, period):
    if len(values) < period:
        return [None] * len(values)
    alpha = 2 / (period + 1)
    result = [None] * (period - 1)
    current = sum(values[:period]) / period
    result.append(current)
    for value in values[period:]:
        current = value * alpha + current * (1 - alpha)
        result.append(current)
    return result


def indicators(rows):
    highs = [float(r[2]) for r in rows]
    lows = [float(r[3]) for r in rows]
    closes = [float(r[4]) for r in rows]
    volumes = [float(r[5]) for r in rows]
    e20, e50, e200 = (ema(closes, n) for n in (20, 50, 200))
    fast, slow = ema(closes, 12), ema(closes, 26)
    macd_line = [None if fast[i] is None or slow[i] is None else fast[i] - slow[i]
                 for i in range(len(rows))]
    valid_macd = [x for x in macd_line if x is not None]
    signal_values = ema(valid_macd, 9)
    signal = [None] * (len(rows) - len(signal_values)) + signal_values
    hist = [None if macd_line[i] is None or signal[i] is None else macd_line[i] - signal[i]
            for i in range(len(rows))]
    rsi = [None] * len(rows)
    avg_gain = avg_loss = None
    for i in range(1, len(closes)):
        change = closes[i] - closes[i - 1]
        gain, loss = max(change, 0), max(-change, 0)
        if i == 14:
            avg_gain = sum(max(closes[k] - closes[k - 1], 0) for k in range(1, 15)) / 14
            avg_loss = sum(max(closes[k - 1] - closes[k], 0) for k in range(1, 15)) / 14
        elif i > 14:
            avg_gain = (avg_gain * 13 + gain) / 14
            avg_loss = (avg_loss * 13 + loss) / 14
        if avg_gain is not None:
            rsi[i] = 100.0 if avg_loss == 0 else 100 - 100 / (1 + avg_gain / avg_loss)
    volume_ratio = [None] * len(rows)
    for i in range(20, len(rows)):
        # Match the live scanner: current candle volume / previous 20 closed hours.
        average = sum(volumes[i - 20:i]) / 20
        volume_ratio[i] = volumes[i] / average if average else 0
    return e20, e50, e200, hist, rsi, volume_ratio


def resolve_staged_exit(direction, entry, stop, risk, bars, max_bars=MAX_HOLD_15M_BARS):
    """Return gross R and weighted exit; stop takes priority on ambiguous candles."""
    sign = 1 if direction == "LONG" else -1
    tp1, tp2 = entry + sign * risk, entry + sign * 2 * risk
    realized = []
    tp1_done = False
    last = min(len(bars), max_bars)
    reason = "TIME"
    for idx in range(last):
        row = bars[idx]
        high, low = float(row[2]), float(row[3])
        stop_hit = low <= stop if sign == 1 else high >= stop
        tp1_hit = high >= tp1 if sign == 1 else low <= tp1
        tp2_hit = high >= tp2 if sign == 1 else low <= tp2
        if stop_hit:
            remaining = 0.5 if tp1_done else 1.0
            realized.append((remaining, stop))
            reason = "TP1+SL" if tp1_done else "SL"
            break
        if not tp1_done and tp1_hit:
            realized.append((0.5, tp1))
            tp1_done = True
            reason = "TP1"
        if tp1_done and tp2_hit:
            realized.append((0.5, tp2))
            reason = "TP1+TP2"
            break
    else:
        idx = last - 1
        if idx >= 0:
            remaining = 0.5 if tp1_done else 1.0
            realized.append((remaining, float(bars[idx][4])))
    if not realized:
        return None
    weighted_exit = sum(frac * price for frac, price in realized)
    gross_r = sign * (weighted_exit - entry) / risk
    return {"gross_r": gross_r, "weighted_exit": weighted_exit,
            "exit_reason": reason, "bars_held": idx + 1}


def simulate_symbol(symbol, hourly, quarter_hourly):
    if len(hourly) < 230 or len(quarter_hourly) < 500:
        return []
    e20, e50, e200, macd_hist, rsi, vol_ratio = indicators(hourly)
    quarter_by_close = {}
    for idx, row in enumerate(quarter_hourly):
        try:
            close_time = int(row[6]) if len(row) > 6 else int(row[0]) + 15 * 60 * 1000 - 1
            quarter_by_close[close_time] = idx
        except (ValueError, IndexError):
            continue
    trades = []
    next_allowed_entry = 0
    cost_rate = FEE_PER_SIDE + SLIPPAGE_PER_SIDE
    for i in range(200, len(hourly) - 1):
        hour = hourly[i]
        hour_close_time = int(hour[6]) if len(hour) > 6 else int(hour[0]) + 60 * 60 * 1000 - 1
        qidx = quarter_by_close.get(hour_close_time)
        if qidx is None or qidx + 1 >= len(quarter_hourly) or qidx < next_allowed_entry:
            continue
        close = float(hour[4])
        if any(x[i] is None for x in (e20, e50, e200, macd_hist, rsi, vol_ratio)):
            continue
        direction = None
        if (close > e20[i] > e50[i] > e200[i] and macd_hist[i] > 0
                and 48 <= rsi[i] <= 67 and vol_ratio[i] >= 0.60
                and abs(close / e20[i] - 1) * 100 <= 1.5):
            if float(quarter_hourly[qidx][4]) > float(quarter_hourly[qidx][1]):
                direction = "LONG"
        elif (close < e20[i] < e50[i] < e200[i] and macd_hist[i] < 0
                and 33 <= rsi[i] <= 52 and vol_ratio[i] >= 0.60
                and abs(close / e20[i] - 1) * 100 <= 1.5):
            if float(quarter_hourly[qidx][4]) < float(quarter_hourly[qidx][1]):
                direction = "SHORT"
        if not direction:
            continue
        entry_row = quarter_hourly[qidx + 1]
        entry = float(entry_row[1])
        stop = float(e50[i])
        risk = abs(entry - stop)
        risk_pct = risk / entry * 100 if entry else 0
        if not 0.25 <= risk_pct <= 4.0:
            continue
        sign = 1 if direction == "LONG" else -1
        # Live stop is EMA50; reject a stop on the wrong side of entry.
        if (direction == "LONG" and stop >= entry) or (direction == "SHORT" and stop <= entry):
            continue
        exit_result = resolve_staged_exit(
            direction, entry, stop, risk, quarter_hourly[qidx + 1:qidx + 1 + MAX_HOLD_15M_BARS]
        )
        if not exit_result:
            continue
        gross_r = exit_result["gross_r"]
        cost_r = cost_rate * (entry + exit_result["weighted_exit"]) / risk
        net_r = gross_r - cost_r
        exit_idx = min(qidx + exit_result["bars_held"], len(quarter_hourly) - 1)
        exit_row = quarter_hourly[exit_idx]
        exit_time = int(exit_row[6]) if len(exit_row) > 6 else int(exit_row[0]) + 15 * 60 * 1000 - 1
        trades.append({
            "symbol": symbol, "direction": direction,
            "signal_time": int(hour[6]) if len(hour) > 6 else int(hour[0]) + 3600000 - 1,
            "entry_time": int(entry_row[0]), "exit_time": exit_time,
            "entry": entry, "stop": stop, "exit_weighted": round(exit_result["weighted_exit"], 10),
            "exit_reason": exit_result["exit_reason"], "risk_pct": round(risk_pct, 3),
            "gross_r": round(gross_r, 4), "cost_r": round(cost_r, 4),
            "net_r": round(net_r, 4), "rsi_1h": round(rsi[i], 2),
            "volume_ratio_1h": round(vol_ratio[i], 3),
        })
        next_allowed_entry = qidx + exit_result["bars_held"]
    return trades


def metrics(trades, cost_multiplier=1):
    if not trades:
        return {"trades": 0, "win_rate_pct": None, "expectancy_r": None,
                "profit_factor": None, "max_drawdown_r": 0, "net_r": 0}
    values = [float(t["gross_r"]) - cost_multiplier * float(t["cost_r"]) for t in trades]
    wins = [x for x in values if x > 0]
    losses = [-x for x in values if x < 0]
    equity = peak = drawdown = 0.0
    for value in values:
        equity += value
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    gross_win, gross_loss = sum(wins), sum(losses)
    return {
        "trades": len(values), "wins": len(wins), "losses": len(losses),
        "win_rate_pct": round(len(wins) / len(values) * 100, 2),
        "expectancy_r": round(sum(values) / len(values), 4),
        "profit_factor": round(gross_win / gross_loss, 3) if gross_loss else (None if not gross_win else "infinite"),
        "max_drawdown_r": round(drawdown, 3), "net_r": round(sum(values), 3),
        "drawdown_note": "sequential trade-R drawdown; not a portfolio simulation with overlapping positions",
    }


def fetch_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Binance-AI-Analyst-Backtest/2.0"})
    with urllib.request.urlopen(req, timeout=25) as response:
        return json.loads(response.read().decode())


def active_symbols():
    report = json.loads(Path("reports/latest.json").read_text(encoding="utf-8"))
    futures = next((m for m in report.get("markets", []) if m.get("market") == "USD-M Futures"), None)
    if not futures:
        raise RuntimeError("Latest report has no USD-M Futures market")
    volume = {}
    for key in ("highest_volume", "gainers", "losers", "market_opportunities", "early_impulses"):
        for item in futures.get(key, []):
            symbol = item.get("symbol")
            if symbol:
                try:
                    volume[symbol] = max(volume.get(symbol, 0), float(item.get("quote_volume_usdt", 0) or 0))
                except (TypeError, ValueError):
                    pass
    age = {}
    for item in futures.get("technical_indicators", []):
        symbol = item.get("symbol")
        if symbol:
            age[symbol] = min(age.get(symbol, 999999), float(item.get("indicator_age_minutes", 999999) or 999999))
    candidates = set(age) | set(volume)
    ranked = sorted(candidates, key=lambda s: (-volume.get(s, 0), age.get(s, 999999), s))
    return ranked[:MAX_SYMBOLS]


def download_day(symbol, interval, day):
    tag = day.strftime("%Y-%m-%d")
    name = f"{symbol}-{interval}-{tag}.zip"
    url = f"{BASE}/{symbol}/{interval}/{name}"
    req = urllib.request.Request(url, headers={"User-Agent": "Binance-AI-Analyst-Backtest/2.0"})
    try:
        with urllib.request.urlopen(req, timeout=25) as response:
            archive = zipfile.ZipFile(io.BytesIO(response.read()))
        with archive.open(archive.namelist()[0]) as stream:
            rows = [row for row in csv.reader(io.TextIOWrapper(stream, encoding="utf-8"))
                    if len(row) >= 6 and row[0].isdigit()]
        return (symbol, interval, day, rows, None)
    except Exception as exc:
        return (symbol, interval, day, [], type(exc).__name__)


def load_history(symbols):
    today = datetime.now(timezone.utc).date()
    days = [today - timedelta(days=n) for n in range(1, LOOKBACK_DAYS + 1)]
    jobs = [(s, interval, day) for s in symbols for interval in ("1h", "15m") for day in days]
    grouped = {(s, interval): [] for s in symbols for interval in ("1h", "15m")}
    missing = {s: {"1h": 0, "15m": 0} for s in symbols}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(download_day, s, interval, day) for s, interval, day in jobs]
        for future in as_completed(futures):
            symbol, interval, day, rows, error = future.result()
            grouped[(symbol, interval)].extend(rows)
            if error:
                missing[symbol][interval] += 1
    clean = {}
    for key, rows in grouped.items():
        unique = {}
        for row in rows:
            try:
                unique[int(row[0])] = row
            except (ValueError, IndexError):
                pass
        clean[key] = [unique[k] for k in sorted(unique)]
    return clean, missing


def run_backtest():
    symbols = active_symbols()
    history, missing = load_history(symbols)
    all_trades, coverage = [], {}
    for symbol in symbols:
        hourly, quarter = history[(symbol, "1h")], history[(symbol, "15m")]
        trades = simulate_symbol(symbol, hourly, quarter)
        all_trades.extend(trades)
        expected_1h = LOOKBACK_DAYS * 24
        expected_15m = LOOKBACK_DAYS * 96
        coverage[symbol] = {
            "candles_1h": len(hourly), "candles_15m": len(quarter),
            "coverage_1h_pct": round(min(100, len(hourly) / expected_1h * 100), 2),
            "coverage_15m_pct": round(min(100, len(quarter) / expected_15m * 100), 2),
            "history_start_utc": datetime.fromtimestamp(int(hourly[0][0]) / 1000, timezone.utc).isoformat() if hourly else None,
            "history_end_utc": datetime.fromtimestamp(int(hourly[-1][0]) / 1000, timezone.utc).isoformat() if hourly else None,
            "missing_daily_archives": missing[symbol], "trades": len(trades),
        }
    all_trades.sort(key=lambda t: t["entry_time"])
    if all_trades:
        first = min(t["entry_time"] for t in all_trades)
        last = max(t["exit_time"] for t in all_trades)
        split_time = first + int((last - first) * 0.70)
        train = [t for t in all_trades if t["entry_time"] < split_time and t["exit_time"] < split_time]
        test = [t for t in all_trades if t["entry_time"] >= split_time]
        purged = len(all_trades) - len(train) - len(test)
    else:
        first = last = split_time = None
        train = test = []
        purged = 0
    by_direction = {
        side: metrics([t for t in all_trades if t["direction"] == side])
        for side in ("LONG", "SHORT")
    }
    by_symbol = {
        symbol: metrics([t for t in all_trades if t["symbol"] == symbol])
        for symbol in symbols if any(t["symbol"] == symbol for t in all_trades)
    }
    oos_metrics = metrics(test)
    oos_by_direction = {
        side: metrics([t for t in test if t["direction"] == side])
        for side in ("LONG", "SHORT")
    }
    oos_by_symbol = {
        symbol: metrics([t for t in test if t["symbol"] == symbol])
        for symbol in symbols if any(t["symbol"] == symbol for t in test)
    }
    train_by_direction = {
        side: metrics([t for t in train if t["direction"] == side])
        for side in ("LONG", "SHORT")
    }
    if len(test) < MIN_OOS_TRADES:
        oos_status = "INSUFFICIENT_SAMPLE"
        verdict = "INSUFFICIENT_OUT_OF_SAMPLE_SAMPLE"
    elif oos_metrics["expectancy_r"] <= 0:
        oos_status = "NEGATIVE_OUT_OF_SAMPLE_EDGE"
        verdict = "NEGATIVE_OUT_OF_SAMPLE_EXPECTANCY_AFTER_COSTS"
    elif oos_metrics["profit_factor"] != "infinite" and oos_metrics["profit_factor"] <= 1:
        oos_status = "NO_POSITIVE_EDGE_AFTER_COSTS"
        verdict = "NO_POSITIVE_EDGE_AFTER_COSTS"
    else:
        oos_status = "PROMISING_BUT_UNVALIDATED"
        verdict = "PROMISING_REQUIRES_LONGER_OUT_OF_SAMPLE"
    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "engine": "live_core_rules_replay_v2",
        "classification": "HISTORICAL_REPLAY_OF_CORE_LIVE_ENTRY_FILTERS_NOT_FULL_SIGNAL_ENGINE",
        "market": "Binance USD-M USDT perpetual futures",
        "lookback_days": LOOKBACK_DAYS, "symbols_requested": len(symbols),
        "symbols": coverage,
        "execution_model": {
            "signal": "closed 1h trend/EMA/MACD/RSI/volume/distance filters plus same-time closed 15m candle direction",
            "entry": "next 15m candle open",
            "stop": "1h EMA50, matching live setup reference",
            "targets": "50% at 1R (TP1), 50% at 2R (TP2); no stop-to-breakeven move",
            "max_holding": f"{MAX_HOLD_15M_BARS} 15m candles (24h)",
            "same_candle_ambiguity": "stop takes priority over targets",
            "fees_per_side_pct": FEE_PER_SIDE * 100,
            "slippage_per_side_pct": SLIPPAGE_PER_SIDE * 100,
            "funding": "excluded; live funding veto and historical funding are not replayed",
            "portfolio": "one position per symbol at a time; cross-symbol capital, correlation and concurrent risk are not simulated",
        },
        "research_verdict": verdict,
        "walk_forward": {
            "method": "chronological 70% of elapsed time / 30% out-of-sample; training trades crossing split are purged",
            "split_time_ms": split_time, "purged_boundary_trades": purged,
            "in_sample": metrics(train), "out_of_sample": oos_metrics,
            "minimum_oos_trades_for_interpretation": MIN_OOS_TRADES,
            "status": oos_status,
            "out_of_sample_double_cost_stress": metrics(test, cost_multiplier=2),
        },
        "all_period": metrics(all_trades),
        "by_direction": by_direction, "by_symbol": by_symbol,
        "trade_log": all_trades[-500:],
        "limitations": [
            "Replays the core 1h and 15m entry filters, but not adaptive scores, 4h regime weighting, BTC regime, breadth, OI, funding vetoes or all scanner gates.",
            "Universe is limited to up to the configured symbol count from the latest report technical/liquid subsets, not all historical Binance contracts.",
            "Current-symbol selection creates survivorship and selection bias.",
            "Funding is excluded; fees and slippage are fixed assumptions.",
            "Partial TP execution assumes 50/50 exits at exact target prices; real fills can differ.",
            "Sequential trade-R drawdown is not a portfolio drawdown simulation.",
            "A positive historical result would not establish future profitability.",
        ],
    }
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "symbols": len(symbols), "trades": len(all_trades),
        "in_sample": result["walk_forward"]["in_sample"],
        "out_of_sample": result["walk_forward"]["out_of_sample"],
        "oos_double_cost": result["walk_forward"]["out_of_sample_double_cost_stress"],
        "status": oos_status,
    }, ensure_ascii=False))
    return result


if __name__ == "__main__":
    run_backtest()
