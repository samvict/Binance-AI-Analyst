#!/usr/bin/env python3
"""Diagnose public Binance USD-M Futures market-data reachability from CI."""
import json
import time
import urllib.error
import urllib.request

SYMBOL = "BTCUSDT"
PATH = f"/fapi/v1/klines?symbol={SYMBOL}&interval=15m&limit=2"
HOSTS = (
    "https://fapi.binance.com",
    "https://fapi1.binance.com",
    "https://fapi2.binance.com",
    "https://fapi3.binance.com",
    "https://fapi4.binance.com",
    "https://fstream.binance.com",
    "https://www.binance.com",
)

def probe_http(host):
    request = urllib.request.Request(
        host + PATH,
        headers={
            "User-Agent": "Mozilla/5.0 Binance-AI-Analyst/1.0",
            "Accept": "application/json",
            "Cache-Control": "no-cache",
        },
    )
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=6) as response:
            body = response.read(65536)
            return {
                "host": host, "status": response.status,
                "bytes": len(body), "content_type": response.headers.get("Content-Type"),
                "elapsed_ms": round((time.monotonic() - started) * 1000),
                "valid_json": bool(body) and isinstance(json.loads(body), list),
            }
    except urllib.error.HTTPError as exc:
        body = exc.read(2048)
        return {"host": host, "status": exc.code, "bytes": len(body),
                "body_preview": body[:160].decode("utf-8", "replace"),
                "elapsed_ms": round((time.monotonic() - started) * 1000)}
    except Exception as exc:
        return {"host": host, "error": f"{type(exc).__name__}: {exc}",
                "elapsed_ms": round((time.monotonic() - started) * 1000)}

def probe_websocket():
    try:
        import websocket
        ws = websocket.create_connection(
            "wss://fstream.binance.com/ws/btcusdt@kline_15m",
            timeout=5, origin="https://www.binance.com",
        )
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                try:
                    raw = ws.recv()
                    payload = json.loads(raw)
                    kline = payload.get("k", {})
                    if kline:
                        return {"connected": True, "message_received": True,
                                "symbol": kline.get("s"), "closed": kline.get("x")}
                except websocket.WebSocketTimeoutException:
                    continue
            return {"connected": True, "message_received": False}
        finally:
            ws.close()
    except Exception as exc:
        return {"connected": False, "error": f"{type(exc).__name__}: {exc}"}


def probe_json(name, url, validator):
    request = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 Binance-AI-Analyst/1.0",
        "Accept": "application/json",
        "Cache-Control": "no-cache",
    })
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            body = response.read(65536)
            payload = json.loads(body)
            valid, detail = validator(payload)
            return {"source": name, "http_status": response.status,
                    "valid_data": bool(valid), "detail": detail,
                    "elapsed_ms": round((time.monotonic()-started)*1000)}
    except urllib.error.HTTPError as exc:
        body = exc.read(512).decode("utf-8", "replace").replace("\\n", " ")[:180]
        return {"source": name, "http_status": exc.code, "valid_data": False,
                "detail": body, "elapsed_ms": round((time.monotonic()-started)*1000)}
    except Exception as exc:
        return {"source": name, "valid_data": False,
                "detail": f"{type(exc).__name__}: {str(exc)[:160]}",
                "elapsed_ms": round((time.monotonic()-started)*1000)}

def probe_alternative_futures():
    checks = [
        ("OKX SWAP 1m candles",
         "https://www.okx.com/api/v5/market/candles?instId=BTC-USDT-SWAP&bar=1m&limit=3",
         lambda p: (p.get("code") == "0" and len(p.get("data", [])) >= 2,
                    f"rows={len(p.get('data', []))}; code={p.get('code')}")),
        ("OKX SWAP funding",
         "https://www.okx.com/api/v5/public/funding-rate?instId=BTC-USDT-SWAP",
         lambda p: (p.get("code") == "0" and bool(p.get("data")),
                    f"rows={len(p.get('data', []))}; code={p.get('code')}")),
        ("OKX SWAP open interest",
         "https://www.okx.com/api/v5/public/open-interest?instType=SWAP&instId=BTC-USDT-SWAP",
         lambda p: (p.get("code") == "0" and bool(p.get("data")),
                    f"rows={len(p.get('data', []))}; code={p.get('code')}")),
        ("Bitget USDT-FUTURES 1m candles",
         "https://api.bitget.com/api/v3/market/candles?category=USDT-FUTURES&symbol=BTCUSDT&interval=1m&limit=3",
         lambda p: (p.get("code") == "00000" and len(p.get("data", [])) >= 2,
                    f"rows={len(p.get('data', []))}; code={p.get('code')}")),
        ("Bitget USDT-FUTURES funding",
         "https://api.bitget.com/api/v3/market/current-fund-rate?category=USDT-FUTURES&symbol=BTCUSDT",
         lambda p: (p.get("code") == "00000" and bool(p.get("data")),
                    f"rows={len(p.get('data', []))}; code={p.get('code')}")),
        ("Bitget USDT-FUTURES open interest",
         "https://api.bitget.com/api/v3/market/open-interest?category=USDT-FUTURES&symbol=BTCUSDT",
         lambda p: (p.get("code") == "00000" and bool(p.get("data")),
                    f"data_present={bool(p.get('data'))}; code={p.get('code')}")),
        ("Gate USDT futures 1m candles",
         "https://api.gateio.ws/api/v4/futures/usdt/candlesticks?contract=BTC_USDT&interval=1m&limit=3",
         lambda p: (isinstance(p, list) and len(p) >= 2,
                    f"rows={len(p) if isinstance(p, list) else 0}")),
    ]
    return [probe_json(*check) for check in checks]

if __name__ == "__main__":
    results = [probe_http(host) for host in HOSTS]
    print("BINANCE_FUTURES_NETWORK_DIAGNOSTICS=" + json.dumps({
        "http": results, "websocket": probe_websocket(),\n        "alternative_futures": probe_alternative_futures(),
    }, ensure_ascii=False))
