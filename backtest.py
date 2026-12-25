#!/usr/bin/env python3
"""Weekly, no-lookahead research benchmark for Binance USD-M Futures.

This is a transparent EMA pullback benchmark, NOT a replay of the live signal
engine and NOT a claim that the production signals are profitable.
"""
import csv
import io
import json
import math
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = "https://data.binance.vision/data/futures/um/daily/klines"
INTERVAL = "1h"
LOOKBACK_DAYS = 30
MAX_SYMBOLS = 12
FEE_PER_SIDE = 0.0005
SLIPPAGE_PER_SIDE = 0.0003
STOP_ATR = 1.5
TARGET_R = 2.0
MAX_HOLD_BARS = 24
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
    """Calculate indicators using candles up to and including each closed bar."""
    highs = [float(r[2]) for r in rows]
    lows = [float(r[3]) for r in rows]
    closes = [float(r[4]) for r in rows]
    e20, e50, e200 = (ema(closes, n) for n in (20, 50, 200))
    tr = []
    for i in range(len(rows)):
        prev = closes[i - 1] if i else closes[i]
        tr.append(max(highs[i] - lows[i], abs(highs[i] - prev), abs(lows[i] - prev)))
    atr = ema(tr, 14)
    gains, losses = [], []
    avg_gain = avg_loss = None
    rsi = [None] * len(rows)
    for i in range(1, len(closes)):
        change = closes[i] - closes[i - 1]
        gains.append(max(change, 0))
        losses.append(max(-change, 0))
        if i == 14:
            avg_gain, avg_loss = sum(gains[-14:]) / 14, sum(losses[-14:]) / 14
        elif i > 14:
            avg_gain = (avg_gain * 13 + max(change, 0)) / 14
            avg_loss = (avg_loss * 13 + max(-change, 0)) / 14
        if avg_gain is not None:
            rsi[i] = 100.0 if avg_loss == 0 else 100 - 100 / (1 + avg_gain / avg_loss)
    return e20, e50, e200, atr, rsi


def simulate_symbol(symbol, rows):
    """Signal on closed bar i; enter at next bar open. Stop wins same-bar ambiguity."""
    if len(rows) < 230:
        return []
    e20, e50, e200, atr, rsi = indicators(rows)
    trades = []
    i = 200
    cost_rate = 2 * (FEE_PER_SIDE + SLIPPAGE_PER_SIDE)
    while i < len(rows) - 1:
        close = float(rows[i][4])
        direction = 0
        if all(x[i] is not None for x in (e20, e50, e200, atr, rsi)):
            if close > e20[i] > e50[i] > e200[i] and 52 <= rsi[i] <= 68 and float(rows[i][3]) <= e20[i] * 1.003:
                direction = 1
            elif close < e20[i] < e50[i] < e200[i] and 32 <= rsi[i] <= 48 and float(rows[i][2]) >= e20[i] * 0.997:
                direction = -1
        if not direction or atr[i] <= 0:
            i += 1
            continue

        entry_i = i + 1
        entry = float(rows[entry_i][1])
        risk = atr[i] * STOP_ATR
        stop = entry - direction * risk
        target = entry + direction * risk * TARGET_R
        exit_price = None
        exit_reason = "TIME"
        exit_i = min(len(rows) - 1, entry_i + MAX_HOLD_BARS)
        for j in range(entry_i, exit_i + 1):
            high, low = float(rows[j][2]), float(rows[j][3])
            stop_hit = low <= stop if direction == 1 else high >= stop
            target_hit = high >= target if direction == 1 else low <= target
            if stop_hit:
                exit_price, exit_reason, exit_i = stop, "SL", j
                break
            if target_hit:
                exit_price, exit_reason, exit_i = target, "TP", j
                break
        if exit_price is None:
            exit_price = float(rows[exit_i][4])
        gross_r = direction * (exit_price - entry) / risk
        # Approximate round-trip taker fees + slippage, converted to initial R.
        net_r = gross_r - cost_rate * entry / risk
        trades.append({
            "symbol": symbol, "direction": "LONG" if direction == 1 else "SHORT",
            "signal_time": int(rows[i][0]), "entry_time": int(rows[entry_i][0]),
            "exit_time": int(rows[exit_i][0]), "entry": entry, "exit": exit_price,
            "exit_reason": exit_reason, "gross_r": round(gross_r, 4),
            "net_r": round(net_r, 4), "cost_r": round(cost_rate * entry / risk, 4),
        })
        i = exit_i + 1
    return trades


def max_drawdown_r(trades):
    equity = peak = max_dd = 0.0
    for trade in trades:
        equity += trade["net_r"]
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    return round(max_dd, 3)


def metrics(trades):
    if not trades:
        return {"trades": 0, "win_rate_pct": None, "expectancy_r": None,
                "profit_factor": None, "max_drawdown_r": 0, "net_r": 0}
    values = [float(t["net_r"]) for t in trades]
    wins = [x for x in values if x > 0]
    losses = [-x for x in values if x < 0]
    gross_win, gross_loss = sum(wins), sum(losses)
    return {
        "trades": len(values),
        "wins": len(wins), "losses": len(losses),
        "win_rate_pct": round(len(wins) / len(values) * 100, 2),
        "expectancy_r": round(sum(values) / len(values), 4),
        "profit_factor": round(gross_win / gross_loss, 3) if gross_loss else (None if not gross_win else "infinite"),
        "max_drawdown_r": max_drawdown_r(trades),
        "net_r": round(sum(values), 3),
    }


def fetch_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Binance-AI-Analyst-Backtest/1.0"})
    with urllib.request.urlopen(req, timeout=25) as response:
        return json.loads(response.read().decode())


def active_symbols():
    # Reuse the live scanner's current USD-M universe. This avoids calling
    # fapi.binance.com directly, which can return HTTP 451 in hosted runners.
    report_path = Path("reports/latest.json")
    if not report_path.exists():
        raise RuntimeError("reports/latest.json is missing; run the market scanner first")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    futures = next((m for m in report.get("markets", [])
                    if m.get("market") == "USD-M Futures"), None)
    if not futures:
        raise RuntimeError("Latest report has no USD-M Futures market data")
    # The live report intentionally omits its full ticker universe to keep the
    # artifact small. Combine its published liquid/watchlist subsets instead.
    pairs = []
    for key in ("highest_volume", "gainers", "losers", "market_opportunities", "early_impulses"):
        pairs.extend(futures.get(key, []))
    unique = {}
    for item in pairs:
        symbol = item.get("symbol", "")
        if symbol.endswith("USDT"):
            old = unique.get(symbol, {})
            merged = dict(old)
            merged.update(item)
            unique[symbol] = merged
    ranked = []
    for symbol, item in unique.items():
        try:
            ranked.append((float(item.get("quote_volume_usdt", 0)), symbol))
        except (TypeError, ValueError):
            pass
    symbols = [s for _, s in sorted(ranked, reverse=True)[:MAX_SYMBOLS]]
    if not symbols:
        raise RuntimeError("No current USD-M USDT symbols found in latest scanner report")
    return symbols

def download_day(symbol, day):
    tag = day.strftime("%Y-%m-%d")
    name = f"{symbol}-{INTERVAL}-{tag}.zip"
    url = f"{BASE}/{symbol}/{INTERVAL}/{name}"
    req = urllib.request.Request(url, headers={"User-Agent": "Binance-AI-Analyst-Backtest/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=25) as response:
            archive = zipfile.ZipFile(io.BytesIO(response.read()))
        with archive.open(archive.namelist()[0]) as stream:
            result = []
            for row in csv.reader(io.TextIOWrapper(stream, encoding="utf-8")):
                if len(row) >= 6 and row[0].isdigit():
                    result.append(row)
            return symbol, result
    except Exception:
        return symbol, []


def load_history(symbols):
    today = datetime.now(timezone.utc).date()
    days = [today - timedelta(days=n) for n in range(1, LOOKBACK_DAYS + 1)]
    jobs = [(s, d) for s in symbols for d in days]
    grouped = {s: [] for s in symbols}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(download_day, s, d) for s, d in jobs]
        for future in as_completed(futures):
            symbol, rows = future.result()
            grouped[symbol].extend(rows)
    clean = {}
    for symbol, rows in grouped.items():
        unique = {}
        for row in rows:
            try:
                unique[int(row[0])] = row
            except (ValueError, IndexError):
                continue
        clean[symbol] = [unique[k] for k in sorted(unique)]
    return clean


def run_backtest():
    symbols = active_symbols()
    history = load_history(symbols)
    all_trades, coverage = [], {}
    for symbol, rows in history.items():
        trades = simulate_symbol(symbol, rows)
        all_trades.extend(trades)
        coverage[symbol] = {"candles": len(rows), "trades": len(trades)}
    all_trades.sort(key=lambda t: t["entry_time"])
    if all_trades:
        split_index = max(1, min(len(all_trades) - 1, int(len(all_trades) * 0.7))) if len(all_trades) > 1 else 1
        split_time = all_trades[split_index]["entry_time"] if len(all_trades) > 1 else None
        train = [t for t in all_trades if split_time is not None and t["entry_time"] < split_time]
        test = [t for t in all_trades if split_time is not None and t["entry_time"] >= split_time]
    else:
        split_time, train, test = None, [], []
    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "engine": "ema_pullback_benchmark_v1",
        "classification": "RESEARCH_BENCHMARK_NOT_LIVE_STRATEGY_VALIDATION",
        "market": "Binance USD-M USDT perpetual futures",
        "lookback_days": LOOKBACK_DAYS, "symbols_requested": len(symbols),
        "symbols_with_usable_history": sum(1 for x in history.values() if len(x) >= 230),
        "symbols": coverage, "candles_per_symbol": "1h; only completed daily archive candles",
        "execution_model": {
            "signal": "closed 1h candle; entry at next candle open",
            "stop": f"{STOP_ATR} x ATR(14)", "target": f"{TARGET_R}R",
            "max_holding_bars": MAX_HOLD_BARS,
            "same_candle_stop_and_target": "conservatively count stop first",
            "fees_per_side_pct": FEE_PER_SIDE * 100,
            "slippage_per_side_pct": SLIPPAGE_PER_SIDE * 100,
            "funding": "excluded; results are not funding-adjusted",
            "position_sizing": "one independent 1R risk unit per trade; no portfolio leverage simulation",
        },
        "walk_forward": {
            "method": "chronological 70/30 split by trade entry timestamp; no random shuffle",
            "split_entry_time": split_time,
            "in_sample": metrics(train), "out_of_sample": metrics(test),
            "minimum_oos_trades_for_interpretation": MIN_OOS_TRADES,
            "status": "INSUFFICIENT_SAMPLE" if len(test) < MIN_OOS_TRADES else "MEASURABLE_BUT_NOT_GUARANTEED",
        },
        "all_period": metrics(all_trades),
        "trade_log": all_trades[-500:],
        "limitations": [
            "This benchmark is not the production scanner's signal logic and cannot validate its adaptive score.",
            "The sample is limited to symbols surfaced in the live report's highest-volume, gainers, losers, and watchlist subsets; it is not the full historical universe.",
            "Funding is excluded; fee and slippage assumptions are fixed approximations.",
            "Historical survivorship bias exists because the symbol list is selected from today's active contracts.",
            "Same-candle stop/target ambiguity is resolved conservatively in favor of the stop.",
            "A positive backtest does not establish future profitability.",
        ],
    }
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"symbols": len(symbols), "with_history": result["symbols_with_usable_history"],
                      "trades": len(all_trades), "oos": result["walk_forward"]["out_of_sample"],
                      "status": result["walk_forward"]["status"]}, ensure_ascii=False))
    return result


if __name__ == "__main__":
    run_backtest()
