"""Outcome journal for LSVE experimental Futures WATCH candidates."""
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from alternative_futures_klines import fetch_futures_klines_for_source

REPORT=Path("reports/latest.json")
JOURNAL=Path("reports/lsve_journal.json")
MAX_HOLD_MS=72*60*60*1000
SOURCES=("OKX USDT-SWAP 1h","Bitget USDT-FUTURES 1h","Gate USDT perpetual 1h")


def evaluate_candles(signal, rows, now_ms=None):
    now_ms=int(now_ms if now_ms is not None else time.time()*1000)
    entry=float(signal["entry"]); stop=float(signal["stop_loss"])
    tp1=float(signal["take_profit_1"]); tp2=float(signal["take_profit_2"])
    risk=abs(entry-stop)
    if risk<=0:return None
    direction=signal["direction"]; side=1 if direction=="LONG" else -1
    signal_time=int(signal["signal_time"])
    candles=[]
    for row in rows or []:
        try:
            if len(row)<7:continue
            opened=int(row[0]); closed=int(row[6])
            if closed>=now_ms or opened<signal_time:continue
            candles.append((opened,float(row[2]),float(row[3]),float(row[4])))
        except (TypeError,ValueError,IndexError):continue
    candles.sort(key=lambda x:x[0])
    tp1_hit=False
    for opened,high,low,close in candles:
        stop_hit=low<=stop if direction=="LONG" else high>=stop
        tp1_now=high>=tp1 if direction=="LONG" else low<=tp1
        tp2_now=high>=tp2 if direction=="LONG" else low<=tp2
        if stop_hit:
            return {"status":"RESOLVED","result":"TP1_THEN_SL" if tp1_hit else "SL",
                    "realized_r":0.25 if tp1_hit else -1.0,
                    "exit_time":opened+3_599_999,"exit_price":stop,
                    "evaluation_note":"Conservative stop-first when stop and target occur in same candle."}
        if tp2_now:
            return {"status":"RESOLVED","result":"TP2","realized_r":2.0,
                    "exit_time":opened+3_599_999,"exit_price":tp2,
                    "evaluation_note":"50% at TP1 1.5R and 50% at TP2 2.5R."}
        if tp1_now:tp1_hit=True
    if not candles:return None
    opened,_,_,close=candles[-1]
    if opened+3_599_999>=signal_time+MAX_HOLD_MS:
        move=((close-entry)*side)/risk
        realized=0.75+0.5*move if tp1_hit else move
        return {"status":"RESOLVED","result":"TIMEOUT_AFTER_TP1" if tp1_hit else "TIMEOUT",
                "realized_r":round(realized,4),"exit_time":opened+3_599_999,
                "exit_price":close,"evaluation_note":"Closed at 72h horizon."}
    return {"status":"OPEN","result":"TP1_TOUCHED" if tp1_hit else "OPEN",
            "tp1_touched":tp1_hit,"last_close":close}


def _bucket(items):
    resolved=[x for x in items if x.get("outcome",{}).get("status")=="RESOLVED"]
    rs=[float(x["outcome"]["realized_r"]) for x in resolved]
    return {"candidates":len(items),"resolved":len(resolved),
            "open":sum(x.get("outcome",{}).get("status")!="RESOLVED" for x in items),
            "wins":sum(x>0 for x in rs),"losses":sum(x<0 for x in rs),
            "win_rate_pct":round(sum(x>0 for x in rs)/len(rs)*100,2) if rs else None,
            "average_r":round(sum(rs)/len(rs),4) if rs else None,
            "total_r":round(sum(rs),4)}


def main():
    report=json.loads(REPORT.read_text(encoding="utf-8"))
    futures=next((x for x in report.get("markets",[]) if x.get("market")=="USD-M Futures"),{})
    try:state=json.loads(JOURNAL.read_text(encoding="utf-8"))
    except (FileNotFoundError,json.JSONDecodeError):state={"signals":[]}
    signals=state.get("signals",[])
    known={x.get("id") for x in signals}
    now=int(time.time()*1000)
    for setup in futures.get("lsve_setups",[]):
        sid=f"{setup['symbol']}:{setup['direction']}:{setup['signal_candle_open_time']}"
        if sid in known:continue
        src=str(setup.get("data_source") or "")
        pinned=src if src in SOURCES else None
        signals.append({
            "id":sid,"symbol":setup["symbol"],"direction":setup["direction"],
            "signal_time":int(setup["signal_time"]),"entry":float(setup["entry"]),
            "stop_loss":float(setup["stop_loss"]),
            "take_profit_1":float(setup["take_profit_1"]),
            "take_profit_2":float(setup["take_profit_2"]),
            "signal_data_source":src,"evaluation_source":pinned,
            "outcome":{"status":"OPEN","result":"OPEN"},
            "created_at":datetime.now(timezone.utc).isoformat()
        })
        known.add(sid)
    for signal in signals:
        if signal.get("outcome",{}).get("status")=="RESOLVED":continue
        try:
            rows,source,errors=fetch_futures_klines_for_source(signal["symbol"],signal.get("evaluation_source"))
            if not rows:
                signal["last_data_error"]="; ".join(errors[:2]) if errors else "No evaluation candles"
                continue
            if not signal.get("evaluation_source"):
                signal["evaluation_source"]=source
                signal["evaluation_source_note"]="External venue proxy; excluded from native/same-venue performance"
            outcome=evaluate_candles(signal,rows,now_ms=now)
            if outcome:
                signal["outcome"]=outcome
                signal["last_evaluated_at"]=datetime.now(timezone.utc).isoformat()
                signal.pop("last_data_error",None)
        except Exception as exc:
            signal["last_data_error"]=f"{type(exc).__name__}: {str(exc)[:160]}"
    signals.sort(key=lambda x:x.get("signal_time",0))
    signals=signals[-500:]
    same=[x for x in signals if x.get("signal_data_source") in SOURCES and x.get("evaluation_source")==x.get("signal_data_source")]
    proxy=[x for x in signals if x not in same]
    state={"signals":signals,"summary":_bucket(same),"proxy_summary":_bucket(proxy),
           "updated_at":datetime.now(timezone.utc).isoformat()}
    JOURNAL.parent.mkdir(exist_ok=True)
    JOURNAL.write_text(json.dumps(state,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    futures["lsve_performance"]=state["summary"]
    futures["lsve_proxy_performance"]=state["proxy_summary"]
    REPORT.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(json.dumps({"same_venue":state["summary"],"proxy":state["proxy_summary"]},ensure_ascii=False))


if __name__=="__main__":main()
