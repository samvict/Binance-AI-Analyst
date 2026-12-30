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
    # The www host can route public Futures REST even when fapi edge hosts return 451/202.
    "https://www.binance.com/fapi/v1/exchangeInfo",
]
FUTURES_TICKER_24H = [
    "https://fapi.binance.com/fapi/v1/ticker/24hr",
    "https://fapi1.binance.com/fapi/v1/ticker/24hr",
    "https://fapi2.binance.com/fapi/v1/ticker/24hr",
    "https://fapi3.binance.com/fapi/v1/ticker/24hr",
    "https://fapi4.binance.com/fapi/v1/ticker/24hr",
    # Keep the complete 24h snapshot as the preferred source; never substitute changed-only WS rows.
    "https://www.binance.com/fapi/v1/ticker/24hr",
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

def is_authoritative_exchange_metadata(source):
    """True only for a successful exchangeInfo endpoint, never a stream fallback."""
    value = str(source or "").strip().lower()
    if not value or "stream" in value or "unavailable" in value:
        return False
    return "/exchangeinfo" in value or value.endswith("exchangeinfo")


def _is_usdt_contract_symbol(symbol):
    symbol = str(symbol or "").upper()
    if symbol.endswith("USDT"):
        return True
    if "USDT_" in symbol:
        suffix = symbol.rsplit("_", 1)[-1]
        return suffix.isdigit() and len(suffix) == 6
    return False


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
                if not _is_usdt_contract_symbol(symbol):
                    continue
        else:
            raise ValueError(f"Unknown market type: {market_type}")
        result.add(symbol)
    return result


def build_market_snapshot(market_type, exchange_info, tickers):
    """Build a full universe while distinguishing 24h tickers from mark-price-only rows."""
    universe = active_usdt_symbols(exchange_info, market_type)
    ticker_map = {}
    for row in tickers:
        symbol = str(row.get("symbol") or row.get("s") or "").upper()
        if symbol not in universe:
            continue
        try:
            if row.get("_price_only"):
                price = float(row.get("mark_price", row.get("p", 0)) or 0)
                if price <= 0:
                    continue
                change, quote_volume = 0.0, 0.0
                status = "price_only"
            else:
                change = float(row.get("priceChangePercent", row.get("P", 0)) or 0)
                quote_volume = float(row.get("quoteVolume", row.get("q", 0)) or 0)
                price = float(row.get("lastPrice", row.get("c", 0)) or 0)
                if price <= 0:
                    continue
                status = "available"
        except (TypeError, ValueError):
            continue
        # Prefer a complete 24h ticker over a mark-price-only supplement.
        if symbol in ticker_map and ticker_map[symbol]["ticker_status"] == "available":
            continue
        ticker_map[symbol] = {
            "symbol": symbol,
            "change_pct": round(change, 3),
            "quote_volume_usdt": round(quote_volume, 2),
            "last_price": price,
            "ticker_status": status,
        }

    missing_price = sorted(universe - set(ticker_map))
    for symbol in missing_price:
        ticker_map[symbol] = {
            "symbol": symbol,
            "change_pct": 0.0,
            "quote_volume_usdt": 0.0,
            "last_price": 0.0,
            "ticker_status": "missing_ticker",
        }

    complete_tickers = sum(1 for item in ticker_map.values() if item["ticker_status"] == "available")
    price_only = sum(1 for item in ticker_map.values() if item["ticker_status"] == "price_only")
    priced = complete_tickers + price_only
    return {
        "pairs": sorted(ticker_map.values(), key=lambda x: x["quote_volume_usdt"], reverse=True),
        "universe_count": len(universe),
        "ticker_count": complete_tickers,
        "price_only_count": price_only,
        "price_count": priced,
        "missing_ticker_symbols": sorted(
            symbol for symbol, item in ticker_map.items()
            if item["ticker_status"] != "available"
        ),
        "missing_price_symbols": missing_price,
        "coverage_pct": round(complete_tickers / len(universe) * 100, 2) if universe else 0.0,
        "price_coverage_pct": round(priced / len(universe) * 100, 2) if universe else 0.0,
    }


_FUTURES_STREAM_TICKERS = None


def _load_futures_tickers_from_stream(timeout=12, capture_seconds=8):
    """Fallback 24h ticker sample; !ticker@arr contains changed symbols only."""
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
                if _is_usdt_contract_symbol(symbol) and row.get("st") not in (2, "2"):
                    latest[symbol] = row
    finally:
        ws.close()
    if not latest:
        raise RuntimeError("Binance USD-M all-market ticker stream returned no USDT symbols")
    _FUTURES_STREAM_TICKERS = list(latest.values())
    return _FUTURES_STREAM_TICKERS, "Binance USD-M public !ticker@arr stream (changed symbols only)"


def load_futures_mark_prices_from_stream(timeout=12, capture_seconds=4):
    """Capture live mark prices for USD-M USDT contracts; these are not 24h tickers."""
    import websocket

    ws = websocket.create_connection(
        "wss://fstream.binance.com/market/ws/!markPrice@arr@1s",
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
                symbol_type = row.get("st")
                # Binance merged UM + CM arrays: st=1 is USD-M, st=2 is COIN-M.
                if symbol_type in (2, "2") or not _is_usdt_contract_symbol(symbol):
                    continue
                try:
                    mark_price = float(row.get("p") or 0)
                except (TypeError, ValueError):
                    continue
                if mark_price > 0:
                    latest[symbol] = {
                        "symbol": symbol,
                        "mark_price": mark_price,
                        "_price_only": True,
                    }
    finally:
        ws.close()
    if not latest:
        raise RuntimeError("Binance USD-M mark-price stream returned no USDT mark prices")
    return list(latest.values())


def _load_futures_universe_from_mark_price(timeout=12, capture_seconds=4):
    """Discover active USD-M contracts from Binance's all-market mark-price stream."""
    marks = load_futures_mark_prices_from_stream(timeout, capture_seconds)
    symbols = [{
        "symbol": row["symbol"],
        "status": "TRADING",
        "quoteAsset": "USDT",
        "contractType": "STREAM_ACTIVE",
    } for row in marks]
    return {"symbols": symbols}, (
        "Binance USD-M public !markPrice@arr@1s stream (all-market live contract discovery)"
    )


def load_market_metadata(market_type):
    endpoints = SPOT_EXCHANGE_INFO if market_type == "Spot" else FUTURES_EXCHANGE_INFO
    try:
        payload, source = get_json_from_any(endpoints)
        return payload, source
    except Exception as exc:
        if market_type != "USD-M Futures":
            raise
        payload, source = _load_futures_universe_from_mark_price()
        return payload, f"{source}; exchangeInfo unavailable: {type(exc).__name__}"


def load_futures_tickers():
    global _FUTURES_STREAM_TICKERS
    if _FUTURES_STREAM_TICKERS is not None:
        return _FUTURES_STREAM_TICKERS, "Binance USD-M public !ticker@arr stream"
    payload, source = get_json_from_any(FUTURES_TICKER_24H)
    if not isinstance(payload, list):
        raise RuntimeError("Binance Futures 24h ticker response was not a list")
    return payload, source
