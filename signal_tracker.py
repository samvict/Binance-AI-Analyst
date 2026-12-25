#!/usr/bin/env python3
"""Track confirmed Futures setups against later 15m candles from Binance public archives."""
import csv
import io
import json
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPORT = Path("reports/latest.json")
JOURNAL = Path("reports/signal_journal.json")
HORIZONS = (1, 4, 12, 24)
TIMEOUT = 18


def download_15m_archive(symbol, day):
    tag = day.strftime("%Y-%m-%d")
    name = f"{symbol}-15m-{tag}.zip"
    url = (
        "https://data.binance.vision/data/futures/um/daily/klines/"
        f"{symbol}/15m/{name}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Binance-AI-Analyst/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
            archive = zipfile.ZipFile(io.BytesIO(response.read()))
        with archive.open(archive.namelist()[0]) as stream:
            rows = csv.reader(io.TextIOWrapper(stream, encoding="utf-8"))
            result = []
            for row in rows:
                try:
                    if len(row) >= 6 and row[0].isdigit():
                        result.append({
                            "time": int(row[0]),
                            "high": float(row[2]),
                            "low": float(row[3]),
                            "close": float(row[4]),
                        })
                except (ValueError, IndexError):
                    continue
            return result
    except (urllib.error.HTTPError, urllib.error.URLError, zipfile.BadZipFile, OSError):
        return None


def evaluate(signal, candles, horizon_hours):
    signal_ms = int(signal["signal_time"])
    end_ms = signal_ms + horizon_hours * 60 * 60 * 1000
    # Start immediately after the confirmed 15m signal candle to avoid counting price action
    # that occurred before the 15m signal candle closed.
    start_ms = signal_ms
    window = [c for c in candles if start_ms <= c["time"] and c["time"] + 900_000 <= end_ms]
    if not window:
        return None

    direction = signal["direction"]
    stop = float(signal["stop_loss"])
    tp1 = float(signal["take_profit_1"])
    tp2 = float(signal["take_profit_2"])
    first_target_hit = False

    for candle in window:
        if direction == "LONG":
            stop_hit = candle["low"] <= stop
            tp1_hit = candle["high"] >= tp1
            tp2_hit = candle["high"] >= tp2
        else:
            stop_hit = candle["high"] >= stop
            tp1_hit = candle["low"] <= tp1
            tp2_hit = candle["low"] <= tp2

        # If stop and a target are both inside the same 15m candle,
        # assume the stop was hit first (conservative; intrahour order unknown).
        # If TP1 was reached on an earlier candle, the remaining half is still
        # stopped at the original SL; report the mixed outcome, not a full TP1 win.
        if stop_hit:
            result = "TP1+SL" if first_target_hit else "SL"
            return {"result": result, "evaluated_at": int(time.time() * 1000)}
        if tp2_hit:
            return {"result": "TP2", "evaluated_at": int(time.time() * 1000)}
        if tp1_hit:
            first_target_hit = True

    last = window[-1]["close"]
    entry = float(signal["entry_reference"])
    move_pct = ((last / entry) - 1) * 100
    if direction == "SHORT":
        move_pct = -move_pct
    return {
        "result": "TP1" if first_target_hit else "OPEN",
        "price_at_horizon": last,
        "move_pct": round(move_pct, 4),
        "evaluated_at": int(time.time() * 1000),
    }


def main():
    report = json.loads(REPORT.read_text(encoding="utf-8"))
    futures = next(
        (m for m in report.get("markets", []) if m.get("market") == "USD-M Futures"),
        {},
    )
    state = json.loads(JOURNAL.read_text(encoding="utf-8")) if JOURNAL.exists() else {
        "version": 1, "signals": []
    }
    signals = state.setdefault("signals", [])
    known = {x.get("id") for x in signals}

    # Only fully closed 15m LONG/SHORT setups enter the performance sample.
    for setup in futures.get("entry_setups", []):
        if setup.get("signal") not in ("LONG", "SHORT") or not setup.get("candle_15m_closed"):
            continue
        signal_id = ":".join((
            str(setup.get("symbol", "")),
            str(setup.get("direction", "")),
            str(setup.get("candle_15m_open_time", "")),
        ))
        if signal_id in known:
            continue
        signals.append({
            "id": signal_id,
            "symbol": setup["symbol"],
            "direction": setup["direction"],
            "signal": setup["signal"],
            "signal_time": int(setup["candle_15m_open_time"]) + 900_000,
            "candle_15m_open_time": int(setup["candle_15m_open_time"]),
            "entry_reference": float(setup["entry_reference"]),
            "stop_loss": float(setup["stop_loss"]),
            "take_profit_1": float(setup["take_profit_1"]),
            "take_profit_2": float(setup["take_profit_2"]),
            "confidence_score": setup.get("confidence_score"),
            "base_technical_score": setup.get("base_technical_score"),
            "adaptive_score_adjustments": setup.get("adaptive_score_adjustments", {}),
            "historical_performance": setup.get("historical_performance", {}),
            "rsi_1h": setup.get("rsi_1h"),
            "volume_vs_20h_avg": setup.get("volume_vs_20h_avg"),
            "reasons": setup.get("reasons", []),
            "evaluations": {},
            "lifecycle": "ACTIVE",
            "lifecycle_updated_at": datetime.now(timezone.utc).isoformat(),
        })
        known.add(signal_id)

    # Monitor current observed price against the original scenario levels.
    # This is a last-price check, not a claim about intrabar execution order.
    current_indicators = {
        x.get("symbol"): x for x in futures.get("technical_indicators", [])
    }
    lifecycle_changes = []
    for signal in signals:
        ind = current_indicators.get(signal.get("symbol"), {})
        price = ind.get("last_price") or ind.get("close")
        if price is None:
            continue
        price = float(price)
        direction = signal.get("direction")
        had_lifecycle_state = "lifecycle" in signal
        old_status = signal.get("lifecycle", "ACTIVE")
        if old_status in ("TP2_PRICE_TOUCHED", "SL_PRICE_TOUCHED"):
            continue
        stop = float(signal["stop_loss"])
        tp1 = float(signal["take_profit_1"])
        tp2 = float(signal["take_profit_2"])
        ema200 = float(ind.get("ema_200") or 0)
        if direction == "LONG":
            if price <= stop:
                status = "SL_PRICE_TOUCHED"
            elif price >= tp2:
                status = "TP2_PRICE_TOUCHED"
            elif price >= tp1:
                status = "TP1_PRICE_TOUCHED"
            elif ema200 and price < ema200:
                status = "THESIS_WEAKENED"
            else:
                status = "ACTIVE"
        else:
            if price >= stop:
                status = "SL_PRICE_TOUCHED"
            elif price <= tp2:
                status = "TP2_PRICE_TOUCHED"
            elif price <= tp1:
                status = "TP1_PRICE_TOUCHED"
            elif ema200 and price > ema200:
                status = "THESIS_WEAKENED"
            else:
                status = "ACTIVE"
        if old_status == "TP1_PRICE_TOUCHED" and status in ("ACTIVE", "THESIS_WEAKENED"):
            status = old_status
        signal["last_observed_price"] = price
        signal["last_observed_at"] = datetime.now(timezone.utc).isoformat()
        if status != old_status:
            signal["lifecycle"] = status
            signal["lifecycle_updated_at"] = datetime.now(timezone.utc).isoformat()
            if had_lifecycle_state:
                lifecycle_changes.append({
                    "id": signal.get("id"), "symbol": signal.get("symbol"),
                    "direction": direction, "from": old_status, "to": status,
                    "price": price,
                })

    state["lifecycle_changes"] = lifecycle_changes
    now = datetime.now(timezone.utc)
    today = now.date()
    archive_cache = {}
    attempts = 0
    for signal in signals:
        signal_dt = datetime.fromtimestamp(signal["signal_time"] / 1000, timezone.utc)
        for horizon in HORIZONS:
            key = f"{horizon}h"
            if key in signal["evaluations"]:
                continue
            horizon_end = signal_dt + timedelta(hours=horizon)
            if now < horizon_end:
                continue
            # Binance publishes complete daily archives after the UTC day ends.
            if horizon_end.date() >= today:
                continue
            first_day = signal_dt.date()
            last_day = (horizon_end - timedelta(milliseconds=1)).date()
            dates = []
            day = first_day
            while day <= last_day:
                dates.append(day)
                day += timedelta(days=1)
            candles = []
            unavailable = False
            for day in dates:
                cache_key = (signal["symbol"], day.isoformat())
                if cache_key not in archive_cache:
                    archive_cache[cache_key] = download_15m_archive(signal["symbol"], day)
                    attempts += 1
                rows = archive_cache[cache_key]
                if rows is None:
                    unavailable = True
                    break
                candles.extend(rows)
            if unavailable:
                continue
            outcome = evaluate(signal, candles, horizon)
            if outcome:
                signal["evaluations"][key] = outcome

    # Keep a bounded history to control repository size; retain the newest 500.
    signals.sort(key=lambda x: x["signal_time"])
    state["signals"] = signals[-500:]
    state["updated_at"] = datetime.now(timezone.utc).isoformat()
    JOURNAL.parent.mkdir(exist_ok=True)
    JOURNAL.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    summary = {}
    for horizon in HORIZONS:
        key = f"{horizon}h"
        evaluated = [s["evaluations"][key]["result"] for s in state["signals"] if key in s.get("evaluations", {})]
        wins = sum(1 for result in evaluated if result in ("TP1", "TP2"))
        losses = evaluated.count("SL")
        partial_stopouts = evaluated.count("TP1+SL")
        closed_decisions = wins + losses + partial_stopouts
        summary[key] = {
            "evaluated": len(evaluated),
            "wins": wins,
            "stops": losses,
            "partial_stopouts": partial_stopouts,
            "open": evaluated.count("OPEN"),
            # Mixed TP1 + original-SL outcomes are included in the denominator,
            # but are not mislabeled as full wins or full losses.
            "win_rate_pct": round(wins / closed_decisions * 100, 1) if closed_decisions else None,
        }
    state["summary"] = summary
    JOURNAL.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Signal journal: {len(state['signals'])} signals; archive downloads this run: {attempts}")
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
