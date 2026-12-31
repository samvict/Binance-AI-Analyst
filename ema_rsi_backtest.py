#!/usr/bin/env python3
"""Full-universe historical replay for EMA Alignment + RSI Rising (LONG/SHORT)."""
import csv,io,json,os,urllib.request,zipfile
from concurrent.futures import ThreadPoolExecutor,as_completed
from datetime import datetime,timedelta,timezone
from pathlib import Path
from ema_rsi_strategy import ema_series,rsi_series

BASE="https://data.binance.vision/data/futures/um/daily/klines"
LOOKBACK_DAYS=int(os.getenv("EMA_RSI_LOOKBACK_DAYS","30"))
MAX_WORKERS=int(os.getenv("EMA_RSI_BACKTEST_WORKERS","20"))
MAX_HOLD_BARS=72
FEE_PER_SIDE=0.0005
SLIPPAGE_PER_SIDE=0.0003
OUT=Path("reports/ema_rsi_backtest_latest.json")

def active_usdt_symbols():
    errors=[]
    for url in ("https://fapi.binance.com/fapi/v1/exchangeInfo","https://fapi1.binance.com/fapi/v1/exchangeInfo","https://fapi2.binance.com/fapi/v1/exchangeInfo"):
        try:
            req=urllib.request.Request(url,headers={"User-Agent":"Binance-AI-Analyst/EMA-RSI-Backtest"})
            with urllib.request.urlopen(req,timeout=20) as response: info=json.loads(response.read().decode("utf-8"))
            allowed={"PERPETUAL","CURRENT_QUARTER","NEXT_QUARTER"}
            return sorted({str(x.get("symbol","")).upper() for x in info.get("symbols",[])
                if x.get("status")=="TRADING" and x.get("quoteAsset")=="USDT"
                and x.get("contractType") in allowed and x.get("symbol")})
        except Exception as exc:errors.append(f"{type(exc).__name__}: {exc}")
    raise RuntimeError("Binance Futures exchangeInfo unavailable: "+"; ".join(errors))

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

def simulate_symbol(symbol,rows):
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
        if outcome is None:continue
        gross,exit_price,reason,exit_idx=outcome
        cost=cost_rate*(entry+exit_price)/risk;net=gross-cost
        trades.append({"symbol":symbol,"direction":direction,"signal_time":int(rows[i][6])+1,
            "entry_time":int(entry_row[0]),"exit_time":int(rows[exit_idx][6]),"entry":entry,
            "stop":stop,"exit":exit_price,"exit_reason":reason,"rsi14":round(rsi[i],2),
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

def run():
    symbols=active_usdt_symbols();history,archive_errors=load_history(symbols)
    trades=[];usable=0;total_bars=0
    for symbol in symbols:
        rows=history.get(symbol,[]);total_bars+=len(rows)
        if len(rows)>=200+MAX_HOLD_BARS+2:usable+=1
        trades.extend(simulate_symbol(symbol,rows))
    trades.sort(key=lambda x:x["signal_time"]);cutoff=None
    if trades:
        first_time,last_time=trades[0]["signal_time"],trades[-1]["signal_time"]
        cutoff=first_time+int((last_time-first_time)*0.8)
    ins=[x for x in trades if cutoff is not None and x["signal_time"]<cutoff]
    oos=[x for x in trades if cutoff is not None and x["signal_time"]>=cutoff]
    by_dir={d:metrics([x for x in trades if x["direction"]==d]) for d in ("LONG","SHORT")}
    by_dir_oos={d:metrics([x for x in oos if x["direction"]==d]) for d in ("LONG","SHORT")}
    report={"generated_at":datetime.now(timezone.utc).isoformat(),"strategy":"EMA ALIGNMENT + RSI RISING",
        "classification":"isolated experimental WATCH research; not a trading instruction",
        "market":"Binance USD-M Futures active USDT contracts","lookback_days":LOOKBACK_DAYS,
        "universe":{"active_usdt_contracts":len(symbols),"symbols_with_at_least_274_hourly_bars":usable,
            "symbols_with_any_bars":sum(bool(history.get(s)) for s in symbols),"total_closed_hourly_bars":total_bars,
            "archive_errors_by_symbol":{k:v for k,v in archive_errors.items() if v}},
        "execution_model":{"signal":"closed 1h close above/below EMA20/50/200 and RSI14 rising/falling vs previous closed bar",
            "entry":"next 1h open","stop":"10-candle swing +/- 0.1 ATR; fallback 1.5 ATR if structural risk outside 0.8-2.5 ATR",
            "targets":"50% at 1.5R, 50% at 2.5R","same_candle_ambiguity":"stop first","max_hold_hours":72,
            "fees_per_side":FEE_PER_SIDE,"slippage_per_side":SLIPPAGE_PER_SIDE,"costs_included":True,
            "overlapping_trades":"one open scenario per symbol at a time"},
        "all_period":metrics(trades),"in_sample_80pct":metrics(ins),"out_of_sample_20pct":metrics(oos),
        "by_direction":by_dir,"out_of_sample_by_direction":by_dir_oos,"trade_log":trades[:2000],"trade_log_truncated":len(trades)>2000,
        "limitations":["Missing archive days are counted, not filled.","No funding or liquidation simulation; fees/slippage are fixed assumptions.",
            "Chronological 80/20 calendar-time split; parameters were not optimized on this sample. Sequential trade-R drawdown is not a portfolio simulation.",
            "EMA stack order, 2/3-bar RSI persistence and volume are diagnostics, not filters."]}
    OUT.parent.mkdir(exist_ok=True);OUT.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(json.dumps({"generated_at":report["generated_at"],"universe":report["universe"],
        "all_period":report["all_period"],"in_sample_80pct":report["in_sample_80pct"],
        "out_of_sample_20pct":report["out_of_sample_20pct"],"by_direction":by_dir,"out_of_sample_by_direction":by_dir_oos},ensure_ascii=False))

if __name__=="__main__":run()
