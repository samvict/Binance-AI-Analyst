#!/usr/bin/env python3
"""Independent outcome journal for EMA Alignment + RSI Rising WATCH setups."""
import json,time
from datetime import datetime,timezone
from pathlib import Path
from alternative_futures_klines import fetch_futures_klines_for_source
REPORT=Path("reports/latest.json")
JOURNAL=Path("reports/ema_rsi_journal.json")
MAX_HOLD_MS=72*60*60*1000
SAME_VENUE={"OKX USDT-SWAP 1h","Bitget USDT-FUTURES 1h","Gate USDT perpetual 1h"}

def evaluate_candles(signal,rows,now_ms=None):
    now_ms=int(now_ms if now_ms is not None else time.time()*1000)
    entry=float(signal["entry"]); stop=float(signal["stop_loss"])
    tp1=float(signal["take_profit_1"]); tp2=float(signal["take_profit_2"])
    risk=abs(entry-stop)
    if risk<=0:return None
    direction=signal["direction"]; side=1.0 if direction=="LONG" else -1.0
    signal_time=int(signal["signal_time"]); candles=[]
    for row in rows or []:
        try:
            if len(row)<7:continue
            opened,closed=int(row[0]),int(row[6])
            if closed>=now_ms or opened<signal_time:continue
            candles.append((opened,float(row[2]),float(row[3]),float(row[4])))
        except (TypeError,ValueError,IndexError):continue
    candles.sort(key=lambda x:x[0])
    if not candles:return None
    tp1_hit=False
    for opened,high,low,close in candles:
        stop_hit=low<=stop if direction=="LONG" else high>=stop
        tp1_now=high>=tp1 if direction=="LONG" else low<=tp1
        tp2_now=high>=tp2 if direction=="LONG" else low<=tp2
        if stop_hit:
            return {"status":"RESOLVED","result":"TP1_THEN_SL" if tp1_hit else "SL",
                "realized_r":0.25 if tp1_hit else -1.0,"exit_time":opened+3599999,
                "exit_price":stop,"evaluation_note":"Stop-first on same-candle ambiguity."}
        if tp2_now:
            return {"status":"RESOLVED","result":"TP2","realized_r":2.0,
                "exit_time":opened+3599999,"exit_price":tp2,
                "evaluation_note":"50% at 1.5R and 50% at 2.5R."}
        if tp1_now:tp1_hit=True
    opened,_,_,last_close=candles[-1]
    if opened+3599999>=signal_time+MAX_HOLD_MS:
        move=((last_close-entry)*side)/risk
        realized=0.75+0.5*move if tp1_hit else move
        return {"status":"RESOLVED","result":"TIMEOUT_AFTER_TP1" if tp1_hit else "TIMEOUT",
            "realized_r":round(realized,4),"exit_time":opened+3599999,"exit_price":last_close}
    return {"status":"OPEN","result":"TP1_TOUCHED" if tp1_hit else "OPEN",
        "tp1_touched":tp1_hit,"last_close":last_close,"last_candle_close_time":opened+3599999}

def _same_venue(s):
    source=str(s.get("signal_data_source") or "")
    return source in SAME_VENUE and s.get("evaluation_source")==source

def _bucket(signals):
    resolved=[s for s in signals if s.get("outcome",{}).get("status")=="RESOLVED"]
    values=[float(s["outcome"]["realized_r"]) for s in resolved]
    wins=sum(x>0 for x in values); losses=sum(x<0 for x in values)
    return {"candidates":len(signals),"resolved":len(resolved),"open":len(signals)-len(resolved),
        "wins":wins,"losses":losses,"win_rate_pct":round(wins/len(resolved)*100,1) if resolved else None,
        "average_r":round(sum(values)/len(values),3) if values else None,"total_r":round(sum(values),3)}

def _summary(signals):
    native=[s for s in signals if _same_venue(s)]; proxy=[s for s in signals if not _same_venue(s)]
    return {"same_venue":_bucket(native),"proxy":_bucket(proxy),
        "by_direction":{d:_bucket([s for s in native if s.get("direction")==d]) for d in ("LONG","SHORT")},
        "proxy_by_direction":{d:_bucket([s for s in proxy if s.get("direction")==d]) for d in ("LONG","SHORT")},
        "performance_note":"Same-venue and external proxy outcomes are separate; LONG and SHORT are separate.",
        "outcome_model":"50% at TP1=1.5R, 50% at TP2=2.5R; SL=-1R; TP1 then SL=+0.25R; stop-first; 72h timeout."}

def main():
    report=json.loads(REPORT.read_text(encoding="utf-8"))
    futures=next((m for m in report.get("markets",[]) if m.get("market")=="USD-M Futures"),{})
    state=json.loads(JOURNAL.read_text(encoding="utf-8")) if JOURNAL.exists() else {
        "version":1,"strategy":"EMA ALIGNMENT + RSI RISING","signals":[]}
    signals=state.setdefault("signals",[]); known={s.get("id") for s in signals}
    for setup in futures.get("ema_rsi_setups",[]):
        opened=setup.get("signal_candle_open_time",setup.get("candle_open_time"))
        closed=setup.get("signal_candle_close_time")
        if opened is None or closed is None:continue
        sid=":".join((str(setup.get("symbol","")),str(setup.get("direction","")),str(opened)))
        if sid in known:continue
        source=str(setup.get("data_source") or "unknown")
        pinned=source if source in SAME_VENUE else None
        signals.append({"id":sid,"symbol":setup["symbol"],"direction":setup["direction"],
            "signal_time":int(closed)+1,"signal_candle_open_time":int(opened),
            "entry":float(setup["entry"]),"stop_loss":float(setup["stop_loss"]),
            "take_profit_1":float(setup["take_profit_1"]),"take_profit_2":float(setup["take_profit_2"]),
            "signal_data_source":source,"evaluation_source":pinned,
            "outcome":{"status":"OPEN","result":"OPEN"},"created_at":datetime.now(timezone.utc).isoformat(),
            "evaluation_source_note":"Same alternative venue" if pinned else "External proxy; separate from native results"})
        known.add(sid)
    now=int(time.time()*1000)
    for signal in signals:
        if signal.get("outcome",{}).get("status")=="RESOLVED":continue
        source=str(signal.get("signal_data_source") or "")
        if source in SAME_VENUE:signal["evaluation_source"]=source
        try:
            rows,evaluation_source,errors=fetch_futures_klines_for_source(signal["symbol"],signal.get("evaluation_source"))
            if not rows:
                signal["last_data_error"]="; ".join(errors[:3]) if errors else "No fresh 1h data";continue
            if not signal.get("evaluation_source"):signal["evaluation_source"]=evaluation_source
            outcome=evaluate_candles(signal,rows,now_ms=now)
            if outcome:
                signal["outcome"]=outcome;signal["last_evaluated_at"]=datetime.now(timezone.utc).isoformat()
                signal.pop("last_data_error",None)
        except Exception as exc:signal["last_data_error"]=f"{type(exc).__name__}: {str(exc)[:160]}"
    signals.sort(key=lambda x:x.get("signal_time",0));state["signals"]=signals[-500:]
    state["summary"]=_summary(state["signals"]);state["updated_at"]=datetime.now(timezone.utc).isoformat()
    JOURNAL.parent.mkdir(exist_ok=True)
    JOURNAL.write_text(json.dumps(state,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    futures["ema_rsi_performance"]=state["summary"]
    REPORT.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    md=Path("reports/latest.md")
    if md.exists():
        text=md.read_text(encoding="utf-8");summary=state["summary"]
        block=["\n### EMA ALIGNMENT + RSI RISING outcome journal"]
        for side in ("LONG","SHORT"):
            b=summary["by_direction"][side]
            block.append(f"- {side}: {b['resolved']} resolved / {b['open']} open; Win Rate {b['win_rate_pct'] if b['win_rate_pct'] is not None else '—'}%; average {b['average_r'] if b['average_r'] is not None else '—'}R; total {b['total_r']}R.")
        block.append(f"- External proxy separately: {summary['proxy']['resolved']} resolved / {summary['proxy']['open']} open; {summary['proxy']['total_r']}R.")
        marker="### EMA ALIGNMENT + RSI RISING outcome journal"; rendered="\n".join(block)+"\n"
        text=text[:text.index(marker)-1]+rendered if marker in text else text+rendered
        md.write_text(text,encoding="utf-8")
    print(json.dumps(state["summary"],ensure_ascii=False))

if __name__=="__main__":main()
