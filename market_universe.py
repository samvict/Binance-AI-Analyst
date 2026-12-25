"""Authoritative Binance active-USDT market universes and ticker coverage checks."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

USER_AGENT = "Binance-AI-Analyst/1.0"

SPOT_EXCHANGE_INFO = [
    "https://data-api.binance.vision/api/v3/exchangeInfo",
    "https://api.binance.com/api/v3/exchangeInfo",
    "https://api1.binance.com/api/v3/exchangeInfo",
    "https://api2.binance.com/api/v3/exchangeInfo",
]
FUTURES_EXCHANGE_INFO = [
    "https://fapi.binance.com/fapi/v1/exchangeInfo",
    "https://fapi1.binance.com/fapi/v1/exchangeInfo",
    "https://fapi2.binance.com/fapi/v1/exchangeInfo",
    "https://fapi3.binance.com/fapi/v1/exchangeInfo",
    "https://fapi4.binance.com/fapi/v1/exchangeInfo",
]
FUTURES_TICKER_24H = [
    "https://fapi.binance.com/fapi/v1/ticker/24hr",
    "https://fapi1.binance.com/fapi/v1/ticker/24hr",
    "https://fapi2.binance.com/fapi/v1/ticker/24hr",
    "https://fapi3.binance.com/fapi/v1/ticker/24hr",
    "https://fapi4.binance.com/fapi/v1/ticker/24hr",
]


def get_json_from_any(urls, timeout=15):
    """Fetch JSON defensively; Binance edges can occasionally return empty 200 bodies."""
    errors = []
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "Connection": "close",
    }
    for url in urls:
        attempts = (url, url + ("&" if "?" in url else "?") + "_=" + str(int(time.time() * 1000)))
        for attempt_url in attempts:
            request = urllib.request.Request(attempt_url, headers=headers)
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    raw = response.read()
                    if not raw:
                        raise ValueError(
                            f"empty response (HTTP {response.status}, "
                            f"content-type={response.headers.get('Content-Type')!r})"
                        )
                    payload = json.loads(raw.decode("utf-8-sig"))
                    if not isinstance(payload, (dict, list)):
                        raise ValueError(f"unexpected JSON type: {type(payload).__name__}")
                    return payload, url
            except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError) as exc:
                errors.append(f"{attempt_url}: {type(exc).__name__}: {exc}")
    raise RuntimeError("All Binance metadata/ticker endpoints failed: " + " | ".join(errors[-5:]))

def active_usdt_symbols(exchange_info, market_type):
    """Filter using exchange metadata, never symbol suffix alone."""
    result = set()
    for item in exchange_info.get("symbols", []):
        symbol = str(item.get("symbol", "")).upper()
        if item.get("status") != "TRADING" or item.get("quoteAsset") != "USDT":
            continue
        if market_type == "Spot":
            if not symbol.endswith("USDT") or item.get("isSpotTradingAllowed") is False:
                continue
        elif market_type == "USD-M Futures":
            contract_type = item.get("contractType")
            if contract_type not in (
                "PERPETUAL", "CURRENT_QUARTER", "NEXT_QUARTER", "STREAM_ACTIVE"
            ):
                continue
            if contract_type == "STREAM_ACTIVE":
                dated_usdt = (
                    "USDT_" in symbol
                    and symbol.rsplit("_", 1)[-1].isdigit()
                    and len(symbol.rsplit("_", 1)[-1]) == 6
                )
                if not (symbol.endswith("USDT") or dated_usdt):
                    continue
        else:
            raise ValueError(f"Unknown market type: {market_type}")
        result.add(symbol)
    return result


def build_market_snapshot(market_type, exchange_info, tickers):
    """Return a complete metadata universe, preserving missing ticker rows explicitly."""
    universe = active_usdt_symbols(exchange_info, market_type)
    ticker_map = {}
    for row in tickers:
        symbol = str(row.get("symbol") or row.get("s") or "").upper()
        if symbol not in universe:
            continue
        try:
            change = float(row.get("priceChangePercent", row.get("P", 0)) or 0)
            quote_volume = float(row.get("quoteVolume", row.get("q", 0)) or 0)
            price = float(row.get("lastPrice", row.get("c", 0)) or 0)
        except (TypeError, ValueError):
            continue
        ticker_map[symbol] = {
            "symbol": symbol,
            "change_pct": round(change, 3),
            "quote_volume_usdt": round(quote_volume, 2),
            "last_price": price,
            "ticker_status": "available",
        }

    missing = sorted(universe - set(ticker_map))
    for symbol in missing:
        ticker_map[symbol] = {
            "symbol": symbol,
            "change_pct": 0.0,
            "quote_volume_usdt": 0.0,
            "last_price": 0.0,
            "ticker_status": "missing_ticker",
        }

    return {
        "pairs": sorted(ticker_map.values(), key=lambda x: x["quote_volume_usdt"], reverse=True),
        "universe_count": len(universe),
        "ticker_count": len(universe) - len(missing),
        "missing_ticker_symbols": missing,
        "coverage_pct": round((len(universe) - len(missing)) / len(universe) * 100, 2) if universe else 0.0,
    }


_FUTURES_STREAM_TICKERS = None


def _load_futures_tickers_from_stream(timeout=12, capture_seconds=8):
    """Discover the live USD-M symbol set from Binance's public all-market ticker stream."""
    global _FUTURES_STREAM_TICKERS
    import websocket

    ws = websocket.create_connection(
        "wss://fstream.binance.com/market/ws/!ticker@arr",
        timeout=timeout,
        origin="https://www.binance.com",
    )
    latest = {}
    deadline = time.time() + capture_seconds
    try:
        while time.time() < deadline:
            try:
                payload = json.loads(ws.recv())
            except websocket.WebSocketTimeoutException:
                continue
            if isinstance(payload, dict) and "data" in payload:
                payload = payload["data"]
            rows = payload if isinstance(payload, list) else [payload]
            for row in rows:
                if not isinstance(row, dict):
                    continue
                symbol = str(row.get("s") or "").upper()
                # The all-market USD-M stream is the discovery source; retain
                # USDT-quoted perpetual and dated delivery symbols.
                if symbol.endswith("USDT") or (
                    "USDT_" in symbol and symbol.rsplit("_", 1)[-1].replace(".", "").isdigit()
                ):
                    latest[symbol] = row
    finally:
        ws.close()
    if not latest:
        raise RuntimeError("Binance USD-M all-market ticker stream returned no USDT symbols")
    _FUTURES_STREAM_TICKERS = list(latest.values())
    symbols = sorted(latest)
    # Stream-derived universe is explicitly labeled; contract metadata fields
    # are placeholders and are not used to infer perpetual vs delivery type.
    return {
        "symbols": [
            {"symbol": symbol, "status": "TRADING", "quoteAsset": "USDT",
             "contractType": "PERPETUAL"}
            for symbol in symbols
        ]
    }, "Binance USD-M public !ticker@arr stream (symbol discovery fallback)"


def load_market_metadata(market_type):
    endpoints = SPOT_EXCHANGE_INFO if market_type == "Spot" else FUTURES_EXCHANGE_INFO
    try:
        payload, source = get_json_from_any(endpoints)
        return payload, source
    except Exception:
        if market_type != "USD-M Futures":
            raise
        return _load_futures_tickers_from_stream()


def load_futures_tickers():
    global _FUTURES_STREAM_TICKERS
    if _FUTURES_STREAM_TICKERS is not None:
        return _FUTURES_STREAM_TICKERS, "Binance USD-M public !ticker@arr stream"
    payload, source = get_json_from_any(FUTURES_TICKER_24H)
    if not isinstance(payload, list):
        raise RuntimeError("Binance Futures 24h ticker response was not a list")
    return payload, source
