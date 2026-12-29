"""Alternative-exchange 1h OHLCV fallback for Binance USD-M Futures analytics."""
import json, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock
TIMEOUT=12
LIMIT=220
MIN_CANDLES=200
MAX_AGE_MS=120*60*1000
HOUR_MS=3_600_000
HEADERS={"User-Agent":"Binance-AI-Analyst/1.0","Accept":"application/json","Cache-Control":"no-cache"}
_locks={n:Lock() for n in ("OKX","Bitget","Gate")}
_next={n:0.0 for n in ("OKX","Bitget","Gate")}
def _request_json(url):
    req=urllib.request.Request(url,headers=HEADERS)
    with urllib.request.urlopen(req,timeout=TIMEOUT) as response: return json.loads(response.read().decode("utf-8"))
def _pace(provider,interval=0.06):
    with _locks[provider]:
        now=time.monotonic(); delay=max(0.0,_next[provider]-now); _next[provider]=max(now,_next[provider])+interval
    if delay: time.sleep(delay)
def _to_binance_rows(candles,now_ms=None):
    now_ms=int(now_ms if now_ms is not None else time.time()*1000); unique={}
    for c in candles or []:
        try:
            ts=int(c["open_time"]); close_ts=ts+HOUR_MS-1
            if close_ts>=now_ms: continue
            vals=[float(c[k]) for k in ("open","high","low","close","volume")]
            if any(v<=0 for v in vals[:4]) or vals[4]<0: continue
            o,h,l,cl,vol=vals
            if h<max(o,cl,l) or l>min(o,cl,h): continue
            unique[ts]=[str(ts),str(o),str(h),str(l),str(cl),str(vol),str(close_ts),"0","0","0","0","0"]
        except (KeyError,TypeError,ValueError,OverflowError): continue
    rows=[unique[k] for k in sorted(unique)]
    if not rows or now_ms-int(rows[-1][6])>MAX_AGE_MS: return []
    return rows[-LIMIT:]
def _okx_rows(symbol):
    base=symbol[:-4] if symbol.endswith("USDT") else symbol
    q=urllib.parse.urlencode({"instId":f"{base}-USDT-SWAP","bar":"1H","limit":LIMIT}); _pace("OKX")
    p=_request_json("https://www.okx.com/api/v5/market/candles?"+q)
    if p.get("code")!="0": raise RuntimeError(f"OKX code={p.get('code')}")
    cs=[]
    for r in p.get("data",[]):
        if len(r)<9 or str(r[8])!="1": continue
        cs.append({"open_time":r[0],"open":r[1],"high":r[2],"low":r[3],"close":r[4],"volume":r[7] or r[6] or r[5]})
    return _to_binance_rows(cs)
def _bitget_rows(symbol):
    q=urllib.parse.urlencode({"category":"USDT-FUTURES","symbol":symbol,"interval":"1H","type":"market","limit":LIMIT}); _pace("Bitget")
    p=_request_json("https://api.bitget.com/api/v3/market/candles?"+q)
    if p.get("code")!="00000": raise RuntimeError(f"Bitget code={p.get('code')}")
    cs=[]
    for r in p.get("data",[]):
        if len(r)<7: continue
        cs.append({"open_time":r[0],"open":r[1],"high":r[2],"low":r[3],"close":r[4],"volume":r[6] or r[5]})
    return _to_binance_rows(cs)
def _gate_rows(symbol):
    base=symbol[:-4] if symbol.endswith("USDT") else symbol
    q=urllib.parse.urlencode({"contract":f"{base}_USDT","interval":"1h","limit":LIMIT}); _pace("Gate")
    p=_request_json("https://api.gateio.ws/api/v4/futures/usdt/candlesticks?"+q)
    if not isinstance(p,list): raise ValueError("Gate returned a non-list candle payload")
    cs=[]
    for r in p:
        if not isinstance(r,dict): continue
        cs.append({"open_time":int(float(r["t"])*1000),"open":r["o"],"high":r["h"],"low":r["l"],"close":r["c"],"volume":r.get("sum") or r.get("v") or 0})
    return _to_binance_rows(cs)
_PROVIDERS=(("OKX USDT-SWAP 1h",_okx_rows),("Bitget USDT-FUTURES 1h",_bitget_rows),("Gate USDT perpetual 1h",_gate_rows))
def _fetch_one(symbol):
    errors=[]
    for source,fetcher in _PROVIDERS:
        try:
            rows=fetcher(symbol)
            if len(rows)>=MIN_CANDLES: return symbol,rows,source,errors
            errors.append(f"{source}: only {len(rows)} fresh closed candles")
        except Exception as exc: errors.append(f"{source}: {type(exc).__name__}: {str(exc)[:120]}")
    return symbol,[],None,errors
def fetch_alternative_futures_klines(symbols,max_workers=8):
    symbols=list(dict.fromkeys(str(s).upper() for s in symbols if s)); candles,sources,errors={},{},{}
    if not symbols: return candles,sources,{"requested":0,"received":0,"provider_counts":{}}
    with ThreadPoolExecutor(max_workers=min(max_workers,len(symbols))) as pool:
        jobs=[pool.submit(_fetch_one,s) for s in symbols]
        for job in as_completed(jobs):
            symbol,rows,source,attempts=job.result()
            if rows: candles[symbol]=rows; sources[symbol]=source
            elif attempts: errors[symbol]=attempts
    counts={}
    for source in sources.values(): counts[source]=counts.get(source,0)+1
    return candles,sources,{"requested":len(symbols),"received":len(candles),"provider_counts":counts,"error_samples":dict(list(errors.items())[:5]),"minimum_closed_candles":MIN_CANDLES,"freshness_limit_minutes":MAX_AGE_MS//60_000}

def fetch_futures_klines_for_source(symbol, source=None):
    """Fetch a fresh 1h series, pinning to a previously selected evaluation venue."""
    if source:
        match = next((fetcher for name, fetcher in _PROVIDERS if name == source), None)
        if match is not None:
            rows = match(symbol)
            return rows, source, []
        # Binance-native/Koinju source is unavailable to this runner; use an explicitly
        # labeled external proxy once, then pin subsequent evaluations to that venue.
    sym, rows, chosen, errors = _fetch_one(symbol)
    return rows, chosen, errors
