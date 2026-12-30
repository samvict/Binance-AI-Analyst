#!/usr/bin/env python3
"""Separate outcome journal for experimental Futures MACD+EMA v2 WATCH candidates."""
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from alternative_futures_klines import fetch_futures_klines_for_source

REPORT=Path("reports/latest.json")
JOURNAL=Path("reports/macd_ema_v2_journal.json")
MAX_HOLD_MS=72*60*60*1000

def evaluate_candles(signal, rows, now_ms=None):
    """Resolve using closed 1h OHLC; ambiguous same-bar hits are stop-first."""
    now_ms=int(now_ms if now_ms is not None else time.time()*1000)
    entry=float(signal["entry"]); stop=float(signal["stop_loss"])
    tp1=float(signal["take_profit_1"]); tp2=float(signal["take_profit_2"])
    risk=abs(entry-stop)
    if risk<=0: return None
    direction=signal["direction"]
    side=1.0 if direction=="LONG" else -1.0
    signal_time=int(signal["signal_time"])
    candles=[]
    for row in rows or []:
        try:
            if len(row)<7: continue
            open_ms=int(row[0]); close_ms=int(row[6])
            if close_ms>=now_ms or open_ms<signal_time: continue
            candles.append((open_ms,float(row[2]),float(row[3]),float(row[4])))
        except (TypeError,ValueError,IndexError): continue
    candles.sort(key=lambda x:x[0])
    if not candles: return None
    tp1_hit=False
    for open_ms,high,low,close in candles:
        stop_hit=(low<=stop) if direction=="LONG" else (high>=stop)
        tp1_now=(high>=tp1) if direction=="LONG" else (low<=tp1)
        tp2_now=(high>=tp2) if direction=="LONG" else (low<=tp2)
        if stop_hit:
            return {"status":"RESOLVED","result":"TP1_THEN_SL" if tp1_hit else "SL","realized_r":0.5 if tp1_hit else -1.0,"exit_time":open_ms+3_600_000-1,"exit_price":stop,"evaluation_note":"Same-candle stop/target ambiguity resolved conservatively: stop first."}
        if tp2_now:
            return {"status":"RESOLVED","result":"TP2","realized_r":2.25,"exit_time":open_ms+3_600_000-1,"exit_price":tp2,"evaluation_note":"50% exited at TP1 (2R), 50% at TP2 (2.5R)."}
        if tp1_now: tp1_hit=True
    last_open,_,_,last_close=candles[-1]
    if last_open+3_600_000-1 >= signal_time+MAX_HOLD_MS:
        move_r=((last_close-entry)*side)/risk
        realized=1.0+0.5*move_r if tp1_hit else move_r
        return {"status":"RESOLVED","result":"TIMEOUT_AFTER_TP1" if tp1_hit else "TIMEOUT","realized_r":round(realized,4),"exit_time":last_open+3_600_000-1,"exit_price":last_close,"evaluation_note":"Closed at 72h horizon; partial TP1 model applied."}
    return {"status":"OPEN","result":"TP1_TOUCHED" if tp1_hit else "OPEN","tp1_touched":tp1_hit,"last_close":last_close,"last_candle_close_time":last_open+3_600_000-1}

def _is_same_venue(signal):
    supported_sources = {
        "OKX USDT-SWAP 1h", "Bitget USDT-FUTURES 1h",
        "Gate USDT perpetual 1h",
    }
    source = str(signal.get("signal_data_source") or "")
    evaluation = str(signal.get("evaluation_source") or "")
    return bool(source and source in supported_sources and evaluation == source)


def _performance_bucket(signals):
    resolved=[s for s in signals if s.get("outcome",{}).get("status")=="RESOLVED"]
    values=[float(s["outcome"]["realized_r"]) for s in resolved]
    wins=sum(x>0 for x in values); losses=sum(x<0 for x in values)
    return {
        "total_candidates":len(signals),"resolved":len(resolved),"open":len(signals)-len(resolved),
        "wins":wins,"losses":losses,
        "win_rate_pct":round(wins/len(resolved)*100,1) if resolved else None,
        "average_r":round(sum(values)/len(values),3) if values else None,
        "total_r":round(sum(values),3) if values else 0.0,
    }


def _summary(signals):
    # Never blend external proxy results into the same-venue performance record.
    same_venue=[s for s in signals if _is_same_venue(s)]
    proxy=[s for s in signals if not _is_same_venue(s)]
    summary=_performance_bucket(same_venue)
    proxy_summary=_performance_bucket(proxy)
    summary.update({
        "proxy_total_candidates":proxy_summary["total_candidates"],
        "proxy_resolved":proxy_summary["resolved"],
        "proxy_open":proxy_summary["open"],
        "proxy_wins":proxy_summary["wins"],
        "proxy_losses":proxy_summary["losses"],
        "proxy_win_rate_pct":proxy_summary["win_rate_pct"],
        "proxy_average_r":proxy_summary["average_r"],
        "proxy_total_r":proxy_summary["total_r"],
        "performance_note":"Primary statistics include only same-venue outcomes. External venue proxy outcomes are reported separately and must not be combined.",
        "outcome_model":"50% at TP1=2R, 50% at TP2=2.5R; SL before TP1=-1R; TP1 then SL=+0.5R; stop-first for same-candle ambiguity; 72h timeout mark-to-market."
    })
    return summary

def main():
    report=json.loads(REPORT.read_text(encoding="utf-8"))
    futures=next((m for m in report.get("markets",[]) if m.get("market")=="USD-M Futures"),{})
    state=json.loads(JOURNAL.read_text(encoding="utf-8")) if JOURNAL.exists() else {"version":1,"signals":[]}
    signals=state.setdefault("signals",[])
    known={s.get("id") for s in signals}
    now_ms=int(time.time()*1000)
    for setup in futures.get("macd_ema_v2_setups",[]):
        ts=setup.get("candle_open_time")
        if ts is None: continue
        sid=":".join((str(setup.get("symbol","")),str(setup.get("direction","")),str(ts)))
        if sid in known: continue
        signal_source = str(setup.get("data_source") or "unknown")
        supported_sources = (
            "OKX USDT-SWAP 1h", "Bitget USDT-FUTURES 1h",
            "Gate USDT perpetual 1h",
        )
        # When the signal came from an alternative venue, evaluate it on that
        # same venue. Binance-origin setups use a clearly labeled external proxy.
        pinned_source = signal_source if signal_source in supported_sources else None
        signals.append({
            "id":sid,"symbol":setup["symbol"],"direction":setup["direction"],
            "signal_time":int(ts)+3_600_000,"entry":float(setup["entry"]),
            "stop_loss":float(setup["stop_loss"]),
            "take_profit_1":float(setup["take_profit_1"]),
            "take_profit_2":float(setup["take_profit_2"]),
            "signal_candle_open_time":int(ts),"signal_data_source":signal_source,
            "evaluation_source":pinned_source,"outcome":{"status":"OPEN","result":"OPEN"},
            "created_at":datetime.now(timezone.utc).isoformat()
        })
        if pinned_source:
            signals[-1]["evaluation_source_note"] = "Same alternative venue as signal candles"
        else:
            signals[-1]["evaluation_source_note"] = "External venue proxy for Binance/Koinju-origin signal"
        known.add(sid)
    supported_sources = (
        "OKX USDT-SWAP 1h", "Bitget USDT-FUTURES 1h",
        "Gate USDT perpetual 1h",
    )
    for signal in signals:
        if signal.get("outcome",{}).get("status")=="RESOLVED": continue
        signal_source = str(signal.get("signal_data_source") or "unknown")
        if signal_source in supported_sources and signal.get("evaluation_source") != signal_source:
            signal["evaluation_source"] = signal_source
            signal["evaluation_source_note"] = "Same alternative venue as signal candles"
        try:
            rows,source,errors=fetch_futures_klines_for_source(signal["symbol"],signal.get("evaluation_source"))
            if not rows: 
                signal["last_data_error"]="; ".join(errors[:3]) if errors else "No fresh alternative 1h data"
                continue
            if not signal.get("evaluation_source"):
                signal["evaluation_source"]=source
                signal_source = str(signal.get("signal_data_source") or "unknown")
                known_alt_sources = (
                    "OKX USDT-SWAP 1h", "Bitget USDT-FUTURES 1h",
                    "Gate USDT perpetual 1h",
                )
                if signal_source in known_alt_sources:
                    signal["evaluation_source_note"] = "Same alternative venue as signal candles"
                elif signal_source.startswith(("Binance", "Koinju")):
                    signal["evaluation_source_note"] = "External venue proxy for Binance/Koinju-origin signal"
                else:
                    signal["evaluation_source_note"] = "External venue proxy; original candle source was not recorded"
            outcome=evaluate_candles(signal,rows,now_ms=now_ms)
            if outcome:
                signal["outcome"]=outcome
                signal["last_evaluated_at"]=datetime.now(timezone.utc).isoformat()
                signal.pop("last_data_error",None)
        except Exception as exc:
            signal["last_data_error"]=f"{type(exc).__name__}: {str(exc)[:160]}"
    signals.sort(key=lambda s:s.get("signal_time",0))
    state["signals"]=signals[-500:]
    state["summary"]=_summary(state["signals"])
    state["updated_at"]=datetime.now(timezone.utc).isoformat()
    JOURNAL.parent.mkdir(exist_ok=True)
    JOURNAL.write_text(json.dumps(state,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    futures["macd_ema_v2_performance"]=state["summary"]
    REPORT.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    md=Path("reports/latest.md")
    if md.exists():
        text=md.read_text(encoding="utf-8")
        old="- Effectiveness: **not yet measurable** — outcome tracking needs a sufficient number of resolved setups."
        summary=state["summary"]
        line=(f"- Outcome journal: **{summary['resolved']} resolved / {summary['open']} open**; "
              f"win rate {summary['win_rate_pct'] if summary['win_rate_pct'] is not None else '—'}%; "
              f"average {summary['average_r'] if summary['average_r'] is not None else '—'}R; "
              f"cumulative {summary['total_r']}R.")
        if old in text: text=text.replace(old,line)
        elif "### MACD+EMA v2 outcome journal" not in text: text += "\n### MACD+EMA v2 outcome journal\n"+line+"\n"
        md.write_text(text,encoding="utf-8")
    print(json.dumps(state["summary"],ensure_ascii=False))

if __name__=="__main__": main()
