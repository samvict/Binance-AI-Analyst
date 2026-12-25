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

if __name__ == "__main__":
    results = [probe_http(host) for host in HOSTS]
    print("BINANCE_FUTURES_NETWORK_DIAGNOSTICS=" + json.dumps({
        "http": results, "websocket": probe_websocket(),
    }, ensure_ascii=False))
