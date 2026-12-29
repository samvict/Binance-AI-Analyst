"""Persistent outcome tracking for experimental MACD+EMA WATCH setups."""
from datetime import datetime, timezone

MAX_SETUPS = 2000
TIMEOUT_HOURS = 72


def _r_multiple(setup, price):
    entry = float(setup["entry"])
    risk = abs(entry - float(setup["stop_loss"]))
    if risk <= 0:
        return 0.0
    signed = 1.0 if setup["direction"] == "LONG" else -1.0
    return (float(price) - entry) * signed / risk


def _hit(setup, high, low, level, kind):
    level = float(level)
    if setup["direction"] == "LONG":
        return high >= level if kind == "target" else low <= level
    return low <= level if kind == "target" else high >= level


def update_journal(journal, fresh_setups, technical_indicators, now=None):
    """Add new setups, resolve them on later closed candles, and return metrics.

    Position model: 50% exits at TP1, 50% at TP2. If SL and a target
    are both inside one candle, SL is assumed first (conservative).
    """
    now = now or datetime.now(timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    setups = journal.setdefault("setups", [])
    by_symbol = {x.get("symbol"): x for x in technical_indicators if x.get("symbol")}

    # Evaluate existing setups only against a candle that closed after entry.
    for setup in setups:
        if setup.get("status") != "OPEN":
            continue
        market = by_symbol.get(setup.get("symbol"))
        if not market:
            continue
        # Do not mix candles from different exchanges when evaluating a setup.
        signal_source = setup.get("data_source")
        current_source = market.get("kline_data_source")
        if signal_source and current_source and signal_source != current_source:
            continue
        candle_open = int(market.get("candle_open_time") or 0)
        candle_close = int(market.get("candle_close_time") or candle_open + 3_599_999)
        entry_close = int(setup.get("signal_candle_close_ms") or 0)
        if candle_close <= entry_close or candle_close <= int(setup.get("last_evaluated_close_ms") or entry_close):
            continue
        bar = market.get("last_candle") or {}
        try:
            high, low, close = float(bar["high"]), float(bar["low"]), float(bar["close"])
        except (KeyError, TypeError, ValueError):
            continue
        stop_hit = _hit(setup, high, low, setup["stop_loss"], "stop")
        tp1_hit = _hit(setup, high, low, setup["take_profit_1"], "target")
        tp2_hit = _hit(setup, high, low, setup["take_profit_2"], "target")

        setup["last_evaluated_close_ms"] = candle_close
        if stop_hit and (tp1_hit or tp2_hit):
            setup.update(status="SL", result_r=-1.0, resolved_at_ms=candle_close,
                         resolution_note="SL і TP в одній свічці: консервативно зараховано SL першим")
        elif stop_hit:
            if setup.get("tp1_hit"):
                setup.update(status="SL_AFTER_TP1", result_r=0.25, resolved_at_ms=candle_close)
            else:
                setup.update(status="SL", result_r=-1.0, resolved_at_ms=candle_close)
        elif tp2_hit:
            setup.update(status="TP2", tp1_hit=True, result_r=2.0, resolved_at_ms=candle_close)
        elif tp1_hit and not setup.get("tp1_hit"):
            setup["tp1_hit"] = True
            setup["tp1_hit_at_ms"] = candle_close
            setup["result_r"] = 0.75
        if setup.get("status") == "OPEN" and candle_close - entry_close >= TIMEOUT_HOURS * 3_600_000:
            setup.update(status="TIMEOUT", result_r=round(_r_multiple(setup, close), 4),
                         exit_price=close, resolved_at_ms=candle_close)

    # Add unique WATCH setups after evaluating the current candle.
    known = {x.get("setup_id") for x in setups}
    for candidate in fresh_setups:
        if candidate.get("status") != "WATCH":
            continue
        symbol = candidate.get("symbol")
        candle_open = int(candidate.get("candle_open_time") or 0)
        setup_id = f"{symbol}:{candle_open}:{candidate.get('direction')}"
        if not symbol or not candle_open or setup_id in known:
            continue
        entry_close = candle_open + 3_599_999
        setups.append({
            "setup_id": setup_id,
            "symbol": symbol,
            "direction": candidate["direction"],
            "data_source": candidate.get("data_source", "unknown"),
            "signal_candle_open_ms": candle_open,
            "signal_candle_close_ms": entry_close,
            "created_at": now.isoformat(),
            "entry": float(candidate["entry"]),
            "stop_loss": float(candidate["stop_loss"]),
            "take_profit_1": float(candidate["take_profit_1"]),
            "take_profit_2": float(candidate["take_profit_2"]),
            "status": "OPEN",
            "tp1_hit": False,
            "result_r": None,
        })
        known.add(setup_id)

    if len(setups) > MAX_SETUPS:
        resolved = [x for x in setups if x.get("status") != "OPEN"]
        open_rows = [x for x in setups if x.get("status") == "OPEN"]
        setups[:] = (resolved[-(MAX_SETUPS - len(open_rows)):] if len(open_rows) < MAX_SETUPS else []) + open_rows[-MAX_SETUPS:]

    resolved = [x for x in setups if x.get("status") != "OPEN" and x.get("result_r") is not None]
    wins = sum(float(x["result_r"]) > 0 for x in resolved)
    losses = sum(float(x["result_r"]) < 0 for x in resolved)
    total_r = sum(float(x["result_r"]) for x in resolved)
    return {
        "status": "available",
        "total_setups": len(setups),
        "open": sum(x.get("status") == "OPEN" for x in setups),
        "resolved": len(resolved),
        "wins": wins,
        "losses": losses,
        "win_rate_pct": round(wins / len(resolved) * 100, 1) if resolved else None,
        "total_r": round(total_r, 3),
        "average_r": round(total_r / len(resolved), 3) if resolved else None,
        "timeout_hours": TIMEOUT_HOURS,
        "position_model": "50% TP1 / 50% TP2",
        "same_candle_policy": "SL first",
        "recent_results": [
            {"symbol": x["symbol"], "direction": x["direction"], "status": x["status"],
             "result_r": x["result_r"]}
            for x in resolved[-10:]
        ],
    }
