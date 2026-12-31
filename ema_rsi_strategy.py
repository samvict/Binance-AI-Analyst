"""EMA Alignment + RSI Rising: isolated LONG/SHORT Futures WATCH experiment."""
import time

def ema_series(values, period):
    if len(values) < period: return [None] * len(values)
    alpha=2.0/(period+1); result=[None]*(period-1); value=sum(values[:period])/period
    result.append(value)
    for item in values[period:]:
        value=item*alpha+value*(1-alpha); result.append(value)
    return result

def rsi_series(closes, period=14):
    result=[None]*len(closes)
    if len(closes)<=period: return result
    changes=[closes[i]-closes[i-1] for i in range(1,len(closes))]
    gain=sum(max(x,0.0) for x in changes[:period])/period
    loss=sum(max(-x,0.0) for x in changes[:period])/period
    def value(g,l):
        if l==0: return 100.0 if g>0 else 50.0
        return 100.0-100.0/(1.0+g/l)
    result[period]=value(gain,loss)
    for i in range(period+1,len(closes)):
        change=changes[i-1]
        gain=(gain*(period-1)+max(change,0.0))/period
        loss=(loss*(period-1)+max(-change,0.0))/period
        result[i]=value(gain,loss)
    return result

def _closed_candles(rows, now_ms):
    candles=[]
    for row in rows or []:
        try:
            if len(row)<6: continue
            opened=int(row[0]); closed=int(row[6]) if len(row)>6 else opened+3599999
            if closed>=now_ms: continue
            candles.append({"open_time":opened,"close_time":closed,"open":float(row[1]),
                "high":float(row[2]),"low":float(row[3]),"close":float(row[4]),"volume":float(row[5])})
        except (TypeError,ValueError,IndexError): continue
    candles.sort(key=lambda x:x["open_time"])
    unique={x["open_time"]:x for x in candles}
    return [unique[k] for k in sorted(unique)]


def btc_follow_metrics(rows, btc_rows, window=72, max_lag=3):
    """Measure whether an asset's hourly returns follow BTC, using aligned closed candles."""
    if not rows or not btc_rows:
        return {"status": "unavailable", "reason": "BTC or asset candles missing"}
    def returns(source):
        # analyze_ema_rsi passes its already-normalized candle dictionaries,
        # while the standalone helper/tests and backfill callers pass Binance rows.
        if source and isinstance(source[0], dict):
            now_ms = int(time.time() * 1000)
            clean = sorted(
                (c for c in source if int(c.get("close_time", 0)) < now_ms),
                key=lambda c: int(c["open_time"]),
            )
        else:
            clean = _closed_candles(source, int(time.time()*1000))
        values = {}
        for previous, current in zip(clean, clean[1:]):
            if previous["close"] > 0 and current["close"] > 0:
                values[current["open_time"]] = current["close"] / previous["close"] - 1.0
        return values
    asset_ret, btc_ret = returns(rows), returns(btc_rows)
    if not asset_ret or not btc_ret:
        return {"status": "insufficient_history"}
    def corr_beta(lag):
        pairs = [(asset_ret[t], btc_ret.get(t - lag * 3600000)) for t in sorted(asset_ret)
                 if btc_ret.get(t - lag * 3600000) is not None]
        pairs = pairs[-window:]
        if len(pairs) < min(48, window):
            return None, None, len(pairs)
        xs, ys = [p[0] for p in pairs], [p[1] for p in pairs]
        mx, my = sum(xs)/len(xs), sum(ys)/len(ys)
        vx = sum((x-mx)**2 for x in xs); vy = sum((y-my)**2 for y in ys)
        if vx <= 1e-18 or vy <= 1e-18:
            return None, None, len(pairs)
        covariance = sum((x-mx)*(y-my) for x,y in pairs)
        return covariance / (vx*vy)**0.5, covariance / vy, len(pairs)
    corr0, beta0, count = corr_beta(0)
    lag_values = [(lag, corr_beta(lag)[0]) for lag in range(max_lag + 1)]
    valid = [(lag, value) for lag, value in lag_values if value is not None]
    if corr0 is None or not valid:
        return {"status": "insufficient_history", "observations": count}
    best_lag, best_corr = max(valid, key=lambda item: item[1])
    return {"status": "available", "window_hours": window, "observations": count,
        "correlation_0h": round(corr0, 4), "beta_0h": round(beta0, 4),
        "best_follow_lag_hours": best_lag, "best_follow_correlation": round(best_corr, 4),
        "lagged_follower": bool(best_lag > 0 and best_corr >= 0.5 and best_corr - corr0 >= 0.05),
        "lag_correlations": {str(lag): (round(value, 4) if value is not None else None)
                             for lag, value in lag_values}}

def analyze_ema_rsi(rows, now_ms=None, btc_rows=None):
    """Closed 1H close above/below all EMAs and RSI14 rising/falling by one bar.

    EMA stack order, multi-bar RSI persistence and volume are diagnostics only.
    """
    now_ms=int(now_ms if now_ms is not None else time.time()*1000)
    candles=_closed_candles(rows,now_ms)
    if len(candles)<200:
        return {"strategy":"EMA ALIGNMENT + RSI RISING","status":"insufficient_history",
                "timeframe":"1h","candles":len(candles),"required_candles":200}
    closes=[x["close"] for x in candles]; highs=[x["high"] for x in candles]; lows=[x["low"] for x in candles]
    e20,e50,e200=(ema_series(closes,n) for n in (20,50,200)); rsi=rsi_series(closes,14)
    if any(x[-1] is None for x in (e20,e50,e200,rsi)) or rsi[-2] is None:
        return {"strategy":"EMA ALIGNMENT + RSI RISING","status":"insufficient_history",
                "timeframe":"1h","candles":len(candles),"required_candles":200}
    close=closes[-1]
    long_align=close>e20[-1] and close>e50[-1] and close>e200[-1]
    short_align=close<e20[-1] and close<e50[-1] and close<e200[-1]
    rising=rsi[-1]>rsi[-2]; falling=rsi[-1]<rsi[-2]
    direction="LONG" if long_align and rising else "SHORT" if short_align and falling else None
    diag={
        "rsi_change_1":round(rsi[-1]-rsi[-2],4),
        "rsi_rising_2":bool(rsi[-1]>rsi[-2]>rsi[-3]) if rsi[-3] is not None else False,
        "rsi_rising_3":bool(rsi[-1]>rsi[-2]>rsi[-3]>rsi[-4]) if all(x is not None for x in rsi[-4:]) else False,
        "rsi_falling_2":bool(rsi[-1]<rsi[-2]<rsi[-3]) if rsi[-3] is not None else False,
        "rsi_falling_3":bool(rsi[-1]<rsi[-2]<rsi[-3]<rsi[-4]) if all(x is not None for x in rsi[-4:]) else False,
        "ema_stack_aligned":bool(e20[-1]>e50[-1]>e200[-1] if long_align else e20[-1]<e50[-1]<e200[-1] if short_align else False)
    }
    btc_follow = btc_follow_metrics(candles, btc_rows) if btc_rows else {"status":"unavailable","reason":"BTC candles not supplied"}
    common={"strategy":"EMA ALIGNMENT + RSI RISING","timeframe":"1h","candles":len(candles),"close":round(close,10),"btc_follow":btc_follow,
        "ema20":round(e20[-1],10),"ema50":round(e50[-1],10),"ema200":round(e200[-1],10),
        "rsi14":round(rsi[-1],2),"diagnostics":diag,
        "signal_candle_open_time":candles[-1]["open_time"],
        "signal_candle_close_time":candles[-1]["close_time"]}
    if not direction: return {**common,"status":"no_setup"}
    trs=[max(highs[i]-lows[i],abs(highs[i]-closes[i-1]),abs(lows[i]-closes[i-1])) for i in range(1,len(candles))]
    atr=sum(trs[-14:])/14 if len(trs)>=14 else 0.0
    if atr<=0 or close<=0: return {"strategy":"EMA ALIGNMENT + RSI RISING","status":"invalid_risk_data","direction":direction}
    sign=1 if direction=="LONG" else -1
    structural=close-(min(lows[-10:])-0.1*atr) if direction=="LONG" else (max(highs[-10:])+0.1*atr)-close
    risk=structural if 0.8*atr<=structural<=2.5*atr else 1.5*atr
    return {**common,"status":"WATCH","direction":direction,"entry":round(close,10),
        "stop_loss":round(close-sign*risk,10),"take_profit_1":round(close+sign*1.5*risk,10),
        "take_profit_2":round(close+sign*2.5*risk,10),"risk_pct":round(risk/close*100,3),
        "risk_atr":round(risk/atr,3),"risk_reward_tp1":"1:1.5","risk_reward_tp2":"1:2.5",
        "rsi_previous":round(rsi[-2],2),"atr14":round(atr,10),
        "signal_time":candles[-1]["close_time"]+1,
        "note":"Isolated experimental WATCH only; closed 1H candle, close above/below all EMA20/50/200 and RSI14 rising/falling. EMA stack order and 2/3-bar RSI persistence are diagnostics, not filters."}
