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



def _adx(candles, period=14):
    if len(candles) < 2*period+1: return None
    tr=[]; pdm=[]; mdm=[]
    for a,b in zip(candles,candles[1:]):
        up=b["high"]-a["high"]; down=a["low"]-b["low"]
        tr.append(max(b["high"]-b["low"],abs(b["high"]-a["close"]),abs(b["low"]-a["close"])))
        pdm.append(up if up>down and up>0 else 0.0)
        mdm.append(down if down>up and down>0 else 0.0)
    t,p,m=sum(tr[:period]),sum(pdm[:period]),sum(mdm[:period]); dx=[]
    for i in range(period,len(tr)):
        t+=tr[i]-t/period; p+=pdm[i]-p/period; m+=mdm[i]-m/period
        pi,mi=(100*p/t,100*m/t) if t else (0,0)
        dx.append(100*abs(pi-mi)/(pi+mi) if pi+mi else 0)
    if len(dx)<period: return None
    out=sum(dx[:period])/period
    for x in dx[period:]: out=(out*(period-1)+x)/period
    return out


def _stoch_rsi(values, period=14, smooth=3):
    r=[x for x in _rsi(values,period) if x is not None]
    if len(r)<period+smooth+1: return None
    raw=[]
    for i in range(period-1,len(r)):
        w=r[i-period+1:i+1]; lo,hi=min(w),max(w)
        raw.append((r[i]-lo)/(hi-lo) if hi>lo else 0.5)
    return {"k":sum(raw[-smooth:])/smooth,"d":sum(raw[-smooth-1:-1])/smooth}


def _zone_ok(zone,direction,price):
    if not isinstance(zone,dict): return False
    try:
        lo,hi=sorted((float(zone["low"]),float(zone["high"])))
        expected="BULLISH" if direction=="LONG" else "BEARISH"
        return zone.get("direction")==expected and lo*0.985<=price<=hi*1.015
    except (KeyError,TypeError,ValueError): return False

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

    adx = _adx(candles)
    stoch = _stoch_rsi(closes)
    obv=[0.0]
    for i in range(1,len(candles)):
        obv.append(obv[-1]+(volumes[i] if closes[i]>closes[i-1] else -volumes[i] if closes[i]<closes[i-1] else 0))
    obv_recent,obv_prior=obv[-1]-obv[-6],obv[-6]-obv[-11]
    obv_ok=obv_recent>obv_prior if direction=="LONG" else obv_recent<obv_prior
    ctx=context or {}; delta=ctx.get("taker_delta_usdt_sample")
    try: delta_ok=delta is not None and (float(delta)>0 if direction=="LONG" else float(delta)<0)
    except (TypeError,ValueError): delta_ok=False
    oi,funding=ctx.get("open_interest_change_24h_pct"),ctx.get("funding_rate_pct")
    try: positioning_ok=oi is not None and funding is not None and float(oi)>0 and (float(funding)<0 if direction=="LONG" else float(funding)>0)
    except (TypeError,ValueError): positioning_ok=False
    vp=ctx.get("volume_profile") or {}
    try: profile_ok=vp.get("status")=="available" and (last["close"]>float(vp["val"]) if direction=="LONG" else last["close"]<float(vp["vah"]))
    except (KeyError,TypeError,ValueError): profile_ok=False
    sm=ctx.get("smart_money") or {}
    structure_ok=_zone_ok(sm.get("order_block"),direction,last["close"]) or _zone_ok(sm.get("fair_value_gap"),direction,last["close"])
    # EMA50/EMA200/VWAP/ADX are correlated evidence and count as one trend group.
    trend_price=last["close"]>e200 if direction=="LONG" else last["close"]<e200
    trend_fast=(last["close"]>e50 if direction=="LONG" else last["close"]<e50) or (vwap is not None and (last["close"]>vwap if direction=="LONG" else last["close"]<vwap))
    trend_ok=bool(trend_price and trend_fast and adx is not None and adx>=18)
    stoch_ok=bool(stoch and (stoch["k"]>stoch["d"] if direction=="LONG" else stoch["k"]<stoch["d"]))
    momentum_ok=bool(stoch_ok or divergence or squeeze)
    volume_ok=bool(obv_ok or profile_ok)
    derivatives_ok=bool(delta_ok or positioning_ok)
    groups={"liquidity_structure":bool(structure_ok),"trend":trend_ok,"volume_profile":volume_ok,"momentum_volatility":momentum_ok,"derivatives_positioning":derivatives_ok}
    confirmed_groups=sum(groups.values())
    confirmations={"trend_group":trend_ok,"adx_14":round(adx,2) if adx is not None else None,
        "obv":bool(obv_ok),"volume_profile":bool(profile_ok),"stoch_rsi":({k:round(v,3) for k,v in stoch.items()} if stoch else None),
        "rsi_divergence":bool(divergence),"bollinger_squeeze":bool(squeeze),"smart_money_zone":bool(structure_ok),
        "sampled_delta":bool(delta_ok),"oi_funding_positioning":bool(positioning_ok)}
    score=min(100,35+(15 if volume_ratio>=1.15 else 0)+12*confirmed_groups)
    if volume_ratio<1.15 or confirmed_groups<2 or score<58:
        return {"status":"rejected_confirmation","timeframe":"1h","direction":direction,"volume_ratio":round(volume_ratio,2),
            "confirmation_groups":groups,"confirmation_group_count":confirmed_groups,"confirmations":confirmations,"score":score}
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
        "score": score, "volume_ratio": round(volume_ratio, 2),
        "atr": round(atr, 10), "vwap_24h": round(vwap, 10) if vwap else None,
        "ema50": round(e50, 10), "ema200": round(e200, 10),
        "bollinger_squeeze": squeeze, "rsi_divergence": divergence,
        "confirmations": confirmations, "confirmation_groups": groups, "confirmation_group_count": confirmed_groups, "adx_14": confirmations["adx_14"], "stoch_rsi": confirmations["stoch_rsi"], "obv_confirmation": bool(obv_ok),
        "volume_profile": ctx.get("volume_profile", {}),
        "signal_candle_open_time": last["open_time"], "signal_candle_close_time": last["close_time"],
        "signal_time": last["close_time"] + 1,
        "note": "Experimental WATCH only. Closed 1h sweep/reclaim, >=1.15x volume and >=2 independent confirmation groups; correlated trend measures count once. Missing external data is neutral.",
    }
