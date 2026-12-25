#!/usr/bin/env python3
"""Read-only Binance USD-M Futures egress probe for a Render region.

This service does not proxy market data or place orders. It only reports whether
this deployment can reach Binance's public Futures REST and market WebSocket.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOSTS = (
    "https://fapi.binance.com",
    "https://fapi1.binance.com",
    "https://fapi2.binance.com",
    "https://fapi3.binance.com",
    "https://fapi4.binance.com",
)
KLINE_PATH = "/fapi/v1/klines?symbol=BTCUSDT&interval=15m&limit=2"
_probe_lock = threading.Lock()
_last_probe = 0.0
_last_result = None


def probe_http(host: str) -> dict:
    req = urllib.request.Request(
        host + KLINE_PATH,
        headers={
            "User-Agent": "Binance-AI-Analyst-Egress-Probe/1.0",
            "Accept": "application/json",
            "Cache-Control": "no-cache",
        },
    )
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=8) as response:
            body = response.read(65536)
            parsed = json.loads(body.decode("utf-8")) if body else None
            valid = isinstance(parsed, list) and len(parsed) > 0
            return {
                "host": host,
                "status": response.status,
                "bytes": len(body),
                "valid_kline_json": valid,
                "elapsed_ms": round((time.monotonic() - started) * 1000),
            }
    except urllib.error.HTTPError as exc:
        body = exc.read(1024)
        return {
            "host": host,
            "status": exc.code,
            "bytes": len(body),
            "body_preview": body[:220].decode("utf-8", "replace"),
            "elapsed_ms": round((time.monotonic() - started) * 1000),
        }
    except Exception as exc:
        return {
            "host": host,
            "error": f"{type(exc).__name__}: {exc}",
            "elapsed_ms": round((time.monotonic() - started) * 1000),
        }


def probe_websocket() -> dict:
    try:
        import websocket
        ws = websocket.create_connection(
            "wss://fstream.binance.com/ws/btcusdt@kline_15m",
            timeout=6,
            origin="https://www.binance.com",
        )
        try:
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                try:
                    payload = json.loads(ws.recv())
                except websocket.WebSocketTimeoutException:
                    continue
                kline = payload.get("k", {}) if isinstance(payload, dict) else {}
                if kline:
                    return {
                        "connected": True,
                        "message_received": True,
                        "symbol": kline.get("s"),
                        "closed": kline.get("x"),
                    }
            return {"connected": True, "message_received": False}
        finally:
            ws.close()
    except Exception as exc:
        return {"connected": False, "error": f"{type(exc).__name__}: {exc}"}


def run_probe() -> dict:
    started = time.monotonic()
    http = [probe_http(host) for host in HOSTS]
    ws = probe_websocket()
    valid = [item for item in http if item.get("valid_kline_json")]
    return {
        "checked_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "region_probe": "Render Frankfurt (deployment location)",
        "http": http,
        "websocket": ws,
        "usable_rest_endpoint_count": len(valid),
        "conclusion": (
            "rest_available" if valid else
            "websocket_only" if ws.get("message_received") else
            "no_verified_futures_feed"
        ),
        "elapsed_ms": round((time.monotonic() - started) * 1000),
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "FuturesEgressProbe/1.0"

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        global _last_probe, _last_result
        if self.path == "/healthz":
            self._send(200, {"ok": True, "service": "futures-egress-probe"})
            return
        if self.path != "/probe":
            self._send(404, {"error": "not_found", "allowed": ["/healthz", "/probe"]})
            return
        with _probe_lock:
            now = time.monotonic()
            if _last_result is not None and now - _last_probe < 120:
                self._send(200, {**_last_result, "cached": True})
                return
            _last_result = run_probe()
            _last_probe = time.monotonic()
            self._send(200, {**_last_result, "cached": False})

    def log_message(self, fmt: str, *args) -> None:
        print("http", self.address_string(), fmt % args, flush=True)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "10000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"Futures egress probe listening on :{port}", flush=True)
    server.serve_forever()
