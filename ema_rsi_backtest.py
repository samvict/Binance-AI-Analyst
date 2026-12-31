#!/usr/bin/env python3
"""Full-universe historical replay for EMA Alignment + RSI Rising (LONG/SHORT)."""
import csv,io,json,os,urllib.request,zipfile
from concurrent.futures import ThreadPoolExecutor,as_completed
from datetime import datetime,timedelta,timezone
from pathlib import Path
from ema_rsi_strategy import ema_series,rsi_series
from market_universe import load_market_metadata, active_usdt_symbols as filter_active_usdt_symbols

BASE="https://data.binance.vision/data/futures/um/daily/klines"
LOOKBACK_DAYS=int(os.getenv("EMA_RSI_LOOKBACK_DAYS","30"))
MAX_WORKERS=int(os.getenv("EMA_RSI_BACKTEST_WORKERS","20"))
MAX_HOLD_BARS=72
FEE_PER_SIDE=0.0005
SLIPPAGE_PER_SIDE=0.0003
OUT=Path("reports/ema_rsi_backtest_latest.json")

def active_usdt_symbols():
    # Reuse the same complete exchangeInfo + mark-price-stream fallback as the live scanner.
    metadata, metadata_source = load_market_metadata("USD-M Futures")
    symbols = sorted(filter_active_usdt_symbols(metadata, "USD-M Futures"))
    if not symbols:
        raise RuntimeError(f"No active USDT Futures contracts found via {metadata_source}")
    print(json.dumps({"universe_source": metadata_source, "active_usdt_contracts": len(symbols)}, ensure_ascii=False))
    return symbols

def download_day(symbol,day):
    tag=day.strftime("%Y-%m-%d");filename=f"{symbol}-1h-{tag}.zip"
    url=f"{BASE}/{symbol}/1h/{filename}"
    req=urllib.request.Request(url,headers={"User-Agent":"Binance-AI-Analyst/EMA-RSI-Backtest"})
    try:
        with urllib.request.urlopen(req,timeout=20) as response: archive=zipfile.ZipFile(io.BytesIO(response.read()))
        with archive.open(archive.namelist()[0]) as stream:
            rows=[r for r in csv.reader(io.TextIOWrapper(stream,encoding="utf-8")) if len(r)>=7 and r[0].isdigit()]
        return symbol,rows,None
    except Exception as exc:return symbol,[],type(exc).__name__

def load_history(symbols):
    today=datetime.now(timezone.utc).date()
    days=[today-timedelta(days=n) for n in range(1,LOOKBACK_DAYS+1)]
    grouped={s:[] for s in symbols};errors={s:0 for s in symbols}
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        jobs=[pool.submit(download_day,s,d) for s in symbols for d in days]
        for future in as_completed(jobs):
            symbol,rows,error=future.result();grouped[symbol].extend(rows)
            if error:errors[symbol]+=1
    clean={}
    for symbol,rows in grouped.items():
        unique={}
        for row in rows:
            try:unique[int(row[0])]=row
            except (ValueError,IndexError):pass
        clean[symbol]=[unique[k] for k in sorted(unique)]
    return clean,errors

def _atr(highs,lows,closes,index,period=14):
    start=max(1,index-period+1)
    tr=[max(highs[i]-lows[i],abs(highs[i]-closes[i-1]),abs(lows[i]-closes[i-1])) for i in range(start,index+1)]
    return sum(tr)/len(tr) if tr else 0.0

def _daily_atr_from_hourly(rows, index, period=14):
    """ATR from completed UTC daily bars only; no partial/current-day lookahead."""
    days={}
    for row in rows[:index+1]:
        try:
            ts=int(row[0]); day=ts//86400000
            item=days.setdefault(day,{"high":float(row[2]),"low":float(row[3]),"close":float(row[4])})
            item["high"]=max(item["high"],float(row[2]))
            item["low"]=min(item["low"],float(row[3]))
            item["close"]=float(row[4])
        except (ValueError,TypeError,IndexError):
            continue
    completed=sorted(days.items())
    if len(completed)<period+1:return None
    # Exclude the UTC day containing the signal candle.
    signal_day=int(rows[index][0])//86400000
    completed=[item for item in completed if item[0]<signal_day]
    if len(completed)<period+1:return None
    true_ranges=[]
    for j in range(1,len(completed)):
        prev_close=completed[j-1][1]["close"]; bar=completed[j][1]
        true_ranges.append(max(bar["high"]-bar["low"],abs(bar["high"]-prev_close),abs(bar["low"]-prev_close)))
    values=true_ranges[-period:]
    return sum(values)/len(values) if len(values)==period else None


def _resolve(direction,entry,stop,risk,rows,start,max_bars=MAX_HOLD_BARS):
    sign=1 if direction=="LONG" else -1
    tp1,tp2=entry+sign*1.5*risk,entry+sign*2.5*risk
    tp1_done=False;end=min(len(rows),start+max_bars)
    for idx in range(start,end):
        high,low=float(rows[idx][2]),float(rows[idx][3])
        stop_hit=low<=stop if sign==1 else high>=stop
        tp1_hit=high>=tp1 if sign==1 else low<=tp1
        tp2_hit=high>=tp2 if sign==1 else low<=tp2
        if stop_hit:return (0.25 if tp1_done else -1.0,stop,"TP1_THEN_SL" if tp1_done else "SL",idx)
        if tp2_hit:return (2.0,tp2,"TP2",idx)
        if tp1_hit:tp1_done=True
    if end-start<max_bars:return None
    exit_price=float(rows[end-1][4]);move=sign*(exit_price-entry)/risk
    return (0.75+0.5*move if tp1_done else move,exit_price,
            "TIMEOUT_AFTER_TP1" if tp1_done else "TIMEOUT",end-1)

def _post_stop_followthrough(direction, entry, risk, rows, exit_idx, windows=(24,48,72)):
    """Measure whether price resumes the original direction after a baseline stop."""
    sign=1 if direction=="LONG" else -1
    result={}
    for hours in windows:
        future=rows[exit_idx+1:min(len(rows),exit_idx+1+hours)]
        result[f"observed_bars_{hours}h"]=len(future)
        # Do not classify a truncated horizon as a failed continuation.
        if len(future)<hours:
            result[f"mfe_{hours}h_r"]=None
            result[f"reached_1_5r_{hours}h"]=None
            result[f"reached_2_5r_{hours}h"]=None
            continue
        favorable=max((float(row[2]) if sign==1 else -float(row[3])) for row in future)
        mfe=sign*(favorable-entry)/risk
        result[f"mfe_{hours}h_r"]=round(mfe,4)
        result[f"reached_1_5r_{hours}h"]=mfe>=1.5
        result[f"reached_2_5r_{hours}h"]=mfe>=2.5
    return result

def _btc_follow_at(rows, btc_returns, index, window=72, max_lag=3):
    asset_returns={}
    for j in range(max(1,index-window-max_lag),index+1):
        previous=float(rows[j-1][4]); current=float(rows[j][4])
        if previous>0 and current>0: asset_returns[int(rows[j][0])]=current/previous-1.0
    def measure(lag):
        pairs=[(asset_returns[t],btc_returns.get(t-lag*3600000)) for t in sorted(asset_returns)
               if btc_returns.get(t-lag*3600000) is not None]
        if len(pairs)<48:return None,None,len(pairs)
        xs,ys=zip(*pairs);mx=sum(xs)/len(xs);my=sum(ys)/len(ys)
        vx=sum((x-mx)**2 for x in xs);vy=sum((y-my)**2 for y in ys)
        if vx<=1e-18 or vy<=1e-18:return None,None,len(pairs)
        cov=sum((x-mx)*(y-my) for x,y in pairs)
        return cov/(vx*vy)**0.5,cov/vy,len(pairs)
    corr,beta,count=measure(0)
    values=[(lag,measure(lag)[0]) for lag in range(max_lag+1)]
    valid=[x for x in values if x[1] is not None]
    if corr is None or not valid:return {"status":"insufficient_history","observations":count}
    lag,best=max(valid,key=lambda x:x[1])
    return {"status":"available","correlation_0h":round(corr,4),"beta_0h":round(beta,4),
        "best_follow_lag_hours":lag,"best_follow_correlation":round(best,4),
        "lagged_follower":bool(lag>0 and best>=0.5 and best-corr>=0.05)}

def simulate_symbol(symbol,rows,btc_returns=None):
    if len(rows)<200+MAX_HOLD_BARS+2:return []
    closes=[float(x[4]) for x in rows];highs=[float(x[2]) for x in rows];lows=[float(x[3]) for x in rows]
    e20,e50,e200=(ema_series(closes,n) for n in (20,50,200));rsi=rsi_series(closes,14)
    trades=[];next_entry=200;cost_rate=FEE_PER_SIDE+SLIPPAGE_PER_SIDE
    for i in range(200,len(rows)-MAX_HOLD_BARS-1):
        if i<next_entry or rsi[i] is None or rsi[i-1] is None:continue
        close=closes[i]
        long_ok=close>e20[i] and close>e50[i] and close>e200[i] and rsi[i]>rsi[i-1]
        short_ok=close<e20[i] and close<e50[i] and close<e200[i] and rsi[i]<rsi[i-1]
        if not long_ok and not short_ok:continue
        direction="LONG" if long_ok else "SHORT";entry_row=rows[i+1];entry=float(entry_row[1])
        atr=_atr(highs,lows,closes,i)
        if atr<=0 or entry<=0:continue
        structural=close-(min(lows[i-9:i+1])-0.1*atr) if direction=="LONG" else (max(highs[i-9:i+1])+0.1*atr)-close
        risk=structural if 0.8*atr<=structural<=2.5*atr else 1.5*atr
        sign=1 if direction=="LONG" else -1;stop=entry-sign*risk
        outcome=_resolve(direction,entry,stop,risk,rows,i+1)
        daily_atr=_daily_atr_from_hourly(rows,i)
        stop_research={}
        if daily_atr and daily_atr>0:
            for label,multiple in (("daily_atr_0_25",0.25),("daily_atr_0_35",0.35),("daily_atr_0_50",0.50)):
                variant_risk=max(risk,daily_atr*multiple)
                variant_stop=entry-sign*variant_risk
                variant_outcome=_resolve(direction,entry,variant_stop,variant_risk,rows,i+1)
                if variant_outcome is not None:
                    vg,vp,vr,vi=variant_outcome
                    vc=cost_rate*(entry+vp)/variant_risk
                    stop_research[label]={"net_r":round(vg-vc,4),"risk_pct":round(variant_risk/entry*100,4),
                        "exit_reason":vr,"exit_time":int(rows[vi][6])}
        if outcome is None:continue
        gross,exit_price,reason,exit_idx=outcome
        cost=cost_rate*(entry+exit_price)/risk;net=gross-cost
        post_stop_followthrough = _post_stop_followthrough(direction,entry,risk,rows,exit_idx) if reason=="SL" else None
        ema_stack = (e20[i] > e50[i] > e200[i]) if direction == "LONG" else (e20[i] < e50[i] < e200[i])
        btc_follow = _btc_follow_at(rows, btc_returns or {}, i) if btc_returns else {"status":"unavailable"}
        rsi_rising_2 = (rsi[i] > rsi[i-1] > rsi[i-2]) if direction == "LONG" else (rsi[i] < rsi[i-1] < rsi[i-2])
        rsi_rising_3 = (rsi[i] > rsi[i-1] > rsi[i-2] > rsi[i-3]) if direction == "LONG" else (rsi[i] < rsi[i-1] < rsi[i-2] < rsi[i-3])
        rsi_midline = (rsi[i] > 50) if direction == "LONG" else (rsi[i] < 50)
        trades.append({"symbol":symbol,"direction":direction,"signal_time":int(rows[i][6])+1,
            "entry_time":int(entry_row[0]),"exit_time":int(rows[exit_idx][6]),"entry":entry,
            "stop":stop,"exit":exit_price,"exit_reason":reason,"rsi14":round(rsi[i],2),
            "daily_atr_pct":round(daily_atr/entry*100,4) if daily_atr else None,"baseline_risk_pct":round(risk/entry*100,4),"post_stop_followthrough":post_stop_followthrough,"stop_research":stop_research,
            "ema_stack_aligned":bool(ema_stack),"btc_follow":btc_follow,"btc_corr_72":btc_follow.get("correlation_0h"),"btc_lagged_follower":bool(btc_follow.get("lagged_follower",False)),"rsi_persistence_2":bool(rsi_rising_2),
            "rsi_persistence_3":bool(rsi_rising_3),"rsi_midline_confirmed":bool(rsi_midline),
            "gross_r":round(gross,4),"cost_r":round(cost,4),"net_r":round(net,4)})
        next_entry=exit_idx+1
    return trades

def metrics(trades):
    values=[float(x["net_r"]) for x in trades]
    if not values:return {"trades":0,"wins":0,"losses":0,"win_rate_pct":None,"average_r":None,"profit_factor":None,"max_drawdown_r":0.0,"total_r":0.0}
    wins=[x for x in values if x>0];losses=[-x for x in values if x<0]
    equity=peak=dd=0.0
    for value in values:
        equity+=value;peak=max(peak,equity);dd=max(dd,peak-equity)
    return {"trades":len(values),"wins":len(wins),"losses":len(losses),
        "win_rate_pct":round(len(wins)/len(values)*100,2),"average_r":round(sum(values)/len(values),4),
        "profit_factor":round(sum(wins)/sum(losses),3) if losses else ("infinite" if wins else None),
        "max_drawdown_r":round(dd,3),"total_r":round(sum(values),3)}

def _post_stop_summary(trades):
    summary={}
    for direction in ("LONG","SHORT","ALL"):
        stopped=[t for t in trades if t["exit_reason"]=="SL" and (direction=="ALL" or t["direction"]==direction)]
        item={"stop_exits":len(stopped),"windows":{}}
        for hours in (24,48,72):
            key=f"reached_1_5r_{hours}h"
            complete=[t for t in stopped if t.get("post_stop_followthrough") and t["post_stop_followthrough"].get(key) is not None]
            reached_15=sum(bool(t["post_stop_followthrough"][key]) for t in complete)
            reached_25=sum(bool(t["post_stop_followthrough"][f"reached_2_5r_{hours}h"]) for t in complete)
            item["windows"][f"{hours}h"]={
                "complete_observations":len(complete),
                "incomplete_observations":len(stopped)-len(complete),
                "reached_1_5r":reached_15,
                "reached_1_5r_pct":round(reached_15/len(complete)*100,2) if complete else None,
                "reached_2_5r":reached_25,
                "reached_2_5r_pct":round(reached_25/len(complete)*100,2) if complete else None,
            }
        summary[direction]=item
    return summary


def run():
    symbols=active_usdt_symbols();history,archive_errors=load_history(symbols)
    btc_rows=history.get("BTCUSDT",[])
    btc_returns={}
    for previous,current in zip(btc_rows,btc_rows[1:]):
        try:
            p=float(previous[4]);q=float(current[4])
            if p>0 and q>0:btc_returns[int(current[0])]=q/p-1.0
        except (ValueError,IndexError):pass
    trades=[];usable=0;total_bars=0
    for symbol in symbols:
        rows=history.get(symbol,[]);total_bars+=len(rows)
        if len(rows)>=200+MAX_HOLD_BARS+2:usable+=1
        trades.extend(simulate_symbol(symbol,rows,btc_returns))
    trades.sort(key=lambda x:x["signal_time"]);cutoff=None
    if trades:
        first_time,last_time=trades[0]["signal_time"],trades[-1]["signal_time"]
        cutoff=first_time+int((last_time-first_time)*0.8)
    ins=[x for x in trades if cutoff is not None and x["signal_time"]<cutoff]
    oos=[x for x in trades if cutoff is not None and x["signal_time"]>=cutoff]
    by_dir={d:metrics([x for x in trades if x["direction"]==d]) for d in ("LONG","SHORT")}
    by_dir_oos={d:metrics([x for x in oos if x["direction"]==d]) for d in ("LONG","SHORT")}
    # Filter ablation: compare each rule independently and in combinations against the unchanged baseline.
    filter_defs = {
        "baseline": lambda x: True,
        "ema_stack": lambda x: x["ema_stack_aligned"],
        "rsi_persistence_2": lambda x: x["rsi_persistence_2"],
        "rsi_persistence_3": lambda x: x["rsi_persistence_3"],
        "rsi_midline_50": lambda x: x["rsi_midline_confirmed"],
        "btc_corr_ge_0_5": lambda x: x.get("btc_corr_72") is not None and x["btc_corr_72"] >= 0.5,
        "btc_lagged_follower": lambda x: x.get("btc_lagged_follower", False),
        "btc_corr_and_lagged": lambda x: x.get("btc_corr_72") is not None and x["btc_corr_72"] >= 0.5 and x.get("btc_lagged_follower", False),
        "ema_stack_and_rsi2": lambda x: x["ema_stack_aligned"] and x["rsi_persistence_2"],
        "ema_stack_and_rsi_midline": lambda x: x["ema_stack_aligned"] and x["rsi_midline_confirmed"],
        "ema_stack_rsi2_midline": lambda x: x["ema_stack_aligned"] and x["rsi_persistence_2"] and x["rsi_midline_confirmed"],
    }
    filter_results = {}
    for name, predicate in filter_defs.items():
        selected = [x for x in trades if predicate(x)]
        selected_oos = [x for x in oos if predicate(x)]
        filter_results[name] = {
            "all_period": metrics(selected),
            "out_of_sample_20pct": metrics(selected_oos),
            "by_direction": {d: metrics([x for x in selected if x["direction"] == d]) for d in ("LONG", "SHORT")},
            "out_of_sample_by_direction": {d: metrics([x for x in selected_oos if x["direction"] == d]) for d in ("LONG", "SHORT")},
            "retained_trade_pct": round(len(selected) / len(trades) * 100, 2) if trades else 0.0,
        }
    stop_variant_results={}
    for variant in ("daily_atr_0_25","daily_atr_0_35","daily_atr_0_50"):
        selected=[{"net_r":x["stop_research"][variant]["net_r"],"direction":x["direction"],"signal_time":x["signal_time"],
                    "risk_pct":x["stop_research"][variant]["risk_pct"],"baseline_risk_pct":x.get("baseline_risk_pct")}
                  for x in trades if variant in x.get("stop_research",{})]
        selected_oos=[x for x in selected if cutoff is not None and x["signal_time"]>=cutoff]
        stop_variant_results[variant]={
            "all_period":metrics(selected),"out_of_sample_20pct":metrics(selected_oos),
            "by_direction":{d:metrics([x for x in selected if x["direction"]==d]) for d in ("LONG","SHORT")},
            "out_of_sample_by_direction":{d:metrics([x for x in selected_oos if x["direction"]==d]) for d in ("LONG","SHORT")},
            "retained_trade_pct":round(len(selected)/len(trades)*100,2) if trades else 0.0,
            "avg_stop_risk_pct":round(sum(x["risk_pct"] for x in selected)/len(selected),4) if selected else None,
            "avg_baseline_risk_pct":round(sum(x["baseline_risk_pct"] for x in selected)/len(selected),4) if selected else None}
    report={"generated_at":datetime.now(timezone.utc).isoformat(),"strategy":"EMA ALIGNMENT + RSI RISING",
        "classification":"isolated experimental WATCH research; not a trading instruction",
        "market":"Binance USD-M Futures active USDT contracts","lookback_days":LOOKBACK_DAYS,
        "universe":{"active_usdt_contracts":len(symbols),"symbols_with_at_least_274_hourly_bars":usable,
            "symbols_with_any_bars":sum(bool(history.get(s)) for s in symbols),"total_closed_hourly_bars":total_bars,
            "archive_errors_by_symbol":{k:v for k,v in archive_errors.items() if v}},
        "execution_model":{"signal":"closed 1h close above/below EMA20/50/200 and RSI14 rising/falling vs previous closed bar",
            "entry":"next 1h open","stop":"10-candle swing +/- 0.1 ATR; fallback 1.5 ATR if structural risk outside 0.8-2.5 ATR",
            "daily_volatility_stop_research":"Compare max(baseline risk, 0.25/0.35/0.50 x trailing ATR14 from completed UTC daily bars); experimental only, position size must be reduced inversely with stop distance",
            "targets":"50% at 1.5R, 50% at 2.5R","same_candle_ambiguity":"stop first","max_hold_hours":72,
            "fees_per_side":FEE_PER_SIDE,"slippage_per_side":SLIPPAGE_PER_SIDE,"costs_included":True,
            "overlapping_trades":"one open scenario per symbol at a time"},
        "all_period":metrics(trades),"in_sample_80pct":metrics(ins),"out_of_sample_20pct":metrics(oos),
        "by_direction":by_dir,"out_of_sample_by_direction":by_dir_oos,
        "filter_ablation":filter_results,"daily_volatility_stop_research":stop_variant_results,
        "post_stop_analysis":_post_stop_summary(trades),
        "post_stop_analysis_note":"For baseline SL exits, measure whether price later reaches +1.5R/+2.5R in the original trade direction within 24/48/72 complete hourly bars. Incomplete horizons are excluded from rates and reported separately; diagnostic only, not proof that a wider stop would have survived the path.",
        "filter_ablation_note":"BTC correlation uses 72 trailing hourly returns; positive lag means the asset return is compared with BTC from 1-3 hours earlier. BTC filters are diagnostic screening only. Filters are evaluated on the same baseline trade stream; outcomes are not recomputed after signal suppression. Use OOS metrics and retained sample size; this is a screening comparison, not proof of profitability.",
        "trade_log":trades[:2000],"trade_log_truncated":len(trades)>2000,
        "limitations":["Missing archive days are counted, not filled.","No funding or liquidation simulation; fees/slippage are fixed assumptions.",
            "Chronological 80/20 calendar-time split; parameters were not optimized on this sample. Sequential trade-R drawdown is not a portfolio simulation.",
            "EMA stack order, 2/3-bar RSI persistence, BTC correlation/lag and volume are diagnostics, not live filters."]}
    OUT.parent.mkdir(exist_ok=True);OUT.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(json.dumps({"generated_at":report["generated_at"],"universe":report["universe"],
        "all_period":report["all_period"],"in_sample_80pct":report["in_sample_80pct"],
        "out_of_sample_20pct":report["out_of_sample_20pct"],"by_direction":by_dir,"out_of_sample_by_direction":by_dir_oos},ensure_ascii=False))

if __name__=="__main__":run()
