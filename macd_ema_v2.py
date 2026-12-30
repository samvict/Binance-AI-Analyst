"""Isolated MACD+EMA v2 filter diagnostics. WATCH-only; never changes v1."""
from macd_ema_strategy import analyze_macd_ema, _ema


def _values(rows, minimum):
    out=[]
    for row in rows or []:
        try:
            if len(row)>=7:
                out.append((float(row[2]),float(row[3]),float(row[4])))
        except (TypeError,ValueError,IndexError):
            pass
    return out if len(out)>=minimum else []


def analyze_macd_ema_v2(rows, four_hour_rows=None, daily_rows=None, min_volume_ratio=1.10, nearby_levels=None):
    base=analyze_macd_ema(rows,min_volume_ratio=min_volume_ratio)
    if base.get("status")!="WATCH":
        return {"version":"v2","status":"v1_no_candidate","v1_status":base.get("status")}
    h1=_values(rows,200); h4=_values(four_hour_rows,50); d1=_values(daily_rows,50)
    if not h1 or not h4 or not d1:
        return {"version":"v2","status":"insufficient_mtf_history",
                "available":{"1h":len(h1),"4h":len(h4),"1d":len(d1)},"required":{"1h":200,"4h":50,"1d":50}}
    direction=base["direction"]; sign=1 if direction=="LONG" else -1
    closes=[x[2] for x in h1]; highs=[x[0] for x in h1]; lows=[x[1] for x in h1]
    e21=_ema(closes,21); e200=_ema(closes,200)
    slope=(e200[-1]/e200[-11]-1)*100 if e200[-11] else 0
    crosses=sum((closes[i-1]-e200[i-1])*(closes[i]-e200[i])<0 for i in range(-20,-1))
    trs=[max(highs[i]-lows[i],abs(highs[i]-closes[i-1]),abs(lows[i]-closes[i-1])) for i in range(1,len(closes))]
    atr=sum(trs[-14:])/14 if len(trs)>=14 else 0
    hist_ratio=abs(float(base.get("macd_histogram") or 0))/atr if atr else 0
    def aligned(series, fast_n, slow_n):
        c=[x[2] for x in series]; fast=_ema(c,fast_n); slow=_ema(c,slow_n)
        return c[-1]>fast[-1]>slow[-1] if direction=="LONG" else c[-1]<fast[-1]<slow[-1]
    h4_ok=aligned(h4,20,50); d1_ok=aligned(d1,20,50)
    touched=any(lows[i]<=e21[i]*1.003 and highs[i]>=e21[i]*0.997 for i in range(-7,-1))
    reclaimed=closes[-1]>e21[-1] if direction=="LONG" else closes[-1]<e21[-1]
    reasons=[]
    adverse_level_block = False
    for level in nearby_levels or []:
        try:
            level_type = str(level.get("type", "")).lower()
            distance_pct = float(level.get("distance_pct", 999))
            adverse_type = "resistance" if direction == "LONG" else "support"
            if level_type == adverse_type and distance_pct <= 0.5:
                adverse_level_block = True
                reasons.append(f"too close to confirmed 1D/4H {adverse_type} ({distance_pct:.3f}%)")
        except (AttributeError, TypeError, ValueError):
            continue
    if sign*slope<0.015: reasons.append("EMA200 slope flat or against direction")
    if crosses>3: reasons.append("too many EMA200 crosses in last 20 candles")
    if hist_ratio<0.02: reasons.append("MACD histogram too close to zero versus ATR")
    if not h4_ok: reasons.append("4H trend not aligned")
    if not d1_ok: reasons.append("1D context not aligned")
    if not (touched and reclaimed): reasons.append("no EMA21 pullback and reclaim")
    diagnostics={"ema200_slope_pct_10h":round(slope,4),"ema200_crosses_last20":crosses,
                 "macd_hist_atr_ratio":round(hist_ratio,4),"trend_4h_confirmed":h4_ok,
                 "context_1d_confirmed":d1_ok,"ema21_pullback_reclaim":touched and reclaimed,
                 "adverse_level_block":adverse_level_block,"rejection_reasons":reasons}
    if reasons: return {"version":"v2","status":"REJECTED_V2_FILTERS","direction":direction,"diagnostics":diagnostics}
    return {"version":"v2","status":"WATCH","direction":direction,"entry":base["entry"],
            "stop_loss":base["stop_loss"],"take_profit_1":round(base["entry"] + (2.0 * abs(base["entry"] - base["stop_loss"])) * (1 if direction == "LONG" else -1), 10),
            "take_profit_2":base["take_profit_2"],"risk_pct":base.get("risk_pct"),
            "volume_ratio":base.get("volume_ratio"),"risk_reward_tp1":"1:2.0","risk_reward_tp2":"1:2.5","diagnostics":diagnostics}
